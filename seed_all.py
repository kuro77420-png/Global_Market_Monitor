import datetime
import json
import os
import re
import time
from zoneinfo import ZoneInfo

import requests
import yfinance as yf

IST = ZoneInfo("Asia/Kolkata")
START_TS = time.monotonic()
SCRIPT_BUDGET_SEC = 300.0

FRED_HISTORY_FILE = "Fred_history.json"
YF_HISTORY_FILE = "yf_history.json"
BQ_HISTORY_FILE = "bq_history.json"
NEWS_HISTORY_FILE = "news_history.json"
DATA_OUT_FILE = "data.json"

MARKET_RETENTION_DAYS = 730     # 2 years full seed for Fred_history.json & yf_history.json
WINDOW_RETENTION_DAYS = 92      # 3 months retention in news_history.json & bq_history.json
RETAG_EXISTING_NEWS_DAYS = 14   # Re-classify/re-summarize existing news within last 14d to stay quota-safe

FRED_OBS_URL = "https://api.stlouisfed.org/fred/series/observations"
FRED_SLEEP_SEC = 0.25
YF_SLEEP_SEC = 0.18

GEMINI_MODEL = "gemini-3.5-flash-lite"
GEMINI_URL = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
GEMINI_BATCH_SIZE = 12
GEMINI_MAX_BATCHES_SEED = 12
GEMINI_BATCH_SLEEP_SEC = 4.2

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

HTTP_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
}


def sanitize_err(msg: str, api_key: str = "") -> str:
    txt = str(msg or "")
    if api_key:
        txt = txt.replace(api_key, "[redacted-key]")
    txt = re.sub(r"https?://\S+", "[redacted-url]", txt)
    txt = re.sub(r"(?:api_key|key)=[^&\s]+", "key=[redacted]", txt, flags=re.I)
    txt = re.sub(r"AIza[0-9A-Za-z\-_]{10,}", "[redacted-key]", txt)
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


def seed_fred_2y(now_utc: datetime.datetime, ist_str: str) -> int:
    cutoff_iso = (now_utc.date() - datetime.timedelta(days=MARKET_RETENTION_DAYS)).isoformat()
    end_iso = now_utc.date().isoformat()
    api_key = os.environ.get("FRED_API_KEY", "").strip()

    store = load_json_dict(FRED_HISTORY_FILE, {
        "meta": {"source": "fred", "created_at_ist": ist_str, "last_updated_ist": ist_str, "window_days": MARKET_RETENTION_DAYS},
        "series": {},
    })
    store.setdefault("meta", {})
    store["meta"].setdefault("created_at_ist", ist_str)
    store["meta"]["window_days"] = MARKET_RETENTION_DAYS
    series_map = store.setdefault("series", {})

    ok = 0
    if not api_key:
        print("FRED seed skipped: FRED_API_KEY not set", flush=True)
        return 0

    for group_name, mapping in FRED_SERIES.items():
        if time_left() < 35:
            print(f"FRED seed paused at {group_name}: time budget", flush=True)
            break
        for label, sid in mapping.items():
            entry = series_map.setdefault(sid, {"group": group_name, "label": label, "observations": {}})
            entry["group"] = group_name
            entry["label"] = label
            obs = entry.setdefault("observations", {})
            try:
                resp = requests.get(
                    FRED_OBS_URL,
                    params={
                        "series_id": sid,
                        "api_key": api_key,
                        "file_type": "json",
                        "observation_start": cutoff_iso,
                        "observation_end": end_iso,
                    },
                    headers=HTTP_HEADERS,
                    timeout=(6, 15),
                )
                resp.raise_for_status()
                for row in resp.json().get("observations") or []:
                    dt = str(row.get("date") or "").strip()
                    val = str(row.get("value") or "").strip()
                    if val in (".", "", "NaN", "None"):
                        continue
                    try:
                        datetime.date.fromisoformat(dt)
                        obs[dt] = float(val)
                    except ValueError:
                        continue
                ok += 1
            except Exception as exc:
                print(f"FRED seed warning {sid}: {sanitize_err(exc, api_key=api_key)}", flush=True)
            time.sleep(FRED_SLEEP_SEC)

    for sid, entry in series_map.items():
        entry["observations"] = prune_date_map(entry.get("observations") or {}, cutoff_iso)

    store["meta"]["last_updated_ist"] = ist_str
    store["meta"]["series_seeded"] = ok
    save_json_dict(FRED_HISTORY_FILE, store)
    print(f"Seeded {FRED_HISTORY_FILE}: {ok} series updated (730d)", flush=True)
    return ok


