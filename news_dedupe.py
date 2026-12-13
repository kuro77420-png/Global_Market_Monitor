"""news_dedupe.py - standalone maintenance pass (no RSS calls).

1. Prunes items older than WINDOW_RETENTION_DAYS (45), purges legacy Biquote calendar items and re-applies
   current noise / ratings-scope / tier rules (shrinks news_history.json; no API calls).
2. Triages pending items, any stored item still lacking a Gemini summary, and - optionally -
   items from an older schema (RETAG_DAYS > 0, re-summarised in the 2-3 sentence format), newest first,
   in batches of 15. There is no rule-based summary fallback: items without a Gemini summary stay pending.
3. Deduplicates (exact link/id -> title-token similarity -> same-day theme cap) and updates
   importance via corroboration using news_config.py.
"""
import datetime
import os
import time

from news_config import (
    IST,
    WINDOW_RETENTION_DAYS,
    clean_txt,
    load_json_dict,
    prune_store,
    save_json_dict,
    triage_and_dedupe,
)

NEWS_HISTORY_FILE = "news_history.json"
DEFAULT_MAX_BATCHES = 10
START_TS = time.monotonic()
BUDGET_SEC = float(os.environ.get("MAINT_BUDGET_SEC", os.environ.get("NEWS_BUDGET_SEC", "420")))


def time_left() -> float:
    return BUDGET_SEC - (time.monotonic() - START_TS)


def run_dedupe_and_summarize(max_batches: int = DEFAULT_MAX_BATCHES, retag_days: int = 0) -> dict:
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    now_ts = int(now_utc.timestamp())
    ist_str = now_utc.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST")
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()

    if not os.path.exists(NEWS_HISTORY_FILE):
        raise FileNotFoundError(f"{NEWS_HISTORY_FILE} not found")
    store = load_json_dict(NEWS_HISTORY_FILE, {})
    if not store:
        raise ValueError(f"{NEWS_HISTORY_FILE} is empty or not a JSON object")
    store.setdefault("meta", {})
    store.setdefault("items", [])
    store.setdefault("pending", [])
    before = len(store.get("items") or [])

    prune = prune_store(store, now_ts)
    res = triage_and_dedupe(store, api_key, max_batches, now_ts, time_left=time_left, retag_days=retag_days)

    items = store["items"]
    items.sort(key=lambda x: -int(x.get("ts_epoch") or 0))
    unsummarized = sum(1 for it in items if it.get("origin") != "calendar" and not clean_txt(it.get("summary")))
    errors = res.pop("errors")

    meta = store["meta"]
    meta["last_updated_ist"] = ist_str
    meta["last_updated_utc"] = now_utc.isoformat()
    meta["total_items"] = len(items)
    meta["pending_items"] = len(store["pending"])
    meta["retention_days"] = WINDOW_RETENTION_DAYS
    meta["last_manual_maintenance"] = {
        "ran_at_ist": ist_str,
        "items_before": before,
        "items_after": len(items),
        "expired_older_than_days": WINDOW_RETENTION_DAYS,
        "expired_removed": prune["expired"],
        "rule_pruned": prune["pruned"],
        "calendar_purged": prune.get("calendar_purged", 0),
        **res,
        "remaining_unsummarized": unsummarized,
        "retag_days": retag_days,
        "errors": errors,
        "elapsed_sec": round(time.monotonic() - START_TS, 1),
    }
    save_json_dict(NEWS_HISTORY_FILE, store)
    print(
        f"Updated {NEWS_HISTORY_FILE}: {before} -> {len(items)} items | expired={prune['expired']} "
        f"rule_pruned={prune['pruned']} dedupe_removed={res['dedupe_removed']} "
        f"triage_batches={res['triaged_batches']} pending_left={res['pending_left']} errors={len(errors)}"
    )
    return store


if __name__ == "__main__":
    run_dedupe = os.environ.get("RUN_DEDUPE", "true").strip().lower() in ("1", "true", "yes", "")
    seed = os.environ.get("SEED_HISTORY", "false").strip().lower() in ("1", "true", "yes")
    cap = int(os.environ.get("MAX_BATCHES", str(DEFAULT_MAX_BATCHES)) or DEFAULT_MAX_BATCHES)
    retag = int(os.environ.get("RETAG_DAYS", "14" if seed else "0") or 0)
    if not run_dedupe and not seed:
        print("RUN_DEDUPE=false and SEED_HISTORY=false; skipping news_dedupe.py")
    else:
        run_dedupe_and_summarize(max_batches=max(0, cap), retag_days=max(0, retag))
