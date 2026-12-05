import csv
import datetime
import html
import io
import json
import os
import re
import time
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

IST = ZoneInfo("Asia/Kolkata")
START_TS = time.monotonic()
SCRIPT_BUDGET_SEC = 270.0

WGB_HISTORY_FILE = "wgb_history.json"
BIS_BASE_URL = "https://stats.bis.org/api/v2/data/dataflow/BIS/WS_CBPOL/1.0"
WGB_CB_RATES_URL = "https://www.worldgovernmentbonds.com/central-bank-rates/"
WGB_CDS_URL = "https://www.worldgovernmentbonds.com/sovereign-cds/"
WGB_COUNTRY_URL_TMPL = "https://www.worldgovernmentbonds.com/country/{slug}/"

POLICY_RETENTION_DAYS = 400
BIS_SLEEP_SEC = 0.25

REGION_ORDER = ["North America", "Europe", "APAC", "Latin America", "Other"]
SELECT_CURVE_TENORS = ["1Y", "3Y", "5Y", "7Y", "10Y", "20Y"]
EURO_AREA_MEMBER_CODES = ["DE", "FR", "IT"]

# (code, country_name, wgb_slug, region, cb_name, bis_code, wgb_cb_country)
SOVEREIGN_SPECS = [
    ("US", "United States", "united-states", "North America", "Fed", "US", "United States"),
    ("CA", "Canada", "canada", "North America", "BoC", "CA", "Canada"),
    ("XM", "Euro Area", None, "Europe", "ECB", "XM", "Euro Area"),
    ("DE", "Germany", "germany", "Europe", "ECB (XM)", "XM", "Germany"),
    ("FR", "France", "france", "Europe", "ECB (XM)", "XM", "France"),
    ("IT", "Italy", "italy", "Europe", "ECB (XM)", "XM", "Italy"),
    ("GB", "United Kingdom", "united-kingdom", "Europe", "BoE", "GB", "United Kingdom"),
    ("NO", "Norway", "norway", "Europe", "Norges Bank", "NO", "Norway"),
    ("SE", "Sweden", "sweden", "Europe", "Riksbank", "SE", "Sweden"),
    ("CH", "Switzerland", "switzerland", "Europe", "SNB", "CH", "Switzerland"),
    ("AU", "Australia", "australia", "APAC", "RBA", "AU", "Australia"),
    ("NZ", "New Zealand", "new-zealand", "APAC", "RBNZ", "NZ", "New Zealand"),
    ("JP", "Japan", "japan", "APAC", "BoJ", "JP", "Japan"),
    ("KR", "South Korea", "south-korea", "APAC", "BoK", "KR", "South Korea"),
    ("CN", "China", "china", "APAC", "PBoC", "CN", "China"),
    ("IN", "India", "india", "APAC", "RBI", "IN", "India"),
    ("MX", "Mexico", "mexico", "Latin America", "Banxico", "MX", "Mexico"),
    ("BR", "Brazil", "brazil", "Latin America", "BCB", "BR", "Brazil"),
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

HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "application/vnd.sdmx.data+csv;version=1.0.0, text/csv;q=0.9, text/html, */*;q=0.8",
}


def sanitize_err(msg: str) -> str:
    txt = str(msg or "")
    txt = re.sub(r"https?://\S+", "[redacted-url]", txt)
    txt = re.sub(r"(?:api_key|key|token)=[^&\s]+", "key=[redacted]", txt, flags=re.I)
    return txt[:220]


def time_left() -> float:
    return SCRIPT_BUDGET_SEC - (time.monotonic() - START_TS)


def load_json_dict(path: str, fallback: dict) -> dict:
    if not os.path.exists(path):
        return json.loads(json.dumps(fallback))
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else json.loads(json.dumps(fallback))
    except Exception:
        return json.loads(json.dumps(fallback))


def save_json_dict(path: str, payload: dict) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)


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


