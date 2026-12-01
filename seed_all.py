import datetime
import email.utils
import html
import json
import os
import random
import re
import time
from urllib.parse import parse_qs, quote_plus, urlencode, urlparse, urlunparse
from zoneinfo import ZoneInfo

import feedparser
import requests
import yfinance as yf

IST = ZoneInfo("Asia/Kolkata")
START_TS = time.monotonic()
SCRIPT_BUDGET_SEC = 780.0  # 13 min safety buffer inside 15-min workflow

FRED_START_DATE = "2024-01-01"
YF_START_DATE = "2024-01-01"
LOOKBACK_DAYS_3M = 92

FRED_HISTORY_FILE = "Fred_history.json"
YF_HISTORY_FILE = "yf_history.json"
BQ_HISTORY_FILE = "bq_history.json"
NEWS_HISTORY_FILE = "news_history.json"

FRED_OBS_URL = "https://api.stlouisfed.org/fred/series/observations"
FRED_SLEEP_SEC = 0.35
YF_SLEEP_SEC = 0.25

RSS_SLEEP_RANGE = (1.5, 2.5)
MAX_ITEMS_PER_QUERY = 30

GEMINI_MODEL = "gemini-3.5-flash-lite"
GEMINI_URL = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
GEMINI_BATCH_SIZE = 10
GEMINI_BATCH_SLEEP_SEC = 4.0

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
        "us_ig_oas": "BAMLC0A0CM",
        "us_hy_oas": "BAMLH0A0HYM2",
        "euro_hy_oas": "BAMLHE00EHYIOAS",
        "euro_em_corp_oas": "BAMLEMEBCRPIEOAS",
        "em_corp_oas": "BAMLEMCBPIOAS",
    },
    "macro_series": {
        "us_cpi": "CPIAUCSL",
        "us_core_cpi": "CPILFESL",
        "us_pce": "PCEPI",
        "us_core_pce": "PCEPILFE",
        "us_unemp": "UNRATE",
        "us_claims": "ICSA",
        "us_gdp": "A191RL1Q225SBEA",
    },
}

YF_ASSETS = {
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
    ("US", '(US OR Fed OR FOMC OR Treasury) (bonds OR yields OR bank OR FDIC OR rating OR CPI OR PCE OR GDP OR stocks OR gold) when:92d'),
    ("GCC", '(GCC OR Saudi OR UAE OR Qatar OR Kuwait OR Oman OR Bahrain) (oil OR Brent OR OPEC OR sukuk OR bond OR rating OR PMI OR GDP OR CPI OR budget) when:92d'),
    ("INDIA", '(India OR RBI OR Rupee OR Nifty OR Sensex OR MCX) (repo OR "G-Sec" OR CPI OR GDP OR inflation OR gold OR silver OR bank) when:92d'),
    ("EUROPE", '(ECB OR BoE OR BoJ OR Eurozone OR UK OR Germany OR France OR Italy OR Japan) (Bund OR OAT OR BTP OR gilt OR JGB OR rate OR inflation OR rating) when:92d'),
    ("Rates", '("Treasury yield" OR "10-year yield" OR "2-year yield" OR "bond yields" OR FOMC OR RBI OR ECB OR BoE OR BoJ) ("rate cut" OR "rate hike" OR "yield curve" OR yields) when:92d'),
    ("Credit", '("credit spread" OR OAS OR CDS OR downgrade OR upgrade OR "sovereign rating" OR sukuk OR default OR restructuring OR "private credit") when:92d'),
]

EXCLUDE_TITLE_RE = re.compile(
    r"\b(horoscope|astrology|celebrity|bollywood|hollywood|cricket|ipl|football|soccer|"
    r"recipe|weight loss|lottery|coupon|promo code|best stocks to buy now|meme coin|airdrop)\b",
    re.I,
)

