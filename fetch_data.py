import datetime
import json
import re
from urllib.parse import quote_plus

import feedparser
import pandas as pd
import requests
import yfinance as yf


FRED_SERIES = {
    "ust": {
        "1M": ("DGS1MO", "1M"),
        "3M": ("DGS3MO", "3M"),
        "6M": ("DGS6MO", "6M"),
        "1Y": ("DGS1", "1Y"),
        "2Y": ("DGS2", "2Y"),
        "5Y": ("DGS5", "5Y"),
        "10Y": ("DGS10", "10Y"),
        "30Y": ("DGS30", "30Y"),
    },
    "credit": {
        "us_ig_oas": ("BAMLC0A0CM", "US Corporate IG OAS"),
        "us_a_oas": ("BAMLC0A3CA", "US Single-A Corp OAS"),
        "us_bbb_oas": ("BAMLC0A4CBBB", "US BBB Corp OAS"),
        "us_hy_oas": ("BAMLH0A0HYM2", "US High Yield OAS"),
        "euro_hy_oas": ("BAMLHE00EHYIOAS", "Euro High Yield OAS"),
        "em_corp_oas": ("BAMLEMCBPIOAS", "EM Corporate Plus OAS"),
    },
}

YF_TICKERS = {
    "equities": {
        "^GSPC": ("S&P 500", "US"),
        "^IXIC": ("Nasdaq Composite", "US"),
        "^DJI": ("Dow Jones Industrial Average", "US"),
        "^BVSP": ("Bovespa", "Americas"),
        "^FTSE": ("FTSE 100", "Europe"),
        "^FCHI": ("CAC 40", "Europe"),
        "^GDAXI": ("DAX", "Europe"),
        "^N225": ("Nikkei 225", "Asia-Pacific"),
        "000001.SS": ("Shanghai Composite", "Asia-Pacific"),
        "^HSI": ("Hang Seng", "Asia-Pacific"),
        "^STI": ("Straits Times", "Asia-Pacific"),
        "^NSEI": ("Nifty 50", "India"),
    },
    "commodities": {
        "BZ=F": ("Brent Crude", "USD / bbl"),
        "GC=F": ("Gold Spot", "USD / oz"),
        "SI=F": ("Silver", "USD / oz"),
    },
    "fx": {
        "DX-Y.NYB": ("DXY", "Dollar Index"),
        "EURUSD=X": ("EUR/USD", "Euro / USD"),
        "GBPUSD=X": ("GBP/USD", "Pound / USD"),
        "JPY=X": ("USD/JPY", "USD / Yen"),
        "CNY=X": ("USD/CNY", "USD / Yuan"),
        "INR=X": ("USD/INR", "USD / Rupee"),
        "AUDUSD=X": ("AUD/USD", "Aussie / USD"),
    },
}

NEWS_QUERIES = [
    ("US", "US Treasury yields OR Federal Reserve OR US corporate bonds OR US credit spreads"),
    ("GCC", "GCC bond OR sukuk OR Saudi sovereign OR UAE sovereign OR Qatar OR Kuwait debt"),
    ("INDIA", "RBI monetary policy OR India G-Sec yield OR India inflation OR Indian corporate bonds"),
    ("EUROPE", "ECB rates OR Eurozone inflation OR UK gilts OR European credit OR France OAT"),
    ("OTHER", "Bank of Japan OR PBoC OR RBA OR global sovereign debt OR emerging market bonds"),
]

REGION_PRIORITY = {"US": 1, "GCC": 2, "INDIA": 3, "EUROPE": 4, "OTHER": 5}


