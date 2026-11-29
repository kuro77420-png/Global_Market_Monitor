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
CAL_COUNTRIES = ["US", "SA", "AE", "QA", "KW", "BH", "OM", "IN"]
CAL_KEYWORDS = ("gdp", "cpi", "pce", "unemployment", "jobless claims", "initial claims", "nonfarm")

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
    "macro_fallback": {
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
        combined = f"{sents[0]} Tracked under {region} finance coverage via {source}."
    else:
        combined = f"{title}. Reported in {region} financial coverage by {source}."
    if len(combined) > 260:
        combined = combined[:257].rsplit(" ", 1)[0].rstrip(".,;:") + "..."
    return combined


def story_signature(title: str) -> str:
    cleaned = re.sub(r"\s+-\s+[^-]+\$", "", title).lower()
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
                ist_label = to_ist_str(entry_dt, True) if entry_dt else to_ist_str(now_utc, True)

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


def format_cal_num(val, unit: str = "", mult: str = "") -> str:
    if val is None or val == "":
        return "--"
    try:
        num = float(val)
        s = f"{num:.2f}" if abs(num) < 100 else f"{num:,.1f}"
    except (ValueError, TypeError):
        s = str(val)
    if mult and mult != "none":
        s = f"{s} {mult}"
    if unit == "percent":
        return f"{s}%"
    return s


def map_cal_region(cc: str) -> str:
    c = (cc or "").upper()
    if c == "US":
        return "US"
    if c == "IN":
        return "INDIA"
    if c in ("SA", "AE", "QA", "KW", "BH", "OM"):
        return "GCC"
    return c


def build_calendar_window(now_ist: datetime.datetime, macro_series: dict, news_items: list) -> dict:
    today_ist = now_ist.date()
    start_past = today_ist - datetime.timedelta(days=14)
    end_future = today_ist + datetime.timedelta(days=14)

    def match_note(region: str, indicator: str) -> dict:
        words = [w.lower() for w in re.findall(r"[a-zA-Z]{3,}", indicator)]
        reg_l = region.lower()
        for n in news_items:
            hay = f"{n.get('title', '')} {n.get('summary', '')} {n.get('region', '')}".lower()
            if any(w in hay for w in words):
                return {
                    "news_title": n.get("title", ""),
                    "news_summary": n.get("summary", ""),
                    "news_link": n.get("link", ""),
                }
        for n in news_items:
            if str(n.get("region", "")).lower() == reg_l:
                return {
                    "news_title": n.get("title", ""),
                    "news_summary": n.get("summary", ""),
                    "news_link": n.get("link", ""),
                }
        return {
            "news_title": f"{region} macro release",
            "news_summary": f"Tracked across {region} within the ±2-week IST window. Monitor official print and rate/spread reaction.",
            "news_link": "",
        }

    recent = []
    upcoming = []

    try:
        resp = requests.get(
            "https://biquote.io/api/calendar",
            params={
                "from": start_past.isoformat(),
                "to": end_future.isoformat(),
                "countries": ",".join(CAL_COUNTRIES),
                "limit": 250,
            },
            timeout=20,
        )
        resp.raise_for_status()
        events = resp.json()
        if isinstance(events, dict) and isinstance(events.get("data"), list):
            events = events["data"]

        if isinstance(events, list):
            for ev in events:
                name = str(ev.get("name") or ev.get("event") or "").strip()
                if not name:
                    continue
                if not any(kw in name.lower() for kw in CAL_KEYWORDS):
                    continue

                reg = map_cal_region(str(ev.get("countryCode") or ev.get("country") or ""))
                if reg not in ("US", "GCC", "INDIA"):
                    continue

                raw_time = ev.get("time") or ev.get("date") or ""
                ev_dt_utc = None
                if raw_time:
                    try:
                        iso_s = str(raw_time).replace("Z", "+00:00")
                        ev_dt_utc = datetime.datetime.fromisoformat(iso_s)
                        if ev_dt_utc.tzinfo is None:
                            ev_dt_utc = ev_dt_utc.replace(tzinfo=datetime.timezone.utc)
                        ev_dt_utc = ev_dt_utc.astimezone(datetime.timezone.utc)
                    except ValueError:
                        ev_dt_utc = None

                is_exact = str(ev.get("timeMode") or "").lower() == "exact"
                if ev_dt_utc:
                    date_ist_str = to_ist_str(ev_dt_utc, include_time=is_exact)
                    ev_date_ist = ev_dt_utc.astimezone(IST).date()
                else:
                    date_ist_str = str(raw_time) or "--"
                    ev_date_ist = today_ist

                actual_s = format_cal_num(ev.get("actual"), str(ev.get("unit") or ""), str(ev.get("multiplier") or ""))
                fcst_s = format_cal_num(ev.get("forecast"), str(ev.get("unit") or ""), str(ev.get("multiplier") or ""))
                prior_val = ev.get("revisedPrevious") if ev.get("revisedPrevious") is not None else ev.get("previous")
                prior_s = format_cal_num(prior_val, str(ev.get("unit") or ""), str(ev.get("multiplier") or ""))

                row = {
                    "date_ist": date_ist_str,
                    "region": reg,
                    "indicator": name,
                    "actual": actual_s,
                    "forecast": fcst_s,
                    "prior": prior_s,
                    "ts_epoch": int(ev_dt_utc.timestamp()) if ev_dt_utc else 0,
                    **match_note(reg, name),
                }

                if actual_s != "--" or ev_date_ist <= today_ist:
                    recent.append(row)
                else:
                    upcoming.append(row)
    except Exception:
        pass

    if not recent and not upcoming:
        def fred_pair(key, yoy=False):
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

        gdp_a, gdp_p = fred_pair("us_gdp")
        pce_a, pce_p = fred_pair("us_pce", True)
        cpce_a, cpce_p = fred_pair("us_core_pce", True)
        clm_a, clm_p = fred_pair("us_claims")
        recent = [
            {"date_ist": macro_series.get("us_gdp", {}).get("as_of") or "--", "region": "US", "indicator": "GDP Growth", "actual": gdp_a, "forecast": "--", "prior": gdp_p, **match_note("US", "GDP")},
            {"date_ist": macro_series.get("us_pce", {}).get("as_of") or "--", "region": "US", "indicator": "PCE (YoY)", "actual": pce_a, "forecast": "--", "prior": pce_p, **match_note("US", "PCE inflation")},
            {"date_ist": macro_series.get("us_core_pce", {}).get("as_of") or "--", "region": "US", "indicator": "Core PCE (YoY)", "actual": cpce_a, "forecast": "--", "prior": cpce_p, **match_note("US", "Core PCE inflation")},
            {"date_ist": macro_series.get("us_claims", {}).get("as_of") or "--", "region": "US", "indicator": "Initial Jobless Claims", "actual": clm_a, "forecast": "--", "prior": clm_p, **match_note("US", "Jobless claims")},
        ]

    recent.sort(key=lambda x: x.get("ts_epoch", 0), reverse=True)
    upcoming.sort(key=lambda x: x.get("ts_epoch", 0))

    return {
        "as_of_ist": to_ist_str(now_ist.astimezone(datetime.timezone.utc), True),
        "as_of_date_ist": today_ist.isoformat(),
        "window_start_ist": start_past.isoformat(),
        "window_end_ist": end_future.isoformat(),
        "recent": recent[:25],
        "upcoming": upcoming[:25],
    }


def synthesize_with_gemini(now_ist_str: str, ust: dict, credit: dict, equities: list, commodities: list, fx: list, news: list) -> dict | None:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return None

    compact_payload = {
        "updated_ist": now_ist_str,
        "ust_10y": ust.get("10Y"),
        "ust_2y": ust.get("2Y"),
        "ust_3m": ust.get("3M"),
        "credit_top": list(credit.items())[:5],
        "equities_top": equities[:6],
        "commodities_top": commodities[:4],
        "fx_top": fx[:6],
        "headlines": [{"r": n["region"], "t": n["title"]} for n in news[:18]],
    }

    prompt = (
        "You are a fixed-income and global markets analyst. Based ONLY on the JSON below, return valid JSON with keys: "
        "credit_takeaway, commodities_takeaway, equities_takeaway, fx_takeaway, outlook_note. "
        "Each value must be a concise 1-2 sentence objective synthesis using the provided numbers and headlines. "
        "Do not invent figures not in the JSON.\n" + json.dumps(compact_payload)
    )

    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent?key={api_key}"
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2},
    }

    try:
        resp = requests.post(url, json=body, timeout=25)
        resp.raise_for_status()
        data = resp.json()
        txt = data["candidates"][0]["content"]["parts"][0]["text"]
        parsed = json.loads(txt)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        return None
    return None