MACRO_FINANCE_RE = re.compile(
    r"\b(fed|fomc|powell|treasury|yield|yields|bond|bonds|spread|oas|cds|credit|rating|downgrade|upgrade|"
    r"moody|fitch|s&p|sukuk|sovereign|inflation|cpi|pce|gdp|pmi|unemployment|payrolls|jobs|rate|rates|"
    r"rbi|ecb|boe|boj|snb|boc|rba|opec|brent|wti|crude|oil|gold|silver|rupee|inr|usd|eur|gbp|jpy|"
    r"nifty|sensex|s&p 500|nasdaq|bank|banking|liquidity|repo|g-sec|bund|gilt|jgb|gcc|saudi|uae|qatar|kuwait|oman|bahrain)\b",
    re.I,
)

HTTP_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    "Accept": "application/rss+xml, application/xml, text/xml;q=0.9, application/json;q=0.8, */*;q=0.7",
    "Accept-Language": "en-US,en;q=0.9",
}


def sanitize_err(msg: str, api_key: str = "") -> str:
    txt = str(msg or "")
    if api_key:
        txt = txt.replace(api_key, "[redacted-key]")
    txt = re.sub(r"https?://\S+", "[redacted-url]", txt)
    txt = re.sub(r"(?:api_key|key)=[^&\s]+", "key=[redacted]", txt, flags=re.I)
    txt = re.sub(r"AIza[0-9A-Za-z\-_]{10,}", "[redacted-key]", txt)
    txt = re.sub(r"\b[a-z0-9]{32}\b", "[redacted-key]", txt)
    return txt[:240]


def time_left() -> float:
    return SCRIPT_BUDGET_SEC - (time.monotonic() - START_TS)


def save_json(path: str, payload: dict) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)


def clean_html_text(raw: str) -> str:
    if not raw:
        return ""
    txt = html.unescape(str(raw))
    txt = re.sub(r"<[^>]+>", " ", txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt


def normalize_link(url: str) -> str:
    u = (url or "").strip()
    if not u:
        return ""
    try:
        p = urlparse(u)
        qs = parse_qs(p.query)
        clean_qs = {k: v for k, v in qs.items() if not k.lower().startswith("utm_") and k.lower() not in ("oc", "ved", "usg")}
        return urlunparse((p.scheme, p.netloc.lower(), p.path.rstrip("/"), "", urlencode(clean_qs, doseq=True), ""))
    except Exception:
        return u


def title_tokens(title: str) -> set[str]:
    stop = {"the", "a", "an", "in", "on", "at", "to", "for", "of", "and", "or", "as", "by", "with", "from", "is", "are", "after", "amid", "over"}
    words = re.findall(r"[a-z0-9]{3,}", (title or "").lower())
    return {w for w in words if w not in stop}


def is_duplicate_title(title: str, seen_tokens: list[set[str]]) -> bool:
    toks = title_tokens(title)
    if len(toks) < 3:
        return False
    for prev in seen_tokens:
        if not prev:
            continue
        overlap = len(toks & prev) / max(1, min(len(toks), len(prev)))
        if overlap >= 0.68:
            return True
    return False


def parse_entry_dt(entry) -> datetime.datetime | None:
    for field in ("published_parsed", "updated_parsed"):
        parsed = getattr(entry, field, None)
        if parsed:
            try:
                return datetime.datetime(*parsed[:6], tzinfo=datetime.timezone.utc)
            except Exception:
                pass
    for field in ("published", "updated"):
        raw = getattr(entry, field, None)
        if raw:
            try:
                dt = email.utils.parsedate_to_datetime(raw)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=datetime.timezone.utc)
                return dt.astimezone(datetime.timezone.utc)
            except Exception:
                pass
    return None


def split_title_and_source(raw_title: str, entry) -> tuple[str, str]:
    t = clean_html_text(raw_title)
    src = ""
    if hasattr(entry, "source") and isinstance(entry.source, dict):
        src = clean_html_text(entry.source.get("title", ""))
    if not src and " - " in t:
        parts = t.rsplit(" - ", 1)
        if 2 <= len(parts[1]) <= 45:
            t, src = parts[0].strip(), parts[1].strip()
    return t, (src or "News")