def seed_yf_2y(now_utc: datetime.datetime, ist_str: str) -> int:
    cutoff_iso = (now_utc.date() - datetime.timedelta(days=MARKET_RETENTION_DAYS)).isoformat()
    end_iso = (now_utc.date() + datetime.timedelta(days=1)).isoformat()

    store = load_json_dict(YF_HISTORY_FILE, {
        "meta": {"source": "yahoo_finance", "created_at_ist": ist_str, "last_updated_ist": ist_str, "window_days": MARKET_RETENTION_DAYS},
        "tickers": {},
    })
    store.setdefault("meta", {})
    store["meta"].setdefault("created_at_ist", ist_str)
    store["meta"]["window_days"] = MARKET_RETENTION_DAYS
    tickers_map = store.setdefault("tickers", {})

    ok = 0
    for cat, items in YF_ASSETS.items():
        if time_left() < 35:
            print(f"YF seed paused at {cat}: time budget", flush=True)
            break
        for sym, name, detail in items:
            t_entry = tickers_map.setdefault(sym, {"name": name, "category": cat, "detail": detail, "prices": {}})
            t_entry["name"] = name
            t_entry["category"] = cat
            t_entry["detail"] = detail
            prices = t_entry.setdefault("prices", {})
            try:
                df = yf.download(sym, start=cutoff_iso, end=end_iso, interval="1d", auto_adjust=True, progress=False, threads=False)
                if df is not None and not df.empty and "Close" in df:
                    close_s = df["Close"].squeeze()
                    for idx_dt, val in close_s.items():
                        d_str = idx_dt.strftime("%Y-%m-%d") if hasattr(idx_dt, "strftime") else str(idx_dt)[:10]
                        if val is not None and str(val) not in ("nan", "NaN"):
                            prices[d_str] = float(val)
                    ok += 1
            except Exception as exc:
                print(f"YF seed warning {sym}: {sanitize_err(exc)}", flush=True)
            time.sleep(YF_SLEEP_SEC)

    for sym, t_entry in tickers_map.items():
        t_entry["prices"] = prune_date_map(t_entry.get("prices") or {}, cutoff_iso)

    store["meta"]["last_updated_ist"] = ist_str
    save_json_dict(YF_HISTORY_FILE, store)
    print(f"Seeded {YF_HISTORY_FILE}: {ok} tickers updated (730d)", flush=True)
    return ok


