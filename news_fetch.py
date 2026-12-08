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

IST = ZoneInfo("Asia/Kolkata")
START_TS = time.monotonic()
SCRIPT_BUDGET_SEC = 210.0

NEWS_HISTORY_FILE = "news_history.json"

WINDOW_RETENTION_DAYS = 60
DEDUP_LOOKBACK_DAYS = 7
NEWS_LOOKBACK_DAYS = 3
SEED_LOOKBACK_DAYS = 7
MAX_ITEMS_PER_QUERY = 25
RSS_SLEEP_RANGE = (1.3, 2.3)

GEMINI_MODEL = "gemini-3.5-flash-lite"
GEMINI_URL = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
GEMINI_BATCH_SIZE = 15
GEMINI_MAX_BATCHES_PER_RUN = 12
GEMINI_MAX_BATCHES_SEED = 14
GEMINI_BATCH_SLEEP_SEC = 3.5

TAKEAWAY_THEMES = [
    "Market Consolidation",
    "UST",
    "UST Expectations",
    "Spreads",
    "Equity",
    "Commodities",
    "Currencies",
    "Policy Rates",
]

NEWS_REGIONS = ["N.AM", "MENA", "EURO", "APAC", "L.AM", "OTH"]
NEWS_TOPICS = ["MACRO", "FICC", "RATC", "EQTY", "OTLK", "OTH"]

NEWS_QUERIES = [
    ("N.AM", "FICC", '(Treasury OR Fed OR FOMC) (yields OR curve OR auction OR "rate cut" OR "rate hike" OR FedWatch) when:3d'),
    ("N.AM", "MACRO", '(US OR "U.S.") (CPI OR PCE OR payrolls OR GDP OR PMI OR ISM OR jobless OR JOLTS) when:3d'),
    ("N.AM", "FICC", '("investment grade" OR "high yield" OR "private credit" OR "credit spreads" OR sukuk OR bond OR default) (US OR bank OR corporate) when:3d'),
    ("EURO", "FICC", '(ECB OR BoE OR SNB OR Eurozone OR gilt OR Bund OR BTP OR OAT) (yields OR rate OR inflation OR spreads OR euro OR pound) when:3d'),
    ("APAC", "FICC", '(RBI OR "G-Sec" OR "10-year bond" OR rupee OR repo OR "bond yield" OR MCX) India when:3d'),
    ("APAC", "FICC", '(BoJ OR JGB OR PBoC OR yuan OR yen OR KOSPI OR Nikkei OR India) (yields OR rate OR inflation OR bond OR stocks) when:3d'),
    ("MENA", "FICC", '(Saudi OR UAE OR Qatar OR Kuwait OR Oman OR Bahrain OR GCC) (sukuk OR "bond sale" OR "debt issuance" OR spreads OR yields) when:3d'),
    ("L.AM", "MACRO", '(Brazil OR Mexico OR Chile OR Colombia OR Argentina OR Banxico OR BCB) (rate OR inflation OR bond OR real OR peso) when:3d'),
    ("OTH", "FICC", '(Brent OR WTI OR OPEC OR gold OR silver OR copper OR XAU OR XAG OR MCX) (price OR rally OR slump OR output OR Hormuz) when:3d'),
    ("OTH", "RATC", '("credit rating" OR "sovereign rating" OR "Moody\'s" OR Fitch OR "S&P Global Ratings" OR DBRS) (downgrade OR upgrade OR outlook OR affirmed OR watchlist OR research OR commentary) when:3d'),
    ("OTH", "EQTY", '(stocks OR equities OR "S&P 500" OR Nasdaq OR Nifty OR Sensex OR KOSPI) (selloff OR rally OR record OR earnings) when:3d'),
    ("OTH", "OTLK", '("global outlook" OR "macro outlook" OR "fixed income outlook" OR "credit outlook" OR "rate outlook" OR "2027 outlook" OR "research report") (bonds OR yields OR economy OR Fed OR RBI) when:3d'),
]

SOURCE_TIERS = [
    (1, [
        "reuters", "bloomberg", "financial times", "ft.com", "wall street journal", "wsj", "cnbc",
        "federal reserve", "european central bank", "reserve bank of india", "bank of england",
        "bank of japan", "u.s. treasury", "moody", "fitch", "s&p global", "dbrs",
        "associated press", "marketwatch", "barron", "economist",
    ]),
    (2, [
        "economic times", "business standard", "mint", "livemint", "moneycontrol", "hindu businessline",
        "financial express", "ndtv profit", "arab news", "zawya", "the national", "gulf news",
        "argaam", "al arabiya", "asharq", "nikkei", "south china morning post", "scmp",
        "the guardian", "investing.com", "fxstreet", "yahoo finance", "forbes", "axios",
        "politico", "fortune", "morningstar", "kitco", "oilprice", "mining.com",
        "business insider", "the hindu", "korea times", "channel newsasia",
    ]),
]