def extract_real_snippet(title: str, source: str, entry) -> str:
    raw_desc = getattr(entry, "summary", "") or getattr(entry, "description", "")
    snip = clean_html_text(raw_desc)
    if not snip:
        return ""
    low_s = snip.lower()
    low_t = title.lower().strip()
    low_src = source.lower().strip()
    # Strip repeated title or publisher-only boilerplate
    if low_s == low_t or low_s == low_src:
        return ""
    if len(low_t) >= 25 and low_s.startswith(low_t[:30]):
        rem = snip[min(len(snip), len(title)):].lstrip(" -–—:|")
        if len(rem) < 20 or rem.lower() == low_src:
            return ""
        snip = rem.strip()
    return snip[:340]


def infer_region(hay: str, fallback: str) -> str:
    h = hay.lower()
    if any(k in h for k in ("saudi", "uae", "dubai", "abu dhabi", "qatar", "kuwait", "oman", "bahrain", "gcc", "aramco", "sukuk")):
        return "GCC"
    if any(k in h for k in ("india", "rbi", "rupee", "nifty", "sensex", "mumbai", "g-sec", "mcx")):
        return "INDIA"
    if any(k in h for k in ("ecb", "boe", "eurozone", "germany", "bund", "france", "italy", "btp", "uk", "gilt", "ftse", "dax")):
        return "EUROPE"
    if any(k in h for k in ("boj", "japan", "jgb", "yen", "china", "pboc", "asia")):
        return "ASIA"
    if any(k in h for k in ("fed", "fomc", "powell", "treasury", "wall street", "s&p 500", "nasdaq", "us ", "u.s.")):
        return "US"
    return fallback if fallback in ("US", "GCC", "INDIA", "EUROPE") else "GLOBAL"


def detect_topic(hay: str, fallback: str) -> str:
    h = hay.lower()
    if any(k in h for k in ("spread", "oas", "cds", "downgrade", "upgrade", "rating", "default", "restructuring", "sukuk", "high yield", "investment grade", "private credit")):
        return "Credit"
    if any(k in h for k in ("yield", "treasury", "fomc", "rate cut", "rate hike", "repo", "bund", "gilt", "jgb", "g-sec", "curve", "central bank", "rbi", "ecb", "boe", "boj")):
        return "Rates"
    if any(k in h for k in ("cpi", "pce", "inflation", "gdp", "pmi", "unemployment", "payrolls", "jobs", "budget", "fiscal")):
        return "Macro"
    if any(k in h for k in ("oil", "brent", "wti", "opec", "gold", "silver", "copper", "commodity")):
        return "Commodities"
    if any(k in h for k in ("rupee", "inr", "dollar", "dxy", "yen", "euro", "fx", "currency")):
        return "FX"
    return "Credit" if fallback == "Credit" else ("Rates" if fallback == "Rates" else "Macro")


