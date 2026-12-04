import csv
import datetime
import io
import json
import os
import re
import time
from zoneinfo import ZoneInfo

import requests

IST = ZoneInfo("Asia/Kolkata")
START_TS = time.monotonic()
SCRIPT_BUDGET_SEC = 180.0

BIS_HISTORY_FILE = "bis_history.json"
FED_HISTORY_FILE = "fed_history.json"

BIS_BASE_URL = "https://stats.bis.org/api/v2/data/dataflow/BIS/WS_CBPOL/1.0"
ECB_YC_10Y_URL = "https://data-api.ecb.europa.eu/service/data/YC/B.U2.EUR.4F.G_N_A.SV_C_YM.SR_10Y"
BOC_VALET_10Y_URL = "https://www.bankofcanada.ca/valet/observations/BD.CDN.10YR.DQ.YLD/json"
MOF_JP_JGB_CSV_URL = "https://www.mof.go.jp/english/policy/jgbs/reference/interest_rate/jgbcme.csv"

MARKET_RETENTION_DAYS = 730
INCREMENTAL_LOOKBACK_DAYS = 120
BIS_SLEEP_SEC = 0.25

BIS_CENTRAL_BANKS = [
    ("US", "United States", "Fed"),
    ("XM", "Euro Area", "ECB"),
    ("GB", "United Kingdom", "BoE"),
    ("JP", "Japan", "BoJ"),
    ("CH", "Switzerland", "SNB"),
    ("CA", "Canada", "BoC"),
    ("AU", "Australia", "RBA"),
    ("NZ", "New Zealand", "RBNZ"),
    ("SE", "Sweden", "Riksbank"),
    ("NO", "Norway", "Norges Bank"),
    ("IN", "India", "RBI"),
    ("CN", "China", "PBoC"),
    ("KR", "South Korea", "BoK"),
    ("SA", "Saudi Arabia", "SAMA"),
    ("BR", "Brazil", "BCB"),
    ("MX", "Mexico", "Banxico"),
]

SDMX_CSV_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "application/vnd.sdmx.data+csv;version=1.0.0, text/csv;q=0.9, */*;q=0.8",
}

