import datetime
import html
import json
import os
import random
import re
import time
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse
from zoneinfo import ZoneInfo

import requests

IST = ZoneInfo("Asia/Kolkata")
NEWS_HISTORY_FILE = "news_history.json"

GEMINI_MODEL = "gemini-3.5-flash-lite"
GEMINI_URL = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"

BATCH_SIZE = 15
DEFAULT_MAX_BATCHES = 10
BATCH_SLEEP_SEC = 3.5
SIMILARITY_THRESHOLD = 0.58

NEWS_REGIONS = ["N.AM", "MENA", "EURO", "APAC", "L.AM", "OTH"]
NEWS_TOPICS = ["MACRO", "FICC", "RATC", "EQTY", "OTLK", "OTH"]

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

ALLOWED_RATING_AGENCY_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:S&P Global Ratings|S&P Ratings|S&P|Moody'?s(?! Analytics)|Fitch(?: Ratings)?|DBRS(?: Morningstar)?)(?![A-Za-z0-9])",
    re.I,
)
RATING_ACTION_WORDS_RE = re.compile(
    r"\b(?:downgrad\w*|upgrad\w*|affirm\w*|rating(?:s| action| watch)?|"
    r"outlook\s+(?:to\s+)?(?:negative|positive|stable)|(?:negative|positive|stable)\s+outlook|"
    r"credit\s+watch|sovereign|issuer|junk|investment[- ]grade|sukuk|bonds?|issuance|default)\b",
    re.I,
)
ANALYST_NOISE_RE = re.compile(
    r"\b(?:price targets?|buy rating|sell rating|hold rating|overweight|underweight|outperform|stock upgrade|stock downgrade)\b",
    re.I,
)


def sanitize_err(msg: str, api_key: str = "") -> str:
    txt = str(msg or "")
    if api_key:
        txt = txt.replace(api_key, "[redacted]")
    txt = re.sub(r"https?://\S+", "[redacted-url]", txt)
    txt = re.sub(r"(?:api_key|key)=[^&\s]+", "key=[redacted]", txt, flags=re.I)
    txt = re.sub(r"AIza[0-9A-Za-z\-_]{10,}", "[redacted]", txt)
    return txt[:240]


def clean_txt(val: object) -> str:
    if val is None:
        return ""
    txt = html.unescape(str(val))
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
        clean_qs = {
            k: v
            for k, v in qs.items()
            if not k.lower().startswith("utm_") and k.lower() not in ("oc", "ved", "usg")
        }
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


def is_strict_rating_story(title: str, summary: str) -> bool:
    if ANALYST_NOISE_RE.search(title or ""):
        return False
    combined = f"{title or ''} {summary or ''}"
    return bool(ALLOWED_RATING_AGENCY_RE.search(combined) and RATING_ACTION_WORDS_RE.search(combined))


def _merge_related(target: dict, donor: dict) -> None:
    rel = list(target.get("related_sources") or [])
    candidates = list(donor.get("related_sources") or []) + [
        {"source": clean_txt(donor.get("source")) or "News", "link": normalize_link(donor.get("link") or "")}
    ]
    for r in candidates:
        if not isinstance(r, dict):
            continue
        rn = clean_txt(r.get("source"))
        rl = normalize_link(r.get("link") or "")
        if rn and not any(x.get("source") == rn and normalize_link(x.get("link") or "") == rl for x in rel):
            rel.append({"source": rn, "link": rl})
    target["related_sources"] = rel[:5]
    if not clean_txt(target.get("summary")) and clean_txt(donor.get("summary")):
        target["summary"] = clean_txt(donor.get("summary"))
    if not clean_txt(target.get("snippet")) and clean_txt(donor.get("snippet")):
        target["snippet"] = clean_txt(donor.get("snippet"))
    if donor.get("summarized") and not target.get("summarized"):
        target["summarized"] = True


