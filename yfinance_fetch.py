import datetime
import json
import os
import re
import time
from zoneinfo import ZoneInfo

import pandas as pd
import yfinance as yf

IST = ZoneInfo("Asia/Kolkata")
UTC = ZoneInfo("UTC")
US_EASTERN = ZoneInfo("America/New_York")

START_TS = time.monotonic()
SCRIPT_BUDGET_SEC = 180.0

YFINANCE_HISTORY_FILE = "yfinance_history.json"
SPGGCD_XLS_FILE = "SPGGCD.xls"
SPGGCD_SHEET_NAME = "Performance Graph"

SEED_START_DATE = "2024-01-01"
INCREMENTAL_LOOKBACK_DAYS = 15
YF_SLEEP_SEC = 0.15

SYMBOL_TZ = {
    "^GSPC": US_EASTERN,
    "^NDX": US_EASTERN,
    "^DJI": US_EASTERN,
    "^RUT": US_EASTERN,
    "^FTSE": ZoneInfo("Europe/London"),
    "^GDAXI": ZoneInfo("Europe/Berlin"),
    "^STOXX50E": ZoneInfo("Europe/Berlin"),
    "^NSEI": IST,
    "^BSESN": IST,
    "^INDIAVIX": IST,
    "^N225": ZoneInfo("Asia/Tokyo"),
    "^KS11": ZoneInfo("Asia/Seoul"),
    "^HSI": ZoneInfo("Asia/Hong_Kong"),
    "000001.SS": ZoneInfo("Asia/Shanghai"),
    "URTH": US_EASTERN,
    "EEM": US_EASTERN,
    "^SPGGCD": ZoneInfo("Asia/Riyadh"),
    "^VIX": US_EASTERN,
    "BZ=F": US_EASTERN,
    "CL=F": US_EASTERN,
    "GC=F": US_EASTERN,
    "SI=F": US_EASTERN,
    "HG=F": US_EASTERN,
    "DX-Y.NYB": US_EASTERN,
    "EURUSD=X": US_EASTERN,
    "GBPUSD=X": US_EASTERN,
    "USDJPY=X": US_EASTERN,
    "USDCHF=X": US_EASTERN,
    "USDCNY=X": US_EASTERN,
    "USDINR=X": IST,
    "GBPINR=X": IST,
}

