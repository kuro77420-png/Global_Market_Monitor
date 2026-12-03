"""
news_engine.py - Scored news classifier + recent-movement summary builder.
Uses rating agency names + rating/credit context words for RATC classification.
"""
import re
from datetime import datetime, timezone
from monitor_spec import (
    ANALYST_NOISE_RE,
    BANK_KEYS,
    COMMODITY_KEYS,
    OUTLOOK_REPORT_RE,
    RATING_AGENCY_RE,
    RATING_CONTEXT_WORDS_RE,
    REGION_SIGNALS,
    SOURCE_TIERS,
    THEME_SIGNALS,
    THEME_TOPIC,
)

TITLE_W, BODY_W = 2.0, 0.8
THEME_MIN = 2.2
REGION_MIN = 2.2

MOVE_RE = re.compile(
    r"\b(jump|surg|rall|fall|fell|drop|slid|slump|climb|rise|rose|gain|tumble|hold|held|cut|hike|"
    r"steady|retreat|extend|soar|sink|slip|edge|ease|widen|narrow)\w*",
    re.I,
)

SUMMARY_SLOTS = {
    "ust_move": dict(theme="UST", region="N.AM", days=3, n=3, group=None),
    "fed_expectations": dict(theme="FED", region="N.AM", days=5, n=3, group=None),
    "g10_policy": dict(theme="G10", region=None, days=10, n=6, group="bank"),
    "commodities": dict(theme="CMDTY", region=None, days=3, n=4, group="commodity"),
    "equities": dict(theme="EQTY", region=None, days=2, n=3, group="region"),
}


def _title(it: dict) -> str:
    return re.sub(r"\s+[-|–—]\s+[^-|–—]{2,40}$", "", (it.get("title") or "").strip())


def _body(it: dict) -> str:
    return (it.get("summary") or it.get("snippet") or it.get("description") or "")[:400]


def _url(it: dict) -> str:
    return it.get("url") or it.get("link") or ""


def _ts(it: dict) -> datetime | None:
    v = it.get("published") or it.get("ts") or it.get("ts_epoch") or it.get("date")
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return datetime.fromtimestamp(v, tz=timezone.utc)
    try:
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def source_tier(name: str | None) -> int:
    n = (name or "").lower()
    for tier, names in SOURCE_TIERS:
        if any(s in n for s in names):
            return tier
    return 3


def _score(patterns, title: str, body: str):
    score, first, hits = 0.0, 10**6, []
    for rx, w in patterns:
        m = rx.search(title)
        if m:
            score += w * TITLE_W
            first = min(first, m.start())
            hits.append(m.group(0))
        else:
            m = rx.search(body)
            if m:
                score += w * BODY_W
                hits.append(m.group(0))
    return score, first, hits


def is_rating_action(title: str, body: str) -> bool:
    """Rating tag requires a rating agency match PLUS rating/credit context words."""
    if ANALYST_NOISE_RE.search(title):
        return False
    combined = f"{title} {body}"
    has_agency = bool(RATING_AGENCY_RE.search(combined))
    has_other_words = bool(RATING_CONTEXT_WORDS_RE.search(combined))
    return has_agency and has_other_words


