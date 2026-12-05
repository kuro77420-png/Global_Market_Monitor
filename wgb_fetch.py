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
SCRIPT_BUDGET_SEC = 270.0

WGB_HISTORY_FILE = "wgb_history.json"
CDS_URL = "https://www.worldgovernmentbonds.com/sovereign-cds/"
COUNTRY_URL_TMPL = "https://www.worldgovernmentbonds.com/country/{slug}/"

REGION_ORDER = ["North America", "Europe", "APAC", "Latin America", "Other"]
SELECT_CURVE_TENORS = ["1Y", "3Y", "5Y", "7Y", "10Y", "20Y"]

# (code, country_name, slug, region)
WGB_COUNTRIES = [
    ("US", "United States", "united-states", "North America"),
    ("CA", "Canada", "canada", "North America"),
    ("XM", "Germany", "germany", "Europe"),
    ("FR", "France", "france", "Europe"),
    ("IT", "Italy", "italy", "Europe"),
    ("GB", "United Kingdom", "united-kingdom", "Europe"),
    ("CH", "Switzerland", "switzerland", "Europe"),
    ("SE", "Sweden", "sweden", "Europe"),
    ("NO", "Norway", "norway", "Europe"),
    ("JP", "Japan", "japan", "APAC"),
    ("AU", "Australia", "australia", "APAC"),
    ("NZ", "New Zealand", "new-zealand", "APAC"),
    ("IN", "India", "india", "APAC"),
    ("CN", "China", "china", "APAC"),
    ("KR", "South Korea", "south-korea", "APAC"),
    ("BR", "Brazil", "brazil", "Latin America"),
    ("MX", "Mexico", "mexico", "Latin America"),
]

TENOR_NORMALIZE = {
    "1 year": "1Y",
    "1 years": "1Y",
    "3 years": "3Y",
    "5 years": "5Y",
    "7 years": "7Y",
    "10 years": "10Y",
    "20 years": "20Y",
}


def clean_txt(val: str | None) -> str:
    if not val:
        return ""
    txt = html.unescape(str(val))
    return re.sub(r"\s+", " ", txt).strip()


def normalize_tenor(raw_tenor: str) -> str:
    s = clean_txt(raw_tenor)
    low = s.lower()
    if low in TENOR_NORMALIZE:
        return TENOR_NORMALIZE[low]
    m = re.match(r"^(\d+)\s*(?:years?|yr|y)$", low)
    if m:
        return f"{m.group(1)}Y"
    return s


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


def save_json(path: str, payload: dict) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)


def parse_cds_table(html_str: str) -> dict[str, dict]:
    """Parse WGB Sovereign CDS table columns: Country, Rating (S&P), 5Y CDS, Var 1m, Var 6m, PD (*), Date."""
    soup = BeautifulSoup(html_str, "html.parser")
    by_country: dict[str, dict] = {}

    for tbl in soup.find_all("table"):
        headers = [clean_txt(th.get_text()).lower() for th in tbl.find_all("th")]
        joined_hdr = " ".join(headers)
        if "cds" not in joined_hdr and "credit default swaps" not in joined_hdr:
            continue

        tbody = tbl.find("tbody") or tbl
        for tr in tbody.find_all("tr"):
            cells = [clean_txt(td.get_text()) for td in tr.find_all("td")]
            if len(cells) < 3:
                continue

            country_idx = next(
                (i for i, c in enumerate(cells) if c and parse_float(c) is None and not c.endswith("%")),
                None,
            )
            if country_idx is None:
                continue

            country_name = cells[country_idx]
            if not country_name:
                continue

            sp_rating = "--"
            cds_idx = None
            for i in range(country_idx + 1, len(cells)):
                val_f = parse_float(cells[i])
                if val_f is not None and "%" not in cells[i]:
                    cds_idx = i
                    break
                if sp_rating == "--" and cells[i] and "%" not in cells[i]:
                    sp_rating = cells[i]

            if cds_idx is None:
                continue

            cds_5y_bp = parse_float(cells[cds_idx])
            var_1m_pct = parse_float(cells[cds_idx + 1]) if len(cells) > cds_idx + 1 else None
            var_6m_pct = parse_float(cells[cds_idx + 2]) if len(cells) > cds_idx + 2 else None
            cds_pd_pct = parse_float(cells[cds_idx + 3]) if len(cells) > cds_idx + 3 else None

            cds_as_of = "--"
            for c in reversed(cells):
                if c and parse_float(c) is None and "%" not in c and c != sp_rating and c != country_name:
                    cds_as_of = c
                    break

            by_country[country_name.lower()] = {
                "country": country_name,
                "sp_rating": sp_rating,
                "cds_5y_bp": cds_5y_bp,
                "cds_var_1m_pct": var_1m_pct,
                "cds_var_6m_pct": var_6m_pct,
                "cds_pd_pct": cds_pd_pct,
                "cds_as_of": cds_as_of,
            }

        if by_country:
            break

    return by_country


