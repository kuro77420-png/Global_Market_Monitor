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
MAX_ITEMS_PER_BUCKET = 15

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
    "sov_10y": {
        "Euro Area": "IRLTLT01DEM156N",
        "France": "IRLTLT01FRM156N",
        "Italy": "IRLTLT01ITM156N",
        "United Kingdom": "IRLTLT01GBM156N",
        "Japan": "IRLTLT01JPM156N",
        "Switzerland": "IRLTLT01CHM156N",
        "Canada": "IRLTLT01CAM156N",
        "Australia": "IRLTLT01AUM156N",
        "Sweden": "IRLTLT01SEM156N",
        "Norway": "IRLTLT01NOM156N",
        "India": "INDIRLTLT01STM",
    },
    "credit": {
        "us_ig_oas": ("BAMLC0A0CM", "US Corporate IG OAS"),
        "us_hy_oas": ("BAMLH0A0HYM2", "US High Yield OAS"),
        "euro_hy_oas": ("BAMLHE00EHYIOAS", "Euro High Yield OAS"),
        "euro_em_corp_oas": ("BAMLEMEBCRPIEOAS", "Euro EM Corporate Plus OAS"),
        "em_corp_oas": ("BAMLEMCBPIOAS", "EM Corporate Plus OAS"),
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
    ("US", "US \"bank failure\" OR FDIC OR OCC OR downgrade OR upgrade OR FOMC OR Treasury OR CPI OR \"stocks fall\" OR \"stocks rally\" OR gold"),
    ("GCC", "GCC OR Saudi OR UAE OR Qatar OR Kuwait OR Oman OR Bahrain Brent OR OPEC OR sukuk OR rating OR bank"),
    ("INDIA", "India RBI OR repo OR G-Sec OR rupee OR Nifty OR Sensex OR CPI OR GDP OR MCX gold OR MCX silver OR bank"),
    ("EUROPE", "Europe ECB OR BoE OR Bund OR OAT OR BTP OR gilt OR downgrade OR upgrade OR bank OR CPI OR FTSE OR DAX"),
    ("OTHER", "BoJ OR PBOC OR RBA OR downgrade OR upgrade OR OPEC OR Brent OR gold OR \"credit spread\""),
    ("OUTLOOK", "\"economic outlook\" OR \"credit outlook\" OR \"rate outlook\" OR \"bond outlook\" OR \"bank outlook\" OR \"market outlook\" OR forecast"),
    ("POLITICS", "tariff OR tariffs OR election OR prime minister OR president OR parliament OR budget OR fiscal OR trade policy"),
    ("CONFLICT", "war OR ceasefire OR airstrike OR sanctions OR \"Strait of Hormuz\" OR \"Red Sea\" OR \"Middle East\" OR Ukraine OR military"),
]

NEWS_QUERY_EXCLUSIONS = " -site:sports.yahoo.com -site:travelandleisure.com -site:espn.com"

BLOCKED_NEWS_SOURCES = (
    "yahoo sports",
    "travel + leisure",
    "travel and leisure",
    "travelandleisure",
    "espn",
    "cbs sports",
    "fox sports",
    "bleacher report",
    "essentially sports",
    "goal.com",
    "cricinfo",
    "espncricinfo",
    "lonely planet",
    "conde nast traveler",
    "cntraveler",
    "people",
    "variety",
    "hollywood reporter",
    "tmz",
)

SPORTS_LEISURE_BLOCKLIST = (
    "cricket", "football", "soccer", "nba", "nfl", "nhl", "mlb", "tennis", "golf",
    "olympics", "tournament", "championship", "match", "league", "world cup", "grand prix",
    "box office", "movie", "film", "celebrity", "actor", "actress", "concert", "festival",
    "vacation", "tourism", "hotel", "resort", "recipe", "horoscope", "zodiac"
)

