import datetime
import io
import json
import os
import re
import time
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

import requests

IST = ZoneInfo("Asia/Kolkata")
START_TS = time.monotonic()
SCRIPT_BUDGET_SEC = 180.0

FED_HISTORY_FILE = "fed_history.json"
UST_BASE_URL = "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml"
FRED_CSV_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv"

MARKET_RETENTION_DAYS = 730
INCREMENTAL_LOOKBACK_DAYS = 45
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
    ("BAMLC0A0CM", "US Corporate IG OAS"),
    ("BAMLC0A1CAAA", "US IG AAA OAS"),
    ("BAMLC0A2CAA", "US IG AA OAS"),
    ("BAMLC0A3CA", "US IG A OAS"),
    ("BAMLC0A4CBBB", "US IG BBB OAS"),
    ("BAMLH0A0HYM2", "US High Yield OAS"),
    ("BAMLH0A1HYBB", "US HY BB OAS"),
    ("BAMLH0A2HYB", "US HY Single-B OAS"),
    ("BAMLH0A3HYC", "US HY CCC & Lower OAS"),
    ("BAMLHE00EHYIOAS", "Euro High Yield OAS"),
    ("BAMLEMEBCRPIEOAS", "Euro EM Corporate Plus OAS"),
    ("BAMLEMCBPIOAS", "EM Corporate Plus OAS"),
    ("SOFR", "Secured Overnight Financing Rate"),
    ("T5YIE", "5-Year Breakeven Inflation Rate"),
    ("T10YIE", "10-Year Breakeven Inflation Rate"),
    ("DFII10", "10-Year TIPS Real Yield"),
]

HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "application/xml, text/xml, text/csv, */*;q=0.8",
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


def prune_date_map(by_date: dict, cutoff_iso: str, max_iso: str) -> dict:
    cleaned = {}
    for dt_str, val in (by_date or {}).items():
        if not isinstance(dt_str, str) or dt_str < cutoff_iso or dt_str > max_iso:
            continue
        try:
            datetime.date.fromisoformat(dt_str)
            cleaned[dt_str] = float(val)
        except (ValueError, TypeError):
            continue
    return dict(sorted(cleaned.items()))


def _parse_ust_xml_text(xml_text: str, cutoff_iso: str, max_iso: str) -> dict[str, dict[str, float]]:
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
        props = entry.find(".//m:properties", ns) or entry.find(".//{http://schemas.microsoft.com/ado/2007/08/dataservices/metadata}properties")
        if props is None:
            continue
        dt_el = props.find("d:NEW_DATE", ns) or props.find("{http://schemas.microsoft.com/ado/2007/08/dataservices}NEW_DATE")
        if dt_el is None or not dt_el.text:
            continue
        dt_iso = str(dt_el.text).strip()[:10]
        if dt_iso < cutoff_iso or dt_iso > max_iso:
            continue
        try:
            datetime.date.fromisoformat(dt_iso)
        except ValueError:
            continue

        for tenor, field_name in UST_TENOR_FIELDS:
            val_el = props.find(f"d:{field_name}", ns) or props.find(f"{{http://schemas.microsoft.com/ado/2007/08/dataservices}}{field_name}")
            if val_el is not None and val_el.text not in (None, "", "N/A"):
                try:
                    by_tenor[tenor][dt_iso] = float(val_el.text.strip())
                except ValueError:
                    continue
    return by_tenor


def fetch_ust_par_observations(years: list[int], cutoff_iso: str, max_iso: str, errors: list[str]) -> dict[str, dict[str, float]]:
    merged: dict[str, dict[str, float]] = {t: {} for t, _ in UST_TENOR_FIELDS}
    for yr in years:
        if time_left() < 15:
            errors.append(f"UST XML paused at {yr}: time budget")
            break
        params = {
            "field_tdr_date_value_month": f"{yr:04d}01",
            "count": "1200",
        }
        try:
            resp = requests.get(UST_BASE_URL, params=params, headers=HTTP_HEADERS, timeout=(8, 20))
            resp.raise_for_status()
            parsed = _parse_ust_xml_text(resp.text or "", cutoff_iso, max_iso)
            for t, obs in parsed.items():
                merged[t].update(obs)
        except Exception as exc:
            errors.append(f"UST XML {yr}: {sanitize_err(exc)}")
        time.sleep(HTTP_SLEEP_SEC)
    return merged


