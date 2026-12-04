import datetime
import json
import os
import re
import time
from zoneinfo import ZoneInfo

import requests
import yfinance as yf

IST = ZoneInfo("Asia/Kolkata")
START_TS = time.monotonic()
SCRIPT_BUDGET_SEC = 180.0

YFINANCE_HISTORY_FILE = "yfinance_history.json"

MARKET_RETENTION_DAYS = 730
INCREMENTAL_LOOKBACK_DAYS = 45
YF_SLEEP_SEC = 0.15

YF_ASSETS = {
    "equities": [
        ("^GSPC", "S&P 500", "N.AM"),
        ("^NDX", "Nasdaq 100", "N.AM"),
        ("^DJI", "Dow Jones Industrial Average", "N.AM"),
        ("^RUT", "Russell 2000", "N.AM"),
        ("^FTSE", "FTSE 100", "EURO"),
        ("^GDAXI", "DAX", "EURO"),
        ("^STOXX50E", "EURO STOXX 50", "EURO"),
        ("^NSEI", "Nifty 50", "APAC"),
        ("^BSESN", "S&P BSE Sensex", "APAC"),
        ("^N225", "Nikkei 225", "APAC"),
        ("^KS11", "KOSPI", "APAC"),
        ("^HSI", "Hang Seng", "APAC"),
        ("000001.SS", "Shanghai Composite", "APAC"),
    ],
    "commodities": [
        ("BZ=F", "Brent Crude", "USD / bbl"),
        ("CL=F", "WTI Crude", "USD / bbl"),
        ("GC=F", "Gold Spot", "USD / oz"),
        ("SI=F", "Silver", "USD / oz"),
        ("HG=F", "Copper", "USD / lb"),
    ],
    "fx": [
        ("DX-Y.NYB", "DXY", ""),
        ("EURUSD=X", "EUR/USD", ""),
        ("GBPUSD=X", "GBP/USD", ""),
        ("USDJPY=X", "USD/JPY", ""),
        ("USDCHF=X", "USD/CHF", ""),
        ("USDCNY=X", "USD/CNY", ""),
        ("USDINR=X", "USD/INR", ""),
    ],
}

HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    ),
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


def fetch_latest_intraday_ist(sym: str) -> tuple[str | None, float | None]:
    """Return (IST date YYYY-MM-DD, latest price) from recent intraday/fast_info if valid."""
    try:
        tkr = yf.Ticker(sym)
        h1 = tkr.history(period="2d", interval="1h", auto_adjust=True)
        if h1 is not None and not h1.empty and "Close" in h1:
            s = h1["Close"].dropna()
            if not s.empty:
                last_idx = s.index[-1]
                if hasattr(last_idx, "tzinfo") and last_idx.tzinfo is not None:
                    d_iso = last_idx.tz_convert(IST).date().isoformat()
                else:
                    d_iso = str(last_idx)[:10]
                px = float(s.iloc[-1])
                if px > 0:
                    datetime.date.fromisoformat(d_iso)
                    return d_iso, px

        fi = getattr(tkr, "fast_info", None)
        if fi is not None:
            for attr in ("last_price", "regular_market_price"):
                v = fi.get(attr) if isinstance(fi, dict) else getattr(fi, attr, None)
                if v is not None and str(v) not in ("nan", "NaN"):
                    val_f = float(v)
                    if val_f > 0:
                        return None, val_f
    except Exception:
        pass
    return None, None


def compute_pct_changes(price_map: dict[str, float]) -> dict:
    ordered = sorted((k, float(v)) for k, v in (price_map or {}).items())
    if not ordered:
        return {"current": None, "as_of": None}

    latest_dt_str, latest_val = ordered[-1]
    latest_dt = datetime.date.fromisoformat(latest_dt_str)

    def val_on_or_before_days(days_back: int) -> float | None:
        cutoff = latest_dt - datetime.timedelta(days=days_back)
        cands = [v for d, v in ordered if datetime.date.fromisoformat(d) <= cutoff]
        return cands[-1] if cands else None

    prior_1d = ordered[-2][1] if len(ordered) >= 2 else None

    def pct(ref: float | None) -> float | None:
        if ref is None or ref == 0:
            return None
        return round(((latest_val - ref) / ref) * 100.0, 2)

    return {
        "current": round(latest_val, 2),
        "as_of": latest_dt_str,
        "pct_1d": pct(prior_1d),
        "pct_1w": pct(val_on_or_before_days(7)),
        "pct_1m": pct(val_on_or_before_days(30)),
        "pct_3m": pct(val_on_or_before_days(91)),
        "pct_1y": pct(val_on_or_before_days(365)),
    }