FINANCE_SIGNAL_WORDS = (
    "yield", "treasury", "fed", "fomc", "ecb", "boe", "boj", "rbi", "rate", "repo",
    "g-sec", "bund", "oat", "btp", "gilt", "sukuk", "bond", "credit", "spread", "oas", "cds",
    "moody", "fitch", "s&p", "dbrs", "rating", "downgrade", "upgrade", "bank", "fdic", "occ",
    "cpi", "pce", "gdp", "inflation", "unemployment", "claims", "payrolls", "opec", "brent",
    "crude", "gold", "silver", "mcx", "copper", "rupee", "inr", "dollar", "dxy", "yen", "euro",
    "nifty", "sensex", "s&p 500", "nasdaq", "dow", "tariff", "sanctions", "war", "ceasefire", "hormuz"
)

CONFLICT_TERMS = ("war", "ceasefire", "airstrike", "sanctions", "hormuz", "red sea", "conflict", "ukraine", "missile", "military", "geopolitical")
POLITICS_TERMS = ("tariff", "tariffs", "election", "elections", "prime minister", "president", "parliament", "cabinet", "government", "budget", "fiscal", "senate", "congress", "bill", "lawmaker")
OUTLOOK_TERMS = ("outlook", "forecast", "forecasts", "projection", "projections", "guidance", "2027", "next year", "medium-term", "long-term", "strategist", "view")
RATES_TERMS = ("fomc", "rbi", "mpc", "ecb", "boe", "boj", "snb", "boc", "rba", "riksbank", "norges", "repo rate", "policy rate", "rate cut", "rate hike", "rate decision", "hawkish", "dovish")
CREDIT_TERMS = ("yield", "yields", "treasury", "g-sec", "bund", "oat", "btp", "gilt", "credit spread", "oas", "cds", "downgrade", "upgrade", "sovereign rating", "rating", "bank failure", "fdic", "occ", "receivership", "sukuk", "bond", "default", "refinancing")
MACRO_TERMS = ("cpi", "core cpi", "pce", "core pce", "gdp", "inflation", "unemployment", "jobless claims", "initial claims", "nonfarm payrolls", "payrolls", "pmi", "retail sales", "industrial production")


def to_ist_str(dt_utc: datetime.datetime, include_time: bool = True) -> str:
    ist_dt = dt_utc.astimezone(IST)
    if include_time:
        return ist_dt.strftime("%d %b %Y, %I:%M %p IST")
    return ist_dt.strftime("%d %b %Y")


def format_fred_date(dt_str: str | None, is_monthly: bool = False) -> str:
    if not dt_str:
        return "--"
    if is_monthly:
        try:
            d = datetime.date.fromisoformat(dt_str)
            return d.strftime("%b %Y")
        except ValueError:
            return dt_str
    return dt_str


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


def fetch_fred_series(series_id: str, compute_yoy: bool = False, is_monthly: bool = False) -> dict:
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
            return {"latest": None, "as_of": None, "as_of_label": "--"}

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
            "as_of_label": format_fred_date(latest_dt, is_monthly=is_monthly),
        }
        if compute_yoy:
            out["yoy_pct"] = pick_yoy_val(rows)
        return out
    except Exception as exc:
        return {"error": str(exc), "latest": None, "as_of_label": "--"}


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


def is_blocked_source(source: str, link: str) -> bool:
    s_low = f"{source} {link}".lower()
    return any(b in s_low for b in BLOCKED_NEWS_SOURCES)


def is_off_topic_sports_or_leisure(text_lower: str) -> bool:
    has_block = any(re.search(r"\b" + re.escape(w) + r"\b", text_lower) for w in SPORTS_LEISURE_BLOCKLIST)
    if not has_block:
        return False
    has_fin = any(k in text_lower for k in FINANCE_SIGNAL_WORDS)
    return not has_fin


