"""news_fetch.py - scheduled news pipeline.

Flow (one run):
  1. Load news_history.json, delete items older than WINDOW_RETENTION_DAYS (45), purge legacy Biquote calendar
     items, re-apply current noise/scope rules.
  2. Pull Google News RSS (macro, rates, CDS/spreads, GCC, MCX, credit, FX, equities, outlook, geopolitics;
     tier-3 country queries alternate between runs).
  3. Cheap pre-filter: skip seen / near-duplicate / previously-rejected headlines, fold same-story repeats into
     'also reported by'.
  4. Gemini triage (keep/drop, country, topic, tags, importance, corporate flag, 2-3 sentence summary).
     There is NO rule-based summary fallback: an item without a Gemini summary stays pending and is retried.
  5. Deduplicate + cap same-day repeats of market-move stories.
  6. Regenerate takeaways ONLY when inputs change (all written by Gemini from Gemini-summarised, non-corporate items):
       - Market Consolidation (3-4 sentences) and 7 sections (2-3 sentences each) from the LAST 3 DAYS
       - per-country policy expectations (3 sentences) from the LAST 15 DAYS; FR/IT/ES cover yield/spread + inflation
         instead of policy rate (their policy rate is the ECB's, same as Germany's).
  Biquote data is not used for any summary.
"""
import datetime
import os
import re
import time
from calendar import timegm
from urllib.parse import quote

import feedparser
import requests

from news_config import (
    CB_BY_CODE,
    EURO_MEMBER_CODES,
    FEED_TOPICS,
    GEO_RE,
    IST,
    MACRO_FINANCE_RE,
    POLICY_TAKEAWAY_CODES,
    SCHEMA_VERSION,
    WINDOW_RETENTION_DAYS,
    clean_txt,
    detect_country,
    domain_of,
    gemini_json,
    is_blocked_source,
    is_corporate_item,
    is_noise_title,
    is_structured_rating_noise,
    item_id,
    load_json_dict,
    normalize_link,
    passes_rating_scope,
    prefilter_new,
    prune_store,
    region_of,
    rule_topic,
    save_json_dict,
    sig_of,
    source_tier,
    taxonomy_meta,
    triage_and_dedupe,
)

NEWS_HISTORY_FILE = "news_history.json"

START_TS = time.monotonic()
BUDGET_SEC = float(os.environ.get("NEWS_BUDGET_SEC", os.environ.get("MAINT_BUDGET_SEC", "480")))
DEFAULT_MAX_BATCHES = 8
SEED_MAX_BATCHES = 20
RSS_SLEEP_SEC = 0.35
MAX_ENTRIES_PER_QUERY = 50
TAKEAWAY_WINDOW_DAYS = 3          # sections + consolidation
TAKEAWAY_ITEMS_PER_SECTION = 12
POLICY_LOOKBACK_DAYS = 15         # per-country policy expectations
POLICY_ITEMS = 10
POLICY_CHUNK = 12
PROMPT_VERSION = "v8"             # bump to force every takeaway to regenerate
EURO_RE = re.compile(r"\b(?:ecb|lagarde|euro ?zone|euro[- ]area|bunds?|hicp|euro ?stoxx)\b", re.I)
SPREAD_MODE_CODES = {"FR", "IT", "ES"}   # policy rate == ECB == Germany => yield/spread + inflation instead

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "application/rss+xml, application/xml, text/xml, */*",
}
EDITIONS = {"US": ("en-US", "US", "US:en"), "IN": ("en-IN", "IN", "IN:en")}


def time_left() -> float:
    return BUDGET_SEC - (time.monotonic() - START_TS)


# ======================================================================================
# RSS queries.  {W} is replaced by when:1d (normal) or when:7d (seed).
# ======================================================================================
_AGENCIES = "(Moody's OR Fitch OR \"S&P Global Ratings\" OR DBRS)"
_GCC = [
    ("SA", "Saudi Arabia"), ("AE", "UAE OR \"United Arab Emirates\" OR Dubai OR \"Abu Dhabi\""),
    ("QA", "Qatar"), ("KW", "Kuwait"), ("OM", "Oman"), ("BH", "Bahrain"),
]
_GCC_TERMS = (
    "(economy OR \"central bank\" OR bonds OR sukuk OR yields OR rating OR inflation OR GDP OR budget OR PMI "
    "OR CDS OR \"credit default\" OR spreads OR outlook)"
)

