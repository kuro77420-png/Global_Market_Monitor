import datetime
import html
import json
import os
import re
import time
from zoneinfo import ZoneInfo

import requests

IST = ZoneInfo("Asia/Kolkata")
START_TS = time.monotonic()
SCRIPT_BUDGET_SEC = 180.0

BIQUOTE_HISTORY_FILE = "biquote_history"
BIQUOTE_CAL_URL = "https://biquote.io/api/calendar"

CAL_GCC_COUNTRIES = "SA,AE,QA,KW,OM,BH"
CAL_MAJOR_COUNTRIES = "US,IN,EU,DE,FR,CA,JP,AU,NZ"

REGION_GROUPS = ["North America", "Europe", "GCC", "APAC"]

SPEECH_SUMMIT_RE = re.compile(
    r"\b(speech|speeches|speaks|remarks|summit|forum|symposium|conference|testimony|address)\b",
    re.I,
)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
}


def sanitize_err(msg: str) -> str:
    txt = str(msg or "")
    txt = re.sub(r"https?://\S+", "[redacted-url]", txt)
    txt = re.sub(r"(?:api_key|key|token)=[^&\s]+", "key=[redacted]", txt, flags=re.I)
    return txt[:220]


def clean_txt(val: object) -> str:
    if val is None:
        return ""
    txt = html.unescape(str(val))
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt


def fmt_val(val: object) -> str:
    if val is None:
        return "--"
    s = clean_txt(val)
    if s in ("", "None", "null", "NaN"):
        return "--"
    return s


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


def parse_event_dt(raw_time: object) -> datetime.datetime | None:
    s = clean_txt(raw_time)
    if not s:
        return None
    try:
        dt = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt.astimezone(datetime.timezone.utc)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.datetime.strptime(s, fmt).replace(tzinfo=datetime.timezone.utc)
        except ValueError:
            continue
    return None


def classify_region(country_code: str) -> str:
    c = str(country_code or "").strip().upper()
    if c in {"SA", "AE", "QA", "KW", "OM", "BH"}:
        return "GCC"
    if c in {"US", "CA"}:
        return "North America"
    if c in {"IN", "JP", "AU", "NZ", "CN", "KR", "SG", "HK", "TW", "TH", "MY", "ID", "PH"}:
        return "APAC"
    return "Europe"


def format_ist_display(dt_utc: datetime.datetime | None, time_mode: str) -> str:
    if dt_utc is None:
        return "--"
    dt_ist = dt_utc.astimezone(IST)
    if str(time_mode or "").strip().lower() != "exact":
        return dt_ist.strftime("%d %b %Y")
    return dt_ist.strftime("%d %b %Y, %I:%M %p IST")


def fetch_calendar_slice(tag: str, params: dict, errors: list[str]) -> list[dict]:
    try:
        resp = requests.get(BIQUOTE_CAL_URL, params=params, headers=HEADERS, timeout=(6, 15))
        resp.raise_for_status()
        payload = resp.json()
        if isinstance(payload, list):
            return [ev for ev in payload if isinstance(ev, dict)]
        if isinstance(payload, dict):
            for key in ("events", "data", "items", "results"):
                val = payload.get(key)
                if isinstance(val, list):
                    return [ev for ev in val if isinstance(ev, dict)]
        return []
    except Exception as exc:
        errors.append(f"Biquote {tag}: {sanitize_err(exc)}")
        return []