def detect_topic(text_lower: str, query_bucket: str) -> str:
    if query_bucket == "CONFLICT" or any(k in text_lower for k in CONFLICT_TERMS):
        return "Conflict"
    if query_bucket == "POLITICS" or any(k in text_lower for k in POLITICS_TERMS):
        return "Politics"
    if any(k in text_lower for k in RATES_TERMS):
        return "Rates"
    if any(k in text_lower for k in CREDIT_TERMS):
        return "Credit"
    if any(k in text_lower for k in MACRO_TERMS):
        return "Macro"
    if query_bucket == "OUTLOOK" or any(k in text_lower for k in OUTLOOK_TERMS):
        return "Outlook"
    return "Market"


def infer_region_from_text(text_lower: str, query_bucket: str) -> str:
    if query_bucket in ("US", "GCC", "INDIA", "EUROPE", "OTHER"):
        return query_bucket
    if any(k in text_lower for k in ("saudi", "uae", "qatar", "kuwait", "bahrain", "oman", "gcc", "gulf", "hormuz", "red sea", "iran", "israel", "middle east")):
        return "GCC"
    if any(k in text_lower for k in ("india", "rbi", "rupee", "nifty", "sensex", "mcx")):
        return "INDIA"
    if any(k in text_lower for k in ("ukraine", "russia", "europe", "eu ", "ecb", "uk ", "britain", "germany", "france", "italy", "ftse", "dax")):
        return "EUROPE"
    if any(k in text_lower for k in ("us ", "u.s.", "united states", "fed ", "fomc", "treasury", "fdic", "occ", "wall street")):
        return "US"
    return "OTHER"


def score_market_impact(title_lower: str, summary_lower: str) -> int:
    score = 0
    if re.search(r"\b\d+(?:\.\d+)?\s*(?:bps|%|percent|billion|bn|trillion|₹)\b", f"{title_lower} {summary_lower}"):
        score += 3
    high_impact = (
        "bank failure", "fdic", "occ", "downgrade", "upgrade", "rating", "opec", "brent",
        "fomc", "rbi", "ecb", "boe", "boj", "cpi", "gdp", "war", "ceasefire", "sanctions",
        "hormuz", "spread", "sukuk", "default", "tariff", "outlook", "mcx"
    )
    for term in high_impact:
        if term in title_lower:
            score += 2
        elif term in summary_lower:
            score += 1
    if any(w in title_lower for w in ("amid", "after", "as ", "sparks", "sinks", "surges", "jumps", "drops", "cuts", "hikes", "warns")):
        score += 2
    return score


def make_two_sentence_summary(entry: dict, title: str, source: str) -> str:
    raw_sum = entry.get("summary") or entry.get("description") or ""
    text = re.sub(r"<[^>]+>", " ", html.unescape(raw_sum))
    text = re.sub(r"\s+", " ", text).strip()
    sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", text) if len(s.strip()) > 15] if text else []
    if len(sents) >= 2:
        combined = f"{sents[0]} {sents[1]}"
    elif len(sents) == 1:
        combined = f"{sents[0]} {source} links the move to policy, credit, commodity, or geopolitical drivers."
    else:
        combined = f"{title}. {source} highlights the catalyst and its market implications across rates, credit, and assets."
    if len(combined) > 265:
        combined = combined[:262].rsplit(" ", 1)[0].rstrip(".,;:") + "..."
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

    for q_bucket, query in NEWS_QUERIES:
        full_query = query + NEWS_QUERY_EXCLUSIONS
        rss_url = f"https://news.google.com/rss/search?q={quote_plus(full_query)}&hl=en-US&gl=US&ceid=US:en"
        try:
            parsed = feedparser.parse(rss_url)
            candidates = []
            for entry in parsed.entries[:35]:
                entry_dt = parse_entry_dt(entry)
                if entry_dt is None or entry_dt < cutoff_utc or entry_dt > now_utc + datetime.timedelta(hours=12):
                    continue
                raw_title = entry.get("title", "").strip()
                if not raw_title:
                    continue
                source = "Google News"
                clean_title = raw_title
                if " - " in raw_title:
                    parts = raw_title.rsplit(" - ", 1)
                    clean_title, source = parts[0].strip(), parts[1].strip()
                link_url = entry.get("link", "")
                if is_blocked_source(source, link_url):
                    continue
                summary_txt = make_two_sentence_summary(entry, clean_title, source)
                hay_l = f"{clean_title} {summary_txt} {source}".lower()
                if is_off_topic_sports_or_leisure(hay_l):
                    continue
                imp = score_market_impact(clean_title.lower(), summary_txt.lower())
                candidates.append((imp, entry_dt, clean_title, source, summary_txt, link_url))

            candidates.sort(key=lambda c: (-c[0], -(c[1].timestamp() if c[1] else 0)))
            added = 0
            for _, entry_dt, clean_title, source, summary_txt, link_url in candidates:
                if added >= MAX_ITEMS_PER_BUCKET:
                    break
                sig = story_signature(clean_title)
                if not sig or is_similar_story(sig, seen_sigs):
                    continue
                seen_sigs.append(sig)
                hay_l = f"{clean_title} {summary_txt} {source}".lower()
                region = infer_region_from_text(hay_l, q_bucket)
                topic = detect_topic(hay_l, q_bucket)
                ist_label = to_ist_str(entry_dt, include_time=True)

                items.append({
                    "region": region,
                    "topic": topic,
                    "title": clean_title,
                    "summary": summary_txt,
                    "source": source,
                    "published_ist": ist_label,
                    "ts_epoch": int(entry_dt.timestamp()),
                    "link": link_url,
                })
                added += 1
        except Exception:
            continue

    items.sort(key=lambda x: -x["ts_epoch"])
    return items


