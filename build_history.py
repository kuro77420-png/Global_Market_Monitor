import datetime
import email.utils
import html
import json
import os
import random
import re
import time
from urllib.parse import quote_plus, urlparse, parse_qs, urlencode, urlunparse
from zoneinfo import ZoneInfo

import feedparser
import requests

IST = ZoneInfo("Asia/Kolkata")
NEWS_HISTORY_FILE = "news_history.json"
LOOKBACK_DAYS = 30
RSS_SLEEP_RANGE = (1.8, 2.8)
GEMINI_MODEL = "gemini-3.5-flash-lite"
GEMINI_URL = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
GEMINI_BATCH_SIZE = 12
GEMINI_BATCH_SLEEP_SEC = 4.5
MAX_ITEMS_PER_QUERY = 25

NEWS_QUERIES = [
    ("US", '(US OR Fed OR FOMC OR Treasury) (bonds OR yields OR bank OR FDIC OR rating OR CPI OR PCE OR GDP OR stocks OR gold) when:31d'),
    ("GCC", '(GCC OR Saudi OR UAE OR Qatar OR Kuwait OR Oman OR Bahrain) (oil OR Brent OR OPEC OR sukuk OR bond OR rating OR PMI OR GDP OR CPI OR budget) when:31d'),
    ("INDIA", '(India OR RBI OR Rupee OR Nifty OR Sensex OR MCX) (repo OR "G-Sec" OR CPI OR GDP OR inflation OR gold OR silver OR bank) when:31d'),
    ("EUROPE", '(ECB OR BoE OR BoJ OR Eurozone OR UK OR Germany OR France OR Italy OR Japan) (Bund OR OAT OR BTP OR gilt OR JGB OR rate OR inflation OR rating) when:31d'),
    ("Rates", '("Treasury yield" OR "10-year yield" OR "2-year yield" OR "bond yields" OR FOMC OR RBI OR ECB OR BoE OR BoJ) ("rate cut" OR "rate hike" OR "yield curve" OR yields) when:31d'),
    ("Credit", '("credit spread" OR OAS OR CDS OR downgrade OR upgrade OR "sovereign rating" OR sukuk OR default OR restructuring OR "private credit") when:31d'),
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
    "Accept": "application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


def sanitize_err(msg: str, api_key: str = "") -> str:
    txt = str(msg or "")
    if api_key:
        txt = txt.replace(api_key, "[redacted-key]")
    txt = re.sub(r"https?://\S+", "[redacted-url]", txt)
    txt = re.sub(r"(?:api_key|key)=[^&\s]+", "key=[redacted]", txt, flags=re.I)
    txt = re.sub(r"AIza[0-9A-Za-z\-_]{10,}", "[redacted-key]", txt)
    return txt[:260]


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


def is_duplicate_story(title: str, existing_token_sets: list[set[str]]) -> bool:
    toks = title_tokens(title)
    if len(toks) < 3:
        return False
    for prev in existing_token_sets:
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


def load_news_history() -> dict:
    if not os.path.exists(NEWS_HISTORY_FILE):
        return {
            "meta": {
                "created_at_ist": None,
                "last_updated_ist": None,
                "lookback_days": LOOKBACK_DAYS,
                "gemini_model": GEMINI_MODEL,
                "runs": [],
            },
            "items": [],
        }
    try:
        with open(NEWS_HISTORY_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, dict):
                data.setdefault("meta", {})
                data["meta"].setdefault("runs", [])
                data.setdefault("items", [])
                return data
    except Exception:
        pass
    return {
        "meta": {
            "created_at_ist": None,
            "last_updated_ist": None,
            "lookback_days": LOOKBACK_DAYS,
            "gemini_model": GEMINI_MODEL,
            "runs": [],
        },
        "items": [],
    }


def save_news_history(store: dict) -> None:
    store["items"].sort(key=lambda x: -int(x.get("ts_epoch", 0)))
    with open(NEWS_HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(store, f, indent=2, ensure_ascii=False)


def fetch_rss_query(bucket: str, query: str, cutoff_utc: datetime.datetime, now_utc: datetime.datetime) -> tuple[int, list[dict]]:
    rss_url = f"https://news.google.com/rss/search?q={quote_plus(query)}&hl=en-US&gl=US&ceid=US:en"
    resp = None
    for attempt in range(2):
        resp = requests.get(rss_url, headers=HTTP_HEADERS, timeout=(6, 15))
        if resp.status_code == 429 and attempt == 0:
            time.sleep(6.0)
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

        raw_desc = getattr(entry, "summary", "") or getattr(entry, "description", "")
        snippet = clean_html_text(raw_desc)
        if snippet.lower().startswith(title.lower()[:35]):
            snippet = ""
        snippet = snippet[:320]

        hay = f"{title} {snippet}"
        matches = len(MACRO_FINANCE_RE.findall(hay))
        if matches == 0:
            continue

        link = normalize_link(getattr(entry, "link", ""))
        candidates.append({
            "score": matches,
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

    candidates.sort(key=lambda x: (-x["score"], -x["ts_epoch"]))
    return len(entries), candidates


def gemini_filter_and_summarize_batch(batch: list[dict], api_key: str) -> tuple[dict[int, dict], str | None]:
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
        "You are an institutional fixed-income, sovereign credit, and macro research editor. "
        "Review the news items below and return ONLY valid JSON (no markdown fences) as a JSON array of objects.\n"
        "For each item:\n"
        "- idx: exact integer idx from input\n"
        "- keep: boolean (true ONLY if relevant to central banks, sovereign/corporate bonds, yields, credit spreads, ratings, sukuk, macro prints, FX, commodities, or major equity/bank risk; false for retail stock picks, fluff, local politics, or duplicate angles)\n"
        "- region: one of [\"US\", \"GCC\", \"INDIA\", \"EUROPE\", \"ASIA\", \"GLOBAL\"]\n"
        "- topic: one of [\"Rates\", \"Credit\", \"Macro\", \"Commodities\", \"Equities\", \"FX\"]\n"
        "- summary: if keep is true, write a concise 2-sentence institutional summary grounded strictly in the provided title, source, and snippet (Sentence 1: concrete event/data point; Sentence 2: direct market implication for yields, credit spreads, policy path, or FX without inventing unstated numbers). If keep is false, return \"\".\n\n"
        f"Items:\n{json.dumps(payload_items, ensure_ascii=False)}"
    )

    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.15,
            "maxOutputTokens": 2400,
            "responseMimeType": "application/json",
        },
    }

    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": api_key,
    }

    try:
        resp = requests.post(GEMINI_URL, headers=headers, json=body, timeout=(6, 30))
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

        out = {}
        for row in parsed:
            if isinstance(row, dict) and isinstance(row.get("idx"), int):
                out[row["idx"]] = row
        return out, None
    except Exception as exc:
        return {}, sanitize_err(exc, api_key=api_key)


