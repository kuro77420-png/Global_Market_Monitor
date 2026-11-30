from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError, as_completed
import datetime
import json
import os
import time
from zoneinfo import ZoneInfo

import requests
import yfinance as yf

IST = ZoneInfo("Asia/Kolkata")
HISTORY_FILE = "History.json"
DEFAULT_CHUNK_DAYS = 200
DEFAULT_INC_DAYS = 10
RETENTION_DAYS = 730
MAX_SCRIPT_SECONDS = 300

FRED_SERIES = {
    "ust": {
        "1M": "DGS1MO", "3M": "DGS3MO", "6M": "DGS6MO", "1Y": "DGS1",
        "2Y": "DGS2", "5Y": "DGS5", "10Y": "DGS10", "30Y": "DGS30",
    },
    "sov_10y": {
        "Euro Area": "IRLTLT01DEM156N", "France": "IRLTLT01FRM156N", "Italy": "IRLTLT01ITM156N",
        "United Kingdom": "IRLTLT01GBM156N", "Japan": "IRLTLT01JPM156N", "Switzerland": "IRLTLT01CHM156N",
        "Canada": "IRLTLT01CAM156N", "Australia": "IRLTLT01AUM156N", "Sweden": "IRLTLT01SEM156N",
        "Norway": "IRLTLT01NOM156N", "India": "INDIRLTLT01STM",
    },
    "credit": {
        "us_ig_oas": "BAMLC0A0CM", "us_hy_oas": "BAMLH0A0HYM2",
        "euro_hy_oas": "BAMLHE00EHYIOAS", "euro_em_corp_oas": "BAMLEMEBCRPIEOAS",
        "em_corp_oas": "BAMLEMCBPIOAS",
    },
    "macro_series": {
        "us_cpi": "CPIAUCSL", "us_core_cpi": "CPILFESL", "us_pce": "PCEPI",
        "us_core_pce": "PCEPILFE", "us_unemp": "UNRATE", "us_claims": "ICSA",
        "us_gdp": "A191RL1Q225SBEA",
    },
}

YF_GROUPS = {
    "equities": [
        "^GSPC", "^NDX", "^DJI", "^RUT", "^BVSP", "^FTSE", "^GDAXI", "^FCHI",
        "^STOXX50E", "^N225", "000001.SS", "^HSI", "^STI", "^AXJO", "^NSEI", "^BSESN",
    ],
    "commodities": ["BZ=F", "CL=F", "GC=F", "SI=F", "HG=F"],
    "fx": [
        "DX-Y.NYB", "EURUSD=X", "GBPUSD=X", "USDJPY=X", "USDCHF=X",
        "USDCAD=X", "AUDUSD=X", "USDSEK=X", "USDNOK=X", "USDCNY=X", "USDINR=X",
    ],
    "ust_proxies": ["^IRX", "^FVX", "^TNX", "^TYX"],
}

HTTP_HEADERS = {"User-Agent": "Mozilla/5.0"}


def log(msg: str) -> None:
    print(msg, flush=True)


def timed_out(start_ts: float) -> bool:
    return (time.monotonic() - start_ts) >= MAX_SCRIPT_SECONDS


def load_history() -> dict:
    if not os.path.exists(HISTORY_FILE):
        return {
            "meta": {"window_days": RETENTION_DAYS, "news_window_days": 30},
            "fred": {},
            "yahoo": {},
            "news": [],
        }
    try:
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError("Invalid JSON root")
    except Exception as exc:
        log(f"Warning: could not parse {HISTORY_FILE} ({exc}); starting fresh structure.")
        data = {}
    data.setdefault("meta", {"window_days": RETENTION_DAYS, "news_window_days": 30})
    data.setdefault("fred", {})
    data.setdefault("yahoo", {})
    data.setdefault("news", [])
    return data


def save_history(data: dict) -> None:
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def merge_series_rows(existing_rows: list, new_rows: list, cutoff_date_str: str) -> list:
    by_date = {}
    for r in existing_rows or []:
        if isinstance(r, list) and len(r) == 2 and r[0] >= cutoff_date_str:
            by_date[r[0]] = r[1]
    for dt_str, val in new_rows or []:
        if dt_str >= cutoff_date_str:
            by_date[dt_str] = val
    return [[d, by_date[d]] for d in sorted(by_date.keys())]


def fetch_fred_rows(series_id: str, start_date_str: str, end_date_str: str) -> tuple[str, list, str | None]:
    url = (
        f"https://fred.stlouisfed.org/graph/fredgraph.csv"
        f"?id={series_id}&cosd={start_date_str}&coed={end_date_str}"
    )
    last_err = None
    for attempt in range(3):
        try:
            resp = requests.get(url, headers=HTTP_HEADERS, timeout=(8, 25))
            resp.raise_for_status()
            rows = []
            for line in resp.text.splitlines()[1:]:
                parts = line.strip().split(",")
                if len(parts) < 2:
                    continue
                dt_str, val_str = parts[0], parts[1]
                if val_str in ("", ".", "NaN"):
                    continue
                try:
                    datetime.date.fromisoformat(dt_str)
                    rows.append([dt_str, float(val_str)])
                except ValueError:
                    continue
            return series_id, rows, None
        except Exception as exc:
            last_err = str(exc)
            if attempt < 2:
                time.sleep(1.5 * (attempt + 1))
    return series_id, [], last_err