# (label, query, edition)
CORE_QUERIES: list[tuple[str, str, str]] = [
    ("us_rates", "Fed OR FOMC OR \"Treasury yields\" OR Treasuries OR FedWatch OR \"rate cut\" OR \"rate hike\" {W}", "US"),
    ("cb_global", "\"central bank\" OR \"policy rate\" OR \"rate decision\" OR ECB OR \"Bank of England\" OR \"Bank of Japan\" OR RBI {W}", "US"),
    ("eu_uk_yields", "Bund OR Gilt OR gilts OR \"euro zone\" OR eurozone OR \"UK inflation\" OR \"BoE\" yields {W}", "US"),
    ("india_macro", "RBI OR \"G-sec\" OR \"India bond yield\" OR rupee OR \"India inflation\" OR \"India GDP\" OR Sensex OR Nifty {W}", "IN"),
    ("mcx", "MCX gold OR MCX silver OR \"gold futures\" OR \"silver futures\" India {W}", "IN"),
    ("ratings_sov", "sovereign rating OR \"sovereign outlook\" OR downgrade OR upgrade " + _AGENCIES + " {W}", "US"),
    ("ratings_agency", _AGENCIES + " (outlook OR report OR \"credit research\" OR banks OR insurers OR sukuk OR \"sector outlook\") {W}", "US"),
    ("credit_events", "default OR restructuring OR \"credit event\" OR \"bank rescue\" OR \"debt distress\" OR bankruptcy sovereign OR bank {W}", "US"),
    ("cds_spreads", "CDS OR \"credit default swaps\" OR \"credit spreads\" OR \"sovereign spreads\" OR \"bond spreads\" OR \"high yield spreads\" {W}", "US"),
    ("gcc_credit", "Gulf OR GCC sukuk OR bonds OR spreads OR CDS OR \"credit rating\" {W}", "US"),
    ("gcc_equity", "Tadawul OR \"Saudi stocks\" OR \"Dubai index\" OR \"Abu Dhabi index\" OR \"Qatar index\" OR \"Gulf stocks\" OR \"Gulf bourses\" {W}", "US"),
    ("oil", "oil prices OR Brent OR WTI OR OPEC+ {W}", "US"),
    ("metals_gas", "gold OR silver OR copper OR \"natural gas\" prices {W}", "US"),
    ("fx", "dollar OR DXY OR yen OR euro OR sterling OR rupee OR yuan currency forex {W}", "US"),
    ("equities", "stocks OR equities Wall Street OR Nasdaq OR Nikkei OR Kospi OR DAX OR FTSE OR \"Euro Stoxx\" {W}", "US"),
    ("macro_data", "CPI OR inflation OR GDP OR payrolls OR PMI OR \"retail sales\" OR \"trade balance\" data {W}", "US"),
    ("macro_news", "\"economic growth\" OR slowdown OR recession OR \"fiscal policy\" OR budget OR \"consumer spending\" OR \"wage growth\" economists {W}", "US"),
    ("outlook", "\"global outlook\" OR \"economic outlook\" OR IMF OR OECD OR \"World Bank\" OR \"house view\" OR strategists forecast {W}", "US"),
    ("geopolitics", "war OR ceasefire OR sanctions OR tariffs OR \"Strait of Hormuz\" OR \"Red Sea\" OR election markets {W}", "US"),
    ("ez_ecb_bund", "(Germany (Bund OR \"German yields\" OR \"German inflation\" OR Destatis)) OR (ECB (\"rate decision\" OR \"rate path\" OR \"euro zone inflation\")) {W}", "US"),
    ("fr_bonds", "France (OAT OR \"French yields\" OR \"French bond\" OR \"spread to Bunds\" OR \"French inflation\" OR INSEE) {W}", "US"),
    ("it_bonds", "Italy (BTP OR \"Italian yields\" OR \"Italian bond\" OR \"BTP-Bund spread\" OR \"Italian inflation\" OR ISTAT) {W}", "US"),
    ("es_bonds", "Spain (\"Spanish yields\" OR \"Spanish bond\" OR \"spread to Bunds\" OR \"Spanish inflation\" OR \"Spain CPI\") {W}", "US"),
] + [
    (f"gcc_{code.lower()}", f"{names} {_GCC_TERMS} {{W}}", "US") for code, names in _GCC
]

