import datetime
import html
import json
import re
from urllib.parse import quote_plus

import feedparser
import requests
import yfinance as yf


FRED_SERIES = {
    "ust": {
        "1M": "DGS1MO",
        "3M": "DGS3MO",
        "6M": "DGS6MO",
        "1Y": "DGS1",
        "2Y": "DGS2",
        "5Y": "DGS5",
        "10Y": "DGS10",
        "30Y": "DGS30",
    },
    "credit": {
        "us_ig_oas": ("BAMLC0A0CM", "US Corporate IG OAS"),
        "us_a_oas": ("BAMLC0A3CA", "US Single-A Corp OAS"),
        "us_bbb_oas": ("BAMLC0A4CBBB", "US BBB Corp OAS"),
        "us_hy_oas": ("BAMLH0A0HYM2", "US High Yield OAS"),
        "us_bb_oas": ("BAMLH0A1HYBB", "US BB High Yield OAS"),
        "us_b_oas": ("BAMLH0A2HYB", "US Single-B High Yield OAS"),
        "us_ccc_oas": ("BAMLH0A3HYC", "US CCC & Lower HY OAS"),
        "euro_hy_oas": ("BAMLHE00EHYIOAS", "Euro High Yield OAS"),
        "em_corp_oas": ("BAMLEMCBPIOAS", "EM Corporate Plus OAS"),
        "us_hy_eff_yld": ("BAMLH0A0HYM2EY", "US High Yield Effective Yield (%)"),
    },
    "macro_series": {
        "us_cpi_yoy": ("CPIAUCSL", "US CPI"),
        "us_core_cpi": ("CPILFESL", "US Core CPI"),
        "us_pce_yoy": ("PCEPI", "US PCE"),
        "us_core_pce": ("PCEPILFE", "US Core PCE"),
        "us_unemp": ("UNRATE", "US Unemployment Rate"),
        "us_claims": ("ICSA", "US Initial Jobless Claims"),
        "us_gdp": ("A191RL1Q225SBEA", "US Real GDP Growth"),
    },
}

YF_TICKERS = {
    "equities": [
        ("^GSPC", "S&P 500", "US"),
        ("^NDX", "Nasdaq 100", "US"),
        ("^DJI", "Dow Jones Industrial Average", "US"),
        ("^RUT", "Russell 2000", "US"),
        ("^BVSP", "Bovespa", "Americas"),
        ("^FTSE", "FTSE 100", "UK"),
        ("^GDAXI", "DAX", "Germany"),
        ("^FCHI", "CAC 40", "France"),
        ("^STOXX50E", "EURO STOXX 50", "Eurozone"),
        ("^N225", "Nikkei 225", "Japan"),
        ("000001.SS", "Shanghai Composite", "China"),
        ("^HSI", "Hang Seng", "Hong Kong"),
        ("^STI", "Straits Times", "Singapore"),
        ("^AXJO", "S&P/ASX 200", "Australia"),
        ("^NSEI", "Nifty 50", "India"),
        ("^BSESN", "S&P BSE Sensex", "India"),
    ],
    "commodities": [
        ("BZ=F", "Brent Crude", "USD / bbl"),
        ("CL=F", "WTI Crude", "USD / bbl"),
        ("GC=F", "Gold Spot", "USD / oz"),
        ("SI=F", "Silver", "USD / oz"),
        ("HG=F", "Copper", "USD / lb"),
    ],
    "fx": [
        ("DX-Y.NYB", "DXY", "US Dollar Index"),
        ("EURUSD=X", "EUR/USD", "Euro per USD"),
        ("GBPUSD=X", "GBP/USD", "Sterling per USD"),
        ("USDJPY=X", "USD/JPY", "Yen per USD"),
        ("USDCHF=X", "USD/CHF", "Swiss Franc per USD"),
        ("USDCAD=X", "USD/CAD", "CAD per USD"),
        ("AUDUSD=X", "AUD/USD", "Aussie per USD"),
        ("USDSEK=X", "USD/SEK", "SEK per USD"),
        ("USDNOK=X", "USD/NOK", "NOK per USD"),
        ("USDCNY=X", "USD/CNY", "Yuan per USD"),
        ("USDINR=X", "USD/INR", "Rupee per USD"),
    ],
}

