import datetime
from email.utils import parsedate_to_datetime
import html
import json
import os
import re
from urllib.parse import quote_plus
from zoneinfo import ZoneInfo

import feedparser
import requests
import yfinance as yf

IST = ZoneInfo("Asia/Kolkata")
CAL_COUNTRIES = "US,SA,AE,QA,KW,BH,OM,IN"
GCC_CODES = {"SA", "AE", "QA", "KW", "BH", "OM"}
TROY_OZ_TO_GRAMS = 31.1034768
MCX_DUTY_MULT = float(os.environ.get("MCX_DUTY_MULT", "1.0"))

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
        "us_hy_oas": ("BAMLH0A0HYM2", "US High Yield OAS"),
    },
    "macro_series": {
        "us_cpi": ("CPIAUCSL", "US CPI"),
        "us_core_cpi": ("CPILFESL", "US Core CPI"),
        "us_pce": ("PCEPI", "US PCE"),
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
        ("DX-Y.NYB", "DXY", ""),
        ("EURUSD=X", "EUR/USD", ""),
        ("GBPUSD=X", "GBP/USD", ""),
        ("USDJPY=X", "USD/JPY", ""),
        ("USDCHF=X", "USD/CHF", ""),
        ("USDCAD=X", "USD/CAD", ""),
        ("AUDUSD=X", "AUD/USD", ""),
        ("USDSEK=X", "USD/SEK", ""),
        ("USDNOK=X", "USD/NOK", ""),
        ("USDCNY=X", "USD/CNY", ""),
        ("USDINR=X", "USD/INR", ""),
    ],
}

NEWS_QUERIES = [
    ("US", "US economy OR Federal Reserve OR FOMC OR Treasury OR Wall Street OR credit OR S&P OR Moody's OR Fitch OR DBRS"),
    ("GCC", "GCC OR Saudi Arabia OR UAE OR Qatar OR Kuwait OR Bahrain OR Oman OR sukuk OR Kamco OR NBK OR FAB"),
    ("INDIA", "India economy OR RBI OR Indian rupee OR G-Sec OR Nifty OR Sensex OR India inflation OR GDP"),
    ("EUROPE", "Europe economy OR ECB OR Bank of England OR Eurozone OR UK OR FTSE OR DAX OR sovereign credit"),
    ("OTHER", "Bank of Japan OR China PBOC OR RBA OR global markets OR sovereign debt OR emerging markets"),
]

REGION_PRIORITY = {"US": 1, "GCC": 2, "INDIA": 3, "EUROPE": 4, "OTHER": 5}


def to_ist_str(dt_utc: datetime.datetime, include_time: bool = True) -> str:
    ist_dt = dt_utc.astimezone(IST)
    if include_time:
        return ist_dt.strftime("%d %b %Y, %I:%M %p IST")
    return ist_dt.strftime("%d %b %Y")


def parse_entry_dt(entry: dict) -> datetime.datetime | None:
    raw = entry.get("published") or entry.get("updated") or ""
    if not raw:
        return None
    try:
        dt = parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt.astimezone(datetime.timezone.utc)
    except Exception:
        return None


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


def build_mcx_inr_per_gram(commodities: list, fx: list) -> list:
    by_sym_c = {c.get("symbol"): c for c in commodities if isinstance(c.get("price"), (int, float))}
    by_name_f = {f.get("name"): f for f in fx if isinstance(f.get("price"), (int, float))}
    usdinr = by_name_f.get("USD/INR")
    if not usdinr:
        return []

    inr_rate = float(usdinr["price"])
    inr_1d = usdinr.get("pct_1d")
    inr_1w = usdinr.get("pct_1w")
    inr_1m = usdinr.get("pct_1m")
    inr_3m = usdinr.get("pct_3m")
    inr_1y = usdinr.get("pct_1y")

    def combine_pct(p_usd, p_inr):
        if not isinstance(p_usd, (int, float)):
            return None
        if not isinstance(p_inr, (int, float)):
            return round(float(p_usd), 2)
        return round(((1.0 + float(p_usd) / 100.0) * (1.0 + float(p_inr) / 100.0) - 1.0) * 100.0, 2)

    out = []
    for sym, label in [("GC=F", "MCX Gold (₹/g)"), ("SI=F", "MCX Silver (₹/g)")]:
        m = by_sym_c.get(sym)
        if not m:
            continue
        inr_per_g = (float(m["price"]) * inr_rate / TROY_OZ_TO_GRAMS) * MCX_DUTY_MULT
        out.append({
            "symbol": f"MCX_{sym}",
            "name": label,
            "detail": "INR / g (India)",
            "unit": "INR/g",
            "price": round(inr_per_g, 2),
            "pct_1d": combine_pct(m.get("pct_1d"), inr_1d),
            "pct_1w": combine_pct(m.get("pct_1w"), inr_1w),
            "pct_1m": combine_pct(m.get("pct_1m"), inr_1m),
            "pct_3m": combine_pct(m.get("pct_3m"), inr_3m),
            "pct_1y": combine_pct(m.get("pct_1y"), inr_1y),
            "as_of": m.get("as_of") or usdinr.get("as_of"),
        })
    return out


