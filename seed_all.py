import datetime
import json
import os
import re
import time
from zoneinfo import ZoneInfo

from biquote_fetch import run_biquote_fetch
from bis_fetch import run_bis_fetch
from fed_fetch import run_fed_fetch
from news_fetch import run_news_fetch
from wgb_fetch import run_wgb_fetch
from yfinance_fetch import run_yfinance_fetch

IST = ZoneInfo("Asia/Kolkata")
START_TS = time.monotonic()
SCRIPT_BUDGET_SEC = 600.0

DATA_OUT_FILE = "data.json"


def sanitize_err(msg: str) -> str:
    txt = str(msg or "")
    txt = re.sub(r"https?://\S+", "[redacted-url]", txt)
    txt = re.sub(r"(?:api_key|key|token)=[^&\s]+", "key=[redacted]", txt, flags=re.I)
    txt = re.sub(r"AIza[0-9A-Za-z\-_]{10,}", "[redacted]", txt)
    return txt[:220]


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
    print(f"Starting seed_all.py at {ist_str}", flush=True)

    steps = [
        ("fed", lambda: run_fed_fetch(seed_history=True)),
        ("bis", lambda: run_bis_fetch(seed_history=True)),
        ("wgb", lambda: run_wgb_fetch()),
        ("yfinance", lambda: run_yfinance_fetch(seed_history=True)),
        ("biquote", lambda: run_biquote_fetch(seed_history=True)),
        ("news", lambda: run_news_fetch(seed_history=True)),
    ]

    for name, fn in steps:
        if time_left() < 20:
            print(f"Stopping before {name}: time budget exhausted", flush=True)
            break
        try:
            fn()
        except Exception as exc:
            print(f"Seed step {name} error: {sanitize_err(exc)}", flush=True)

    reset_takeaways_timestamp()
    print(f"seed_all.py complete in {round(time.monotonic() - START_TS, 1)}s", flush=True)


if __name__ == "__main__":
    main()