def main() -> None:
    start_ts = time.monotonic()
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    now_ist_str = now_utc.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST")
    cutoff_utc = now_utc - datetime.timedelta(days=LOOKBACK_DAYS)
    cutoff_ts = int(cutoff_utc.timestamp())

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    store = load_news_history()
    if not store["meta"].get("created_at_ist"):
        store["meta"]["created_at_ist"] = now_ist_str

    # Keep valid prior items within 30-day window
    existing_items = [
        it for it in store.get("items", [])
        if isinstance(it, dict) and int(it.get("ts_epoch", 0)) >= cutoff_ts
    ]
    existing_links = {normalize_link(it.get("link", "")) for it in existing_items if it.get("link")}
    existing_tokens = [title_tokens(it.get("title", "")) for it in existing_items]

    errors = []
    raw_entries_total = 0
    level1_new = []

    # Level 1: Sequential paced RSS pull + deterministic relevance/dedup filter
    for q_idx, (bucket, query) in enumerate(NEWS_QUERIES):
        if q_idx > 0:
            time.sleep(random.uniform(*RSS_SLEEP_RANGE))
        try:
            raw_cnt, candidates = fetch_rss_query(bucket, query, cutoff_utc, now_utc)
            raw_entries_total += raw_cnt
            added_bucket = 0
            for cand in candidates:
                if added_bucket >= MAX_ITEMS_PER_QUERY:
                    break
                if cand["link"] and cand["link"] in existing_links:
                    continue
                if is_duplicate_story(cand["title"], existing_tokens):
                    continue
                if cand["link"]:
                    existing_links.add(cand["link"])
                existing_tokens.append(title_tokens(cand["title"]))
                cand.pop("score", None)
                level1_new.append(cand)
                added_bucket += 1
        except Exception as exc:
            errors.append(f"RSS {bucket}: {sanitize_err(exc)}")
            if "429" in str(exc):
                time.sleep(5.0)

    # Also include any previously stored items that were not yet Gemini-processed
    pending_items = [it for it in existing_items if not it.get("summarized")] + level1_new
    kept_existing = [it for it in existing_items if it.get("summarized")]

    gemini_kept_count = 0
    gemini_dropped_count = 0

    # Level 2: Gemini institutional relevance filter + 2-sentence summary in paced batches
    if api_key and pending_items:
        for b_start in range(0, len(pending_items), GEMINI_BATCH_SIZE):
            if b_start > 0:
                time.sleep(GEMINI_BATCH_SLEEP_SEC)
            batch = pending_items[b_start : b_start + GEMINI_BATCH_SIZE]
            decisions, err = gemini_filter_and_summarize_batch(batch, api_key)
            if err:
                errors.append(f"Gemini batch {b_start // GEMINI_BATCH_SIZE + 1}: {err}")
                # Keep unverified items with raw snippet fallback so nothing is silently lost
                for item in batch:
                    item["summary"] = item.get("summary") or item.get("snippet", "")
                    kept_existing.append(item)
            else:
                for idx, item in enumerate(batch):
                    dec = decisions.get(idx)
                    if not dec:
                        item["summary"] = item.get("summary") or item.get("snippet", "")
                        kept_existing.append(item)
                        continue
                    if dec.get("keep") is False:
                        gemini_dropped_count += 1
                        continue
                    reg = str(dec.get("region") or "").upper()
                    top = str(dec.get("topic") or "").title()
                    if reg in ("US", "GCC", "INDIA", "EUROPE", "ASIA", "GLOBAL"):
                        item["region"] = reg
                    if top in ("Rates", "Credit", "Macro", "Commodities", "Equities", "Fx"):
                        item["topic"] = "FX" if top == "Fx" else top
                    summ = clean_html_text(dec.get("summary", ""))
                    item["summary"] = summ if summ else item.get("snippet", "")
                    item["summarized"] = bool(summ)
                    kept_existing.append(item)
                    gemini_kept_count += 1

            # Checkpoint after each batch
            store["items"] = kept_existing
            save_news_history(store)
    else:
        if not api_key:
            errors.append("Gemini skipped: GEMINI_API_KEY not set in environment")
        for item in pending_items:
            item["summary"] = item.get("summary") or item.get("snippet", "")
            kept_existing.append(item)

    store["items"] = kept_existing
    store["meta"]["last_updated_ist"] = now_ist_str
    store["meta"]["lookback_days"] = LOOKBACK_DAYS
    store["meta"]["gemini_model"] = GEMINI_MODEL
    store["meta"]["runs"].append({
        "run_at_ist": now_ist_str,
        "rss_raw_entries": raw_entries_total,
        "level1_new_candidates": len(level1_new),
        "gemini_kept": gemini_kept_count,
        "gemini_dropped": gemini_dropped_count,
        "total_stored_items": len(kept_existing),
        "errors_count": len(errors),
        "errors": errors,
        "elapsed_sec": round(time.monotonic() - start_ts, 1),
    })

    save_news_history(store)
    print(
        f"News 30d history built: {len(level1_new)} level-1 new, "
        f"{gemini_kept_count} Gemini kept, {gemini_dropped_count} dropped, "
        f"{len(kept_existing)} total stored, {len(errors)} errors in "
        f"{store['meta']['runs'][-1]['elapsed_sec']}s.",
        flush=True,
    )


if __name__ == "__main__":
    main()
