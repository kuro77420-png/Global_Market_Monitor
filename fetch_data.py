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
    ("US", "US economy OR Federal Reserve OR Treasury OR Wall Street OR credit OR S&P OR Moody's OR Fitch OR DBRS"),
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


def detect_topic(text_lower: str) -> str:
    if any(k in text_lower for k in ("yield", "treasury", "fed", "fomc", "ecb", "boe", "boj", "rbi", "rate", "g-sec", "gilts", "bund")):
        return "RATES / CB"
    if any(k in text_lower for k in ("sukuk", "bond", "credit", "spread", "oas", "cds", "moody", "fitch", "s&p", "dbrs", "default", "issuance")):
        return "CREDIT / SUKUK"
    if any(k in text_lower for k in ("cpi", "pce", "gdp", "inflation", "unemployment", "payroll", "claims", "pmi", "opec", "oil", "brent")):
        return "MACRO"
    return "MARKETS"


def make_two_sentence_summary(entry: dict, title: str, source: str, region: str) -> str:
    raw_sum = entry.get("summary") or entry.get("description") or ""
    text = re.sub(r"<[^>]+>", " ", html.unescape(raw_sum))
    text = re.sub(r"\s+", " ", text).strip()
    sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", text) if len(s.strip()) > 15] if text else []
    if len(sents) >= 2:
        combined = f"{sents[0]} {sents[1]}"
    elif len(sents) == 1:
        combined = f"{sents[0]} Tracked in {region} financial updates via {source}."
    else:
        combined = f"{title}. Reported in {region} financial coverage by {source}."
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
                ist_label = to_ist_str(entry_dt) if entry_dt else to_ist_str(now_utc)

                items.append({
                    "region": region,
                    "topic": topic,
                    "title": clean_title,
                    "summary": make_two_sentence_summary(entry, clean_title, source, region),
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


def matches_allowed_indicator(name_lower: str) -> bool:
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


def fmt_cal_num(val, unit: str = "", multiplier: str = "") -> str:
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
            if not name or not matches_allowed_indicator(name.lower()):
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

            mode = str(ev.get("timeMode") or "").lower()
            date_ist = to_ist_str(ev_dt, include_time=(mode == "exact")) if ev_dt else "--"
            unit = str(ev.get("unit") or "")
            mult = str(ev.get("multiplier") or "")
            act = fmt_cal_num(ev.get("actual"), unit, mult)
            fcst = fmt_cal_num(ev.get("forecast"), unit, mult)
            prior_raw = ev.get("revisedPrevious") if ev.get("revisedPrevious") is not None else ev.get("previous")
            prior = fmt_cal_num(prior_raw, unit, mult)

            row = {
                "date_ist": date_ist,
                "region": region,
                "indicator": f"{name} ({cc})" if region == "GCC" else name,
                "actual": act,
                "forecast": fcst,
                "prior": prior,
                "_ts": ev_dt.timestamp() if ev_dt else 0,
            }
            if ev_dt and ev_dt > now_utc:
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

    def match_note(keywords: list[str], fallback_title: str, fallback_summary: str) -> dict:
        kw_l = [k.lower() for k in keywords]
        for n in news_items:
            hay = f"{n.get('title', '')} {n.get('summary', '')}".lower()
            if any(k in hay for k in kw_l):
                return {
                    "news_title": n.get("title", fallback_title),
                    "news_summary": n.get("summary", fallback_summary),
                    "news_link": n.get("link", ""),
                }
        return {"news_title": fallback_title, "news_summary": fallback_summary, "news_link": ""}

    api_res = fetch_api_calendar(now_utc)
    if api_res is not None:
        recent_raw, upcoming_raw = api_res
        for r in recent_raw:
            note = match_note([r["indicator"].split()[0], r["region"]], f"{r['region']} release", "Tracked across US, GCC, and India macro releases in IST. Relevant to rates, inflation expectations, and market pricing.")
            r.update(note)
        for u in upcoming_raw:
            note = match_note([u["indicator"].split()[0], u["region"]], f"Upcoming {u['region']} release", "Scheduled within the next two weeks in IST. Key for policy expectations, yields, and cross-asset sentiment.")
            u.update(note)
        return {
            "source": "biquote",
            "as_of_ist": to_ist_str(now_utc),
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
            "indicator": "GDP Growth",
            "actual": gdp_act,
            "forecast": "--",
            "prior": gdp_pr,
            **match_note(["gdp"], "US growth release", "Tracks US output momentum alongside inflation and rate expectations. Relevant for curve pricing and credit risk."),
        },
        {
            "date_ist": macro_series.get("us_pce", {}).get("as_of") or str(today_ist - datetime.timedelta(days=4)),
            "region": "US",
            "indicator": "PCE (YoY)",
            "actual": pce_act,
            "forecast": "--",
            "prior": pce_pr,
            **match_note(["pce", "inflation"], "US PCE inflation", "Monitors headline consumer inflation trends relevant to Fed decisions. Shapes front-end Treasury pricing."),
        },
        {
            "date_ist": macro_series.get("us_core_pce", {}).get("as_of") or str(today_ist - datetime.timedelta(days=4)),
            "region": "US",
            "indicator": "Core PCE (YoY)",
            "actual": cpce_act,
            "forecast": "--",
            "prior": cpce_pr,
            **match_note(["core", "inflation", "fed"], "US Core PCE inflation", "Excludes volatile food and energy components to gauge underlying price pressure. Key input for monetary policy."),
        },
        {
            "date_ist": macro_series.get("us_claims", {}).get("as_of") or str(today_ist - datetime.timedelta(days=3)),
            "region": "US",
            "indicator": "Initial Jobless Claims",
            "actual": clm_act,
            "forecast": "--",
            "prior": clm_pr,
            **match_note(["claims", "labor", "jobs"], "US weekly claims", "Tracks weekly unemployment filings as a high-frequency read on labor tightness. Influences Fed expectations and credit spreads."),
        },
        {
            "date_ist": "Past 2W",
            "region": "INDIA",
            "indicator": "CPI (YoY)",
            "actual": "6.09% YoY",
            "forecast": "--",
            "prior": "5.54% YoY",
            **match_note(["india", "cpi", "rbi"], "India CPI inflation", "Tracks headline consumer price inflation in India on a YoY basis. Key for RBI rate decisions, G-Secs, and INR."),
        },
        {
            "date_ist": "Past 2W",
            "region": "GCC",
            "indicator": "CPI (YoY) / GDP",
            "actual": "--",
            "forecast": "--",
            "prior": "--",
            **match_note(["gcc", "saudi", "uae", "qatar"], "GCC macro releases", "Covers regional inflation and growth dynamics across GCC economies. Relevant for sovereign/GRE sukuk and fiscal outlooks."),
        },
    ]

    upcoming = [
        {
            "date_ist": "04 Dec 2026",
            "region": "INDIA",
            "indicator": "CPI (YoY) / GDP & RBI MPC",
            "actual": "--",
            "forecast": "--",
            "prior": "6.09% YoY",
            **match_note(["rbi", "india", "mpc"], "RBI policy & India macro", "Scheduled around the December RBI policy window with YoY inflation and growth in focus. Watched closely by bond and FX markets."),
        },
        {
            "date_ist": "10 Dec 2026, 12:30 AM IST",
            "region": "US",
            "indicator": "CPI (YoY) / Core CPI (YoY) & FOMC",
            "actual": "--",
            "forecast": "--",
            "prior": f"CPI {cpi_pr} / Core {ccpi_pr}",
            **match_note(["fomc", "fed", "cpi"], "US inflation & FOMC", "US FOMC decision lands overnight in IST alongside CPI YoY releases. Major catalyst for yields and USD."),
        },
        {
            "date_ist": "Next 2W",
            "region": "US",
            "indicator": "Unemployment Rate & Claims",
            "actual": "--",
            "forecast": "--",
            "prior": unemp_pr,
            **match_note(["unemployment", "payroll", "labor"], "US labor releases", "Tracks unemployment and labor conditions within the two-week window. Guides Fed rate path and risk sentiment."),
        },
        {
            "date_ist": "Next 2W",
            "region": "GCC",
            "indicator": "CPI (YoY) / GDP / Labor",
            "actual": "--",
            "forecast": "--",
            "prior": "--",
            **match_note(["gcc", "sukuk", "opec"], "GCC macro developments", "Covers upcoming GCC inflation, GDP, or labor prints and regional energy/market news. Relevant to GCC fixed income and sovereign credit."),
        },
    ]

    return {
        "source": "fred_fallback",
        "as_of_ist": to_ist_str(now_utc),
        "as_of_date_ist": today_ist.isoformat(),
        "window_start_ist": start_past.isoformat(),
        "window_end_ist": end_future.isoformat(),
        "recent": recent,
        "upcoming": upcoming,
    }


def synthesize_gemini_brief(ust: dict, credit: dict, equities: list, commodities: list, fx: list, news: list) -> dict | None:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return None

    compact_ctx = {
        "ust_10y": ust.get("10Y"),
        "ust_2y": ust.get("2Y"),
        "ust_30y": ust.get("30Y"),
        "top_credit": [
            {"name": v.get("label"), "latest": v.get("latest"), "chg_1w": v.get("chg_1w")}
            for v in list(credit.values())[:5]
        ],
        "top_equities": [{"name": x.get("name"), "pct_1w": x.get("pct_1w")} for x in equities[:6]],
        "top_commodities": [{"name": x.get("name"), "pct_1w": x.get("pct_1w")} for x in commodities[:4]],
        "top_fx": [{"name": x.get("name"), "pct_1w": x.get("pct_1w")} for x in fx[:5]],
        "headlines": [{"region": n.get("region"), "title": n.get("title")} for n in news[:16]],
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
    news = fetch_news_feeds(now_utc)
    ai_notes = synthesize_gemini_brief(ust, credit, equities, commodities, fx, news)

    payload = {
        "generated_at_utc": now_utc.isoformat(),
        "generated_at_ist": to_ist_str(now_utc),
        "ust_curve": ust,
        "credit_oas": credit,
        "equities": equities,
        "commodities": commodities,
        "fx": fx,
        "calendar": build_calendar_window(now_ist, now_utc, macro_series, news),
        "ai_notes": ai_notes,
        "news": news,
    }

    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)


if __name__ == "__main__":
    main()