JSON_CSV_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/csv, */*;q=0.8",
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


def _normalize_period_iso(raw_period: str) -> str | None:
    s = str(raw_period or "").strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}$", s):
        try:
            datetime.date.fromisoformat(s)
            return s
        except ValueError:
            return None
    if re.match(r"^\d{4}/\d{1,2}/\d{1,2}$", s):
        parts = s.split("/")
        try:
            return datetime.date(int(parts[0]), int(parts[1]), int(parts[2])).isoformat()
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


def compute_rate_stats(obs_map: dict[str, float], include_last_change: bool = False) -> dict:
    ordered = sorted((k, float(v)) for k, v in (obs_map or {}).items())
    base = {
        "current": None,
        "as_of": None,
        "chg_1w_bps": None,
        "chg_1m_bps": None,
        "chg_3m_bps": None,
        "chg_1y_bps": None,
    }
    if include_last_change:
        base["last_change_date"] = None
        base["last_change_bps"] = None

    if not ordered:
        return base

    latest_dt_str, latest_val = ordered[-1]
    latest_dt = datetime.date.fromisoformat(latest_dt_str)

    def val_on_or_before_days(days_back: int) -> float | None:
        cutoff = latest_dt - datetime.timedelta(days=days_back)
        cands = [v for d, v in ordered if datetime.date.fromisoformat(d) <= cutoff]
        return cands[-1] if cands else None

    def diff_bps(ref: float | None) -> float | None:
        if ref is None:
            return None
        return round((latest_val - ref) * 100.0, 1)

    out = {
        "current": round(latest_val, 4),
        "as_of": latest_dt_str,
        "chg_1w_bps": diff_bps(val_on_or_before_days(7)),
        "chg_1m_bps": diff_bps(val_on_or_before_days(30)),
        "chg_3m_bps": diff_bps(val_on_or_before_days(91)),
        "chg_1y_bps": diff_bps(val_on_or_before_days(365)),
    }

    if include_last_change:
        last_chg_date = None
        last_chg_bps = 0.0
        for idx in range(len(ordered) - 1, 0, -1):
            d_cur, v_cur = ordered[idx]
            _, v_prev = ordered[idx - 1]
            if abs(v_cur - v_prev) > 1e-6:
                last_chg_date = d_cur
                last_chg_bps = round((v_cur - v_prev) * 100.0, 1)
                break
        out["last_change_date"] = last_chg_date
        out["last_change_bps"] = last_chg_bps

    return out


def _parse_sdmx_csv_obs(csv_text: str) -> dict[str, float]:
    obs: dict[str, float] = {}
    if not csv_text or "<html" in csv_text[:200].lower():
        return obs
    reader = csv.DictReader(io.StringIO(csv_text))
    for row in reader:
        dt_iso = _normalize_period_iso(row.get("TIME_PERIOD") or row.get("time_period") or "")
        raw_val = str(row.get("OBS_VALUE") or row.get("obs_value") or "").strip()
        if not dt_iso or raw_val in ("", ".", "NaN", "None", "null"):
            continue
        try:
            obs[dt_iso] = float(raw_val)
        except ValueError:
            continue
    return dict(sorted(obs.items()))


def fetch_bis_policy_series(code: str, start_iso: str, errors: list[str]) -> tuple[dict[str, float], str]:
    last_err = ""
    for freq in ("D", "M"):
        series_key = f"{freq}.{code}"
        url = f"{BIS_BASE_URL}/{series_key}"
        try:
            resp = requests.get(
                url,
                params={"startPeriod": start_iso},
                headers=SDMX_CSV_HEADERS,
                timeout=(6, 15),
            )
            if resp.status_code == 404:
                last_err = f"HTTP 404 for {series_key}"
                continue
            resp.raise_for_status()
            obs = _parse_sdmx_csv_obs(resp.text or "")
            if obs:
                return obs, series_key
            last_err = f"Empty SDMX rows for {series_key}"
        except Exception as exc:
            last_err = f"{series_key}: {sanitize_err(exc)}"
    if last_err:
        errors.append(f"BIS {code}: {last_err}")
    return {}, f"D.{code}"


def fetch_ecb_10y(start_iso: str, errors: list[str]) -> dict[str, float]:
    try:
        resp = requests.get(
            ECB_YC_10Y_URL,
            params={"startPeriod": start_iso},
            headers=SDMX_CSV_HEADERS,
            timeout=(6, 15),
        )
        resp.raise_for_status()
        return _parse_sdmx_csv_obs(resp.text or "")
    except Exception as exc:
        errors.append(f"ECB 10Y: {sanitize_err(exc)}")
        return {}


def fetch_boc_10y(start_iso: str, errors: list[str]) -> dict[str, float]:
    obs: dict[str, float] = {}
    try:
        resp = requests.get(
            BOC_VALET_10Y_URL,
            params={"start_date": start_iso},
            headers=JSON_CSV_HEADERS,
            timeout=(6, 15),
        )
        resp.raise_for_status()
        payload = resp.json()
        for row in (payload.get("observations") or []):
            dt_iso = _normalize_period_iso(row.get("d") or "")
            s_obj = row.get("BD.CDN.10YR.DQ.YLD") or {}
            raw_v = s_obj.get("v")
            if dt_iso and raw_v not in (None, "", "NaN"):
                try:
                    obs[dt_iso] = float(raw_v)
                except (ValueError, TypeError):
                    continue
    except Exception as exc:
        errors.append(f"BoC 10Y: {sanitize_err(exc)}")
    return dict(sorted(obs.items()))


def fetch_mof_jp_10y(cutoff_iso: str, errors: list[str]) -> dict[str, float]:
    obs: dict[str, float] = {}
    try:
        resp = requests.get(MOF_JP_JGB_CSV_URL, headers=JSON_CSV_HEADERS, timeout=(6, 20))
        resp.raise_for_status()
        lines = (resp.text or "").splitlines()
        header_idx = None
        for idx, line in enumerate(lines[:15]):
            if "date" in line.lower() and "10y" in line.lower():
                header_idx = idx
                break
        if header_idx is None:
            errors.append("MoF JP 10Y: header row not found in jgbcme.csv")
            return obs
        reader = csv.DictReader(io.StringIO("\n".join(lines[header_idx:])))
        ten_col = next((h for h in (reader.fieldnames or []) if h and h.strip().lower() == "10y"), None)
        date_col = next((h for h in (reader.fieldnames or []) if h and h.strip().lower() == "date"), None)
        if not ten_col or not date_col:
            errors.append("MoF JP 10Y: Date or 10Y column missing")
            return obs
        for row in reader:
            dt_iso = _normalize_period_iso(row.get(date_col) or "")
            raw_v = str(row.get(ten_col) or "").strip()
            if not dt_iso or dt_iso < cutoff_iso or raw_v in ("", "-", "--", "NA", "NaN"):
                continue
            try:
                obs[dt_iso] = float(raw_v)
            except ValueError:
                continue
    except Exception as exc:
        errors.append(f"MoF JP 10Y: {sanitize_err(exc)}")
    return dict(sorted(obs.items()))


def load_us_10y_from_fed_store(retention_cutoff_iso: str) -> dict[str, float]:
    fed_store = load_json_dict(FED_HISTORY_FILE, {})
    tenors = ((fed_store.get("ust_par") or {}).get("tenors") or {})
    obs_10y = (tenors.get("10Y") or {}).get("observations") or {}
    return prune_date_map(obs_10y, retention_cutoff_iso)


def run_bis_fetch(seed_history: bool = False) -> dict:
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    ist_str = now_utc.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST")
    retention_cutoff_iso = (now_utc.date() - datetime.timedelta(days=MARKET_RETENTION_DAYS)).isoformat()
    pull_start_iso = (
        retention_cutoff_iso
        if seed_history
        else (now_utc.date() - datetime.timedelta(days=INCREMENTAL_LOOKBACK_DAYS)).isoformat()
    )
    errors: list[str] = []

    store = load_json_dict(BIS_HISTORY_FILE, {
        "meta": {
            "source": "bis_ws_cbpol_and_central_banks",
            "dataflow": "BIS,WS_CBPOL,1.0",
            "created_at_ist": ist_str,
            "last_updated_ist": ist_str,
            "retention_days": MARKET_RETENTION_DAYS,
        },
        "series": {},
        "yields_10y": {},
    })
    store.setdefault("meta", {})
    store["meta"].setdefault("created_at_ist", ist_str)
    store["meta"]["retention_days"] = MARKET_RETENTION_DAYS
    series_store = store.setdefault("series", {})
    yields_10y_store = store.setdefault("yields_10y", {})

    # 1. Policy rates from BIS
    policy_ok = 0
    policy_rows: list[dict] = []

    for code, country_name, cb_name in BIS_CENTRAL_BANKS:
        if time_left() < 25:
            errors.append(f"BIS policy paused at {code}: time budget")
            break

        entry = series_store.setdefault(code, {
            "code": code,
            "country": country_name,
            "central_bank": cb_name,
            "series_key": f"D.{code}",
            "observations": {},
        })
        entry["country"] = country_name
        entry["central_bank"] = cb_name
        obs_map = entry.setdefault("observations", {})

        fetched_obs, used_key = fetch_bis_policy_series(code, pull_start_iso, errors)
        if fetched_obs:
            obs_map.update(fetched_obs)
            entry["series_key"] = used_key
            policy_ok += 1

        entry["observations"] = prune_date_map(obs_map, retention_cutoff_iso)
        st = compute_rate_stats(entry["observations"], include_last_change=True)
        policy_rows.append({
            "code": code,
            "country": country_name,
            "central_bank": cb_name,
            "series_key": entry["series_key"],
            **st,
        })
        time.sleep(BIS_SLEEP_SEC)

    # 2. Central bank / official 10Y yields
    cb_10y_sources: list[tuple[str, str, dict[str, float]]] = []
    if time_left() >= 15:
        us_10y_obs = load_us_10y_from_fed_store(retention_cutoff_iso)
        if us_10y_obs:
            cb_10y_sources.append(("US", "us_treasury_par_10y", us_10y_obs))

    if time_left() >= 12:
        ecb_obs = fetch_ecb_10y(pull_start_iso, errors)
        if ecb_obs:
            cb_10y_sources.append(("XM", "ecb_yc_sr_10y", ecb_obs))

    if time_left() >= 10:
        boc_obs = fetch_boc_10y(pull_start_iso, errors)
        if boc_obs:
            cb_10y_sources.append(("CA", "boc_valet_10y", boc_obs))

    if time_left() >= 8:
        jp_obs = fetch_mof_jp_10y(pull_start_iso, errors)
        if jp_obs:
            cb_10y_sources.append(("JP", "mof_jp_jgb_10y", jp_obs))

    yields_10y_snapshot: dict[str, dict] = {}
    for code, src_tag, new_obs in cb_10y_sources:
        y_entry = yields_10y_store.setdefault(code, {"code": code, "source": src_tag, "observations": {}})
        y_entry["source"] = src_tag
        merged_y = y_entry.setdefault("observations", {})
        merged_y.update(new_obs)
        y_entry["observations"] = prune_date_map(merged_y, retention_cutoff_iso)
        yields_10y_snapshot[code] = {
            "code": code,
            "source": src_tag,
            **compute_rate_stats(y_entry["observations"], include_last_change=False),
        }

    # Keep previously stored 10Y snapshots if a source wasn't refreshed this run
    for code, y_entry in yields_10y_store.items():
        if code not in yields_10y_snapshot and isinstance(y_entry, dict):
            pruned = prune_date_map(y_entry.get("observations") or {}, retention_cutoff_iso)
            y_entry["observations"] = pruned
            if pruned:
                yields_10y_snapshot[code] = {
                    "code": code,
                    "source": y_entry.get("source") or "central_bank",
                    **compute_rate_stats(pruned, include_last_change=False),
                }

    as_of_dates = [r["as_of"] for r in policy_rows if r.get("as_of")]
    common_as_of = max(as_of_dates) if as_of_dates else None

    store["meta"]["last_updated_ist"] = ist_str
    store["meta"]["last_updated_utc"] = now_utc.isoformat()
    store["meta"]["common_as_of"] = common_as_of
    store["meta"]["diagnostics"] = {
        "policy_series_requested": len(BIS_CENTRAL_BANKS),
        "policy_series_ok": policy_ok,
        "yield_10y_ok": len(yields_10y_snapshot),
        "seed_history": seed_history,
        "common_as_of": common_as_of,
        "errors": errors,
        "elapsed_sec": round(time.monotonic() - START_TS, 1),
    }
    store["latest_snapshot"] = policy_rows
    store["latest_10y_yields"] = yields_10y_snapshot

    save_json_dict(BIS_HISTORY_FILE, store)
    print(
        f"Wrote {BIS_HISTORY_FILE}: policy_ok={policy_ok}/{len(BIS_CENTRAL_BANKS)}, "
        f"yield_10y_ok={len(yields_10y_snapshot)}, errors={len(errors)}"
    )
    return store


def main() -> None:
    seed_mode = os.environ.get("SEED_HISTORY", "").strip().lower() in ("1", "true", "yes")
    run_bis_fetch(seed_history=seed_mode)


if __name__ == "__main__":
    main()