def fetch_fred_series_obs(series_id: str, start_iso: str, cutoff_iso: str, max_iso: str, errors: list[str]) -> dict[str, float]:
    obs: dict[str, float] = {}
    params = {"id": series_id, "cosd": start_iso}
    try:
        resp = requests.get(FRED_CSV_URL, params=params, headers=HTTP_HEADERS, timeout=(8, 20))
        resp.raise_for_status()
        txt = resp.text or ""
        if "<html" in txt[:200].lower():
            errors.append(f"FRED {series_id}: unexpected HTML response")
            return obs
        lines = txt.splitlines()
        if len(lines) < 2:
            return obs
        for line in lines[1:]:
            parts = line.strip().split(",")
            if len(parts) < 2:
                continue
            dt_iso, raw_v = parts[0].strip(), parts[1].strip()
            if dt_iso < cutoff_iso or dt_iso > max_iso or raw_v in ("", ".", "NaN", "None"):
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
    retention_cutoff_iso = (now_utc.date() - datetime.timedelta(days=MARKET_RETENTION_DAYS)).isoformat()
    pull_start_iso = (
        retention_cutoff_iso
        if seed_history
        else (now_utc.date() - datetime.timedelta(days=INCREMENTAL_LOOKBACK_DAYS)).isoformat()
    )
    errors: list[str] = []

    store = load_json_dict(FED_HISTORY_FILE, {
        "meta": {
            "source": "ust_par_and_fred",
            "created_at_ist": ist_str,
            "last_updated_ist": ist_str,
            "retention_days": MARKET_RETENTION_DAYS,
        },
        "ust_par": {"tenors": {}},
        "fred": {"series": {}},
    })
    store.setdefault("meta", {})
    store["meta"].setdefault("created_at_ist", ist_str)
    store["meta"]["retention_days"] = MARKET_RETENTION_DAYS

    tenors_store = store.setdefault("ust_par", {}).setdefault("tenors", {})
    start_yr = datetime.date.fromisoformat(pull_start_iso).year
    years = list(range(start_yr, now_utc.date().year + 1))
    fetched_tenors = fetch_ust_par_observations(years, retention_cutoff_iso, max_iso, errors)

    ust_ok = 0
    for tenor, _ in UST_TENOR_FIELDS:
        t_entry = tenors_store.setdefault(tenor, {"observations": {}})
        obs = t_entry.setdefault("observations", {})
        if fetched_tenors.get(tenor):
            obs.update(fetched_tenors[tenor])
        t_entry["observations"] = prune_date_map(obs, retention_cutoff_iso, max_iso)
        if t_entry["observations"]:
            ust_ok += 1

    fred_store = store.setdefault("fred", {}).setdefault("series", {})
    fred_ok = 0
    for sid, label in FRED_SERIES:
        if time_left() < 12:
            errors.append(f"FRED paused at {sid}: time budget")
            break
        s_entry = fred_store.setdefault(sid, {"label": label, "observations": {}})
        s_entry["label"] = label
        obs = s_entry.setdefault("observations", {})
        fetched_obs = fetch_fred_series_obs(sid, pull_start_iso, retention_cutoff_iso, max_iso, errors)
        if fetched_obs:
            obs.update(fetched_obs)
            fred_ok += 1
        s_entry["observations"] = prune_date_map(obs, retention_cutoff_iso, max_iso)
        time.sleep(HTTP_SLEEP_SEC)

    store["meta"]["last_updated_ist"] = ist_str
    store["meta"]["last_updated_utc"] = now_utc.isoformat()
    store["meta"]["diagnostics"] = {
        "ust_tenors_ok": ust_ok,
        "fred_series_ok": fred_ok,
        "seed_history": seed_history,
        "errors": errors,
        "elapsed_sec": round(time.monotonic() - START_TS, 1),
    }

    save_json_dict(FED_HISTORY_FILE, store)
    print(f"Wrote {FED_HISTORY_FILE}: ust_ok={ust_ok}/{len(UST_TENOR_FIELDS)}, fred_ok={fred_ok}/{len(FRED_SERIES)}, errors={len(errors)}")
    return store


def main() -> None:
    seed_mode = os.environ.get("SEED_HISTORY", "").strip().lower() in ("1", "true", "yes")
    run_fed_fetch(seed_history=seed_mode)


if __name__ == "__main__":
    main()
