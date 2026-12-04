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
SCRIPT_BUDGET_SEC = 180.0

FED_HISTORY_FILE = "fed_history.json"

MARKET_RETENTION_DAYS = 730
INCREMENTAL_LOOKBACK_DAYS = 45
HISTORY_SEED_YEARS = (2024, 2025, 2026)

FRED_OBS_URL = "https://api.stlouisfed.org/fred/series/observations"
FRED_SLEEP_SEC = 0.25

TREASURY_YEAR_XML_URL_TMPL = (
    "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
    "daily-treasury-rate-archives/par-yield-curve-rates-{year}.xml"
)
TREASURY_CURRENT_MONTH_XML_URL = (
    "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
    "current-month/par-yield-curve/xml/current-month.xml"
)

TREASURY_TENOR_TAGS = {
    "1M": ("BC_1MONTH",),
    "2M": ("BC_2MONTH",),
    "3M": ("BC_3MONTH",),
    "6M": ("BC_6MONTH",),
    "1Y": ("BC_1YEAR",),
    "2Y": ("BC_2YEAR",),
    "3Y": ("BC_3YEAR",),
    "5Y": ("BC_5YEAR",),
    "7Y": ("BC_7YEAR",),
    "10Y": ("BC_10YEAR",),
    "20Y": ("BC_20YEAR",),
    "30Y": ("BC_30YEAR",),
}

FRED_SERIES = {
    "credit": {
        "us_ig_oas": "BAMLC0A0CM",
        "us_aaa_oas": "BAMLC0A1CAAA",
        "us_aa_oas": "BAMLC0A2CAA",
        "us_a_oas": "BAMLC0A3CA",
        "us_bbb_oas": "BAMLC0A4CBBB",
        "us_hy_oas": "BAMLH0A0HYM2",
        "us_bb_oas": "BAMLH0A1HYBB",
        "us_b_oas": "BAMLH0A2HYB",
        "us_ccc_oas": "BAMLH0A3HYC",
        "euro_hy_oas": "BAMLHE00EHYIOAS",
        "euro_em_corp_oas": "BAMLEMEBCRPIEOAS",
        "em_corp_oas": "BAMLEMCBPIOAS",
    },
    "macro_series": {
        "us_cpi": "CPIAUCSL",
        "us_core_cpi": "CPILFESL",
        "us_pce": "PCEPI",
        "us_core_pce": "PCEPILFE",
        "us_unemp": "UNRATE",
        "us_claims": "ICSA",
        "us_gdp": "A191RL1Q225SBEA",
    },
}

CREDIT_OAS_LABELS = {
    "us_ig_oas": "US Corporate IG OAS",
    "us_aaa_oas": "US IG AAA OAS",
    "us_aa_oas": "US IG AA OAS",
    "us_a_oas": "US IG A OAS",
    "us_bbb_oas": "US IG BBB OAS",
    "us_hy_oas": "US High Yield OAS",
    "us_bb_oas": "US HY BB OAS",
    "us_b_oas": "US HY Single-B OAS",
    "us_ccc_oas": "US HY CCC & Lower OAS",
    "euro_hy_oas": "Euro High Yield OAS",
    "euro_em_corp_oas": "Euro EM Corporate Plus OAS",
    "em_corp_oas": "EM Corporate Plus OAS",
}

HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "application/xml, text/xml, application/json, text/plain, */*",
}


def sanitize_err(msg: str, api_key: str = "") -> str:
    txt = str(msg or "")
    if api_key:
        txt = txt.replace(api_key, "[redacted]")
    txt = re.sub(r"https?://\S+", "[redacted-url]", txt)
    txt = re.sub(r"(?:api_key|key)=[^&\s]+", "key=[redacted]", txt, flags=re.I)
    txt = re.sub(r"AIza[0-9A-Za-z\-_]{10,}", "[redacted]", txt)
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