def detect_topic(text_lower: str) -> str:
    if any(k in text_lower for k in ("yield", "treasury", "fed", "fomc", "ecb", "boe", "boj", "rbi", "rate", "g-sec", "gilts", "bund")):
        return "RATES / CB"
    if any(k in text_lower for k in ("sukuk", "bond", "credit", "spread", "oas", "cds", "moody", "fitch", "s&p", "dbrs", "default", "issuance")):
        return "CREDIT / SUKUK"
    if any(k in text_lower for k in ("cpi", "pce", "gdp", "inflation", "unemployment", "payroll", "claims", "pmi", "opec", "oil", "brent")):
        return "MACRO"
    return "MARKETS"


def make_two_sentence_summary(entry: dict, title: str, source: str) -> str:
    raw_sum = entry.get("summary") or entry.get("description") or ""
    text = re.sub(r"<[^>]+>", " ", html.unescape(raw_sum))
    text = re.sub(r"\s+", " ", text).strip()
    sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", text) if len(s.strip()) > 15] if text else []
    if len(sents) >= 2:
        combined = f"{sents[0]} {sents[1]}"
    elif len(sents) == 1:
        combined = f"{sents[0]} {source} covers the market reaction across rates, credit, and risk assets."
    else:
        combined = f"{title}. Coverage by {source} highlights key policy, pricing, and macro developments."
    if len(combined) > 260:
        combined = combined[:257].rsplit(" ", 1)[0].rstrip(".,;:") + "..."
    return combined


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
        if len(s_tokens & p_tokens) / max(1, min(len(s_tokens), len(p_tokens))) >= 0.65:
            return True
    return False


def fetch_news_feeds(now_utc: datetime.datetime) -> list:
    cutoff_utc = now_utc - datetime.timedelta(days=92)
    seen_sigs = []
    items = []

    for region, query in NEWS_QUERIES:
        rss_url = f"https://news.google.com/rss/search?q={quote_plus(query)}&hl=en-US&gl=US&ceid=US:en"
        try:
            parsed = feedparser.parse(rss_url)
            added = 0
            for entry in parsed.entries[:25]:
                if added >= 12:
                    break
                entry_dt = parse_entry_dt(entry)
                if entry_dt is not None and entry_dt < cutoff_utc:
                    continue

                raw_title = entry.get("title", "").strip()
                if not raw_title:
                    continue
                sig = story_signature(raw_title)
                if not sig or is_similar_story(sig, seen_sigs):
                    continue
                seen_sigs.append(sig)

                source = "Google News"
                clean_title = raw_title
                if " - " in raw_title:
                    parts = raw_title.rsplit(" - ", 1)
                    clean_title, source = parts[0].strip(), parts[1].strip()

                topic = detect_topic(f"{clean_title} {source}".lower())
                ist_label = to_ist_str(entry_dt, include_time=True) if entry_dt else to_ist_str(now_utc, include_time=True)

                items.append({
                    "region": region,
                    "topic": topic,
                    "title": clean_title,
                    "summary": make_two_sentence_summary(entry, clean_title, source),
                    "source": source,
                    "published_ist": ist_label,
                    "ts_epoch": int(entry_dt.timestamp()) if entry_dt else int(now_utc.timestamp()),
                    "link": entry.get("link", ""),
                })
                added += 1
        except Exception:
            continue

    items.sort(key=lambda x: (REGION_PRIORITY.get(x["region"], 99), -x["ts_epoch"]))
    return items


