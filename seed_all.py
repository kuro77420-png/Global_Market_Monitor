import csv
import datetime
import json
import os
import re
import time
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

import requests
import yfinance as yf

from monitor_spec import (
    FRED_GROUPS,
    MARKET_RETENTION_DAYS,
    WINDOW_RETENTION_DAYS,
    YF_ASSETS,
)
from news_engine import classify

IST = ZoneInfo("Asia/Kolkata")
START_TS = time.monotonic()
SCRIPT_BUDGET_SEC = 300.0

FRED_HISTORY_FILE = "Fred_history.json"
UST_HISTORY_FILE = "ust_par_history.json"
WGB_HISTORY_FILE = "wgb_history.json"
YF_HISTORY_FILE = "yf_history.json"
NEWS_HISTORY_FILE = "news_history.json"
DATA_OUT_FILE = "data.json"
UST_CSV_SEED_FILE = "ust_par_seed.csv"  # Optional local/repo CSV with Date + tenor columns

RETAG_EXISTING_NEWS_DAYS = 14

FRED_OBS_URL = "https://api.stlouisfed.org/fred/series/observations"
FRED_SLEEP_SEC = 0.25
YF_SLEEP_SEC = 0.18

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

GEMINI_MODEL = "gemini-3.5-flash-lite"
GEMINI_URL = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
GEMINI_BATCH_SIZE = 12
GEMINI_MAX_BATCHES_SEED = 12
GEMINI_BATCH_SLEEP_SEC = 4.2

HTTP_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    "Accept": "application/xml, text/xml, application/json, text/plain, */*",
}


def sanitize_err(msg: str, api_key: str = "") -> str:
    txt = str(msg or "")
    if api_key:
        txt = txt.replace(api_key, "[redacted]")
    txt = re.sub(r"https?://\S+", "[redacted-url]", txt)
    txt = re.sub(r"(?:api_key|key)=[^&\s]+", "key=[redacted]", txt, flags=re.I)
    txt = re.sub(r"AIza[0-9A-Za-z\-_]{10,}", "[redacted]", txt)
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


def _local_name(tag: str) -> str:
    return tag.split("}", 1)[-1].strip().upper()


def parse_treasury_xml_text(xml_text: str, cutoff_iso: str) -> dict[str, dict[str, float]]:
    """Parse Treasury par-yield-curve-rates-{year}.xml into {tenor: {YYYY-MM-DD: float}}."""
    out: dict[str, dict[str, float]] = {t: {} for t in TREASURY_TENOR_TAGS}
    tag_to_tenor = {}
    for tenor, tags in TREASURY_TENOR_TAGS.items():
        for tg in tags:
            tag_to_tenor[tg.upper()] = tenor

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
            if not tenor or not v_str:
                continue
            try:
                out[tenor][dt_iso] = float(v_str)
            except ValueError:
                continue
    return out


