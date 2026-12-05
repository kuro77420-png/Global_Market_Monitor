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
BIS_HISTORY_FILE = "bis_history.json"
CDS_URL = "https://www.worldgovernmentbonds.com/sovereign-cds/"
COUNTRY_URL_TMPL = "https://www.worldgovernmentbonds.com/country/{slug}/"

HISTORY_RETENTION_DAYS = 400
REGION_ORDER = ["North America", "Europe", "APAC", "Latin America", "Other"]

# (code, country_name, slug, region)
WGB_COUNTRIES = [
    ("US", "United States", "united-states", "North America"),
    ("CA", "Canada", "canada", "North America"),
    ("XM", "Germany", "germany", "Europe"),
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
    "2 years": "2Y",
    "3 years": "3Y",
    "4 years": "4Y",
    "5 years": "5Y",
    "6 years": "6Y",
    "7 years": "7Y",
    "8 years": "8Y",
    "9 years": "9Y",
    "10 years": "10Y",
    "11 years": "11Y",
    "12 years": "12Y",
    "13 years": "13Y",
    "14 years": "14Y",
    "15 years": "15Y",
    "19 years": "19Y",
    "20 years": "20Y",
    "24 years": "24Y",
    "25 years": "25Y",
    "30 years": "30Y",
    "40 years": "40Y",
    "50 years": "50Y",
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


def prune_history_400d(hist_map: dict, cutoff_iso: str) -> dict:
    cleaned = {}
    for dt_str, entry in (hist_map or {}).items():
        if not isinstance(dt_str, str) or dt_str < cutoff_iso:
            continue
        try:
            datetime.date.fromisoformat(dt_str)
            if isinstance(entry, dict):
                cleaned[dt_str] = entry
        except ValueError:
            continue
    return dict(sorted(cleaned.items()))


def _bis_period_chg_bps(obs_map: dict[str, float], days_back: int) -> float | None:
    ordered = sorted((k, float(v)) for k, v in (obs_map or {}).items())
    if not ordered:
        return None
    latest_dt_str, latest_val = ordered[-1]
    latest_dt = datetime.date.fromisoformat(latest_dt_str)
    cutoff = latest_dt - datetime.timedelta(days=days_back)
    cands = [v for d, v in ordered if datetime.date.fromisoformat(d) <= cutoff]
    if not cands:
        return None
    return round((latest_val - cands[-1]) * 100.0, 1)


def parse_cds_table(html_str: str) -> dict[str, dict]:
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

            rating_str = "--"
            cds_idx = None
            for i in range(country_idx + 1, len(cells)):
                val_f = parse_float(cells[i])
                if val_f is not None and "%" not in cells[i]:
                    cds_idx = i
                    break
                if rating_str == "--" and cells[i] and "%" not in cells[i]:
                    rating_str = cells[i]

            if cds_idx is None:
                continue

            cds_5y_bp = parse_float(cells[cds_idx])
            var_1m_pct = parse_float(cells[cds_idx + 1]) if len(cells) > cds_idx + 1 else None
            var_6m_pct = parse_float(cells[cds_idx + 2]) if len(cells) > cds_idx + 2 else None
            pd_pct = parse_float(cells[cds_idx + 3]) if len(cells) > cds_idx + 3 else None
            cds_as_of = cells[-1] if cells and parse_float(cells[-1]) is None and "%" not in cells[-1] else "--"

            by_country[country_name.lower()] = {
                "country": country_name,
                "cds_5y_bp": cds_5y_bp,
                "cds_credit_rating": rating_str,
                "cds_var_1m_pct": var_1m_pct,
                "cds_var_6m_pct": var_6m_pct,
                "cds_pd_pct": pd_pct,
                "cds_as_of": cds_as_of or "--",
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
        "policy_rate_pct": None,
        "policy_chg_1m_bps": None,
        "policy_chg_3m_bps": None,
        "policy_chg_6m_bps": None,
        "policy_chg_1y_bps": None,
        "credit_rating": "--",
        "cds_5y_bp": None,
        "cds_credit_rating": "--",
        "cds_var_1m_pct": None,
        "cds_var_6m_pct": None,
        "cds_pd_pct": None,
        "cds_as_of": "--",
        "yield_10y_pct": None,
        "chg_1m_bp": None,
        "chg_3m_bp": None,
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


def _compute_3m_from_400d_history(hist_400d: dict, anchor_dt_iso: str, field_name: str) -> float | None:
    try:
        anchor_dt = datetime.date.fromisoformat(anchor_dt_iso)
    except ValueError:
        return None
    latest_entry = hist_400d.get(anchor_dt_iso)
    if not isinstance(latest_entry, dict) or latest_entry.get(field_name) is None:
        return None
    latest_val = float(latest_entry[field_name])
    cutoff_3m = (anchor_dt - datetime.timedelta(days=91)).isoformat()
    cands = [
        float(v[field_name])
        for d, v in sorted(hist_400d.items())
        if d <= cutoff_3m and isinstance(v, dict) and v.get(field_name) is not None
    ]
    if not cands:
        return None
    return round((latest_val - cands[-1]) * 100.0, 1)


def run_wgb_fetch() -> dict:
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    ist_str = now_utc.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST")
    run_date_iso = now_utc.date().isoformat()
    cutoff_400d_iso = (now_utc.date() - datetime.timedelta(days=HISTORY_RETENTION_DAYS)).isoformat()
    errors: list[str] = []

    bis_store = load_json(BIS_HISTORY_FILE, {"series": {}, "latest_snapshot": []})
    bis_series = bis_store.get("series") if isinstance(bis_store.get("series"), dict) else {}
    bis_snap_by_code = {
        r.get("code"): r
        for r in (bis_store.get("latest_snapshot") or [])
        if isinstance(r, dict) and r.get("code")
    }

    store = load_json(WGB_HISTORY_FILE, {
        "meta": {
            "source": "wgb_playwright_plus_bis",
            "created_at_ist": ist_str,
            "retention_days": HISTORY_RETENTION_DAYS,
        },
        "countries": {},
        "by_region": {},
        "latest_10y": {},
        "latest_cds": {},
        "snapshots": {},
    })
    store.setdefault("meta", {})
    store["meta"].setdefault("created_at_ist", ist_str)
    store["meta"]["retention_days"] = HISTORY_RETENTION_DAYS
    countries_store = store.setdefault("countries", {})
    latest_10y_out: dict[str, dict] = {}
    latest_cds_out: dict[str, dict] = {}
    cds_by_country: dict[str, dict] = {}

    ok_10y = 0
    ok_cds = 0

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
            page.goto(CDS_URL, wait_until="domcontentloaded", timeout=25000)
            page.wait_for_function(
                """() => {
                    const cells = Array.from(document.querySelectorAll('table td'));
                    return cells.some(td => /united states/i.test(td.innerText)) &&
                           cells.filter(td => /^\\d+\\.\\d+$/.test(td.innerText.trim())).length >= 5;
                }""",
                timeout=12000,
            )
            cds_by_country = parse_cds_table(page.content())
        except Exception as exc:
            errors.append(f"sovereign-cds: {str(exc)[:160]}")

        for code, country_name, slug, region in WGB_COUNTRIES:
            if (time.monotonic() - START_TS) > (SCRIPT_BUDGET_SEC - 15):
                errors.append(f"Stopped at {slug}: time budget reached")
                break

            url = COUNTRY_URL_TMPL.format(slug=slug)
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=25000)
                page.wait_for_function(
                    """() => {
                        const rows = Array.from(document.querySelectorAll('table tr'));
                        return rows.some(r => /10\\s*years?/i.test(r.innerText) && /\\d+\\.\\d+%/.test(r.innerText));
                    }""",
                    timeout=12000,
                )
                rec = parse_rendered_country(page.content(), code, country_name, slug, region)
                rec["fetched_date_utc"] = run_date_iso
                rec["fetched_at_ist"] = ist_str

                cds_row = cds_by_country.get(country_name.lower())
                if cds_row:
                    if cds_row.get("cds_5y_bp") is not None:
                        rec["cds_5y_bp"] = cds_row["cds_5y_bp"]
                    rec["cds_credit_rating"] = cds_row.get("cds_credit_rating") or rec["credit_rating"]
                    rec["cds_var_1m_pct"] = cds_row.get("cds_var_1m_pct")
                    rec["cds_var_6m_pct"] = cds_row.get("cds_var_6m_pct")
                    rec["cds_pd_pct"] = cds_row.get("cds_pd_pct")
                    rec["cds_as_of"] = cds_row.get("cds_as_of") or rec["last_update_wgb"]

                if rec["credit_rating"] == "--" and rec["cds_credit_rating"] != "--":
                    rec["credit_rating"] = rec["cds_credit_rating"]

                # Overlay BIS policy rate & 1M / 3M / 6M / 1Y changes when available
                bis_snap = bis_snap_by_code.get(code)
                bis_obs = ((bis_series.get(code) or {}).get("observations") or {})
                if bis_snap and bis_snap.get("current") is not None:
                    rec["policy_rate_pct"] = bis_snap.get("current")
                    rec["policy_chg_1m_bps"] = bis_snap.get("chg_1m_bps")
                    rec["policy_chg_3m_bps"] = bis_snap.get("chg_3m_bps")
                    rec["policy_chg_6m_bps"] = (
                        bis_snap.get("chg_6m_bps")
                        if bis_snap.get("chg_6m_bps") is not None
                        else _bis_period_chg_bps(bis_obs, 182)
                    )
                    rec["policy_chg_1y_bps"] = bis_snap.get("chg_1y_bps")

                prev_rec = countries_store.get(country_name) or {}
                hist_400d = prune_history_400d(prev_rec.get("history_400d") or {}, cutoff_400d_iso)
                hist_400d[run_date_iso] = {
                    "policy_rate_pct": rec["policy_rate_pct"],
                    "yield_10y_pct": rec["yield_10y_pct"],
                    "cds_5y_bp": rec["cds_5y_bp"],
                    "last_update_wgb": rec["last_update_wgb"],
                }
                rec["history_400d"] = prune_history_400d(hist_400d, cutoff_400d_iso)
                rec["chg_3m_bp"] = _compute_3m_from_400d_history(rec["history_400d"], run_date_iso, "yield_10y_pct")

                if rec["yield_10y_pct"] is not None:
                    ok_10y += 1
                    countries_store[country_name] = rec
                    latest_10y_out[code] = {
                        "code": code,
                        "country": country_name,
                        "region": region,
                        "source": "worldgovernmentbonds",
                        "current": rec["yield_10y_pct"],
                        "as_of": rec["last_update_wgb"],
                        "chg_1m_bps": rec["chg_1m_bp"],
                        "chg_3m_bps": rec["chg_3m_bp"],
                        "chg_6m_bps": rec["chg_6m_bp"],
                        "chg_1y_bps": rec["chg_12m_bp"],
                    }
                else:
                    errors.append(f"{slug}: rendered but 10Y yield cell not parsed")

                if rec["cds_5y_bp"] is not None:
                    ok_cds += 1
                    latest_cds_out[code] = {
                        "code": code,
                        "country": country_name,
                        "region": region,
                        "source": "worldgovernmentbonds",
                        "cds_5y_bp": rec["cds_5y_bp"],
                        "credit_rating": rec["credit_rating"],
                        "var_1m_pct": rec["cds_var_1m_pct"],
                        "var_6m_pct": rec["cds_var_6m_pct"],
                        "pd_pct": rec["cds_pd_pct"],
                        "as_of": rec["cds_as_of"],
                    }
            except Exception as exc:
                errors.append(f"{slug}: {str(exc)[:160]}")

        browser.close()

    by_region: dict[str, list[dict]] = {r: [] for r in REGION_ORDER}
    for _, country_name, _, region in sorted(WGB_COUNTRIES, key=lambda x: x[1].lower()):
        c_obj = countries_store.get(country_name)
        if c_obj:
            by_region.setdefault(region, []).append(c_obj)

    snapshots = prune_history_400d(store.get("snapshots") or {}, cutoff_400d_iso)
    snapshots[run_date_iso] = {
        "fetched_at_ist": ist_str,
        "latest_10y": latest_10y_out,
        "latest_cds": latest_cds_out,
    }

    store["meta"]["last_updated_ist"] = ist_str
    store["meta"]["last_updated_utc"] = now_utc.isoformat()
    store["meta"]["diagnostics"] = {
        "countries_requested": len(WGB_COUNTRIES),
        "countries_with_10y": ok_10y,
        "countries_with_cds": ok_cds,
        "cds_rows_parsed": len(cds_by_country),
        "errors": errors,
        "elapsed_sec": round(time.monotonic() - START_TS, 1),
    }
    store["by_region"] = by_region
    store["latest_10y"] = latest_10y_out
    store["latest_cds"] = latest_cds_out
    store["snapshots"] = snapshots

    save_json(WGB_HISTORY_FILE, store)
    print(
        f"Wrote {WGB_HISTORY_FILE}: with_10y={ok_10y}/{len(WGB_COUNTRIES)}, "
        f"with_cds={ok_cds}/{len(WGB_COUNTRIES)}, errors={len(errors)}"
    )
    return store


if __name__ == "__main__":
    run_wgb_fetch()