def prune_date_map(by_date: dict, cutoff_iso: str) -> dict:
    cleaned = {}
    for dt_str, val in (by_date or {}).items():
        if not isinstance(dt_str, str) or dt_str < cutoff_iso:
            continue
        try:
            datetime.date.fromisoformat(dt_str)
            cleaned[dt_str] = float(val)
        except (ValueError, TypeError):
            continue
    return dict(sorted(cleaned.items()))


def compute_changes_from_map(by_date: dict, is_bps_diff: bool = False) -> dict:
    ordered = sorted((k, float(v)) for k, v in (by_date or {}).items())
    if not ordered:
        return {"latest": None, "prev_close": None, "as_of": None, "prev_as_of": None}

    latest_dt_str, latest_val = ordered[-1]
    latest_dt = datetime.date.fromisoformat(latest_dt_str)

    def val_on_or_before_days(days_back: int) -> float | None:
        cutoff = latest_dt - datetime.timedelta(days=days_back)
        candidates = [v for d, v in ordered if datetime.date.fromisoformat(d) <= cutoff]
        return candidates[-1] if candidates else None

    prev_1d_dt_str, prior_1d = ordered[-2] if len(ordered) >= 2 else (latest_dt_str, latest_val)

    def delta(ref: float | None) -> float | None:
        if ref is None:
            return None
        if is_bps_diff:
            return round((latest_val - ref) * 100.0, 1)
        return round(latest_val - ref, 4)

    return {
        "latest": round(latest_val, 4),
        "prev_close": round(prior_1d, 4) if prior_1d is not None else None,
        "as_of": latest_dt_str,
        "prev_as_of": prev_1d_dt_str,
        "chg_1d": delta(prior_1d),
        "chg_1w": delta(val_on_or_before_days(7)),
        "chg_1m": delta(val_on_or_before_days(30)),
        "chg_3m": delta(val_on_or_before_days(91)),
        "chg_1y": delta(val_on_or_before_days(365)),
    }


def _local_name(tag: str) -> str:
    return tag.split("}", 1)[-1].strip().upper()