def import_treasury_csv_if_present(by_tenor: dict[str, dict[str, float]], cutoff_iso: str) -> int:
    """Import optional CSV file (e.g. Date,1M,3M,6M,1Y,2Y,5Y,10Y,30Y) so seeding can skip slow pulls."""
    if not os.path.exists(UST_CSV_SEED_FILE):
        return 0
    imported_rows = 0
    col_aliases = {
        "1M": ("1M", "1 MO", "1 MONTH", "BC_1MONTH", "DGS1MO"),
        "2M": ("2M", "2 MO", "2 MONTH", "BC_2MONTH"),
        "3M": ("3M", "3 MO", "3 MONTH", "BC_3MONTH", "DGS3MO"),
        "6M": ("6M", "6 MO", "6 MONTH", "BC_6MONTH", "DGS6MO"),
        "1Y": ("1Y", "1 YR", "1 YEAR", "BC_1YEAR", "DGS1"),
        "2Y": ("2Y", "2 YR", "2 YEAR", "BC_2YEAR", "DGS2"),
        "3Y": ("3Y", "3 YR", "3 YEAR", "BC_3YEAR", "DGS3"),
        "5Y": ("5Y", "5 YR", "5 YEAR", "BC_5YEAR", "DGS5"),
        "7Y": ("7Y", "7 YR", "7 YEAR", "BC_7YEAR", "DGS7"),
        "10Y": ("10Y", "10 YR", "10 YEAR", "BC_10YEAR", "DGS10"),
        "20Y": ("20Y", "20 YR", "20 YEAR", "BC_20YEAR", "DGS20"),
        "30Y": ("30Y", "30 YR", "30 YEAR", "BC_30YEAR", "DGS30"),
    }
    try:
        with open(UST_CSV_SEED_FILE, "r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            if not reader.fieldnames:
                return 0
            date_cols = [c for c in reader.fieldnames if c.strip().lower() in ("date", "observation_date", "td_date", "new_date")]
            if not date_cols:
                date_cols = [reader.fieldnames[0]]
            d_col = date_cols[0]

            tenor_col_map: dict[str, str] = {}
            norm_headers = {h.strip().upper(): h for h in reader.fieldnames if h}
            for tenor, aliases in col_aliases.items():
                for al in aliases:
                    if al in norm_headers:
                        tenor_col_map[tenor] = norm_headers[al]
                        break

            for row in reader:
                raw_dt = str(row.get(d_col) or "").strip()
                dt_iso = ""
                m_iso = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", raw_dt)
                if m_iso:
                    dt_iso = m_iso.group(1)
                else:
                    for fmt in ("%m/%d/%Y", "%d-%m-%Y", "%d/%m/%Y"):
                        try:
                            dt_iso = datetime.datetime.strptime(raw_dt, fmt).date().isoformat()
                            break
                        except ValueError:
                            continue
                if not dt_iso or dt_iso < cutoff_iso:
                    continue
                row_used = False
                for tenor, h_name in tenor_col_map.items():
                    raw_v = str(row.get(h_name) or "").strip().rstrip("%")
                    if raw_v in ("", ".", "NA", "N/A", "--", "None", "nan"):
                        continue
                    try:
                        by_tenor.setdefault(tenor, {})[dt_iso] = float(raw_v)
                        row_used = True
                    except ValueError:
                        continue
                if row_used:
                    imported_rows += 1
    except Exception as exc:
        print(f"UST CSV seed warning: {sanitize_err(exc)}", flush=True)
    return imported_rows


def seed_treasury_par_xml(now_utc: datetime.datetime, ist_str: str) -> int:
    cutoff_iso = (now_utc.date() - datetime.timedelta(days=MARKET_RETENTION_DAYS)).isoformat()
    store = load_json_dict(UST_HISTORY_FILE, {
        "meta": {
            "source": "us_treasury_par_curve",
            "created_at_ist": ist_str,
            "last_updated_ist": ist_str,
            "window_days": MARKET_RETENTION_DAYS,
        },
        "tenors": {},
    })
    store.setdefault("meta", {})
    store["meta"].setdefault("created_at_ist", ist_str)
    store["meta"]["window_days"] = MARKET_RETENTION_DAYS
    tenors_map = store.setdefault("tenors", {})

    merged: dict[str, dict[str, float]] = {
        t: dict((tenors_map.get(t) or {}).get("observations") or {})
        for t in TREASURY_TENOR_TAGS
    }

    csv_rows = import_treasury_csv_if_present(merged, cutoff_iso)
    years = sorted({2024, 2025, 2026, now_utc.year})
    xml_ok = 0

    for yr in years:
        if time_left() < 25:
            break
        url = TREASURY_XML_URL_TMPL.format(year=yr)
        try:
            resp = requests.get(url, headers=HTTP_HEADERS, timeout=(6, 20))
            if resp.status_code == 404:
                continue
            resp.raise_for_status()
            parsed = parse_treasury_xml_text(resp.text, cutoff_iso)
            for tenor, obs_map in parsed.items():
                merged.setdefault(tenor, {}).update(obs_map)
            xml_ok += 1
        except Exception as exc:
            print(f"Treasury XML {yr} warning: {sanitize_err(exc)}", flush=True)
        time.sleep(0.25)

    for tenor, obs_map in merged.items():
        pruned = prune_date_map(obs_map, cutoff_iso)
        tenors_map[tenor] = {
            "label": tenor,
            "source": "us_treasury_par_curve",
            "observations": pruned,
        }

    store["meta"]["last_updated_ist"] = ist_str
    store["meta"]["xml_years_loaded"] = xml_ok
    store["meta"]["csv_rows_imported"] = csv_rows
    save_json_dict(UST_HISTORY_FILE, store)
    print(f"Seeded {UST_HISTORY_FILE}: xml_years={xml_ok}, csv_rows={csv_rows}", flush=True)
    return xml_ok + (1 if csv_rows else 0)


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
    fetched_sids: set[str] = set()
    if not api_key:
        print("FRED seed skipped: FRED_API_KEY not configured", flush=True)
        return 0

    for group_name, mapping in FRED_GROUPS.items():
        if time_left() < 35:
            print(f"FRED seed paused at {group_name}: time budget", flush=True)
            break
        for label, sid in mapping.items():
            entry = series_map.setdefault(sid, {"group": group_name, "label": label, "observations": {}})
            entry["group"] = group_name
            entry["label"] = label
            obs = entry.setdefault("observations", {})
            if sid in fetched_sids:
                ok += 1
                continue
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
                fetched_sids.add(sid)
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
        "  2. RATC = Credit ratings and rating actions ONLY when a rating agency (Moody's, Fitch, S&P Global Ratings, DBRS, KBRA, Scope, CRISIL, ICRA, CARE, JCR, R&I, Tassnief) is paired with rating/credit/sovereign/bond/outlook action words (never stock analyst price targets)\n"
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

    target_items = [it for it in items if int(it.get("ts_epoch") or 0) >= retag_cutoff_ts]
    older_items = [it for it in items if int(it.get("ts_epoch") or 0) < retag_cutoff_ts]

    for item in target_items:
        cls_out = classify(item, region_hint=item.get("region"))
        if cls_out["region"] != "OTH":
            item["region"] = cls_out["region"]
        if cls_out["topic"] != "OTH":
            item["topic"] = cls_out["topic"]
            item["bucket"] = cls_out["topic"]
        item["themes"] = cls_out["themes"]

    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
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

    seed_treasury_par_xml(now_utc, ist_str)
    seed_fred_2y(now_utc, ist_str)
    seed_yf_2y(now_utc, ist_str)
    retag_existing_news(now_utc, ist_str)
    reset_takeaways_timestamp()
    print(f"seed_all.py complete in {round(time.monotonic() - START_TS, 1)}s", flush=True)


if __name__ == "__main__":
    main()