SOURCE_BLOCK = [
    "tmgm", "pocketoption", "exness", "fxpro", "iforex", "xm.com", "stockhouse",
    "benzinga", "motley fool", "seeking alpha", "zerohedge", "tipranks", "marketbeat",
    "stocktwits", "pinterest", "youtube", "reddit", "medium.com",
]

EXCLUDE_TITLE_RE = re.compile(
    r"\b(horoscope|astrology|celebrity|bollywood|hollywood|cricket|ipl|football|soccer|"
    r"recipe|weight loss|lottery|coupon code|promo code|best stocks to buy|meme coin|airdrop|"
    r"penny stocks?|price prediction|technical analysis|elliott wave|top gainers|top losers|"
    r"gold medal|gold coast)\b",
    re.I,
)

MACRO_FINANCE_RE = re.compile(
    r"\b(fed|fomc|powell|treasur(?:y|ies)|yields?|bonds?|spreads?|oas|cds|credit|ratings?|"
    r"downgrades?|upgrades?|moody'?s|fitch|s&p|dbrs|sukuk|sovereign|inflation|cpi|pce|gdp|pmi|"
    r"ism|unemployment|payrolls?|rates?|rbi|ecb|boe|boj|snb|boc|rba|rbnz|riksbank|opec\+?|"
    r"brent|wti|crude|oil|gold|silver|copper|xau|xag|mcx|rupee|inr|dollar|euro|yen|nifty|sensex|"
    r"kospi|s&p 500|nasdaq|stocks|equities|banks?|liquidity|repo|g-sec|bund|gilts?|jgbs?|"
    r"default|issuance|private credit|fedwatch)\b",
    re.I,
)

ALLOWED_RATING_AGENCY_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:S&P Global Ratings|S&P Ratings|S&P|Moody'?s(?! Analytics)|Fitch(?: Ratings)?|DBRS(?: Morningstar)?)(?![A-Za-z0-9])",
    re.I,
)
RATING_ACTION_WORDS_RE = re.compile(
    r"\b(?:downgrad\w*|upgrad\w*|affirm\w*|rating(?:s| action| watch| report)?|"
    r"outlook\s+(?:to\s+)?(?:negative|positive|stable)|(?:negative|positive|stable)\s+outlook|"
    r"credit\s+(?:watch|research|opinion|profile|metrics)|sector\s+outlook|commentary|"
    r"special\s+report|sovereign|issuer|junk|investment[- ]grade|sukuk|bonds?|issuance|default)\b",
    re.I,
)
ANALYST_NOISE_RE = re.compile(
    r"\b(?:price targets?|buy rating|sell rating|hold rating|overweight|underweight|outperform|stock upgrade|stock downgrade)\b",
    re.I,
)
OUTLOOK_REPORT_RE = re.compile(
    r"\b(?:global|macro|fixed[- ]income|credit|rate|market|economic|annual|mid-year)\s+outlook|"
    r"20\d\d\s+outlook|research\s+(?:report|note)|house\s+view|strategists\s+(?:see|expect|forecast)\b",
    re.I,
)

UST_RE = re.compile(r"\b(?:treasur(?:y|ies)|ust|10-year|2-year|30-year|yields?|curve|auction)\b", re.I)
UST_EXP_RE = re.compile(r"\b(?:fed|fomc|powell|warsh|fedwatch|rate hike|rate cut|policy path|payrolls?|nfp|jobless|unemployment|cpi|pce|inflation)\b", re.I)
SPREADS_RE = re.compile(r"\b(?:spreads?|oas|cds|credit|rating|downgrad\w*|upgrad\w*|outlook|default|sukuk|bond issuance|private credit|investment[- ]grade|high yield)\b", re.I)
EQUITY_RE = re.compile(r"\b(?:stocks?|equities|s&p 500|nasdaq|dow|nifty|sensex|kospi|nikkei|ftse|dax|etfs?|selloff|rally|earnings)\b", re.I)
COMMODITIES_RE = re.compile(r"\b(?:brent|wti|crude|oil|opec\+?|gold|xau|silver|xag|copper|mcx|bullion|commodity|commodities)\b", re.I)
CURRENCIES_RE = re.compile(r"\b(?:dollar|usd|euro|eur|yen|jpy|pound|gbp|rupee|inr|peso|mxn|krona|sek|cad|fx|currency|currencies|exchange rate)\b", re.I)
NON_US_POLICY_RE = re.compile(r"\b(?:rbi|ecb|boe|boj|snb|boc|rba|rbnz|riksbank|norges|banxico|bcb|pboc|repo rate|policy rate|mpc)\b", re.I)