def build_fresh_fred(now_utc: datetime.datetime, ist_str: str) -> dict:
    end_iso = now_utc.date().isoformat()
    api_key = os.environ.get("FRED_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("Missing FRED_API_KEY environment variable.")

    series_out = {}
    ok_count = 0
    errors = []

    # Sequential single-worker fetch from 2024-01-01
    for group_name, mapping in FRED_SERIES.items():
        if time_left() < 60:
            errors.append(f"FRED stopped at group {group_name} due to budget")
            break
        for label, sid in mapping.items():
            obs_map = {}
            try:
                resp = requests.get(
                    FRED_OBS_URL,
                    params={
                        "series_id": sid,
                        "api_key": api_key,
                        "file_type": "json",
                        "observation_start": FRED_START_DATE,
                        "observation_end": end_iso,
                    },
                    headers={"User-Agent": HTTP_HEADERS["User-Agent"], "Accept": "application/json"},
                    timeout=(5, 15),
                )
                resp.raise_for_status()
                for row in resp.json().get("observations") or []:
                    dt = str(row.get("date") or "").strip()
                    val = str(row.get("value") or "").strip()
                    if dt < FRED_START_DATE or val in (".", "", "NaN", "None"):
                        continue
                    try:
                        datetime.date.fromisoformat(dt)
                        obs_map[dt] = float(val)
                    except ValueError:
                        continue
                ok_count += 1
            except Exception as exc:
                errors.append(f"{sid}: {sanitize_err(exc, api_key=api_key)}")
            series_out[sid] = {
                "group": group_name,
                "label": label,
                "observations": dict(sorted(obs_map.items())),
            }
            time.sleep(FRED_SLEEP_SEC)

    store = {
        "meta": {
            "source": "fred",
            "mode": "fresh_reset",
            "start_date": FRED_START_DATE,
            "end_date": end_iso,
            "created_at_ist": ist_str,
            "last_updated_ist": ist_str,
            "series_ok": ok_count,
            "errors_count": len(errors),
            "errors": errors,
        },
        "series": series_out,
    }
    save_json(FRED_HISTORY_FILE, store)
    print(f"[FRED] {ok_count}/31 series fetched from {FRED_START_DATE} ({len(errors)} errors)", flush=True)
    return store


def build_fresh_yf(now_utc: datetime.datetime, ist_str: str) -> dict:
    end_iso = (now_utc.date() + datetime.timedelta(days=1)).isoformat()
    tickers_out = {}
    ok_count = 0
    errors = []

    # Sequential single-ticker downloads with threads=False to avoid rate-limit bursts
    for cat, items in YF_ASSETS.items():
        for sym, name, detail in items:
            if time_left() < 45:
                errors.append(f"YF stopped at {sym} due to budget")
                break
            p_map = {}
            try:
                df = yf.download(
                    sym,
                    start=YF_START_DATE,
                    end=end_iso,
                    interval="1d",
                    auto_adjust=True,
                    progress=False,
                    threads=False,
                )
                if df is not None and not df.empty and "Close" in df:
                    close_s = df["Close"].squeeze()
                    for dt_idx, val in close_s.items():
                        d_str = dt_idx.strftime("%Y-%m-%d") if hasattr(dt_idx, "strftime") else str(dt_idx)[:10]
                        if d_str >= YF_START_DATE and val is not None and str(val) not in ("nan", "NaN"):
                            p_map[d_str] = float(val)
                ok_count += 1
            except Exception as exc:
                errors.append(f"{sym}: {sanitize_err(exc)}")
            tickers_out[sym] = {
                "name": name,
                "category": cat,
                "detail": detail,
                "prices": dict(sorted(p_map.items())),
            }
            time.sleep(YF_SLEEP_SEC)

    store = {
        "meta": {
            "source": "yahoo_finance",
            "mode": "fresh_reset",
            "start_date": YF_START_DATE,
            "created_at_ist": ist_str,
            "last_updated_ist": ist_str,
            "tickers_ok": ok_count,
            "errors_count": len(errors),
            "errors": errors,
        },
        "tickers": tickers_out,
    }
    save_json(YF_HISTORY_FILE, store)
    print(f"[YF] {ok_count} tickers fetched from {YF_START_DATE} ({len(errors)} errors)", flush=True)
    return store


def build_fresh_bq(now_utc: datetime.datetime, ist_str: str) -> dict:
    # Seed last 92 days window metadata & clean calendar store ready for Biquote ingestion
    start_ist_date = (now_utc.astimezone(IST).date() - datetime.timedelta(days=LOOKBACK_DAYS_3M)).isoformat()
    end_ist_date = now_utc.astimezone(IST).date().isoformat()
    store = {
        "meta": {
            "source": "biquote",
            "mode": "fresh_reset",
            "retention_days": LOOKBACK_DAYS_3M,
            "window_start_ist": start_ist_date,
            "window_end_ist": end_ist_date,
            "created_at_ist": ist_str,
            "last_updated_ist": ist_str,
        },
        "events": {},
    }
    save_json(BQ_HISTORY_FILE, store)
    print(f"[BQ] Initialized fresh 3M ({LOOKBACK_DAYS_3M}d) store: {start_ist_date} to {end_ist_date}", flush=True)
    return store


def fetch_rss_query_3m(bucket: str, query: str, cutoff_utc: datetime.datetime, now_utc: datetime.datetime) -> list[dict]:
    rss_url = f"https://news.google.com/rss/search?q={quote_plus(query)}&hl=en-US&gl=US&ceid=US:en"
    resp = None
    for attempt in range(2):
        resp = requests.get(rss_url, headers=HTTP_HEADERS, timeout=(6, 15))
        if resp.status_code == 429 and attempt == 0:
            time.sleep(5.5)
            continue
        resp.raise_for_status()
        break

    feed = feedparser.parse(resp.text)
    entries = getattr(feed, "entries", []) or []
    filtered = []

    for entry in entries:
        dt = parse_entry_dt(entry)
        if not dt or dt < cutoff_utc or dt > (now_utc + datetime.timedelta(hours=2)):
            continue
        title, source = split_title_and_source(getattr(entry, "title", ""), entry)
        if len(title) < 18 or EXCLUDE_TITLE_RE.search(title):
            continue

        snippet = extract_real_snippet(title, source, entry)
        hay = f"{title} {snippet}"
        matches = len(MACRO_FINANCE_RE.findall(hay))
        if matches == 0:
            continue

        link = normalize_link(getattr(entry, "link", ""))
        clean_title = re.sub(r"\s+", " ", title.lower().strip())
        uid = link or f"{clean_title}|{int(dt.timestamp())}"
        filtered.append({
            "score": matches,
            "id": uid,
            "bucket": bucket,
            "region": infer_region(hay, bucket),
            "topic": detect_topic(hay, bucket),
            "title": title,
            "snippet": snippet,
            "summary": "",
            "summarized": False,
            "source": source,
            "published_ist": dt.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST"),
            "ts_epoch": int(dt.timestamp()),
            "link": link,
        })

    # Conditional snippet rule: if any items in this feed have a snippet, limit to only those with a snippet;
    # otherwise ignore the snippet part and keep all filtered items.
    with_snippet = [c for c in filtered if bool(c.get("snippet"))]
    chosen = with_snippet if with_snippet else filtered
    chosen.sort(key=lambda x: (-x["score"], -x["ts_epoch"]))
    return chosen[:MAX_ITEMS_PER_QUERY]


def gemini_summarize_batch(batch: list[dict], api_key: str) -> tuple[dict[int, dict], str | None]:
    payload_items = [
        {
            "idx": i,
            "region_hint": item["region"],
            "topic_hint": item["topic"],
            "source": item["source"],
            "published_ist": item["published_ist"],
            "title": item["title"],
            "snippet": item["snippet"],
        }
        for i, item in enumerate(batch)
    ]

    prompt = (
        "You are an institutional fixed-income, sovereign credit, and macro research analyst.\n"
        "Evaluate each item and return ONLY a valid JSON array (no markdown fences).\n"
        "Rules per object:\n"
        "- idx: exact integer index from input\n"
        "- keep: boolean. Set true ONLY for central banks, rates/yields, sovereign/corporate credit, OAS/spreads, "
        "sukuk, credit ratings, macro prints (CPI/PCE/GDP/jobs/PMI), FX, oil/bullion/commodities, or systemic bank/market risk. "
        "Set false for retail stock picks, celebrity/sports/lifestyle, local politics, or duplicate coverage.\n"
        "- region: one of [\"US\", \"GCC\", \"INDIA\", \"EUROPE\", \"ASIA\", \"GLOBAL\"]\n"
        "- topic: one of [\"Rates\", \"Credit\", \"Macro\", \"Commodities\", \"Equities\", \"FX\"]\n"
        "- summary: if keep is true, write EXACTLY 2 crisp, high-signal sentences grounded strictly in the provided "
        "title, source, and snippet (when snippet is empty, rely only on the title/source/context without inventing numbers). "
        "Sentence 1: state the exact event or release and source/context. "
        "Sentence 2: explain the concrete transmission to yields, curve, credit spreads, sukuk/sovereign risk, FX, or commodities. "
        "If keep is false, set summary to \"\".\n\n"
        f"Items:\n{json.dumps(payload_items, ensure_ascii=False)}"
    )

    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.1,
            "maxOutputTokens": 2400,
            "responseMimeType": "application/json",
        },
    }

    try:
        resp = requests.post(
            GEMINI_URL,
            headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
            json=body,
            timeout=(6, 25),
        )
        resp.raise_for_status()
        data = resp.json()
        text = (
            data.get("candidates", [{}])[0]
            .get("content", {})
            .get("parts", [{}])[0]
            .get("text", "")
            .strip()
        )
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text).strip()
        parsed = json.loads(text)
        if not isinstance(parsed, list):
            return {}, "Gemini returned non-list JSON"
        return {row["idx"]: row for row in parsed if isinstance(row, dict) and isinstance(row.get("idx"), int)}, None
    except Exception as exc:
        return {}, sanitize_err(exc, api_key=api_key)