def parse_rendered_country(html_str: str, code: str, country_name: str, slug: str, region: str) -> dict:
    soup = BeautifulSoup(html_str, "html.parser")
    full_text = clean_txt(soup.get_text(" "))

    rec = {
        "code": code,
        "country": country_name,
        "slug": slug,
        "region": region,
        "sp_rating": "--",
        "yield_10y_pct": None,
        "y10_chg_1m_bp": None,
        "y10_chg_6m_bp": None,
        "y10_chg_12m_bp": None,
        "cds_5y_bp": None,
        "cds_var_1m_pct": None,
        "cds_var_6m_pct": None,
        "cds_pd_pct": None,
        "as_of_wgb": "--",
        "curve": [],
    }

    m_sp = re.search(r"S&P\s*Rating[:\s]*([A-Za-z0-9+\-]+)", full_text, re.I)
    if m_sp:
        rec["sp_rating"] = clean_txt(m_sp.group(1))

    curve_by_tenor: dict[str, dict] = {}
    for tbl in soup.find_all("table"):
        hdr_txt = clean_txt(tbl.get_text(" ")).lower()
        if "residual maturity" not in hdr_txt or "annualized yield" not in hdr_txt:
            continue

        tbody = tbl.find("tbody") or tbl
        for tr in tbody.find_all("tr"):
            cells = [clean_txt(td.get_text()) for td in tr.find_all("td")]
            maturity_idx = next((i for i, c in enumerate(cells) if re.search(r"\b\d+\s*year", c, re.I)), None)
            if maturity_idx is None or len(cells) <= maturity_idx + 4:
                continue

            tenor_lbl = normalize_tenor(cells[maturity_idx])
            if tenor_lbl not in SELECT_CURVE_TENORS:
                continue

            y_last = parse_float(cells[maturity_idx + 1])
            c_1m = parse_float(cells[maturity_idx + 2])
            c_6m = parse_float(cells[maturity_idx + 3])
            c_12m = parse_float(cells[maturity_idx + 4])
            upd_str = cells[-1] if cells else "--"

            if y_last is None:
                continue

            curve_by_tenor[tenor_lbl] = {
                "tenor": tenor_lbl,
                "yield_pct": y_last,
                "chg_1m_bp": c_1m,
                "chg_6m_bp": c_6m,
                "chg_12m_bp": c_12m,
                "last_update": upd_str,
            }

            if tenor_lbl == "10Y":
                rec["yield_10y_pct"] = y_last
                rec["y10_chg_1m_bp"] = c_1m
                rec["y10_chg_6m_bp"] = c_6m
                rec["y10_chg_12m_bp"] = c_12m
                rec["as_of_wgb"] = upd_str

        if curve_by_tenor:
            break

    rec["curve"] = [curve_by_tenor[t] for t in SELECT_CURVE_TENORS if t in curve_by_tenor]
    return rec


def _goto_and_wait(page, url: str, wait_js: str, attempts: int = 2) -> str:
    last_exc: Exception | None = None
    for _ in range(attempts):
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=25000)
            page.wait_for_function(wait_js, timeout=12000)
            return page.content()
        except Exception as exc:
            last_exc = exc
            time.sleep(0.5)
    raise last_exc if last_exc else RuntimeError(f"Failed loading {url}")