BANK_KEYS = {
    "ECB": re.compile(r"\b(?:ECB|Lagarde)\b", re.I),
    "BoE": re.compile(r"\b(?:Bank of England|BoE)\b", re.I),
    "BoJ": re.compile(r"\b(?:Bank of Japan|BoJ|Ueda)\b", re.I),
    "SNB": re.compile(r"\b(?:SNB|Swiss National Bank)\b", re.I),
    "BoC": re.compile(r"\b(?:Bank of Canada|BoC|Macklem)\b", re.I),
    "RBA": re.compile(r"\b(?:RBA|Reserve Bank of Australia)\b", re.I),
    "RBNZ": re.compile(r"\bRBNZ\b", re.I),
    "Riksbank": re.compile(r"\bRiksbank\b", re.I),
    "Norges": re.compile(r"\bNorges Bank\b", re.I),
    "RBI": re.compile(r"\b(?:RBI|Reserve Bank of India)\b", re.I),
}

COMMODITY_KEYS = {
    "Oil": re.compile(r"\b(?:Brent|WTI|crude|oil prices?|OPEC\+?)\b", re.I),
    "Gold": re.compile(r"\b(?:gold|XAU|bullion)\b", re.I),
    "Silver": re.compile(r"\b(?:silver|XAG)\b", re.I),
    "Copper": re.compile(r"\bcopper\b", re.I),
    "Nat Gas": re.compile(r"\bnatural gas\b", re.I),
}

HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "application/rss+xml, application/xml, text/xml;q=0.9, application/json;q=0.8, */*;q=0.7",
    "Accept-Language": "en-US,en;q=0.9",
}


def sanitize_err(msg: str, api_key: str = "") -> str:
    txt = str(msg or "")
    if api_key:
        txt = txt.replace(api_key, "[redacted]")
    txt = re.sub(r"https?://\S+", "[redacted-url]", txt)
    txt = re.sub(r"(?:api_key|key)=[^&\s]+", "key=[redacted]", txt, flags=re.I)
    txt = re.sub(r"AIza[0-9A-Za-z\-_]{10,}", "[redacted]", txt)
    return txt[:240]


def time_left() -> float:
    return SCRIPT_BUDGET_SEC - (time.monotonic() - START_TS)


def load_json_dict(path: str, fallback: dict) -> dict:
    if not os.path.exists(path):
        return json.loads(json.dumps(fallback))
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else json.loads(json.dumps(fallback))
    except Exception:
        return json.loads(json.dumps(fallback))


def save_json_dict(path: str, payload: dict) -> None:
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
    stop = {
        "the", "a", "an", "in", "on", "at", "to", "for", "of", "and", "or", "as",
        "by", "with", "from", "is", "are", "after", "amid", "over", "says", "report",
        "news", "today", "update", "updates", "market", "markets",
    }
    words = re.findall(r"[a-z0-9]{3,}", (title or "").lower())
    return {w for w in words if w not in stop}


def token_similarity(toks_a: set[str], toks_b: set[str]) -> float:
    if not toks_a or not toks_b:
        return 0.0
    return len(toks_a & toks_b) / max(1, min(len(toks_a), len(toks_b)))


def source_tier(name: str | None) -> int:
    n = (name or "").lower()
    for tier, names in SOURCE_TIERS:
        if any(s in n for s in names):
            return tier
    return 3


def is_blocked_source(source: str, link: str) -> bool:
    hay = f"{source or ''} {link or ''}".lower()
    return any(b in hay for b in SOURCE_BLOCK)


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
    if low_s == low_t or low_s == low_src:
        return ""
    if len(low_t) >= 25 and low_s.startswith(low_t[:30]):
        rem = snip[min(len(snip), len(title)):].lstrip(" -–—:|")
        if len(rem) < 20 or rem.lower() == low_src:
            return ""
        snip = rem.strip()
    return snip[:340]


def is_strict_rating_story(title: str, snippet: str) -> bool:
    if ANALYST_NOISE_RE.search(title):
        return False
    combined = f"{title} {snippet}"
    return bool(ALLOWED_RATING_AGENCY_RE.search(combined) and RATING_ACTION_WORDS_RE.search(combined))