def gemini_retag_batch(batch: list[dict], api_key: str) -> dict[int, dict]:
    payload_items = [
        {
            "idx": i,
            "region_hint": item.get("region") or "OTH",
            "topic_hint": item.get("topic") or "OTH",
            "source": item.get("source") or "News",
            "published_ist": item.get("published_ist") or "",
            "title": item.get("title") or "",
            "snippet": item.get("snippet") or item.get("summary") or "",
        }
        for i, item in enumerate(batch)
    ]

    prompt = (
        "You are an institutional fixed-income, sovereign credit, and macro research editor.\n"
        "Note on FX/Commodity tickers: XAU/USD is Gold and XAG/USD is Silver.\n"
        "Review and re-classify the existing news items below. Return ONLY valid JSON (no markdown fences) as a JSON array.\n"
        "For each item:\n"
        "- idx: exact integer index from input\n"
        "- keep: boolean (true ONLY if relevant to central banks, sovereign/corporate bonds, yields, credit spreads, ratings, sukuk, macro prints, FX, commodities, equities, or outlook/research reports; false for retail stock picks or fluff)\n"
        "- region: one of [\"N.AM\", \"MENA\", \"EURO\", \"APAC\", \"L.AM\", \"OTH\"]\n"
        "- topic: strictly classify using this priority order into one of [\"OTLK\", \"RATC\", \"FICC\", \"EQTY\", \"MACRO\", \"OTH\"]:\n"
        "  1. OTLK = Global/macro/fixed-income/credit outlook articles, 2026/2027 house views, and research reports\n"
        "  2. RATC = Credit ratings and rating actions (downgrade/upgrade/affirmation/outlook change by Moody's, Fitch, S&P, etc.)\n"
        "  3. FICC = Fixed Income, Treasury/sovereign yields, central bank rate expectations/decisions, credit spreads/bank credit/sukuk, Currencies (FX/DXY/USD/EUR/JPY/INR), and Commodities (XAU/USD Gold, XAG/USD Silver, Brent/WTI oil, copper)\n"
        "  4. EQTY = Equity indices and stock market moves\n"
        "  5. MACRO = Core economic data prints only (CPI, PCE, GDP, payrolls/jobs, unemployment, PMI, fiscal budgets)\n"
        "  6. OTH = Market-relevant geopolitics, sanctions, defense/trade policy\n"
        "- importance: integer 1 to 3\n"
        "- summary: if keep is true, write 2 crisp sentences grounded strictly in the provided title, source, and snippet (when snippet is empty, rely ONLY on the title/source without inventing numbers; remember XAU/USD = Gold and XAG/USD = Silver). If keep is false, return \"\".\n\n"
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
        return {}
    return {row["idx"]: row for row in parsed if isinstance(row, dict) and isinstance(row.get("idx"), int)}


def retag_existing_news(now_utc: datetime.datetime, ist_str: str) -> None:
    retention_ts = int((now_utc - datetime.timedelta(days=WINDOW_RETENTION_DAYS)).timestamp())
    retag_cutoff_ts = int((now_utc - datetime.timedelta(days=RETAG_EXISTING_NEWS_DAYS)).timestamp())

    store = load_json_dict(NEWS_HISTORY_FILE, {
        "meta": {"source": "news", "created_at_ist": ist_str, "last_updated_ist": ist_str, "retention_days": WINDOW_RETENTION_DAYS, "gemini_model": GEMINI_MODEL},
        "items": [],
    })
    store.setdefault("meta", {})
    store["meta"].setdefault("created_at_ist", ist_str)
    store["meta"]["retention_days"] = WINDOW_RETENTION_DAYS
    store["meta"]["gemini_model"] = GEMINI_MODEL

    items = [
        it for it in (store.get("items") or [])
        if isinstance(it, dict) and int(it.get("ts_epoch") or 0) >= retention_ts
    ]

    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    target_items = [it for it in items if int(it.get("ts_epoch") or 0) >= retag_cutoff_ts]
    older_items = [it for it in items if int(it.get("ts_epoch") or 0) < retag_cutoff_ts]

    retagged_count = 0
    dropped_count = 0
    batches_done = 0

    if target_items and gemini_key:
        for b_start in range(0, len(target_items), GEMINI_BATCH_SIZE):
            if batches_done >= GEMINI_MAX_BATCHES_SEED or time_left() < 25:
                break
            if b_start > 0:
                time.sleep(GEMINI_BATCH_SLEEP_SEC)
            batch = target_items[b_start : b_start + GEMINI_BATCH_SIZE]
            batches_done += 1
            try:
                decisions = gemini_retag_batch(batch, gemini_key)
                for idx, item in enumerate(batch):
                    dec = decisions.get(idx)
                    if not dec:
                        continue
                    if dec.get("keep") is False:
                        item["_seed_drop"] = True
                        dropped_count += 1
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
                    summ = re.sub(r"\s+", " ", str(dec.get("summary") or "")).strip()
                    if summ:
                        item["summary"] = summ
                        item["summarized"] = True
                    retagged_count += 1
            except Exception as exc:
                print(f"News retag batch {batches_done} warning: {sanitize_err(exc, api_key=gemini_key)}", flush=True)
                if "429" in str(exc):
                    break

    final_items = [it for it in target_items if not it.get("_seed_drop")] + older_items
    final_items.sort(key=lambda x: -int(x.get("ts_epoch") or 0))
    store["items"] = final_items
    store["meta"]["last_updated_ist"] = ist_str
    store["meta"]["total_items"] = len(final_items)
    save_json_dict(NEWS_HISTORY_FILE, store)
    print(
        f"Updated {NEWS_HISTORY_FILE}: retagged={retagged_count}, dropped={dropped_count}, "
        f"batches={batches_done}, total_3m={len(final_items)}",
        flush=True,
    )


def reset_takeaways_timestamp() -> None:
    if not os.path.exists(DATA_OUT_FILE):
        return
    data = load_json_dict(DATA_OUT_FILE, {})
    if data:
        data["takeaways_updated_utc"] = ""
        save_json_dict(DATA_OUT_FILE, data)


def main() -> None:
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    ist_str = now_utc.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST")

    seed_fred_2y(now_utc, ist_str)
    seed_yf_2y(now_utc, ist_str)
    retag_existing_news(now_utc, ist_str)
    reset_takeaways_timestamp()
    print(f"seed_all.py complete in {round(time.monotonic() - START_TS, 1)}s", flush=True)


if __name__ == "__main__":
    main()