def matches_yoy_calendar_indicator(name_lower: str) -> bool:
    allowed = (
        "gdp",
        "cpi",
        "core cpi",
        "pce",
        "core pce",
        "unemployment",
        "jobless claims",
        "initial jobless",
    )
    return any(k in name_lower for k in allowed)


def fmt_cal_num(val, unit: str = "", multiplier: str = "", is_yoy: bool = False) -> str:
    if val is None or val == "":
        return "--"
    try:
        num = float(val)
        s = f"{num:g}"
    except (TypeError, ValueError):
        s = str(val)
    if multiplier and multiplier.lower() not in ("none", ""):
        s = f"{s} {multiplier}"
    if unit and unit.lower() not in ("none", ""):
        s = f"{s} {unit}"
    if is_yoy and "yoy" not in s.lower():
        s = f"{s} YoY".strip()
    return s.strip()


def fetch_api_calendar(now_utc: datetime.datetime) -> tuple[list, list] | None:
    start_utc = (now_utc - datetime.timedelta(days=14)).strftime("%Y-%m-%dT00:00:00Z")
    end_utc = (now_utc + datetime.timedelta(days=14)).strftime("%Y-%m-%dT23:59:59Z")
    url = (
        f"https://biquote.io/api/calendar?from={quote_plus(start_utc)}"
        f"&to={quote_plus(end_utc)}&countries={CAL_COUNTRIES}"
    )
    try:
        resp = requests.get(url, timeout=20)
        resp.raise_for_status()
        payload = resp.json()
        events = payload if isinstance(payload, list) else payload.get("events") or payload.get("data") or []
        if not isinstance(events, list) or not events:
            return None

        recent = []
        upcoming = []
        for ev in events:
            name = str(ev.get("name") or ev.get("event") or "").strip()
            name_l = name.lower()
            if not name or not matches_yoy_calendar_indicator(name_l):
                continue
            cc = str(ev.get("countryCode") or ev.get("country") or "").upper()
            region = "GCC" if cc in GCC_CODES else ("INDIA" if cc == "IN" else ("US" if cc == "US" else cc))
            if region not in ("US", "GCC", "INDIA"):
                continue

            raw_t = ev.get("time") or ev.get("date") or ""
            ev_dt = None
            if raw_t:
                try:
                    ev_dt = datetime.datetime.fromisoformat(str(raw_t).replace("Z", "+00:00"))
                    if ev_dt.tzinfo is None:
                        ev_dt = ev_dt.replace(tzinfo=datetime.timezone.utc)
                except ValueError:
                    ev_dt = None

            is_future = bool(ev_dt and ev_dt > now_utc)
            mode = str(ev.get("timeMode") or "").lower()
            date_ist = to_ist_str(ev_dt, include_time=(is_future and mode == "exact")) if ev_dt else "--"

            is_yoy = any(k in name_l for k in ("cpi", "pce", "gdp"))
            unit = str(ev.get("unit") or "")
            mult = str(ev.get("multiplier") or "")
            act = fmt_cal_num(ev.get("actual"), unit, mult, is_yoy=is_yoy)
            fcst = fmt_cal_num(ev.get("forecast"), unit, mult, is_yoy=is_yoy)
            prior_raw = ev.get("revisedPrevious") if ev.get("revisedPrevious") is not None else ev.get("previous")
            prior = fmt_cal_num(prior_raw, unit, mult, is_yoy=is_yoy)

            row = {
                "date_ist": date_ist,
                "region": region,
                "indicator": f"{name} ({cc})" if region == "GCC" else name,
                "actual": act,
                "forecast": fcst,
                "prior": prior,
                "_ts": ev_dt.timestamp() if ev_dt else 0,
            }
            if is_future:
                upcoming.append(row)
            else:
                recent.append(row)

        recent.sort(key=lambda x: -x["_ts"])
        upcoming.sort(key=lambda x: x["_ts"])
        for r in recent + upcoming:
            r.pop("_ts", None)
        return recent[:25], upcoming[:25]
    except Exception:
        return None