def infer_region(hay: str, fallback: str) -> str:
    h = hay.lower()
    if re.search(r"\b(saudi|aramco|uae|dubai|abu dhabi|qatar|kuwait|oman|bahrain|gcc|tadawul)\b", h):
        return "MENA"
    if re.search(r"\b(india|indian|rbi|rupee|nifty|sensex|mumbai|g-sec|mcx|indonesia|jakarta|boj|japan|jgb|yen|china|pboc|yuan|korea|kospi|hang seng|taiwan|asia)\b", h):
        return "APAC"
    if re.search(r"\b(ecb|lagarde|boe|bank of england|eurozone|euro area|germany|german|bund|france|french|oat|italy|italian|btp|spain|uk|u\.k\.|britain|gilt|ftse|dax|snb|swiss|poland)\b", h):
        return "EURO"
    if re.search(r"\b(brazil|bovespa|mexico|banxico|argentina|chile|colombia|peru|latin america|latam)\b", h):
        return "L.AM"
    if re.search(r"\b(fed|fomc|powell|warsh|treasury|wall street|s&p 500|nasdaq|dow jones|u\.s\.|united states|canada|boc)\b", h):
        return "N.AM"
    return fallback if fallback in NEWS_REGIONS else "OTH"


def detect_topic(title: str, snippet: str, fallback: str) -> str:
    if is_strict_rating_story(title, snippet):
        return "RATC"
    if OUTLOOK_REPORT_RE.search(title):
        return "OTLK"
    hay = f"{title} {snippet}".lower()
    if re.search(r"\b(yield|treasury|fomc|fedwatch|rate cut|rate hike|repo|bund|gilt|jgb|g-sec|curve|central bank|spread|oas|cds|default|restructuring|sukuk|high yield|investment[- ]grade|private credit|issuance|bond|fixed income|currency|dollar|dxy|yen|rupee|euro|sterling|fx|oil|brent|wti|opec|gold|silver|copper|xau|xag|mcx|bullion)\b", hay):
        return "FICC"
    if re.search(r"\b(stocks|equities|nifty|sensex|nasdaq|s&p 500|kospi|nikkei|ftse|dax|shares|index)\b", hay):
        return "EQTY"
    if re.search(r"\b(cpi|pce|inflation|gdp|pmi|ism|unemployment|payrolls|jobs|budget|fiscal)\b", hay):
        return "MACRO"
    return fallback if fallback in NEWS_TOPICS else "OTH"


def fetch_rss_3d(
    region_hint: str,
    topic_hint: str,
    query: str,
    cutoff_utc: datetime.datetime,
    now_utc: datetime.datetime,
) -> tuple[int, list[dict]]:
    rss_url = f"https://news.google.com/rss/search?q={quote_plus(query)}&hl=en-US&gl=US&ceid=US:en"
    resp = None
    for attempt in range(2):
        resp = requests.get(rss_url, headers=HTTP_HEADERS, timeout=(6, 15))
        if resp.status_code == 429 and attempt == 0:
            time.sleep(5.0)
            continue
        resp.raise_for_status()
        break

    feed = feedparser.parse(resp.text)
    entries = getattr(feed, "entries", []) or []
    candidates = []

    for entry in entries:
        dt = parse_entry_dt(entry)
        if not dt or dt < cutoff_utc or dt > (now_utc + datetime.timedelta(hours=2)):
            continue
        title, source = split_title_and_source(getattr(entry, "title", ""), entry)
        if len(title) < 18 or EXCLUDE_TITLE_RE.search(title):
            continue

        link = normalize_link(getattr(entry, "link", ""))
        if is_blocked_source(source, link):
            continue

        snippet = extract_real_snippet(title, source, entry)
        hay = f"{title} {snippet}"
        matches = len(MACRO_FINANCE_RE.findall(hay))
        if matches == 0:
            continue

        clean_title = re.sub(r"\s+", " ", title.lower().strip())
        uid = link or f"{clean_title}|{int(dt.timestamp())}"
        top = detect_topic(title, snippet, topic_hint)
        reg = infer_region(hay, region_hint)
        bank = next((k for k, rx in BANK_KEYS.items() if rx.search(hay)), None)
        cmdty = next((k for k, rx in COMMODITY_KEYS.items() if rx.search(title)), None)
        tier_bonus = 4 - source_tier(source)

        candidates.append({
            "score": matches + tier_bonus,
            "id": uid,
            "region": reg,
            "topic": top,
            "bank": bank,
            "commodity": cmdty,
            "title": title,
            "snippet": snippet,
            "summary": "",
            "summarized": False,
            "source": source,
            "published_ist": dt.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST"),
            "ts_epoch": int(dt.timestamp()),
            "link": link,
            "related_sources": [],
        })

    with_snip = [c for c in candidates if bool(c.get("snippet"))]
    chosen = with_snip if with_snip else candidates
    chosen.sort(key=lambda x: (-x["score"], -x["ts_epoch"]))
    return len(entries), chosen