def run_wgb_fetch() -> dict:
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    ist_str = now_utc.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST")
    errors: list[str] = []

    countries_out: dict[str, dict] = {}
    latest_10y_out: dict[str, dict] = {}
    latest_cds_out: dict[str, dict] = {}
    cds_by_country: dict[str, dict] = {}

    ok_10y = 0
    ok_cds = 0
    ok_pd = 0

    cds_wait_js = """() => {
        const cells = Array.from(document.querySelectorAll('table td'));
        return cells.some(td => /united states/i.test(td.innerText)) &&
               cells.filter(td => /^\\d+\\.\\d+$/.test(td.innerText.trim())).length >= 5;
    }"""

    country_wait_js = """() => {
        const rows = Array.from(document.querySelectorAll('table tr'));
        return rows.some(r => /10\\s*years?/i.test(r.innerText) && /\\d+\\.\\d+%/.test(r.innerText));
    }"""

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
            ),
            viewport={"width": 1280, "height": 900},
        )
        context.route(
            "**/*",
            lambda route: route.abort()
            if route.request.resource_type in {"image", "media", "font"}
            else route.continue_(),
        )
        page = context.new_page()

        try:
            cds_html = _goto_and_wait(page, CDS_URL, cds_wait_js, attempts=2)
            cds_by_country = parse_cds_table(cds_html)
        except Exception as exc:
            errors.append(f"sovereign-cds: {str(exc)[:160]}")

        for code, country_name, slug, region in WGB_COUNTRIES:
            if (time.monotonic() - START_TS) > (SCRIPT_BUDGET_SEC - 15):
                errors.append(f"Stopped at {slug}: time budget reached")
                break

            url = COUNTRY_URL_TMPL.format(slug=slug)
            try:
                c_html = _goto_and_wait(page, url, country_wait_js, attempts=2)
                rec = parse_rendered_country(c_html, code, country_name, slug, region)
                rec["fetched_at_ist"] = ist_str

                cds_row = cds_by_country.get(country_name.lower())
                if cds_row:
                    if cds_row.get("sp_rating") and cds_row["sp_rating"] != "--":
                        rec["sp_rating"] = cds_row["sp_rating"]
                    rec["cds_5y_bp"] = cds_row.get("cds_5y_bp")
                    rec["cds_var_1m_pct"] = cds_row.get("cds_var_1m_pct")
                    rec["cds_var_6m_pct"] = cds_row.get("cds_var_6m_pct")
                    rec["cds_pd_pct"] = cds_row.get("cds_pd_pct")
                    if rec["as_of_wgb"] == "--" and cds_row.get("cds_as_of"):
                        rec["as_of_wgb"] = cds_row["cds_as_of"]

                if code != "US" and rec["yield_10y_pct"] is not None:
                    ok_10y += 1
                    latest_10y_out[code] = {
                        "code": code,
                        "country": country_name,
                        "region": region,
                        "source": "worldgovernmentbonds",
                        "current": rec["yield_10y_pct"],
                        "as_of": rec["as_of_wgb"],
                        "chg_1m_bps": rec["y10_chg_1m_bp"],
                        "chg_6m_bps": rec["y10_chg_6m_bp"],
                        "chg_1y_bps": rec["y10_chg_12m_bp"],
                    }

                if rec["cds_5y_bp"] is not None:
                    ok_cds += 1
                    if rec["cds_pd_pct"] is not None:
                        ok_pd += 1
                    latest_cds_out[code] = {
                        "code": code,
                        "country": country_name,
                        "region": region,
                        "source": "worldgovernmentbonds",
                        "sp_rating": rec["sp_rating"],
                        "cds_5y_bp": rec["cds_5y_bp"],
                        "var_1m_pct": rec["cds_var_1m_pct"],
                        "var_6m_pct": rec["cds_var_6m_pct"],
                        "cds_pd_pct": rec["cds_pd_pct"],
                        "as_of": (cds_row or {}).get("cds_as_of") or rec["as_of_wgb"],
                    }

                countries_out[country_name] = rec
            except Exception as exc:
                errors.append(f"{slug}: {str(exc)[:160]}")

        browser.close()

    by_region: dict[str, list[dict]] = {r: [] for r in REGION_ORDER}
    for _, country_name, _, region in sorted(WGB_COUNTRIES, key=lambda x: x[1].lower()):
        if country_name in countries_out:
            by_region.setdefault(region, []).append(countries_out[country_name])

    payload = {
        "meta": {
            "source": "wgb_fallback_snapshot",
            "mode": "single_latest_fallback",
            "last_updated_ist": ist_str,
            "last_updated_utc": now_utc.isoformat(),
            "diagnostics": {
                "countries_requested": len(WGB_COUNTRIES),
                "non_us_10y_ok": ok_10y,
                "cds_5y_ok": ok_cds,
                "cds_pd_ok": ok_pd,
                "errors": errors,
                "elapsed_sec": round(time.monotonic() - START_TS, 1),
            },
        },
        "latest_fallback": {
            "countries": countries_out,
            "by_region": by_region,
            "latest_10y": latest_10y_out,
            "latest_cds": latest_cds_out,
        },
    }

    save_json(WGB_HISTORY_FILE, payload)
    print(
        f"Wrote {WGB_HISTORY_FILE}: non_us_10y={ok_10y}, "
        f"cds_5y={ok_cds}/{len(WGB_COUNTRIES)}, pd={ok_pd}/{len(WGB_COUNTRIES)}, errors={len(errors)}"
    )
    return payload


if __name__ == "__main__":
    run_wgb_fetch()