def build_fresh_news(now_utc: datetime.datetime, ist_str: str) -> dict:
    cutoff_utc = now_utc - datetime.timedelta(days=LOOKBACK_DAYS_3M)
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    errors = []

    seen_ids: set[str] = set()
    seen_links: set[str] = set()
    seen_tokens: list[set[str]] = []
    candidates: list[dict] = []

    # Sequential single-worker RSS fetch for last 92 days
    for q_idx, (bucket, query) in enumerate(NEWS_QUERIES):
        if time_left() < 90:
            errors.append(f"RSS stopped at {bucket} due to budget")
            break
        if q_idx > 0:
            time.sleep(random.uniform(*RSS_SLEEP_RANGE))
        try:
            q_items = fetch_rss_query_3m(bucket, query, cutoff_utc, now_utc)
            for item in q_items:
                if item["id"] in seen_ids or (item["link"] and item["link"] in seen_links):
                    continue
                if is_duplicate_title(item["title"], seen_tokens):
                    continue
                seen_ids.add(item["id"])
                if item["link"]:
                    seen_links.add(item["link"])
                seen_tokens.append(title_tokens(item["title"]))
                item.pop("score", None)
                candidates.append(item)
        except Exception as exc:
            errors.append(f"RSS {bucket}: {sanitize_err(exc)}")
            if "429" in str(exc):
                time.sleep(5.0)

    kept_items: list[dict] = []
    dropped_cnt = 0

    if not gemini_key:
        raise RuntimeError("Missing GEMINI_API_KEY environment variable.")

    for b_start in range(0, len(candidates), GEMINI_BATCH_SIZE):
        if time_left() < 30:
            errors.append("Gemini summarization paused near budget limit")
            break
        if b_start > 0:
            time.sleep(GEMINI_BATCH_SLEEP_SEC)
        batch = candidates[b_start : b_start + GEMINI_BATCH_SIZE]
        decisions, err = gemini_summarize_batch(batch, gemini_key)
        if err:
            errors.append(f"Gemini batch {b_start // GEMINI_BATCH_SIZE + 1}: {err}")
            continue

        for idx, item in enumerate(batch):
            dec = decisions.get(idx)
            if not dec:
                continue
            if dec.get("keep") is False:
                dropped_cnt += 1
                continue
            reg = str(dec.get("region") or "").upper()
            top = str(dec.get("topic") or "").title()
            if reg in ("US", "GCC", "INDIA", "EUROPE", "ASIA", "GLOBAL"):
                item["region"] = reg
            if top in ("Rates", "Credit", "Macro", "Commodities", "Equities", "Fx"):
                item["topic"] = "FX" if top == "Fx" else top
            summ = clean_html_text(dec.get("summary", ""))
            if summ:
                item["summary"] = summ
                item["summarized"] = True
                kept_items.append(item)

    kept_items.sort(key=lambda x: -int(x.get("ts_epoch") or 0))
    store = {
        "meta": {
            "source": "news",
            "mode": "fresh_reset",
            "retention_days": LOOKBACK_DAYS_3M,
            "gemini_model": GEMINI_MODEL,
            "created_at_ist": ist_str,
            "last_updated_ist": ist_str,
            "candidates_evaluated": len(candidates),
            "kept_count": len(kept_items),
            "dropped_count": dropped_cnt,
            "errors_count": len(errors),
            "errors": errors,
        },
        "items": kept_items,
    }
    save_json(NEWS_HISTORY_FILE, store)
    print(f"[NEWS] {len(kept_items)} kept, {dropped_cnt} dropped ({len(errors)} errors)", flush=True)
    return store


def main() -> None:
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    ist_str = now_utc.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST")

    build_fresh_fred(now_utc, ist_str)
    build_fresh_yf(now_utc, ist_str)
    build_fresh_bq(now_utc, ist_str)
    build_fresh_news(now_utc, ist_str)

    print(f"Fresh reset complete in {round(time.monotonic() - START_TS, 1)}s.", flush=True)


if __name__ == "__main__":
    main()