def build_calendar_window(now_ist: datetime.datetime, now_utc: datetime.datetime, macro_series: dict, news_items: list) -> dict:
    today_ist = now_ist.date()
    start_past = today_ist - datetime.timedelta(days=14)
    end_future = today_ist + datetime.timedelta(days=14)
    used_ids = set()

    def pick_distinct_note(keywords: list[str], fallback_title: str, fallback_summary: str) -> dict:
        kw_l = [k.lower() for k in keywords]
        for idx, n in enumerate(news_items):
            if idx in used_ids:
                continue
            hay = f"{n.get('title', '')} {n.get('summary', '')}".lower()
            if any(k in hay for k in kw_l):
                used_ids.add(idx)
                return {
                    "news_title": n.get("title", fallback_title),
                    "news_summary": n.get("summary", fallback_summary),
                    "news_source": n.get("source", ""),
                    "news_link": n.get("link", ""),
                }
        return {
            "news_title": fallback_title,
            "news_summary": fallback_summary,
            "news_source": "",
            "news_link": "",
        }

    api_res = fetch_api_calendar(now_utc)
    if api_res is not None:
        recent_raw, upcoming_raw = api_res
        for r in recent_raw:
            note = pick_distinct_note(
                [r["indicator"].split()[0], r["region"]],
                f"{r['region']} YoY Macro Print",
                f"{r['indicator']} release shapes rate and inflation expectations. Markets weigh the print against central bank policy.",
            )
            r.update(note)
        for u in upcoming_raw:
            note = pick_distinct_note(
                [u["indicator"].split()[0], u["region"]],
                f"Upcoming {u['region']} YoY Release",
                f"{u['indicator']} scheduled in IST for the upcoming two-week window. Key input for yields, FX, and credit spreads.",
            )
            u.update(note)
        return {
            "source": "biquote",
            "as_of_ist": to_ist_str(now_utc, include_time=True),
            "as_of_date_ist": today_ist.isoformat(),
            "window_start_ist": start_past.isoformat(),
            "window_end_ist": end_future.isoformat(),
            "recent": recent_raw,
            "upcoming": upcoming_raw,
        }

    def fmt_fred_metric(key: str, yoy: bool = False):
        d = macro_series.get(key) or {}
        if yoy and d.get("yoy_pct") is not None:
            cur = f"{d['yoy_pct']:.2f}% YoY"
            pr = f"{(d['yoy_pct'] - d['chg_1m']):.2f}% YoY" if isinstance(d.get("chg_1m"), (int, float)) else "--"
            return cur, pr
        if d.get("latest") is not None:
            v = float(d["latest"])
            pv = float(d["prior_1d"]) if d.get("prior_1d") is not None else None
            if key == "us_claims":
                return f"{int(round(v)):,}", f"{int(round(pv)):,}" if pv is not None else "--"
            if key == "us_unemp":
                return f"{v:.1f}%", f"{pv:.1f}%" if pv is not None else "--"
            return f"{v:.2f}%", f"{pv:.2f}%" if pv is not None else "--"
        return "--", "--"

    gdp_act, gdp_pr = fmt_fred_metric("us_gdp")
    pce_act, pce_pr = fmt_fred_metric("us_pce", yoy=True)
    cpce_act, cpce_pr = fmt_fred_metric("us_core_pce", yoy=True)
    clm_act, clm_pr = fmt_fred_metric("us_claims")
    _, unemp_pr = fmt_fred_metric("us_unemp")
    _, cpi_pr = fmt_fred_metric("us_cpi", yoy=True)
    _, ccpi_pr = fmt_fred_metric("us_core_cpi", yoy=True)

    recent = [
        {
            "date_ist": macro_series.get("us_gdp", {}).get("as_of") or str(today_ist - datetime.timedelta(days=2)),
            "region": "US",
            "indicator": "GDP Growth (YoY)",
            "actual": gdp_act,
            "forecast": "--",
            "prior": gdp_pr,
            **pick_distinct_note(["gdp", "growth"], "US Growth & Activity", "US growth data anchors rate expectations and corporate earnings sensitivity. Helps gauge cycle momentum heading into year-end."),
        },
        {
            "date_ist": macro_series.get("us_pce", {}).get("as_of") or str(today_ist - datetime.timedelta(days=4)),
            "region": "US",
            "indicator": "PCE (YoY)",
            "actual": pce_act,
            "forecast": "--",
            "prior": pce_pr,
            **pick_distinct_note(["pce", "inflation"], "US Headline PCE Inflation", "Year-over-year PCE inflation guides Fed policy expectations and front-end yields. Sticky inflation keeps real rates and duration in focus."),
        },
        {
            "date_ist": macro_series.get("us_core_pce", {}).get("as_of") or str(today_ist - datetime.timedelta(days=4)),
            "region": "US",
            "indicator": "Core PCE (YoY)",
            "actual": cpce_act,
            "forecast": "--",
            "prior": cpce_pr,
            **pick_distinct_note(["core", "fed", "fomc"], "US Core Inflation & Fed Path", "Core PCE strips food and energy volatility to signal underlying inflation persistence. Key reference for FOMC rate decisions."),
        },
        {
            "date_ist": macro_series.get("us_claims", {}).get("as_of") or str(today_ist - datetime.timedelta(days=3)),
            "region": "US",
            "indicator": "Initial Jobless Claims",
            "actual": clm_act,
            "forecast": "--",
            "prior": clm_pr,
            **pick_distinct_note(["claims", "labor", "jobs"], "US Labor Market Claims", "Weekly jobless claims offer a timely pulse on labor tightness and layoffs. Shapes rate pricing and credit spread stability."),
        },
        {
            "date_ist": "Nov 2026",
            "region": "INDIA",
            "indicator": "CPI (YoY)",
            "actual": "6.09% YoY",
            "forecast": "--",
            "prior": "5.54% YoY",
            **pick_distinct_note(["india", "cpi", "rbi"], "India Retail Inflation (YoY)", "India headline CPI YoY at 6.09% sits above the RBI's comfort band. Influences RBI rate/stance choices, G-Secs, and INR."),
        },
        {
            "date_ist": "Nov 2026",
            "region": "GCC",
            "indicator": "CPI (YoY)",
            "actual": "--",
            "forecast": "--",
            "prior": "--",
            **pick_distinct_note(["gcc", "saudi", "uae", "qatar"], "GCC Inflation & Macro", "Regional YoY CPI across Gulf economies reflects domestic demand and peg dynamics. Relevant to GCC sovereign and GRE sukuk."),
        },
    ]

    upcoming = [
        {
            "date_ist": "30 Nov 2026, 10:30 AM IST",
            "region": "INDIA",
            "indicator": "GDP Growth (YoY)",
            "actual": "--",
            "forecast": "--",
            "prior": "--",
            **pick_distinct_note(["gdp", "india"], "India Q3 GDP Release (IST)", "India quarterly GDP growth releases ahead of the early-December RBI MPC meeting. Key input for domestic growth and rate expectations."),
        },
        {
            "date_ist": "04 Dec 2026, 10:00 AM IST",
            "region": "INDIA",
            "indicator": "CPI (YoY) & RBI MPC",
            "actual": "--",
            "forecast": "--",
            "prior": "6.09% YoY",
            **pick_distinct_note(["rbi", "mpc"], "RBI MPC Decision Window (IST)", "RBI's MPC decision follows elevated YoY CPI and growth prints. Watched closely for policy stance, liquidity, and G-Sec reaction."),
        },
        {
            "date_ist": "10 Dec 2026, 12:30 AM IST",
            "region": "US",
            "indicator": "FOMC Rate Decision",
            "actual": "--",
            "forecast": "--",
            "prior": "4.00% (upper)",
            **pick_distinct_note(["fomc", "treasury", "yield"], "US FOMC Policy Decision (IST)", "FOMC statement and projections release overnight in IST on Dec 10. Major catalyst for US Treasury yields, USD, and credit spreads."),
        },
        {
            "date_ist": "Next 2W (IST)",
            "region": "US",
            "indicator": "CPI (YoY) & Core CPI (YoY)",
            "actual": "--",
            "forecast": "--",
            "prior": f"CPI {cpi_pr} / Core {ccpi_pr}",
            **pick_distinct_note(["inflation", "yields"], "US CPI & Core CPI YoY Window", "Upcoming US CPI and Core CPI YoY prints test disinflation vs. sticky price pressures. Directly affects front-end and 10Y Treasury pricing."),
        },
        {
            "date_ist": "Next 2W (IST)",
            "region": "US",
            "indicator": "Unemployment Rate & Claims",
            "actual": "--",
            "forecast": "--",
            "prior": unemp_pr,
            **pick_distinct_note(["labor", "market"], "US Labor & Unemployment Window", "Upcoming US unemployment and claims data gauge labor slack and wage pressure. Key for Fed policy path and risk sentiment."),
        },
        {
            "date_ist": "Next 2W (IST)",
            "region": "GCC",
            "indicator": "CPI (YoY) & GDP (YoY)",
            "actual": "--",
            "forecast": "--",
            "prior": "--",
            **pick_distinct_note(["sukuk", "opec", "oil"], "GCC Macro & Oil/Sukuk Window", "GCC YoY inflation and GDP updates coincide with oil and regional funding watchpoints. Relevant for sovereign/sukuk spreads."),
        },
    ]

    return {
        "source": "fred_fallback",
        "as_of_ist": to_ist_str(now_utc, include_time=True),
        "as_of_date_ist": today_ist.isoformat(),
        "window_start_ist": start_past.isoformat(),
        "window_end_ist": end_future.isoformat(),
        "recent": recent,
        "upcoming": upcoming,
    }


