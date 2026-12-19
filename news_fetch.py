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
    FIXED_TRIAGE_BATCHES,
    GEO_RE,
    IST,
    MACRO_FINANCE_RE,
    MAX_RELATED_SOURCES,
    SCHEMA_VERSION,
    WINDOW_RETENTION_DAYS,
    clean_txt,
    commodity_key,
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
    prefilter_and_merge_fetch,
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

START_TS = time.monotonic()
BUDGET_SEC = float(os.environ.get("NEWS_BUDGET_SEC", os.environ.get("MAINT_BUDGET_SEC", "480")))
DEFAULT_MAX_BATCHES = FIXED_TRIAGE_BATCHES
SEED_MAX_BATCHES = 20
RSS_SLEEP_SEC = 0.55
MAX_ENTRIES_PER_QUERY = 50
TAKEAWAY_WINDOW_DAYS = 3
TAKEAWAY_ITEMS_PER_SECTION = 12
POLICY_LOOKBACK_DAYS = 15
POLICY_ITEMS = 10
POLICY_CHUNK = 7
PROMPT_VERSION = "v10"

SPREAD_MODE_CODES = {"DE", "FR", "IT", "ES"}
POLICY_GROUPS: list[tuple[str, str, list[str], str]] = [
    ("NORTH_AMERICA", "North America", ["US", "CA"], "policy"),
    ("EURO_AREA", "Euro Area", ["EU", "DE", "FR", "IT", "ES"], "mixed"),
    ("REST_OF_EUROPE", "Rest of Europe", ["GB", "CH", "SE", "NO"], "policy"),
    ("APAC_DM", "APAC-DM", ["AU", "NZ", "KR", "JP"], "policy"),
    ("APAC_EM", "APAC-EM", ["IN", "CN"], "policy"),
    ("MENA", "MENA", ["AE", "QA", "SA", "KW", "OM", "BH"], "policy"),
    ("LATAM", "LATAM", ["MX", "BR"], "policy"),
]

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


_AGENCIES = "(Moody's OR Fitch OR \"S&P Global Ratings\")"
_GCC = [
    ("SA", "Saudi Arabia"), ("AE", "UAE OR \"United Arab Emirates\" OR Dubai OR \"Abu Dhabi\""),
    ("QA", "Qatar"), ("KW", "Kuwait"), ("OM", "Oman"), ("BH", "Bahrain"),
]
_GCC_TERMS = "(economy OR \"central bank\" OR bonds OR sukuk OR yields OR rating OR inflation OR GDP OR budget OR PMI OR CDS OR spreads)"

CORE_QUERIES: list[tuple[str, str, str]] = [
    ("us_rates", "Fed OR FOMC OR \"Treasury yields\" OR Treasuries OR \"rate cut\" OR \"rate hike\" {W}", "US"),
    ("cb_global", "\"central bank\" OR \"policy rate\" OR \"rate decision\" OR ECB OR \"Bank of England\" OR \"Bank of Japan\" OR RBI {W}", "US"),
    ("eu_uk_bonds", "(Bund OR Gilt OR OAT OR BTP OR \"euro area\" OR \"UK inflation\" OR BoE) yields OR spreads {W}", "US"),
    ("india_macro", "RBI OR \"G-sec\" OR rupee OR \"India inflation\" OR \"India GDP\" OR Sensex OR Nifty {W}", "IN"),
    ("ratings_sov", "sovereign rating OR \"sovereign outlook\" OR downgrade OR upgrade " + _AGENCIES + " {W}", "US"),
    ("gcc_bank_ratings", "(GCC OR Gulf OR Saudi OR UAE OR Qatar OR Kuwait OR Oman OR Bahrain) bank (rating OR downgrade OR upgrade OR outlook OR affirms) " + _AGENCIES + " {W}", "US"),
    ("ratings_agency", _AGENCIES + " (outlook OR report OR \"credit research\" OR banks OR sukuk OR \"sector outlook\") {W}", "US"),
    ("credit_events", "default OR restructuring OR \"credit event\" OR \"bank rescue\" OR \"debt distress\" {W}", "US"),
    ("cds_spreads", "CDS OR \"credit default swaps\" OR \"credit spreads\" OR \"sovereign spreads\" OR \"bond spreads\" {W}", "US"),
    ("gcc_debt_eq", "(Gulf OR GCC) (sukuk OR bonds OR spreads OR CDS OR Tadawul OR Dubai OR \"Abu Dhabi\") {W}", "US"),
    ("commodities_global", "(oil OR Brent OR WTI OR OPEC+ OR gold OR silver OR copper OR \"natural gas\") prices {W}", "US"),
    ("fx", "dollar OR DXY OR yen OR euro OR sterling OR rupee OR yuan currency forex reserves {W}", "US"),
    ("equities", "stocks OR equities Wall Street OR Nasdaq OR Nikkei OR Kospi OR DAX OR FTSE OR \"Euro Stoxx\" {W}", "US"),
    ("macro_data", "CPI OR inflation OR GDP OR payrolls OR PMI OR \"retail sales\" OR \"trade balance\" data {W}", "US"),
    ("macro_news", "\"economic growth\" OR slowdown OR recession OR \"fiscal policy\" OR budget OR \"wage growth\" {W}", "US"),
    ("outlook", "\"global outlook\" OR \"economic outlook\" OR IMF OR OECD OR \"World Bank\" OR \"house view\" {W}", "US"),
    ("geopolitics", "war OR ceasefire OR sanctions OR tariffs OR \"Strait of Hormuz\" OR \"Red Sea\" OR election {W}", "US"),
] + [
    (f"gcc_{code.lower()}", f"{names} {_GCC_TERMS} {{W}}", "US") for code, names in _GCC
]

