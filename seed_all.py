"""
Global Market Monitor - Historical Seeder (seed_all.py)
1. Rebuilds/backfills 2Y (730d) market history for FRED & Yahoo Finance.
2. Safely merges/backfills 3M (92d) News & Economic Calendar WITHOUT wiping
   existing historical records in news_history.json or bq_history.json.
"""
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

import monitor_spec as spec

IST = ZoneInfo("Asia/Kolkata")
START_TS = time.monotonic()
SCRIPT_BUDGET_SEC = 780.0  # 13 min safety buffer inside 15-min workflow

FRED_HISTORY_FILE = "Fred_history.json"
YF_HISTORY_FILE = "yf_history.json"
BQ_HISTORY_FILE = "bq_history.json"
NEWS_HISTORY_FILE = "news_history.json"

FRED_OBS_URL = "https://api.stlouisfed.org/fred/series/observations"
FRED_SLEEP_SEC = 0.30
YF_SLEEP_SEC = 0.25

RSS_SLEEP_RANGE = (1.5, 2.5)
MAX_ITEMS_PER_QUERY = 30

GEMINI_MODEL = "gemini-3.5-flash-lite"
GEMINI_URL = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
GEMINI_BATCH_SIZE = 10
GEMINI_BATCH_SLEEP_SEC = 4.0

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
    txt = re.sub(r"[a-z0-9]{32}", "[redacted-key]", txt)
    return txt[:240]


def time_left() -> float:
    return SCRIPT_BUDGET_SEC - (time.monotonic() - START_TS)


def load_json(path: str, fallback: dict) -> dict:
    if not os.path.exists(path):
        return json.loads(json.dumps(fallback))
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else json.loads(json.dumps(fallback))
    except Exception:
        return json.loads(json.dumps(fallback))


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


def source_tier(source: str) -> int:
    s = (source or "").lower()
    if any(b in s for b in spec.SOURCE_BLOCK):
        return 99
    for tier, names in spec.SOURCE_TIERS:
        if any(n in s for n in names):
            return tier
    return 3


def normalize_region_code(raw: str) -> str:
    up = str(raw or "").strip().upper()
    return spec.LEGACY_REGION_MAP.get(up, up if up in spec.NEWS_REGIONS and up != "ALL" else "OTH")


def normalize_topic_code(raw: str) -> str:
    up = str(raw or "").strip().upper()
    return spec.LEGACY_TOPIC_MAP.get(up, up if up in spec.NEWS_TOPICS and up != "ALL" else "OTH")


def infer_region(hay: str, fallback: str) -> str:
    h = hay.lower()
    for reg_code, kws in spec.REGION_RULES:
        if any(k in h for k in kws):
            return reg_code
    return normalize_region_code(fallback)


def detect_topic(hay: str, title: str, fallback: str) -> str:
    if spec.OUTLOOK_REPORT_RE.search(title) or spec.OUTLOOK_REPORT_RE.search(hay):
        return "OTLK"
    if spec.RATING_ACTION_RE.search(title) or spec.RATING_ACTION_RE.search(hay):
        return "RATC"
    h = hay.lower()
    for top_code, kws in spec.TOPIC_RULES:
        if any(k in h for k in kws):
            return top_code
    return normalize_topic_code(fallback)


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