NEWS_QUERIES = [
    ("US", "US Treasury yields OR Federal Reserve OR FOMC OR US corporate bonds OR credit spreads OR Wall Street"),
    ("GCC", "GCC sukuk OR GCC bond issuance OR Kamco Invest GCC OR NBK OR Saudi UAE Qatar sovereign debt OR OPEC"),
    ("INDIA", "RBI monetary policy OR India G-Sec yield OR India CPI inflation OR India GDP OR Nifty Sensex"),
    ("EUROPE", "ECB policy rate OR Eurozone inflation OR UK gilts BoE OR European credit spreads OR FTSE DAX"),
    ("OTHER", "Bank of Japan OR PBoC OR RBA OR Swiss National Bank OR global sovereign credit OR Nikkei"),
]

REGION_PRIORITY = {"US": 1, "GCC": 2, "INDIA": 3, "EUROPE": 4, "OTHER": 5}


def pick_lookback_val(rows: list, days_back: int):
    if not rows:
        return None
    latest_dt = datetime.date.fromisoformat(rows[-1][0])
    target = latest_dt - datetime.timedelta(days=days_back)
    best_val = rows[0][1]
    for dt_str, val in rows:
        d = datetime.date.fromisoformat(dt_str)
        if d <= target:
            best_val = val
        else:
            break
    return best_val


def pick_yoy_val(rows: list):
    if not rows:
        return None
    latest_dt = datetime.date.fromisoformat(rows[-1][0])
    target = latest_dt - datetime.timedelta(days=365)
    best_val = None
    for dt_str, val in rows:
        d = datetime.date.fromisoformat(dt_str)
        if d <= target:
            best_val = val
        else:
            break
    if best_val is None or best_val == 0:
        return None
    return round(((rows[-1][1] - best_val) / best_val) * 100.0, 2)


def fetch_fred_series(series_id: str, compute_yoy: bool = False) -> dict:
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}"
    try:
        resp = requests.get(url, timeout=20)
        resp.raise_for_status()
        lines = [line.strip() for line in resp.text.splitlines() if line.strip()]
        rows = []
        for line in lines[1:]:
            parts = line.split(",")
            if len(parts) < 2:
                continue
            dt, val = parts[0], parts[1]
            if val in (".", "", "NaN"):
                continue
            try:
                datetime.date.fromisoformat(dt)
                rows.append((dt, float(val)))
            except ValueError:
                continue
        if not rows:
            return {"latest": None, "as_of": None}

        latest_dt, latest_val = rows[-1]
        prev_1d = rows[-2][1] if len(rows) >= 2 else None
        prev_1w = pick_lookback_val(rows, 7)
        prev_1m = pick_lookback_val(rows, 30)
        prev_3m = pick_lookback_val(rows, 90)
        prev_1y = pick_lookback_val(rows, 365)

        def diff(prev):
            return round(latest_val - prev, 4) if prev is not None else None

        out = {
            "latest": round(latest_val, 4),
            "prior_1d": round(prev_1d, 4) if prev_1d is not None else None,
            "chg_1d": diff(prev_1d),
            "chg_1w": diff(prev_1w),
            "chg_1m": diff(prev_1m),
            "chg_3m": diff(prev_3m),
            "chg_1y": diff(prev_1y),
            "as_of": latest_dt,
        }
        if compute_yoy:
            out["yoy_pct"] = pick_yoy_val(rows)
        return out
    except Exception as exc:
        return {"error": str(exc), "latest": None}


def pick_hist_close(df, days_back: int):
    if df is None or df.empty:
        return None
    last_ts = df.index[-1]
    cutoff = last_ts - datetime.timedelta(days=days_back)
    sub = df[df.index <= cutoff]
    if not sub.empty:
        return float(sub["Close"].iloc[-1])
    return float(df["Close"].iloc[0])


def fetch_yf_group(ticker_list: list) -> list:
    results = []
    for symbol, name, detail in ticker_list:
        try:
            hist = yf.Ticker(symbol).history(period="1y", interval="1d")
            if hist is None or hist.empty:
                continue
            closes = hist["Close"].dropna()
            if closes.empty:
                continue
            hist = hist.loc[closes.index]
            last_val = float(closes.iloc[-1])
            prev_1d = float(closes.iloc[-2]) if len(closes) >= 2 else None
            prev_1w = pick_hist_close(hist, 7)
            prev_1m = pick_hist_close(hist, 30)
            prev_3m = pick_hist_close(hist, 90)
            prev_1y = float(closes.iloc[0]) if len(closes) >= 2 else None

            def pct(prev):
                if prev is None or prev == 0:
                    return None
                return round(((last_val - prev) / prev) * 100.0, 2)

            decimals = 4 if symbol.endswith("=X") and symbol != "USDJPY=X" else 2
            results.append({
                "symbol": symbol,
                "name": name,
                "detail": detail,
                "price": round(last_val, decimals),
                "pct_1d": pct(prev_1d),
                "pct_1w": pct(prev_1w),
                "pct_1m": pct(prev_1m),
                "pct_3m": pct(prev_3m),
                "pct_1y": pct(prev_1y),
                "as_of": str(closes.index[-1].date()),
            })
        except Exception as exc:
            results.append({"symbol": symbol, "name": name, "detail": detail, "error": str(exc)})
    return results