def update_fred_history(store: dict, start_date_str: str, end_date_str: str, cutoff_date_str: str, start_ts: float) -> list:
    all_ids = []
    for grp in ("ust", "sov_10y", "credit", "macro_series"):
        all_ids.extend(FRED_SERIES[grp].values())

    errs = []
    updated = 0
    remaining = max(30.0, MAX_SCRIPT_SECONDS - (time.monotonic() - start_ts) - 30.0)
    pool = ThreadPoolExecutor(max_workers=4)
    fut_to_id = {pool.submit(fetch_fred_rows, sid, start_date_str, end_date_str): sid for sid in all_ids}
    try:
        for fut in as_completed(fut_to_id, timeout=remaining):
            sid = fut_to_id[fut]
            try:
                _, rows, err = fut.result(timeout=10)
                if err:
                    errs.append(f"FRED {sid}: {err}")
                elif rows:
                    store["fred"][sid] = merge_series_rows(store["fred"].get(sid), rows, cutoff_date_str)
                    updated += 1
            except Exception as exc:
                errs.append(f"FRED {sid}: {exc}")
    except FuturesTimeoutError:
        pending = [sid for f, sid in fut_to_id.items() if not f.done()]
        errs.append(f"FRED pool reached budget; {updated}/{len(all_ids)} updated, pending={pending}")
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    log(f"FRED updated {updated}/{len(all_ids)} series (errors={len(errs)})")
    return errs


def extract_closes(df, symbol: str):
    if df is None or df.empty:
        return None
    if hasattr(df.columns, "nlevels") and df.columns.nlevels > 1:
        if symbol in df.columns.get_level_values(0):
            sub = df[symbol]
            if "Close" in sub:
                return sub["Close"].dropna()
        if "Close" in df.columns.get_level_values(0):
            c_df = df["Close"]
            if symbol in c_df:
                return c_df[symbol].dropna()
        return None
    if "Close" in df.columns:
        return df["Close"].dropna()
    return None


def update_yahoo_history(store: dict, start_date_str: str, end_date_str: str, cutoff_date_str: str, start_ts: float) -> list:
    errs = []
    updated_syms = 0
    for grp_name, syms in YF_GROUPS.items():
        if timed_out(start_ts):
            errs.append(f"YF {grp_name}: skipped (5m budget reached)")
            break
        try:
            df = yf.download(
                tickers=" ".join(syms),
                start=start_date_str,
                end=end_date_str,
                interval="1d",
                group_by="ticker",
                auto_adjust=False,
                threads=False,
                progress=False,
                timeout=20,
            )
            for sym in syms:
                closes = extract_closes(df, sym)
                if closes is None or closes.empty:
                    continue
                new_rows = [[str(idx.date()), round(float(val), 4)] for idx, val in closes.items()]
                store["yahoo"][sym] = merge_series_rows(store["yahoo"].get(sym), new_rows, cutoff_date_str)
                updated_syms += 1
        except Exception as exc:
            errs.append(f"YF {grp_name}: {exc}")
    log(f"Yahoo updated {updated_syms} series (errors={len(errs)})")
    return errs


def resolve_window(today: datetime.date) -> tuple[str, str, str]:
    env_start = os.environ.get("START_DATE", "").strip()
    env_end = os.environ.get("END_DATE", "").strip()
    if env_start and env_end:
        return env_start, env_end, f"custom:{env_start}..{env_end}"

    if os.environ.get("CHUNK_MODE", "0").strip() == "1":
        chunk_days = int(os.environ.get("CHUNK_DAYS", str(DEFAULT_CHUNK_DAYS)))
        offset_days = int(os.environ.get("OFFSET_DAYS", "0"))
        end_d = today - datetime.timedelta(days=offset_days)
        start_d = end_d - datetime.timedelta(days=chunk_days)
        return start_d.isoformat(), (end_d + datetime.timedelta(days=1)).isoformat(), f"chunk:{offset_days}..{offset_days + chunk_days}d"

    inc_days = int(os.environ.get("INC_DAYS", str(DEFAULT_INC_DAYS)))
    start_d = today - datetime.timedelta(days=inc_days)
    return start_d.isoformat(), (today + datetime.timedelta(days=1)).isoformat(), f"inc:{inc_days}d"


def main():
    t0 = time.monotonic()
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    today = now_utc.date()
    cutoff_date_str = (today - datetime.timedelta(days=RETENTION_DAYS)).isoformat()
    start_date_str, end_date_str, mode_label = resolve_window(today)
    log(f"Starting build_history [{mode_label}: {start_date_str} to {end_date_str}] (budget={MAX_SCRIPT_SECONDS}s)")

    store = load_history()
    all_errs = []

    if os.environ.get("SKIP_FRED", "0").strip() != "1" and not timed_out(t0):
        all_errs.extend(update_fred_history(store, start_date_str, end_date_str, cutoff_date_str, t0))
        save_history(store)

    if os.environ.get("SKIP_YF", "0").strip() != "1" and not timed_out(t0):
        all_errs.extend(update_yahoo_history(store, start_date_str, end_date_str, cutoff_date_str, t0))
        save_history(store)

    news_cutoff_ts = int((now_utc - datetime.timedelta(days=30)).timestamp())
    store["news"] = [
        n for n in (store.get("news") or [])
        if isinstance(n, dict) and int(n.get("ts_epoch") or 0) >= news_cutoff_ts
    ]
    store["meta"]["updated_at_ist"] = now_utc.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST")
    store["meta"]["last_window_mode"] = mode_label
    store["meta"]["last_window_dates"] = f"{start_date_str} to {end_date_str}"
    store["meta"]["last_errors"] = all_errs
    save_history(store)
    log(f"Saved {HISTORY_FILE} in {time.monotonic() - t0:.1f}s | errors={len(all_errs)}")


if __name__ == "__main__":
    main()