def fetch_fred_series(series_id: str) -> dict:
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}"
    try:
        resp = requests.get(url, timeout=15)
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
                rows.append((dt, float(val)))
            except ValueError:
                continue
        if not rows:
            return {"latest": None, "prev_1d": None, "prev_1w": None, "prev_1m": None, "as_of": None}

        latest_dt, latest_val = rows[-1]
        prev_1d = rows[-2][1] if len(rows) >= 2 else None
        prev_1w = rows[-6][1] if len(rows) >= 6 else None
        prev_1m = rows[-22][1] if len(rows) >= 22 else None

        return {
            "latest": round(latest_val, 2),
            "chg_1d": round(latest_val - prev_1d, 2) if prev_1d is not None else None,
            "chg_1w": round(latest_val - prev_1w, 2) if prev_1w is not None else None,
            "chg_1m": round(latest_val - prev_1m, 2) if prev_1m is not None else None,
            "as_of": latest_dt,
        }
    except Exception as exc:
        return {"error": str(exc), "latest": None}


def fetch_yf_group(ticker_map: dict) -> list:
    results = []
    for symbol, meta in ticker_map.items():
        try:
            hist = yf.Ticker(symbol).history(period="1mo", interval="1d")
            if hist is None or hist.empty:
                continue
            closes = hist["Close"].dropna()
            if closes.empty:
                continue
            last_val = float(closes.iloc[-1])
            prev_1d = float(closes.iloc[-2]) if len(closes) >= 2 else None
            prev_1w = float(closes.iloc[-6]) if len(closes) >= 6 else None
            prev_1m = float(closes.iloc[0]) if len(closes) >= 2 else None

            def pct_chg(prev):
                if prev is None or prev == 0:
                    return None
                return round(((last_val - prev) / prev) * 100.0, 2)

            results.append({
                "symbol": symbol,
                "name": meta[0],
                "detail": meta[1],
                "price": round(last_val, 4 if "USD=X" in symbol or symbol == "JPY=X" else 2),
                "pct_1d": pct_chg(prev_1d),
                "pct_1w": pct_chg(prev_1w),
                "pct_1m": pct_chg(prev_1m),
                "as_of": str(closes.index[-1].date()),
            })
        except Exception as exc:
            results.append({"symbol": symbol, "name": meta[0], "error": str(exc)})
    return results


def normalize_title(title: str) -> str:
    cleaned = re.sub(r"\s+-\s+[^-]+$", "", title).lower()
    return re.sub(r"[^a-z0-9\s]", "", cleaned).strip()


def fetch_news_feeds() -> list:
    seen = set()
    items = []
    for region, query in NEWS_QUERIES:
        rss_url = f"https://news.google.com/rss/search?q={quote_plus(query)}&hl=en-US&gl=US&ceid=US:en"
        try:
            parsed = feedparser.parse(rss_url)
            for entry in parsed.entries[:12]:
                raw_title = entry.get("title", "").strip()
                if not raw_title:
                    continue
                norm = normalize_title(raw_title)
                if norm in seen:
                    continue
                seen.add(norm)

                source = "Google News"
                if " - " in raw_title:
                    parts = raw_title.rsplit(" - ", 1)
                    raw_title, source = parts[0].strip(), parts[1].strip()

                items.append({
                    "region": region,
                    "title": raw_title,
                    "source": source,
                    "published": entry.get("published", ""),
                    "link": entry.get("link", ""),
                })
        except Exception:
            continue

    items.sort(key=lambda x: REGION_PRIORITY.get(x["region"], 99))
    return items


def main():
    now_utc = datetime.datetime.now(datetime.timezone.utc).isoformat()
    payload = {
        "generated_at_utc": now_utc,
        "ust_curve": {
            label: fetch_fred_series(sid) for label, (sid, _) in FRED_SERIES["ust"].items()
        },
        "credit_oas": {
            key: {"label": label, **fetch_fred_series(sid)}
            for key, (sid, label) in FRED_SERIES["credit"].items()
        },
        "equities": fetch_yf_group(YF_TICKERS["equities"]),
        "commodities": fetch_yf_group(YF_TICKERS["commodities"]),
        "fx": fetch_yf_group(YF_TICKERS["fx"]),
        "news": fetch_news_feeds(),
    }

    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)


if __name__ == "__main__":
    main()
