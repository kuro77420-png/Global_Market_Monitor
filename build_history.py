import datetime
import json
import os
import time
import requests
import yfinance as yf
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
HISTORY_FILE = "History.json"
DEFAULT_SEED_DAYS = 730
DEFAULT_INC_DAYS = 10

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


def load_history() -> dict:
    if not os.path.exists(HISTORY_FILE):
        return {
            "meta": {"window_days": 730, "news_window_days": 30},
            "fred": {},
            "yahoo": {},
            "news": [],
        }
    with open(HISTORY_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)
    data.setdefault("meta", {"window_days": 730, "news_window_days": 30})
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


def fetch_fred_rows(series_id: str, start_date_str: str) -> list:
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}&cosd={start_date_str}"
    resp = requests.get(url, headers=HTTP_HEADERS, timeout=(5, 15))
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
    return rows


def update_fred_history(store: dict, start_date_str: str, cutoff_date_str: str) -> None:
    all_ids = []
    for grp in ("ust", "sov_10y", "credit", "macro_series"):
        all_ids.extend(FRED_SERIES[grp].values())

    ok_count = 0
    for sid in all_ids:
        try:
            rows = fetch_fred_rows(sid, start_date_str)
            if rows:
                store["fred"][sid] = merge_series_rows(store["fred"].get(sid), rows, cutoff_date_str)
                ok_count += 1
                print(f"FRED {sid}: ok ({len(rows)} rows)", flush=True)
            else:
                print(f"FRED {sid}: empty", flush=True)
        except Exception as exc:
            print(f"FRED {sid}: failed ({type(exc).__name__}), continuing...", flush=True)
    print(f"FRED summary: {ok_count}/{len(all_ids)} updated.", flush=True)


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


def update_yahoo_history(store: dict, start_date_str: str, end_date_str: str, cutoff_date_str: str) -> None:
    all_syms = [s for grp in YF_GROUPS.values() for s in grp]
    try:
        df = yf.download(
            tickers=" ".join(all_syms),
            start=start_date_str,
            end=end_date_str,
            interval="1d",
            group_by="ticker",
            auto_adjust=False,
            threads=False,
            progress=False,
            timeout=15,
        )
    except Exception as exc:
        print(f"YF batch failed ({type(exc).__name__}), skipping...", flush=True)
        return

    for sym in all_syms:
        try:
            closes = extract_closes(df, sym)
            if closes is None or closes.empty:
                continue
            new_rows = [[str(idx.date()), round(float(val), 4)] for idx, val in closes.items()]
            store["yahoo"][sym] = merge_series_rows(store["yahoo"].get(sym), new_rows, cutoff_date_str)
        except Exception as exc:
            print(f"YF {sym}: failed ({type(exc).__name__}), continuing...", flush=True)


def main():
    t0 = time.monotonic()
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    today = now_utc.date()
    seed_mode = os.environ.get("SEED_HISTORY", "0").strip() == "1"
    lookback_days = DEFAULT_SEED_DAYS if seed_mode else DEFAULT_INC_DAYS

    start_date_str = (today - datetime.timedelta(days=lookback_days)).isoformat()
    end_date_str = (today + datetime.timedelta(days=1)).isoformat()
    cutoff_date_str = (today - datetime.timedelta(days=730)).isoformat()

    store = load_history()
    update_fred_history(store, start_date_str, cutoff_date_str)
    store["meta"]["updated_at_ist"] = now_utc.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST")
    store["meta"]["lookback_days_fetched"] = lookback_days
    save_history(store)

    update_yahoo_history(store, start_date_str, end_date_str, cutoff_date_str)

    news_cutoff_ts = int((now_utc - datetime.timedelta(days=30)).timestamp())
    store["news"] = [
        n for n in (store.get("news") or [])
        if isinstance(n, dict) and int(n.get("ts_epoch") or 0) >= news_cutoff_ts
    ]
    store["meta"]["updated_at_ist"] = now_utc.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST")
    save_history(store)
    print(f"Saved {HISTORY_FILE} (lookback={lookback_days}d) in {time.monotonic() - t0:.1f}s", flush=True)


if __name__ == "__main__":
    main()
