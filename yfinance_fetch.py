import datetime
import json
import os
import re
import time
from zoneinfo import ZoneInfo

import yfinance as yf

IST = ZoneInfo("Asia/Kolkata")
START_TS = time.monotonic()
SCRIPT_BUDGET_SEC = 210.0

YFINANCE_HISTORY_FILE = "yfinance_history"

MARKET_RETENTION_DAYS = 730
MARKET_LOOKBACK_DAYS = 400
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


def fetch_live_price_ist(sym: str, today_ist_iso: str) -> tuple[str, float | None]:
    try:
        tkr = yf.Ticker(sym)
        fi = getattr(tkr, "fast_info", None)
        last_p = None
        if fi is not None:
            for attr in ("last_price", "regular_market_price"):
                v = fi.get(attr) if isinstance(fi, dict) else getattr(fi, attr, None)
                if v is not None and str(v) not in ("nan", "NaN"):
                    val_f = float(v)
                    if val_f > 0:
                        last_p = val_f
                        break
        if last_p is not None:
            return today_ist_iso, last_p

        h1 = tkr.history(period="2d", interval="1h", auto_adjust=True)
        if h1 is not None and not h1.empty and "Close" in h1:
            s = h1["Close"].dropna()
            if not s.empty:
                last_idx = s.index[-1]
                if hasattr(last_idx, "tzinfo") and last_idx.tzinfo is not None:
                    d_iso = last_idx.tz_convert(IST).date().isoformat()
                else:
                    d_iso = str(last_idx)[:10]
                return d_iso, float(s.iloc[-1])
    except Exception:
        pass
    return today_ist_iso, None


def align_category_series(cat_items: list[tuple[str, str, str]], tickers_store: dict, cutoff_iso: str) -> dict[str, dict[str, float]]:
    raw_maps: dict[str, dict[str, float]] = {}
    all_dates: set[str] = set()

    for sym, _, _ in cat_items:
        p_map = prune_date_map((tickers_store.get(sym) or {}).get("prices") or {}, cutoff_iso)
        raw_maps[sym] = p_map
        all_dates.update(p_map.keys())

    sorted_dates = sorted(all_dates)
    aligned_maps: dict[str, dict[str, float]] = {}

    for sym, _, _ in cat_items:
        src_map = raw_maps[sym]
        filled: dict[str, float] = {}
        last_val: float | None = None
        for d in sorted_dates:
            if d in src_map:
                last_val = float(src_map[d])
                filled[d] = last_val
            elif last_val is not None:
                filled[d] = last_val
        aligned_maps[sym] = filled

    return aligned_maps


def compute_pct_changes(aligned_map: dict[str, float]) -> dict:
    ordered = sorted((k, float(v)) for k, v in (aligned_map or {}).items())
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


def main() -> None:
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    now_ist = now_utc.astimezone(IST)
    ist_str = now_ist.strftime("%d %b %Y, %I:%M %p IST")
    today_ist_iso = now_ist.date().isoformat()

    cutoff_iso = (now_utc.date() - datetime.timedelta(days=MARKET_RETENTION_DAYS)).isoformat()
    start_iso = (now_utc.date() - datetime.timedelta(days=MARKET_LOOKBACK_DAYS)).isoformat()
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

    for cat, items in YF_ASSETS.items():
        for sym, name, detail in items:
            if time_left() < 25:
                errors.append(f"yfinance paused at {sym}: time budget")
                break
            t_entry = tickers_store.setdefault(sym, {"name": name, "category": cat, "detail": detail, "prices": {}})
            t_entry["name"] = name
            t_entry["category"] = cat
            t_entry["detail"] = detail
            prices = t_entry.setdefault("prices", {})

            try:
                df = yf.download(sym, start=start_iso, end=end_iso, interval="1d", auto_adjust=True, progress=False, threads=False)
                if df is not None and not df.empty and "Close" in df:
                    close_s = df["Close"].squeeze()
                    for idx_dt, val in close_s.items():
                        d_str = idx_dt.strftime("%Y-%m-%d") if hasattr(idx_dt, "strftime") else str(idx_dt)[:10]
                        if val is not None and str(val) not in ("nan", "NaN"):
                            prices[d_str] = float(val)
                    hist_ok += 1
            except Exception as exc:
                errors.append(f"YF hist {sym}: {sanitize_err(exc)}")

            live_dt_iso, live_px = fetch_live_price_ist(sym, today_ist_iso)
            if live_px is not None:
                prices[live_dt_iso] = float(live_px)
                live_ok += 1

            t_entry["prices"] = prune_date_map(prices, cutoff_iso)
            time.sleep(YF_SLEEP_SEC)

    aligned_sections: dict[str, list[dict]] = {}
    aligned_by_cat: dict[str, dict[str, dict[str, float]]] = {}
    common_as_of: dict[str, str | None] = {}

    for cat, items in YF_ASSETS.items():
        aligned_maps = align_category_series(items, tickers_store, cutoff_iso)
        aligned_by_cat[cat] = aligned_maps
        cat_dates = [max(m.keys()) for m in aligned_maps.values() if m]
        common_dt = max(cat_dates) if cat_dates else None
        common_as_of[cat] = common_dt

        rows = []
        for sym, name, detail in items:
            a_map = aligned_maps.get(sym) or {}
            st = compute_pct_changes(a_map)
            rows.append({
                "symbol": sym,
                "name": name,
                "detail": detail,
                "current": st.get("current"),
                "as_of": common_dt or st.get("as_of"),
                "pct_1d": st.get("pct_1d"),
                "pct_1w": st.get("pct_1w"),
                "pct_1m": st.get("pct_1m"),
                "pct_3m": st.get("pct_3m"),
                "pct_1y": st.get("pct_1y"),
            })
        aligned_sections[cat] = rows

    ratios = {}
    for r_key, cat_n, num_sym, cat_d, den_sym, r_label in [
        ("gold_silver", "commodities", "GC=F", "commodities", "SI=F", "Gold / Silver"),
        ("brent_gold", "commodities", "BZ=F", "commodities", "GC=F", "Brent / Gold"),
        ("ndx_spx", "equities", "^NDX", "equities", "^GSPC", "Nasdaq 100 / S&P 500"),
    ]:
        m_num = aligned_by_cat.get(cat_n, {}).get(num_sym) or {}
        m_den = aligned_by_cat.get(cat_d, {}).get(den_sym) or {}
        r_map = {d: (m_num[d] / m_den[d]) for d in m_num.keys() & m_den.keys() if m_den[d]}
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
        "common_as_of": common_as_of,
        "errors": errors,
        "elapsed_sec": round(time.monotonic() - START_TS, 1),
    }
    store["latest_snapshot"] = aligned_sections
    save_json_dict(YFINANCE_HISTORY_FILE, store)
    print(f"Wrote {YFINANCE_HISTORY_FILE}: hist_ok={hist_ok}, live_ok={live_ok}, as_of={common_as_of}, errors={len(errors)}")


if __name__ == "__main__":
    main()