def seed_fred_2y(now_utc: datetime.datetime, ist_str: str) -> dict:
    fetch_start_iso = (now_utc.date() - datetime.timedelta(days=spec.MARKET_RETENTION_DAYS + 15)).isoformat()
    prune_cutoff_iso = (now_utc.date() - datetime.timedelta(days=spec.MARKET_RETENTION_DAYS)).isoformat()
    end_iso = now_utc.date().isoformat()

    api_key = os.environ.get("FRED_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("Missing FRED_API_KEY environment variable.")

    all_series_tasks = []
    for grp, mapping in spec.FRED_GROUPS.items():
        for lbl, sid in mapping.items():
            all_series_tasks.append((grp, lbl, sid))
    for key_name, sid, lbl, _parent in spec.CREDIT_OAS_SPEC:
        all_series_tasks.append(("credit", key_name, sid))

    series_out = {}
    ok_count = 0
    errors = []

    for grp, lbl, sid in all_series_tasks:
        if time_left() < 60:
            errors.append(f"FRED stopped at {sid} due to budget")
            break
        obs_map = {}
        try:
            resp = requests.get(
                FRED_OBS_URL,
                params={
                    "series_id": sid,
                    "api_key": api_key,
                    "file_type": "json",
                    "observation_start": fetch_start_iso,
                    "observation_end": end_iso,
                },
                headers={"User-Agent": HTTP_HEADERS["User-Agent"], "Accept": "application/json"},
                timeout=(5, 15),
            )
            resp.raise_for_status()
            for row in resp.json().get("observations") or []:
                dt = str(row.get("date") or "").strip()
                val = str(row.get("value") or "").strip()
                if dt < prune_cutoff_iso or val in (".", "", "NaN", "None"):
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
            "group": grp,
            "label": lbl,
            "observations": dict(sorted(obs_map.items())),
        }
        time.sleep(FRED_SLEEP_SEC)

    store = {
        "meta": {
            "schema_version": 3,
            "source": "fred",
            "mode": "seed_2y",
            "retention_days": spec.MARKET_RETENTION_DAYS,
            "start_date": prune_cutoff_iso,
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
    print(f"[SEED FRED] {ok_count}/{len(all_series_tasks)} series seeded ({len(errors)} errors)", flush=True)
    return store


def seed_yf_2y(now_utc: datetime.datetime, ist_str: str) -> dict:
    prune_cutoff_iso = (now_utc.date() - datetime.timedelta(days=spec.MARKET_RETENTION_DAYS)).isoformat()
    end_iso = (now_utc.date() + datetime.timedelta(days=1)).isoformat()

    tickers_out = {}
    ok_count = 0
    errors = []

    for cat, items in spec.YF_ASSETS.items():
        for sym, name, detail, region in items:
            if time_left() < 45:
                errors.append(f"YF stopped at {sym} due to budget")
                break
            p_map = {}
            try:
                df = yf.download(
                    sym,
                    start=prune_cutoff_iso,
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
                        if d_str >= prune_cutoff_iso and val is not None and str(val) not in ("nan", "NaN"):
                            p_map[d_str] = float(val)
                ok_count += 1
            except Exception as exc:
                errors.append(f"{sym}: {sanitize_err(exc)}")
            tickers_out[sym] = {
                "name": name,
                "category": cat,
                "detail": detail,
                "region": region,
                "prices": dict(sorted(p_map.items())),
            }
            time.sleep(YF_SLEEP_SEC)

    store = {
        "meta": {
            "schema_version": 3,
            "source": "yahoo_finance",
            "mode": "seed_2y",
            "retention_days": spec.MARKET_RETENTION_DAYS,
            "start_date": prune_cutoff_iso,
            "created_at_ist": ist_str,
            "last_updated_ist": ist_str,
            "tickers_ok": ok_count,
            "errors_count": len(errors),
            "errors": errors,
        },
        "tickers": tickers_out,
    }
    save_json(YF_HISTORY_FILE, store)
    print(f"[SEED YF] {ok_count} tickers seeded ({len(errors)} errors)", flush=True)
    return store


def parse_cal_date_ist(date_ist_str: str) -> datetime.datetime | None:
    d_part = str(date_ist_str or "").split(",")[0].strip()
    for fmt in ("%d %b %Y", "%d %B %Y", "%Y-%m-%d"):
        try:
            return datetime.datetime.strptime(d_part, fmt).replace(tzinfo=IST)
        except ValueError:
            continue
    return None


def seed_bq_merge_3m(now_utc: datetime.datetime, ist_str: str) -> dict:
    now_ist = now_utc.astimezone(IST)
    today_ist = now_ist.date()
    cutoff_3m = today_ist - datetime.timedelta(days=spec.WINDOW_RETENTION_DAYS)

    existing = load_json(BQ_HISTORY_FILE, {"meta": {}, "events": {}})
    events_map = {}
    for k, v in (existing.get("events") or {}).items():
        if not isinstance(v, dict):
            continue
        pdt = parse_cal_date_ist(v.get("date_ist", ""))
        if pdt and pdt.date() < cutoff_3m:
            continue
        events_map[k] = v

    ff_added = 0
    for url in spec.FF_URLS:
        try:
            r = requests.get(url, headers={"User-Agent": HTTP_HEADERS["User-Agent"]}, timeout=(6, 15))
            r.raise_for_status()
            rows = r.json() if isinstance(r.json(), list) else []
            for row in rows:
                ccy = str(row.get("country") or "").upper()
                reg = spec.FF_CURRENCY_REGION.get(ccy)
                title = clean_html_text(row.get("title", ""))
                if not reg or not title:
                    continue
                if reg not in ("US", "INDIA", "GCC") and not spec.CB_RATE_RE.search(title):
                    continue
                raw_dt = str(row.get("date") or "").strip()
                try:
                    dt_obj = datetime.datetime.fromisoformat(raw_dt).astimezone(IST)
                except Exception:
                    continue
                if dt_obj.date() < cutoff_3m:
                    continue
                dt_label = dt_obj.strftime("%d %b %Y, %I:%M %p IST")
                d_only = dt_obj.strftime("%d %b %Y")
                bucket = "recent" if dt_obj <= now_ist else "upcoming"
                ev_id = f"{d_only}|{reg}|{title}"
                old = events_map.get(ev_id, {})
                act = clean_html_text(row.get("actual", "")) or old.get("actual", "--") or "--"
                fc = clean_html_text(row.get("forecast", "")) or old.get("forecast", "--") or "--"
                pr = clean_html_text(row.get("previous", "")) or old.get("prior", "--") or "--"
                events_map[ev_id] = {
                    "date_ist": dt_label,
                    "region": reg,
                    "indicator": title,
                    "actual": act,
                    "forecast": fc,
                    "prior": pr,
                    "bucket": bucket,
                    "updated_ist": ist_str,
                }
                ff_added += 1
        except Exception:
            pass

    store = {
        "meta": {
            "schema_version": 3,
            "source": "biquote+ff",
            "mode": "merge_seed_3m",
            "retention_days": spec.WINDOW_RETENTION_DAYS,
            "window_start_ist": cutoff_3m.isoformat(),
            "window_end_ist": today_ist.isoformat(),
            "created_at_ist": existing.get("meta", {}).get("created_at_ist") or ist_str,
            "last_updated_ist": ist_str,
            "total_events": len(events_map),
        },
        "events": events_map,
    }
    save_json(BQ_HISTORY_FILE, store)
    print(f"[SEED BQ] Merged {ff_added} feed events; total retained (92d) = {len(events_map)}", flush=True)
    return store


def fetch_rss_query_3m(reg_hint: str, top_hint: str, base_q: str, cutoff_utc: datetime.datetime, now_utc: datetime.datetime) -> list[dict]:
    query = f"{base_q} when:{spec.WINDOW_RETENTION_DAYS}d"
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
        tier = source_tier(source)
        if tier >= 99 or len(title) < 18 or spec.EXCLUDE_TITLE_RE.search(title):
            continue

        snippet = extract_real_snippet(title, source, entry)
        hay = f"{title} {snippet}"
        matches = len(spec.MACRO_FINANCE_RE.findall(hay))
        if matches == 0:
            continue

        link = normalize_link(getattr(entry, "link", ""))
        clean_title = re.sub(r"\s+", " ", title.lower().strip())
        uid = link or f"{clean_title}|{int(dt.timestamp())}"
        filtered.append({
            "score": matches + (3 - min(tier, 3)),
            "tier": tier,
            "id": uid,
            "region": infer_region(hay, reg_hint),
            "topic": detect_topic(hay, title, top_hint),
            "importance": 3 if tier == 1 else 2,
            "title": title,
            "snippet": snippet,
            "summary": "",
            "summarized": False,
            "source": source,
            "published_ist": dt.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST"),
            "ts_epoch": int(dt.timestamp()),
            "link": link,
        })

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
        "You are an institutional fixed-income, sovereign credit, and macro research analyst.
"
        "Note on FX/Commodity tickers: XAU/USD is Gold and XAG/USD is Silver.
"
        "Evaluate each item and return ONLY a valid JSON array (no markdown fences).
"
        "Rules per object:
"
        "- idx: exact integer index from input
"
        "- keep: boolean. Set true ONLY for central banks, rates/yields, sovereign/corporate credit, OAS/spreads, "
        "sukuk, ratings, macro prints (CPI/PCE/GDP/jobs/PMI), FX, oil/bullion/commodities, equities, or outlook/research reports. "
        "Set false for retail stock picks, celebrity/sports/lifestyle, or duplicate coverage.
"
        "- region: one of ["N.AM", "MENA", "EURO", "APAC", "L.AM", "OTH"]
"
        "- topic: one of ["MACRO", "FICC", "RATC", "EQTY", "OTLK", "OTH"] where:
"
        "  * FICC = Fixed Income, Interest Rates, Currencies (FX), and Commodities (including XAU/USD Gold, XAG/USD Silver, oil, copper)
"
        "  * RATC = Credit ratings, rating actions (downgrade/upgrade/affirmation/outlook change by Moody's, Fitch, S&P, etc.)
"
        "  * OTLK = Global/macro/fixed-income/credit outlook articles, 2026/2027 house views, and research reports
"
        "  * MACRO = Economic data prints (CPI, PCE, GDP, jobs, PMI, fiscal budgets)
"
        "  * EQTY = Equities and stock indices
"
        "- importance: integer 1 to 3 (3 = central bank decision, rating action, major macro print, systemic bank event; 2 = actionable market/credit/commodity/outlook item; 1 = minor chatter)
"
        "- summary: if keep is true, write 2 crisp sentences grounded strictly in the provided title, source, and snippet "
        "(do NOT invent numbers or facts not in the input; remember XAU/USD = Gold and XAG/USD = Silver). If keep is false, set summary to "".

"
        f"Items:
{json.dumps(payload_items, ensure_ascii=False)}"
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


def seed_news_merge_3m(now_utc: datetime.datetime, ist_str: str) -> dict:
    cutoff_utc = now_utc - datetime.timedelta(days=spec.WINDOW_RETENTION_DAYS)
    cutoff_ts = int(cutoff_utc.timestamp())
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not gemini_key:
        raise RuntimeError("Missing GEMINI_API_KEY environment variable.")

    existing_store = load_json(NEWS_HISTORY_FILE, {"meta": {}, "items": []})
    kept_items: list[dict] = []
    seen_ids: set[str] = set()
    seen_links: set[str] = set()
    seen_tokens: list[set[str]] = []

    for it in existing_store.get("items") or []:
        if not isinstance(it, dict) or int(it.get("ts_epoch") or 0) < cutoff_ts:
            continue
        if source_tier(it.get("source", "")) >= 99:
            continue
        it["region"] = normalize_region_code(it.get("region", ""))
        it["topic"] = detect_topic(f"{it.get('title', '')} {it.get('summary', '')}", it.get("title", ""), it.get("topic", ""))
        it.setdefault("importance", 2)
        it.setdefault("tier", source_tier(it.get("source", "")))
        uid = str(it.get("id") or normalize_link(it.get("link", ""))).strip()
        lk = normalize_link(it.get("link", ""))
        if uid in seen_ids or (lk and lk in seen_links):
            continue
        seen_ids.add(uid)
        if lk:
            seen_links.add(lk)
        seen_tokens.append(title_tokens(it.get("title", "")))
        kept_items.append(it)

    errors = []
    candidates: list[dict] = []

    for q_idx, (reg_hint, top_hint, base_q) in enumerate(spec.NEWS_QUERIES):
        if time_left() < 90:
            errors.append(f"RSS stopped at {reg_hint}/{top_hint} due to budget")
            break
        if q_idx > 0:
            time.sleep(random.uniform(*RSS_SLEEP_RANGE))
        try:
            q_items = fetch_rss_query_3m(reg_hint, top_hint, base_q, cutoff_utc, now_utc)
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
            errors.append(f"RSS {reg_hint}/{top_hint}: {sanitize_err(exc)}")
            if "429" in str(exc):
                time.sleep(5.0)

    dropped_cnt = 0
    newly_kept = 0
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
            for item in batch:
                item["summary"] = item.get("snippet", "")
                kept_items.append(item)
            continue

        for idx, item in enumerate(batch):
            dec = decisions.get(idx)
            if not dec:
                item["summary"] = item.get("snippet", "")
                kept_items.append(item)
                continue
            if dec.get("keep") is False:
                dropped_cnt += 1
                continue
            item["region"] = normalize_region_code(dec.get("region") or item["region"])
            raw_top = dec.get("topic") or item["topic"]
            item["topic"] = detect_topic(item["title"], item["title"], raw_top)
            imp = dec.get("importance")
            if isinstance(imp, int) and 1 <= imp <= 3:
                item["importance"] = imp
            summ = clean_html_text(dec.get("summary", ""))
            item["summary"] = summ if summ else item.get("snippet", "")
            item["summarized"] = bool(summ)
            kept_items.append(item)
            newly_kept += 1

    kept_items.sort(key=lambda x: -int(x.get("ts_epoch") or 0))
    store = {
        "meta": {
            "schema_version": 3,
            "source": "news",
            "mode": "merge_seed_3m",
            "retention_days": spec.WINDOW_RETENTION_DAYS,
            "gemini_model": GEMINI_MODEL,
            "created_at_ist": existing_store.get("meta", {}).get("created_at_ist") or ist_str,
            "last_updated_ist": ist_str,
            "candidates_evaluated": len(candidates),
            "newly_kept_count": newly_kept,
            "dropped_count": dropped_cnt,
            "total_items": len(kept_items),
            "errors_count": len(errors),
            "errors": errors,
        },
        "items": kept_items,
    }
    save_json(NEWS_HISTORY_FILE, store)
    print(f"[SEED NEWS] +{newly_kept} new, {dropped_cnt} dropped, total retained (92d) = {len(kept_items)}", flush=True)
    return store


def main() -> None:
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    ist_str = now_utc.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST")

    seed_fred_2y(now_utc, ist_str)
    seed_yf_2y(now_utc, ist_str)
    seed_bq_merge_3m(now_utc, ist_str)
    seed_news_merge_3m(now_utc, ist_str)

    print(f"Historical seed complete in {round(time.monotonic() - START_TS, 1)}s.", flush=True)


if __name__ == "__main__":
    main()