# Tuple format: (symbol, display_name, group_label)
YF_ASSETS = {
    "equities": [
        ("^GSPC", "S&P 500 (US)", "North America"),
        ("^NDX", "Nasdaq 100 (US)", "North America"),
        ("^DJI", "Dow Jones Industrial Average (US)", "North America"),
        ("^RUT", "Russell 2000 (US)", "North America"),
        ("^FTSE", "FTSE 100 (UK)", "Europe"),
        ("^GDAXI", "DAX (Germany)", "Europe"),
        ("^STOXX50E", "EURO STOXX 50 (Euro Area)", "Europe"),
        ("^SPGGCD", "S&P GCC Composite (GCC)", "GCC"),
        ("^NSEI", "Nifty 50 (India)", "APAC"),
        ("^BSESN", "S&P BSE Sensex (India)", "APAC"),
        ("^N225", "Nikkei 225 (Japan)", "APAC"),
        ("^KS11", "KOSPI (South Korea)", "APAC"),
        ("^HSI", "Hang Seng (Hong Kong)", "APAC"),
        ("000001.SS", "Shanghai Composite (China)", "APAC"),
        ("URTH", "MSCI World ETF (Global)", "Global"),
        ("EEM", "MSCI Emerging Markets ETF (EM)", "Global"),
        ("^VIX", "Cboe Volatility Index (US)", "Volatility"),
        ("^INDIAVIX", "India VIX (India)", "Volatility"),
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
        ("GBPINR=X", "GBP/INR", ""),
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


def normalize_date_map(by_date: dict, max_iso: str) -> dict:
    """Keep all valid observations up to max_iso; never delete older historical dates."""
    cleaned = {}
    for dt_str, val in (by_date or {}).items():
        if not isinstance(dt_str, str) or dt_str > max_iso:
            continue
        try:
            datetime.date.fromisoformat(dt_str)
            num = float(val)
            if num == num and num > 0:
                cleaned[dt_str] = num
        except (ValueError, TypeError):
            continue
    return dict(sorted(cleaned.items()))


def load_spggcd_excel_history(xls_path: str = SPGGCD_XLS_FILE, errors: list[str] | None = None) -> dict[str, float]:
    if not os.path.exists(xls_path):
        return {}
    out: dict[str, float] = {}
    try:
        df = pd.read_excel(xls_path, sheet_name=SPGGCD_SHEET_NAME)
        for _, row in df.iterrows():
            raw_dt = row.iloc[0] if len(row) > 0 else None
            raw_px = row.iloc[1] if len(row) > 1 else None
            if raw_dt is None or raw_px is None:
                continue
            dt_parsed = pd.to_datetime(raw_dt, errors="coerce")
            if pd.isna(dt_parsed):
                continue
            try:
                px = float(raw_px)
            except (ValueError, TypeError):
                continue
            if px == px and px > 0:
                out[dt_parsed.date().isoformat()] = px
    except Exception as exc:
        if errors is not None:
            errors.append(f"SPGGCD.xls read: {sanitize_err(exc)}")
    return dict(sorted(out.items()))


def _bar_session_date_iso(idx_dt: object, sym: str, now_utc: datetime.datetime) -> str:
    tz = SYMBOL_TZ.get(sym, US_EASTERN)
    max_local_iso = now_utc.astimezone(tz).date().isoformat()
    if hasattr(idx_dt, "tzinfo") and idx_dt.tzinfo is not None:
        d_iso = idx_dt.tz_convert(tz).date().isoformat()
    elif isinstance(idx_dt, datetime.datetime):
        d_iso = idx_dt.replace(tzinfo=UTC).astimezone(tz).date().isoformat()
    elif isinstance(idx_dt, datetime.date):
        d_iso = idx_dt.isoformat()
    else:
        d_iso = str(idx_dt)[:10]
    return min(d_iso, max_local_iso)


def fetch_latest_session_print(sym: str, now_utc: datetime.datetime) -> tuple[str | None, float | None]:
    try:
        tkr = yf.Ticker(sym)
        h1 = tkr.history(period="1d", interval="1h", auto_adjust=True)
        if h1 is not None and not h1.empty and "Close" in h1:
            s = h1["Close"].dropna()
            if not s.empty:
                d_iso = _bar_session_date_iso(s.index[-1], sym, now_utc)
                px = float(s.iloc[-1])
                if px == px and px > 0:
                    datetime.date.fromisoformat(d_iso)
                    return d_iso, px
    except Exception:
        pass
    return None, None


def compute_pct_changes(price_map: dict[str, float], anchor_date_iso: str | None = None) -> dict:
    ordered = []
    for k, v in (price_map or {}).items():
        try:
            datetime.date.fromisoformat(str(k))
            fv = float(v)
            if fv == fv and fv > 0:
                ordered.append((str(k), fv))
        except (ValueError, TypeError):
            continue
    ordered.sort(key=lambda x: x[0])
    if not ordered:
        return {
            "current": None,
            "as_of": None,
            "pct_1d": None,
            "pct_1w": None,
            "pct_1m": None,
            "pct_3m": None,
            "pct_1y": None,
        }

    if anchor_date_iso:
        eligible = [(d, v) for d, v in ordered if d <= anchor_date_iso]
        if not eligible:
            eligible = ordered
    else:
        eligible = ordered

    latest_dt_str, latest_val = eligible[-1]
    latest_dt = datetime.date.fromisoformat(latest_dt_str)

    # 1D: compare against the most recent prior trading day before latest_dt
    prior_1d = None
    for d_s, v_s in reversed(eligible[:-1]):
        if d_s < latest_dt_str and v_s > 0:
            prior_1d = v_s
            break

    # 1W / 1M / 3M / 1Y: calendar-day lookback from latest_dt, stepping back to
    # the preceding available working/trading day when target date is holiday/weekend.
    def val_on_or_before_days(days_back: int) -> float | None:
        cutoff = latest_dt - datetime.timedelta(days=days_back)
        cutoff_iso = cutoff.isoformat()
        for d_s, v_s in reversed(eligible):
            if d_s <= cutoff_iso and v_s > 0:
                return v_s
        return None

    def pct(ref: float | None) -> float | None:
        if ref is None or ref == 0:
            return None
        return ((latest_val - ref) / ref) * 100.0

    return {
        "current": latest_val,
        "as_of": latest_dt_str,
        "pct_1d": pct(prior_1d),
        "pct_1w": pct(val_on_or_before_days(7)),
        "pct_1m": pct(val_on_or_before_days(30)),
        "pct_3m": pct(val_on_or_before_days(91)),
        "pct_1y": pct(val_on_or_before_days(365)),
    }


def run_yfinance_fetch(seed_history: bool = False) -> dict:
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    ist_str = now_utc.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST")

    incremental_start_iso = (now_utc.date() - datetime.timedelta(days=INCREMENTAL_LOOKBACK_DAYS)).isoformat()
    pull_start_iso = SEED_START_DATE if seed_history else incremental_start_iso
    end_iso = (now_utc.date() + datetime.timedelta(days=1)).isoformat()
    errors: list[str] = []

    store = load_json_dict(YFINANCE_HISTORY_FILE, {
        "meta": {
            "source": "yfinance",
            "created_at_ist": ist_str,
            "last_updated_ist": ist_str,
            "retention_policy": "preserve_all_historical_years",
        },
        "tickers": {},
    })
    prev_snapshot = store.get("latest_snapshot") if isinstance(store.get("latest_snapshot"), dict) else {}
    prev_as_of = store.get("common_as_of") if isinstance(store.get("common_as_of"), dict) else {}
    prev_updated_ist = (store.get("meta") or {}).get("last_updated_ist")

    store.setdefault("meta", {})
    store["meta"].setdefault("created_at_ist", ist_str)
    store["meta"].pop("retention_days", None)
    store["meta"]["retention_policy"] = "preserve_all_historical_years"
    tickers_store = store.setdefault("tickers", {})

    active_symbols = {
        sym
        for items in YF_ASSETS.values()
        for sym, _, _ in items
    }
    for stale_sym in [k for k in list(tickers_store.keys()) if k not in active_symbols]:
        del tickers_store[stale_sym]

    spggcd_excel_prices = load_spggcd_excel_history(SPGGCD_XLS_FILE, errors) if seed_history else {}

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

            tz = SYMBOL_TZ.get(sym, US_EASTERN)
            max_local_iso = now_utc.astimezone(tz).date().isoformat()
            t_entry = tickers_store.setdefault(sym, {"name": name, "category": cat, "detail": detail, "prices": {}})
            t_entry["name"] = name
            t_entry["category"] = cat
            t_entry["detail"] = detail

            # When seeding, reset existing price history for all tickers before repopulating
            if seed_history:
                t_entry["prices"] = {}
            prices = t_entry.setdefault("prices", {})

            if seed_history and sym == "^SPGGCD" and spggcd_excel_prices:
                for d_xls, px_xls in spggcd_excel_prices.items():
                    if d_xls <= max_local_iso:
                        prices[d_xls] = px_xls

            sym_pull_start = (
                SEED_START_DATE
                if (seed_history or not prices)
                else pull_start_iso
            )

            daily_dates_seen: set[str] = set()
            try:
                df = yf.download(
                    sym,
                    start=sym_pull_start,
                    end=end_iso,
                    interval="1d",
                    auto_adjust=True,
                    progress=False,
                    threads=False,
                )
                if df is not None and not df.empty and "Close" in df:
                    close_col = df["Close"]
                    squeezed = close_col.squeeze() if hasattr(close_col, "squeeze") else close_col
                    if hasattr(squeezed, "items"):
                        for idx_dt, val in squeezed.items():
                            d_str = _bar_session_date_iso(idx_dt, sym, now_utc)
                            if val is not None and str(val) not in ("nan", "NaN"):
                                px_d = float(val)
                                if px_d == px_d and px_d > 0:
                                    daily_dates_seen.add(d_str)
                                    prices[d_str] = px_d
                    hist_ok += 1
            except Exception as exc:
                errors.append(f"YF hist {sym}: {sanitize_err(exc)}")

            sess_dt_iso, sess_px = fetch_latest_session_print(sym, now_utc)
            if sess_dt_iso and sess_px is not None and sess_px > 0:
                if sess_dt_iso not in daily_dates_seen:
                    prices[sess_dt_iso] = float(sess_px)
                    live_ok += 1

            t_entry["prices"] = normalize_date_map(prices, max_local_iso)
            time.sleep(YF_SLEEP_SEC)

    aligned_sections: dict[str, object] = {}
    common_as_of: dict[str, str | None] = {}

    for cat, items in YF_ASSETS.items():
        cat_dates: list[str] = []
        for sym, _, _ in items:
            p_map = (tickers_store.get(sym) or {}).get("prices") or {}
            valid_dates = sorted(d for d in p_map.keys() if isinstance(d, str))
            if valid_dates:
                cat_dates.append(valid_dates[-1])

        cat_anchor = max(cat_dates) if cat_dates else None
        common_as_of[cat] = cat_anchor

        rows = []
        for sym, name, detail in items:
            p_map = (tickers_store.get(sym) or {}).get("prices") or {}
            st = compute_pct_changes(p_map, anchor_date_iso=cat_anchor)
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
        aligned_sections[cat] = rows

    ratios = {}
    comm_anchor = common_as_of.get("commodities")
    eq_anchor = common_as_of.get("equities")
    for r_key, num_sym, den_sym, r_label, r_anchor in [
        ("gold_silver", "GC=F", "SI=F", "Gold / Silver", comm_anchor),
        ("gold_brent", "GC=F", "BZ=F", "Gold / Brent", comm_anchor),
        ("ndx_spx", "^NDX", "^GSPC", "Nasdaq 100 / S&P 500", eq_anchor),
    ]:
        p_num = (tickers_store.get(num_sym) or {}).get("prices") or {}
        p_den = (tickers_store.get(den_sym) or {}).get("prices") or {}
        r_map = {d: (p_num[d] / p_den[d]) for d in p_num.keys() & p_den.keys() if p_den[d]}
        st = compute_pct_changes(r_map, anchor_date_iso=r_anchor)
        st["label"] = r_label
        ratios[r_key] = st
    aligned_sections["ratios"] = ratios

    if prev_snapshot:
        store["previous_fallback"] = {
            "last_updated_ist": prev_updated_ist,
            "common_as_of": prev_as_of,
            "latest_snapshot": prev_snapshot,
        }

    store["meta"]["last_updated_ist"] = ist_str
    store["meta"]["last_updated_utc"] = now_utc.isoformat()
    store["meta"]["common_as_of"] = common_as_of
    store["meta"]["diagnostics"] = {
        "hist_ok": hist_ok,
        "live_ok": live_ok,
        "seed_history": seed_history,
        "spggcd_xls_loaded": len(spggcd_excel_prices),
        "common_as_of": common_as_of,
        "errors": errors,
        "elapsed_sec": round(time.monotonic() - START_TS, 1),
    }
    store["latest_snapshot"] = aligned_sections

    save_json_dict(YFINANCE_HISTORY_FILE, store)
    print(f"Wrote {YFINANCE_HISTORY_FILE}: hist_ok={hist_ok}, live_ok={live_ok}, errors={len(errors)}")
    return store


def main() -> None:
    seed_mode = os.environ.get("SEED_HISTORY", "false").strip().lower() in ("1", "true", "yes")
    run_yfinance_fetch(seed_history=seed_mode)


if __name__ == "__main__":
    main()