# Tier-3 calendar countries alternate between runs (group A on even rotations, group B on odd).
ROTATING_QUERIES: dict[str, list[tuple[str, str, str]]] = {
    "A": [
        ("t3_cn", "China (PBoC OR yuan OR \"China economy\" OR \"China GDP\" OR \"China property\" OR \"China inflation\") {W}", "US"),
        ("t3_jp", "Japan (BoJ OR JGB OR yen OR Nikkei OR \"Japan inflation\") {W}", "US"),
        ("t3_kr", "(\"South Korea\" OR \"Bank of Korea\" OR KOSPI OR won) economy OR rates OR stocks {W}", "US"),
        ("t3_aunz", "(RBA OR RBNZ OR \"Australian dollar\" OR \"New Zealand dollar\" OR ASX) rates OR inflation OR economy {W}", "US"),
    ],
    "B": [
        ("t3_ca", "(\"Bank of Canada\" OR \"Canadian dollar\" OR TSX OR \"Canada inflation\") {W}", "US"),
        ("t3_chnose", "(SNB OR \"Swiss franc\" OR \"Norges Bank\" OR Riksbank OR krona OR krone) rates OR inflation {W}", "US"),
        ("t3_ezmembers", "(Germany OR France OR Italy OR Spain) (economy OR Bund OR BTP OR OAT OR \"bond spread\" OR inflation OR budget) {W}", "US"),
        ("t3_ltam", "(Brazil OR Mexico) (Selic OR Banxico OR \"central bank\" OR real OR peso OR inflation OR rating) {W}", "US"),
        ("t3_egtr", "(Egypt OR Turkey) (\"central bank\" OR lira OR \"Egyptian pound\" OR inflation OR rating OR IMF) {W}", "US"),
    ],
}


def rss_url(query: str, edition: str) -> str:
    hl, gl, ceid = EDITIONS.get(edition, EDITIONS["US"])
    return f"https://news.google.com/rss/search?q={quote(query)}&hl={hl}&gl={gl}&ceid={ceid}"


def parse_entry(e, now_ts: int, min_ts: int) -> dict | None:
    title = clean_txt(e.get("title"))
    link = clean_txt(e.get("link"))
    if not title or not link:
        return None
    src = e.get("source") or {}
    source = clean_txt(src.get("title")) if hasattr(src, "get") else ""
    href = clean_txt(src.get("href")) if hasattr(src, "get") else ""
    if source and title.endswith(f" - {source}"):
        title = title[: -(len(source) + 3)].strip()
    elif not source and " - " in title:
        title, source = [x.strip() for x in title.rsplit(" - ", 1)]
    parsed = e.get("published_parsed") or e.get("updated_parsed")
    if not parsed:
        return None
    ts = timegm(parsed)
    # Allow backdated market items (min_ts up to 45d retention) and minor clock skew (+3600s)
    if ts < min_ts or ts > now_ts + 3600:
        return None
    snippet = clean_txt(e.get("summary"))
    for chunk in (title, source):
        if chunk:
            snippet = snippet.replace(chunk, " ")
    snippet = re.sub(r"\s+", " ", snippet).strip(" -|\u2013\u2014")
    if len(snippet) < 25:
        snippet = ""
    domain = domain_of(href)
    country = detect_country(title, snippet) or ""
    topic = rule_topic(title, snippet)
    return {
        "id": item_id(link, title),
        "origin": "rss",
        "title": title,
        "snippet": snippet[:400],
        "link": normalize_link(link) or link,
        "source": source or "News",
        "domain": domain,
        "tier": source_tier(source, domain),
        "ts_epoch": ts,
        "published_ist": datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc).astimezone(IST).strftime("%d %b %Y, %I:%M %p IST"),
        "country": country,
        "topic": topic,
        "region": region_of(country, "OTH") if country else "OTH",
    }


def is_candidate(it: dict) -> bool:
    """Cheap rules before anything reaches Gemini: blocked publisher, clickbait, structured-finance noise,
    sub-BB- sovereign noise, and 'is there any finance/geo vocabulary in the headline at all'."""
    title = it["title"]
    if is_blocked_source(it["source"], it["link"], it["domain"]) or is_noise_title(title):
        return False
    if is_structured_rating_noise(title):
        return False
    if not (MACRO_FINANCE_RE.search(title) or GEO_RE.search(title)):
        return False
    return passes_rating_scope(it.get("country") or "", title, it.get("snippet", ""))


def fetch_rss(queries: list[tuple[str, str, str]], when: str, now_ts: int, max_age_days: int, errors: list[str]):
    out: dict[str, dict] = {}
    per_query: dict[str, int] = {}
    raw_total = 0
    min_ts = now_ts - max_age_days * 86400
    for label, qtpl, edition in queries:
        if time_left() < 200:
            errors.append(f"RSS paused at '{label}': time budget (rest runs next time)")
            break
        url = rss_url(qtpl.replace("{W}", when), edition)
        try:
            resp = requests.get(url, headers=HEADERS, timeout=(6, 15))
            resp.raise_for_status()
            feed = feedparser.parse(resp.content)
        except Exception as exc:
            errors.append(f"RSS {label}: {str(exc)[:120]}")
            continue
        n = 0
        for e in feed.entries[:MAX_ENTRIES_PER_QUERY]:
            raw_total += 1
            it = parse_entry(e, now_ts, min_ts)
            if it and is_candidate(it) and it["id"] not in out:
                out[it["id"]] = it
                n += 1
        per_query[label] = n
        time.sleep(RSS_SLEEP_SEC)
    return list(out.values()), per_query, raw_total


