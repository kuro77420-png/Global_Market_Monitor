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
    ("US", "US Treasury yields OR Federal Reserve OR FOMC OR US corporate bonds OR IG HY credit spreads"),
    ("GCC", "GCC sukuk OR GCC bond issuance OR Kamco Invest GCC OR Saudi UAE Qatar sovereign debt OR OPEC"),
    ("INDIA", "RBI monetary policy OR India G-Sec yield OR India CPI inflation OR India GDP OR Indian credit"),
    ("EUROPE", "ECB policy rate OR Eurozone inflation OR UK gilts BoE OR European credit spreads OR OAT Bund"),
    ("OTHER", "Bank of Japan OR PBoC OR RBA OR Swiss National Bank OR global sovereign credit"),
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


def fetch_fred_series(series_id: str) -> dict:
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

        return {
            "latest": round(latest_val, 4),
            "chg_1d": diff(prev_1d),
            "chg_1w": diff(prev_1w),
            "chg_1m": diff(prev_1m),
            "chg_3m": diff(prev_3m),
            "chg_1y": diff(prev_1y),
            "as_of": latest_dt,
        }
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


def normalize_title(title: str) -> str:
    cleaned = re.sub(r"\s+-\s+[^-]+\$", "", title).lower()
    return re.sub(r"[^a-z0-9\s]", "", cleaned).strip()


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
    seen = set()
    items = []
    for region, query in NEWS_QUERIES:
        rss_url = f"https://news.google.com/rss/search?q={quote_plus(query)}&hl=en-US&gl=US&ceid=US:en"
        try:
            parsed = feedparser.parse(rss_url)
            for entry in parsed.entries[:15]:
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
                    "summary": make_one_liner(entry, source, region),
                    "source": source,
                    "published": entry.get("published", ""),
                    "link": entry.get("link", ""),
                })
        except Exception:
            continue

    items.sort(key=lambda x: REGION_PRIORITY.get(x["region"], 99))
    return items


def build_metrics_summary(ust: dict, credit: dict, equities: list, commodities: list, fx: list) -> dict:
    def bps_spread(k1, k2):
        v1 = ust.get(k1, {}).get("latest")
        v2 = ust.get(k2, {}).get("latest")
        if v1 is None or v2 is None:
            return None
        return round((float(v1) - float(v2)) * 100)

    def top_mover(items, field="pct_1w"):
        valid = [x for x in items if isinstance(x.get(field), (int, float))]
        if not valid:
            return None
        best = max(valid, key=lambda x: abs(x[field]))
        return {"name": best["name"], "val": best[field]}

    return {
        "spread_2s10s_bps": bps_spread("10Y", "2Y"),
        "spread_3m10y_bps": bps_spread("10Y", "3M"),
        "top_credit_1w": top_mover(
            [{"name": v.get("label", k), "pct_1w": round(v["chg_1w"] * 100)} for k, v in credit.items() if isinstance(v.get("chg_1w"), (int, float))],
            "pct_1w",
        ),
        "top_equity_1w": top_mover(equities, "pct_1w"),
        "top_commodity_1w": top_mover(commodities, "pct_1w"),
        "top_fx_1w": top_mover(fx, "pct_1w"),
    }


def main():
    now_utc = datetime.datetime.now(datetime.timezone.utc).isoformat()
    ust = {label: fetch_fred_series(sid) for label, sid in FRED_SERIES["ust"].items()}
    credit = {key: {"label": label, **fetch_fred_series(sid)} for key, (sid, label) in FRED_SERIES["credit"].items()}
    equities = fetch_yf_group(YF_TICKERS["equities"])
    commodities = fetch_yf_group(YF_TICKERS["commodities"])
    fx = fetch_yf_group(YF_TICKERS["fx"])

    payload = {
        "generated_at_utc": now_utc,
        "ust_curve": ust,
        "credit_oas": credit,
        "equities": equities,
        "commodities": commodities,
        "fx": fx,
        "summary_metrics": build_metrics_summary(ust, credit, equities, commodities, fx),
        "news": fetch_news_feeds(),
    }

    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)


if __name__ == "__main__":
    main()
