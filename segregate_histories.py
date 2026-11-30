import glob
import json
import os
import re
from datetime import datetime
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
INPUT_DIR = "raw_jsons"
OUT_FRED = "Fred_history.json"
OUT_YF = "yf_history.json"
OUT_BQ = "bq_history.json"
OUT_NEWS = "news_history.json"


def now_ist() -> str:
    return datetime.now(IST).strftime("%d %b %Y, %I:%M %p IST")


def load_json_safe(path: str) -> dict | None:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else None
    except Exception as exc:
        print(f"Skipping {path} (invalid/truncated JSON): {exc}")
        return None


def norm_key(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def main() -> None:
    os.makedirs(INPUT_DIR, exist_ok=True)
    ts_now = now_ist()

    fred_store = {
        "meta": {"source": "fred", "created_at_ist": ts_now, "last_updated_ist": ts_now, "window_days": 730},
        "series": {},
    }
    yf_store = {
        "meta": {"source": "yahoo_finance", "created_at_ist": ts_now, "last_updated_ist": ts_now, "window_days": 730},
        "tickers": {},
    }
    bq_store = {
        "meta": {"source": "biquote", "created_at_ist": ts_now, "last_updated_ist": ts_now},
        "events": {},
    }
    news_map: dict[str, dict] = {}

    files = sorted(glob.glob(os.path.join(INPUT_DIR, "*.json")))
    for path in files:
        doc = load_json_safe(path)
        if not doc:
            continue

        # 1. Segregate FRED observations
        fred_block = doc.get("fred")
        if isinstance(fred_block, dict):
            for group_name, group_map in fred_block.items():
                if not isinstance(group_map, dict):
                    continue
                for label, info in group_map.items():
                    if not isinstance(info, dict):
                        continue
                    sid = info.get("series_id") or label
                    entry = fred_store["series"].setdefault(
                        sid, {"group": group_name, "label": label, "observations": {}}
                    )
                    for obs in info.get("observations") or []:
                        if isinstance(obs, dict) and obs.get("date") and obs.get("value") is not None:
                            entry["observations"][str(obs["date"])] = obs["value"]

        # 2. Segregate Yahoo Finance series ([date, price] pairs)
        yf_block = doc.get("yahoo")
        if isinstance(yf_block, dict):
            for sym, pairs in yf_block.items():
                if not isinstance(pairs, list):
                    continue
                t_entry = yf_store["tickers"].setdefault(
                    sym, {"name": sym, "category": "market", "detail": "", "prices": {}}
                )
                for row in pairs:
                    if isinstance(row, list) and len(row) >= 2 and row[0] and row[1] is not None:
                        t_entry["prices"][str(row[0])] = row[1]

        # Enrich ticker metadata & latest point from equities/commodities/fx blocks
        for cat in ("equities", "commodities", "fx"):
            for item in doc.get(cat) or []:
                if not isinstance(item, dict) or not item.get("symbol"):
                    continue
                sym = item["symbol"]
                t_entry = yf_store["tickers"].setdefault(
                    sym, {"name": item.get("name", sym), "category": cat, "detail": item.get("detail", ""), "prices": {}}
                )
                t_entry["name"] = item.get("name") or t_entry["name"]
                t_entry["category"] = cat
                t_entry["detail"] = item.get("detail", t_entry["detail"])
                if item.get("as_of") and item.get("price") is not None:
                    t_entry["prices"][str(item["as_of"])] = item["price"]

        # 3. Segregate Biquote economic calendar events
        cal_block = doc.get("calendar")
        if isinstance(cal_block, dict):
            for bucket in ("recent", "upcoming"):
                for ev in cal_block.get(bucket) or []:
                    if not isinstance(ev, dict):
                        continue
                    ev_id = f"{ev.get('date_ist', '')}|{ev.get('region', '')}|{ev.get('indicator', '')}"
                    existing = bq_store["events"].get(ev_id, {})
                    bq_store["events"][ev_id] = {
                        "date_ist": ev.get("date_ist", existing.get("date_ist", "")),
                        "region": ev.get("region", existing.get("region", "")),
                        "indicator": ev.get("indicator", existing.get("indicator", "")),
                        "actual": ev.get("actual") if ev.get("actual") not in (None, "--", "") else existing.get("actual", "--"),
                        "forecast": ev.get("forecast") if ev.get("forecast") not in (None, "--", "") else existing.get("forecast", "--"),
                        "prior": ev.get("prior") if ev.get("prior") not in (None, "--", "") else existing.get("prior", "--"),
                        "bucket": bucket,
                    }

        # 4. Segregate News items
        for n_key in ("items", "news", "mcx_news"):
            for n_item in doc.get(n_key) or []:
                if not isinstance(n_item, dict):
                    continue
                uid = (n_item.get("link") or "").strip() or f"{norm_key(n_item.get('title', ''))}|{n_item.get('ts_epoch', '')}"
                if not uid:
                    continue
                prev = news_map.get(uid, {})
                merged = {**prev, **n_item, "id": uid}
                if not merged.get("summary") and prev.get("summary"):
                    merged["summary"] = prev["summary"]
                merged["summarized"] = bool(merged.get("summary"))
                news_map[uid] = merged

    # Sort dates for FRED and Yahoo
    for sid, entry in fred_store["series"].items():
        entry["observations"] = dict(sorted(entry["observations"].items()))
    for sym, entry in yf_store["tickers"].items():
        entry["prices"] = dict(sorted(entry["prices"].items()))

    news_items = sorted(news_map.values(), key=lambda x: -int(x.get("ts_epoch") or 0))
    news_store = {
        "meta": {
            "source": "news",
            "created_at_ist": ts_now,
            "last_updated_ist": ts_now,
            "lookback_days": 30,
            "total_items": len(news_items),
        },
        "items": news_items,
    }

    with open(OUT_FRED, "w", encoding="utf-8") as f:
        json.dump(fred_store, f, indent=2, ensure_ascii=False)
    with open(OUT_YF, "w", encoding="utf-8") as f:
        json.dump(yf_store, f, indent=2, ensure_ascii=False)
    with open(OUT_BQ, "w", encoding="utf-8") as f:
        json.dump(bq_store, f, indent=2, ensure_ascii=False)
    with open(OUT_NEWS, "w", encoding="utf-8") as f:
        json.dump(news_store, f, indent=2, ensure_ascii=False)

    print(
        f"Done -> FRED series: {len(fred_store['series'])}, "
        f"YF tickers: {len(yf_store['tickers'])}, "
        f"BQ events: {len(bq_store['events'])}, "
        f"News items: {len(news_items)}"
    )


if __name__ == "__main__":
    main()
