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
BIS_BASE_URL = "https://stats.bis.org/api/v2/data/dataflow/BIS/WS_CBPOL/1.0"

MARKET_RETENTION_DAYS = 730
INCREMENTAL_LOOKBACK_DAYS = 120
BIS_SLEEP_SEC = 0.25

# (BIS country/area code, Display Name, Central Bank label)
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

HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "text/csv, application/csv;q=0.9, */*;q=0.8",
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


def fetch_bis_series(code: str, start_iso: str, errors: list[str]) -> tuple[dict[str, float], str]:
    """Fetch daily series D.{code} (or fallback to M.{code}) from BIS SDMX v2 CSV API."""
    for freq in ("D", "M"):
        series_key = f"{freq}.{code}"
        url = f"{BIS_BASE_URL}/{series_key}"
        params = {"c[TIME_PERIOD]": f"ge:{start_iso}"}
        try:
            resp = requests.get(url, params=params, headers=HTTP_HEADERS, timeout=(6, 15))
            if resp.status_code == 404:
                continue
            resp.raise_for_status()
            text = resp.text or ""
            if not text.strip():
                continue

            reader = csv.DictReader(io.StringIO(text))
            obs: dict[str, float] = {}
            for row in reader:
                dt_iso = _normalize_bis_period(row.get("TIME_PERIOD") or "")
                raw_val = str(row.get("OBS_VALUE") or "").strip()
                if not dt_iso or raw_val in ("", ".", "NaN", "None", "null"):
                    continue
                try:
                    obs[dt_iso] = float(raw_val)
                except ValueError:
                    continue
            if obs:
                return dict(sorted(obs.items())), series_key
        except Exception as exc:
            if freq == "M":
                errors.append(f"BIS {code}: {sanitize_err(exc)}")
    return {}, f"D.{code}"


def compute_policy_stats(obs_map: dict[str, float]) -> dict:
    ordered = sorted((k, float(v)) for k, v in (obs_map or {}).items())
    if not ordered:
        return {
            "current": None,
            "as_of": None,
            "last_change_date": None,
            "last_change_bps": None,
            "chg_1w_bps": None,
            "chg_1m_bps": None,
            "chg_3m_bps": None,
            "chg_1y_bps": None,
        }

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

    last_chg_date = None
    last_chg_bps = 0.0
    for idx in range(len(ordered) - 1, 0, -1):
        d_cur, v_cur = ordered[idx]
        _, v_prev = ordered[idx - 1]
        if abs(v_cur - v_prev) > 1e-6:
            last_chg_date = d_cur
            last_chg_bps = round((v_cur - v_prev) * 100.0, 1)
            break

    return {
        "current": round(latest_val, 4),
        "as_of": latest_dt_str,
        "last_change_date": last_chg_date,
        "last_change_bps": last_chg_bps,
        "chg_1w_bps": diff_bps(val_on_or_before_days(7)),
        "chg_1m_bps": diff_bps(val_on_or_before_days(30)),
        "chg_3m_bps": diff_bps(val_on_or_before_days(91)),
        "chg_1y_bps": diff_bps(val_on_or_before_days(365)),
    }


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
            "source": "bis_ws_cbpol",
            "dataflow": "BIS,WS_CBPOL,1.0",
            "created_at_ist": ist_str,
            "last_updated_ist": ist_str,
            "retention_days": MARKET_RETENTION_DAYS,
        },
        "series": {},
    })
    store.setdefault("meta", {})
    store["meta"].setdefault("created_at_ist", ist_str)
    store["meta"]["retention_days"] = MARKET_RETENTION_DAYS
    series_store = store.setdefault("series", {})

    ok_count = 0
    snapshot_rows: list[dict] = []

    for code, country_name, cb_name in BIS_CENTRAL_BANKS:
        if time_left() < 20:
            errors.append(f"BIS paused at {code}: time budget")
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

        fetched_obs, used_key = fetch_bis_series(code, pull_start_iso, errors)
        if fetched_obs:
            obs_map.update(fetched_obs)
            entry["series_key"] = used_key
            ok_count += 1

        entry["observations"] = prune_date_map(obs_map, retention_cutoff_iso)
        st = compute_policy_stats(entry["observations"])
        snapshot_rows.append({
            "code": code,
            "country": country_name,
            "central_bank": cb_name,
            "series_key": entry["series_key"],
            **st,
        })
        time.sleep(BIS_SLEEP_SEC)

    as_of_dates = [r["as_of"] for r in snapshot_rows if r.get("as_of")]
    common_as_of = max(as_of_dates) if as_of_dates else None

    store["meta"]["last_updated_ist"] = ist_str
    store["meta"]["last_updated_utc"] = now_utc.isoformat()
    store["meta"]["common_as_of"] = common_as_of
    store["meta"]["diagnostics"] = {
        "series_requested": len(BIS_CENTRAL_BANKS),
        "series_ok": ok_count,
        "seed_history": seed_history,
        "common_as_of": common_as_of,
        "errors": errors,
        "elapsed_sec": round(time.monotonic() - START_TS, 1),
    }
    store["latest_snapshot"] = snapshot_rows

    save_json_dict(BIS_HISTORY_FILE, store)
    print(f"Wrote {BIS_HISTORY_FILE}: series_ok={ok_count}/{len(BIS_CENTRAL_BANKS)}, errors={len(errors)}")
    return store


def main() -> None:
    seed_mode = os.environ.get("SEED_HISTORY", "").strip().lower() in ("1", "true", "yes")
    run_bis_fetch(seed_history=seed_mode)


if __name__ == "__main__":
    main()
