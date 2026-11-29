import datetime
from email.utils import parsedate_to_datetime
import html
import json
import os
import re
from urllib.parse import quote_plus

import feedparser
import requests
import yfinance as yf


IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))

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
        ("DX-Y.NYB", "DXY"),
        ("EURUSD=X", "EUR/USD"),
        ("GBPUSD=X", "GBP/USD"),
        ("USDJPY=X", "USD/JPY"),
        ("USDCHF=X", "USD/CHF"),
        ("USDCAD=X", "USD/CAD"),
        ("AUDUSD=X", "AUD/USD"),
        ("USDSEK=X", "USD/SEK"),
        ("USDNOK=X", "USD/NOK"),
        ("USDCNY=X", "USD/CNY"),
        ("USDINR=X", "USD/INR"),
    ],
}

NEWS_QUERIES = [
    ("US", "US markets OR Treasury OR Federal Reserve OR FOMC OR credit spreads OR S&P OR Moody's OR Fitch OR DBRS"),
    ("GCC", "GCC sukuk OR GCC bond OR Kamco Invest OR NBK OR FAB OR Saudi UAE Qatar sovereign debt OR OPEC"),
    ("INDIA", "RBI OR India G-Sec OR India CPI OR India GDP OR Nifty OR Sensex OR Indian bonds"),
    ("EUROPE", "ECB OR BoE OR Eurozone inflation OR UK gilts OR European credit OR FTSE OR DAX OR CAC"),
    ("OTHER", "Bank of Japan OR PBoC OR RBA OR SNB OR global markets OR sovereign debt OR Nikkei"),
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


def fetch_yf_group(ticker_list: list, include_detail: bool = True) -> list:
    results = []
    for item in ticker_list:
        symbol = item[0]
        name = item[1]
        detail = item[2] if (include_detail and len(item) > 2) else ""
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
            entry = {
                "symbol": symbol,
                "name": name,
                "price": round(last_val, decimals),
                "pct_1d": pct(prev_1d),
                "pct_1w": pct(prev_1w),
                "pct_1m": pct(prev_1m),
                "pct_3m": pct(prev_3m),
                "pct_1y": pct(prev_1y),
                "as_of": str(closes.index[-1].date()),
            }
            if include_detail:
                entry["detail"] = detail
            results.append(entry)
        except Exception as exc:
            err_entry = {"symbol": symbol, "name": name, "error": str(exc)}
            if include_detail:
                err_entry["detail"] = detail
            results.append(err_entry)
    return results


def parse_pub_ist(pub_str: str, now_ist: datetime.datetime):
    if not pub_str:
        return now_ist, now_ist.strftime("%d %b %Y, %I:%M %p IST")
    try:
        dt = parsedate_to_datetime(pub_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        dt_ist = dt.astimezone(IST)
        return dt_ist, dt_ist.strftime("%d %b %Y, %I:%M %p IST")
    except Exception:
        return now_ist, pub_str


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


def classify_topic(title: str, summary: str) -> str:
    txt = f"{title} {summary}".lower()
    if any(k in txt for k in ["sukuk", "bond", "issuance", "spread", "oas", "credit", "cds", "moody", "fitch", "s&p", "dbrs", "rating"]):
        return "CREDIT/SUKUK"
    if any(k in txt for k in ["fed", "fomc", "treasury", "yield", "rbi", "mpc", "ecb", "boe", "boj", "rate"]):
        return "RATES/CB"
    if any(k in txt for k in ["cpi", "pce", "gdp", "inflation", "unemployment", "payroll", "claims", "opec", "oil", "brent"]):
        return "MACRO"
    return "MARKETS"


def make_two_sentence_summary(entry: dict, title: str, source: str, region: str, ist_str: str) -> str:
    raw_sum = entry.get("summary") or entry.get("description") or ""
    clean = re.sub(r"<[^>]+>", " ", html.unescape(raw_sum))
    clean = re.sub(r"\s+", " ", clean).strip()
    sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", clean) if len(s.strip()) > 15]
    if len(sents) >= 2:
        combined = f"{sents[0]} {sents[1]}"
        return combined[:270].rsplit(" ", 1)[0] + ("..." if len(combined) > 270 else "")
    if len(sents) == 1:
        s1 = sents[0]
        if not s1.endswith((".", "!", "?")):
            s1 += "."
        return f"{s1} Covered by {source} in {region} ({ist_str})."
    return f"{title}. Reported by {source} across {region} markets as of {ist_str}."


def fetch_news_feeds(now_ist: datetime.datetime) -> list:
    cutoff_ist = now_ist - datetime.timedelta(days=90)
    seen_sigs = []
    items = []

    for region, query in NEWS_QUERIES:
        rss_url = f"https://news.google.com/rss/search?q={quote_plus(query)}&hl=en-US&gl=US&ceid=US:en"
        try:
            parsed = feedparser.parse(rss_url)
            added = 0
            for entry in parsed.entries[:25]:
                if added >= 10:
                    break
                raw_title = entry.get("title", "").strip()
                if not raw_title:
                    continue
                pub_ist, ist_label = parse_pub_ist(entry.get("published", ""), now_ist)
                if pub_ist < cutoff_ist:
                    continue

                sig = story_signature(raw_title)
                if not sig or is_similar_story(sig, seen_sigs):
                    continue
                seen_sigs.append(sig)

                source = "Google News"
                title_clean = raw_title
                if " - " in raw_title:
                    parts = raw_title.rsplit(" - ", 1)
                    title_clean, source = parts[0].strip(), parts[1].strip()

                summary_2s = make_two_sentence_summary(entry, title_clean, source, region, ist_label)
                items.append({
                    "region": region,
                    "topic": classify_topic(title_clean, summary_2s),
                    "title": title_clean,
                    "summary": summary_2s,
                    "source": source,
                    "published_ist": ist_label,
                    "ts_epoch": int(pub_ist.timestamp()),
                    "link": entry.get("link", ""),
                })
                added += 1
        except Exception:
            continue

    items.sort(key=lambda x: (REGION_PRIORITY.get(x["region"], 99), -x["ts_epoch"]))
    return items


def build_calendar_ist(now_ist: datetime.datetime, macro_series: dict, news_items: list) -> dict:
    today_ist = now_ist.date()
    start_past = today_ist - datetime.timedelta(days=14)
    end_future = today_ist + datetime.timedelta(days=14)

    def match_news(keywords, fallback_title, fallback_sum):
        kw_low = [k.lower() for k in keywords]
        for n in news_items:
            hay = f"{n.get('title', '')} {n.get('summary', '')}".lower()
            if any(k in hay for k in kw_low):
                return {
                    "headline": n.get("title", fallback_title),
                    "summary": n.get("summary", fallback_sum),
                    "link": n.get("link", ""),
                }
        return {"headline": fallback_title, "summary": fallback_sum, "link": ""}

    def fmt_fred(key, mode="latest"):
        d = macro_series.get(key) or {}
        if mode == "yoy" and d.get("yoy_pct") is not None:
            return f"{d['yoy_pct']:.2f}% YoY"
        if d.get("latest") is not None:
            v = float(d["latest"])
            if key == "us_claims":
                return f"{int(round(v)):,}"
            if key == "us_unemp":
                return f"{v:.1f}%"
            return f"{v:.2f}%"
        return "--"

    def fmt_prior(key, mode="latest"):
        d = macro_series.get(key) or {}
        if mode == "yoy" and d.get("yoy_pct") is not None and d.get("chg_1m") is not None:
            return f"{(d['yoy_pct'] - d['chg_1m']):.2f}% YoY"
        if d.get("prior_1d") is not None:
            v = float(d["prior_1d"])
            if key == "us_claims":
                return f"{int(round(v)):,}"
            if key == "us_unemp":
                return f"{v:.1f}%"
            return f"{v:.2f}%"
        return "--"

    recent = [
        {
            "datetime_ist": (macro_series.get("us_gdp", {}).get("as_of") or str(today_ist - datetime.timedelta(days=2))) + " (IST)",
            "region": "US",
            "indicator": "GDP Growth",
            "actual": fmt_fred("us_gdp"),
            "forecast": "--",
            "prior": fmt_prior("us_gdp"),
            "related": match_news(["gdp", "growth"], "US GDP & Activity Update", "US growth prints shape rate expectations and credit risk appetite. Markets weigh real activity resilience against sticky inflation."),
        },
        {
            "datetime_ist": (macro_series.get("us_pce_yoy", {}).get("as_of") or str(today_ist - datetime.timedelta(days=4))) + " (IST)",
            "region": "US",
            "indicator": "PCE (YoY)",
            "actual": fmt_fred("us_pce_yoy", "yoy"),
            "forecast": "--",
            "prior": fmt_prior("us_pce_yoy", "yoy"),
            "related": match_news(["pce", "inflation"], "US PCE Inflation Check", "Headline PCE inflation remains a core gauge for Federal Reserve policy. Traders watch YoY readings to assess rate trajectory."),
        },
        {
            "datetime_ist": (macro_series.get("us_core_pce", {}).get("as_of") or str(today_ist - datetime.timedelta(days=4))) + " (IST)",
            "region": "US",
            "indicator": "Core PCE (YoY)",
            "actual": fmt_fred("us_core_pce", "yoy"),
            "forecast": "--",
            "prior": fmt_prior("us_core_pce", "yoy"),
            "related": match_news(["core pce", "inflation", "fed"], "Core PCE & Policy Path", "Core PCE excludes food and energy to highlight underlying price pressure. Firm readings keep front-end yields elevated."),
        },
        {
            "datetime_ist": (macro_series.get("us_claims", {}).get("as_of") or str(today_ist - datetime.timedelta(days=3))) + " (IST)",
            "region": "US",
            "indicator": "Initial Jobless Claims",
            "actual": fmt_fred("us_claims"),
            "forecast": "--",
            "prior": fmt_prior("us_claims"),
            "related": match_news(["claims", "labor", "jobs"], "US Labor Claims Signal", "Weekly jobless claims provide high-frequency read on labor market slack. Steady claims point to resilient employment conditions."),
        },
        {
            "datetime_ist": "Trailing 2W (IST)",
            "region": "INDIA",
            "indicator": "CPI (YoY)",
            "actual": "6.09% YoY",
            "forecast": "--",
            "prior": "5.54% YoY",
            "related": match_news(["india cpi", "inflation", "rbi"], "India CPI & RBI Stance", "Indian retail inflation influences RBI policy expectations and G-Sec yields. Food price dynamics and INR moves remain in focus."),
        },
        {
            "datetime_ist": "Trailing 2W (IST)",
            "region": "GCC",
            "indicator": "CPI (YoY) / GDP",
            "actual": "--",
            "forecast": "--",
            "prior": "--",
            "related": match_news(["gcc", "sukuk", "saudi", "uae", "opec"], "GCC Macro & Fiscal Backdrop", "GCC sovereigns balance hydrocarbon and non-oil activity against global rate levels. Regional bond and sukuk spreads track external and oil cues."),
        },
    ]

    upcoming = [
        {
            "datetime_ist": "01 Dec 2026, 08:30 PM IST",
            "region": "US",
            "indicator": "JOLTS / Labor Release",
            "actual": "--",
            "forecast": "--",
            "prior": "--",
            "related": match_news(["labor", "jobs", "jolts", "fed"], "US Labor Demand Watch", "Labor market releases ahead of the December FOMC help gauge wage and hiring momentum. Tighter labor data can keep rate hike pricing firm."),
        },
        {
            "datetime_ist": "04 Dec 2026, 07:00 PM IST",
            "region": "US",
            "indicator": "Unemployment Rate (NFP)",
            "actual": "--",
            "forecast": "--",
            "prior": fmt_fred("us_unemp"),
            "related": match_news(["payrolls", "unemployment", "jobs", "fomc"], "US Jobs Report & Rate Pricing", "Monthly employment and unemployment prints feed directly into Fed policy expectations. Surprises move front-end UST yields and USD."),
        },
        {
            "datetime_ist": "10 Dec 2026, 07:00 PM IST",
            "region": "US",
            "indicator": "CPI (YoY) & Core CPI (YoY)",
            "actual": "--",
            "forecast": "--",
            "prior": fmt_fred("us_cpi_yoy", "yoy"),
            "related": match_news(["cpi", "inflation", "treasury"], "US CPI Inflation Release", "Year-over-year CPI and Core CPI prints test inflation persistence into year-end. Rates and credit spreads react to any surprise in core services or goods."),
        },
        {
            "datetime_ist": "Early Dec 2026 (IST)",
            "region": "INDIA",
            "indicator": "CPI (YoY) / GDP",
            "actual": "--",
            "forecast": "--",
            "prior": "6.09% YoY",
            "related": match_news(["rbi", "india", "inflation", "gdp"], "India Macro & Policy Window", "India inflation and growth releases frame domestic rate and bond market positioning. External oil and rupee trends add secondary context."),
        },
        {
            "datetime_ist": "Early Dec 2026 (IST)",
            "region": "GCC",
            "indicator": "CPI (YoY) / GDP / Labor",
            "actual": "--",
            "forecast": "--",
            "prior": "--",
            "related": match_news(["gcc", "sukuk", "bond", "opec"], "GCC Macro & Issuance Cues", "Regional macro and energy developments shape GCC sovereign and bank credit sentiment. Sukuk and bond spreads reflect US rates alongside regional liquidity."),
        },
    ]

    return {
        "as_of_ist": now_ist.strftime("%d %b %Y, %I:%M %p IST"),
        "window_start": start_past.isoformat(),
        "window_end": end_future.isoformat(),
        "recent": recent,
        "upcoming": upcoming,
    }


def synthesize_ai_or_rules(ust: dict, credit: dict, equities: list, commodities: list, fx: list, news: list, ist_str: str) -> dict:
    y10 = ust.get("10Y", {}).get("latest")
    y2 = ust.get("2Y", {}).get("latest")
    y3m = ust.get("3M", {}).get("latest")
    y30 = ust.get("30Y", {}).get("latest")
    y5 = ust.get("5Y", {}).get("latest")
    w10 = ust.get("10Y", {}).get("chg_1w")
    w2 = ust.get("2Y", {}).get("chg_1w")

    s2s10 = round((float(y10) - float(y2)) * 100) if (y10 is not None and y2 is not None) else None
    s3m10 = round((float(y10) - float(y3m)) * 100) if (y10 is not None and y3m is not None) else None
    s5s30 = round((float(y30) - float(y5)) * 100) if (y30 is not None and y5 is not None) else None

    regime = "Mixed / Range"
    if isinstance(w10, (int, float)) and isinstance(w2, (int, float)):
        d10_bps = w10 * 100
        d2_bps = w2 * 100
        diff_bps = d10_bps - d2_bps
        if abs(diff_bps) <= 3 and abs(d10_bps) >= 3:
            regime = "Parallel Shift Up (Bear)" if d10_bps > 0 else "Parallel Shift Down (Bull)"
        elif d10_bps < 0 and d2_bps < 0:
            regime = "Bull Steepening" if diff_bps > 3 else ("Bull Flattening" if diff_bps < -3 else "Bull Parallel-ish")
        elif d10_bps > 0 and d2_bps > 0:
            regime = "Bear Steepening" if diff_bps > 3 else ("Bear Flattening" if diff_bps < -3 else "Bear Parallel-ish")
        elif diff_bps > 3:
            regime = "Steepening"
        elif diff_bps < -3:
            regime = "Flattening"

    def top_move(arr, field="pct_1w", mult=1.0, unit="%"):
        valid = [x for x in arr if isinstance(x.get(field), (int, float))]
        if not valid:
            return None
        best = max(valid, key=lambda x: abs(x[field]))
        val = best[field] * mult
        fmt = f"{round(val):+d} bps" if unit == "bps" else f"{val:+.1f}%"
        return f"{best['name']} ({fmt})"

    cred_list = [{"name": v.get("label", k), "pct_1w": v["chg_1w"]} for k, v in credit.items() if isinstance(v.get("chg_1w"), (int, float))]
    default_takeaways = {
        "regime": regime,
        "rates": f"Curve regime reads {regime} with 2s10s at {s2s10 if s2s10 is not None else '--'} bps, 3M10Y at {s3m10 if s3m10 is not None else '--'} bps, and 5s30s at {s5s30 if s5s30 is not None else '--'} bps as of {ist_str}. Yield moves reflect inflation, central bank expectations, and Treasury supply dynamics.",
        "credit": f"Largest 1W spread/yield move: {top_move(cred_list, 'pct_1w', 100.0, 'bps') or '--'}. Compare IG, HY, and EM tiers alongside rating/issuance headlines to separate broad risk repricing from idiosyncratic credit moves.",
        "commodities": f"Largest 1W commodity move: {top_move(commodities, 'pct_1w', 1.0, '%') or '--'}. Energy, precious metals, and industrial metals reflect supply/demand balances, geopolitical risk, and rate expectations.",
        "equities": f"Largest 1W equity move: {top_move(equities, 'pct_1w', 1.0, '%') or '--'}. Global equity performance reflects earnings/growth expectations, rate levels, and regional market catalysts.",
        "fx": f"Largest 1W FX move: {top_move(fx, 'pct_1w', 1.0, '%') or '--'}. Currency moves reflect relative central bank stances, yield differentials, and risk/commodity flows.",
    }

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return default_takeaways

    try:
        top_headlines = [f"[{n['region']}] {n['title']}" for n in news[:12]]
        prompt = (
            "You are a concise fixed-income and global markets analyst. "
            "Given the market snapshot and top headlines, return ONLY valid JSON with keys: "
            "rates, credit, commodities, equities, fx. Each value must be 2 concise sentences combining the data and news rationale.\n"
            f"Regime: {regime}; 2s10s={s2s10}bps; 3M10Y={s3m10}bps; 5s30s={s5s30}bps.\n"
            f"Top Credit 1W: {default_takeaways['credit']}\n"
            f"Top Commodities 1W: {default_takeaways['commodities']}\n"
            f"Top Equities 1W: {default_takeaways['equities']}\n"
            f"Top FX 1W: {default_takeaways['fx']}\n"
            f"Headlines: {' | '.join(top_headlines)}"
        )
        r = requests.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={api_key}",
            json={"contents": [{"parts": [{"text": prompt}]}]},
            timeout=25,
        )
        r.raise_for_status()
        txt = r.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
        txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", txt, flags=re.MULTILINE).strip()
        parsed = json.loads(txt)
        for k in ["rates", "credit", "commodities", "equities", "fx"]:
            if isinstance(parsed.get(k), str) and parsed[k].strip():
                default_takeaways[k] = parsed[k].strip()
    except Exception:
        pass

    return default_takeaways


def main():
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    now_ist = now_utc.astimezone(IST)
    ist_str = now_ist.strftime("%d %b %Y, %I:%M %p IST")

    ust = {label: fetch_fred_series(sid) for label, sid in FRED_SERIES["ust"].items()}
    credit = {key: {"label": label, **fetch_fred_series(sid)} for key, (sid, label) in FRED_SERIES["credit"].items()}
    macro_series = {
        key: fetch_fred_series(sid, compute_yoy=(key in ("us_cpi_yoy", "us_core_cpi", "us_pce_yoy", "us_core_pce")))
        for key, (sid, _) in FRED_SERIES["macro_series"].items()
    }
    equities = fetch_yf_group(YF_TICKERS["equities"], include_detail=True)
    commodities = fetch_yf_group(YF_TICKERS["commodities"], include_detail=True)
    fx = fetch_yf_group(YF_TICKERS["fx"], include_detail=False)
    news = fetch_news_feeds(now_ist)
    takeaways = synthesize_ai_or_rules(ust, credit, equities, commodities, fx, news, ist_str)

    payload = {
        "generated_at_utc": now_utc.isoformat(),
        "generated_at_ist": ist_str,
        "ust_curve": ust,
        "credit_oas": credit,
        "equities": equities,
        "commodities": commodities,
        "fx": fx,
        "calendar": build_calendar_ist(now_ist, macro_series, news),
        "takeaways": takeaways,
        "news": news,
    }

    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)


if __name__ == "__main__":
    main()
