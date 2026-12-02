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

IST = ZoneInfo("Asia/Kolkata")
START_TS = time.monotonic()
SCRIPT_BUDGET_SEC = 240.0

FRED_HISTORY_FILE = "Fred_history.json"
YF_HISTORY_FILE = "yf_history.json"
BQ_HISTORY_FILE = "bq_history.json"
NEWS_HISTORY_FILE = "news_history.json"
DATA_OUT_FILE = "data.json"

MARKET_RETENTION_DAYS = 730   # 2 years in Fred_history.json & yf_history.json
WINDOW_RETENTION_DAYS = 92    # 3 months in news_history.json & bq_history.json
DATA_NEWS_DAYS = 30           # 1 month of news in lean data.json
DATA_CAL_DAYS = 14            # 2 weeks past + 2 weeks upcoming in lean data.json
MARKET_LOOKBACK_DAYS = 10     # ~1 week + overlap buffer per incremental run
NEWS_LOOKBACK_DAYS = 3        # 3-day incremental RSS fetch window

FRED_OBS_URL = "https://api.stlouisfed.org/fred/series/observations"
FRED_SLEEP_SEC = 0.25
YF_SLEEP_SEC = 0.15

RSS_SLEEP_RANGE = (1.3, 2.3)
MAX_ITEMS_PER_QUERY = 25

GEMINI_MODEL = "gemini-3.5-flash-lite"
GEMINI_URL = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
GEMINI_BATCH_SIZE = 12
GEMINI_MAX_BATCHES_PER_RUN = 5
GEMINI_BATCH_SLEEP_SEC = 3.8

# Refresh Gemini takeaways twice daily (around morning/afternoon UTC windows or if missing/forced)
TAKEAWAY_REFRESH_HOURS_UTC = {3, 14}
TAKEAWAY_MIN_AGE_HOURS = 8.0

FRED_SERIES = {
    "ust": {
        "1M": "DGS1MO",
        "3M": "DGS3MO",
        "6M": "DGS6MO",
        "1Y": "DGS1",
        "2Y": "DGS2",
        "5Y": "DGS5",
        "10Y": "DGS10",
        "30Y": "DGS30",
    },
    "sov_10y": {
        "Euro Area": "IRLTLT01DEM156N",
        "France": "IRLTLT01FRM156N",
        "Italy": "IRLTLT01ITM156N",
        "United Kingdom": "IRLTLT01GBM156N",
        "Japan": "IRLTLT01JPM156N",
        "Switzerland": "IRLTLT01CHM156N",
        "Canada": "IRLTLT01CAM156N",
        "Australia": "IRLTLT01AUM156N",
        "Sweden": "IRLTLT01SEM156N",
        "Norway": "IRLTLT01NOM156N",
        "India": "INDIRLTLT01STM",
    },
    "credit": {
        "us_ig_oas": "BAMLC0A0CM",
        "us_aaa_oas": "BAMLC0A1CAAA",
        "us_aa_oas": "BAMLC0A2CAA",
        "us_a_oas": "BAMLC0A3CA",
        "us_bbb_oas": "BAMLC0A4CBBB",
        "us_hy_oas": "BAMLH0A0HYM2",
        "us_bb_oas": "BAMLH0A1HYBB",
        "us_b_oas": "BAMLH0A2HYB",
        "us_ccc_oas": "BAMLH0A3HYC",
        "euro_hy_oas": "BAMLHE00EHYIOAS",
        "euro_em_corp_oas": "BAMLEMEBCRPIEOAS",
        "em_corp_oas": "BAMLEMCBPIOAS",
    },
    "macro_series": {
        "us_cpi": "CPIAUCSL",
        "us_core_cpi": "CPILFESL",
        "us_pce": "PCEPI",
        "us_core_pce": "PCEPILFE",
        "us_unemp": "UNRATE",
        "us_claims": "ICSA",
        "us_gdp": "A191RL1Q225SBEA",
    },
}