def run_yfinance_fetch(seed_history: bool = False) -> dict:
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    now_ist = now_utc.astimezone(IST)
    ist_str = now_ist.strftime("%d %b %Y, %I:%M %p IST")

    retention_cutoff_iso = (now_utc.date() - datetime.timedelta(days=MARKET_RETENTION_DAYS)).isoformat()
    pull_start_iso = (
        retention_cutoff_iso
        if seed_history
        else (now_utc.date() - datetime.timedelta(days=INCREMENTAL_LOOKBACK_DAYS)).isoformat()
    )
    end_iso = (now_utc.date() + datetime.timedelta(days=1)).isoformat()
    errors: list[str] = []

    store = load_json_dict(YFINANCE_HISTORY_FILE, {
        "meta": {
            "source": "yfinance",
            "created_at_ist": ist_str,
            "last_updated_ist": ist_str,
            "retention_days": MARKET_RETENTION_DAYS,
        },
        "tickers": {},
    })
    store.setdefault("meta", {})
    store["meta"].setdefault("created_at_ist", ist_str)
    store["meta"]["retention_days"] = MARKET_RETENTION_DAYS
    tickers_store = store.setdefault("tickers", {})

    hist_ok = 0
    live_ok = 0
    stop_early = False

    for cat, items in YF_ASSETS.items():
        if stop_early:
            break
        for sym, name, detail in items:
            if time_left() < 20:
                errors.append(f"yfinance paused at {sym}: time budget")
                stop_early = True
                break

            t_entry = tickers_store.setdefault(sym, {"name": name, "category": cat, "detail": detail, "prices": {}})
            t_entry["name"] = name
            t_entry["category"] = cat
            t_entry["detail"] = detail
            prices = t_entry.setdefault("prices", {})

            try:
                df = yf.download(
                    sym,
                    start=pull_start_iso,
                    end=end_iso,
                    interval="1d",
                    auto_adjust=True,
                    progress=False,
                    threads=False,
                )
                if df is not None and not df.empty and "Close" in df:
                    close_s = df["Close"].squeeze()
                    for idx_dt, val in close_s.items():
                        d_str = idx_dt.strftime("%Y-%m-%d") if hasattr(idx_dt, "strftime") else str(idx_dt)[:10]
                        if val is not None and str(val) not in ("nan", "NaN"):
                            prices[d_str] = float(val)
                    hist_ok += 1
            except Exception as exc:
                errors.append(f"YF hist {sym}: {sanitize_err(exc)}")

            intraday_dt_iso, intraday_px = fetch_latest_intraday_ist(sym)
            if intraday_dt_iso and intraday_px is not None:
                prices[intraday_dt_iso] = float(intraday_px)
                live_ok += 1

            t_entry["prices"] = prune_date_map(prices, retention_cutoff_iso)
            time.sleep(YF_SLEEP_SEC)

    aligned_sections: dict[str, object] = {}
    common_as_of: dict[str, str | None] = {}

    for cat, items in YF_ASSETS.items():
        cat_dates: list[str] = []
        rows = []
        for sym, name, detail in items:
            p_map = (tickers_store.get(sym) or {}).get("prices") or {}
            st = compute_pct_changes(p_map)
            if st.get("as_of"):
                cat_dates.append(st["as_of"])
            rows.append({
                "symbol": sym,
                "name": name,
                "detail": detail,
                "current": st.get("current"),
                "as_of": st.get("as_of"),
                "pct_1d": st.get("pct_1d"),
                "pct_1w": st.get("pct_1w"),
                "pct_1m": st.get("pct_1m"),
                "pct_3m": st.get("pct_3m"),
                "pct_1y": st.get("pct_1y"),
            })
        common_as_of[cat] = max(cat_dates) if cat_dates else None
        for r in rows:
            if common_as_of[cat]:
                r["as_of"] = common_as_of[cat]
        aligned_sections[cat] = rows

    ratios = {}
    for r_key, num_sym, den_sym, r_label in [
        ("gold_silver", "GC=F", "SI=F", "Gold / Silver"),
        ("brent_gold", "BZ=F", "GC=F", "Brent / Gold"),
        ("ndx_spx", "^NDX", "^GSPC", "Nasdaq 100 / S&P 500"),
    ]:
        p_num = (tickers_store.get(num_sym) or {}).get("prices") or {}
        p_den = (tickers_store.get(den_sym) or {}).get("prices") or {}
        r_map = {d: (p_num[d] / p_den[d]) for d in p_num.keys() & p_den.keys() if p_den[d]}
        st = compute_pct_changes(r_map)
        st["label"] = r_label
        ratios[r_key] = st
    aligned_sections["ratios"] = ratios

    store["meta"]["last_updated_ist"] = ist_str
    store["meta"]["last_updated_utc"] = now_utc.isoformat()
    store["meta"]["common_as_of"] = common_as_of
    store["meta"]["diagnostics"] = {
        "hist_ok": hist_ok,
        "live_ok": live_ok,
        "seed_history": seed_history,
        "common_as_of": common_as_of,
        "errors": errors,
        "elapsed_sec": round(time.monotonic() - START_TS, 1),
    }
    store["latest_snapshot"] = aligned_sections

    save_json_dict(YFINANCE_HISTORY_FILE, store)
    print(f"Wrote {YFINANCE_HISTORY_FILE}: hist_ok={hist_ok}, live_ok={live_ok}, errors={len(errors)}")
    return store


def main() -> None:
    seed_mode = os.environ.get("SEED_HISTORY", "").strip().lower() in ("1", "true", "yes")
    run_yfinance_fetch(seed_history=seed_mode)


if __name__ == "__main__":
    main()