def classify(item: dict, region_hint: str | None = None) -> dict:
    title, body = _title(item), _body(item)
    why = {}

    themes = {}
    for th, pats in THEME_SIGNALS.items():
        s, first, hits = _score(pats, title, body)
        if s >= THEME_MIN:
            themes[th] = (s, first)
            why[th] = hits
    ranked = sorted(themes, key=lambda t: (-themes[t][0], themes[t][1]))

    if is_rating_action(title, body):
        topic = "RATC"
    elif OUTLOOK_REPORT_RE.search(title):
        topic = "OTLK"
    elif ranked:
        topic = THEME_TOPIC[ranked[0]]
    else:
        topic = "OTH"

    rs = {}
    for reg, pats in REGION_SIGNALS.items():
        s, _, hits = _score(pats, title, body)
        if s:
            rs[reg] = s
            why["R:" + reg] = hits
    if region_hint in REGION_SIGNALS:
        rs[region_hint] = rs.get(region_hint, 0.0) + 1.0

    order = sorted(rs.items(), key=lambda kv: -kv[1])
    region = "OTH"
    if order and order[0][1] >= REGION_MIN:
        region = order[0][0]
        if len(order) > 1 and order[1][1] >= 4 and order[1][1] >= 0.8 * order[0][1]:
            region = "OTH"
        if "CMDTY" in themes and order[0][1] < 6:
            region = "OTH"
        if ranked and ranked[0] == "CMDTY" and region == "N.AM":
            region = "OTH"

    bank = next((k for k, rx in BANK_KEYS.items() if rx.search(title) or rx.search(body)), None)
    cmdty = next((k for k, rx in COMMODITY_KEYS.items() if rx.search(title)), None)
    conf = round(min(1.0, (themes[ranked[0]][0] if ranked else 0.0) / 8.0), 2)
    return {
        "region": region,
        "topic": topic,
        "themes": ranked,
        "bank": bank,
        "commodity": cmdty,
        "confidence": conf,
        "why": why,
    }


def tag_items(items: list[dict], hints: dict[str, str] | None = None) -> list[dict]:
    for it in items:
        it.update({k: v for k, v in classify(it, (hints or {}).get(_url(it))).items() if k != "why"})
    return items


def _norm(t: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", t.lower())) - {"the", "a", "of", "as", "to", "in", "on", "and"}


def _rank(it: dict, now: datetime):
    ts = _ts(it)
    age_h = max(0.0, (now - ts).total_seconds() / 3600.0) if ts else 72.0
    decay = 0.5 ** (age_h / 36.0)
    return (4 - source_tier(it.get("source"))) + 2.0 * decay + (1.0 if MOVE_RE.search(_title(it)) else 0.0), age_h


def _dedupe(cands):
    kept = []
    for sc, it in sorted(cands, key=lambda x: -x[0]):
        toks = _norm(_title(it))
        if all(len(toks & k) / max(1, len(toks | k)) < 0.6 for k in (_norm(_title(x)) for _, x in kept)):
            kept.append((sc, it))
    return kept


def build_summaries(items: list[dict], leads: dict[str, str] | None = None, now: datetime | None = None, summarize_fn=None) -> dict:
    now = now or datetime.now(timezone.utc)
    out = {}
    for slot, cfg in SUMMARY_SLOTS.items():
        cands = []
        for it in items:
            if cfg["theme"] not in (it.get("themes") or []):
                continue
            if cfg["region"] and it.get("region") != cfg["region"]:
                continue
            sc, age_h = _rank(it, now)
            if age_h > cfg["days"] * 24:
                continue
            cands.append((sc, it))
        cands = _dedupe(cands)
        picked = []
        if cfg["group"]:
            seen = set()
            for _, it in cands:
                g = it.get(cfg["group"])
                if g and g not in seen:
                    seen.add(g)
                    picked.append((g, it))
            picked = picked[: cfg["n"]]
        else:
            picked = [(None, it) for _, it in cands[: cfg["n"]]]

        lead = (leads or {}).get(slot, "")
        rows = [
            {
                "label": g,
                "headline": _title(it),
                "source": it.get("source"),
                "url": _url(it),
                "published": it.get("published") or it.get("ts"),
            }
            for g, it in picked
        ]
        if summarize_fn:
            text = summarize_fn(slot, [it for _, it in picked], lead)
        elif rows:
            text = (lead + " " if lead else "") + "; ".join(
                (f"{r['label']}: " if r["label"] else "") + r["headline"]
                for r in rows[: 3 if not cfg["group"] else 6]
            )
        else:
            text = (lead + " " if lead else "") + f"No high-signal headlines in the last {cfg['days']}d."
        out[slot] = {
            "window_days": cfg["days"],
            "asof": now.isoformat(),
            "text": text.strip(),
            "items": rows,
            "sources": [{"name": r["source"], "url": r["url"]} for r in rows],
        }
    return out