def _normalize_bis_period(raw_period: str) -> str | None:
    s = str(raw_period or "").strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}$", s):
        try:
            datetime.date.fromisoformat(s)
            return s
        except ValueError:
            return None
    if re.match(r"^\d{4}-\d{2}$", s):
        try:
            yr, mo = int(s[:4]), int(s[5:7])
            if mo == 12:
                last_day = datetime.date(yr, 12, 31)
            else:
                last_day = datetime.date(yr, mo + 1, 1) - datetime.timedelta(days=1)
            return last_day.isoformat()
        except ValueError:
            return None
    return None


def fetch_bis_series(bis_code: str, start_iso: str, errors: list[str]) -> tuple[dict[str, float], str]:
    last_err = ""
    for freq in ("D", "M"):
        series_key = f"{freq}.{bis_code}"
        url = f"{BIS_BASE_URL}/{series_key}"
        for attempt in range(2):
            try:
                resp = requests.get(
                    url,
                    params={"startPeriod": start_iso},
                    headers=HTTP_HEADERS,
                    timeout=(6, 15),
                )
                if resp.status_code == 404:
                    last_err = f"HTTP 404 for {series_key}"
                    break
                resp.raise_for_status()
                txt = resp.text or ""
                if not txt.strip() or "<html" in txt[:200].lower():
                    last_err = f"Empty/non-CSV response for {series_key}"
                    break
                reader = csv.DictReader(io.StringIO(txt))
                obs: dict[str, float] = {}
                for row in reader:
                    dt_iso = _normalize_bis_period(row.get("TIME_PERIOD") or row.get("time_period") or "")
                    raw_val = str(row.get("OBS_VALUE") or row.get("obs_value") or "").strip()
                    if not dt_iso or raw_val in ("", ".", "NaN", "None", "null"):
                        continue
                    try:
                        obs[dt_iso] = float(raw_val)
                    except ValueError:
                        continue
                if obs:
                    return obs, series_key
                last_err = f"Zero valid observations for {series_key}"
                break
            except Exception as exc:
                last_err = f"{series_key}: {sanitize_err(exc)}"
                if attempt == 0:
                    time.sleep(0.4)
    if last_err:
        errors.append(f"BIS {bis_code}: {last_err}")
    return {}, f"D.{bis_code}"


def build_bis_series_new_to_old(
    existing_obs_new_to_old: list[dict],
    fetched_obs: dict[str, float],
    wgb_latest_rate: float | None,
    wgb_date_iso: str,
    cutoff_iso: str,
    max_iso: str,
) -> list[dict]:
    """
    Build BIS observation series sorted NEW TO OLD, upfill missing older BIS dates
    from newer BIS values only (never from WGB), and append/place WGB latest rate at top
    for the current date.
    """
    bis_map: dict[str, float | None] = {}

    # Seed from prior BIS entries (excluding prior wgb_latest synthetic entries so BIS stays pure)
    for row in (existing_obs_new_to_old or []):
        if isinstance(row, dict) and isinstance(row.get("date"), str):
            if row.get("source") == "wgb_latest":
                continue
            d_s = row["date"]
            if cutoff_iso <= d_s <= max_iso:
                v = row.get("value")
                bis_map[d_s] = float(v) if v is not None else None

    # Update with fresh 400-day BIS observations if available
    for d_s, v in (fetched_obs or {}).items():
        if isinstance(d_s, str) and cutoff_iso <= d_s <= max_iso:
            try:
                datetime.date.fromisoformat(d_s)
                bis_map[d_s] = float(v)
            except ValueError:
                continue

    # Uphill within BIS data only (walk newest -> oldest)
    bis_dates_desc = sorted(bis_map.keys(), reverse=True)
    last_bis_val: float | None = None
    upfilled_bis: list[dict] = []

    for d_s in bis_dates_desc:
        val = bis_map[d_s]
        src = "bis"
        if val is not None:
            last_bis_val = float(val)
        elif last_bis_val is not None:
            val = last_bis_val
            src = "bis_upfilled"
        upfilled_bis.append({
            "date": d_s,
            "value": round(val, 4) if val is not None else None,
            "source": src,
        })

    # Append/place WGB latest policy rate at top as current date value
    if wgb_latest_rate is not None:
        wgb_row = {
            "date": wgb_date_iso,
            "value": round(float(wgb_latest_rate), 4),
            "source": "wgb_latest",
        }
        upfilled_bis = [r for r in upfilled_bis if r["date"] != wgb_date_iso]
        upfilled_bis.insert(0, wgb_row)

    return upfilled_bis


