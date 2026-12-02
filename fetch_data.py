"""
Global Market Monitor - Incremental Updater & Lean data.json Builder (fetch_data.py)
Imports all taxonomy, series, retention, and calendar definitions from monitor_spec.py.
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
SCRIPT_BUDGET_SEC = 480.0  # 8-minute budget inside 10-minute workflow

FRED_HISTORY_FILE = "Fred_history.json"
YF_HISTORY_FILE = "yf_history.json"
BQ_HISTORY_FILE = "bq_history.json"
NEWS_HISTORY_FILE = "news_history.json"
DATA_OUT_FILE = "data.json"

FRED_OBS_URL = "https://api.stlouisfed.org/fred/series/observations"
FRED_SLEEP_SEC = 0.22
YF_SLEEP_SEC = 0.15

RSS_SLEEP_RANGE = (1.2, 2.1)
MAX_ITEMS_PER_QUERY = 25

GEMINI_MODEL = "gemini-3.5-flash-lite"
GEMINI_URL = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
GEMINI_BATCH_SIZE = 10
GEMINI_BATCH_SLEEP_SEC = 3.5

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


def format_month_label(iso_str: str) -> str:
    if not iso_str or len(iso_str) < 7:
        return iso_str or "--"
    try:
        dt = datetime.date.fromisoformat(iso_str[:10])
        return dt.strftime("%b %Y")
    except ValueError:
        return iso_str


def prune_date_map(by_date: dict, cutoff_iso: str) -> dict:
    cleaned = {}
    for dt_str, val in (by_date or {}).items():
        if not isinstance(dt_str, str) or dt_str < cutoff_iso:
            continue
        try:
            datetime.date.fromisoformat(dt_str)
            cleaned[dt_str] = float(val)
        except (ValueError, TypeError):
            continue
    return dict(sorted(cleaned.items()))


def compute_changes_from_map(by_date: dict, is_bps_diff: bool = False, is_pct_return: bool = False, monthly_label: bool = False) -> dict:
    ordered = sorted((k, float(v)) for k, v in (by_date or {}).items())
    if not ordered:
        return {"latest": None, "as_of": None, "as_of_label": "--"}

    latest_dt_str, latest_val = ordered[-1]
    latest_dt = datetime.date.fromisoformat(latest_dt_str)

    def val_on_or_before(target_days: int) -> float | None:
        cutoff = latest_dt - datetime.timedelta(days=target_days)
        candidates = [v for d, v in ordered if datetime.date.fromisoformat(d) <= cutoff]
        return candidates[-1] if candidates else None

    prior_1d = ordered[-2][1] if len(ordered) >= 2 else None

    def delta(ref: float | None) -> float | None:
        if ref is None:
            return None
        if is_pct_return:
            return round(((latest_val - ref) / ref) * 100.0, 2) if ref else None
        if is_bps_diff:
            return round((latest_val - ref) * 100.0, 1)
        return round(latest_val - ref, 4)

    disp_latest = round(latest_val * 100.0, 1) if is_bps_diff else round(latest_val, 4)
    disp_prior = round(prior_1d * 100.0, 1) if (is_bps_diff and prior_1d is not None) else (round(prior_1d, 4) if prior_1d is not None else None)
    lbl = format_month_label(latest_dt_str) if monthly_label else latest_dt_str

    out = {
        "latest": disp_latest,
        "prior_1d": disp_prior,
        "as_of": latest_dt_str,
        "as_of_label": lbl,
    }
    if is_pct_return:
        out.update({
            "pct_1d": delta(prior_1d),
            "pct_1w": delta(val_on_or_before(7)),
            "pct_1m": delta(val_on_or_before(30)),
            "pct_3m": delta(val_on_or_before(91)),
            "pct_1y": delta(val_on_or_before(365)),
        })
    else:
        out.update({
            "chg_1d": delta(prior_1d),
            "chg_1w": delta(val_on_or_before(7)),
            "chg_1m": delta(val_on_or_before(30)),
            "chg_3m": delta(val_on_or_before(91)),
            "chg_1y": delta(val_on_or_before(365)),
        })
    return out


def update_fred_history(now_utc: datetime.datetime, ist_str: str, errors: list[str]) -> tuple[dict, int]:
    cutoff_iso = (now_utc.date() - datetime.timedelta(days=spec.MARKET_RETENTION_DAYS)).isoformat()
    obs_start_iso = (now_utc.date() - datetime.timedelta(days=spec.MARKET_LOOKBACK_DAYS)).isoformat()
    obs_end_iso = now_utc.date().isoformat()

    fred_store = load_json_dict(FRED_HISTORY_FILE, {
        "meta": {"schema_version": 2, "source": "fred", "created_at_ist": ist_str, "last_updated_ist": ist_str, "window_days": spec.MARKET_RETENTION_DAYS},
        "series": {},
    })
    fred_store.setdefault("meta", {})
    fred_store["meta"]["schema_version"] = 2
    fred_store["meta"]["window_days"] = spec.MARKET_RETENTION_DAYS
    series_map = fred_store.setdefault("series", {})

    all_series_tasks = []
    for grp, mapping in spec.FRED_GROUPS.items():
        for lbl, sid in mapping.items():
            all_series_tasks.append((grp, lbl, sid))
    for key_name, sid, lbl, _parent in spec.CREDIT_OAS_SPEC:
        all_series_tasks.append(("credit", key_name, sid))

    api_key = os.environ.get("FRED_API_KEY", "").strip()
    ok_count = 0

    if not api_key:
        errors.append("FRED skipped: FRED_API_KEY missing")
    else:
        for grp, lbl, sid in all_series_tasks:
            if time_left() < 35:
                errors.append(f"FRED paused at {sid}: script time budget")
                break
            entry = series_map.setdefault(sid, {"group": grp, "label": lbl, "observations": {}})
            entry["group"] = grp
            entry["label"] = lbl
            obs_dict = entry.setdefault("observations", {})
            # If series was newly added (e.g., rating sub-tiers), backfill 2Y once
            req_start = cutoff_iso if len(obs_dict) < 30 else obs_start_iso
            try:
                resp = requests.get(
                    FRED_OBS_URL,
                    params={
                        "series_id": sid,
                        "api_key": api_key,
                        "file_type": "json",
                        "observation_start": req_start,
                        "observation_end": obs_end_iso,
                    },
                    headers={"User-Agent": HTTP_HEADERS["User-Agent"], "Accept": "application/json"},
                    timeout=(5, 12),
                )
                resp.raise_for_status()
                for row in resp.json().get("observations") or []:
                    dt = str(row.get("date") or "").strip()
                    val = str(row.get("value") or "").strip()
                    if val in (".", "", "NaN", "None"):
                        continue
                    try:
                        datetime.date.fromisoformat(dt)
                        obs_dict[dt] = float(val)
                    except ValueError:
                        continue
                ok_count += 1
            except Exception as exc:
                errors.append(f"FRED {sid}: {sanitize_err(exc, api_key=api_key)}")
            time.sleep(FRED_SLEEP_SEC)

    for sid, entry in series_map.items():
        entry["observations"] = prune_date_map(entry.get("observations") or {}, cutoff_iso)

    fred_store["meta"]["last_updated_ist"] = ist_str
    fred_store["meta"]["series_ok_last_run"] = ok_count
    save_json_dict(FRED_HISTORY_FILE, fred_store)

    ust_curve = {
        label: compute_changes_from_map(series_map.get(sid, {}).get("observations") or {})
        for label, sid in spec.FRED_GROUPS["ust"].items()
    }
    ust_ctx = {
        label: compute_changes_from_map(series_map.get(sid, {}).get("observations") or {})
        for label, sid in spec.FRED_GROUPS["ctx"].items()
    }
    sov_10y = {}
    for label, sid in spec.FRED_GROUPS["sov_10y"].items():
        row = compute_changes_from_map(series_map.get(sid, {}).get("observations") or {}, monthly_label=True)
        row["source"] = "FRED Monthly"
        sov_10y[label] = row

    credit_oas = {}
    for key_name, sid, disp_label, parent_key in spec.CREDIT_OAS_SPEC:
        row = compute_changes_from_map(series_map.get(sid, {}).get("observations") or {})
        row["label"] = disp_label
        row["parent"] = parent_key
        row["is_derived"] = False
        credit_oas[key_name] = row

    # Derived HY - IG OAS spread
    obs_hy = series_map.get("BAMLH0A0HYM2", {}).get("observations") or {}
    obs_ig = series_map.get("BAMLC0A0CM", {}).get("observations") or {}
    common_hy_ig = {d: (obs_hy[d] - obs_ig[d]) for d in obs_hy.keys() & obs_ig.keys()}
    hy_ig_row = compute_changes_from_map(common_hy_ig)
    hy_ig_row["label"] = "HY − IG Spread"
    hy_ig_row["parent"] = None
    hy_ig_row["is_derived"] = True
    credit_oas["hy_minus_ig"] = hy_ig_row

    # Curve spreads in bps (2s10s, 3M10Y, 5s30s)
    obs_2y = series_map.get("DGS2", {}).get("observations") or {}
    obs_10y = series_map.get("DGS10", {}).get("observations") or {}
    obs_3m = series_map.get("DGS3MO", {}).get("observations") or {}
    obs_5y = series_map.get("DGS5", {}).get("observations") or {}
    obs_30y = series_map.get("DGS30", {}).get("observations") or {}

    common_2s10s = {d: (obs_10y[d] - obs_2y[d]) for d in obs_10y.keys() & obs_2y.keys()}
    common_3m10y = {d: (obs_10y[d] - obs_3m[d]) for d in obs_10y.keys() & obs_3m.keys()}
    common_5s30s = {d: (obs_30y[d] - obs_5y[d]) for d in obs_30y.keys() & obs_5y.keys()}

    yield_spreads = {
        "2s10s_bps": compute_changes_from_map(common_2s10s, is_bps_diff=True),
        "3m10y_bps": compute_changes_from_map(common_3m10y, is_bps_diff=True),
        "5s30s_bps": compute_changes_from_map(common_5s30s, is_bps_diff=True),
    }

    return {
        "ust_curve": ust_curve,
        "ust_ctx": ust_ctx,
        "sov_10y": sov_10y,
        "credit_oas": credit_oas,
        "yield_spreads": yield_spreads,
    }, ok_count


def update_yf_history(now_utc: datetime.datetime, ist_str: str, errors: list[str]) -> tuple[dict, int]:
    cutoff_iso = (now_utc.date() - datetime.timedelta(days=spec.MARKET_RETENTION_DAYS)).isoformat()
    start_iso = (now_utc.date() - datetime.timedelta(days=spec.MARKET_LOOKBACK_DAYS)).isoformat()
    end_iso = (now_utc.date() + datetime.timedelta(days=1)).isoformat()

    yf_store = load_json_dict(YF_HISTORY_FILE, {
        "meta": {"schema_version": 2, "source": "yahoo_finance", "created_at_ist": ist_str, "last_updated_ist": ist_str, "window_days": spec.MARKET_RETENTION_DAYS},
        "tickers": {},
    })
    yf_store.setdefault("meta", {})
    yf_store["meta"]["schema_version"] = 2
    yf_store["meta"]["window_days"] = spec.MARKET_RETENTION_DAYS
    tickers_store = yf_store.setdefault("tickers", {})

    # Prune retired tickers (e.g., LATAM/extra tickers) from active store
    active_syms = {sym for items in spec.YF_ASSETS.values() for sym, _, _, _ in items}
    for old_sym in list(tickers_store.keys()):
        if old_sym not in active_syms:
            del tickers_store[old_sym]

    yf_ok = 0
    for cat, items in spec.YF_ASSETS.items():
        for sym, name, detail, region in items:
            t_entry = tickers_store.setdefault(sym, {"name": name, "category": cat, "detail": detail, "region": region, "prices": {}})
            t_entry["name"] = name
            t_entry["category"] = cat
            t_entry["detail"] = detail
            t_entry["region"] = region
            prices = t_entry.setdefault("prices", {})
            req_start = cutoff_iso if len(prices) < 30 else start_iso
            try:
                df = yf.download(sym, start=req_start, end=end_iso, interval="1d", auto_adjust=True, progress=False, threads=False)
                if df is not None and not df.empty and "Close" in df:
                    close_series = df["Close"].squeeze()
                    for idx_dt, val in close_series.items():
                        d_str = idx_dt.strftime("%Y-%m-%d") if hasattr(idx_dt, "strftime") else str(idx_dt)[:10]
                        if val is not None and str(val) not in ("nan", "NaN"):
                            prices[d_str] = float(val)
                    yf_ok += 1
            except Exception as exc:
                errors.append(f"YF {sym}: {sanitize_err(exc)}")
            time.sleep(YF_SLEEP_SEC)

    for sym, t_entry in tickers_store.items():
        t_entry["prices"] = prune_date_map(t_entry.get("prices") or {}, cutoff_iso)

    yf_store["meta"]["last_updated_ist"] = ist_str
    save_json_dict(YF_HISTORY_FILE, yf_store)

    sections = {}
    for cat, items in spec.YF_ASSETS.items():
        rows = []
        for sym, name, detail, region in items:
            p_map = tickers_store.get(sym, {}).get("prices") or {}
            stats = compute_changes_from_map(p_map, is_pct_return=True)
            rows.append({
                "symbol": sym,
                "name": name,
                "detail": detail,
                "region": region,
                "price": round(stats["latest"], 2) if stats.get("latest") is not None else None,
                "pct_1d": stats.get("pct_1d"),
                "pct_1w": stats.get("pct_1w"),
                "pct_1m": stats.get("pct_1m"),
                "pct_3m": stats.get("pct_3m"),
                "pct_1y": stats.get("pct_1y"),
                "as_of": stats.get("as_of"),
            })
        sections[cat] = rows

    ratios = {}
    for r_key, num_sym, den_sym, r_label in spec.RATIOS:
        p_num = tickers_store.get(num_sym, {}).get("prices") or {}
        p_den = tickers_store.get(den_sym, {}).get("prices") or {}
        r_map = {d: (p_num[d] / p_den[d]) for d in p_num.keys() & p_den.keys() if p_den[d]}
        st = compute_changes_from_map(r_map, is_pct_return=True)
        st["label"] = r_label
        ratios[r_key] = st
    sections["ratios"] = ratios

    # Deterministic MCX implied per-gram parity (Gold USD/oz * USDINR / 31.1035; Silver USD/oz * USDINR / 31.1035)
    gold_px = next((r["price"] for r in sections["commodities"] if r["symbol"] == "GC=F"), None)
    silver_px = next((r["price"] for r in sections["commodities"] if r["symbol"] == "SI=F"), None)
    usdinr_px = next((r["price"] for r in sections["fx"] if r["symbol"] == "USDINR=X"), None)
    mcx_parity = {}
    if gold_px and usdinr_px:
        mcx_parity["gold_inr_per_g"] = round((gold_px * usdinr_px) / spec.TROY_OZ_G, 0)
        mcx_parity["gold_inr_per_10g"] = round((gold_px * usdinr_px * 10.0) / spec.TROY_OZ_G, 0)
    if silver_px and usdinr_px:
        mcx_parity["silver_inr_per_g"] = round((silver_px * usdinr_px) / spec.TROY_OZ_G, 2)
        mcx_parity["silver_inr_per_kg"] = round((silver_px * usdinr_px * 1000.0) / spec.TROY_OZ_G, 0)
    sections["mcx_parity"] = mcx_parity

    return sections, yf_ok


def parse_cal_date_ist(date_ist_str: str) -> datetime.datetime | None:
    s = str(date_ist_str or "").strip()
    for fmt in ("%d %b %Y, %I:%M %p IST", "%d %b %Y", "%d %B %Y", "%Y-%m-%d"):
        try:
            return datetime.datetime.strptime(s, fmt).replace(tzinfo=IST)
        except ValueError:
            continue
    d_part = s.split(",")[0].strip()
    for fmt in ("%d %b %Y", "%d %B %Y", "%Y-%m-%d"):
        try:
            return datetime.datetime.strptime(d_part, fmt).replace(tzinfo=IST)
        except ValueError:
            continue
    return None


def is_core_calendar_event(region: str, indicator: str, bucket: str, actual: str) -> bool:
    ind = str(indicator or "").strip()
    if not ind or spec.CAL_EXCLUDE_RE.search(ind):
        return False
    reg = str(region or "").strip().upper()
    is_cb = bool(spec.CB_RATE_RE.search(ind))
    if not is_cb:
        pat = spec.CAL_CORE.get(reg)
        if not pat or not pat.search(ind):
            return False
    # Hide past rows with missing "--" actuals unless they are non-numeric event types (statements/minutes/auctions)
    if bucket == "recent" and str(actual or "--").strip() in ("", "--", "None", "null"):
        if not spec.CAL_NO_NUMERIC_ACTUAL_RE.search(ind):
            return False
    return True


def update_bq_history(prev_data: dict, now_utc: datetime.datetime, ist_str: str) -> dict:
    now_ist = now_utc.astimezone(IST)
    today_ist = now_ist.date()
    cutoff_3m = today_ist - datetime.timedelta(days=spec.WINDOW_RETENTION_DAYS)
    cutoff_2w = today_ist - datetime.timedelta(days=spec.DATA_CAL_DAYS)
    horizon_2w = today_ist + datetime.timedelta(days=spec.DATA_CAL_DAYS)

    bq_store = load_json_dict(BQ_HISTORY_FILE, {
        "meta": {"schema_version": 2, "source": "biquote+ff", "created_at_ist": ist_str, "last_updated_ist": ist_str, "retention_days": spec.WINDOW_RETENTION_DAYS},
        "events": {},
    })
    bq_store.setdefault("meta", {})
    bq_store["meta"]["schema_version"] = 2
    bq_store["meta"]["retention_days"] = spec.WINDOW_RETENTION_DAYS
    raw_events = bq_store.get("events") or {}

    # Preserve past/recent items; refresh upcoming items unconditionally
    events_map = {}
    for k, v in raw_events.items():
        if not isinstance(v, dict):
            continue
        pdt = parse_cal_date_ist(v.get("date_ist", ""))
        if pdt and pdt.date() < cutoff_3m:
            continue
        # Promote past upcoming events into recent bucket so actuals can be preserved
        if pdt and pdt.date() < today_ist:
            v["bucket"] = "recent"
        if v.get("bucket") == "recent":
            d_only = str(v.get("date_ist") or "").split(",")[0].strip()
            ev_id = f"{d_only}|{v.get('region', '')}|{v.get('indicator', '')}"
            events_map[ev_id] = v

    # Ingest any previous data.json calendar rows
    cal_src = prev_data.get("calendar") if isinstance(prev_data.get("calendar"), dict) else {}
    for ev in (cal_src.get("recent") or []) + (cal_src.get("upcoming") or []):
        if not isinstance(ev, dict):
            continue
        dt_str = str(ev.get("date_ist") or "").strip()
        d_only = dt_str.split(",")[0].strip()
        reg = str(ev.get("region") or "").strip()
        ind = str(ev.get("indicator") or "").strip()
        if not (d_only and ind):
            continue
        pdt = parse_cal_date_ist(dt_str)
        if pdt and pdt.date() < cutoff_3m:
            continue
        bkt = "recent" if (pdt and pdt.date() < today_ist) else ev.get("bucket", "upcoming")
        ev_id = f"{d_only}|{reg}|{ind}" if bkt == "recent" else f"{dt_str}|{reg}|{ind}"
        old = events_map.get(ev_id, {})
        act = str(ev.get("actual") or "--").strip()
        if act in ("", "--"):
            act = old.get("actual", "--")
        fc = str(ev.get("forecast") or "--").strip()
        if fc in ("", "--"):
            fc = old.get("forecast", "--")
        pr = str(ev.get("prior") or "--").strip()
        if pr in ("", "--"):
            pr = old.get("prior", "--")
        events_map[ev_id] = {
            "date_ist": dt_str,
            "region": reg,
            "indicator": ind,
            "actual": act,
            "forecast": fc,
            "prior": pr,
            "bucket": bkt,
            "updated_ist": ist_str,
        }

    # Fetch live ForexFactory feed to update actuals on recent prints & refresh upcoming 2W
    for url in spec.FF_URLS:
        try:
            r = requests.get(url, headers={"User-Agent": HTTP_HEADERS["User-Agent"]}, timeout=(6, 12))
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
                bkt = "recent" if dt_obj <= now_ist else "upcoming"
                ev_id = f"{d_only}|{reg}|{title}" if bkt == "recent" else f"{dt_label}|{reg}|{title}"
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
                    "bucket": bkt,
                    "updated_ist": ist_str,
                }
        except Exception:
            pass

    bq_store["events"] = events_map
    bq_store["meta"]["last_updated_ist"] = ist_str
    bq_store["meta"]["total_events"] = len(events_map)
    save_json_dict(BQ_HISTORY_FILE, bq_store)

    recent_2w = []
    upcoming_2w = []
    for ev in events_map.values():
        pdt = parse_cal_date_ist(ev.get("date_ist", ""))
        ev_d = pdt.date() if pdt else None
        bkt = ev.get("bucket", "recent")
        if not is_core_calendar_event(ev.get("region", ""), ev.get("indicator", ""), bkt, ev.get("actual", "--")):
            continue
        if bkt == "recent":
            if ev_d is None or (cutoff_2w <= ev_d <= today_ist):
                recent_2w.append(ev)
        else:
            if ev_d is None or (today_ist <= ev_d <= horizon_2w):
                upcoming_2w.append(ev)

    # Option B: Sort newest to oldest for both Past and Upcoming releases
    recent_2w.sort(key=lambda e: parse_cal_date_ist(e.get("date_ist", "")) or datetime.datetime.min.replace(tzinfo=IST), reverse=True)
    upcoming_2w.sort(key=lambda e: parse_cal_date_ist(e.get("date_ist", "")) or datetime.datetime.min.replace(tzinfo=IST), reverse=True)

    return {
        "source": "biquote+ff",
        "as_of_ist": ist_str,
        "as_of_date_ist": today_ist.isoformat(),
        "window_start_ist": cutoff_2w.isoformat(),
        "window_end_ist": horizon_2w.isoformat(),
        "recent": recent_2w,
        "upcoming": upcoming_2w,
    }


def fetch_rss_3d(reg_hint: str, top_hint: str, base_q: str, cutoff_utc: datetime.datetime, now_utc: datetime.datetime) -> tuple[int, list[dict]]:
    query = f"{base_q} when:{spec.NEWS_LOOKBACK_DAYS}d"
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
        candidates.append({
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

    # Conditional snippet rule: if any items have a real snippet, prioritize those; else keep headline-only
    with_snip = [c for c in candidates if bool(c.get("snippet"))]
    chosen = with_snip if with_snip else candidates
    chosen.sort(key=lambda x: (-x["score"], -x["ts_epoch"]))
    return len(entries), chosen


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
        "Review the items below and return ONLY valid JSON (no markdown fences) as a JSON array.\n"
        "For each item:\n"
        "- idx: exact integer index from input\n"
        "- keep: boolean (true ONLY if relevant to central banks, sovereign/corporate bonds, yields, credit spreads, ratings, sukuk, macro prints, FX, commodities, equities, or outlook/research reports; false for retail stock picks, fluff, or duplicates)\n"
        "- region: one of [\"N.AM\", \"MENA\", \"EURO\", \"APAC\", \"L.AM\", \"OTH\"]\n"
        "- topic: one of [\"MACRO\", \"FICC\", \"EQTY\", \"CMDTY\", \"OTLK\", \"OTH\"] (use OTLK for outlook articles, 2026/2027 house views, and research reports)\n"
        "- importance: integer 1 to 3 (3 = central bank decision, rating action, major macro print, systemic bank event; 2 = actionable market/credit/commodity/outlook item; 1 = minor chatter)\n"
        "- summary: if keep is true, write 2 crisp sentences grounded strictly in the provided title, source, and snippet (when snippet is empty, rely ONLY on the title/source without inventing numbers or details). If keep is false, return \"\".\n\n"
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


def update_news_history(now_utc: datetime.datetime, ist_str: str, errors: list[str]) -> tuple[list[dict], dict]:
    retention_ts = int((now_utc - datetime.timedelta(days=spec.WINDOW_RETENTION_DAYS)).timestamp())
    data_1m_ts = int((now_utc - datetime.timedelta(days=spec.DATA_NEWS_DAYS)).timestamp())
    rss_cutoff_utc = now_utc - datetime.timedelta(days=spec.NEWS_LOOKBACK_DAYS)

    news_store = load_json_dict(NEWS_HISTORY_FILE, {
        "meta": {"schema_version": 2, "source": "news", "created_at_ist": ist_str, "last_updated_ist": ist_str, "retention_days": spec.WINDOW_RETENTION_DAYS, "gemini_model": GEMINI_MODEL},
        "items": [],
    })
    news_store.setdefault("meta", {})
    news_store["meta"]["schema_version"] = 2
    news_store["meta"]["retention_days"] = spec.WINDOW_RETENTION_DAYS
    news_store["meta"]["gemini_model"] = GEMINI_MODEL

    stored_items = []
    for it in (news_store.get("items") or []):
        if not isinstance(it, dict) or int(it.get("ts_epoch") or 0) < retention_ts:
            continue
        if source_tier(it.get("source", "")) >= 99:
            continue
        it["region"] = normalize_region_code(it.get("region", ""))
        it["topic"] = "OTLK" if spec.OUTLOOK_REPORT_RE.search(it.get("title", "")) else normalize_topic_code(it.get("topic", ""))
        it.setdefault("importance", 2)
        it.setdefault("tier", source_tier(it.get("source", "")))
        stored_items.append(it)

    known_ids = {str(it.get("id") or normalize_link(it.get("link", ""))).strip() for it in stored_items}
    known_links = {normalize_link(it.get("link", "")) for it in stored_items if it.get("link")}
    known_tokens = [title_tokens(it.get("title", "")) for it in stored_items]

    raw_total = 0
    new_unseen = []

    for q_idx, (reg_hint, top_hint, base_q) in enumerate(spec.NEWS_QUERIES):
        if time_left() < 60:
            errors.append("RSS paused: script time budget")
            break
        if q_idx > 0:
            time.sleep(random.uniform(*RSS_SLEEP_RANGE))
        try:
            raw_cnt, candidates = fetch_rss_3d(reg_hint, top_hint, base_q, rss_cutoff_utc, now_utc)
            raw_total += raw_cnt
            added = 0
            for cand in candidates:
                if added >= MAX_ITEMS_PER_QUERY:
                    break
                if cand["id"] in known_ids or (cand["link"] and cand["link"] in known_links):
                    continue
                if is_duplicate_story(cand["title"], known_tokens):
                    continue
                known_ids.add(cand["id"])
                if cand["link"]:
                    known_links.add(cand["link"])
                known_tokens.append(title_tokens(cand["title"]))
                cand.pop("score", None)
                new_unseen.append(cand)
                added += 1
        except Exception as exc:
            errors.append(f"RSS {reg_hint}/{top_hint}: {sanitize_err(exc)}")
            if "429" in str(exc):
                time.sleep(4.0)

    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    pending = [it for it in stored_items if not it.get("summarized")] + new_unseen
    kept_list = [it for it in stored_items if it.get("summarized")]
    kept_new = 0
    dropped_new = 0

    if pending and gemini_key:
        for b_start in range(0, len(pending), GEMINI_BATCH_SIZE):
            if time_left() < 25:
                errors.append("Gemini paused: script time budget")
                kept_list.extend(pending[b_start:])
                break
            if b_start > 0:
                time.sleep(GEMINI_BATCH_SLEEP_SEC)
            batch = pending[b_start : b_start + GEMINI_BATCH_SIZE]
            decisions, err = gemini_filter_and_summarize(batch, gemini_key)
            if err:
                errors.append(f"Gemini batch {b_start // GEMINI_BATCH_SIZE + 1}: {err}")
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
                    item["region"] = normalize_region_code(dec.get("region") or item["region"])
                    item["topic"] = "OTLK" if spec.OUTLOOK_REPORT_RE.search(item["title"]) else normalize_topic_code(dec.get("topic") or item["topic"])
                    imp = dec.get("importance")
                    if isinstance(imp, int) and 1 <= imp <= 3:
                        item["importance"] = imp
                    summ = clean_html_text(dec.get("summary", ""))
                    item["summary"] = summ if summ else item.get("snippet", "")
                    item["summarized"] = bool(summ)
                    kept_list.append(item)
                    kept_new += 1
    else:
        if pending and not gemini_key:
            errors.append("Gemini skipped: GEMINI_API_KEY missing")
        for item in pending:
            item["summary"] = item.get("summary") or item.get("snippet", "")
            kept_list.append(item)

    kept_list.sort(key=lambda x: -int(x.get("ts_epoch") or 0))
    news_store["items"] = kept_list
    news_store["meta"]["last_updated_ist"] = ist_str
    news_store["meta"]["total_items"] = len(kept_list)
    save_json_dict(NEWS_HISTORY_FILE, news_store)

    # Lean 30d window for data.json (prioritizing importance >= 2, capped at MAX_DATA_NEWS_ITEMS)
    within_30d = [it for it in kept_list if int(it.get("ts_epoch") or 0) >= data_1m_ts]
    high_sig = [it for it in within_30d if int(it.get("importance") or 2) >= 2]
    lean_pool = high_sig if len(high_sig) >= 40 else within_30d
    recent_1m_news = lean_pool[:spec.MAX_DATA_NEWS_ITEMS]

    return recent_1m_news, {
        "news_raw_entries": raw_total,
        "news_new_unseen": len(new_unseen),
        "news_gemini_kept": kept_new,
        "news_gemini_dropped": dropped_new,
        "news_stored_3m": len(kept_list),
        "news_in_data_1m": len(recent_1m_news),
    }


def extract_news_enrichment(news_items: list[dict], sov_10y: dict, mcx_parity: dict) -> dict:
    """
    Extracts:
    1. Daily sovereign 10Y yield quotes from news where available (especially India G-Sec / JGB / Bund / Gilt).
    2. News-driven US Rate Expectations (FOMC hike/cut/hold commentary & FedWatch percentages) + 2-3 links.
    3. News-parsed MCX bullion quotes alongside deterministic parity.
    """
    # 1. Sovereign daily yield extraction from news
    yield_re = re.compile(r"10-year[^.]{0,55}?(\d+\.\d{2,3})\s*%", re.I)
    for item in news_items[:120]:
        hay = f"{item.get('title', '')} {item.get('summary', '')}"
        m = yield_re.search(hay)
        if not m:
            continue
        val = float(m.group(1))
        if not (0.1 <= val <= 15.0):
            continue
        low_h = hay.lower()
        for country, aliases in spec.SOV_ALIASES.items():
            if country in sov_10y and sov_10y[country].get("source") == "FRED Monthly":
                if any(re.search(rf"\b{re.escape(a)}\b", low_h) for a in aliases):
                    pub_date = str(item.get("published_ist") or "")[:11]
                    sov_10y[country]["latest"] = round(val, 2)
                    sov_10y[country]["as_of_label"] = pub_date or "News"
                    sov_10y[country]["source"] = f"News ({item.get('source', 'Wrap')})"
                    break

    # 2. News-driven US Rate Expectations (no paid CME API)
    fed_kw = re.compile(r"\b(fed|fomc|powell|fedwatch|rate cut|rate hike|basis points|bps|hold rates|steady rates)\b", re.I)
    fed_items = []
    for it in news_items:
        hay = f"{it.get('title', '')} {it.get('summary', '')}"
        if it.get("region") == "N.AM" and it.get("topic") in ("FICC", "MACRO", "OTLK") and fed_kw.search(hay):
            fed_items.append(it)
        if len(fed_items) >= 3:
            break

    if fed_items:
        lead_bullets = [it.get("summary") or it.get("title") for it in fed_items[:2]]
        fed_summary = " ".join(s.strip() for s in lead_bullets if s)
    else:
        fed_summary = "Markets are pricing FOMC rate expectations around incoming US labor, CPI/PCE inflation prints, and Fed speaker guidance."

    us_rate_expectations = {
        "summary": fed_summary,
        "links": [
            {
                "title": it.get("title", ""),
                "source": it.get("source", "News"),
                "published_ist": it.get("published_ist", ""),
                "link": it.get("link", ""),
            }
            for it in fed_items[:3]
        ],
    }

    # 3. MCX bullion quote parsing
    mcx_quotes = []
    mcx_re = re.compile(r"\b(gold|silver)\b[^.]{0,50}?(?:₹|rs\.?|inr)\s*([0-9,]{4,7})", re.I)
    for it in news_items[:120]:
        hay = f"{it.get('title', '')} {it.get('summary', '')}"
        if "mcx" not in hay.lower() and it.get("region") != "APAC":
            continue
        m = mcx_re.search(hay)
        if m:
            mcx_quotes.append({
                "metal": m.group(1).title(),
                "quote": f"₹{m.group(2)}",
                "source": it.get("source", "News"),
                "link": it.get("link", ""),
            })
            if len(mcx_quotes) >= 2:
                break

    return {
        "us_rate_expectations": us_rate_expectations,
        "mcx_quotes": mcx_quotes,
        "mcx_parity": mcx_parity,
    }


def pick_links(news_items: list[dict], keywords: list[str], topics: list[str], limit: int = 3) -> list[dict]:
    kw_re = re.compile("|".join(rf"\b{re.escape(k)}\b" for k in keywords), re.I)
    picked = []
    seen_t = set()
    for it in news_items:
        if it.get("topic") not in topics:
            continue
        hay = f"{it.get('title', '')} {it.get('summary', '')}"
        if kw_re.search(hay):
            t_key = it.get("title", "")[:45].lower()
            if t_key in seen_t:
                continue
            seen_t.add(t_key)
            picked.append({
                "title": it.get("title", ""),
                "source": it.get("source", "News"),
                "link": it.get("link", ""),
            })
            if len(picked) >= limit:
                return picked
    for it in news_items:
        if it.get("topic") in topics and len(picked) < limit:
            t_key = it.get("title", "")[:45].lower()
            if t_key not in seen_t:
                seen_t.add(t_key)
                picked.append({
                    "title": it.get("title", ""),
                    "source": it.get("source", "News"),
                    "link": it.get("link", ""),
                })
    return picked[:limit]


def build_section_takeaways(fred_sec: dict, yf_sec: dict, news_items: list[dict]) -> dict:
    ust = fred_sec.get("ust_curve") or {}
    spreads = fred_sec.get("yield_spreads") or {}
    crd = fred_sec.get("credit_oas") or {}

    # 1. UST Rates & Curve takeaway (fixed bps unit consistency)
    y10 = (ust.get("10Y") or {}).get("latest")
    y2 = (ust.get("2Y") or {}).get("latest")
    d10_bps = round(((ust.get("10Y") or {}).get("chg_1w") or 0) * 100)
    d2_bps = round(((ust.get("2Y") or {}).get("chg_1w") or 0) * 100)
    s2s10 = (spreads.get("2s10s_bps") or {}).get("latest")
    s3m10 = (spreads.get("3m10y_bps") or {}).get("latest")
    s5s30 = (spreads.get("5s30s_bps") or {}).get("latest")
    rates_links = pick_links(news_items, ["treasury", "yield", "fomc", "fed", "curve", "rate"], ["FICC", "MACRO", "OTLK"], 3)
    rates_rationale = f" Recent drivers: {rates_links[0]['title']}." if rates_links else ""
    rates_text = (
        f"10Y UST sits at {y10:.2f}% (1W {d10_bps:+d} bps) vs 2Y at {y2:.2f}% (1W {d2_bps:+d} bps). "
        f"Curve spreads: 2s10s at {s2s10:+.1f} bps, 3M10Y at {s3m10:+.1f} bps, and 5s30s at {s5s30:+.1f} bps.{rates_rationale}"
        if (y10 is not None and y2 is not None and s2s10 is not None)
        else "U.S. Treasury curve movements reflect evolving FOMC policy expectations and macro data prints."
    )

    # 2. Credit OAS takeaway
    ig = (crd.get("us_ig_oas") or {}).get("latest")
    hy = (crd.get("us_hy_oas") or {}).get("latest")
    hy_ig = (crd.get("hy_minus_ig") or {}).get("latest")
    hy_1w = round(((crd.get("us_hy_oas") or {}).get("chg_1w") or 0) * 100)
    hy_1m = round(((crd.get("us_hy_oas") or {}).get("chg_1m") or 0) * 100)
    crd_links = pick_links(news_items, ["credit", "spread", "oas", "sukuk", "rating", "downgrade", "bank", "high yield"], ["FICC", "OTLK"], 3)
    crd_text = (
        f"US IG OAS is at {round(ig * 100)} bps and US HY OAS at {round(hy * 100)} bps (1W {hy_1w:+d} bps, 1M {hy_1m:+d} bps), "
        f"putting the HY − IG compression/decompression spread at {round(hy_ig * 100)} bps."
        if (ig is not None and hy is not None and hy_ig is not None)
        else "Corporate OAS spreads reflect ongoing credit risk repricing across IG, HY, and EM cohorts."
    )

    # 3. Commodities takeaway
    commods = {r["symbol"]: r for r in (yf_sec.get("commodities") or [])}
    brent = commods.get("BZ=F") or {}
    gold = commods.get("GC=F") or {}
    comm_links = pick_links(news_items, ["oil", "brent", "wti", "opec", "gold", "silver", "copper", "hormuz"], ["CMDTY", "OTLK"], 3)
    comm_text = (
        f"Brent crude trades at ${brent['price']:.2f}/bbl (1D {brent.get('pct_1d', 0):+.1f}%, 1W {brent.get('pct_1w', 0):+.1f}%), "
        f"while Spot Gold is at ${gold.get('price', 0):,.2f}/oz (1W {gold.get('pct_1w', 0):+.1f}%)."
        if brent.get("price") is not None
        else "Energy and bullion benchmarks reflect OPEC+ supply discipline, geopolitical risk, and real-yield shifts."
    )

    # 4. Equities takeaway
    eqs = {r["symbol"]: r for r in (yf_sec.get("equities") or [])}
    spx = eqs.get("^GSPC") or {}
    nifty = eqs.get("^NSEI") or {}
    kospi = eqs.get("^KS11") or {}
    eq_links = pick_links(news_items, ["stocks", "equities", "s&p", "nasdaq", "nifty", "sensex", "kospi", "nikkei"], ["EQTY", "OTLK"], 3)
    eq_text = (
        f"S&P 500 stands at {spx['price']:,.0f} (1D {spx.get('pct_1d', 0):+.1f}%, 1W {spx.get('pct_1w', 0):+.1f}%), "
        f"Nifty 50 at {nifty.get('price', 0):,.0f} (1W {nifty.get('pct_1w', 0):+.1f}%), "
        f"and KOSPI at {kospi.get('price', 0):,.0f} (1W {kospi.get('pct_1w', 0):+.1f}%)."
        if spx.get("price") is not None
        else "Global equities reflect regional earnings resilience and central bank rate trajectories."
    )

    # 5. FX takeaway
    fxs = {r["symbol"]: r for r in (yf_sec.get("fx") or [])}
    dxy = fxs.get("DX-Y.NYB") or {}
    inr = fxs.get("USDINR=X") or {}
    jpy = fxs.get("USDJPY=X") or {}
    fx_links = pick_links(news_items, ["dollar", "dxy", "rupee", "yen", "euro", "fx", "currency"], ["FICC", "MACRO"], 3)
    fx_text = (
        f"DXY is at {dxy['price']:.2f} (1D {dxy.get('pct_1d', 0):+.1f}%, 1W {dxy.get('pct_1w', 0):+.1f}%), "
        f"with USD/INR at {inr.get('price', 0):.2f} (1W {inr.get('pct_1w', 0):+.1f}%) and USD/JPY at {jpy.get('price', 0):.2f}."
        if dxy.get("price") is not None
        else "USD and major G10/Asian FX pairs track sovereign rate differentials and central bank guidance."
    )

    return {
        "rates": {"text": rates_text, "links": rates_links},
        "credit": {"text": crd_text, "links": crd_links},
        "commodities": {"text": comm_text, "links": comm_links},
        "equities": {"text": eq_text, "links": eq_links},
        "fx": {"text": fx_text, "links": fx_links},
    }


def main() -> None:
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    ist_str = now_utc.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST")
    prev_data = load_json_dict(DATA_OUT_FILE, {})
    errors: list[str] = []

    fred_sec, fred_ok = update_fred_history(now_utc, ist_str, errors)
    yf_sec, yf_ok = update_yf_history(now_utc, ist_str, errors)
    calendar_sec = update_bq_history(prev_data, now_utc, ist_str)
    news_1m, news_stats = update_news_history(now_utc, ist_str, errors)

    enrichment = extract_news_enrichment(news_1m, fred_sec["sov_10y"], yf_sec["mcx_parity"])
    takeaways = build_section_takeaways(fred_sec, yf_sec, news_1m)

    out = {
        "schema_version": 2,
        "generated_at_utc": now_utc.isoformat(),
        "generated_at_ist": ist_str,
        "diagnostics": {
            "errors": errors,
            "fred_ok": fred_ok,
            "yf_ok": yf_ok,
            **news_stats,
            "elapsed_sec": round(time.monotonic() - START_TS, 1),
        },
        "ust_curve": fred_sec["ust_curve"],
        "ust_ctx": fred_sec["ust_ctx"],
        "yield_spreads": fred_sec["yield_spreads"],
        "us_rate_expectations": enrichment["us_rate_expectations"],
        "sov_10y": fred_sec["sov_10y"],
        "policy_registry": spec.POLICY_REGISTRY,
        "credit_oas": fred_sec["credit_oas"],
        "equities": yf_sec["equities"],
        "commodities": yf_sec["commodities"],
        "mcx_parity": enrichment["mcx_parity"],
        "mcx_quotes": enrichment["mcx_quotes"],
        "fx": yf_sec["fx"],
        "ratios": yf_sec["ratios"],
        "calendar": calendar_sec,
        "section_takeaways": takeaways,
        "news": news_1m,
    }

    save_json_dict(DATA_OUT_FILE, out)
    print(
        f"Updated {DATA_OUT_FILE} in {out['diagnostics']['elapsed_sec']}s | "
        f"FRED={fred_ok}, YF={yf_ok}, News(1M/3M)={news_stats['news_in_data_1m']}/{news_stats['news_stored_3m']}, "
        f"Errors={len(errors)}",
        flush=True,
    )


if __name__ == "__main__":
    main()