def deduplicate_newest_first(items: list[dict]) -> tuple[list[dict], int]:
    sorted_items = sorted(
        [dict(it) for it in items if isinstance(it, dict) and clean_txt(it.get("title"))],
        key=lambda x: -int(x.get("ts_epoch") or 0),
    )

    by_key: dict[str, dict] = {}
    removed = 0

    for it in sorted_items:
        norm_link = normalize_link(it.get("link") or "")
        it["link"] = norm_link or clean_txt(it.get("link"))
        it["title"] = clean_txt(it.get("title"))
        it["snippet"] = clean_txt(it.get("snippet"))
        it["summary"] = clean_txt(it.get("summary"))
        key = norm_link or clean_txt(it.get("id")) or it["title"].lower()

        if key in by_key:
            existing = by_key[key]
            if source_tier(it.get("source")) < source_tier(existing.get("source")):
                _merge_related(it, existing)
                by_key[key] = it
            else:
                _merge_related(existing, it)
            removed += 1
        else:
            by_key[key] = it

    unique_list = sorted(by_key.values(), key=lambda x: -int(x.get("ts_epoch") or 0))
    kept_after_sim: list[dict] = []
    seen_toks: list[tuple[set[str], dict]] = []

    for it in unique_list:
        toks = title_tokens(it["title"])
        matched_parent = None
        for prev_toks, parent_it in seen_toks:
            if token_similarity(toks, prev_toks) >= SIMILARITY_THRESHOLD:
                matched_parent = parent_it
                break

        if matched_parent is not None:
            if source_tier(it.get("source")) < source_tier(matched_parent.get("source")):
                _merge_related(it, matched_parent)
                kept_after_sim = [m for m in kept_after_sim if m is not matched_parent]
                seen_toks = [(pt, m) for pt, m in seen_toks if m is not matched_parent]
                kept_after_sim.append(it)
                seen_toks.append((toks, it))
            else:
                _merge_related(matched_parent, it)
            removed += 1
        else:
            kept_after_sim.append(it)
            seen_toks.append((toks, it))

    kept_after_sim.sort(key=lambda x: -int(x.get("ts_epoch") or 0))
    return kept_after_sim, removed