def extract_mcx_from_news(news_items: list) -> list:
    out = []
    for metal, pattern_10g_or_kg in [
        ("MCX Gold", re.compile(r"mcx\s+gold[^₹\d]{0,60}₹\s*([0-9,]+(?:\.[0-9]+)?)\s*(?:per\s*10\s*g|/\s*10\s*g)?", re.I)),
        ("MCX Silver", re.compile(r"mcx\s+silver[^₹\d]{0,60}₹\s*([0-9,]+(?:\.[0-9]+)?)\s*(?:per\s*kg|/\s*kg)?", re.I)),
    ]:
        for n in news_items:
            blob = f"{n.get('title', '')} {n.get('summary', '')}"
            if metal.lower() not in blob.lower() and "mcx" not in blob.lower():
                continue
            m = pattern_10g_or_kg.search(blob)
            if not m:
                continue
            raw_num = float(m.group(1).replace(",", ""))
            if "Gold" in metal:
                per_gram = round(raw_num / 10.0, 2) if raw_num > 20000 else round(raw_num, 2)
                quote_str = f"₹{raw_num:,.0f}/10g (₹{per_gram:,.2f}/g)"
            else:
                per_gram = round(raw_num / 1000.0, 2) if raw_num > 1000 else round(raw_num, 2)
                quote_str = f"₹{raw_num:,.0f}/kg (₹{per_gram:,.2f}/g)"
            out.append({
                "metal": metal,
                "quote": quote_str,
                "per_gram_inr": per_gram,
                "headline": n.get("title", ""),
                "source": n.get("source", "News"),
                "published_ist": n.get("published_ist", ""),
                "link": n.get("link", ""),
            })
            break
    return out


def matches_calendar_event(name_lower: str) -> bool:
    allowed = (
        "gdp",
        "cpi",
        "core cpi",
        "pce",
        "core pce",
        "unemployment",
        "jobless claims",
        "initial jobless",
        "nonfarm payrolls",
        "payrolls",
        "jolts",
        "fomc",
        "interest rate decision",
        "rate decision",
        "rbi",
        "ecb",
        "boe",
        "boj",
    )
    return any(k in name_lower for k in allowed)


def normalize_unit_symbol(unit: str) -> str:
    u = str(unit or "").strip()
    if not u or u.lower() in ("none", "null"):
        return ""
    if u.lower() in ("percent", "percentage", "pct"):
        return "%"
    return u