def main():
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    now_ist = now_utc.astimezone(IST)
    now_ist_str = to_ist_str(now_utc, True)

    ust = {label: fetch_fred_series(sid) for label, sid in FRED_SERIES["ust"].items()}
    credit = {key: {"label": label, **fetch_fred_series(sid)} for key, (sid, label) in FRED_SERIES["credit"].items()}
    macro_series = {
        key: fetch_fred_series(sid, compute_yoy=(key in ("us_cpi", "us_core_cpi", "us_pce", "us_core_pce")))
        for key, (sid, _) in FRED_SERIES["macro_fallback"].items()
    }
    equities = fetch_yf_group(YF_TICKERS["equities"])
    commodities = fetch_yf_group(YF_TICKERS["commodities"])
    fx = fetch_yf_group(YF_TICKERS["fx"])
    news = fetch_news_feeds(now_utc)
    ai_notes = synthesize_with_gemini(now_ist_str, ust, credit, equities, commodities, fx, news)

    payload = {
        "generated_at_utc": now_utc.isoformat(),
        "generated_at_ist": now_ist_str,
        "ust_curve": ust,
        "credit_oas": credit,
        "equities": equities,
        "commodities": commodities,
        "fx": fx,
        "calendar": build_calendar_window(now_ist, macro_series, news),
        "ai_notes": ai_notes or {},
        "news": news,
    }

    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)


if __name__ == "__main__":
    main()