def _post_gemini_with_retry(body: dict, api_key: str, max_tokens: int) -> tuple[dict | None, str | None]:
    payload = {**body, "generationConfig": {**(body.get("generationConfig") or {}), "maxOutputTokens": max_tokens}}
    attempts = 3
    for attempt in range(attempts):
        try:
            resp = requests.post(
                GEMINI_URL,
                headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
                json=payload,
                timeout=(6, 25),
            )
            if resp.status_code in (429, 503, 502, 504) and attempt < attempts - 1:
                time.sleep(min(12.0, (2.0 ** attempt) + random.uniform(0.3, 1.2)))
                continue
            resp.raise_for_status()
            return resp.json(), None
        except Exception as exc:
            if attempt < attempts - 1 and time_left() >= 20:
                time.sleep(min(12.0, (2.0 ** attempt) + random.uniform(0.3, 1.2)))
                continue
            return None, sanitize_err(exc, api_key=api_key)
    return None, "Gemini retry exhausted"


def gemini_filter_and_summarize(batch: list[dict], api_key: str) -> tuple[dict[int, dict], str | None]:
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
        "You are an institutional fixed-income, sovereign credit, and macro research editor.\n"
        "Note on FX/Commodity tickers: XAU/USD is Gold and XAG/USD is Silver.\n"
        "Review the items below and return ONLY valid JSON (no markdown fences) as a JSON array.\n"
        "For each item:\n"
        "- idx: exact integer index from input\n"
        "- keep: boolean (true ONLY if relevant to central banks, sovereign/corporate bonds, yields, credit spreads, ratings, sukuk, macro prints, FX, commodities, equities, or outlook/research reports; false for retail stock picks or fluff)\n"
        "- region: one of [\"N.AM\", \"MENA\", \"EURO\", \"APAC\", \"L.AM\", \"OTH\"]\n"
        "- topic: strictly classify using this priority order into one of [\"OTLK\", \"RATC\", \"FICC\", \"EQTY\", \"MACRO\", \"OTH\"]\n"
        "  1. OTLK = Global/macro/fixed-income/credit outlook articles, 2026/2027 house views, and broader research reports not focused on S&P/Moody's/Fitch/DBRS credit ratings or credit research\n"
        "  2. RATC = Credit ratings, rating actions, and credit research/sector commentary involving S&P, Moody's, Fitch, or DBRS\n"
        "  3. FICC = Fixed Income, Treasury/sovereign yields, central bank rate expectations/decisions, credit spreads/bank credit/sukuk, FX, and Commodities\n"
        "  4. EQTY = Equity indices and stock market moves\n"
        "  5. MACRO = Core economic data prints only (CPI, PCE, GDP, payrolls/jobs, unemployment, PMI, fiscal budgets)\n"
        "  6. OTH = Market-relevant geopolitics, sanctions, defense/trade policy\n"
        "- importance: integer 1 to 3\n"
        "- summary: if keep is true, write 2 crisp sentences grounded strictly in the provided title, source, and snippet (when snippet is empty, rely ONLY on the title/source without inventing numbers). If keep is false, return \"\".\n\n"
        f"Items:\n{json.dumps(payload_items, ensure_ascii=False)}"
    )

    body = {"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"temperature": 0.1, "responseMimeType": "application/json"}}
    data, err = _post_gemini_with_retry(body, api_key, max_tokens=2400)
    if err or not data:
        return {}, err or "Empty Gemini response"

    try:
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


def _collate_related_source(primary_item: dict, secondary_item: dict) -> None:
    rel = primary_item.setdefault("related_sources", [])
    s_name = (secondary_item.get("source") or "News").strip()
    s_link = (secondary_item.get("link") or "").strip()
    if not any(r.get("source") == s_name and r.get("link") == s_link for r in rel):
        rel.append({"source": s_name, "link": s_link})
        primary_item["related_sources"] = rel[:5]
    if not primary_item.get("summary") and secondary_item.get("summary"):
        primary_item["summary"] = secondary_item["summary"]


def resolve_last_working_day_ist(now_utc: datetime.datetime) -> datetime.date:
    d_ist = now_utc.astimezone(IST).date()
    while d_ist.weekday() >= 5:
        d_ist -= datetime.timedelta(days=1)
    return d_ist


def _filter_1d_working_items(items: list[dict], target_date_ist: datetime.date) -> list[dict]:
    day_items = []
    for it in items:
        if not isinstance(it, dict):
            continue
        ts = int(it.get("ts_epoch") or 0)
        if ts <= 0:
            continue
        dt_ist = datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc).astimezone(IST).date()
        if dt_ist == target_date_ist:
            day_items.append(it)
    day_items.sort(key=lambda x: (-int(x.get("importance") or 2), -int(x.get("ts_epoch") or 0)))
    return day_items