CREDIT_OAS_LABELS = {
    "us_ig_oas": "US Corporate IG OAS",
    "us_aaa_oas": "US IG AAA OAS",
    "us_aa_oas": "US IG AA OAS",
    "us_a_oas": "US IG A OAS",
    "us_bbb_oas": "US IG BBB OAS",
    "us_hy_oas": "US High Yield OAS",
    "us_bb_oas": "US HY BB OAS",
    "us_b_oas": "US HY Single-B OAS",
    "us_ccc_oas": "US HY CCC & Lower OAS",
    "euro_hy_oas": "Euro High Yield OAS",
    "euro_em_corp_oas": "Euro EM Corporate Plus OAS",
    "em_corp_oas": "EM Corporate Plus OAS",
}

YF_ASSETS = {
    "equities": [
        ("^GSPC", "S&P 500", "N.AM"),
        ("^NDX", "Nasdaq 100", "N.AM"),
        ("^DJI", "Dow Jones Industrial Average", "N.AM"),
        ("^RUT", "Russell 2000", "N.AM"),
        ("^FTSE", "FTSE 100", "EURO"),
        ("^GDAXI", "DAX", "EURO"),
        ("^STOXX50E", "EURO STOXX 50", "EURO"),
        ("^NSEI", "Nifty 50", "APAC"),
        ("^BSESN", "S&P BSE Sensex", "APAC"),
        ("^N225", "Nikkei 225", "APAC"),
        ("^KS11", "KOSPI", "APAC"),
        ("^HSI", "Hang Seng", "APAC"),
        ("000001.SS", "Shanghai Composite", "APAC"),
    ],
    "commodities": [
        ("BZ=F", "Brent Crude", "USD / bbl"),
        ("CL=F", "WTI Crude", "USD / bbl"),
        ("GC=F", "Gold Spot", "USD / oz"),
        ("SI=F", "Silver", "USD / oz"),
        ("HG=F", "Copper", "USD / lb"),
    ],
    "fx": [
        ("DX-Y.NYB", "DXY", ""),
        ("EURUSD=X", "EUR/USD", ""),
        ("GBPUSD=X", "GBP/USD", ""),
        ("USDJPY=X", "USD/JPY", ""),
        ("USDCHF=X", "USD/CHF", ""),
        ("USDCNY=X", "USD/CNY", ""),
        ("USDINR=X", "USD/INR", ""),
    ],
}

NEWS_QUERIES = [
    ("N.AM", "FICC", '(US OR Fed OR FOMC OR Treasury) (bonds OR yields OR bank OR FDIC OR sukuk OR curve OR FX OR dollar) when:3d'),
    ("MENA", "FICC", '(GCC OR Saudi OR UAE OR Qatar OR Kuwait OR Oman OR Bahrain) (oil OR Brent OR OPEC OR sukuk OR bond OR rating OR PMI OR GDP OR budget) when:3d'),
    ("APAC", "FICC", '(India OR RBI OR Rupee OR Japan OR BoJ OR JGB OR China OR Korea) (repo OR "G-Sec" OR CPI OR GDP OR inflation OR bond OR rate) when:3d'),
    ("EURO", "FICC", '(ECB OR BoE OR Eurozone OR UK OR Germany OR France OR Italy) (Bund OR OAT OR BTP OR gilt OR rate OR inflation OR yield) when:3d'),
    ("OTH", "RATC", '("credit rating" OR "sovereign rating" OR "Moody\'s" OR Fitch OR "S&P Global Ratings" OR S&P) (downgrade OR upgrade OR outlook OR affirmed OR watchlist) when:3d'),
    ("OTH", "OTLK", '("market outlook" OR "credit outlook" OR "rate outlook" OR "2026 outlook" OR "2027 outlook" OR "fixed income outlook" OR "research report") when:3d'),
    ("APAC", "FICC", '(MCX OR India) (gold OR silver OR "per 10 grams" OR "per kg" OR bullion) when:3d'),
]

