import datetime
import email.utils
import html
import json
import os
import random
import re
import time
import xml.etree.ElementTree as ET
from urllib.parse import parse_qs, quote_plus, urlencode, urlparse, urlunparse
from zoneinfo import ZoneInfo

import feedparser
import requests
import yfinance as yf

from monitor_spec import (
    CREDIT_OAS_LABELS,
    DATA_NEWS_DAYS,
    EXCLUDE_TITLE_RE,
    FRED_GROUPS,
    LEGACY_REGION_MAP,
    LEGACY_TOPIC_MAP,
    MACRO_FINANCE_RE,
    MARKET_LOOKBACK_DAYS,
    MARKET_RETENTION_DAYS,
    MAX_DATA_NEWS_ITEMS,
    NEWS_LOOKBACK_DAYS,
    NEWS_QUERIES,
    WINDOW_RETENTION_DAYS,
    YF_ASSETS,
)
from news_engine import classify, source_tier

IST = ZoneInfo("Asia/Kolkata")
START_TS = time.monotonic()
SCRIPT_BUDGET_SEC = 240.0

FRED_HISTORY_FILE = "Fred_history.json"
UST_HISTORY_FILE = "ust_par_history.json"
WGB_HISTORY_FILE = "wgb_history.json"
YF_HISTORY_FILE = "yf_history.json"
NEWS_HISTORY_FILE = "news_history.json"
DATA_OUT_FILE = "data.json"

FRED_OBS_URL = "https://api.stlouisfed.org/fred/series/observations"
FRED_SLEEP_SEC = 0.25
YF_SLEEP_SEC = 0.15

TREASURY_XML_URL_TMPL = (
    "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
    "daily-treasury-rate-archives/par-yield-curve-rates-{year}.xml"
)
TREASURY_TENOR_TAGS = {
    "1M": ("BC_1MONTH",),
    "2M": ("BC_2MONTH",),
    "3M": ("BC_3MONTH",),
    "6M": ("BC_6MONTH",),
    "1Y": ("BC_1YEAR",),
    "2Y": ("BC_2YEAR",),
    "3Y": ("BC_3YEAR",),
    "5Y": ("BC_5YEAR",),
    "7Y": ("BC_7YEAR",),
    "10Y": ("BC_10YEAR",),
    "20Y": ("BC_20YEAR",),
    "30Y": ("BC_30YEAR",),
}

BIQUOTE_CAL_URL = "https://biquote.io/api/calendar"
CAL_GCC_COUNTRIES = "SA,AE,QA,KW,OM,BH"
CAL_MAJOR_COUNTRIES = "US,IN,EU,DE,FR,CA,JP,AU,NZ"

WGB_CB_RATES_URL = "https://www.worldgovernmentbonds.com/central-bank-rates/"
WGB_10Y_URL_TMPL = "https://www.worldgovernmentbonds.com/bond-historical-data/{slug}/10-years/"
WGB_CDS_URL_TMPL = "https://www.worldgovernmentbonds.com/cds-historical-data/{slug}/"

WGB_COUNTRIES = [
    ("United States", "united-states"),
    ("Euro Area", "euro-area"),
    ("Germany", "germany"),
    ("France", "france"),
    ("Italy", "italy"),
    ("United Kingdom", "united-kingdom"),
    ("Japan", "japan"),
    ("Switzerland", "switzerland"),
    ("Canada", "canada"),
    ("Australia", "australia"),
    ("India", "india"),
]

RSS_SLEEP_RANGE = (1.3, 2.3)
MAX_ITEMS_PER_QUERY = 25

GEMINI_MODEL = "gemini-3.5-flash-lite"
GEMINI_URL = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
GEMINI_BATCH_SIZE = 12
GEMINI_MAX_BATCHES_PER_RUN = 5
GEMINI_BATCH_SLEEP_SEC = 3.8

TAKEAWAY_REFRESH_HOURS_UTC = {3, 14}
TAKEAWAY_MIN_AGE_HOURS = 8.0

HTTP_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    "Accept": "application/json, text/html, application/xml, text/xml;q=0.9, */*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


def sanitize_err(msg: str, api_key: str = "") -> str:
    txt = str(msg or "")
    if api_key:
        txt = txt.replace(api_key, "[redacted]")
    txt = re.sub(r"https?://\S+", "[redacted-url]", txt)
    txt = re.sub(r"(?:api_key|key)=[^&\s]+", "key=[redacted]", txt, flags=re.I)
    txt = re.sub(r"AIza[0-9A-Za-z\-_]{10,}", "[redacted]", txt)
    txt = re.sub(r"\b[a-z0-9]{32}\b", "[redacted]", txt)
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
        "news", "today", "update", "updates", "market", "markets"
    }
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
        if overlap >= 0.62:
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
    if low_s == low_t or low_s == low_src:
        return ""
    if len(low_t) >= 25 and low_s.startswith(low_t[:30]):
        rem = snip[min(len(snip), len(title)):].lstrip(" -–—:|")
        if len(rem) < 20 or rem.lower() == low_src:
            return ""
        snip = rem.strip()
    return snip[:340]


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


def compute_changes_from_map(by_date: dict, is_bps_diff: bool = False, is_pct_return: bool = False) -> dict:
    ordered = sorted((k, float(v)) for k, v in (by_date or {}).items())
    if not ordered:
        return {"latest": None, "prev_close": None, "as_of": None, "prev_as_of": None, "as_of_label": "--"}

    latest_dt_str, latest_val = ordered[-1]
    latest_dt = datetime.date.fromisoformat(latest_dt_str)
    ytd_anchor_date = datetime.date(latest_dt.year - 1, 12, 31)

    def val_on_or_before_date(cutoff_dt: datetime.date) -> float | None:
        candidates = [v for d, v in ordered if datetime.date.fromisoformat(d) <= cutoff_dt]
        return candidates[-1] if candidates else None

    prev_1d_dt_str, prior_1d = ordered[-2] if len(ordered) >= 2 else (latest_dt_str, latest_val)
    ytd_ref = val_on_or_before_date(ytd_anchor_date)

    def delta(ref: float | None) -> float | None:
        if ref is None:
            return None
        if is_pct_return:
            return round(((latest_val - ref) / ref) * 100.0, 2) if ref else None
        if is_bps_diff:
            return round((latest_val - ref) * 100.0, 1)
        return round(latest_val - ref, 4)

    out = {
        "latest": round(latest_val, 4),
        "prev_close": round(prior_1d, 4) if prior_1d is not None else None,
        "prior_1d": round(prior_1d, 4) if prior_1d is not None else None,
        "as_of": latest_dt_str,
        "prev_as_of": prev_1d_dt_str,
        "as_of_label": latest_dt_str,
    }
    if is_pct_return:
        out.update({
            "pct_1d": delta(prior_1d),
            "pct_1w": delta(val_on_or_before_date(latest_dt - datetime.timedelta(days=7))),
            "pct_1m": delta(val_on_or_before_date(latest_dt - datetime.timedelta(days=30))),
            "pct_3m": delta(val_on_or_before_date(latest_dt - datetime.timedelta(days=91))),
            "pct_ytd": delta(ytd_ref),
            "pct_1y": delta(val_on_or_before_date(latest_dt - datetime.timedelta(days=365))),
        })
    else:
        out.update({
            "chg_1d": delta(prior_1d),
            "chg_1w": delta(val_on_or_before_date(latest_dt - datetime.timedelta(days=7))),
            "chg_1m": delta(val_on_or_before_date(latest_dt - datetime.timedelta(days=30))),
            "chg_3m": delta(val_on_or_before_date(latest_dt - datetime.timedelta(days=91))),
            "chg_ytd": delta(ytd_ref),
            "chg_1y": delta(val_on_or_before_date(latest_dt - datetime.timedelta(days=365))),
        })
    return out