# ======================================================================================
# Takeaways. Every text is written by Gemini from Gemini-summarised, non-corporate news items.
# No rule-based / snippet fallbacks, and nothing derived from Biquote.
# ======================================================================================
def _tags(it: dict) -> set[str]:
    return set(it.get("tags") or [])


SECTION_DEFS = [
    ("consolidation", "Market Consolidation",
     "cross-asset wrap: how policy expectations, rates/curve, spreads/CDS, FX, commodities and equities fit together, "
     "plus the most material macro, sovereign ratings/credit and geopolitical developments"),
    ("ust", "UST", "US Treasury yields, curve shape and auction/flow drivers"),
    ("ust_expectations", "UST Expectations", "Fed policy path, rate-cut/hike pricing and the US inflation/labour/growth data shaping it"),
    ("spreads", "Spreads", "sovereign/GCC credit spreads, CDS, sukuk/bond issuance, sovereign ratings actions and credit events"),
    ("equity", "Equity", "equity index moves and what drove them"),
    ("commodities", "Commodities", "oil, gas, gold, silver, copper and India MCX gold/silver"),
    ("currencies", "Currencies", "DXY, majors, INR, and GCC/EM currency moves"),
    ("policy_rates", "Policy Rates", "non-US central-bank decisions, guidance and rate expectations"),
]

SELECTORS = {
    "ust": lambda it: it.get("country") == "US" and bool(_tags(it) & {"Yields", "Curve"}),
    "ust_expectations": lambda it: it.get("country") == "US" and (
        "Policy Rate" in _tags(it) or it.get("bank") == "Fed" or bool(_tags(it) & {"Inflation", "Labour", "Growth"})
    ),
    "spreads": lambda it: bool(_tags(it) & {"Spreads", "CDS", "Sukuk/Issuance", "Default/Distress"}) or it.get("topic") == "CRED",
    "equity": lambda it: it.get("topic") == "EQTY",
    "commodities": lambda it: bool(it.get("commodity")) or bool(_tags(it) & {"Oil", "Gas", "Gold", "Silver", "Copper", "MCX"}),
    "currencies": lambda it: "FX" in _tags(it),
    "policy_rates": lambda it: "Policy Rate" in _tags(it) and it.get("country") != "US",
}


def usable_for_summary(it: dict) -> bool:
    """Only Gemini-summarised, non-corporate, non-calendar items may feed a takeaway."""
    return (
        it.get("origin") != "calendar"
        and bool(it.get("summarized"))
        and bool(clean_txt(it.get("summary")))
        and not is_corporate_item(it)
    )


def _brief(it: dict) -> dict:
    return {
        "headline": it.get("title", "")[:180],
        "summary": clean_txt(it.get("summary"))[:450],
        "country": it.get("country"),
        "when": it.get("published_ist"),
        "importance": it.get("importance"),
    }


def _rank(items: list[dict], n: int) -> list[dict]:
    return sorted(items, key=lambda x: (-int(x.get("importance") or 2), -int(x.get("ts_epoch") or 0)))[:n]


def _policy_pick(sel: list[dict], cb: str, n: int = POLICY_ITEMS) -> list[dict]:
    """Decision/guidance items first, then newest; handed to Gemini newest-first so a later hike beats an older hold."""
    def key(it: dict):
        decision = "Policy Rate" in _tags(it) or bool(cb and it.get("bank") == cb)
        return (0 if decision else 1, -int(it.get("ts_epoch") or 0))
    return sorted(sorted(sel, key=key)[:n], key=lambda x: -int(x.get("ts_epoch") or 0))


def _sources(items: list[dict], n: int = 5) -> list[dict]:
    return [
        {"title": clean_txt(it.get("title"))[:160], "source": clean_txt(it.get("source")), "link": clean_txt(it.get("link")),
         "when": it.get("published_ist")}
        for it in items[:n] if clean_txt(it.get("link"))
    ]


