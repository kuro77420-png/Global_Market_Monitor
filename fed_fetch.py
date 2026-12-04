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
SCRIPT_BUDGET_SEC = 210.0

FED_HISTORY_FILE = "fed_history"

MARKET_RETENTION_DAYS = 730
MARKET_LOOKBACK_DAYS = 14
BACKFILL_LOOKBACK_DAYS = 415

FRED_OBS_URL = "https://api.stlouisfed.org/fred/series/observations"
FRED_SLEEP_SEC = 0.25

TREASURY_XML_URL_TMPL = (
    "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
    "daily-treasury-rate-archives/par-yield-curve-rates-{year}.xml"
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
    txt = re.sub(r"\b[a-z0-9]{32}\b", "[redacted]", txt)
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


def needs_1y_backfill(obs_map: dict, latest_dt_str: str | None) -> bool:
    dates = sorted(k for k in (obs_map or {}).keys() if isinstance(k, str))
    if len(dates) < 30:
        return True
    ref_dt = datetime.date.fromisoformat(latest_dt_str) if latest_dt_str else datetime.date.fromisoformat(dates[-1])
    earliest_dt = datetime.date.fromisoformat(dates[0])
    return (ref_dt - earliest_dt).days < 355


def compute_changes_from_map(by_date: dict, value_scale: float = 1.0, delta_scale: float = 1.0, round_dec: int = 4) -> dict:
    ordered = sorted((k, float(v)) for k, v in (by_date or {}).items())
    if not ordered:
        return {"latest": None, "prev_close": None, "as_of": None, "prev_as_of": None}

    latest_dt_str, latest_raw = ordered[-1]
    latest_dt = datetime.date.fromisoformat(latest_dt_str)
    latest_val = round(latest_raw * value_scale, round_dec)

    def val_on_or_before_days(days_back: int) -> float | None:
        cutoff = latest_dt - datetime.timedelta(days=days_back)
        candidates = [v for d, v in ordered if datetime.date.fromisoformat(d) <= cutoff]
        return candidates[-1] if candidates else None

    prev_1d_dt_str, prior_1d_raw = ordered[-2] if len(ordered) >= 2 else (latest_dt_str, latest_raw)
    prev_close_val = round(prior_1d_raw * value_scale, round_dec)

    def delta(ref_raw: float | None) -> float | None:
        if ref_raw is None:
            return None
        return round((latest_raw - ref_raw) * delta_scale, 2 if delta_scale != 1.0 else round_dec)

    return {
        "latest": latest_val,
        "prev_close": prev_close_val,
        "as_of": latest_dt_str,
        "prev_as_of": prev_1d_dt_str,
        "chg_1d": delta(prior_1d_raw),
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


def update_treasury_par(now_utc: datetime.datetime, cutoff_iso: str, ust_store: dict, errors: list[str]) -> tuple[dict, dict, int]:
    tenors_map = ust_store.setdefault("tenors", {})
    merged: dict[str, dict[str, float]] = {
        t: dict((tenors_map.get(t) or {}).get("observations") or {})
        for t in TREASURY_TENOR_TAGS
    }

    years = sorted({2024, 2025, 2026, now_utc.year})
    xml_ok = 0
    for yr in years:
        if time_left() < 25:
            errors.append(f"Treasury XML paused at {yr}: time budget")
            break
        url = TREASURY_XML_URL_TMPL.format(year=yr)
        try:
            resp = requests.get(url, headers=HTTP_HEADERS, timeout=(6, 15))
            if resp.status_code == 404:
                continue
            resp.raise_for_status()
            parsed = parse_treasury_xml_text(resp.text, cutoff_iso)
            for tenor, obs_map in parsed.items():
                merged.setdefault(tenor, {}).update(obs_map)
            xml_ok += 1
        except Exception as exc:
            errors.append(f"Treasury XML {yr}: {sanitize_err(exc)}")
        time.sleep(0.2)

    for tenor, obs_map in merged.items():
        tenors_map[tenor] = {
            "label": tenor,
            "source": "us_treasury_par_curve",
            "observations": prune_date_map(obs_map, cutoff_iso),
        }

    ust_curve = {
        tenor: compute_changes_from_map(tenors_map.get(tenor, {}).get("observations") or {}, value_scale=1.0, delta_scale=1.0, round_dec=4)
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
        yield_spreads[sp_key] = compute_changes_from_map(common, value_scale=100.0, delta_scale=100.0, round_dec=1)

    return ust_curve, yield_spreads, xml_ok


def update_fred_series(now_utc: datetime.datetime, cutoff_iso: str, fred_store: dict, errors: list[str]) -> tuple[dict, int, int]:
    recent_start_iso = (now_utc.date() - datetime.timedelta(days=MARKET_LOOKBACK_DAYS)).isoformat()
    deep_start_iso = (now_utc.date() - datetime.timedelta(days=BACKFILL_LOOKBACK_DAYS)).isoformat()
    obs_end_iso = now_utc.date().isoformat()
    series_map = fred_store.setdefault("series", {})
    api_key = os.environ.get("FRED_API_KEY", "").strip()
    ok_count = 0
    backfilled_count = 0

    if not api_key:
        errors.append("FRED skipped: FRED_API_KEY not configured")
    else:
        for group_name, mapping in FRED_SERIES.items():
            if time_left() < 25:
                errors.append(f"FRED paused at {group_name}: time budget")
                break
            for label, sid in mapping.items():
                entry = series_map.setdefault(sid, {"group": group_name, "label": label, "observations": {}})
                entry["group"] = group_name
                entry["label"] = label
                obs_dict = entry.setdefault("observations", {})
                latest_dt = max(obs_dict.keys()) if obs_dict else None
                need_deep = needs_1y_backfill(obs_dict, latest_dt)
                start_iso = deep_start_iso if need_deep else recent_start_iso

                try:
                    resp = requests.get(
                        FRED_OBS_URL,
                        params={
                            "series_id": sid,
                            "api_key": api_key,
                            "file_type": "json",
                            "observation_start": start_iso,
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
                    if need_deep:
                        backfilled_count += 1
                except Exception as exc:
                    errors.append(f"FRED {sid}: {sanitize_err(exc, api_key=api_key)}")
                time.sleep(FRED_SLEEP_SEC)

    for sid, entry in series_map.items():
        entry["observations"] = prune_date_map(entry.get("observations") or {}, cutoff_iso)

    credit_oas = {}
    for key_name, sid in FRED_SERIES["credit"].items():
        obs = series_map.get(sid, {}).get("observations") or {}
        row = compute_changes_from_map(obs, value_scale=1.0, delta_scale=1.0, round_dec=4)
        bps_stats = compute_changes_from_map(obs, value_scale=100.0, delta_scale=100.0, round_dec=1)
        row["label"] = CREDIT_OAS_LABELS.get(key_name, key_name)
        row["latest_bps"] = bps_stats.get("latest")
        row["chg_1d_bps"] = bps_stats.get("chg_1d")
        row["chg_1w_bps"] = bps_stats.get("chg_1w")
        row["chg_1m_bps"] = bps_stats.get("chg_1m")
        row["chg_3m_bps"] = bps_stats.get("chg_3m")
        row["chg_1y_bps"] = bps_stats.get("chg_1y")
        credit_oas[key_name] = row

    obs_ig = series_map.get("BAMLC0A0CM", {}).get("observations") or {}
    obs_hy = series_map.get("BAMLH0A0HYM2", {}).get("observations") or {}
    common_hy_ig = {d: (obs_hy[d] - obs_ig[d]) for d in obs_hy.keys() & obs_ig.keys()}
    hy_ig_row = compute_changes_from_map(common_hy_ig, value_scale=1.0, delta_scale=1.0, round_dec=4)
    hy_ig_bps = compute_changes_from_map(common_hy_ig, value_scale=100.0, delta_scale=100.0, round_dec=1)
    hy_ig_row["label"] = "US HY − IG Spread"
    hy_ig_row["latest_bps"] = hy_ig_bps.get("latest")
    hy_ig_row["chg_1d_bps"] = hy_ig_bps.get("chg_1d")
    hy_ig_row["chg_1w_bps"] = hy_ig_bps.get("chg_1w")
    hy_ig_row["chg_1m_bps"] = hy_ig_bps.get("chg_1m")
    hy_ig_row["chg_3m_bps"] = hy_ig_bps.get("chg_3m")
    hy_ig_row["chg_1y_bps"] = hy_ig_bps.get("chg_1y")
    credit_oas["us_hy_ig_spread"] = hy_ig_row

    return {"credit_oas": credit_oas}, ok_count, backfilled_count


def main() -> None:
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    ist_str = now_utc.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST")
    cutoff_iso = (now_utc.date() - datetime.timedelta(days=MARKET_RETENTION_DAYS)).isoformat()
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

    ust_curve, yield_spreads, xml_ok = update_treasury_par(now_utc, cutoff_iso, store["ust_par"], errors)
    fred_sec, fred_ok, fred_backfilled = update_fred_series(now_utc, cutoff_iso, store["fred"], errors)

    store["meta"]["last_updated_ist"] = ist_str
    store["meta"]["last_updated_utc"] = now_utc.isoformat()
    store["meta"]["diagnostics"] = {
        "treasury_xml_years_ok": xml_ok,
        "ust_10y_as_of": (ust_curve.get("10Y") or {}).get("as_of"),
        "fred_series_ok": fred_ok,
        "fred_backfilled_series": fred_backfilled,
        "errors": errors,
        "elapsed_sec": round(time.monotonic() - START_TS, 1),
    }
    store["latest_snapshot"] = {
        "ust_curve": ust_curve,
        "yield_spreads": yield_spreads,
        "credit_oas": fred_sec["credit_oas"],
    }

    save_json_dict(FED_HISTORY_FILE, store)
    print(f"Wrote {FED_HISTORY_FILE}: xml_years={xml_ok}, fred_ok={fred_ok}, backfilled={fred_backfilled}, errors={len(errors)}")


if __name__ == "__main__":
    main()