def fmt_cal_num(val, unit: str = "", multiplier: str = "", is_yoy: bool = False) -> str:
    if val is None or val == "":
        return "--"
    try:
        num = float(val)
        s = f"{num:g}"
    except (TypeError, ValueError):
        s = str(val).strip()

    s = re.sub(r"\s*\b(?:percent|percentage)\b", "%", s, flags=re.I)

    u = normalize_unit_symbol(unit)
    mult = str(multiplier or "").strip()
    if mult and mult.lower() not in ("none", "null"):
        s = f"{s} {mult}"
    if u == "%":
        if not s.endswith("%"):
            s = f"{s}%"
    elif u:
        s = f"{s} {u}"

    if is_yoy and "yoy" not in s.lower():
        s = f"{s} YoY".strip()
    return s.strip()


def parse_cal_events(events: list, now_utc: datetime.datetime, force_future: bool = False) -> list:
    out = []
    for ev in events:
        name = str(ev.get("name") or ev.get("event") or "").strip()
        name_l = name.lower()
        if not name or not matches_calendar_event(name_l):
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

        is_future = force_future or bool(ev_dt and ev_dt > now_utc)
        mode = str(ev.get("timeMode") or "").lower()
        date_ist = to_ist_str(ev_dt, include_time=(is_future and mode != "date")) if ev_dt else "--"

        is_yoy = any(k in name_l for k in ("cpi", "pce", "gdp"))
        unit = str(ev.get("unit") or "")
        mult = str(ev.get("multiplier") or "")
        act = fmt_cal_num(ev.get("actual"), unit, mult, is_yoy=is_yoy)
        fcst = fmt_cal_num(ev.get("forecast"), unit, mult, is_yoy=is_yoy)
        prior_raw = ev.get("revisedPrevious") if ev.get("revisedPrevious") is not None else ev.get("previous")
        prior = fmt_cal_num(prior_raw, unit, mult, is_yoy=is_yoy)

        out.append({
            "date_ist": date_ist,
            "region": region,
            "indicator": f"{name} ({cc})" if region == "GCC" else name,
            "actual": act,
            "forecast": fcst,
            "prior": prior,
            "_is_future": is_future,
            "_ts": ev_dt.timestamp() if ev_dt else 0,
        })
    return out


def fetch_api_calendar(now_utc: datetime.datetime) -> tuple[list, list] | None:
    start_utc = (now_utc - datetime.timedelta(days=14)).strftime("%Y-%m-%dT00:00:00Z")
    end_utc = (now_utc + datetime.timedelta(days=14)).strftime("%Y-%m-%dT23:59:59Z")
    range_url = (
        f"https://biquote.io/api/calendar?from={quote_plus(start_utc)}"
        f"&to={quote_plus(end_utc)}&countries={CAL_COUNTRIES}&limit=250"
    )
    up_url = f"https://biquote.io/api/calendar/upcoming?countries={CAL_COUNTRIES}&limit=250"

    recent = []
    upcoming = []
    got_any = False

    try:
        resp = requests.get(range_url, timeout=20)
        resp.raise_for_status()
        payload = resp.json()
        events = payload if isinstance(payload, list) else payload.get("events") or payload.get("data") or []
        if isinstance(events, list) and events:
            got_any = True
            for row in parse_cal_events(events, now_utc, force_future=False):
                if row["_is_future"]:
                    upcoming.append(row)
                else:
                    recent.append(row)
    except Exception:
        pass

    try:
        resp_up = requests.get(up_url, timeout=20)
        resp_up.raise_for_status()
        up_payload = resp_up.json()
        up_events = up_payload if isinstance(up_payload, list) else up_payload.get("events") or up_payload.get("data") or []
        if isinstance(up_events, list) and up_events:
            got_any = True
            cutoff_ts = (now_utc + datetime.timedelta(days=14)).timestamp()
            for row in parse_cal_events(up_events, now_utc, force_future=True):
                if row["_ts"] and row["_ts"] <= cutoff_ts:
                    upcoming.append(row)
    except Exception:
        pass

    if not got_any:
        return None

    def dedup_rows(rows, desc=False):
        seen = set()
        out = []
        ordered = sorted(rows, key=lambda x: (-x["_ts"] if desc else x["_ts"]))
        for r in ordered:
            key = (r["date_ist"], r["region"], r["indicator"])
            if key in seen:
                continue
            seen.add(key)
            r.pop("_is_future", None)
            r.pop("_ts", None)
            out.append(r)
        return out[:25]

    return dedup_rows(recent, desc=True), dedup_rows(upcoming, desc=False)


