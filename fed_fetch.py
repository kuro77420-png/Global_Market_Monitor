import datetime
import json
import os
import re
import time
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

import requests

IST = ZoneInfo("Asia/Kolkata")
START_TS = time.monotonic()
SCRIPT_BUDGET_SEC = 240.0

FED_HISTORY_FILE = "fed_history.json"
UST_CURRENT_MONTH_XML_URL = (
    "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
    "current-month/par-yield-curve/view-xml/current-month.xml"
)
UST_ARCHIVE_XML_TMPL = (
    "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
    "daily-treasury-rate-archives/par-yield-curve-render-{year}.xml"
)
FRED_API_OBS_URL = "https://api.stlouisfed.org/fred/series/observations"
FRED_CSV_FALLBACK_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv"

HTTP_SLEEP_SEC = 0.2

UST_TENOR_FIELDS = [
    ("1M", "BC_1MONTH"),
    ("2M", "BC_2MONTH"),
    ("3M", "BC_3MONTH"),
    ("6M", "BC_6MONTH"),
    ("1Y", "BC_1YEAR"),
    ("2Y", "BC_2YEAR"),
    ("3Y", "BC_3YEAR"),
    ("5Y", "BC_5YEAR"),
    ("7Y", "BC_7YEAR"),
    ("10Y", "BC_10YEAR"),
    ("20Y", "BC_20YEAR"),
    ("30Y", "BC_30YEAR"),
]

FRED_SERIES = [
    ("BAMLC0A0CM", "US Corporate IG", "Broad", "US Corporate IG OAS"),
    ("BAMLC0A1CAAA", "US Corporate IG", "Rating Tier", "US IG AAA OAS"),
    ("BAMLC0A2CAA", "US Corporate IG", "Rating Tier", "US IG AA OAS"),
    ("BAMLC0A3CA", "US Corporate IG", "Rating Tier", "US IG A OAS"),
    ("BAMLC0A4CBBB", "US Corporate IG", "Rating Tier", "US IG BBB OAS"),
    ("BAMLH0A0HYM2", "US Corporate HY", "Broad", "US High Yield OAS"),
    ("BAMLH0A1HYBB", "US Corporate HY", "Rating Tier", "US HY BB OAS"),
    ("BAMLH0A2HYB", "US Corporate HY", "Rating Tier", "US HY Single-B OAS"),
    ("BAMLH0A3HYC", "US Corporate HY", "Rating Tier", "US HY CCC & Lower OAS"),
    ("BAMLHE00EHYIOAS", "Global & EM Corporate Plus", "Developed Non-US", "Euro High Yield OAS"),
    ("BAMLEMCBPIOAS", "Global & EM Corporate Plus", "EM Broad & Tier", "EM Corporate Plus OAS"),
    ("BAMLEMIBHGCRPIOAS", "Global & EM Corporate Plus", "EM Broad & Tier", "EM High Grade Corp Plus OAS"),
    ("BAMLEMHBHYCRPIOAS", "Global & EM Corporate Plus", "EM Broad & Tier", "EM High Yield Corp Plus OAS"),
    ("BAMLEMEBCRPIEOAS", "Global & EM Corporate Plus", "EM Region", "Euro EM Corporate Plus OAS"),
    ("BAMLEMRECRPIEMEAOAS", "Global & EM Corporate Plus", "EM Region", "EMEA EM Corporate Plus OAS"),
    ("BAMLEMRACRPIASIAOAS", "Global & EM Corporate Plus", "EM Region", "Asia EM Corporate Plus OAS"),
    ("BAMLEMRLCRPILAOAS", "Global & EM Corporate Plus", "EM Region", "Latin America EM Corporate Plus OAS"),
    ("SOFR", "Funding & Breakevens", "Money Market", "SOFR (Overnight Repo)"),
    ("DFF", "Funding & Breakevens", "Policy & Money Market", "Effective Fed Funds Rate (DFF)"),
    ("DGS1", "Funding & Breakevens", "Treasury Constant Maturity", "1-Year Treasury Yield (DGS1)"),
    ("T5YIE", "Funding & Breakevens", "Breakeven Inflation", "5-Year Breakeven Inflation Rate"),
    ("T10YIE", "Funding & Breakevens", "Breakeven Inflation", "10-Year Breakeven Inflation Rate"),
    ("DFII10", "Funding & Breakevens", "Real Yields", "10-Year TIPS Real Yield"),
    ("WALCL", "Funding & Breakevens", "Liquidity", "Fed Total Assets (WALCL)"),
    ("RRPONTSYD", "Funding & Breakevens", "Liquidity", "Overnight Reverse Repo (RRPONTSYD)"),
]

HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, application/xml, text/xml, text/csv, */*;q=0.8",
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


def normalize_date_map(by_date: dict, max_iso: str) -> dict:
    """Keep all valid observations up to max_iso; never delete older historical years."""
    cleaned = {}
    for dt_str, val in (by_date or {}).items():
        if not isinstance(dt_str, str) or dt_str > max_iso:
            continue
        try:
            datetime.date.fromisoformat(dt_str)
            cleaned[dt_str] = float(val)
        except (ValueError, TypeError):
            continue
    return dict(sorted(cleaned.items()))

SEED_START_DATE = "2024-01-01"  # Add near your top constants

def compute_window_start_iso(now_date: datetime.date, seed_history: bool) -> str:
    """Seed mode fetches from 2024-01-01; normal mode fetches current calendar year."""
    if seed_history:
        return SEED_START_DATE
    return datetime.date(now_date.year, 1, 1).isoformat()
    
def _parse_ust_xml_text(xml_text: str, max_iso: str) -> dict[str, dict[str, float]]:
    by_tenor: dict[str, dict[str, float]] = {t: {} for t, _ in UST_TENOR_FIELDS}
    if not xml_text or "<html" in xml_text[:200].lower():
        return by_tenor
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return by_tenor

    ns = {
        "atom": "http://www.w3.org/2005/Atom",
        "m": "http://schemas.microsoft.com/ado/2007/08/dataservices/metadata",
        "d": "http://schemas.microsoft.com/ado/2007/08/dataservices",
    }
    entries = root.findall(".//atom:entry", ns) or root.findall(".//{http://www.w3.org/2005/Atom}entry")
    for entry in entries:
        props = entry.find(".//m:properties", ns) or entry.find(
            ".//{http://schemas.microsoft.com/ado/2007/08/dataservices/metadata}properties"
        )
        if props is None:
            continue
        dt_el = props.find("d:NEW_DATE", ns) or props.find(
            "{http://schemas.microsoft.com/ado/2007/08/dataservices}NEW_DATE"
        )
        if dt_el is None or not dt_el.text:
            continue
        dt_iso = str(dt_el.text).strip()[:10]
        if dt_iso > max_iso:
            continue
        try:
            datetime.date.fromisoformat(dt_iso)
        except ValueError:
            continue

        for tenor, field_name in UST_TENOR_FIELDS:
            val_el = props.find(f"d:{field_name}", ns) or props.find(
                f"{{http://schemas.microsoft.com/ado/2007/08/dataservices}}{field_name}"
            )
            if val_el is not None and val_el.text not in (None, "", "N/A"):
                try:
                    by_tenor[tenor][dt_iso] = float(val_el.text.strip())
                except ValueError:
                    continue
    return by_tenor


def fetch_ust_par_observations(years: list[int], max_iso: str, errors: list[str]) -> dict[str, dict[str, float]]:
    merged: dict[str, dict[str, float]] = {t: {} for t, _ in UST_TENOR_FIELDS}
    current_yr = datetime.date.fromisoformat(max_iso).year
    current_yr_ok = False

    for yr in years:
        if time_left() < 15:
            errors.append(f"UST XML paused at {yr}: time budget")
            break
        url = UST_ARCHIVE_XML_TMPL.format(year=yr)
        try:
            resp = requests.get(url, headers=HTTP_HEADERS, timeout=(10, 25))
            resp.raise_for_status()
            parsed = _parse_ust_xml_text(resp.text or "", max_iso)
            has_rows = any(bool(obs) for obs in parsed.values())
            for t, obs in parsed.items():
                merged[t].update(obs)
            if yr == current_yr and has_rows:
                current_yr_ok = True
        except Exception as exc:
            errors.append(f"UST XML {yr}: {sanitize_err(exc)}")
        time.sleep(HTTP_SLEEP_SEC)

    # Skip current-month.xml when yearly archive succeeded to avoid redundant pull; use only as fallback
    if not current_yr_ok and time_left() >= 10:
        try:
            resp = requests.get(UST_CURRENT_MONTH_XML_URL, headers=HTTP_HEADERS, timeout=(10, 25))
            resp.raise_for_status()
            parsed_cur = _parse_ust_xml_text(resp.text or "", max_iso)
            for t, obs in parsed_cur.items():
                merged[t].update(obs)
        except Exception as exc:
            errors.append(f"UST current-month XML fallback: {sanitize_err(exc)}")

    return merged


def fetch_fred_series_obs(
    series_id: str,
    start_iso: str,
    max_iso: str,
    api_key: str,
    errors: list[str],
) -> dict[str, float]:
    obs: dict[str, float] = {}
    try:
        if api_key:
            params = {
                "series_id": series_id,
                "api_key": api_key,
                "file_type": "json",
                "observation_start": start_iso,
                "observation_end": max_iso,
            }
            resp = requests.get(FRED_API_OBS_URL, params=params, headers=HTTP_HEADERS, timeout=(10, 25))
            resp.raise_for_status()
            payload = resp.json()
            for row in (payload.get("observations") or []):
                dt_iso = str(row.get("date") or "").strip()
                raw_v = str(row.get("value") or "").strip()
                if not dt_iso or dt_iso > max_iso or raw_v in ("", ".", "NaN", "None", "null"):
                    continue
                try:
                    datetime.date.fromisoformat(dt_iso)
                    obs[dt_iso] = float(raw_v)
                except ValueError:
                    continue
        else:
            params = {"id": series_id, "cosd": start_iso}
            resp = requests.get(FRED_CSV_FALLBACK_URL, params=params, headers=HTTP_HEADERS, timeout=(10, 25))
            resp.raise_for_status()
            txt = resp.text or ""
            if "<html" in txt[:200].lower():
                errors.append(f"FRED {series_id}: unexpected HTML response")
                return obs
            for line in txt.splitlines()[1:]:
                parts = line.strip().split(",")
                if len(parts) < 2:
                    continue
                dt_iso, raw_v = parts[0].strip(), parts[1].strip()
                if not dt_iso or dt_iso > max_iso or raw_v in ("", ".", "NaN", "None"):
                    continue
                try:
                    datetime.date.fromisoformat(dt_iso)
                    obs[dt_iso] = float(raw_v)
                except ValueError:
                    continue
    except Exception as exc:
        errors.append(f"FRED {series_id}: {sanitize_err(exc)}")
    return dict(sorted(obs.items()))


def run_fed_fetch(seed_history: bool = False) -> dict:
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    ist_str = now_utc.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST")
    max_iso = now_utc.date().isoformat()
    seed_start_iso = compute_window_start_iso(now_utc.date(), seed_history=True)
    recent_start_iso = compute_window_start_iso(now_utc.date(), seed_history=False)
    fred_api_key = os.environ.get("FRED_API_KEY", "").strip()
    errors: list[str] = []

    store = load_json_dict(FED_HISTORY_FILE, {
        "meta": {
            "source": "ust_par_and_fred_api",
            "created_at_ist": ist_str,
            "last_updated_ist": ist_str,
            "retention_policy": "preserve_all_historical_years",
        },
        "ust_par": {"tenors": {}},
        "fred": {"series": {}},
    })
    store.setdefault("meta", {})
    store["meta"].setdefault("created_at_ist", ist_str)
    store["meta"].pop("retention_days", None)
    store["meta"]["retention_policy"] = "preserve_all_historical_years"

    tenors_store = store.setdefault("ust_par", {}).setdefault("tenors", {})
    has_existing_ust = any(
        bool((tenors_store.get(t) or {}).get("observations")) for t, _ in UST_TENOR_FIELDS
    )
    ust_start_iso = seed_start_iso if (seed_history or not has_existing_ust) else recent_start_iso
    start_yr = datetime.date.fromisoformat(ust_start_iso).year
    years = list(range(start_yr, now_utc.date().year + 1))

    fetched_tenors = fetch_ust_par_observations(years, max_iso, errors)
    ust_ok = 0
    for tenor, _ in UST_TENOR_FIELDS:
        t_entry = tenors_store.setdefault(tenor, {"label": tenor, "source": "us_treasury_par_curve", "observations": {}})
        obs = t_entry.setdefault("observations", {})
        if fetched_tenors.get(tenor):
            obs.update(fetched_tenors[tenor])
        t_entry["observations"] = normalize_date_map(obs, max_iso)
        if t_entry["observations"]:
            ust_ok += 1

    fred_store = store.setdefault("fred", {}).setdefault("series", {})
    fred_ok = 0
    for sid, grp, sub_grp, label in FRED_SERIES:
        if time_left() < 12:
            errors.append(f"FRED paused at {sid}: time budget")
            break
        s_entry = fred_store.setdefault(
            sid,
            {"group": grp, "sub_group": sub_grp, "label": label, "observations": {}},
        )
        s_entry["group"] = grp
        s_entry["sub_group"] = sub_grp
        s_entry["label"] = label
        obs = s_entry.setdefault("observations", {})

        pull_start = seed_start_iso if (seed_history or not obs) else recent_start_iso
        fetched_obs = fetch_fred_series_obs(sid, pull_start, max_iso, fred_api_key, errors)
        if fetched_obs:
            obs.update(fetched_obs)
        s_entry["observations"] = normalize_date_map(obs, max_iso)
        if s_entry["observations"]:
            fred_ok += 1
        time.sleep(HTTP_SLEEP_SEC)

    store["meta"]["last_updated_ist"] = ist_str
    store["meta"]["last_updated_utc"] = now_utc.isoformat()
    store["meta"]["used_fred_api"] = bool(fred_api_key)
    store["meta"]["diagnostics"] = {
        "ust_tenors_ok": ust_ok,
        "fred_series_ok": fred_ok,
        "seed_history": seed_history,
        "used_fred_api": bool(fred_api_key),
        "pull_start": ust_start_iso,
        "errors": errors,
        "elapsed_sec": round(time.monotonic() - START_TS, 1),
    }

    save_json_dict(FED_HISTORY_FILE, store)
    print(
        f"Wrote {FED_HISTORY_FILE}: ust_ok={ust_ok}/{len(UST_TENOR_FIELDS)}, "
        f"fred_ok={fred_ok}/{len(FRED_SERIES)}, api={bool(fred_api_key)}, errors={len(errors)}"
    )
    return store


def main() -> None:
    seed_mode = os.environ.get("SEED_HISTORY", "false").strip().lower() in ("1", "true", "yes")
    run_fed_fetch(seed_history=seed_mode)


if __name__ == "__main__":
    main()