def parse_treasury_xml_text(xml_text: str, cutoff_iso: str) -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = {t: {} for t in TREASURY_TENOR_TAGS}
    tag_to_tenor = {tg.upper(): tenor for tenor, tags in TREASURY_TENOR_TAGS.items() for tg in tags}
    root = ET.fromstring(xml_text)
    for elem in root.iter():
        if _local_name(elem.tag) != "PROPERTIES":
            continue
        row_map: dict[str, str] = {}
        for child in elem:
            row_map[_local_name(child.tag)] = (child.text or "").strip()
        raw_dt = row_map.get("NEW_DATE") or row_map.get("DATE") or row_map.get("TD_DATE") or ""
        dt_iso = ""
        m_iso = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", raw_dt)
        if m_iso:
            dt_iso = m_iso.group(1)
        else:
            for fmt in ("%m/%d/%Y", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%S.%f"):
                try:
                    dt_iso = datetime.datetime.strptime(raw_dt[:19], fmt).date().isoformat()
                    break
                except ValueError:
                    continue
        if not dt_iso or dt_iso < cutoff_iso:
            continue
        for k, v_str in row_map.items():
            tenor = tag_to_tenor.get(k)
            if tenor and v_str:
                try:
                    out[tenor][dt_iso] = float(v_str)
                except ValueError:
                    continue
    return out


def _fetch_and_merge_xml(
    url: str,
    label: str,
    pull_cutoff_iso: str,
    merged: dict[str, dict[str, float]],
    errors: list[str],
) -> bool:
    try:
        resp = requests.get(url, headers=HTTP_HEADERS, timeout=(6, 15))
        if resp.status_code == 404:
            return False
        resp.raise_for_status()
        parsed = parse_treasury_xml_text(resp.text, pull_cutoff_iso)
        for tenor, obs_map in parsed.items():
            merged.setdefault(tenor, {}).update(obs_map)
        return True
    except Exception as exc:
        errors.append(f"{label}: {sanitize_err(exc)}")
        return False


def update_treasury_par(
    now_utc: datetime.datetime,
    retention_cutoff_iso: str,
    pull_cutoff_iso: str,
    ust_store: dict,
    errors: list[str],
    seed_history: bool = False,
) -> tuple[dict, dict, int]:
    tenors_map = ust_store.setdefault("tenors", {})
    merged: dict[str, dict[str, float]] = {
        t: dict((tenors_map.get(t) or {}).get("observations") or {})
        for t in TREASURY_TENOR_TAGS
    }

    if seed_history:
        years_to_fetch = sorted(set(HISTORY_SEED_YEARS) | {now_utc.year})
    else:
        years_to_fetch = [now_utc.year]

    xml_ok = 0
    for yr in years_to_fetch:
        if time_left() < 20:
            errors.append(f"Treasury XML paused at {yr}: time budget")
            break
        yr_url = TREASURY_YEAR_XML_URL_TMPL.format(year=yr)
        if _fetch_and_merge_xml(yr_url, f"Treasury XML {yr}", pull_cutoff_iso, merged, errors):
            xml_ok += 1
        time.sleep(0.2)

    if time_left() >= 15:
        if _fetch_and_merge_xml(
            TREASURY_CURRENT_MONTH_XML_URL,
            "Treasury current-month XML",
            pull_cutoff_iso,
            merged,
            errors,
        ):
            xml_ok += 1

    for tenor, obs_map in merged.items():
        tenors_map[tenor] = {
            "label": tenor,
            "source": "us_treasury_par_curve",
            "observations": prune_date_map(obs_map, retention_cutoff_iso),
        }

    ust_curve = {
        tenor: compute_changes_from_map(tenors_map.get(tenor, {}).get("observations") or {})
        for tenor in TREASURY_TENOR_TAGS
    }

    spread_pairs = [
        ("2s5s_bps", "2Y", "5Y"),
        ("2s10s_bps", "2Y", "10Y"),
        ("5s10s_bps", "5Y", "10Y"),
        ("2s30s_bps", "2Y", "30Y"),
        ("5s30s_bps", "5Y", "30Y"),
    ]
    yield_spreads = {}
    for sp_key, short_t, long_t in spread_pairs:
        s_obs = tenors_map.get(short_t, {}).get("observations") or {}
        l_obs = tenors_map.get(long_t, {}).get("observations") or {}
        common = {d: (l_obs[d] - s_obs[d]) for d in l_obs.keys() & s_obs.keys()}
        yield_spreads[sp_key] = compute_changes_from_map(common, is_bps_diff=True)

    return ust_curve, yield_spreads, xml_ok


def update_fred_series(
    now_utc: datetime.datetime,
    retention_cutoff_iso: str,
    pull_cutoff_iso: str,
    fred_store: dict,
    errors: list[str],
) -> tuple[dict, int]:
    obs_end_iso = now_utc.date().isoformat()
    series_map = fred_store.setdefault("series", {})
    api_key = os.environ.get("FRED_API_KEY", "").strip()
    ok_count = 0
    stop_early = False

    if not api_key:
        errors.append("FRED skipped: FRED_API_KEY not configured")
    else:
        for group_name, mapping in FRED_SERIES.items():
            if stop_early:
                break
            for label, sid in mapping.items():
                if time_left() < 20:
                    errors.append(f"FRED paused at {sid}: time budget")
                    stop_early = True
                    break
                entry = series_map.setdefault(sid, {"group": group_name, "label": label, "observations": {}})
                entry["group"] = group_name
                entry["label"] = label
                obs_dict = entry.setdefault("observations", {})
                try:
                    resp = requests.get(
                        FRED_OBS_URL,
                        params={
                            "series_id": sid,
                            "api_key": api_key,
                            "file_type": "json",
                            "observation_start": pull_cutoff_iso,
                            "observation_end": obs_end_iso,
                        },
                        headers={"User-Agent": HTTP_HEADERS["User-Agent"], "Accept": "application/json"},
                        timeout=(5, 10),
                    )
                    resp.raise_for_status()
                    for row in resp.json().get("observations") or []:
                        dt = str(row.get("date") or "").strip()
                        val = str(row.get("value") or "").strip()
                        if val in (".", "", "NaN", "None"):
                            continue
                        try:
                            datetime.date.fromisoformat(dt)
                            obs_dict[dt] = float(val)
                        except ValueError:
                            continue
                    ok_count += 1
                except Exception as exc:
                    errors.append(f"FRED {sid}: {sanitize_err(exc, api_key=api_key)}")
                time.sleep(FRED_SLEEP_SEC)

    for sid, entry in series_map.items():
        entry["observations"] = prune_date_map(entry.get("observations") or {}, retention_cutoff_iso)

    credit_oas = {}
    for key_name, sid in FRED_SERIES["credit"].items():
        row = compute_changes_from_map(series_map.get(sid, {}).get("observations") or {})
        row["label"] = CREDIT_OAS_LABELS.get(key_name, key_name)
        credit_oas[key_name] = row

    obs_ig = series_map.get("BAMLC0A0CM", {}).get("observations") or {}
    obs_hy = series_map.get("BAMLH0A0HYM2", {}).get("observations") or {}
    common_hy_ig = {d: (obs_hy[d] - obs_ig[d]) for d in obs_hy.keys() & obs_ig.keys()}
    hy_ig_row = compute_changes_from_map(common_hy_ig)
    hy_ig_row["label"] = "US HY − IG Spread"
    credit_oas["us_hy_ig_spread"] = hy_ig_row

    return {"credit_oas": credit_oas}, ok_count


def run_fed_fetch(seed_history: bool = False) -> dict:
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    ist_str = now_utc.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST")
    retention_cutoff_iso = (now_utc.date() - datetime.timedelta(days=MARKET_RETENTION_DAYS)).isoformat()
    pull_cutoff_iso = (
        retention_cutoff_iso
        if seed_history
        else (now_utc.date() - datetime.timedelta(days=INCREMENTAL_LOOKBACK_DAYS)).isoformat()
    )
    errors: list[str] = []

    store = load_json_dict(FED_HISTORY_FILE, {
        "meta": {
            "source": "fed_and_fred",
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
    store.setdefault("ust_par", {"tenors": {}})
    store.setdefault("fred", {"series": {}})

    ust_curve, yield_spreads, xml_ok = update_treasury_par(
        now_utc,
        retention_cutoff_iso,
        pull_cutoff_iso,
        store["ust_par"],
        errors,
        seed_history=seed_history,
    )
    fred_sec, fred_ok = update_fred_series(
        now_utc,
        retention_cutoff_iso,
        pull_cutoff_iso,
        store["fred"],
        errors,
    )

    store["meta"]["last_updated_ist"] = ist_str
    store["meta"]["last_updated_utc"] = now_utc.isoformat()
    store["meta"]["diagnostics"] = {
        "treasury_xml_ok": xml_ok,
        "seed_history": seed_history,
        "ust_10y_as_of": (ust_curve.get("10Y") or {}).get("as_of"),
        "fred_series_ok": fred_ok,
        "errors": errors,
        "elapsed_sec": round(time.monotonic() - START_TS, 1),
    }
    store["latest_snapshot"] = {
        "ust_curve": ust_curve,
        "yield_spreads": yield_spreads,
        "credit_oas": fred_sec["credit_oas"],
    }

    save_json_dict(FED_HISTORY_FILE, store)
    print(f"Wrote {FED_HISTORY_FILE}: xml_ok={xml_ok}, fred_ok={fred_ok}, errors={len(errors)}")
    return store


def main() -> None:
    seed_mode = os.environ.get("SEED_HISTORY", "").strip().lower() in ("1", "true", "yes")
    run_fed_fetch(seed_history=seed_mode)


if __name__ == "__main__":
    main()
