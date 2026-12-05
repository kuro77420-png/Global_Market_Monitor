import datetime
import html
import json
import os
import re
import time
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

IST = ZoneInfo("Asia/Kolkata")
START_TS = time.monotonic()
SCRIPT_BUDGET_SEC = 240.0

WGB_HISTORY_FILE = "wgb_history.json"
COUNTRY_URL_TMPL = "https://www.worldgovernmentbonds.com/country/{slug}/"

# G10 + India + key GCC/EM benchmarks (matching your bis_fetch.py codes)
WGB_COUNTRIES = [
    ("US", "United States", "united-states"),
    ("XM", "Germany", "germany"),
    ("GB", "United Kingdom", "united-kingdom"),
    ("JP", "Japan", "japan"),
    ("CH", "Switzerland", "switzerland"),
    ("CA", "Canada", "canada"),
    ("AU", "Australia", "australia"),
    ("NZ", "New Zealand", "new-zealand"),
    ("SE", "Sweden", "sweden"),
    ("NO", "Norway", "norway"),
    ("IN", "India", "india"),
    ("CN", "China", "china"),
    ("KR", "South Korea", "south-korea"),
    ("BR", "Brazil", "brazil"),
    ("MX", "Mexico", "mexico"),
]

TENOR_NORMALIZE = {
    "1 year": "1Y",
    "2 years": "2Y",
    "3 years": "3Y",
    "4 years": "4Y",
    "5 years": "5Y",
    "6 years": "6Y",
    "7 years": "7Y",
    "8 years": "8Y",
    "9 years": "9Y",
    "10 years": "10Y",
    "12 years": "12Y",
    "15 years": "15Y",
    "20 years": "20Y",
    "30 years": "30Y",
}


def clean_txt(val: str | None) -> str:
    if not val:
        return ""
    txt = html.unescape(str(val))
    return re.sub(r"\s+", " ", txt).strip()


def parse_float(val: str | None) -> float | None:
    if not val:
        return None
    m = re.search(r"([+-]?\d+(?:\.\d+)?)", str(val).replace(",", ""))
    if not m:
        return None
    try:
        return float(m.group(1))
    except ValueError:
        return None


def load_json(path: str, fallback: dict) -> dict:
    if not os.path.exists(path):
        return json.loads(json.dumps(fallback))
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else json.loads(json.dumps(fallback))
    except Exception:
        return json.loads(json.dumps(fallback))


def save_json(path: str, payload: dict) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)


def parse_rendered_country(html_str: str, code: str, country_name: str, slug: str) -> dict:
    soup = BeautifulSoup(html_str, "html.parser")
    full_text = clean_txt(soup.get_text(" "))

    rec = {
        "code": code,
        "country": country_name,
        "slug": slug,
        "policy_rate_pct": None,
        "credit_rating": "--",
        "cds_5y_bp": None,
        "yield_10y_pct": None,
        "chg_1m_bp": None,
        "chg_6m_bp": None,
        "chg_12m_bp": None,
        "last_update_wgb": "--",
        "curve": [],
    }

    m_cb = re.search(r"Central Bank Rate[:\s]*([0-9]+(?:\.[0-9]+)?)\s*%", full_text, re.I)
    if m_cb:
        rec["policy_rate_pct"] = parse_float(m_cb.group(1))

    m_rtg = re.search(r"(?:S&P|Moody'?s|Fitch)\s*Rating[:\s]*([A-Za-z0-9+\-]+)", full_text, re.I)
    if m_rtg:
        rec["credit_rating"] = clean_txt(m_rtg.group(1))

    m_cds = re.search(r"5Y\s*Credit\s*Default\s*Swap[:\s]*([+-]?[0-9]+(?:\.[0-9]+)?)\s*bp", full_text, re.I)
    if m_cds:
        rec["cds_5y_bp"] = parse_float(m_cds.group(1))

    # Locate the Residual Maturity / Annualized Yield table shown in your screenshot
    for tbl in soup.find_all("table"):
        hdr_txt = clean_txt(tbl.get_text(" ")).lower()
        if "residual maturity" not in hdr_txt or "annualized yield" not in hdr_txt:
            continue

        tbody = tbl.find("tbody") or tbl
        for tr in tbody.find_all("tr"):
            cells = [clean_txt(td.get_text()) for td in tr.find_all("td")]
            # Expected columns: [checkbox/icon?, Residual Maturity, Last, Chg 1M, Chg 6M, Chg 12M, ZC Last, ZC 1M, ZC 6M, ZC 12M, Cap Growth, Last Update]
            maturity_idx = next((i for i, c in enumerate(cells) if re.search(r"\b\d+\s*year", c, re.I)), None)
            if maturity_idx is None or len(cells) <= maturity_idx + 4:
                continue

            raw_tenor = cells[maturity_idx].lower()
            tenor_lbl = TENOR_NORMALIZE.get(raw_tenor, cells[maturity_idx])
            y_last = parse_float(cells[maturity_idx + 1])
            c_1m = parse_float(cells[maturity_idx + 2])
            c_6m = parse_float(cells[maturity_idx + 3])
            c_12m = parse_float(cells[maturity_idx + 4])
            upd_str = cells[-1] if cells else "--"

            if y_last is None:
                continue

            row_obj = {
                "tenor": tenor_lbl,
                "yield_pct": y_last,
                "chg_1m_bp": c_1m,
                "chg_6m_bp": c_6m,
                "chg_12m_bp": c_12m,
                "last_update": upd_str,
            }
            rec["curve"].append(row_obj)

            if tenor_lbl == "10Y":
                rec["yield_10y_pct"] = y_last
                rec["chg_1m_bp"] = c_1m
                rec["chg_6m_bp"] = c_6m
                rec["chg_12m_bp"] = c_12m
                rec["last_update_wgb"] = upd_str

        if rec["curve"]:
            break

    return rec