def _local_name(tag: str) -> str:
    return tag.split("}", 1)[-1].strip().upper()


def parse_treasury_xml_text(xml_text: str, cutoff_iso: str) -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = {t: {} for t in TREASURY_TENOR_TAGS}
    tag_to_tenor = {tg.upper(): tenor for tenor, tags in TREASURY_TENOR_TAGS.items() for tg in tags}
    root = ET.fromstring(xml_text)
    for elem in root.iter():
        if _local_name(elem.tag) != "PROPERTIES":
            continue
        row_map: dict[str, str] = {}
        for child in elem:
            row_map[_local_name(child.tag)] = (child.text or "").strip()
        raw_dt = row_map.get("NEW_DATE") or row_map.get("DATE") or row_map.get("TD_DATE") or ""
        dt_iso = ""
        m_iso = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", raw_dt)
        if m_iso:
            dt_iso = m_iso.group(1)
        else:
            for fmt in ("%m/%d/%Y", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%S.%f"):
                try:
                    dt_iso = datetime.datetime.strptime(raw_dt[:19], fmt).date().isoformat()
                    break
                except ValueError:
                    continue
        if not dt_iso or dt_iso < cutoff_iso:
            continue
        for k, v_str in row_map.items():
            tenor = tag_to_tenor.get(k)
            if tenor and v_str:
                try:
                    out[tenor][dt_iso] = float(v_str)
                except ValueError:
                    continue
    return out


def update_ust_par_curve(now_utc: datetime.datetime, ist_str: str, fred_ust_curve: dict, errors: list[str]) -> tuple[dict, dict, str]:
    """Fetch Treasury par yield curve XML (2024/2025/2026), update ust_par_history.json, and compute curve + spreads."""
    cutoff_iso = (now_utc.date() - datetime.timedelta(days=MARKET_RETENTION_DAYS)).isoformat()
    ust_store = load_json_dict(UST_HISTORY_FILE, {
        "meta": {"source": "us_treasury_par_curve", "created_at_ist": ist_str, "last_updated_ist": ist_str, "window_days": MARKET_RETENTION_DAYS},
        "tenors": {},
    })
    ust_store.setdefault("meta", {})
    ust_store["meta"].setdefault("created_at_ist", ist_str)
    ust_store["meta"]["window_days"] = MARKET_RETENTION_DAYS
    tenors_map = ust_store.setdefault("tenors", {})

    merged: dict[str, dict[str, float]] = {
        t: dict((tenors_map.get(t) or {}).get("observations") or {})
        for t in TREASURY_TENOR_TAGS
    }

    years_to_fetch = sorted({2024, 2025, 2026, now_utc.year})
    xml_ok = 0
    for yr in years_to_fetch:
        if time_left() < 20:
            break
        url = TREASURY_XML_URL_TMPL.format(year=yr)
        try:
            resp = requests.get(url, headers=HTTP_HEADERS, timeout=(5, 12))
            if resp.status_code == 404:
                continue
            resp.raise_for_status()
            parsed = parse_treasury_xml_text(resp.text, cutoff_iso)
            for tenor, obs_map in parsed.items():
                merged.setdefault(tenor, {}).update(obs_map)
            xml_ok += 1
        except Exception as exc:
            errors.append(f"Treasury XML {yr}: {sanitize_err(exc)}")
        time.sleep(0.2)

    for tenor, obs_map in merged.items():
        pruned = prune_date_map(obs_map, cutoff_iso)
        tenors_map[tenor] = {
            "label": tenor,
            "source": "us_treasury_par_curve",
            "observations": pruned,
        }

    ust_store["meta"]["last_updated_ist"] = ist_str
    ust_store["meta"]["xml_years_ok"] = xml_ok
    save_json_dict(UST_HISTORY_FILE, ust_store)

    ust_curve = {}
    for tenor in TREASURY_TENOR_TAGS:
        obs_map = tenors_map.get(tenor, {}).get("observations") or {}
        st = compute_changes_from_map(obs_map)
        st["source"] = "us_treasury_par_curve"
        if st.get("latest") is None and tenor in fred_ust_curve:
            fb = dict(fred_ust_curve[tenor])
            fb["source"] = "fred_cmt_fallback"
            ust_curve[tenor] = fb
        else:
            # Attach FRED CMT reading for reference/comparison
            fred_ref = fred_ust_curve.get(tenor) or {}
            st["fred_cmt_latest"] = fred_ref.get("latest")
            st["fred_cmt_as_of"] = fred_ref.get("as_of")
            ust_curve[tenor] = st

    spread_pairs = [
        ("2s5s_bps", "2Y", "5Y"),
        ("2s10s_bps", "2Y", "10Y"),
        ("5s10s_bps", "5Y", "10Y"),
        ("2s30s_bps", "2Y", "30Y"),
        ("5s30s_bps", "5Y", "30Y"),
    ]
    yield_spreads = {}
    for sp_key, short_t, long_t in spread_pairs:
        s_obs = tenors_map.get(short_t, {}).get("observations") or {}
        l_obs = tenors_map.get(long_t, {}).get("observations") or {}
        common = {d: (l_obs[d] - s_obs[d]) for d in l_obs.keys() & s_obs.keys()}
        if common:
            yield_spreads[sp_key] = compute_changes_from_map(common, is_bps_diff=True)
        else:
            sv = (ust_curve.get(short_t) or {}).get("latest")
            lv = (ust_curve.get(long_t) or {}).get("latest")
            yield_spreads[sp_key] = {
                "latest": round((lv - sv) * 100.0, 1) if (sv is not None and lv is not None) else None,
                "as_of": (ust_curve.get(long_t) or {}).get("as_of"),
            }

    latest_date = (ust_curve.get("10Y") or {}).get("as_of") or "--"
    prev_date = (ust_curve.get("10Y") or {}).get("prev_as_of") or "--"
    summary_line = f"Latest as of: {latest_date} • Previous Close as of: {prev_date} (U.S. Treasury Par Yield Curve + FRED CMT reference)"
    return ust_curve, yield_spreads, summary_line


def update_fred_history(now_utc: datetime.datetime, ist_str: str, errors: list[str]) -> tuple[dict, int]:
    cutoff_iso = (now_utc.date() - datetime.timedelta(days=MARKET_RETENTION_DAYS)).isoformat()
    obs_start_iso = (now_utc.date() - datetime.timedelta(days=MARKET_LOOKBACK_DAYS)).isoformat()
    obs_end_iso = now_utc.date().isoformat()

    fred_store = load_json_dict(FRED_HISTORY_FILE, {
        "meta": {"source": "fred", "created_at_ist": ist_str, "last_updated_ist": ist_str, "window_days": MARKET_RETENTION_DAYS},
        "series": {},
    })
    fred_store.setdefault("meta", {})
    fred_store["meta"].setdefault("created_at_ist", ist_str)
    fred_store["meta"]["window_days"] = MARKET_RETENTION_DAYS
    series_map = fred_store.setdefault("series", {})

    api_key = os.environ.get("FRED_API_KEY", "").strip()
    ok_count = 0
    fetched_sids: set[str] = set()

    if not api_key:
        errors.append("FRED skipped: FRED_API_KEY not configured")
    else:
        for group_name, mapping in FRED_GROUPS.items():
            if time_left() < 25:
                errors.append(f"FRED paused at {group_name}: script time budget")
                break
            for label, sid in mapping.items():
                entry = series_map.setdefault(sid, {"group": group_name, "label": label, "observations": {}})
                entry["group"] = group_name
                entry["label"] = label
                obs_dict = entry.setdefault("observations", {})
                if sid in fetched_sids:
                    ok_count += 1
                    continue
                try:
                    resp = requests.get(
                        FRED_OBS_URL,
                        params={
                            "series_id": sid,
                            "api_key": api_key,
                            "file_type": "json",
                            "observation_start": obs_start_iso,
                            "observation_end": obs_end_iso,
                        },
                        headers={"User-Agent": HTTP_HEADERS["User-Agent"], "Accept": "application/json"},
                        timeout=(5, 10),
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
                    fetched_sids.add(sid)
                    ok_count += 1
                except Exception as exc:
                    errors.append(f"FRED {sid}: {sanitize_err(exc, api_key=api_key)}")
                time.sleep(FRED_SLEEP_SEC)

    for sid, entry in series_map.items():
        entry["observations"] = prune_date_map(entry.get("observations") or {}, cutoff_iso)

    fred_store["meta"]["last_updated_ist"] = ist_str
    fred_store["meta"]["series_ok_last_run"] = ok_count
    save_json_dict(FRED_HISTORY_FILE, fred_store)

    ust_cmt = {
        label: compute_changes_from_map(series_map.get(sid, {}).get("observations") or {})
        for label, sid in FRED_GROUPS["ust"].items()
    }
    sov_fred = {}
    for label, sid in FRED_GROUPS["sov_10y"].items():
        row = compute_changes_from_map(series_map.get(sid, {}).get("observations") or {})
        row["series_id"] = sid
        row["is_monthly_period_start"] = (sid != "DGS10")
        if sid != "DGS10" and row.get("as_of"):
            try:
                dt_obj = datetime.date.fromisoformat(row["as_of"])
                # FRED typically publishes monthly OECD yields around mid-month; YYYY-MM-01 marks the month period
                row["as_of_label"] = f"{dt_obj.strftime('%b %Y')} (FRED {dt_obj.isoformat()})"
            except ValueError:
                pass
        sov_fred[label] = row

    credit_oas = {}
    for key_name, sid in FRED_GROUPS["credit"].items():
        row = compute_changes_from_map(series_map.get(sid, {}).get("observations") or {})
        row["label"] = CREDIT_OAS_LABELS.get(key_name, key_name)
        credit_oas[key_name] = row

    obs_ig = series_map.get("BAMLC0A0CM", {}).get("observations") or {}
    obs_hy = series_map.get("BAMLH0A0HYM2", {}).get("observations") or {}
    common_hy_ig = {d: (obs_hy[d] - obs_ig[d]) for d in obs_hy.keys() & obs_ig.keys()}
    hy_ig_row = compute_changes_from_map(common_hy_ig)
    hy_ig_row["label"] = "US HY − IG Spread"
    credit_oas["us_hy_ig_spread"] = hy_ig_row

    return {
        "ust_cmt": ust_cmt,
        "sov_fred": sov_fred,
        "credit_oas": credit_oas,
    }, ok_count


def _extract_pct_or_bp(text: str) -> float | None:
    m = re.search(r"([+-]?\d+(?:\.\d+)?)\s*%", text or "")
    if m:
        try:
            return float(m.group(1))
        except ValueError:
            return None
    return None


def _extract_bp_change(text: str) -> str:
    m = re.search(r"([+-]?\d+(?:\.\d+)?)\s*bp(?:s)?", text or "", re.I)
    if m:
        val = m.group(1)
        return f"{val if val.startswith(('+', '-')) else '+' + val} bps"
    return "--"


def update_wgb_and_sovereigns(now_utc: datetime.datetime, ist_str: str, sov_fred: dict, errors: list[str]) -> tuple[list[dict], dict]:
    """Fetch WGB policy rates, 10Y yields & CDS, store readings in wgb_history.json, and compare vs FRED."""
    cutoff_iso = (now_utc.date() - datetime.timedelta(days=MARKET_RETENTION_DAYS)).isoformat()
    today_iso = now_utc.date().isoformat()

    wgb_store = load_json_dict(WGB_HISTORY_FILE, {
        "meta": {
            "source": "worldgovernmentbonds",
            "created_at_ist": ist_str,
            "last_updated_ist": ist_str,
            "note": "Accumulated daily/run readings; FRED monthly series use YYYY-MM-01 period labels and typically publish mid-month.",
        },
        "countries": {},
    })
    wgb_store.setdefault("meta", {})
    wgb_store["meta"].setdefault("created_at_ist", ist_str)
    countries_store = wgb_store.setdefault("countries", {})

    cb_map: dict[str, dict[str, str]] = {}
    try:
        r_cb = requests.get(WGB_CB_RATES_URL, headers=HTTP_HEADERS, timeout=(5, 12))
        r_cb.raise_for_status()
        rows_tr = re.findall(r"<tr[^>]*>(.*?)</tr>", r_cb.text, re.S | re.I)
        for tr in rows_tr:
            cells = [clean_html_text(c) for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, re.S | re.I)]
            cells = [c for c in cells if c]
            if len(cells) >= 2:
                c_name = cells[0].lower()
                rate_cell = next((c for c in cells[1:] if "%" in c), "--")
                var_cell = next((c for c in cells[1:] if "bp" in c.lower() or re.fullmatch(r"[+-]?\d+(?:\.\d+)?", c)), "--")
                cb_map[c_name] = {
                    "rate": rate_cell,
                    "change": _extract_bp_change(var_cell) if var_cell != "--" else "--",
                }
    except Exception as exc:
        errors.append(f"WGB CB rates: {sanitize_err(exc)}")

    rows_out = []
    for country_name, slug in WGB_COUNTRIES:
        if time_left() < 20:
            errors.append(f"WGB paused at {country_name}: time budget")
            break
        c_hist = countries_store.setdefault(country_name, {
            "slug": slug,
            "yield_10y_obs": {},
            "cds_10y_obs": {},
            "last_policy_rate": "--",
            "last_policy_change": "--",
        })
        c_hist["slug"] = slug
        y_obs = c_hist.setdefault("yield_10y_obs", {})
        cds_obs = c_hist.setdefault("cds_10y_obs", {})

        cb_info = cb_map.get(country_name.lower()) or next(
            (v for k, v in cb_map.items() if country_name.lower() in k or k in country_name.lower()),
            None,
        )
        policy_rate_str = (cb_info or {}).get("rate") or c_hist.get("last_policy_rate") or "--"
        policy_chg_str = (cb_info or {}).get("change") or c_hist.get("last_policy_change") or "--"
        if cb_info and cb_info.get("rate") and cb_info["rate"] != "--":
            c_hist["last_policy_rate"] = cb_info["rate"]
        if cb_info and cb_info.get("change") and cb_info["change"] != "--":
            c_hist["last_policy_change"] = cb_info["change"]

        wgb_10y_val: float | None = None
        wgb_10y_as_of = today_iso
        try:
            r_10y = requests.get(WGB_10Y_URL_TMPL.format(slug=slug), headers=HTTP_HEADERS, timeout=(5, 12))
            if r_10y.ok:
                m_upd = re.search(r"(\d{1,2}\s+[A-Za-z]{3}\s+\d{4}(?:\s+\d{1,2}:\d{2}\s*GMT[+-]\d+)?)", r_10y.text)
                if m_upd:
                    wgb_10y_as_of = m_upd.group(1)
                m_cur = re.search(r"Current Yield\s*[:\-]?\s*([0-9]+(?:\.[0-9]+)?)\s*%", r_10y.text, re.I)
                if not m_cur:
                    m_cur = re.search(r"yield of\s*([0-9]+(?:\.[0-9]+)?)\s*%", r_10y.text, re.I)
                if m_cur:
                    wgb_10y_val = float(m_cur.group(1))
                    y_obs[today_iso] = wgb_10y_val
        except Exception as exc:
            errors.append(f"WGB 10Y {country_name}: {sanitize_err(exc)}")

        cds_str = "--"
        try:
            r_cds = requests.get(WGB_CDS_URL_TMPL.format(slug=slug), headers=HTTP_HEADERS, timeout=(5, 10))
            if r_cds.ok and "no data available" not in r_cds.text.lower():
                m_cds = re.search(r"(?:10\s*Years?|CDS)[^0-9\-+]{0,40}([+-]?\d+(?:\.\d+)?)\s*(?:bps?|bp)", r_cds.text, re.I)
                if m_cds:
                    cds_str = f"{m_cds.group(1)} bps"
                    try:
                        cds_obs[today_iso] = float(m_cds.group(1))
                    except ValueError:
                        pass
        except Exception:
            pass

        c_hist["yield_10y_obs"] = prune_date_map(y_obs, cutoff_iso)
        c_hist["cds_10y_obs"] = prune_date_map(cds_obs, cutoff_iso)
        hist_stats = compute_changes_from_map(c_hist["yield_10y_obs"])

        if wgb_10y_val is None and hist_stats.get("latest") is not None:
            wgb_10y_val = hist_stats["latest"]
            wgb_10y_as_of = hist_stats.get("as_of") or today_iso

        fred_entry = sov_fred.get(country_name) or {}
        fred_latest = fred_entry.get("latest")
        fred_as_of = fred_entry.get("as_of_label") or fred_entry.get("as_of") or "--"
        gap_bps: float | None = None
        if wgb_10y_val is not None and isinstance(fred_latest, (int, float)):
            gap_bps = round((wgb_10y_val - float(fred_latest)) * 100.0, 1)

        rows_out.append({
            "country": country_name,
            "slug": slug,
            "policy_rate": policy_rate_str,
            "policy_change": policy_chg_str,
            "wgb_10y": round(wgb_10y_val, 3) if wgb_10y_val is not None else None,
            "wgb_10y_as_of": wgb_10y_as_of,
            "cds_10y": cds_str,
            "fred_10y": round(float(fred_latest), 3) if isinstance(fred_latest, (int, float)) else None,
            "fred_as_of": fred_as_of,
            "gap_wgb_vs_fred_bps": gap_bps,
            "chg_1d": hist_stats.get("chg_1d"),
            "chg_1w": hist_stats.get("chg_1w"),
            "chg_1m": hist_stats.get("chg_1m"),
            "chg_3m": hist_stats.get("chg_3m"),
            "chg_ytd": hist_stats.get("chg_ytd"),
            "chg_1y": hist_stats.get("chg_1y"),
        })
        time.sleep(0.2)

    wgb_store["meta"]["last_updated_ist"] = ist_str
    save_json_dict(WGB_HISTORY_FILE, wgb_store)

    repricing_sorted = sorted(
        rows_out,
        key=lambda r: abs(r["gap_wgb_vs_fred_bps"]) if isinstance(r.get("gap_wgb_vs_fred_bps"), (int, float)) else -1.0,
        reverse=True,
    )
    repricing_sec = {
        "note": "Compares current WGB 10Y yield against FRED reference (FRED monthly OECD series use YYYY-MM-01 period labels and typically publish mid-month).",
        "items": repricing_sorted,
    }
    return rows_out, repricing_sec


def _format_bq_event_ist(raw_dt: str) -> str:
    if not raw_dt:
        return "--"
    try:
        dt = datetime.datetime.fromisoformat(str(raw_dt).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST")
    except Exception:
        return str(raw_dt)


def _classify_cal_region_group(country_code: str) -> str:
    c = str(country_code or "").strip().upper()
    if c in {"SA", "AE", "QA", "KW", "OM", "BH"}:
        return "GCC"
    if c in {"IN", "JP", "AU", "NZ", "CN", "KR", "SG"}:
        return "APAC"
    return "US & Europe"


def fetch_biquote_calendar_window(now_utc: datetime.datetime, ist_str: str, errors: list[str]) -> dict:
    """Fetch Biquote calendar (-7d to +7d) without creating a Biquote history DB; group into US & Europe, GCC, APAC."""
    start_utc = (now_utc - datetime.timedelta(days=7)).strftime("%Y-%m-%dT00:00:00Z")
    end_utc = (now_utc + datetime.timedelta(days=7)).strftime("%Y-%m-%dT23:59:59Z")

    queries = [
        ("GCC", {"countries": CAL_GCC_COUNTRIES, "from": start_utc, "to": end_utc, "limit": 300}),
        ("MAJOR", {"countries": CAL_MAJOR_COUNTRIES, "importance": "high", "from": start_utc, "to": end_utc, "limit": 300}),
    ]

    raw_events: list[dict] = []
    for tag, params in queries:
        try:
            resp = requests.get(BIQUOTE_CAL_URL, params=params, headers=HTTP_HEADERS, timeout=(5, 12))
            if resp.status_code == 404:
                continue
            resp.raise_for_status()
            payload = resp.json()
            ev_list = payload.get("events") if isinstance(payload, dict) else (payload if isinstance(payload, list) else [])
            if isinstance(ev_list, list):
                for ev in ev_list:
                    if isinstance(ev, dict):
                        ev["_group_hint"] = tag
                        raw_events.append(ev)
        except Exception as exc:
            errors.append(f"Biquote cal ({tag}): {sanitize_err(exc)}")

    groups = {"US & Europe": [], "GCC": [], "APAC": []}
    seen_keys = set()

    for ev in raw_events:
        country = str(ev.get("country") or ev.get("countryCode") or "").strip().upper()
        indicator = clean_html_text(ev.get("title") or ev.get("indicator") or ev.get("name") or "")
        raw_time = ev.get("time") or ev.get("date") or ev.get("releaseTime") or ""
        if not indicator:
            continue
        dedup_k = f"{country}|{indicator}|{raw_time}"
        if dedup_k in seen_keys:
            continue
        seen_keys.add(dedup_k)

        grp = _classify_cal_region_group(country)
        item_row = {
            "country": country or "--",
            "region": grp,
            "date_ist": _format_bq_event_ist(raw_time),
            "indicator": indicator,
            "actual": str(ev.get("actual")) if ev.get("actual") not in (None, "") else "--",
            "forecast": str(ev.get("forecast")) if ev.get("forecast") not in (None, "") else "--",
            "prior": str(ev.get("previous") if ev.get("previous") not in (None, "") else (ev.get("prior") or "--")),
        }
        groups[grp].append(item_row)

    for grp in groups:
        groups[grp].sort(key=lambda r: r.get("date_ist") or "", reverse=True)

    flat_recent = groups["US & Europe"] + groups["GCC"] + groups["APAC"]
    return {
        "source": "biquote",
        "window_days": "last_7d_to_next_7d",
        "as_of_ist": ist_str,
        "gcc_note": "GCC currently shows sparse/primarily AE & SA releases on Biquote; all/unfiltered priority used for GCC and high importance for US/EU/APAC.",
        "groups": groups,
        "recent": flat_recent,
        "upcoming": [],
    }


def update_yf_history(now_utc: datetime.datetime, ist_str: str, errors: list[str]) -> tuple[dict, int]:
    cutoff_iso = (now_utc.date() - datetime.timedelta(days=MARKET_RETENTION_DAYS)).isoformat()
    start_iso = (now_utc.date() - datetime.timedelta(days=MARKET_LOOKBACK_DAYS)).isoformat()
    end_iso = (now_utc.date() + datetime.timedelta(days=1)).isoformat()

    yf_store = load_json_dict(YF_HISTORY_FILE, {
        "meta": {"source": "yahoo_finance", "created_at_ist": ist_str, "last_updated_ist": ist_str, "window_days": MARKET_RETENTION_DAYS},
        "tickers": {},
    })
    yf_store.setdefault("meta", {})
    yf_store["meta"].setdefault("created_at_ist", ist_str)
    yf_store["meta"]["window_days"] = MARKET_RETENTION_DAYS
    tickers_store = yf_store.setdefault("tickers", {})

    yf_ok = 0
    for cat, items in YF_ASSETS.items():
        for sym, name, detail in items:
            t_entry = tickers_store.setdefault(sym, {"name": name, "category": cat, "detail": detail, "prices": {}})
            t_entry["name"] = name
            t_entry["category"] = cat
            t_entry["detail"] = detail
            prices = t_entry.setdefault("prices", {})
            try:
                df = yf.download(sym, start=start_iso, end=end_iso, interval="1d", auto_adjust=True, progress=False, threads=False)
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
    for cat, items in YF_ASSETS.items():
        rows = []
        for sym, name, detail in items:
            p_map = tickers_store.get(sym, {}).get("prices") or {}
            stats = compute_changes_from_map(p_map, is_pct_return=True)
            rows.append({
                "symbol": sym,
                "name": name,
                "detail": detail,
                "price": round(stats["latest"], 2) if stats.get("latest") is not None else None,
                "prev_close": round(stats["prev_close"], 2) if stats.get("prev_close") is not None else None,
                "pct_1d": stats.get("pct_1d"),
                "pct_1w": stats.get("pct_1w"),
                "pct_1m": stats.get("pct_1m"),
                "pct_3m": stats.get("pct_3m"),
                "pct_ytd": stats.get("pct_ytd"),
                "pct_1y": stats.get("pct_1y"),
                "as_of": stats.get("as_of"),
                "prev_as_of": stats.get("prev_as_of"),
            })
        sections[cat] = rows

    ratios = {}
    for r_key, num_sym, den_sym, r_label in [
        ("gold_silver", "GC=F", "SI=F", "Gold / Silver"),
        ("brent_gold", "BZ=F", "GC=F", "Brent / Gold"),
        ("ndx_spx", "^NDX", "^GSPC", "Nasdaq 100 / S&P 500"),
    ]:
        p_num = tickers_store.get(num_sym, {}).get("prices") or {}
        p_den = tickers_store.get(den_sym, {}).get("prices") or {}
        r_map = {d: (p_num[d] / p_den[d]) for d in p_num.keys() & p_den.keys() if p_den[d]}
        st = compute_changes_from_map(r_map, is_pct_return=True)
        st["label"] = r_label
        ratios[r_key] = st

    sections["ratios"] = ratios
    return sections, yf_ok


def fetch_rss_3d(region_hint: str, topic_hint: str, query: str, cutoff_utc: datetime.datetime, now_utc: datetime.datetime) -> tuple[int, list[dict]]:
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

        snippet = extract_real_snippet(title, source, entry)
        hay = f"{title} {snippet}"
        matches = len(MACRO_FINANCE_RE.findall(hay))
        if matches == 0:
            continue

        link = normalize_link(getattr(entry, "link", ""))
        clean_title = re.sub(r"\s+", " ", title.lower().strip())
        uid = link or f"{clean_title}|{int(dt.timestamp())}"

        cls_out = classify({"title": title, "snippet": snippet, "source": source, "url": link}, region_hint=region_hint)
        reg = cls_out["region"] if cls_out["region"] != "OTH" else LEGACY_REGION_MAP.get(region_hint, "OTH")
        top = cls_out["topic"] if cls_out["topic"] != "OTH" else LEGACY_TOPIC_MAP.get(topic_hint, "OTH")
        tier_bonus = 4 - source_tier(source)

        candidates.append({
            "score": matches + tier_bonus,
            "id": uid,
            "bucket": top,
            "region": reg,
            "topic": top,
            "themes": cls_out["themes"],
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


def gemini_call_json(prompt: str, api_key: str, max_tokens: int = 2400):
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.1,
            "maxOutputTokens": max_tokens,
            "responseMimeType": "application/json",
        },
    }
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
    return json.loads(text)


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
        "- topic: strictly classify using this priority order into one of [\"OTLK\", \"RATC\", \"FICC\", \"EQTY\", \"MACRO\", \"OTH\"]:\n"
        "  1. OTLK = Global/macro/fixed-income/credit outlook articles, 2026/2027 house views, and research reports\n"
        "  2. RATC = Credit ratings and rating actions ONLY when a rating agency (Moody's, Fitch, S&P Global Ratings, DBRS, KBRA, Scope, CRISIL, ICRA, CARE, JCR, R&I, Tassnief) is paired with rating/credit/sovereign/bond/outlook action words (never stock analyst price targets)\n"
        "  3. FICC = Fixed Income, Treasury/sovereign yields, central bank rate expectations/decisions, credit spreads/bank credit/sukuk, Currencies (FX/DXY/USD/EUR/JPY/INR), and Commodities (XAU/USD Gold, XAG/USD Silver, Brent/WTI oil, copper)\n"
        "  4. EQTY = Equity indices and stock market moves\n"
        "  5. MACRO = Core economic data prints only (CPI, PCE, GDP, payrolls/jobs, unemployment, PMI, fiscal budgets)\n"
        "  6. OTH = Market-relevant geopolitics, sanctions, defense/trade policy\n"
        "- importance: integer 1 to 3\n"
        "- summary: if keep is true, write 2 crisp sentences grounded strictly in the provided title, source, and snippet (when snippet is empty, rely ONLY on the title/source without inventing numbers; remember XAU/USD = Gold and XAG/USD = Silver). If keep is false, return \"\".\n\n"
        f"Items:\n{json.dumps(payload_items, ensure_ascii=False)}"
    )

    try:
        parsed = gemini_call_json(prompt, api_key, max_tokens=2400)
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


def update_news_history(now_utc: datetime.datetime, ist_str: str, errors: list[str]) -> tuple[list[dict], dict]:
    retention_ts = int((now_utc - datetime.timedelta(days=WINDOW_RETENTION_DAYS)).timestamp())
    data_1m_ts = int((now_utc - datetime.timedelta(days=DATA_NEWS_DAYS)).timestamp())
    rss_cutoff_utc = now_utc - datetime.timedelta(days=NEWS_LOOKBACK_DAYS)

    news_store = load_json_dict(NEWS_HISTORY_FILE, {
        "meta": {"source": "news", "created_at_ist": ist_str, "last_updated_ist": ist_str, "retention_days": WINDOW_RETENTION_DAYS, "gemini_model": GEMINI_MODEL},
        "items": [],
    })
    news_store.setdefault("meta", {})
    news_store["meta"].setdefault("created_at_ist", ist_str)
    news_store["meta"]["retention_days"] = WINDOW_RETENTION_DAYS
    news_store["meta"]["gemini_model"] = GEMINI_MODEL

    stored_items = [
        it for it in (news_store.get("items") or [])
        if isinstance(it, dict) and int(it.get("ts_epoch") or 0) >= retention_ts
    ]
    known_ids = {str(it.get("id") or normalize_link(it.get("link", ""))).strip() for it in stored_items}
    known_links = {normalize_link(it.get("link", "")) for it in stored_items if it.get("link")}
    token_to_item: list[tuple[set[str], dict]] = [(title_tokens(it.get("title", "")), it) for it in stored_items]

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
                    if not prev_toks or not cand_toks:
                        continue
                    ov = len(cand_toks & prev_toks) / max(1, min(len(cand_toks), len(prev_toks)))
                    if ov >= 0.62:
                        matched_parent = parent_it
                        break
                if matched_parent is not None:
                    # Keep higher-tier primary story; collate secondary source + link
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
    pending = [it for it in stored_items if not it.get("summarized")] + new_unseen
    kept_list = [it for it in stored_items if it.get("summarized")]
    kept_new = 0
    dropped_new = 0
    batches_used = 0

    if pending and gemini_key:
        for b_start in range(0, len(pending), GEMINI_BATCH_SIZE):
            if batches_used >= GEMINI_MAX_BATCHES_PER_RUN or time_left() < 25:
                errors.append("Gemini batch cap or time budget reached; remaining items kept as headline/snippet")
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
                    if reg in ("N.AM", "MENA", "EURO", "APAC", "L.AM", "OTH"):
                        item["region"] = reg
                    if top in ("MACRO", "FICC", "RATC", "EQTY", "OTLK", "OTH"):
                        item["topic"] = top
                        item["bucket"] = top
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
    news_store["items"] = kept_list
    news_store["meta"]["last_updated_ist"] = ist_str
    news_store["meta"]["total_items"] = len(kept_list)
    save_json_dict(NEWS_HISTORY_FILE, news_store)

    recent_1m_news = [it for it in kept_list if int(it.get("ts_epoch") or 0) >= data_1m_ts][:MAX_DATA_NEWS_ITEMS]
    return recent_1m_news, {
        "news_raw_entries": raw_total,
        "news_new_unseen": len(new_unseen),
        "news_collated_dupes": collated_count,
        "news_gemini_batches": batches_used,
        "news_gemini_kept": kept_new,
        "news_gemini_dropped": dropped_new,
        "news_stored_3m": len(kept_list),
        "news_in_data_1m": len(recent_1m_news),
    }


def extract_mcx_from_news(news_items: list[dict]) -> list[dict]:
    mcx_hits = []
    mcx_re = re.compile(r"\b(mcx|gold|silver)\b.*?(?:₹|rs\.?|inr)\s*[0-9,]+(?:\.[0-9]+)?", re.I)
    for it in news_items:
        hay = f"{it.get('title', '')} {it.get('summary', '')}"
        if "mcx" in hay.lower() or "₹" in hay:
            m = mcx_re.search(hay)
            if m:
                metal = "Silver" if "silver" in m.group(1).lower() else "Gold"
                mcx_hits.append({
                    "metal": metal,
                    "quote": m.group(0)[:80],
                    "source": it.get("source", "News"),
                    "link": it.get("link", ""),
                })
                if len(mcx_hits) >= 3:
                    break
    return mcx_hits


def should_refresh_takeaways(prev_data: dict, now_utc: datetime.datetime) -> bool:
    prev_takeaways = prev_data.get("takeaways")
    if not isinstance(prev_takeaways, list) or not prev_takeaways:
        return True
    last_tk_utc = prev_data.get("takeaways_updated_utc")
    if not last_tk_utc:
        return now_utc.hour in TAKEAWAY_REFRESH_HOURS_UTC
    try:
        prev_dt = datetime.datetime.fromisoformat(str(last_tk_utc))
        if prev_dt.tzinfo is None:
            prev_dt = prev_dt.replace(tzinfo=datetime.timezone.utc)
        age_hours = (now_utc - prev_dt).total_seconds() / 3600.0
        if age_hours >= 13.0:
            return True
        if now_utc.hour in TAKEAWAY_REFRESH_HOURS_UTC and age_hours >= TAKEAWAY_MIN_AGE_HOURS:
            return True
    except Exception:
        return True
    return False


def build_rule_takeaways(ust_curve: dict, yield_spreads: dict, fred_sec: dict, yf_sec: dict, news_3d: list[dict]) -> list[dict]:
    takeaways = []
    ust_10y = (ust_curve or {}).get("10Y") or {}
    ust_2y = (ust_curve or {}).get("2Y") or {}
    spread_2s10s = (yield_spreads or {}).get("2s10s_bps") or {}
    hy_oas = (fred_sec.get("credit_oas") or {}).get("us_hy_oas") or {}
    ig_oas = (fred_sec.get("credit_oas") or {}).get("us_ig_oas") or {}

    def pick_links(kws: list[str], topics: list[str]) -> list[dict]:
        out_links = []
        seen = set()
        for n in news_3d:
            hay = f"{n.get('title', '')} {n.get('summary', '')}".lower()
            if any(re.search(rf"\b{re.escape(k)}\b", hay) for k in kws):
                lk = n.get("link") or ""
                if lk and lk not in seen:
                    seen.add(lk)
                    out_links.append({"source": n.get("source", "News"), "link": lk})
                    if len(out_links) >= 3:
                        return out_links
        for n in news_3d:
            if (n.get("topic") or "").upper() in topics:
                lk = n.get("link") or ""
                if lk and lk not in seen:
                    seen.add(lk)
                    out_links.append({"source": n.get("source", "News"), "link": lk})
                    if len(out_links) >= 3:
                        break
        return out_links

    if ust_10y.get("latest") is not None:
        d10 = ust_10y.get("chg_1w")
        d2 = ust_2y.get("chg_1w")
        s_val = spread_2s10s.get("latest")
        if isinstance(d10, (int, float)) and isinstance(d2, (int, float)) and isinstance(s_val, (int, float)):
            takeaways.append({
                "theme": "Rates & Curve",
                "text": f"10Y Treasury par yield sits at {ust_10y['latest']:.2f}% (1W {round(d10 * 100):+d} bps) vs 2Y at {ust_2y.get('latest', 0):.2f}% (1W {round(d2 * 100):+d} bps), putting 2s10s at {s_val:+.0f} bps.",
                "links": pick_links(["treasury", "yield", "curve", "bond"], ["FICC"]),
            })

    fed_links = pick_links(["fed", "fomc", "powell", "rate hike", "rate cut"], ["FICC", "MACRO"])
    takeaways.append({
        "theme": "US Rate Expectations",
        "text": "U.S. rate expectations remain driven by incoming payrolls, inflation prints, and FOMC rate-path commentary.",
        "links": fed_links,
    })

    if hy_oas.get("latest") is not None and ig_oas.get("latest") is not None:
        takeaways.append({
            "theme": "Credit",
            "text": f"US HY OAS stands at {round(hy_oas['latest'] * 100)} bps (1W {round((hy_oas.get('chg_1w') or 0) * 100):+d} bps) vs US IG OAS at {round(ig_oas['latest'] * 100)} bps (1W {round((ig_oas.get('chg_1w') or 0) * 100):+d} bps).",
            "links": pick_links(["credit", "rating", "sukuk", "spread", "default", "bank"], ["RATC", "FICC"]),
        })

    commods = {r["symbol"]: r for r in (yf_sec.get("commodities") or [])}
    if "BZ=F" in commods and commods["BZ=F"].get("price") is not None:
        brent = commods["BZ=F"]
        gold = commods.get("GC=F") or {}
        g_txt = f"; Gold spot at ${gold['price']:,.2f}/oz (1W {gold.get('pct_1w', 0):+.1f}%)" if gold.get("price") is not None else ""
        takeaways.append({
            "theme": "Commodities",
            "text": f"Brent crude trades at ${brent['price']:.2f}/bbl (1D {brent.get('pct_1d', 0):+.1f}%, 1W {brent.get('pct_1w', 0):+.1f}%){g_txt}.",
            "links": pick_links(["oil", "brent", "opec", "gold", "silver", "copper"], ["FICC"]),
        })

    eqs = {r["symbol"]: r for r in (yf_sec.get("equities") or [])}
    if "^GSPC" in eqs and eqs["^GSPC"].get("price") is not None:
        spx = eqs["^GSPC"]
        nifty = eqs.get("^NSEI") or {}
        n_txt = f"; Nifty 50 at {nifty['price']:,.0f} (1W {nifty.get('pct_1w', 0):+.1f}%)" if nifty.get("price") is not None else ""
        takeaways.append({
            "theme": "Equities",
            "text": f"S&P 500 sits at {spx['price']:,.0f} (1D {spx.get('pct_1d', 0):+.1f}%, 1W {spx.get('pct_1w', 0):+.1f}%){n_txt}.",
            "links": pick_links(["stocks", "equities", "s&p", "nasdaq", "nifty", "sensex", "kospi"], ["EQTY"]),
        })

    fxs = {r["symbol"]: r for r in (yf_sec.get("fx") or [])}
    if "DX-Y.NYB" in fxs and fxs["DX-Y.NYB"].get("price") is not None:
        dxy = fxs["DX-Y.NYB"]
        inr = fxs.get("USDINR=X") or {}
        i_txt = f"; USD/INR at {inr['price']:.2f} (1W {inr.get('pct_1w', 0):+.1f}%)" if inr.get("price") is not None else ""
        takeaways.append({
            "theme": "FX",
            "text": f"DXY is at {dxy['price']:.2f} (1D {dxy.get('pct_1d', 0):+.1f}%, 1W {dxy.get('pct_1w', 0):+.1f}%){i_txt}.",
            "links": pick_links(["dollar", "dxy", "rupee", "yen", "euro", "fx", "currency"], ["FICC"]),
        })

    return takeaways


def build_takeaways_twice_daily(
    prev_data: dict,
    ust_curve: dict,
    yield_spreads: dict,
    fred_sec: dict,
    yf_sec: dict,
    news_items: list[dict],
    now_utc: datetime.datetime,
    errors: list[str],
) -> tuple[list[dict], str]:
    cutoff_3d_ts = int((now_utc - datetime.timedelta(days=3)).timestamp())
    news_3d = [n for n in news_items if int(n.get("ts_epoch") or 0) >= cutoff_3d_ts] or news_items[:30]

    if not should_refresh_takeaways(prev_data, now_utc):
        return prev_data.get("takeaways") or build_rule_takeaways(ust_curve, yield_spreads, fred_sec, yf_sec, news_3d), str(prev_data.get("takeaways_updated_utc") or now_utc.isoformat())

    fallback_list = build_rule_takeaways(ust_curve, yield_spreads, fred_sec, yf_sec, news_3d)
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not gemini_key or time_left() < 20:
        return fallback_list, now_utc.isoformat()

    oas = fred_sec.get("credit_oas") or {}
    metrics_snap = {
        "ust_2y": (ust_curve or {}).get("2Y"),
        "ust_10y": (ust_curve or {}).get("10Y"),
        "ust_30y": (ust_curve or {}).get("30Y"),
        "spread_2s10s_bps": (yield_spreads or {}).get("2s10s_bps"),
        "spread_5s30s_bps": (yield_spreads or {}).get("5s30s_bps"),
        "us_ig_oas": oas.get("us_ig_oas"),
        "us_hy_oas": oas.get("us_hy_oas"),
        "us_hy_ig_spread": oas.get("us_hy_ig_spread"),
        "commodities": yf_sec.get("commodities"),
        "equities": yf_sec.get("equities"),
        "fx": yf_sec.get("fx"),
    }

    news_digest = [
        {
            "idx": i,
            "region": n.get("region"),
            "topic": n.get("topic"),
            "source": n.get("source"),
            "title": n.get("title"),
            "summary": n.get("summary") or n.get("snippet", ""),
            "link": n.get("link"),
        }
        for i, n in enumerate(news_3d[:45])
    ]

    prompt = (
        "You are an institutional fixed-income, credit, and macro strategist.\n"
        "Using the market numbers provided AND prioritizing recent intraday/latest market levels reported in the 1D-3D news when API closes lag, return ONLY valid JSON (no markdown fences) as a JSON array of 6 objects.\n"
        "Required themes in exact order:\n"
        "1. \"Rates & Curve\"\n"
        "2. \"US Rate Expectations\"\n"
        "3. \"Credit\"\n"
        "4. \"Commodities\"\n"
        "5. \"Equities\"\n"
        "6. \"FX\"\n\n"
        "For each object:\n"
        "- theme: exact theme string above\n"
        "- text: 2 crisp sentences combining the table levels/bps/% moves with the key 1D-3D news drivers and latest news-reported market levels (never invent numbers; note spread_2s10s_bps.latest is already in bps)\n"
        "- news_indices: array of 2 to 3 integer idx values from the news list that directly support that specific theme\n\n"
        f"Market Metrics:\n{json.dumps(metrics_snap, ensure_ascii=False)}\n\n"
        f"1D-3D News:\n{json.dumps(news_digest, ensure_ascii=False)}"
    )

    try:
        parsed = gemini_call_json(prompt, gemini_key, max_tokens=1600)
        if not isinstance(parsed, list) or not parsed:
            return fallback_list, now_utc.isoformat()
        fb_by_theme = {item["theme"]: item for item in fallback_list}
        merged = []
        for row in parsed:
            if not isinstance(row, dict):
                continue
            th = str(row.get("theme") or "").strip()
            txt = clean_html_text(row.get("text", ""))
            if not th or not txt:
                continue
            links = []
            seen_lk = set()
            for idx in (row.get("news_indices") or []):
                if isinstance(idx, int) and 0 <= idx < len(news_digest):
                    nd = news_digest[idx]
                    lk = nd.get("link") or ""
                    if lk and lk not in seen_lk:
                        seen_lk.add(lk)
                        links.append({"source": nd.get("source") or "News", "link": lk})
                        if len(links) >= 3:
                            break
            if not links and th in fb_by_theme:
                links = fb_by_theme[th].get("links") or []
            merged.append({"theme": th, "text": txt, "links": links})
        return (merged if len(merged) >= 4 else fallback_list), now_utc.isoformat()
    except Exception as exc:
        errors.append(f"Takeaways Gemini fallback: {sanitize_err(exc, api_key=gemini_key)}")
        return fallback_list, now_utc.isoformat()


def main() -> None:
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    ist_str = now_utc.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST")
    prev_data = load_json_dict(DATA_OUT_FILE, {})
    errors: list[str] = []

    fred_sec, fred_ok = update_fred_history(now_utc, ist_str, errors)
    ust_curve, yield_spreads, ust_summary_line = update_ust_par_curve(now_utc, ist_str, fred_sec.get("ust_cmt") or {}, errors)
    sov_10y, repricing_comp = update_wgb_and_sovereigns(now_utc, ist_str, fred_sec.get("sov_fred") or {}, errors)
    yf_sec, yf_ok = update_yf_history(now_utc, ist_str, errors)
    calendar_sec = fetch_biquote_calendar_window(now_utc, ist_str, errors)
    news_1m, news_stats = update_news_history(now_utc, ist_str, errors)
    mcx_news = extract_mcx_from_news(news_1m)
    takeaways, takeaways_ts = build_takeaways_twice_daily(prev_data, ust_curve, yield_spreads, fred_sec, yf_sec, news_1m, now_utc, errors)

    out = {
        "generated_at_utc": now_utc.isoformat(),
        "generated_at_ist": ist_str,
        "takeaways_updated_utc": takeaways_ts,
        "diagnostics": {
            "errors": errors,
            "fred_ok": fred_ok,
            "yf_ok": yf_ok,
            "ust_par_10y_as_of": (ust_curve.get("10Y") or {}).get("as_of"),
            "wgb_countries_count": len(sov_10y),
            "cal_recent_count": len(calendar_sec.get("recent") or []),
            **news_stats,
            "elapsed_sec": round(time.monotonic() - START_TS, 1),
        },
        "ust_summary_line": ust_summary_line,
        "ust_curve": ust_curve,
        "ust_cmt_ref": fred_sec["ust_cmt"],
        "sov_10y": sov_10y,
        "sovereign_repricing": repricing_comp,
        "credit_oas": fred_sec["credit_oas"],
        "yield_spreads": yield_spreads,
        "equities": yf_sec["equities"],
        "commodities": yf_sec["commodities"],
        "mcx_news": mcx_news,
        "fx": yf_sec["fx"],
        "ratios": yf_sec["ratios"],
        "calendar": calendar_sec,
        "takeaways": takeaways,
        "news": news_1m,
    }

    save_json_dict(DATA_OUT_FILE, out)
    print(
        f"Updated {DATA_OUT_FILE} in {out['diagnostics']['elapsed_sec']}s | "
        f"FRED={fred_ok}, YF={yf_ok}, WGB={len(sov_10y)}, Cal={len(calendar_sec.get('recent') or [])}, "
        f"News(1M/3M)={news_stats['news_in_data_1m']}/{news_stats['news_stored_3m']}, Errors={len(errors)}",
        flush=True,
    )


if __name__ == "__main__":
    main()