EXCLUDE_TITLE_RE = re.compile(
    r"\b(horoscope|astrology|celebrity|bollywood|hollywood|cricket|ipl|football|soccer|"
    r"recipe|weight loss|lottery|coupon|promo code|best stocks to buy now|meme coin|airdrop)\b",
    re.I,
)

MACRO_FINANCE_RE = re.compile(
    r"\b(fed|fomc|powell|treasury|yield|yields|bond|bonds|spread|oas|cds|credit|rating|downgrade|upgrade|"
    r"moody|fitch|s&p|sukuk|sovereign|inflation|cpi|pce|gdp|pmi|unemployment|payrolls|jobs|rate|rates|"
    r"rbi|ecb|boe|boj|snb|boc|rba|opec|brent|wti|crude|oil|gold|silver|xau|xag|rupee|inr|usd|eur|gbp|jpy|"
    r"nifty|sensex|s&p 500|nasdaq|kospi|bank|banking|liquidity|repo|g-sec|bund|gilt|jgb|gcc|saudi|uae|qatar|kuwait|oman|bahrain|outlook)\b",
    re.I,
)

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


def infer_region(hay: str, fallback: str) -> str:
    h = hay.lower()
    if any(k in h for k in ("saudi", "uae", "dubai", "abu dhabi", "qatar", "kuwait", "oman", "bahrain", "gcc", "mena", "aramco", "sukuk")):
        return "MENA"
    if any(k in h for k in ("india", "rbi", "rupee", "nifty", "sensex", "mumbai", "g-sec", "mcx", "boj", "japan", "jgb", "yen", "china", "pboc", "korea", "kospi", "asia")):
        return "APAC"
    if any(k in h for k in ("ecb", "boe", "eurozone", "germany", "bund", "france", "italy", "btp", "uk", "gilt", "ftse", "dax")):
        return "EURO"
    if any(k in h for k in ("brazil", "mexico", "latam", "bovespa", "banxico", "bcb")):
        return "L.AM"
    if any(k in h for k in ("fed", "fomc", "powell", "treasury", "wall street", "s&p 500", "nasdaq", "us ", "u.s.", "canada", "boc")):
        return "N.AM"
    return fallback if fallback in ("N.AM", "MENA", "EURO", "APAC", "L.AM") else "OTH"