def build_calendar_window(now_ist: datetime.datetime, now_utc: datetime.datetime, macro_series: dict) -> dict:
    today_ist = now_ist.date()
    start_past = today_ist - datetime.timedelta(days=14)
    end_future = today_ist + datetime.timedelta(days=14)

    api_res = fetch_api_calendar(now_utc)
    if api_res is not None and (api_res[0] or api_res[1]):
        return {
            "source": "biquote",
            "as_of_ist": to_ist_str(now_utc, include_time=True),
            "as_of_date_ist": today_ist.isoformat(),
            "window_start_ist": start_past.isoformat(),
            "window_end_ist": end_future.isoformat(),
            "recent": api_res[0],
            "upcoming": api_res[1],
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
        {"date_ist": macro_series.get("us_gdp", {}).get("as_of") or str(today_ist - datetime.timedelta(days=2)), "region": "US", "indicator": "GDP Growth (YoY)", "actual": gdp_act, "forecast": "--", "prior": gdp_pr},
        {"date_ist": macro_series.get("us_pce", {}).get("as_of") or str(today_ist - datetime.timedelta(days=4)), "region": "US", "indicator": "PCE (YoY)", "actual": pce_act, "forecast": "--", "prior": pce_pr},
        {"date_ist": macro_series.get("us_core_pce", {}).get("as_of") or str(today_ist - datetime.timedelta(days=4)), "region": "US", "indicator": "Core PCE (YoY)", "actual": cpce_act, "forecast": "--", "prior": cpce_pr},
        {"date_ist": macro_series.get("us_claims", {}).get("as_of") or str(today_ist - datetime.timedelta(days=3)), "region": "US", "indicator": "Initial Jobless Claims", "actual": clm_act, "forecast": "--", "prior": clm_pr},
        {"date_ist": format_fred_date(macro_series.get("us_cpi", {}).get("as_of"), is_monthly=True), "region": "INDIA", "indicator": "CPI (YoY)", "actual": "6.09% YoY", "forecast": "--", "prior": "5.54% YoY"},
        {"date_ist": format_fred_date(macro_series.get("us_cpi", {}).get("as_of"), is_monthly=True), "region": "GCC", "indicator": "CPI (YoY)", "actual": "--", "forecast": "--", "prior": "--"},
    ]

    upcoming_candidates = [
        (datetime.date(2026, 11, 30), "30 Nov 2026, 10:30 AM IST", "INDIA", "GDP Growth (YoY)", "--", "--", "--"),
        (datetime.date(2026, 12, 4), "04 Dec 2026, 10:00 AM IST", "INDIA", "CPI (YoY) & RBI MPC", "--", "--", "6.09% YoY"),
        (datetime.date(2026, 12, 4), "04 Dec 2026, 07:00 PM IST", "US", "Unemployment Rate & Payrolls", "--", "--", unemp_pr),
        (datetime.date(2026, 12, 10), "10 Dec 2026, 12:30 AM IST", "US", "FOMC Rate Decision", "--", "--", "4.00% (upper)"),
        (datetime.date(2026, 12, 10), "10 Dec 2026, 07:00 PM IST", "US", "CPI (YoY) & Core CPI (YoY)", "--", "--", f"CPI {cpi_pr} / Core {ccpi_pr}"),
    ]

    upcoming = [
        {"date_ist": lbl, "region": reg, "indicator": ind, "actual": a, "forecast": f, "prior": p}
        for ev_d, lbl, reg, ind, a, f, p in upcoming_candidates
        if today_ist <= ev_d <= end_future
    ]
    if not upcoming:
        upcoming = [
            {"date_ist": f"By {end_future.strftime('%d %b %Y')} (IST)", "region": "US", "indicator": "CPI (YoY) / Core CPI (YoY) / FOMC", "actual": "--", "forecast": "--", "prior": f"CPI {cpi_pr} / Core {ccpi_pr}"},
            {"date_ist": f"By {end_future.strftime('%d %b %Y')} (IST)", "region": "INDIA", "indicator": "CPI (YoY) / GDP (YoY) / RBI MPC", "actual": "--", "forecast": "--", "prior": "6.09% YoY"},
            {"date_ist": f"By {end_future.strftime('%d %b %Y')} (IST)", "region": "GCC", "indicator": "CPI (YoY) / GDP (YoY)", "actual": "--", "forecast": "--", "prior": "--"},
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


def synthesize_gemini_brief(ust: dict, sov_10y: dict, credit: dict, equities: list, commodities: list, mcx_news: list, fx: list, news: list) -> dict | None:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return None

    compact_ctx = {
        "ust_10y": ust.get("10Y"),
        "ust_2y": ust.get("2Y"),
        "ust_30y": ust.get("30Y"),
        "sov_10y": sov_10y,
        "credit": credit,
        "top_equities": [{"name": x.get("name"), "pct_1w": x.get("pct_1w"), "pct_1m": x.get("pct_1m")} for x in equities[:6]],
        "commodities": [{"name": x.get("name"), "price": x.get("price"), "pct_1w": x.get("pct_1w")} for x in commodities[:5]],
        "mcx_news": mcx_news,
        "top_fx": [{"name": x.get("name"), "price": x.get("price"), "pct_1w": x.get("pct_1w")} for x in fx[:6]],
        "headlines": [{"region": n.get("region"), "topic": n.get("topic"), "title": n.get("title"), "source": n.get("source")} for n in news[:18]],
    }

    prompt = (
        "Return strict JSON only (no markdown fences) with keys "
        "'credit_note', 'commodities_note', 'equities_note', 'fx_note'. "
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

    ust = {label: fetch_fred_series(sid, is_monthly=False) for label, sid in FRED_SERIES["ust"].items()}
    sov_10y = {label: fetch_fred_series(sid, is_monthly=True) for label, sid in FRED_SERIES["sov_10y"].items()}
    credit = {key: {"label": label, **fetch_fred_series(sid, is_monthly=False)} for key, (sid, label) in FRED_SERIES["credit"].items()}
    macro_series = {
        key: fetch_fred_series(sid, compute_yoy=(key in ("us_cpi", "us_core_cpi", "us_pce", "us_core_pce")), is_monthly=(key in ("us_cpi", "us_core_cpi", "us_pce", "us_core_pce", "us_unemp")))
        for key, (sid, _) in FRED_SERIES["macro_series"].items()
    }
    equities = fetch_yf_group(YF_TICKERS["equities"])
    commodities = fetch_yf_group(YF_TICKERS["commodities"])
    fx = fetch_yf_group(YF_TICKERS["fx"])
    news = fetch_news_feeds(now_utc)
    mcx_news = extract_mcx_from_news(news)
    ai_notes = synthesize_gemini_brief(ust, sov_10y, credit, equities, commodities, mcx_news, fx, news)

    payload = {
        "generated_at_utc": now_utc.isoformat(),
        "generated_at_ist": to_ist_str(now_utc, include_time=True),
        "ust_curve": ust,
        "sov_10y": sov_10y,
        "credit_oas": credit,
        "equities": equities,
        "commodities": commodities,
        "mcx_news": mcx_news,
        "fx": fx,
        "calendar": build_calendar_window(now_ist, now_utc, macro_series),
        "ai_notes": ai_notes,
        "news": news,
    }

    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)


if __name__ == "__main__":
    main()