def summarize_batch(batch: list[dict], api_key: str) -> tuple[dict[int, dict], str | None]:
    payload_items = [
        {
            "idx": i,
            "region": it.get("region") or "OTH",
            "topic": it.get("topic") or "OTH",
            "source": it.get("source") or "News",
            "published_ist": it.get("published_ist") or "--",
            "title": it.get("title") or "",
            "snippet": it.get("snippet") or "",
        }
        for i, it in enumerate(batch)
    ]

    prompt = (
        "You are an institutional fixed-income, sovereign credit, and macro research editor.\n"
        "Note: XAU/USD is Gold and XAG/USD is Silver.\n"
        "Return ONLY valid JSON (no markdown fences) as a JSON array.\n"
        "For each item:\n"
        "- idx: exact integer index from input\n"
        "- region: one of [\"N.AM\", \"MENA\", \"EURO\", \"APAC\", \"L.AM\", \"OTH\"]\n"
        "- topic: one of [\"OTLK\", \"RATC\", \"FICC\", \"EQTY\", \"MACRO\", \"OTH\"]\n"
        "- importance: integer 1 to 3\n"
        "- summary: write 2 crisp sentences grounded strictly in the provided title, source, and snippet "
        "(when snippet is empty, rely ONLY on the title and source without inventing numbers).\n\n"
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

    for attempt in range(3):
        try:
            resp = requests.post(
                GEMINI_URL,
                headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
                json=body,
                timeout=(6, 25),
            )
            if resp.status_code in (429, 502, 503, 504) and attempt < 2:
                time.sleep(min(12.0, (2.0 ** attempt) + random.uniform(0.3, 1.0)))
                continue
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
            if attempt < 2:
                time.sleep(min(12.0, (2.0 ** attempt) + random.uniform(0.3, 1.0)))
                continue
            return {}, sanitize_err(exc, api_key=api_key)

    return {}, "Gemini retries exhausted"


def run_dedupe_and_summarize(max_batches: int = DEFAULT_MAX_BATCHES) -> dict:
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    ist_str = now_utc.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST")

    with open(NEWS_HISTORY_FILE, "r", encoding="utf-8") as f:
        store = json.load(f)
    if not isinstance(store, dict):
        raise ValueError(f"{NEWS_HISTORY_FILE} must contain a JSON object")

    raw_items = store.get("items") if isinstance(store.get("items"), list) else []
    deduped_items, removed_dupes = deduplicate_newest_first(raw_items)

    # Identify items needing LLM summary (newest first)
    pending = [it for it in deduped_items if not it.get("summarized") or not clean_txt(it.get("summary"))]
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    batches_used = 0
    summarized_now = 0
    errors: list[str] = []

    if pending and api_key and max_batches > 0:
        for start in range(0, len(pending), BATCH_SIZE):
            if batches_used >= max_batches:
                errors.append(f"Stopped at batch cap ({max_batches}); remaining unsummarized items kept")
                break
            if batches_used > 0:
                time.sleep(BATCH_SLEEP_SEC)
            batch = pending[start : start + BATCH_SIZE]
            batches_used += 1
            decisions, err = summarize_batch(batch, api_key)
            if err:
                errors.append(f"Batch {batches_used} error: {err}")
                for it in batch:
                    if not clean_txt(it.get("summary")):
                        it["summary"] = clean_txt(it.get("snippet"))
                break
            for idx, it in enumerate(batch):
                dec = decisions.get(idx)
                if not dec:
                    if not clean_txt(it.get("summary")):
                        it["summary"] = clean_txt(it.get("snippet"))
                    continue
                reg = str(dec.get("region") or "").upper()
                top = str(dec.get("topic") or "").upper()
                if reg in NEWS_REGIONS:
                    it["region"] = reg
                if top in NEWS_TOPICS:
                    it["topic"] = top
                if it.get("topic") == "RATC" and not is_strict_rating_story(
                    it.get("title", ""), it.get("summary") or it.get("snippet", "")
                ):
                    it["topic"] = "FICC"
                if isinstance(dec.get("importance"), int):
                    it["importance"] = dec["importance"]
                summ = clean_txt(dec.get("summary") or "")
                if summ:
                    it["summary"] = summ
                    it["summarized"] = True
                    summarized_now += 1
                elif not clean_txt(it.get("summary")):
                    it["summary"] = clean_txt(it.get("snippet"))
    elif pending and not api_key:
        errors.append("GEMINI_API_KEY not set; skipped summarization")

    # Always keep final list sorted newest to oldest
    deduped_items.sort(key=lambda x: -int(x.get("ts_epoch") or 0))

    store["items"] = deduped_items
    store.setdefault("meta", {})
    store["meta"]["last_updated_ist"] = ist_str
    store["meta"]["last_updated_utc"] = now_utc.isoformat()
    store["meta"]["total_items"] = len(deduped_items)
    store["meta"]["last_manual_maintenance"] = {
        "ran_at_ist": ist_str,
        "removed_duplicates": removed_dupes,
        "batches_used": batches_used,
        "summarized_now": summarized_now,
        "remaining_unsummarized": sum(
            1 for it in deduped_items if not it.get("summarized") or not clean_txt(it.get("summary"))
        ),
        "errors": errors,
    }

    with open(NEWS_HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(store, f, indent=2, ensure_ascii=False)

    print(
        f"Updated {NEWS_HISTORY_FILE}: total={len(deduped_items)}, removed_dupes={removed_dupes}, "
        f"summarized_now={summarized_now}, batches={batches_used}, errors={len(errors)}"
    )
    return store


if __name__ == "__main__":
    cap = int(os.environ.get("MAX_BATCHES", str(DEFAULT_MAX_BATCHES)) or DEFAULT_MAX_BATCHES)
    run_dedupe_and_summarize(max_batches=max(0, cap))