def _match_theme_items(day_items: list[dict], theme: str) -> list[dict]:
    if theme == "Market Consolidation":
        return day_items[:8]
    matched = []
    for it in day_items:
        title = str(it.get("title") or "")
        summ = str(it.get("summary") or it.get("snippet") or "")
        hay = f"{title} {summ}"
        reg = str(it.get("region") or "").upper()
        top = str(it.get("topic") or "").upper()
        bank = it.get("bank")
        cmdty = it.get("commodity")

        hit = False
        if theme == "UST":
            hit = (reg == "N.AM" and bool(UST_RE.search(hay))) or bool(
                re.search(r"\b(?:u\.s\. treasury|us treasury|10-year treasury|2-year treasury|treasury yields?)\b", hay, re.I)
            )
        elif theme == "UST Expectations":
            hit = (reg == "N.AM" and bool(UST_EXP_RE.search(hay)) and not bool(NON_US_POLICY_RE.search(title)))
        elif theme == "Spreads":
            hit = top == "RATC" or bool(SPREADS_RE.search(hay))
        elif theme == "Equity":
            hit = top == "EQTY" or bool(EQUITY_RE.search(hay))
        elif theme == "Commodities":
            hit = bool(cmdty) or bool(COMMODITIES_RE.search(hay))
        elif theme == "Currencies":
            hit = bool(CURRENCIES_RE.search(hay))
        elif theme == "Policy Rates":
            hit = bool(bank) or bool(NON_US_POLICY_RE.search(hay))

        if hit:
            matched.append(it)
    return matched[:5]


def _concise_fallback_text(matched: list[dict], theme: str, window_label: str, is_consolidated: bool) -> str:
    if not matched:
        return f"No material {theme.lower()} headlines recorded for {window_label}."
    limit = 3 if is_consolidated else 2
    max_chars = 460 if is_consolidated else 240
    parts = []
    for it in matched[:limit]:
        txt = re.sub(r"\s+", " ", str(it.get("summary") or it.get("title") or "").strip())
        if not txt:
            continue
        if not txt.endswith((".", "!", "?")):
            txt += "."
        parts.append(txt)
    if not parts:
        return f"Key {theme.lower()} headlines recorded for {window_label}."
    combined = " ".join(parts).strip()
    if len(combined) > max_chars:
        cut = combined[:max_chars]
        return cut.rsplit(" ", 1)[0].rstrip(".,;:") + "."
    return combined


def build_section_takeaways(
    kept_items: list[dict],
    now_utc: datetime.datetime,
    api_key: str,
) -> tuple[list[dict], str]:
    target_day = resolve_last_working_day_ist(now_utc)
    window_label = target_day.strftime("%d %b %Y (%a, IST)")
    day_items = _filter_1d_working_items(kept_items, target_day)

    buckets: dict[str, list[dict]] = {th: _match_theme_items(day_items, th) for th in TAKEAWAY_THEMES}
    gemini_map: dict[str, str] = {}

    if api_key and time_left() >= 15 and any(buckets.values()):
        compact_input = {
            th: [
                {
                    "title": it.get("title", ""),
                    "summary": it.get("summary") or it.get("snippet", ""),
                    "source": it.get("source", ""),
                }
                for it in buckets[th][:5]
            ]
            for th in TAKEAWAY_THEMES
        }
        prompt = (
            f"You are writing fixed-income market takeaways for {window_label} from filtered news.\n"
            "- For 'Market Consolidation': write ONE consolidated 5-to-6 sentence paragraph (~95-120 words) connecting rates, policy expectations, credit/spreads, and cross-asset moves.\n"
            "- For all other section keys ('UST', 'UST Expectations', 'Spreads', 'Equity', 'Commodities', 'Currencies', 'Policy Rates'): write a concise 2-to-3 sentence summary (~35-55 words). If a section has no items, write a 1-sentence note that no material headlines were recorded for that session.\n"
            "Ground all statements strictly in the provided items. Return ONLY valid JSON mapping each exact key to its text.\n\n"
            f"Sections:\n{json.dumps(compact_input, ensure_ascii=False)}"
        )
        body = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.15, "responseMimeType": "application/json"},
        }
        data, err = _post_gemini_with_retry(body, api_key, max_tokens=2000)
        if not err and data:
            try:
                raw_txt = (
                    data.get("candidates", [{}])[0]
                    .get("content", {})
                    .get("parts", [{}])[0]
                    .get("text", "")
                    .strip()
                )
                raw_txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_txt).strip()
                parsed = json.loads(raw_txt)
                if isinstance(parsed, dict):
                    for k, v in parsed.items():
                        if isinstance(k, str) and isinstance(v, str) and v.strip():
                            gemini_map[k.strip()] = re.sub(r"\s+", " ", v.strip())
            except Exception:
                pass

    out_takeaways: list[dict] = []
    for th in TAKEAWAY_THEMES:
        matched = buckets[th]
        is_cons = th == "Market Consolidation"
        text_out = gemini_map.get(th) or _concise_fallback_text(matched, th, window_label, is_cons)
        links = []
        seen_src = set()
        link_cap = 6 if is_cons else 3
        for it in matched:
            src_name = str(it.get("source") or "").strip()
            src_link = str(it.get("link") or "").strip()
            if src_name and src_link and (src_name, src_link) not in seen_src:
                seen_src.add((src_name, src_link))
                links.append({"source": src_name, "link": src_link})
            if len(links) >= link_cap:
                break
        out_takeaways.append({
            "theme": th,
            "window_ist": window_label,
            "story_count": len(matched),
            "text": text_out,
            "links": links,
        })

    return out_takeaways, now_utc.isoformat()