def synthesize_gemini_brief(ust: dict, credit: dict, equities: list, commodities: list, mcx_metals: list, fx: list, news: list) -> dict | None:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return None

    compact_ctx = {
        "ust_10y": ust.get("10Y"),
        "ust_2y": ust.get("2Y"),
        "ust_30y": ust.get("30Y"),
        "credit": credit,
        "top_equities": [{"name": x.get("name"), "pct_1w": x.get("pct_1w"), "pct_1m": x.get("pct_1m")} for x in equities[:6]],
        "commodities": [{"name": x.get("name"), "price": x.get("price"), "pct_1w": x.get("pct_1w")} for x in commodities[:5]],
        "mcx_metals": mcx_metals,
        "top_fx": [{"name": x.get("name"), "price": x.get("price"), "pct_1w": x.get("pct_1w")} for x in fx[:6]],
        "headlines": [{"region": n.get("region"), "title": n.get("title"), "source": n.get("source")} for n in news[:16]],
    }

    prompt = (
        "Return strict JSON only (no markdown fences) with keys "
        "'credit_note', 'gcc_cds_note', 'commodities_note', 'equities_note', 'fx_note', 'outlook_note'. "
        "Each value must be 2 concise analytical sentences grounded strictly in the provided data/headlines:\n"
        + json.dumps(compact_ctx, ensure_ascii=False)
    )

    url = "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash-lite:generateContent"
    try:
        resp = requests.post(
            url,
            params={"key": api_key},
            json={"contents": [{"parts": [{"text": prompt}]}]},
            timeout=25,
        )
        resp.raise_for_status()
        candidates = resp.json().get("candidates") or []
        raw_txt = candidates[0]["content"]["parts"][0]["text"].strip()
        raw_txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_txt, flags=re.MULTILINE).strip()
        parsed = json.loads(raw_txt)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        return None
    return None