def select_section_items(key: str, pool: list[dict]) -> list[dict]:
    if key == "consolidation":
        picked: dict[str, dict] = {}
        for topic in FEED_TOPICS:
            for it in _rank([x for x in pool if x.get("topic") == topic and int(x.get("importance") or 2) >= 2], 5):
                picked[it["id"]] = it
        return _rank(list(picked.values()), 26)
    return _rank([x for x in pool if SELECTORS[key](x)], TAKEAWAY_ITEMS_PER_SECTION)


STYLE_RULES = (
    "STYLE (applies to every text): crisp, one flowing passage of plain prose, never bullets, labels or headings. "
    "Use clear, accessible plain English rather than overly dense jargon, and use standard worldwide abbreviations "
    "(such as CPI, Inflation, GDP, PMI, FOMC, ECB, RBI, BoE, BoJ, UST, CDS, OAS, FX) instead of spelled-out terms "
    "(e.g., write CPI rather than consumer price inflation). Use dd-mmm for occurred events (policy decisions, meetings) "
    "and mmm-yy for data releases when stated in the input; never invent dates. "
    "Move naturally from WHAT happened and WHY/HOW, to the IMPACT, joining sentences with connectors (as, which, so, while) "
    "instead of restarting each sentence with the same lead-in. Every sentence must carry datapoints that appear in the input "
    "(levels, % or bp moves, prints vs forecast/prior, rating/outlook); no scene-setting or filler. "
    "Every number and name must come from the input; never invent any and never use outside knowledge. "
    "If the input does not support a driver or impact, say only what is known or use clearly hedged market logic "
    "('likely', 'typically'). Do not mention 'the input', 'headlines', 'articles' or sources. Sovereign, central-bank, "
    "macro and market-wide developments only; ignore any single-company story."
)

def gen_sections(todo: dict[str, list[dict]], api_key: str):
    briefs = {k: [_brief(it) for it in v] for k, v in todo.items()}
    guide = {key: desc for key, _, desc in SECTION_DEFS if key in todo}
    prompt = (
        "You are a senior cross-asset strategist writing desk takeaways for fixed-income and credit analysts.\n"
        f"All items below are from the LAST {TAKEAWAY_WINDOW_DAYS} DAYS; treat the newest as the current state and use "
        "older ones only for context or to show how a move developed.\n"
        f"{STYLE_RULES}\n"
        "Return ONLY a JSON object whose keys are exactly the section keys below and whose values are plain-text strings.\n"
        "- 'consolidation': exactly 3 sentences, MAX 75 words in total. Sentence 1: policy expectations and rates/curve. "
        "Sentence 2: spreads/CDS, FX/commodities and equities. Sentence 3: the macro or geopolitical factor that matters most next. "
        "It must agree with the direction of the other sections.\n"
        "- every other section: exactly 2 sentences, MAX 45 words in total (what happened and why, then the impact).\n\n"
        f"Section guide: {guide}\n\nInput:\n{briefs}"
    )
    parsed, err = gemini_json(prompt, api_key, max_tokens=3000, read_timeout=60, time_left=time_left)
    if err:
        return {}, err
    if not isinstance(parsed, dict):
        return {}, "Gemini returned non-object JSON for sections"
    return {k: clean_txt(v) for k, v in parsed.items() if k in todo and clean_txt(v)}, None


