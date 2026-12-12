"""news_fetch.py - scheduled news pipeline.

Flow (one run):
  1. Load news_history.json, delete items older than WINDOW_RETENTION_DAYS (45), re-apply current noise/scope rules.
  2. Upsert deterministic MACRO / policy-rate items from biquote_history.json (no Gemini tokens).
  3. Pull Google News RSS (core queries including macro news, CDS, GCC spreads, MCX, credit, rates, FX, equities,
     outlook, and geopolitics; tier-3 country queries alternate between runs).
  4. Cheap pre-filter: skip seen / near-duplicate / previously-rejected headlines, fold same-story repeats into
     'also reported by'.
  5. Gemini triage (keep/drop, country, topic, tags, importance, 2-sentence summary) with rule-based fallback.
  6. Deduplicate + cap same-day repeats of market-move stories (never below the best story of the day).
  7. Regenerate takeaways (Market Consolidation first + 7 sections + per-country policy) ONLY when inputs change,
     anchored to the latest effective trading/market session so backdated market items stay contextualized.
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
    COUNTRY_BY_CODE,
    EURO_MEMBER_CODES,
    FEED_TOPICS,
    GEO_RE,
    IST,
    MACRO_FINANCE_RE,
    POLICY_TAKEAWAY_CODES,
    SCHEMA_VERSION,
    WINDOW_RETENTION_DAYS,
    CAL_COUNTRY_MAP,
    CALENDAR_OR_GCC_CODES,
    clean_txt,
    detect_country,
    domain_of,
    gemini_json,
    is_blocked_source,
    is_noise_title,
    is_structured_rating_noise,
    item_id,
    load_json_dict,
    normalize_link,
    passes_rating_scope,
    prefilter_new,
    prune_store,
    region_of,
    rule_tags,
    rule_topic,
    save_json_dict,
    sig_of,
    source_tier,
    taxonomy_meta,
    triage_and_dedupe,
)

NEWS_HISTORY_FILE = "news_history.json"
BIQUOTE_HISTORY_FILE = "biquote_history.json"

START_TS = time.monotonic()
BUDGET_SEC = float(os.environ.get("NEWS_BUDGET_SEC", os.environ.get("MAINT_BUDGET_SEC", "480")))
DEFAULT_MAX_BATCHES = 8
SEED_MAX_BATCHES = 20
RSS_SLEEP_SEC = 0.35
MAX_ENTRIES_PER_QUERY = 50
CAL_LOOKBACK_DAYS = 10
TAKEAWAY_MIN_ITEMS_FOR_DAY = 5
TAKEAWAY_ITEMS_PER_SECTION = 12
POLICY_LOOKBACK_DAYS = 15
POLICY_CHUNK = 12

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
# Deterministic calendar items (Biquote) - macro prints + policy-rate decisions
# ======================================================================================
def _num(v) -> float | None:
    try:
        return float(str(v).replace("%", "").replace(",", "").strip())
    except Exception:
        return None


def _fmt_val(v, unit: str, mult: str) -> str:
    s = clean_txt(v)
    if not s or s == "--":
        return "--"
    if unit == "%":
        return s if s.endswith("%") else f"{s}%"
    if unit == "$":
        return f"${s}{mult}"
    out = f"{s}{mult}"
    if unit and unit not in ("currency", "position"):
        out += f" {unit}"
    return out


def _surprise(a: float | None, f: float | None, unit: str) -> tuple[str, bool]:
    if a is None or f is None:
        return "", False
    diff = a - f
    if unit == "%":
        big = abs(diff) >= 0.3
        flat = abs(diff) < 0.05
    else:
        big = f != 0 and abs(diff) / abs(f) >= 0.05
        flat = f != 0 and abs(diff) / abs(f) < 0.01
    return ("in line with" if flat else ("above" if diff > 0 else "below")), big


def build_calendar_items(now_ts: int, errors: list[str]) -> list[dict]:
    store = load_json_dict(BIQUOTE_HISTORY_FILE, {})
    events = store.get("events") if isinstance(store.get("events"), list) else []
    if not events:
        errors.append("biquote_history.json missing/empty: no calendar items this run")
        return []
    since = now_ts - CAL_LOOKBACK_DAYS * 86400
    out: list[dict] = []
    for ev in events:
        if not isinstance(ev, dict):
            continue
        ts = int(ev.get("ts_epoch") or 0)
        actual = clean_txt(ev.get("actual"))
        if ts < since or ts > now_ts or ev.get("is_future") or actual in ("", "--"):
            continue
        raw_cc = clean_txt(ev.get("country")).upper()
        code = CAL_COUNTRY_MAP.get(raw_cc, raw_cc)
        country = COUNTRY_BY_CODE.get(code)
        if not country or code not in CALENDAR_OR_GCC_CODES:
            continue
        tier = int(ev.get("tier") or 3)
        tag = clean_txt(ev.get("tag")).lower()
        unit, mult = clean_txt(ev.get("unit")), clean_txt(ev.get("multiplier"))
        fc, pr = clean_txt(ev.get("forecast")), clean_txt(ev.get("prior"))
        a_n, f_n, p_n = _num(actual), _num(fc), _num(pr)
        rel, big = _surprise(a_n, f_n, unit)
        indicator = clean_txt(ev.get("indicator"))

        if tag == "rates":
            base = 3 if tier <= 2 else 2
        elif tag in ("inflation", "gdp"):
            base = 3 if tier == 1 else 2
        elif tag == "pmi":
            base = 2 if tier <= 2 else 1
        else:
            base = 2 if tier == 1 else 1
        if big and base < 3:
            base += 1
        if base < 2:
            continue

        a_s, f_s, p_s = _fmt_val(actual, unit, mult), _fmt_val(fc, unit, mult), _fmt_val(pr, unit, mult)
        parts = [f"{country.name}: {indicator} {a_s}"]
        extra = []
        if f_s != "--":
            extra.append(f"forecast {f_s}")
        if p_s != "--":
            extra.append(f"prior {p_s}")
        title = parts[0] + (f" ({', '.join(extra)})" if extra else "")

        if tag == "rates" and a_n is not None:
            if p_n is None:
                move = f"set its policy rate at {a_s}"
            elif abs(a_n - p_n) < 1e-9:
                move = f"held its policy rate at {a_s}"
            else:
                bp = f" by {abs(round((a_n - p_n) * 100))} bp" if unit == "%" else ""
                move = f"{'cut' if a_n < p_n else 'raised'} its policy rate{bp} to {a_s}"
            summary = f"{country.cb} {move}"
            if f_s != "--":
                summary += f" (forecast {f_s}, prior {p_s})"
            summary += "."
        else:
            summary = f"{indicator} for {country.name} printed {a_s}"
            if rel and f_s != "--":
                summary += f", {rel} the {f_s} forecast"
            if p_s != "--":
                summary += f" (prior {p_s})"
            summary += "."

        tags = {"inflation": ["Inflation"], "gdp": ["Growth"], "rates": ["Policy Rate"], "pmi": ["PMI"]}.get(tag) or rule_tags(indicator)
        out.append({
            "id": f"cal:{clean_txt(ev.get('event_id'))}",
            "origin": "calendar",
            "title": title,
            "snippet": "",
            "summary": summary,
            "summarized": True,
            "rule_only": False,
            "link": "",
            "source": "Biquote Calendar",
            "domain": "biquote.io",
            "tier": 1,
            "ts_epoch": ts,
            "published_ist": clean_txt(ev.get("date_ist")),
            "country": code,
            "region": region_of(code, "OTH"),
            "topic": "FICC" if tag == "rates" else "MACRO",
            "tags": tags[:3],
            "importance_base": base,
            "importance": base,
            "related_sources": [],
            "corr": 0,
            "bank": country.cb if tag == "rates" else None,
            "commodity": None,
            "calendar": {"indicator": indicator, "actual": actual, "forecast": fc, "prior": pr, "unit": unit, "multiplier": mult, "tag": tag},
            "v": SCHEMA_VERSION,
        })
    return out


FOLLOWUP_MAX_QUERIES = 8
FOLLOWUP_HOURS = 36
_CAL_TAG_TO_NEWS_TAG = {"rates": "Policy Rate", "inflation": "Inflation", "gdp": "Growth", "pmi": "PMI"}


def followup_queries(cal_items: list[dict], now_ts: int) -> list[tuple[str, str, str]]:
    """Targeted searches for the REASON behind a fresh print/decision (one per country+type, most important first)."""
    recent = [
        c for c in cal_items
        if now_ts - int(c["ts_epoch"]) <= FOLLOWUP_HOURS * 3600
        and (int(c["importance"]) >= 3 or (int(c["importance"]) >= 2 and (c.get("calendar") or {}).get("tag") in _CAL_TAG_TO_NEWS_TAG))
    ]
    recent.sort(key=lambda c: (-int(c["importance"]), -int(c["ts_epoch"])))
    out, seen = [], set()
    for c in recent:
        tag = (c.get("calendar") or {}).get("tag", "")
        code = c["country"]
        if (code, tag) in seen:
            continue
        seen.add((code, tag))
        co = COUNTRY_BY_CODE[code]
        name = {"US": "U.S.", "EA": "euro zone"}.get(code, co.name)
        ind = (c.get("calendar") or {}).get("indicator", "")
        if tag == "rates":
            q = f'{co.cb} OR "{name}" ("rate decision" OR "policy rate" OR guidance OR "rate path") {{W}}'
        elif tag == "inflation":
            q = f'{name} inflation OR CPI OR PCE report economists central bank {{W}}'
        elif tag == "gdp":
            q = f'{name} GDP growth report economists {{W}}'
        elif tag == "pmi":
            q = f'{name} PMI manufacturing OR services survey {{W}}'
        else:
            q = f'{name} "{ind}" economists markets {{W}}'
        out.append((f"cal_{code.lower()}_{tag or 'ev'}", q, "IN" if code == "IN" else "US"))
        if len(out) >= FOLLOWUP_MAX_QUERIES:
            break
    return out


def link_drivers(store: dict, now_ts: int) -> int:
    """Attach explanatory news to the print: calendar item gets drivers=[...], each news item gets explains=<cal id>."""
    items = store.get("items") or []
    linked = 0
    news = [it for it in items if it.get("origin") != "calendar"]
    for cal in (it for it in items if it.get("origin") == "calendar"):
        if now_ts - int(cal.get("ts_epoch") or 0) > 72 * 3600:
            continue
        ntag = _CAL_TAG_TO_NEWS_TAG.get((cal.get("calendar") or {}).get("tag", ""))
        if not ntag:
            continue
        ts = int(cal["ts_epoch"])
        cands = [
            n for n in news
            if n.get("country") == cal["country"]
            and ntag in (n.get("tags") or [])
            and ts - 3600 <= int(n.get("ts_epoch") or 0) <= ts + 48 * 3600
        ]
        cands.sort(key=lambda n: (-int(n.get("importance") or 2), source_tier(n.get("source"), n.get("domain", "")), int(n["ts_epoch"])))
        cal["drivers"] = [{"id": n["id"], "title": n["title"], "source": n.get("source"), "link": n.get("link")} for n in cands[:3]]
        for n in cands[:3]:
            n["explains"] = cal["id"]
        linked += len(cal["drivers"])
    return linked


def upsert_calendar(store: dict, cal_items: list[dict]) -> dict:
    items = store.setdefault("items", [])
    idx = {it.get("id"): i for i, it in enumerate(items) if it.get("origin") == "calendar"}
    added = updated = 0
    for ci in cal_items:
        i = idx.get(ci["id"])
        if i is None:
            items.append(ci)
            added += 1
        elif items[i].get("title") != ci["title"] or items[i].get("summary") != ci["summary"]:
            items[i] = ci
            updated += 1
    return {"added": added, "updated": updated}


# ======================================================================================
# Takeaways (Consolidated summary first + 7 theme sections + per-country policy)
# ======================================================================================
def _tags(it: dict) -> set[str]:
    return set(it.get("tags") or [])


SECTION_DEFS = [
    ("consolidation", "Market Consolidation",
     "cross-asset wrap: how policy expectations, rates/curve, spreads/CDS, FX, commodities and equities fit together, "
     "plus the most material macro, ratings/credit and geopolitical items"),
    ("ust", "UST", "US Treasury yields, curve shape and auction/flow drivers"),
    ("ust_expectations", "UST Expectations", "Fed policy path, rate-cut/hike pricing and US data shaping it"),
    ("spreads", "Spreads", "credit spreads, CDS, GCC/sovereign spreads, sukuk/bond issuance, ratings actions and credit events"),
    ("equity", "Equity", "equity index moves and what drove them"),
    ("commodities", "Commodities", "oil, gas, gold, silver, copper and India MCX gold/silver"),
    ("currencies", "Currencies", "DXY, majors, INR, and GCC/EM currency moves"),
    ("policy_rates", "Policy Rates", "non-US central-bank decisions, guidance and rate expectations"),
]

SELECTORS = {
    "ust": lambda it: it.get("country") == "US" and it.get("origin") != "calendar" and bool(_tags(it) & {"Yields", "Curve"}),
    "ust_expectations": lambda it: it.get("country") == "US" and (
        "Policy Rate" in _tags(it) or it.get("bank") == "Fed"
        or (it.get("origin") == "calendar" and bool(_tags(it) & {"Inflation", "Labour", "Growth"}))
    ),
    "spreads": lambda it: bool(_tags(it) & {"Spreads", "CDS", "Sukuk/Issuance", "Default/Distress"}) or it.get("topic") == "CRED",
    "equity": lambda it: it.get("topic") == "EQTY",
    "commodities": lambda it: bool(it.get("commodity")) or bool(_tags(it) & {"Oil", "Gas", "Gold", "Silver", "Copper", "MCX"}),
    "currencies": lambda it: "FX" in _tags(it),
    "policy_rates": lambda it: "Policy Rate" in _tags(it) and it.get("country") != "US",
}


def resolve_last_working_day_ist(items: list[dict], now_utc: datetime.datetime) -> datetime.date:
    """Most recent weekday (IST) that already has >= TAKEAWAY_MIN_ITEMS_FOR_DAY news items. On a weekend or
    early Monday morning this rolls back to Friday so backdated market sessions stay properly contextualized."""
    day = now_utc.astimezone(IST).date()
    first_weekday = None
    for _ in range(10):
        if day.weekday() < 5:
            first_weekday = first_weekday or day
            start = datetime.datetime.combine(day, datetime.time.min, tzinfo=IST).timestamp()
            n = sum(1 for it in items if it.get("origin") != "calendar" and start <= int(it.get("ts_epoch") or 0) < start + 86400)
            if n >= TAKEAWAY_MIN_ITEMS_FOR_DAY:
                return day
        day -= datetime.timedelta(days=1)
    return first_weekday or now_utc.astimezone(IST).date()


def _brief(it: dict) -> dict:
    return {
        "headline": it.get("title", "")[:180],
        "summary": clean_txt(it.get("summary") or it.get("snippet"))[:260],
        "country": it.get("country"),
        "src": it.get("source"),
        "when": it.get("published_ist"),
        "importance": it.get("importance"),
    }


def _rank(items: list[dict], n: int) -> list[dict]:
    return sorted(items, key=lambda x: (-int(x.get("importance") or 2), -int(x.get("ts_epoch") or 0)))[:n]


def select_section_items(key: str, window_items: list[dict], fallback_items: list[dict] | None = None) -> list[dict]:
    pool = window_items if window_items else (fallback_items or [])
    if key == "consolidation":
        picked: dict[str, dict] = {}
        for topic in FEED_TOPICS:
            for it in _rank([x for x in pool if x.get("topic") == topic and int(x.get("importance") or 2) >= 2], 5):
                picked[it["id"]] = it
        return _rank(list(picked.values()), 26)
    return _rank([x for x in pool if SELECTORS[key](x)], TAKEAWAY_ITEMS_PER_SECTION)


def gen_sections(todo: dict[str, list[dict]], api_key: str):
    briefs = {k: [_brief(it) for it in v] for k, v in todo.items()}
    guide = {key: desc for key, _, desc in SECTION_DEFS if key in todo}
    prompt = (
        "You are a senior cross-asset strategist writing desk takeaways for fixed-income and credit analysts.\n"
        "Use ONLY the headlines/summaries provided per section. Never invent levels, dates, or numbers. "
        "Be direct and crisp on cause-and-effect with relevant datapoints from the provided items (rates, yields, "
        "spreads/CDS, FX, commodities, equities, macro prints, or ratings when stated).\n"
        "Return ONLY a JSON object whose keys are exactly the section keys below and whose values are plain-text strings.\n"
        "- 'consolidation': 3-4 crisp sentences linking policy expectations, rates/curve, spreads/CDS, FX/commodities, "
        "and equities with relevant datapoints and clear cause-and-effect.\n"
        "- every other section: 2-3 crisp sentences with relevant datapoints and clear cause-and-effect.\n\n"
        f"Section guide: {guide}\n\nInput:\n{briefs}"
    )
    parsed, err = gemini_json(prompt, api_key, max_tokens=3000, read_timeout=60, time_left=time_left)
    if err:
        return {}, err
    if not isinstance(parsed, dict):
        return {}, "Gemini returned non-object JSON for sections"
    return {k: clean_txt(v) for k, v in parsed.items() if k in todo and clean_txt(v)}, None


def gen_policy(todo: dict[str, dict], api_key: str):
    filtered_todo = {
        code: spec for code, spec in todo.items()
        if str(code).upper() not in {"FR", "IT", "ES"}
    }
    if not filtered_todo:
        return {}, None

    payload = {
        code: {"central_bank": spec["cb"], "items": [_brief(it) for it in spec["items"]]}
        for code, spec in filtered_todo.items()
    }
    prompt = (
        "You are a fixed-income and central-bank strategist. For each country/code, analyze the last 15 days of news "
        "to frame (1) policy rate changes/guidance, (2) rate expectations, and (3) inflation/growth context with "
        "relevant datapoints using ONLY the provided items (never invent numbers).\n"
        "Return ONLY a JSON object mapping each code to:\n"
        '{"stance": "HAWKISH" | "DOVISH" | "NEUTRAL", "summary": "2-3 crisp sentences with relevant datapoints"}\n\n'
        f"Input:\n{payload}"
    )
    parsed, err = gemini_json(prompt, api_key, max_tokens=3600, read_timeout=60, time_left=time_left)
    if err:
        return {}, err
    if not isinstance(parsed, dict):
        return {}, "Gemini returned non-object JSON for policy"

    out: dict[str, dict] = {}
    for code in filtered_todo:
        val = parsed.get(code)
        if isinstance(val, dict):
            st = str(val.get("stance") or "NEUTRAL").strip().upper()
            if st not in {"HAWKISH", "DOVISH", "NEUTRAL"}:
                st = "NEUTRAL"
            txt = clean_txt(val.get("summary") or val.get("text"))
            if txt:
                out[code] = {"stance": st, "text": txt}
        elif isinstance(val, str) and clean_txt(val):
            out[code] = {"stance": "NEUTRAL", "text": clean_txt(val)}
    return out, None
  
def update_takeaways(store: dict, api_key: str, now_utc: datetime.datetime, ist_str: str) -> dict:
    """Regenerate only what changed (signature = item ids + importance + window day)."""
    diag = {"sections_regenerated": 0, "policy_regenerated": 0, "errors": []}
    items = store.get("items") or []
    now_ts = int(now_utc.timestamp())
    day = resolve_last_working_day_ist(items, now_utc)
    start_ts = int(datetime.datetime.combine(day, datetime.time.min, tzinfo=IST).timestamp())
    # Include items from the resolved working day forward, plus a 72h backdated session fallback pool
    window_items = [it for it in items if int(it.get("ts_epoch") or 0) >= start_ts]
    fallback_items = [it for it in items if int(it.get("ts_epoch") or 0) >= now_ts - 72 * 3600]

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
      
    tk["window_date"] = day.isoformat()
    tk["window_start_ist"] = datetime.datetime.fromtimestamp(start_ts, tz=IST).strftime("%d %b %Y, %I:%M %p IST")
    tk["updated_ist"] = ist_str
    tk["order"] = [k for k, _, _ in SECTION_DEFS]
    titles = {k: t for k, t, _ in SECTION_DEFS}

    todo: dict[str, list[dict]] = {}
    for key, title, _ in SECTION_DEFS:
        sel = select_section_items(key, window_items, fallback_items=fallback_items)
        sig = sig_of([f"{it['id']}:{it.get('importance')}" for it in sel] + [day.isoformat()]) if sel else "empty:" + day.isoformat()
        if sigs.get(f"sec:{key}") == sig and key in sections:
            continue
        if not sel:
            sections[key] = {"title": title, "text": "No significant updates in the latest working-day window.", "n_items": 0, "updated_ist": ist_str}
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
                sigs.pop(f"sec:{key}", None)
    elif todo:
        diag["errors"].append("takeaway sections skipped (no API key or time budget)")
        for key in todo:
            sigs.pop(f"sec:{key}", None)

    # ---- per-country policy takeaways (one Gemini call per 12 countries; euro members share the ECB text) ----
    pol_cut = now_ts - POLICY_LOOKBACK_DAYS * 86400
    groups: dict[str, dict] = {}
    for code in POLICY_TAKEAWAY_CODES:
        g = "EA" if code in EURO_MEMBER_CODES else code
        if g in groups:
            continue
        cb = CB_BY_CODE.get(g) or CB_BY_CODE.get(code, "")
        sel = _rank([
            it for it in items
            if it.get("country") == g and int(it.get("ts_epoch") or 0) >= pol_cut
            and (
                bool(_tags(it) & {"Policy Rate", "Inflation", "Outlook"})
                or (cb and it.get("bank") == cb)
            )
        ], 6)
        groups[g] = {"cb": cb, "items": sel}
      
    pol_todo: dict[str, dict] = {}
    for g, spec in groups.items():
        sel = spec["items"]
        sig = sig_of([f"{it['id']}:{it.get('importance')}" for it in sel]) if sel else "empty"
        if sigs.get(f"pol:{g}") == sig and g in policy:
            continue
        if sel:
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
                    policy[c] = {"cb": spec["cb"], "text": texts[c], "n_items": len(spec["items"]), "updated_ist": ist_str}
                    sigs[f"pol:{c}"] = sigs[f"pol:{c}"].replace("pending:", "", 1)
                    diag["policy_regenerated"] += 1
                else:
                    sigs.pop(f"pol:{c}", None)
    elif pol_todo:
        for c in pol_todo:
            sigs.pop(f"pol:{c}", None)
    for code in POLICY_TAKEAWAY_CODES:
        if code in EURO_MEMBER_CODES and "EA" in policy:
            policy[code] = dict(policy["EA"], note="ECB (euro-area policy)")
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

    store = load_json_dict(NEWS_HISTORY_FILE, {})
    store.setdefault("meta", {})
    store.setdefault("items", [])
    store.setdefault("pending", [])
    meta = store["meta"]
    rotation = int(meta.get("rotation") or 0) + 1
    meta["rotation"] = rotation

    prune = prune_store(store, now_ts)
    cal_items = build_calendar_items(now_ts, errors)
    cal_stats = upsert_calendar(store, cal_items)

    when, max_age = ("when:7d", 8) if seed else ("when:1d", 2)
    queries = list(CORE_QUERIES)
    if seed:
        queries += ROTATING_QUERIES["A"] + ROTATING_QUERIES["B"]
    else:
        queries += ROTATING_QUERIES["A" if rotation % 2 == 0 else "B"]
    queries = followup_queries(cal_items, now_ts) + queries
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
    cal_stats["drivers_linked"] = link_drivers(store, now_ts)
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
            "queries_run": len(per_query),
            "rss_raw_entries": raw_total,
            "rss_candidates": len(cands),
            "per_query_candidates": per_query,
            "prune": prune,
            "calendar": cal_stats,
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
        f"rejected={tri['rejected']} calendar+{cal_stats['added']} errors={len(errors)}"
    )
    return store


if __name__ == "__main__":
    run()