def run_wgb_fetch() -> dict:
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    ist_str = now_utc.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST")
    run_date_iso = now_utc.date().isoformat()
    errors: list[str] = []

    store = load_json(WGB_HISTORY_FILE, {
        "meta": {
            "source": "wgb_playwright",
            "created_at_ist": ist_str,
        },
        "countries": {},
        "latest_10y": {},
    })
    store.setdefault("meta", {})
    store["meta"].setdefault("created_at_ist", ist_str)
    countries_store = store.setdefault("countries", {})
    latest_10y_out = store.setdefault("latest_10y", {})

    ok_10y = 0
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
            ),
            viewport={"width": 1280, "height": 900},
        )
        # Block images/fonts/media to keep scraping fast
        context.route(
            "**/*",
            lambda route: route.abort()
            if route.request.resource_type in {"image", "media", "font"}
            else route.continue_(),
        )
        page = context.new_page()

        for code, country_name, slug in WGB_COUNTRIES:
            if (time.monotonic() - START_TS) > (SCRIPT_BUDGET_SEC - 15):
                errors.append(f"Stopped at {slug}: time budget reached")
                break

            url = COUNTRY_URL_TMPL.format(slug=slug)
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=25000)
                # Wait until async JS replaces '--' with a numeric percentage in the yield table
                page.wait_for_function(
                    """() => {
                        const rows = Array.from(document.querySelectorAll('table tr'));
                        return rows.some(r => /10\\s*years?/i.test(r.innerText) && /\\d+\\.\\d+%/.test(r.innerText));
                    }""",
                    timeout=12000,
                )
                rec = parse_rendered_country(page.content(), code, country_name, slug)
                rec["fetched_date_utc"] = run_date_iso
                rec["fetched_at_ist"] = ist_str

                if rec["yield_10y_pct"] is not None:
                    ok_10y += 1
                    countries_store[country_name] = rec
                    latest_10y_out[code] = {
                        "code": code,
                        "country": country_name,
                        "source": "worldgovernmentbonds",
                        "current": rec["yield_10y_pct"],
                        "as_of": rec["last_update_wgb"],
                        "chg_1m_bps": rec["chg_1m_bp"],
                        "chg_6m_bps": rec["chg_6m_bp"],
                        "chg_1y_bps": rec["chg_12m_bp"],
                    }
                else:
                    errors.append(f"{slug}: rendered but 10Y yield cell not parsed")
            except Exception as exc:
                errors.append(f"{slug}: {str(exc)[:160]}")

        browser.close()

    store["meta"]["last_updated_ist"] = ist_str
    store["meta"]["last_updated_utc"] = now_utc.isoformat()
    store["meta"]["diagnostics"] = {
        "countries_requested": len(WGB_COUNTRIES),
        "countries_with_10y": ok_10y,
        "errors": errors,
        "elapsed_sec": round(time.monotonic() - START_TS, 1),
    }

    save_json(WGB_HISTORY_FILE, store)
    print(f"Wrote {WGB_HISTORY_FILE}: with_10y={ok_10y}/{len(WGB_COUNTRIES)}, errors={len(errors)}")
    return store


if __name__ == "__main__":
    run_wgb_fetch()