def gen_policy(todo: dict[str, dict], api_key: str):
    payload = {
        code: {
            "central_bank": spec["cb"],
            "mode": spec["mode"],
            "items": [_brief(it) for it in spec["items"]],
        }
        for code, spec in todo.items()
    }
    prompt = (
        "You are a fixed-income and central-bank strategist. For each code write the policy-expectations text from the "
        f"items provided (news from the LAST {POLICY_LOOKBACK_DAYS} DAYS, listed newest first). "
        "Write EXACTLY 2 sentences per code, MAX 50 words in total.\n"
        "Use dd-mmm for occurred policy decisions or meetings and mmm-yy for data releases when stated in the input; "
        "use standard abbreviations (CPI, Inflation, etc.) and clear plain English.\n"
        f"{STYLE_RULES}\n"
        "FACT RULES: a decision (hike, cut or hold) may be stated ONLY if an item states it. If items conflict, the most "
        "recent item wins; a later hike or cut overrides an earlier 'hold' or expectation. Never write 'maintained' or 'held' "
        "unless an item says so, and take the rate level only from the items. If no item reports a decision, say 'no policy "
        "decision reported in the last 15 days' instead of assuming a hold.\n"
        "RELEVANCE: use only items about policy rates, sovereign yields/spreads/CDS or inflation. Ignore everything else "
        "(EU budget talks, fiscal announcements, politics) unless an item itself states its effect on yields or spreads; never "
        "present such news as a yield or inflation driver on your own.\n"
        'mode "policy":\n'
        "  1. the most recent policy decision (rate level or change, when) and the expected policy move (pricing, guidance);\n"
        "  2. the sovereign yield movement (benchmark yield level or bp change) together with inflation (latest actual or expectation).\n"
        'mode "spread" (France, Italy, Spain: their policy rate is the ECB\'s, same as Germany\'s, so do NOT discuss the '
        "policy rate or ECB decisions):\n"
        "  1. the government-bond yield movement (10Y level or bp change), t.he spread vs Germany/Bunds and what drove it;\n"
        "  2. inflation, actual or expected, and what it implies for yields/spreads. Items with country EU or DE are euro-area / "
        "Bund figures: label them 'euro-area' or 'Bund' and use them only if no country figure is given.\n"
        "If an element is absent from the items, say so in a few words (e.g. 'no yield or spread move reported in the last "
        "15 days'); never fill the gap with unrelated news and never add a third sentence.\n"
        "Return ONLY a JSON object mapping each code to:\n"
        '{"stance": "HAWKISH" | "DOVISH" | "NEUTRAL", "summary": "the 2 sentences"} '
        '(the stance must match the latest decision/guidance; for mode "spread" the stance MUST be NEUTRAL).\n\n'
        f"Input:\n{payload}"
    )
    parsed, err = gemini_json(prompt, api_key, max_tokens=3600, read_timeout=60, time_left=time_left)
    if err:
        return {}, err
    if not isinstance(parsed, dict):
        return {}, "Gemini returned non-object JSON for policy"

    out: dict[str, dict] = {}
    for code in todo:
        val = parsed.get(code)
        if isinstance(val, dict):
            st = str(val.get("stance") or "NEUTRAL").strip().upper()
            if st not in {"HAWKISH", "DOVISH", "NEUTRAL"} or todo[code].get("mode") == "spread":
                st = "NEUTRAL"
            txt = clean_txt(val.get("summary") or val.get("text"))
            if txt:
                out[code] = {"stance": st, "text": txt}
        elif isinstance(val, str) and clean_txt(val):
            out[code] = {"stance": "NEUTRAL", "text": clean_txt(val)}
    return out, None


