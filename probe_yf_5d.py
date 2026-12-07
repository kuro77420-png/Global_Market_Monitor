import datetime
import json
import time
from zoneinfo import ZoneInfo

import yfinance as yf

IST = ZoneInfo("Asia/Kolkata")
UTC = ZoneInfo("UTC")
US_EASTERN = ZoneInfo("America/New_York")

OUT_FILE = "yf_5d_probe.json"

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
    "USDINR=X": US_EASTERN,
}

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
    ],
}

# Set INCLUDE_1M = True if you also want 1-minute bars (more rows / slightly slower)
INCLUDE_1M = False
INTERVALS = ["1d", "1h", "15m", "5m"] + (["1m"] if INCLUDE_1M else [])


def _format_ts(idx_dt: object, local_tz: ZoneInfo) -> dict:
    if hasattr(idx_dt, "to_pydatetime"):
        dt = idx_dt.to_pydatetime()
    elif isinstance(idx_dt, datetime.datetime):
        dt = idx_dt
    elif isinstance(idx_dt, datetime.date):
        return {
            "raw": str(idx_dt),
            "local_date": idx_dt.isoformat(),
            "local_dt": None,
            "ist_dt": None,
        }
    else:
        return {
            "raw": str(idx_dt),
            "local_date": str(idx_dt)[:10],
            "local_dt": None,
            "ist_dt": None,
        }

    if dt.tzinfo is None:
        dt_local = dt.replace(tzinfo=local_tz)
    else:
        dt_local = dt.astimezone(local_tz)

    dt_ist = dt_local.astimezone(IST)
    return {
        "raw": dt.isoformat(),
        "local_date": dt_local.date().isoformat(),
        "local_dt": dt_local.strftime("%Y-%m-%d %H:%M:%S %Z"),
        "ist_dt": dt_ist.strftime("%d %b %Y, %I:%M:%S %p IST"),
    }


def _safe_float(val: object) -> float | None:
    if val is None:
        return None
    try:
        f = float(val)
        return None if f != f else round(f, 6)
    except (ValueError, TypeError):
        return None


def probe_symbol(sym: str, name: str, cat: str, detail: str) -> dict:
    local_tz = SYMBOL_TZ.get(sym, US_EASTERN)
    tkr = yf.Ticker(sym)
    by_interval = {}

    for iv in INTERVALS:
        try:
            df = tkr.history(period="5d", interval=iv, auto_adjust=True)
            if df is None or df.empty:
                by_interval[iv] = {
                    "count": 0,
                    "first": None,
                    "last": None,
                    "points": [],
                    "error": None,
                }
                continue

            pts = []
            for idx_dt, row in df.iterrows():
                ts_info = _format_ts(idx_dt, local_tz)
                pts.append({
                    **ts_info,
                    "open": _safe_float(row.get("Open")),
                    "high": _safe_float(row.get("High")),
                    "low": _safe_float(row.get("Low")),
                    "close": _safe_float(row.get("Close")),
                    "volume": _safe_float(row.get("Volume")),
                })

            by_interval[iv] = {
                "count": len(pts),
                "first": pts[0] if pts else None,
                "last": pts[-1] if pts else None,
                "points": pts,
                "error": None,
            }
        except Exception as exc:
            by_interval[iv] = {
                "count": 0,
                "first": None,
                "last": None,
                "points": [],
                "error": str(exc)[:200],
            }

    return {
        "symbol": sym,
        "name": name,
        "category": cat,
        "detail": detail,
        "local_tz": str(local_tz),
        "intervals": by_interval,
    }


def main() -> None:
    now_utc = datetime.datetime.now(UTC)
    report = {
        "probed_at_utc": now_utc.isoformat(),
        "probed_at_ist": now_utc.astimezone(IST).strftime("%d %b %Y, %I:%M:%S %p IST"),
        "period": "5d",
        "intervals": INTERVALS,
        "assets": {},
    }

    print(f"5D yfinance probe started at {report['probed_at_ist']} | intervals={INTERVALS}")
    print("-" * 88)

    for cat, items in YF_ASSETS.items():
        for sym, name, detail in items:
            res = probe_symbol(sym, name, cat, detail)
            report["assets"][sym] = res

            parts = []
            for iv in INTERVALS:
                info = res["intervals"][iv]
                if info["error"]:
                    parts.append(f"{iv}:ERR")
                elif info["count"] == 0:
                    parts.append(f"{iv}:0")
                else:
                    last_p = info["last"]
                    parts.append(f"{iv}:{info['count']}(last={last_p['local_date']}@{last_p['close']})")

            print(f"{sym:<12} | {name:<34} | " + " | ".join(parts))
            time.sleep(0.15)

    with open(OUT_FILE, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False)

    print("-" * 88)
    print(f"Saved full 5D data dump to {OUT_FILE}")


if __name__ == "__main__":
    main()