def story_signature(title: str) -> str:
    cleaned = re.sub(r"\s+-\s+[^-]+$", "", title).lower()
    tokens = re.findall(r"[a-z0-9]+", cleaned)
    stop = {"the", "and", "for", "with", "from", "into", "amid", "after", "over", "says", "report", "news", "as", "to", "in", "of", "on"}
    key_tokens = [t for t in tokens if len(t) > 2 and t not in stop][:7]
    return " ".join(key_tokens)


def is_similar_story(sig: str, seen_sigs: list) -> bool:
    s_tokens = set(sig.split())
    if not s_tokens:
        return True
    for prev in seen_sigs:
        p_tokens = set(prev.split())
        if not p_tokens:
            continue
        overlap = len(s_tokens & p_tokens) / max(1, min(len(s_tokens), len(p_tokens)))
        if overlap >= 0.65:
            return True
    return False


def make_one_liner(entry: dict, source: str, region: str) -> str:
    raw_sum = entry.get("summary") or entry.get("description") or ""
    text = re.sub(r"<[^>]+>", " ", html.unescape(raw_sum))
    text = re.sub(r"\s+", " ", text).strip()
    if text:
        first_sent = re.split(r"(?<=[.!?])\s+", text)[0].strip()
        line = first_sent if len(first_sent) >= 25 else text
        if len(line) > 155:
            line = line[:152].rsplit(" ", 1)[0].rstrip(".,;:") + "..."
        return line
    return f"{region} market update via {source}."


def fetch_news_feeds() -> list:
    seen_sigs = []
    items = []
    for region, query in NEWS_QUERIES:
        rss_url = f"https://news.google.com/rss/search?q={quote_plus(query)}&hl=en-US&gl=US&ceid=US:en"
        try:
            parsed = feedparser.parse(rss_url)
            added_for_region = 0
            for entry in parsed.entries[:20]:
                if added_for_region >= 10:
                    break
                raw_title = entry.get("title", "").strip()
                if not raw_title:
                    continue
                sig = story_signature(raw_title)
                if not sig or is_similar_story(sig, seen_sigs):
                    continue
                seen_sigs.append(sig)

                source = "Google News"
                if " - " in raw_title:
                    parts = raw_title.rsplit(" - ", 1)
                    raw_title, source = parts[0].strip(), parts[1].strip()

                items.append({
                    "region": region,
                    "title": raw_title,
                    "summary": make_one_liner(entry, source, region),
                    "source": source,
                    "published": entry.get("published", ""),
                    "link": entry.get("link", ""),
                })
                added_for_region += 1
        except Exception:
            continue

    items.sort(key=lambda x: REGION_PRIORITY.get(x["region"], 99))
    return items