def compute_policy_stats_from_series(series_new_to_old: list[dict]) -> dict:
    valid_pts = [
        (r["date"], float(r["value"]))
        for r in (series_new_to_old or [])
        if isinstance(r, dict) and r.get("date") and r.get("value") is not None
    ]
    if not valid_pts:
        return {
            "current": None,
            "as_of": None,
            "chg_1m_bps": None,
            "chg_3m_bps": None,
            "chg_6m_bps": None,
            "chg_1y_bps": None,
        }

    latest_dt_str, latest_val = valid_pts[0]
    latest_dt = datetime.date.fromisoformat(latest_dt_str)

    def val_on_or_before_days(days_back: int) -> float | None:
        cutoff = latest_dt - datetime.timedelta(days=days_back)
        for d_s, v in valid_pts:
            if datetime.date.fromisoformat(d_s) <= cutoff:
                return v
        return None

    def diff_bps(ref: float | None) -> float | None:
        if ref is None:
            return None
        return round((latest_val - ref) * 100.0, 1)

    return {
        "current": round(latest_val, 4),
        "as_of": latest_dt_str,
        "chg_1m_bps": diff_bps(val_on_or_before_days(30)),
        "chg_3m_bps": diff_bps(val_on_or_before_days(91)),
        "chg_6m_bps": diff_bps(val_on_or_before_days(182)),
        "chg_1y_bps": diff_bps(val_on_or_before_days(365)),
    }


def parse_cb_rates_table(html_str: str) -> dict[str, dict]:
    soup = BeautifulSoup(html_str, "html.parser")
    out: dict[str, dict] = {}
    for tbl in soup.find_all("table"):
        hdr_txt = clean_txt(tbl.get_text(" ")).lower()
        if "central bank rate" not in hdr_txt and "rate" not in hdr_txt:
            continue
        tbody = tbl.find("tbody") or tbl
        for tr in tbody.find_all("tr"):
            cells = [clean_txt(td.get_text()) for td in tr.find_all("td")]
            if len(cells) < 2:
                continue
            c_idx = next((i for i, c in enumerate(cells) if c and parse_float(c) is None and not c.endswith("%")), None)
            if c_idx is None:
                continue
            c_name = cells[c_idx].lower()
            rate_val = None
            for i in range(c_idx + 1, len(cells)):
                f_v = parse_float(cells[i])
                if f_v is not None:
                    rate_val = f_v
                    break
            if c_name and rate_val is not None:
                out[c_name] = {"rate_pct": rate_val}
        if out:
            break
    return out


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