ROTATING_QUERIES: dict[str, list[tuple[str, str, str]]] = {
    "A": [
        ("t3_cn", "China (PBoC OR yuan OR \"China economy\" OR \"China GDP\" OR \"China inflation\") {W}", "US"),
        ("t3_jp", "Japan (BoJ OR JGB OR yen OR Nikkei OR \"Japan inflation\") {W}", "US"),
        ("t3_kr", "(\"South Korea\" OR \"Bank of Korea\" OR KOSPI OR won) economy OR rates {W}", "US"),
        ("t3_aunz", "(RBA OR RBNZ OR \"Australian dollar\" OR \"New Zealand dollar\" OR ASX) rates OR inflation {W}", "US"),
    ],
    "B": [
        ("t3_ca", "(\"Bank of Canada\" OR \"Canadian dollar\" OR TSX OR \"Canada inflation\") {W}", "US"),
        ("t3_chnose", "(SNB OR \"Swiss franc\" OR \"Norges Bank\" OR Riksbank OR krona OR krone) rates OR inflation {W}", "US"),
        ("t3_ezmembers", "(Germany OR France OR Italy OR Spain) (Bund OR BTP OR OAT OR \"bond spread\" OR inflation OR budget) {W}", "US"),
        ("t3_ltam", "(Brazil OR Mexico) (Selic OR Banxico OR \"central bank\" OR real OR peso OR inflation) {W}", "US"),
        ("t3_egtr", "(Egypt OR Turkey) (\"central bank\" OR lira OR \"Egyptian pound\" OR inflation OR IMF) {W}", "US"),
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
    country = detect_country(title, snippet) or "GLOBAL"
    if country in ("EA", "XM"):
        country = "EU"
    topic = rule_topic(title, snippet)
    tags = rule_tags(title, snippet, topic)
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
        "region": region_of(country, "OTH"),
        "tags": tags,
        "commodity": commodity_key(title),
        "triage_flag": "new",
    }


def is_candidate(it: dict) -> bool:
    title = it["title"]
    if is_blocked_source(it["source"], it["link"], it["domain"]) or is_noise_title(title) or is_structured_rating_noise(title):
        return False
    if not (MACRO_FINANCE_RE.search(title) or GEO_RE.search(title)):
        return False
    return passes_rating_scope(it.get("country") or "", title, it.get("snippet", ""))


def fetch_rss(queries: list[tuple[str, str, str]], when: str, now_ts: int, max_age_days: int, errors: list[str]):
    out: dict[str, dict] = {}
    per_query: dict[str, int] = {}
    raw_total = 0
    min_ts = now_ts - max_age_days * 86400
    backoff = 0.0
    for label, qtpl, edition in queries:
        if time_left() < 150:
            errors.append(f"RSS paused at '{label}': time budget")
            break
        url = rss_url(qtpl.replace("{W}", when), edition)
        try:
            resp = requests.get(url, headers=HEADERS, timeout=(6, 15))
            if resp.status_code == 429:
                backoff = min(12.0, (backoff or 2.0) * 1.8)
                time.sleep(backoff)
                resp = requests.get(url, headers=HEADERS, timeout=(6, 15))
            resp.raise_for_status()
            backoff = max(0.0, backoff - 0.5)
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
        time.sleep(RSS_SLEEP_SEC + backoff * 0.25)
    return list(out.values()), per_query, raw_total


def _tags(it: dict) -> set[str]:
    return set(it.get("tags") or [])


SECTION_DEFS = [
    ("consolidation", "Market Consolidation", "cross-asset wrap combining rates/policy, bonds/spreads, FX, commodities, equities, and top macro/credit/geo catalysts"),
    ("ust", "UST", "US Treasury yields, curve shape, and drivers"),
    ("ust_expectations", "UST Expectations", "Fed policy path, rate expectations, and US inflation/labour/growth data"),
    ("spreads", "Spreads", "sovereign/GCC bond issuance, spreads, CDS, ratings actions, and credit events"),
    ("equity", "Equity", "equity index moves and market wraps"),
    ("commodities", "Commodities", "global oil, gas, gold, silver, copper, and MCX moves"),
    ("currencies", "Currencies", "DXY, majors, INR, and EM/GCC FX moves"),
    ("policy_rates", "Policy Rates", "consolidated global policy-rate moves, guidance, and divergences"),
]

SELECTORS = {
    "ust": lambda it: it.get("country") == "US" and it.get("topic") == "BOND" and bool(_tags(it) & {"Yields", "Curve"}),
    "ust_expectations": lambda it: it.get("country") == "US" and (it.get("topic") == "RATE" or bool(_tags(it) & {"Inflation", "Labour", "Growth"})),
    "spreads": lambda it: it.get("topic") in {"BOND", "CRED"} and bool(_tags(it) & {"Spreads", "CDS", "Sukuk/Issuance", "Sovereign Rating", "Default/Distress"}),
    "equity": lambda it: it.get("topic") == "EQTY",
    "commodities": lambda it: it.get("topic") == "CMDY" or bool(it.get("commodity")),
    "currencies": lambda it: it.get("topic") == "CRCY",
    "policy_rates": lambda it: it.get("topic") == "RATE" and it.get("country") != "US",
}


def usable_for_summary(it: dict) -> bool:
    return it.get("origin") != "calendar" and bool(it.get("summarized")) and bool(clean_txt(it.get("summary"))) and not is_corporate_item(it)


def _brief(it: dict) -> dict:
    return {
        "headline": it.get("title", "")[:180],
        "summary": clean_txt(it.get("summary"))[:420],
        "country": it.get("country"),
        "published_ist": it.get("published_ist"),
        "event_date": it.get("event_date") or "",
        "tier": it.get("tier") or source_tier(it.get("source"), it.get("domain", "")),
        "corr": int(it.get("corr") or 0),
        "importance": it.get("importance"),
    }


def _rank(items: list[dict], n: int) -> list[dict]:
    return sorted(items, key=lambda x: (-int(x.get("importance") or 2), int(x.get("tier") or 3), -int(x.get("ts_epoch") or 0)))[:n]


def _sources(items: list[dict], n: int = MAX_RELATED_SOURCES) -> list[dict]:
    return [
        {"title": clean_txt(it.get("title"))[:160], "source": clean_txt(it.get("source")), "link": clean_txt(it.get("link")), "when": it.get("published_ist")}
        for it in items[:n] if clean_txt(it.get("link"))
    ]


def select_section_items(key: str, pool: list[dict]) -> list[dict]:
    if key == "consolidation":
        picked: dict[str, dict] = {}
        for topic in FEED_TOPICS:
            for it in _rank([x for x in pool if x.get("topic") == topic and int(x.get("importance") or 2) >= 2], 4):
                picked[it["id"]] = it
        return _rank(list(picked.values()), 26)
    return _rank([x for x in pool if SELECTORS[key](x)], TAKEAWAY_ITEMS_PER_SECTION)


DATE_TRUTH_RULES = (
    "DATE ACCURACY: Separate article publish date from actual event date. Use dd-mmm ONLY when the item explicitly states "
    "the meeting/decision/effective date (never infer from 'today'/'yesterday' or copy published_ist). Use mmm-yy for data releases. "
    "Use standard abbreviations (CPI, Inflation, GDP, PMI, FOMC, ECB, RBI, BoE, BoJ, UST, CDS, OAS, FX) and plain English. "
    "Prioritize higher-tier / corroborated / newest items on conflicts. No bullets, no source names, no URLs."
)


def gen_sections(todo: dict[str, list[dict]], api_key: str):
    briefs = {k: [_brief(it) for it in v] for k, v in todo.items()}
    guide = {key: desc for key, _, desc in SECTION_DEFS if key in todo}
    prompt = (
        f"Write crisp cross-asset desk takeaways from the last {TAKEAWAY_WINDOW_DAYS} days.\n"
        f"{DATE_TRUTH_RULES}\n"
        "Return ONLY JSON mapping section keys to plain-text strings.\n"
        "- 'consolidation': 3 sentences (max 75 words) covering policy/rates, bonds/spreads/FX/commodities/equities, and top catalyst.\n"
        "- 'policy_rates': 3 sentences (max 75 words) synthesizing the latest policy moves by sovereign significance & recency.\n"
        "- others: 2 sentences (max 45 words).\n\n"
        f"Guide: {guide}\n\nInput: {briefs}"
    )
    parsed, err = gemini_json(prompt, api_key, max_tokens=3000, read_timeout=60, time_left=time_left)
    if err or not isinstance(parsed, dict):
        return {}, err or "Non-object JSON"
    return {k: clean_txt(v) for k, v in parsed.items() if k in todo and clean_txt(v)}, None


def gen_policy_groups(todo: dict[str, dict], api_key: str):
    payload = {
        gid: {"label": spec["label"], "codes": spec["codes"], "mode": spec["mode"], "items": [_brief(it) for it in spec["items"]]}
        for gid, spec in todo.items()
    }
    prompt = (
        f"Write consolidated regional policy expectations from the last {POLICY_LOOKBACK_DAYS} days.\n"
        f"{DATE_TRUTH_RULES}\n"
        "For each group, write 3 to 4 crisp sentences (max 95 words) summarizing the group as a whole (do NOT repeat the rates table). "
        "For EURO_AREA, cover EU/ECB policy rate/guidance and DE/FR/IT/ES yield/spread/inflation context. "
        "Return ONLY JSON: {\"GROUP_ID\": {\"stance\": \"HAWKISH\"|\"DOVISH\"|\"NEUTRAL\"|\"MIXED\", \"summary\": \"...\"}}\n\n"
        f"Input: {payload}"
    )
    parsed, err = gemini_json(prompt, api_key, max_tokens=3200, read_timeout=60, time_left=time_left)
    if err or not isinstance(parsed, dict):
        return {}, err or "Non-object JSON"
    out = {}
    for gid in todo:
        val = parsed.get(gid)
        if isinstance(val, dict) and clean_txt(val.get("summary")):
            st = str(val.get("stance") or "NEUTRAL").upper()
            if st not in {"HAWKISH", "DOVISH", "NEUTRAL", "MIXED"}:
                st = "NEUTRAL"
            out[gid] = {"stance": st, "text": clean_txt(val.get("summary"))}
    return out, None


def update_takeaways(store: dict, api_key: str, now_utc: datetime.datetime, ist_str: str) -> dict:
    diag = {"sections_regenerated": 0, "policy_groups_regenerated": 0, "errors": []}
    now_ts = int(now_utc.timestamp())
    items = [it for it in (store.get("items") or []) if usable_for_summary(it)]
    window_items = [it for it in items if int(it.get("ts_epoch") or 0) >= now_ts - TAKEAWAY_WINDOW_DAYS * 86400]

    tk = store.setdefault("takeaways", {})
    sections = tk.setdefault("sections", {})
    policy_groups = tk.setdefault("policy_groups", {})
    sigs = store.setdefault("takeaway_sigs", {})

    tk["window_date"] = now_utc.astimezone(IST).date().isoformat()
    tk["window_days"] = TAKEAWAY_WINDOW_DAYS
    tk["updated_ist"] = ist_str
    tk["order"] = [k for k, _, _ in SECTION_DEFS]
    titles = {k: t for k, t, _ in SECTION_DEFS}

    todo = {}
    for key, title, _ in SECTION_DEFS:
        sel = select_section_items(key, window_items)
        sig = sig_of([f"{it['id']}:{it.get('importance')}:{it.get('ts_epoch')}" for it in sel] + [PROMPT_VERSION]) if sel else f"empty:{PROMPT_VERSION}"
        if sigs.get(f"sec:{key}") == sig and key in sections:
            continue
        if not sel:
            sections[key] = {"title": title, "text": f"No significant updates in the last {TAKEAWAY_WINDOW_DAYS} days.", "n_items": 0, "updated_ist": ist_str}
            sigs[f"sec:{key}"] = sig
            continue
        todo[key] = sel
        sigs[f"sec:{key}"] = "pending:" + sig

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

    pol_cut = now_ts - POLICY_LOOKBACK_DAYS * 86400
    pool15 = [it for it in items if int(it.get("ts_epoch") or 0) >= pol_cut]
    group_specs = {}
    missing_codes = []
    for gid, label, codes, mode in POLICY_GROUPS:
        sel = _rank([it for it in pool15 if it.get("country") in set(codes) and (it.get("topic") in {"RATE", "BOND", "CRED", "MACRO"} or it.get("bank") in set(CB_BY_CODE.values()))], POLICY_ITEMS)
        if not sel:
            policy_groups.pop(gid, None)
            missing_codes.append(label)
            continue
        group_specs[gid] = {"label": label, "codes": codes, "mode": mode, "items": sel}

    pol_todo = {}
    for gid, spec in group_specs.items():
        sig = sig_of([f"{it['id']}:{it.get('importance')}:{it.get('ts_epoch')}" for it in spec["items"]] + [PROMPT_VERSION, spec["mode"]])
        if sigs.get(f"polg:{gid}") == sig and gid in policy_groups:
            continue
        pol_todo[gid] = spec
        sigs[f"polg:{gid}"] = "pending:" + sig

    if pol_todo and api_key:
        gids = list(pol_todo)
        for i in range(0, len(gids), POLICY_CHUNK):
            if time_left() < 45:
                break
            chunk = {g: pol_todo[g] for g in gids[i : i + POLICY_CHUNK]}
            texts, err = gen_policy_groups(chunk, api_key)
            if err:
                diag["errors"].append(f"policy groups: {err}")
            for g, spec in chunk.items():
                if g in texts:
                    policy_groups[g] = {
                        "label": spec["label"], "codes": spec["codes"], "mode": spec["mode"],
                        "stance": texts[g]["stance"], "text": texts[g]["text"],
                        "n_items": len(spec["items"]), "updated_ist": ist_str,
                        "sources": _sources(spec["items"]),
                    }
                    sigs[f"polg:{g}"] = sigs[f"polg:{g}"].replace("pending:", "", 1)
                    diag["policy_groups_regenerated"] += 1
                else:
                    sigs.pop(f"polg:{g}", None)

    tk["policy_missing"] = missing_codes
    for k in [k for k, v in sigs.items() if isinstance(v, str) and v.startswith("pending:")]:
        sigs.pop(k, None)
    return diag


def run() -> dict:
    seed = os.environ.get("SEED_HISTORY", "false").strip().lower() in ("1", "true", "yes")
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    now_ts = int(now_utc.timestamp())
    ist_str = now_utc.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST")
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    errors: list[str] = []

    overwrite = seed and os.environ.get("OVERWRITE_ON_SEED", "true").strip().lower() in ("1", "true", "yes")
    store = {"meta": {}, "items": [], "pending": [], "rejected": [], "takeaways": {}, "takeaway_sigs": {}} if overwrite else load_json_dict(NEWS_HISTORY_FILE, {})
    store.setdefault("meta", {})
    store.setdefault("items", [])
    store.setdefault("pending", [])
    meta = store["meta"]
    rotation = int(meta.get("rotation") or 0) + 1
    meta["rotation"] = rotation

    prune = prune_store(store, now_ts)

    when, max_age = ("when:7d", 8) if seed else ("when:1d", 2)
    queries = list(CORE_QUERIES) + (ROTATING_QUERIES["A"] + ROTATING_QUERIES["B"] if seed else ROTATING_QUERIES["A" if rotation % 2 == 0 else "B"])
    cands, per_query, raw_total = fetch_rss(queries, when, now_ts, max_age, errors)
    accepted, pre = prefilter_and_merge_fetch(cands, store, now_ts)
    for c in accepted:
        c["queued_ts"] = now_ts
        store["pending"].append(c)

    max_batches = int(os.environ.get("MAX_BATCHES", "0") or 0) or (SEED_MAX_BATCHES if seed else DEFAULT_MAX_BATCHES)
    tri = triage_and_dedupe(store, api_key, max_batches, now_ts, time_left=time_left, retag_days=14 if seed else 0)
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
            "seed_history": seed, "queries_run": len(per_query), "rss_raw_entries": raw_total,
            "rss_candidates": len(cands), "per_query_candidates": per_query, "prune": prune,
            "prefilter": pre, "triage": tri, "takeaways": tk, "errors": errors,
            "elapsed_sec": round(time.monotonic() - START_TS, 1),
        },
    })
    save_json_dict(NEWS_HISTORY_FILE, store)
    return store


if __name__ == "__main__":
    run()