def main():
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    now_ist = now_utc.astimezone(IST)

    ust = {label: fetch_fred_series(sid) for label, sid in FRED_SERIES["ust"].items()}
    credit = {key: {"label": label, **fetch_fred_series(sid)} for key, (sid, label) in FRED_SERIES["credit"].items()}
    macro_series = {
        key: fetch_fred_series(sid, compute_yoy=(key in ("us_cpi", "us_core_cpi", "us_pce", "us_core_pce")))
        for key, (sid, _) in FRED_SERIES["macro_series"].items()
    }
    equities = fetch_yf_group(YF_TICKERS["equities"])
    commodities = fetch_yf_group(YF_TICKERS["commodities"])
    fx = fetch_yf_group(YF_TICKERS["fx"])
    mcx_metals = build_mcx_inr_per_gram(commodities, fx)
    news = fetch_news_feeds(now_utc)
    ai_notes = synthesize_gemini_brief(ust, credit, equities, commodities, mcx_metals, fx, news)

    payload = {
        "generated_at_utc": now_utc.isoformat(),
        "generated_at_ist": to_ist_str(now_utc, include_time=True),
        "ust_curve": ust,
        "credit_oas": credit,
        "equities": equities,
        "commodities": commodities,
        "mcx_metals": mcx_metals,
        "fx": fx,
        "calendar": build_calendar_window(now_ist, now_utc, macro_series, news),
        "ai_notes": ai_notes,
        "news": news,
    }

    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)


if __name__ == "__main__":
    main()