def run_wgb_rates_fetch() -> dict:
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    ist_now = now_utc.astimezone(IST)
    ist_str = ist_now.strftime("%d %b %Y, %I:%M %p IST")
    today_ist_iso = ist_now.date().isoformat()
    max_iso = max(now_utc.date().isoformat(), today_ist_iso)
    cutoff_iso = (now_utc.date() - datetime.timedelta(days=POLICY_RETENTION_DAYS)).isoformat()
    errors: list[str] = []

    prev_store = load_json_dict(WGB_HISTORY_FILE, {})
    prev_latest = prev_store.get("latest_fallback") if isinstance(prev_store.get("latest_fallback"), dict) else {}
    prev_countries = prev_latest.get("countries") if isinstance(prev_latest.get("countries"), dict) else {}
    prev_10y = prev_latest.get("latest_10y") if isinstance(prev_latest.get("latest_10y"), dict) else {}
    prev_cds = prev_latest.get("latest_cds") if isinstance(prev_latest.get("latest_cds"), dict) else {}
    prev_bis_merged = (prev_store.get("bis_merged") or {}).get("series") or {}

    countries_out: dict[str, dict] = {}
    latest_10y_out: dict[str, dict] = {}
    latest_cds_out: dict[str, dict] = {}
    cds_by_country: dict[str, dict] = {}
    cb_rates_by_country: dict[str, dict] = {}

    ok_10y = 0
    ok_cds = 0
    ok_pd = 0

    cds_wait_js = """() => {
        const cells = Array.from(document.querySelectorAll('table td'));
        return cells.some(td => /united states/i.test(td.innerText)) &&
               cells.filter(td => /^\\d+\\.\\d+$/.test(td.innerText.trim())).length >= 5;
    }"""

    cb_wait_js = """() => {
        const cells = Array.from(document.querySelectorAll('table td'));
        return cells.some(td => /united states/i.test(td.innerText)) &&
               cells.filter(td => /%/.test(td.innerText)).length >= 5;
    }"""

    country_wait_js = """() => {
        const rows = Array.from(document.querySelectorAll('table tr'));
        return rows.some(r => /10\\s*years?/i.test(r.innerText) && /\\d+\\.\\d+%/.test(r.innerText));
    }"""

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(
                user_agent=HTTP_HEADERS["User-Agent"],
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
                cb_html = _goto_and_wait(page, WGB_CB_RATES_URL, cb_wait_js, attempts=2)
                cb_rates_by_country = parse_cb_rates_table(cb_html)
            except Exception as exc:
                errors.append(f"wgb-central-bank-rates: {sanitize_err(exc)}")

            try:
                cds_html = _goto_and_wait(page, WGB_CDS_URL, cds_wait_js, attempts=2)
                cds_by_country = parse_cds_table(cds_html)
            except Exception as exc:
                errors.append(f"wgb-sovereign-cds: {sanitize_err(exc)}")

            for code, country_name, slug, region, _, _, _ in SOVEREIGN_SPECS:
                if not slug:
                    continue
                if (time.monotonic() - START_TS) > (SCRIPT_BUDGET_SEC - 15):
                    errors.append(f"Stopped at {slug}: time budget reached")
                    break

                url = WGB_COUNTRY_URL_TMPL.format(slug=slug)
                try:
                    c_html = _goto_and_wait(page, url, country_wait_js, attempts=2)
                    rec = parse_rendered_country(c_html, code, country_name, slug, region)
                    rec["fetched_at_ist"] = ist_str

                    cds_row = cds_by_country.get(country_name.lower())
                    if cds_row:
                        if cds_row.get("sp_rating") and cds_row["sp_rating"] != "--":
                            rec["sp_rating"] = cds_row["sp_rating"]
                        if cds_row.get("cds_5y_bp") is not None:
                            rec["cds_5y_bp"] = cds_row["cds_5y_bp"]
                        if cds_row.get("cds_var_1m_pct") is not None:
                            rec["cds_var_1m_pct"] = cds_row["cds_var_1m_pct"]
                        if cds_row.get("cds_var_6m_pct") is not None:
                            rec["cds_var_6m_pct"] = cds_row["cds_var_6m_pct"]
                        if cds_row.get("cds_pd_pct") is not None:
                            rec["cds_pd_pct"] = cds_row["cds_pd_pct"]
                        if rec["as_of_wgb"] == "--" and cds_row.get("cds_as_of"):
                            rec["as_of_wgb"] = cds_row["cds_as_of"]

                    # Fallback to prior country record fields if scrape missed anything
                    prior_c = prev_countries.get(country_name) if isinstance(prev_countries.get(country_name), dict) else {}
                    if rec["yield_10y_pct"] is None and prior_c.get("yield_10y_pct") is not None:
                        rec["yield_10y_pct"] = prior_c["yield_10y_pct"]
                        rec["y10_chg_1m_bp"] = prior_c.get("y10_chg_1m_bp")
                        rec["y10_chg_6m_bp"] = prior_c.get("y10_chg_6m_bp")
                        rec["y10_chg_12m_bp"] = prior_c.get("y10_chg_12m_bp")
                        if rec["as_of_wgb"] == "--":
                            rec["as_of_wgb"] = prior_c.get("as_of_wgb") or "--"
                    if not rec["curve"] and isinstance(prior_c.get("curve"), list):
                        rec["curve"] = prior_c["curve"]
                    if rec["sp_rating"] == "--" and prior_c.get("sp_rating"):
                        rec["sp_rating"] = prior_c["sp_rating"]
                    if rec["cds_5y_bp"] is None and prior_c.get("cds_5y_bp") is not None:
                        rec["cds_5y_bp"] = prior_c["cds_5y_bp"]
                        rec["cds_var_1m_pct"] = prior_c.get("cds_var_1m_pct")
                        rec["cds_var_6m_pct"] = prior_c.get("cds_var_6m_pct")
                        rec["cds_pd_pct"] = prior_c.get("cds_pd_pct")

                    if rec["yield_10y_pct"] is not None:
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
                    elif isinstance(prev_10y.get(code), dict):
                        latest_10y_out[code] = prev_10y[code]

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
                    elif isinstance(prev_cds.get(code), dict):
                        latest_cds_out[code] = prev_cds[code]

                    countries_out[country_name] = rec
                except Exception as exc:
                    errors.append(f"{slug}: {sanitize_err(exc)}")
                    if isinstance(prev_countries.get(country_name), dict):
                        countries_out[country_name] = prev_countries[country_name]
                        if code in prev_10y:
                            latest_10y_out[code] = prev_10y[code]
                        if code in prev_cds:
                            latest_cds_out[code] = prev_cds[code]

            browser.close()
    except Exception as exc:
        errors.append(f"playwright-init: {sanitize_err(exc)}")
        countries_out = dict(prev_countries)
        latest_10y_out = dict(prev_10y)
        latest_cds_out = dict(prev_cds)

    # Always fetch 400-day BIS policy rate series; fall back to existing data on error
    fetched_bis_by_code: dict[str, tuple[dict[str, float], str]] = {}
    bis_ok = 0
    for bis_c in sorted({s[5] for s in SOVEREIGN_SPECS}):
        if time_left() < 15:
            errors.append(f"BIS paused at {bis_c}: time budget")
            break
        obs_map, s_key = fetch_bis_series(bis_c, cutoff_iso, errors)
        fetched_bis_by_code[bis_c] = (obs_map, s_key)
        if obs_map:
            bis_ok += 1
        time.sleep(BIS_SLEEP_SEC)

    xm_wgb_rate = None
    for lookup_key in ("euro area", "european central bank", "europe", "germany"):
        if lookup_key in cb_rates_by_country:
            xm_wgb_rate = cb_rates_by_country[lookup_key].get("rate_pct")
            break

    bis_merged_series: dict[str, dict] = {}
    bis_snapshot_rows: list[dict] = []
    euro_aliases: dict[str, dict] = {}
    xm_snap_row: dict | None = None

    for code, country_name, _, region, cb_name, bis_c, wgb_cb_name in SOVEREIGN_SPECS:
        prev_entry = prev_bis_merged.get(code) if isinstance(prev_bis_merged.get(code), dict) else {}
        prev_n2o = prev_entry.get("series_new_to_old") if isinstance(prev_entry.get("series_new_to_old"), list) else []

        wgb_cb_hit = cb_rates_by_country.get(str(wgb_cb_name or "").lower())
        wgb_rate_val = wgb_cb_hit.get("rate_pct") if isinstance(wgb_cb_hit, dict) else None
        if wgb_rate_val is None and code in ("XM", *EURO_AREA_MEMBER_CODES):
            wgb_rate_val = xm_wgb_rate
        if wgb_rate_val is None and prev_entry.get("wgb_latest_policy_rate") is not None:
            wgb_rate_val = prev_entry["wgb_latest_policy_rate"]

        fetched_obs, used_key = fetched_bis_by_code.get(bis_c, ({}, f"D.{bis_c}"))
        if not fetched_obs and prev_entry.get("series_key"):
            used_key = prev_entry["series_key"]

        merged_n2o = build_bis_series_new_to_old(
            existing_obs_new_to_old=prev_n2o,
            fetched_obs=fetched_obs,
            wgb_latest_rate=wgb_rate_val,
            wgb_date_iso=today_ist_iso,
            cutoff_iso=cutoff_iso,
            max_iso=max_iso,
        )

        # If both fresh BIS and prior series are empty, fall back to prior entry as-is
        if not merged_n2o and prev_n2o:
            merged_n2o = prev_n2o

        st = compute_policy_stats_from_series(merged_n2o)

        bis_merged_series[code] = {
            "code": code,
            "country": country_name,
            "central_bank": cb_name,
            "region": region,
            "bis_code": bis_c,
            "series_key": used_key,
            "wgb_latest_policy_rate": wgb_rate_val,
            "wgb_latest_as_of": today_ist_iso if wgb_rate_val is not None else prev_entry.get("wgb_latest_as_of"),
            "series_new_to_old": merged_n2o,
        }

        snap_row = {
            "code": code,
            "country": country_name,
            "central_bank": cb_name,
            "region": region,
            "series_key": used_key,
            **st,
        }
        bis_snapshot_rows.append(snap_row)
        if code == "XM":
            xm_snap_row = dict(snap_row)

    if xm_snap_row:
        member_names = {"DE": "Germany", "FR": "France", "IT": "Italy"}
        for m_code in EURO_AREA_MEMBER_CODES:
            euro_aliases[m_code] = {
                **xm_snap_row,
                "code": m_code,
                "country": member_names[m_code],
                "central_bank": "ECB (XM)",
                "policy_source": "WGB_LATEST+BIS:XM",
            }

    by_region: dict[str, list[dict]] = {r: [] for r in REGION_ORDER}
    for _, country_name, _, region, _, _, _ in sorted(SOVEREIGN_SPECS, key=lambda x: x[1].lower()):
        if country_name in countries_out:
            by_region.setdefault(region, []).append(countries_out[country_name])

    bis_as_of_dates = [r["as_of"] for r in bis_snapshot_rows if r.get("as_of")]
    common_as_of = max(bis_as_of_dates) if bis_as_of_dates else None

    payload = {
        "meta": {
            "source": "wgb_and_bis_merged",
            "mode": "wgb_latest_plus_400d_bis_upfilled",
            "retention_days": POLICY_RETENTION_DAYS,
            "euro_area_member_codes": EURO_AREA_MEMBER_CODES,
            "last_updated_ist": ist_str,
            "last_updated_utc": now_utc.isoformat(),
            "common_as_of": common_as_of,
            "diagnostics": {
                "sovereigns_requested": len(SOVEREIGN_SPECS),
                "wgb_cb_rates_parsed": len(cb_rates_by_country),
                "wgb_10y_ok": ok_10y,
                "wgb_cds_5y_ok": ok_cds,
                "wgb_cds_pd_ok": ok_pd,
                "bis_series_ok": bis_ok,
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
        "bis_merged": {
            "common_as_of": common_as_of,
            "series": bis_merged_series,
            "latest_snapshot": bis_snapshot_rows,
            "euro_area_member_policy": euro_aliases,
        },
    }

    save_json_dict(WGB_HISTORY_FILE, payload)
    print(
        f"Wrote {WGB_HISTORY_FILE}: 10y={ok_10y}, cds={ok_cds}, pd={ok_pd}, "
        f"bis_ok={bis_ok}, errors={len(errors)}"
    )
    return payload


if __name__ == "__main__":
    run_wgb_rates_fetch()