def main() -> None:
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    ist_str = now_utc.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST")
    from_utc = (now_utc - datetime.timedelta(days=7)).strftime("%Y-%m-%dT00:00:00Z")
    to_utc = (now_utc + datetime.timedelta(days=7)).strftime("%Y-%m-%dT23:59:59Z")
    errors: list[str] = []

    gcc_raw = fetch_calendar_slice(
        "GCC",
        {"countries": CAL_GCC_COUNTRIES, "from": from_utc, "to": to_utc, "limit": 500},
        errors,
    )
    majors_raw = fetch_calendar_slice(
        "MAJORS_HIGH",
        {"countries": CAL_MAJOR_COUNTRIES, "importance": "high", "from": from_utc, "to": to_utc, "limit": 500},
        errors,
    )

    seen_ids: set[str] = set()
    grouped: dict[str, list[dict]] = {g: [] for g in REGION_GROUPS}
    filtered_past_speeches = 0

    for raw_ev in gcc_raw + majors_raw:
        ev_id = clean_txt(raw_ev.get("eventId") or raw_ev.get("id"))
        country = clean_txt(raw_ev.get("countryCode") or raw_ev.get("country")).upper()
        name = clean_txt(raw_ev.get("name") or raw_ev.get("title") or raw_ev.get("indicator"))
        if not name:
            continue

        dt_utc = parse_event_dt(raw_ev.get("time") or raw_ev.get("date"))
        is_future = (dt_utc is not None) and (dt_utc > now_utc)
        if SPEECH_SUMMIT_RE.search(name) and not is_future:
            filtered_past_speeches += 1
            continue

        dedup_key = ev_id or f"{country}|{name}|{dt_utc.isoformat() if dt_utc else ''}"
        if dedup_key in seen_ids:
            continue
        seen_ids.add(dedup_key)

        region_grp = classify_region(country)
        time_mode = clean_txt(raw_ev.get("timeMode") or "")
        prior_val = raw_ev.get("revisedPrevious") if raw_ev.get("revisedPrevious") is not None else raw_ev.get("previous")

        row = {
            "event_id": ev_id or dedup_key,
            "ts_epoch": int(dt_utc.timestamp()) if dt_utc else 0,
            "time_utc": dt_utc.isoformat() if dt_utc else "",
            "date_ist": format_ist_display(dt_utc, time_mode),
            "is_future": is_future,
            "country": country or "--",
            "currency": clean_txt(raw_ev.get("currency")) or "--",
            "region_group": region_grp,
            "indicator": name,
            "type": clean_txt(raw_ev.get("type")) or "--",
            "importance": clean_txt(raw_ev.get("importance")) or "--",
            "actual": fmt_val(raw_ev.get("actual")),
            "forecast": fmt_val(raw_ev.get("forecast")),
            "prior": fmt_val(prior_val),
        }
        grouped[region_grp].append(row)

    for grp in REGION_GROUPS:
        grouped[grp].sort(key=lambda r: (int(r.get("ts_epoch") or 0), r.get("indicator") or ""))

    flat_sorted = [row for grp in REGION_GROUPS for row in grouped[grp]]

    store = {
        "meta": {
            "source": "biquote_calendar",
            "window": "last_7d_to_next_7d",
            "from_utc": from_utc,
            "to_utc": to_utc,
            "last_updated_ist": ist_str,
            "last_updated_utc": now_utc.isoformat(),
            "diagnostics": {
                "gcc_raw_count": len(gcc_raw),
                "majors_high_raw_count": len(majors_raw),
                "kept_total": len(flat_sorted),
                "filtered_past_speeches_summits": filtered_past_speeches,
                "counts_by_group": {g: len(grouped[g]) for g in REGION_GROUPS},
                "errors": errors,
                "elapsed_sec": round(time.monotonic() - START_TS, 1),
            },
        },
        "groups": grouped,
        "events": flat_sorted,
    }
    save_json_dict(BIQUOTE_HISTORY_FILE, store)
    print(
        f"Wrote {BIQUOTE_HISTORY_FILE}: kept={len(flat_sorted)} "
        f"(NA={len(grouped['North America'])}, EU={len(grouped['Europe'])}, "
        f"GCC={len(grouped['GCC'])}, APAC={len(grouped['APAC'])}), errors={len(errors)}"
    )


if __name__ == "__main__":
    main()