def run_news_fetch(seed_history: bool = False) -> dict:
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    ist_str = now_utc.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST")
    retention_ts = int((now_utc - datetime.timedelta(days=WINDOW_RETENTION_DAYS)).timestamp())
    dedup_cutoff_ts = int((now_utc - datetime.timedelta(days=DEDUP_LOOKBACK_DAYS)).timestamp())
    lookback_days = SEED_LOOKBACK_DAYS if seed_history else NEWS_LOOKBACK_DAYS
    rss_cutoff_utc = now_utc - datetime.timedelta(days=lookback_days)
    max_batches = GEMINI_MAX_BATCHES_SEED if seed_history else GEMINI_MAX_BATCHES_PER_RUN
    errors: list[str] = []

    store = load_json_dict(NEWS_HISTORY_FILE, {
        "meta": {
            "source": "news",
            "created_at_ist": ist_str,
            "last_updated_ist": ist_str,
            "retention_days": WINDOW_RETENTION_DAYS,
            "diagnostics": {},
        },
        "items": [],
        "takeaways": [],
        "takeaways_updated_utc": "",
    })
    store.setdefault("meta", {})
    store["meta"].setdefault("created_at_ist", ist_str)
    store["meta"]["retention_days"] = WINDOW_RETENTION_DAYS

    stored_items = [
        it for it in (store.get("items") or [])
        if isinstance(it, dict)
        and int(it.get("ts_epoch") or 0) >= retention_ts
        and not is_blocked_source(it.get("source", ""), it.get("link", ""))
    ]

    if seed_history:
        retag_cutoff_ts = int((now_utc - datetime.timedelta(days=SEED_LOOKBACK_DAYS)).timestamp())
        for it in stored_items:
            if int(it.get("ts_epoch") or 0) >= retag_cutoff_ts:
                snip = it.get("snippet") or it.get("summary") or ""
                it["topic"] = detect_topic(it.get("title", ""), snip, it.get("topic") or "OTH")
                it["region"] = infer_region(f"{it.get('title', '')} {snip}", it.get("region") or "OTH")
                it["summarized"] = False

    recent_7d_items = [it for it in stored_items if int(it.get("ts_epoch") or 0) >= dedup_cutoff_ts]
    known_ids = {str(it.get("id") or normalize_link(it.get("link", ""))).strip() for it in recent_7d_items}
    known_links = {normalize_link(it.get("link", "")) for it in recent_7d_items if it.get("link")}
    token_to_item: list[tuple[set[str], dict]] = [(title_tokens(it.get("title", "")), it) for it in recent_7d_items]

    raw_total = 0
    new_unseen = []
    collated_count = 0

    for q_idx, (reg_hint, top_hint, query) in enumerate(NEWS_QUERIES):
        if time_left() < 35:
            errors.append("RSS paused: script time budget")
            break
        if q_idx > 0:
            time.sleep(random.uniform(*RSS_SLEEP_RANGE))
        try:
            raw_cnt, candidates = fetch_rss_3d(reg_hint, top_hint, query, rss_cutoff_utc, now_utc)
            raw_total += raw_cnt
            added = 0
            for cand in candidates:
                if added >= MAX_ITEMS_PER_QUERY:
                    break
                if cand["id"] in known_ids or (cand["link"] and cand["link"] in known_links):
                    continue
                cand_toks = title_tokens(cand["title"])
                matched_parent = None
                for prev_toks, parent_it in token_to_item:
                    if token_similarity(cand_toks, prev_toks) >= 0.58:
                        matched_parent = parent_it
                        break
                if matched_parent is not None:
                    if source_tier(cand.get("source")) < source_tier(matched_parent.get("source")):
                        _collate_related_source(cand, matched_parent)
                        matched_parent["_superseded"] = True
                    else:
                        _collate_related_source(matched_parent, cand)
                        collated_count += 1
                        continue
                known_ids.add(cand["id"])
                if cand["link"]:
                    known_links.add(cand["link"])
                token_to_item.append((cand_toks, cand))
                cand.pop("score", None)
                new_unseen.append(cand)
                added += 1
        except Exception as exc:
            errors.append(f"RSS {reg_hint}/{top_hint}: {sanitize_err(exc)}")
            if "429" in str(exc):
                time.sleep(4.0)

    stored_items = [it for it in stored_items if not it.get("_superseded")]
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()

    latest_unseen = sorted(new_unseen, key=lambda x: -int(x.get("ts_epoch") or 0))
    older_unsummarized = sorted(
        [
            it for it in stored_items
            if not it.get("summarized") and int(it.get("ts_epoch") or 0) >= dedup_cutoff_ts
        ],
        key=lambda x: -int(x.get("ts_epoch") or 0),
    )
    pending = latest_unseen + older_unsummarized
    kept_list = [it for it in stored_items if it.get("summarized")]
    kept_new = 0
    dropped_new = 0
    batches_used = 0

    if pending and gemini_key:
        for b_start in range(0, len(pending), GEMINI_BATCH_SIZE):
            if batches_used >= max_batches or time_left() < 25:
                errors.append("Gemini batch cap or time budget reached; remaining items kept with snippet")
                for rem in pending[b_start:]:
                    rem["summary"] = rem.get("summary") or rem.get("snippet", "")
                    kept_list.append(rem)
                break
            if b_start > 0:
                time.sleep(GEMINI_BATCH_SLEEP_SEC)
            batch = pending[b_start : b_start + GEMINI_BATCH_SIZE]
            batches_used += 1
            decisions, err = gemini_filter_and_summarize(batch, gemini_key)
            if err:
                errors.append(f"Gemini batch {batches_used}: {err}")
                for item in batch:
                    item["summary"] = item.get("summary") or item.get("snippet", "")
                    kept_list.append(item)
            else:
                for idx, item in enumerate(batch):
                    dec = decisions.get(idx)
                    if not dec:
                        item["summary"] = item.get("summary") or item.get("snippet", "")
                        kept_list.append(item)
                        continue
                    if dec.get("keep") is False:
                        dropped_new += 1
                        continue
                    reg = str(dec.get("region") or "").upper()
                    top = str(dec.get("topic") or "").upper()
                    if reg in NEWS_REGIONS:
                        item["region"] = reg
                    if top in NEWS_TOPICS:
                        item["topic"] = top
                    if item.get("topic") == "RATC" and not is_strict_rating_story(
                        item.get("title", ""), item.get("summary") or item.get("snippet", "")
                    ):
                        item["topic"] = "FICC"
                    if isinstance(dec.get("importance"), int):
                        item["importance"] = dec["importance"]
                    summ = clean_html_text(dec.get("summary", ""))
                    item["summary"] = summ if summ else item.get("snippet", "")
                    item["summarized"] = bool(summ)
                    kept_list.append(item)
                    kept_new += 1
    else:
        if pending and not gemini_key:
            errors.append("Gemini skipped: GEMINI_API_KEY not configured")
        for item in pending:
            item["summary"] = item.get("summary") or item.get("snippet", "")
            kept_list.append(item)

    kept_list.sort(key=lambda x: -int(x.get("ts_epoch") or 0))
    takeaways_list, takeaways_utc = build_section_takeaways(kept_list, now_utc, gemini_key)

    store["items"] = kept_list
    store["takeaways"] = takeaways_list
    store["takeaways_updated_utc"] = takeaways_utc
    store["meta"]["last_updated_ist"] = ist_str
    store["meta"]["last_updated_utc"] = now_utc.isoformat()
    store["meta"]["total_items"] = len(kept_list)
    store["meta"]["diagnostics"] = {
        "raw_entries": raw_total,
        "new_unseen": len(new_unseen),
        "collated_dupes": collated_count,
        "gemini_batches": batches_used,
        "gemini_kept": kept_new,
        "gemini_dropped": dropped_new,
        "stored_60d": len(kept_list),
        "takeaways_count": len(takeaways_list),
        "seed_history": seed_history,
        "errors": errors,
        "elapsed_sec": round(time.monotonic() - START_TS, 1),
    }
    save_json_dict(NEWS_HISTORY_FILE, store)
    print(
        f"Wrote {NEWS_HISTORY_FILE} ({len(kept_list)} items, {len(takeaways_list)} takeaways), "
        f"errors={len(errors)}"
    )
    return store


def main() -> None:
    seed_mode = os.environ.get("SEED_HISTORY", "").strip().lower() in ("1", "true", "yes")
    run_news_fetch(seed_history=seed_mode)


if __name__ == "__main__":
    main()