def detect_topic(hay: str, fallback: str) -> str:
    h = hay.lower()
    if any(k in h for k in ("outlook", "house view", "research report", "2026 outlook", "2027 outlook")):
        return "OTLK"
    if any(k in h for k in ("credit rating", "sovereign rating", "downgrade", "upgrade", "watchlist", "affirmed", "moody", "fitch", "s&p")):
        return "RATC"
    if any(k in h for k in ("yield", "treasury", "fomc", "rate cut", "rate hike", "repo", "spread", "oas", "cds", "sukuk", "private credit", "bank failure", "oil", "brent", "wti", "opec", "gold", "silver", "xau", "xag", "copper", "rupee", "inr", "dollar", "dxy", "yen", "euro", "fx", "currency")):
        return "FICC"
    if any(k in h for k in ("nifty", "sensex", "s&p 500", "nasdaq", "kospi", "ftse", "dax", "equities", "stocks")):
        return "EQTY"
    if any(k in h for k in ("cpi", "pce", "inflation", "gdp", "pmi", "unemployment", "payrolls", "jobs", "budget", "fiscal")):
        return "MACRO"
    return fallback if fallback in ("MACRO", "FICC", "RATC", "EQTY", "OTLK") else "OTH"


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

    out = {
        "latest": round(latest_val, 4),
        "prior_1d": round(prior_1d, 4) if prior_1d is not None else None,
        "as_of": latest_dt_str,
        "as_of_label": latest_dt_str,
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

    if not api_key:
        errors.append("FRED skipped: FRED_API_KEY missing")
    else:
        for group_name, mapping in FRED_SERIES.items():
            if time_left() < 25:
                errors.append(f"FRED paused at {group_name}: script time budget")
                break
            for label, sid in mapping.items():
                entry = series_map.setdefault(sid, {"group": group_name, "label": label, "observations": {}})
                entry["group"] = group_name
                entry["label"] = label
                obs_dict = entry.setdefault("observations", {})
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
        for label, sid in FRED_SERIES["ust"].items()
    }
    sov_10y = {
        label: compute_changes_from_map(series_map.get(sid, {}).get("observations") or {})
        for label, sid in FRED_SERIES["sov_10y"].items()
    }
    credit_oas = {}
    for key_name, sid in FRED_SERIES["credit"].items():
        row = compute_changes_from_map(series_map.get(sid, {}).get("observations") or {})
        row["label"] = CREDIT_OAS_LABELS.get(key_name, key_name)
        credit_oas[key_name] = row

    obs_ig = series_map.get("BAMLC0A0CM", {}).get("observations") or {}
    obs_hy = series_map.get("BAMLH0A0HYM2", {}).get("observations") or {}
    common_hy_ig = {d: (obs_hy[d] - obs_ig[d]) for d in obs_hy.keys() & obs_ig.keys()}
    hy_ig_row = compute_changes_from_map(common_hy_ig)
    hy_ig_row["label"] = "US HY − IG Spread"
    credit_oas["us_hy_ig_spread"] = hy_ig_row

    spread_pairs = [
        ("2s5s_bps", "DGS2", "DGS5"),
        ("2s10s_bps", "DGS2", "DGS10"),
        ("5s10s_bps", "DGS5", "DGS10"),
        ("2s30s_bps", "DGS2", "DGS30"),
        ("5s30s_bps", "DGS5", "DGS30"),
    ]
    yield_spreads = {}
    for sp_key, short_sid, long_sid in spread_pairs:
        s_obs = series_map.get(short_sid, {}).get("observations") or {}
        l_obs = series_map.get(long_sid, {}).get("observations") or {}
        common = {d: (l_obs[d] - s_obs[d]) for d in l_obs.keys() & s_obs.keys()}
        yield_spreads[sp_key] = compute_changes_from_map(common, is_bps_diff=True)

    return {
        "ust_curve": ust_curve,
        "sov_10y": sov_10y,
        "credit_oas": credit_oas,
        "yield_spreads": yield_spreads,
    }, ok_count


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
                "pct_1d": stats.get("pct_1d"),
                "pct_1w": stats.get("pct_1w"),
                "pct_1m": stats.get("pct_1m"),
                "pct_3m": stats.get("pct_3m"),
                "pct_1y": stats.get("pct_1y"),
                "as_of": stats.get("as_of"),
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


def parse_cal_date_ist(date_ist_str: str) -> datetime.datetime | None:
    d_part = str(date_ist_str or "").split(",")[0].strip()
    for fmt in ("%d %b %Y", "%d %B %Y", "%Y-%m-%d"):
        try:
            return datetime.datetime.strptime(d_part, fmt).replace(tzinfo=IST)
        except ValueError:
            continue
    return None