def update_takeaways(store: dict, api_key: str, now_utc: datetime.datetime, ist_str: str) -> dict:
    """Regenerate only what changed (signature = item ids + importance + prompt version)."""
    diag = {"sections_regenerated": 0, "policy_regenerated": 0, "errors": []}
    now_ts = int(now_utc.timestamp())
    items = [it for it in (store.get("items") or []) if usable_for_summary(it)]
    start_ts = now_ts - TAKEAWAY_WINDOW_DAYS * 86400
    window_items = [it for it in items if int(it.get("ts_epoch") or 0) >= start_ts]

    tk = store.get("takeaways")
    if not isinstance(tk, dict):
        tk = {}
        store["takeaways"] = tk
    sections = tk.get("sections")
    if not isinstance(sections, dict):
        sections = {}
        tk["sections"] = sections
    policy = tk.get("policy")
    if not isinstance(policy, dict):
        policy = {}
        tk["policy"] = policy
    sigs = store.get("takeaway_sigs")
    if not isinstance(sigs, dict):
        sigs = {}
        store["takeaway_sigs"] = sigs

    tk["window_date"] = now_utc.astimezone(IST).date().isoformat()
    tk["window_days"] = TAKEAWAY_WINDOW_DAYS
    tk["window_start_ist"] = datetime.datetime.fromtimestamp(start_ts, tz=IST).strftime("%d %b %Y, %I:%M %p IST")
    tk["updated_ist"] = ist_str
    tk["order"] = [k for k, _, _ in SECTION_DEFS]
    titles = {k: t for k, t, _ in SECTION_DEFS}

    # ---- Market Consolidation + 7 sections: last 3 days ----
    todo: dict[str, list[dict]] = {}
    for key, title, _ in SECTION_DEFS:
        sel = select_section_items(key, window_items)
        sig = sig_of([f"{it['id']}:{it.get('importance')}" for it in sel] + [PROMPT_VERSION]) if sel else f"empty:{PROMPT_VERSION}"
        if sigs.get(f"sec:{key}") == sig and key in sections:
            continue
        if not sel:
            sections[key] = {"title": title, "text": f"No significant updates in the last {TAKEAWAY_WINDOW_DAYS} days.", "n_items": 0, "updated_ist": ist_str}
            sigs[f"sec:{key}"] = sig
            continue
        todo[key] = sel
        sigs[f"sec:{key}"] = "pending:" + sig
        sections.setdefault(key, {"title": title, "text": "", "n_items": 0, "updated_ist": ""})

    if todo and api_key and time_left() > 60:
        texts, err = gen_sections(todo, api_key)
        if err:
            diag["errors"].append(f"takeaway sections: {err}")
        for key, sel in todo.items():
            if key in texts:
                sections[key] = {"title": titles[key], "text": texts[key], "n_items": len(sel), "updated_ist": ist_str}
                sigs[f"sec:{key}"] = sigs[f"sec:{key}"].replace("pending:", "", 1)
                diag["sections_regenerated"] += 1
            else:
                sigs.pop(f"sec:{key}", None)   # keeps the previous Gemini text until a new one succeeds
    elif todo:
        diag["errors"].append("takeaway sections skipped (no API key or time budget)")
        for key in todo:
            sigs.pop(f"sec:{key}", None)

    # ---- per-country policy expectations: last 15 days ----
    pol_cut = now_ts - POLICY_LOOKBACK_DAYS * 86400
    pool15 = [it for it in items if int(it.get("ts_epoch") or 0) >= pol_cut]
    groups: dict[str, dict] = {}
     
    for code in POLICY_TAKEAWAY_CODES:
        if code in SPREAD_MODE_CODES:
            g, mode, countries = code, "spread", {code}
        elif code in EURO_MEMBER_CODES:          # Germany shares the ECB text
            g, mode, countries = "EA", "policy", {"EA", "DE"}
        else:
            g, mode, countries = code, "policy", {code}
        if g in groups:
            continue
        cb = CB_BY_CODE.get(g) or CB_BY_CODE.get(code, "")
        if mode == "spread":
            core = {"Yields", "Spreads", "CDS", "Curve", "Inflation"}
            own = [it for it in pool15 if it.get("country") in countries and _tags(it) & (core | {"Sovereign Rating"})]
            # only write a text when the country has at least one yield/spread/CDS/inflation item of its own
            has_core = any(_tags(it) & core for it in own)
            ea_infl = _rank([it for it in pool15 if it.get("country") in {"EA", "DE"} and _tags(it) & {"Inflation", "Yields"}], 3) if has_core else []
            sel = (own + ea_infl) if has_core else []
        else:
            want = {"Policy Rate", "Inflation", "Yields", "Curve", "Outlook"}
            if g == "EA":   # ECB / euro-area / Bund news counts whichever euro country or GLOBAL it was tagged with
                loose = {"EA", "DE", "FR", "IT", "ES", "GLOBAL"}
                sel = [
                    it for it in pool15
                    if (cb and it.get("bank") == cb)
                    or (it.get("country") in countries and _tags(it) & want)
                    or (it.get("country") in loose and _tags(it) & want
                        and EURO_RE.search(f"{it.get('title', '')} {it.get('summary', '')}"))
                ]
            else:
                sel = [
                    it for it in pool15
                    if it.get("country") in countries and (_tags(it) & want or (cb and it.get("bank") == cb))
                ]
        groups[g] = {"cb": cb, "mode": mode, "items": _policy_pick(sel, cb)}

    diag["policy_group_items"] = {g: len(spec["items"]) for g, spec in groups.items()}
    pol_todo: dict[str, dict] = {}
    for g, spec in groups.items():
        sel = spec["items"]
        if not sel:
            policy.pop(g, None)                  # no supporting news => no text (never a stale or fallback one)
            sigs[f"pol:{g}"] = "empty"
            continue
        sig = sig_of([f"{it['id']}:{it.get('importance')}" for it in sel] + [PROMPT_VERSION, spec["mode"]])
        if sigs.get(f"pol:{g}") == sig and g in policy:
            continue
        pol_todo[g] = spec
        sigs[f"pol:{g}"] = "pending:" + sig
    if pol_todo and api_key:
        codes = list(pol_todo)
        for i in range(0, len(codes), POLICY_CHUNK):
            chunk = {c: pol_todo[c] for c in codes[i:i + POLICY_CHUNK]}
            if time_left() < 45:
                diag["errors"].append("policy takeaways paused: time budget")
                for c in chunk:
                    sigs.pop(f"pol:{c}", None)
                continue
            texts, err = gen_policy(chunk, api_key)
            if err:
                diag["errors"].append(f"policy takeaways: {err}")
            for c, spec in chunk.items():
                if c in texts:
                    policy[c] = {
                        "cb": spec["cb"], "mode": spec["mode"], "stance": texts[c]["stance"], "text": texts[c]["text"],
                        "n_items": len(spec["items"]), "updated_ist": ist_str,
                        "sources": _sources(spec["items"]),
                    }
                    sigs[f"pol:{c}"] = sigs[f"pol:{c}"].replace("pending:", "", 1)
                    diag["policy_regenerated"] += 1
                else:
                    sigs.pop(f"pol:{c}", None)
    elif pol_todo:
        for c in pol_todo:
            sigs.pop(f"pol:{c}", None)
    for code in POLICY_TAKEAWAY_CODES:
        if code in EURO_MEMBER_CODES and code not in SPREAD_MODE_CODES:   # DE stays in spread mode, not ECB copy
            policy.pop(code, None)

    expected_labels = {"ECB": "ECB"}
    for code in POLICY_TAKEAWAY_CODES:
        if code in SPREAD_MODE_CODES or code not in EURO_MEMBER_CODES:
            expected_labels[code] = code

    missing_codes = [lbl for k, lbl in expected_labels.items() if k not in policy]
    tk["policy_missing"] = missing_codes

    for k in [k for k, v in sigs.items() if isinstance(v, str) and v.startswith("pending:")]:
        sigs.pop(k, None)
    return diag