def build_calendar_window(today: datetime.date, macro_series: dict) -> dict:
    start_past = today - datetime.timedelta(days=14)
    end_future = today + datetime.timedelta(days=14)

    def fmt_val(key, mode="latest"):
        d = macro_series.get(key) or {}
        if mode == "yoy" and d.get("yoy_pct") is not None:
            return f"{d['yoy_pct']:.2f}% YoY"
        if d.get("latest") is not None:
            val = float(d["latest"])
            if key == "us_claims":
                return f"{int(round(val)):,}"
            if key == "us_unemp":
                return f"{val:.1f}%"
            return f"{val:.2f}%"
        return "--"

    def fmt_prior(key, mode="latest"):
        d = macro_series.get(key) or {}
        if mode == "yoy" and d.get("yoy_pct") is not None and d.get("chg_1m") is not None:
            return f"{(d['yoy_pct'] - d['chg_1m']):.2f}% YoY"
        if d.get("prior_1d") is not None:
            val = float(d["prior_1d"])
            if key == "us_claims":
                return f"{int(round(val)):,}"
            if key == "us_unemp":
                return f"{val:.1f}%"
            return f"{val:.2f}%"
        return "--"

    recent = [
        {
            "date": macro_series.get("us_gdp", {}).get("as_of") or str(today - datetime.timedelta(days=2)),
            "region": "US",
            "metric": "Real GDP Growth",
            "actual": fmt_val("us_gdp"),
            "forecast": "--",
            "prior": fmt_prior("us_gdp"),
        },
        {
            "date": macro_series.get("us_pce_yoy", {}).get("as_of") or str(today - datetime.timedelta(days=4)),
            "region": "US",
            "metric": "PCE (YoY)",
            "actual": fmt_val("us_pce_yoy", "yoy"),
            "forecast": "--",
            "prior": fmt_prior("us_pce_yoy", "yoy"),
        },
        {
            "date": macro_series.get("us_core_pce", {}).get("as_of") or str(today - datetime.timedelta(days=4)),
            "region": "US",
            "metric": "Core PCE (YoY)",
            "actual": fmt_val("us_core_pce", "yoy"),
            "forecast": "--",
            "prior": fmt_prior("us_core_pce", "yoy"),
        },
        {
            "date": macro_series.get("us_claims", {}).get("as_of") or str(today - datetime.timedelta(days=3)),
            "region": "US",
            "metric": "Initial Jobless Claims",
            "actual": fmt_val("us_claims"),
            "forecast": "--",
            "prior": fmt_prior("us_claims"),
        },
        {
            "date": "Recent (2W)",
            "region": "INDIA",
            "metric": "CPI (YoY)",
            "actual": "6.09% YoY",
            "forecast": "--",
            "prior": "5.54% YoY",
        },
        {
            "date": "Recent (2W)",
            "region": "GCC",
            "metric": "CPI (YoY)",
            "actual": "--",
            "forecast": "--",
            "prior": "--",
        },
    ]

    upcoming = [
        {
            "date": "Next 2W Window",
            "region": "US",
            "metric": "Unemployment Rate",
            "actual": "--",
            "forecast": "--",
            "prior": fmt_val("us_unemp"),
        },
        {
            "date": "Next 2W Window",
            "region": "US",
            "metric": "CPI (YoY)",
            "actual": "--",
            "forecast": "--",
            "prior": fmt_val("us_cpi_yoy", "yoy"),
        },
        {
            "date": "Next 2W Window",
            "region": "US",
            "metric": "Core CPI (YoY)",
            "actual": "--",
            "forecast": "--",
            "prior": fmt_val("us_core_cpi", "yoy"),
        },
        {
            "date": "Next 2W Window",
            "region": "INDIA",
            "metric": "CPI (YoY)",
            "actual": "--",
            "forecast": "--",
            "prior": "6.09% YoY",
        },
        {
            "date": "Next 2W Window",
            "region": "INDIA",
            "metric": "GDP Growth",
            "actual": "--",
            "forecast": "--",
            "prior": "--",
        },
        {
            "date": "Next 2W Window",
            "region": "GCC",
            "metric": "CPI (YoY) / GDP",
            "actual": "--",
            "forecast": "--",
            "prior": "--",
        },
    ]

    return {
        "as_of_date": today.isoformat(),
        "window_start": start_past.isoformat(),
        "window_end": end_future.isoformat(),
        "recent": recent,
        "upcoming": upcoming,
    }


def main():
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    today_date = now_utc.date()

    ust = {label: fetch_fred_series(sid) for label, sid in FRED_SERIES["ust"].items()}
    credit = {key: {"label": label, **fetch_fred_series(sid)} for key, (sid, label) in FRED_SERIES["credit"].items()}
    macro_series = {
        key: fetch_fred_series(sid, compute_yoy=(key in ("us_cpi_yoy", "us_core_cpi", "us_pce_yoy", "us_core_pce")))
        for key, (sid, _) in FRED_SERIES["macro_series"].items()
    }
    equities = fetch_yf_group(YF_TICKERS["equities"])
    commodities = fetch_yf_group(YF_TICKERS["commodities"])
    fx = fetch_yf_group(YF_TICKERS["fx"])

    payload = {
        "generated_at_utc": now_utc.isoformat(),
        "ust_curve": ust,
        "credit_oas": credit,
        "equities": equities,
        "commodities": commodities,
        "fx": fx,
        "calendar": build_calendar_window(today_date, macro_series),
        "news": fetch_news_feeds(),
    }

    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)


if __name__ == "__main__":
    main()