def update_bq_history(prev_data: dict, now_utc: datetime.datetime, ist_str: str) -> dict:
    now_ist = now_utc.astimezone(IST)
    today_ist = now_ist.date()
    cutoff_3m = today_ist - datetime.timedelta(days=WINDOW_RETENTION_DAYS)
    cutoff_2w = today_ist - datetime.timedelta(days=DATA_CAL_DAYS)
    horizon_2w = today_ist + datetime.timedelta(days=DATA_CAL_DAYS)

    bq_store = load_json_dict(BQ_HISTORY_FILE, {
        "meta": {"source": "biquote", "created_at_ist": ist_str, "last_updated_ist": ist_str, "retention_days": WINDOW_RETENTION_DAYS},
        "events": {},
    })
    bq_store.setdefault("meta", {})
    bq_store["meta"].setdefault("created_at_ist", ist_str)
    bq_store["meta"]["retention_days"] = WINDOW_RETENTION_DAYS
    events_map = bq_store.setdefault("events", {})

    cal_src = prev_data.get("calendar") if isinstance(prev_data.get("calendar"), dict) else {}

    events_map = {
        k: v for k, v in events_map.items()
        if isinstance(v, dict) and v.get("bucket") == "recent"
    }

    for ev in cal_src.get("recent") or []:
        if not isinstance(ev, dict):
            continue
        dt_str = str(ev.get("date_ist") or "").strip()
        d_only = dt_str.split(",")[0].strip()
        reg = str(ev.get("region") or "").strip()
        ind = str(ev.get("indicator") or "").strip()
        if not (d_only and ind):
            continue
        ev_id = f"{d_only}|{reg}|{ind}"
        old = events_map.get(ev_id, {})
        act = ev.get("actual") if ev.get("actual") not in (None, "", "--") else old.get("actual", "--")
        fc = ev.get("forecast") if ev.get("forecast") not in (None, "", "--") else old.get("forecast", "--")
        pr = ev.get("prior") if ev.get("prior") not in (None, "", "--") else old.get("prior", "--")
        events_map[ev_id] = {
            "date_ist": dt_str,
            "region": reg,
            "indicator": ind,
            "actual": act,
            "forecast": fc,
            "prior": pr,
            "bucket": "recent",
            "updated_ist": ist_str,
        }

    for ev in cal_src.get("upcoming") or []:
        if not isinstance(ev, dict):
            continue
        dt_str = str(ev.get("date_ist") or "").strip()
        reg = str(ev.get("region") or "").strip()
        ind = str(ev.get("indicator") or "").strip()
        if not (dt_str and ind):
            continue
        ev_id = f"{dt_str}|{reg}|{ind}"
        events_map[ev_id] = {
            "date_ist": dt_str,
            "region": reg,
            "indicator": ind,
            "actual": ev.get("actual") or "--",
            "forecast": ev.get("forecast") or "--",
            "prior": ev.get("prior") or "--",
            "bucket": "upcoming",
            "updated_ist": ist_str,
        }

    pruned_events = {}
    for ev_id, ev in events_map.items():
        parsed_dt = parse_cal_date_ist(ev.get("date_ist", ""))
        if parsed_dt and parsed_dt.date() < cutoff_3m:
            continue
        pruned_events[ev_id] = ev

    bq_store["events"] = pruned_events
    bq_store["meta"]["last_updated_ist"] = ist_str
    save_json_dict(BQ_HISTORY_FILE, bq_store)

    recent_2w = []
    upcoming_2w = []
    for ev in pruned_events.values():
        parsed_dt = parse_cal_date_ist(ev.get("date_ist", ""))
        ev_d = parsed_dt.date() if parsed_dt else None
        if ev.get("bucket") == "recent":
            if ev_d is None or (cutoff_2w <= ev_d <= today_ist):
                recent_2w.append(ev)
        else:
            if ev_d is None or (today_ist <= ev_d <= horizon_2w):
                upcoming_2w.append(ev)

    recent_2w.sort(key=lambda e: parse_cal_date_ist(e.get("date_ist", "")) or datetime.datetime.min.replace(tzinfo=IST), reverse=True)
    upcoming_2w.sort(key=lambda e: parse_cal_date_ist(e.get("date_ist", "")) or datetime.datetime.min.replace(tzinfo=IST), reverse=True)

    return {
        "source": cal_src.get("source") or "biquote",
        "as_of_ist": ist_str,
        "as_of_date_ist": today_ist.isoformat(),
        "window_start_ist": cutoff_2w.isoformat(),
        "window_end_ist": horizon_2w.isoformat(),
        "recent": recent_2w,
        "upcoming": upcoming_2w,
    }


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
        candidates.append({
            "score": matches,
            "id": uid,
            "bucket": topic_hint,
            "region": infer_region(hay, region_hint),
            "topic": detect_topic(hay, topic_hint),
            "title": title,
            "snippet": snippet,
            "summary": "",
            "summarized": False,
            "source": source,
            "published_ist": dt.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST"),
            "ts_epoch": int(dt.timestamp()),
            "link": link,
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
        "- keep: boolean (true ONLY if relevant to central banks, sovereign/corporate bonds, yields, credit spreads, ratings, sukuk, macro prints, FX, commodities, equities, or outlook/research reports; false for retail stock picks, fluff, or near-duplicate stories)\n"
        "- region: one of [\"N.AM\", \"MENA\", \"EURO\", \"APAC\", \"L.AM\", \"OTH\"]\n"
        "- topic: strictly classify using this priority order into one of [\"OTLK\", \"RATC\", \"FICC\", \"EQTY\", \"MACRO\", \"OTH\"]:\n"
        "  1. OTLK = Global/macro/fixed-income/credit outlook articles, 2026/2027 house views, and research reports\n"
        "  2. RATC = Credit ratings and rating actions (downgrade/upgrade/affirmation/outlook change by Moody's, Fitch, S&P, etc.)\n"
        "  3. FICC = Fixed Income, Treasury/sovereign yields, central bank rate expectations/decisions, credit spreads/bank credit/sukuk, Currencies (FX/DXY/USD/EUR/JPY/INR), and Commodities (XAU/USD Gold, XAG/USD Silver, Brent/WTI oil, copper)\n"
        "  4. EQTY = Equity indices and stock market moves\n"
        "  5. MACRO = Core economic data prints only (CPI, PCE, GDP, payrolls/jobs, unemployment, PMI, fiscal budgets)\n"
        "  6. OTH = Market-relevant geopolitics, sanctions, defense/trade policy\n"
        "- importance: integer 1 to 3 (3 = central bank decision, rating action, major macro print, systemic bank event; 2 = actionable market/credit/commodity/outlook item; 1 = minor chatter)\n"
        "- summary: if keep is true, write 2 crisp sentences grounded strictly in the provided title, source, and snippet (when snippet is empty, rely ONLY on the title/source without inventing numbers or details; remember XAU/USD = Gold and XAG/USD = Silver). If keep is false, return \"\".\n\n"
        f"Items:\n{json.dumps(payload_items, ensure_ascii=False)}"
    )

    try:
        parsed = gemini_call_json(prompt, api_key, max_tokens=2400)
        if not isinstance(parsed, list):
            return {}, "Gemini returned non-list JSON"
        return {row["idx"]: row for row in parsed if isinstance(row, dict) and isinstance(row.get("idx"), int)}, None
    except Exception as exc:
        return {}, sanitize_err(exc, api_key=api_key)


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
    known_tokens = [title_tokens(it.get("title", "")) for it in stored_items]

    raw_total = 0
    new_unseen = []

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
    batches_used = 0

    if pending and gemini_key:
        for b_start in range(0, len(pending), GEMINI_BATCH_SIZE):
            if batches_used >= GEMINI_MAX_BATCHES_PER_RUN or time_left() < 25:
                if batches_used >= GEMINI_MAX_BATCHES_PER_RUN:
                    errors.append(f"Gemini capped at {GEMINI_MAX_BATCHES_PER_RUN} batches this hour; remaining items kept as headline/snippet")
                else:
                    errors.append("Gemini paused: script time budget")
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
                    if isinstance(dec.get("importance"), int):
                        item["importance"] = dec["importance"]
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

    recent_1m_news = [it for it in kept_list if int(it.get("ts_epoch") or 0) >= data_1m_ts]
    return recent_1m_news, {
        "news_raw_entries": raw_total,
        "news_new_unseen": len(new_unseen),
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


def build_rule_takeaways(fred_sec: dict, yf_sec: dict, news_3d: list[dict]) -> list[dict]:
    takeaways = []
    ust_10y = (fred_sec.get("ust_curve") or {}).get("10Y") or {}
    ust_2y = (fred_sec.get("ust_curve") or {}).get("2Y") or {}
    spread_2s10s = (fred_sec.get("yield_spreads") or {}).get("2s10s_bps") or {}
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
                "text": f"10Y UST sits at {ust_10y['latest']:.2f}% (1W {round(d10 * 100):+d} bps) vs 2Y at {ust_2y.get('latest', 0):.2f}% (1W {round(d2 * 100):+d} bps), putting 2s10s at {s_val:+.0f} bps.",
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
    fred_sec: dict,
    yf_sec: dict,
    news_items: list[dict],
    now_utc: datetime.datetime,
    errors: list[str],
) -> tuple[list[dict], str]:
    cutoff_3d_ts = int((now_utc - datetime.timedelta(days=3)).timestamp())
    news_3d = [n for n in news_items if int(n.get("ts_epoch") or 0) >= cutoff_3d_ts] or news_items[:30]

    if not should_refresh_takeaways(prev_data, now_utc):
        return prev_data.get("takeaways") or build_rule_takeaways(fred_sec, yf_sec, news_3d), str(prev_data.get("takeaways_updated_utc") or now_utc.isoformat())

    fallback_list = build_rule_takeaways(fred_sec, yf_sec, news_3d)
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not gemini_key or time_left() < 20:
        return fallback_list, now_utc.isoformat()

    ust = fred_sec.get("ust_curve") or {}
    spreads = fred_sec.get("yield_spreads") or {}
    oas = fred_sec.get("credit_oas") or {}
    metrics_snap = {
        "ust_2y": ust.get("2Y"),
        "ust_10y": ust.get("10Y"),
        "ust_30y": ust.get("30Y"),
        "spread_2s10s_bps": spreads.get("2s10s_bps"),
        "spread_5s30s_bps": spreads.get("5s30s_bps"),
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
        "Using ONLY the exact market numbers provided and the 1D-3D news items below, return ONLY valid JSON (no markdown fences) as a JSON array of 6 objects.\n"
        "Required themes in exact order:\n"
        "1. \"Rates & Curve\"\n"
        "2. \"US Rate Expectations\"\n"
        "3. \"Credit\"\n"
        "4. \"Commodities\"\n"
        "5. \"Equities\"\n"
        "6. \"FX\"\n\n"
        "For each object:\n"
        "- theme: exact theme string above\n"
        "- text: 2 crisp sentences combining the exact table levels/bps/% moves with the key 1D-3D news drivers (never invent numbers or contradict the provided spreads/yields; note spread_2s10s_bps.latest is already in bps)\n"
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
    yf_sec, yf_ok = update_yf_history(now_utc, ist_str, errors)
    calendar_sec = update_bq_history(prev_data, now_utc, ist_str)
    news_1m, news_stats = update_news_history(now_utc, ist_str, errors)
    mcx_news = extract_mcx_from_news(news_1m)
    takeaways, takeaways_ts = build_takeaways_twice_daily(prev_data, fred_sec, yf_sec, news_1m, now_utc, errors)

    out = {
        "generated_at_utc": now_utc.isoformat(),
        "generated_at_ist": ist_str,
        "takeaways_updated_utc": takeaways_ts,
        "diagnostics": {
            "errors": errors,
            "fred_ok": fred_ok,
            "yf_ok": yf_ok,
            **news_stats,
            "elapsed_sec": round(time.monotonic() - START_TS, 1),
        },
        "ust_curve": fred_sec["ust_curve"],
        "sov_10y": fred_sec["sov_10y"],
        "credit_oas": fred_sec["credit_oas"],
        "yield_spreads": fred_sec["yield_spreads"],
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
        f"FRED={fred_ok}, YF={yf_ok}, News(1M/3M)={news_stats['news_in_data_1m']}/{news_stats['news_stored_3m']}, "
        f"Errors={len(errors)}",
        flush=True,
    )


if __name__ == "__main__":
    main()