# ======================================================================================
# main
# ======================================================================================
def run() -> dict:
    seed = os.environ.get("SEED_HISTORY", "false").strip().lower() in ("1", "true", "yes")
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    now_ts = int(now_utc.timestamp())
    ist_str = now_utc.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST")
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    errors: list[str] = []

    overwrite = seed and os.environ.get("OVERWRITE_ON_SEED", "true").strip().lower() in ("1", "true", "yes")
    if overwrite:   # SEED_HISTORY=true wipes old items/pending/rejected/takeaways; set OVERWRITE_ON_SEED=false to keep them
        store = {"meta": {}, "items": [], "pending": [], "rejected": [], "takeaways": {}, "takeaway_sigs": {}}
    else:
        store = load_json_dict(NEWS_HISTORY_FILE, {})
    store.setdefault("meta", {})
    store.setdefault("items", [])
    store.setdefault("pending", [])
    meta = store["meta"]
    rotation = int(meta.get("rotation") or 0) + 1
    meta["rotation"] = rotation

    prune = prune_store(store, now_ts)

    when, max_age = ("when:7d", 8) if seed else ("when:1d", 2)
    queries = list(CORE_QUERIES)
    if seed:
        queries += ROTATING_QUERIES["A"] + ROTATING_QUERIES["B"]
    else:
        queries += ROTATING_QUERIES["A" if rotation % 2 == 0 else "B"]
    cands, per_query, raw_total = fetch_rss(queries, when, now_ts, max_age, errors)
    accepted, pre = prefilter_new(cands, store, now_ts)
    for c in accepted:
        c["queued_ts"] = now_ts
        store["pending"].append(c)

    max_batches = int(os.environ.get("MAX_BATCHES", "0") or 0) or (SEED_MAX_BATCHES if seed else DEFAULT_MAX_BATCHES)
    tri = triage_and_dedupe(
        store, api_key, max_batches, now_ts, time_left=time_left,
        retag_days=14 if seed else 0,
    )
    errors.extend(tri.pop("errors"))
    tk = update_takeaways(store, api_key, now_utc, ist_str)
    errors.extend(tk.pop("errors"))

    items = store["items"]
    meta.update({
        "last_updated_ist": ist_str,
        "last_updated_utc": now_utc.isoformat(),
        "total_items": len(items),
        "pending_items": len(store["pending"]),
        "schema_version": SCHEMA_VERSION,
        "retention_days": WINDOW_RETENTION_DAYS,
        "taxonomy": taxonomy_meta(),
        "diagnostics": {
            "seed_history": seed,
            "history_overwritten": overwrite,
            "queries_run": len(per_query),
            "rss_raw_entries": raw_total,
            "rss_candidates": len(cands),
            "per_query_candidates": per_query,
            "prune": prune,
            "prefilter": pre,
            "triage": tri,
            "takeaways": tk,
            "errors": errors,
            "elapsed_sec": round(time.monotonic() - START_TS, 1),
        },
    })
    save_json_dict(NEWS_HISTORY_FILE, store)
    print(
        f"Wrote {NEWS_HISTORY_FILE}: items={len(items)} pending={len(store['pending'])} "
        f"rss={len(cands)} new={pre['accepted']} merged={pre['merged']} kept={tri['kept_from_pending']} "
        f"rejected={tri['rejected']} errors={len(errors)}"
    )
    return store


if __name__ == "__main__":
    run()
