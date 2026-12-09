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

BIQUOTE_HISTORY_FILE = "biquote_history.json"
BIQUOTE_CAL_URL = "https://biquote.io/api/calendar"

INCREMENTAL_WINDOW_DAYS = 7
SEED_WINDOW_DAYS = 90

CAL_GCC_COUNTRIES = "SA,AE,QA,KW,OM,BH"
CAL_MAJOR_COUNTRIES = "US,IN,EU,DE,FR,ES,IT,CA,JP,AU,NZ"

REGION_GROUPS = ["North America", "Europe", "GCC", "APAC", "Latin America", "Other"]
LATAM_CODES = {"BR", "MX", "CL", "CO", "AR", "PE"}
GCC_CODES = {"SA", "AE", "QA", "KW", "OM", "BH"}
NA_CODES = {"US", "CA"}
APAC_CODES = {"IN", "JP", "AU", "NZ", "CN", "KR", "SG", "HK", "TW", "TH", "MY", "ID", "PH"}
EUROPE_CODES = {
    "EU", "XM", "DE", "FR", "IT", "ES", "GB", "UK", "CH", "SE", "NO",
    "NL", "BE", "AT", "PT", "IE", "FI", "GR", "PL", "CZ", "HU", "RO", "DK",
}

SPEECH_SUMMIT_RE = re.compile(
    r"\b(speech|speeches|speaks|remarks|summit|forum|symposium|conference|testimony|address)\b",
    re.I,
)
PERCENT_WORD_RE = re.compile(r"\bpercent(?:age(?:\s+points?)?)?\b", re.I)

UNIT_KEYS = ("unit", "units", "unitOfMeasure", "uom", "scale")
MULTIPLIER_KEYS = (
    "multiplier",
    "multipliers",
    "unitMultiplier",
    "scaleMultiplier",
    "magnitude",
    "factor",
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


def time_left() -> float:
    return SCRIPT_BUDGET_SEC - (time.monotonic() - START_TS)


def clean_txt(val: object) -> str:
    if val is None:
        return ""
    txt = html.unescape(str(val))
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt


def normalize_unit(val: object) -> str:
    s = clean_txt(val)
    if not s or s.lower() in ("none", "null", "--", "nan"):
        return ""
    if PERCENT_WORD_RE.search(s) or s == "%":
        s = PERCENT_WORD_RE.sub("%", s)
        s = re.sub(r"\s*%\s*", "%", s)
        return "%" if s == "%" else s
    return s


def normalize_multiplier(val: object) -> str:
    s = clean_txt(val)
    if not s or s.lower() in ("none", "null", "--", "nan"):
        return ""
    low = s.lower()
    if low in ("k", "thousand", "thousands"):
        return "K"
    if low in ("m", "million", "millions"):
        return "M"
    if low in ("b", "billion", "billions"):
        return "B"
    if low in ("t", "trillion", "trillions"):
        return "T"
    if "trillion" in low:
        return "T"
    if "billion" in low:
        return "B"
    if "million" in low:
        return "M"
    if "thousand" in low:
        return "K"
    return s


def fmt_val(val: object) -> str:
    if val is None:
        return "--"
    s = clean_txt(val)
    if s in ("", "None", "null", "NaN"):
        return "--"
    s = PERCENT_WORD_RE.sub("%", s)
    s = re.sub(r"\s*%\s*", "%", s)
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
    if c in GCC_CODES:
        return "GCC"
    if c in NA_CODES:
        return "North America"
    if c in APAC_CODES:
        return "APAC"
    if c in LATAM_CODES:
        return "Latin America"
    if c in EUROPE_CODES:
        return "Europe"
    return "Other"


def should_drop_event(indicator: str, is_future: bool) -> bool:
    return bool(SPEECH_SUMMIT_RE.search(indicator or "") and not is_future)


def format_ist_display(dt_utc: datetime.datetime | None, time_mode: str) -> str:
    if dt_utc is None:
        return "--"
    dt_ist = dt_utc.astimezone(IST)
    if str(time_mode or "").strip().lower() != "exact":
        return dt_ist.strftime("%d %b %Y")
    return dt_ist.strftime("%d %b %Y, %I:%M %p IST")


def pick_unit(raw_ev: dict) -> str:
    for k in UNIT_KEYS:
        val = normalize_unit(raw_ev.get(k))
        if val:
            return val
    return ""


def pick_multiplier(raw_ev: dict) -> str:
    for k in MULTIPLIER_KEYS:
        val = normalize_multiplier(raw_ev.get(k))
        if val:
            return val
    return ""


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


def run_biquote_fetch(seed_history: bool = False) -> dict:
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    now_epoch = int(now_utc.timestamp())
    ist_str = now_utc.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST")
    win_days = SEED_WINDOW_DAYS if seed_history else INCREMENTAL_WINDOW_DAYS
    from_dt = now_utc - datetime.timedelta(days=win_days)
    to_dt = now_utc + datetime.timedelta(days=win_days)
    from_utc = from_dt.strftime("%Y-%m-%dT00:00:00Z")
    to_utc = to_dt.strftime("%Y-%m-%dT23:59:59Z")
    min_keep_epoch = int(from_dt.timestamp())
    max_keep_epoch = int(to_dt.timestamp())
    errors: list[str] = []

    prev_store = load_json_dict(BIQUOTE_HISTORY_FILE, {})
    prev_fallback = {
        "groups": prev_store.get("groups") if isinstance(prev_store.get("groups"), dict) else {},
        "events": prev_store.get("events") if isinstance(prev_store.get("events"), list) else [],
        "last_updated_ist": (prev_store.get("meta") or {}).get("last_updated_ist"),
    }

    merged_by_id: dict[str, dict] = {}
    for ev in prev_fallback["events"]:
        if isinstance(ev, dict):
            eid = clean_txt(ev.get("event_id"))
            ts = int(ev.get("ts_epoch") or 0)
            if eid and (ts == 0 or (min_keep_epoch <= ts <= max_keep_epoch)):
                merged_by_id[eid] = dict(ev)

    gcc_raw = fetch_calendar_slice(
        "GCC",
        {"countries": CAL_GCC_COUNTRIES, "from": from_utc, "to": to_utc, "limit": 500},
        errors,
    ) if time_left() >= 25 else []

    majors_raw = fetch_calendar_slice(
        "MAJORS_HIGH",
        {"countries": CAL_MAJOR_COUNTRIES, "importance": "high", "from": from_utc, "to": to_utc, "limit": 500},
        errors,
    ) if time_left() >= 15 else []

    filtered_past_speeches = 0

    for raw_ev in gcc_raw + majors_raw:
        ev_id = clean_txt(raw_ev.get("eventId") or raw_ev.get("id"))
        country = clean_txt(raw_ev.get("countryCode") or raw_ev.get("country")).upper()
        name = clean_txt(raw_ev.get("name") or raw_ev.get("title") or raw_ev.get("indicator"))
        if not name:
            continue

        dt_utc = parse_event_dt(raw_ev.get("time") or raw_ev.get("date"))
        ts_val = int(dt_utc.timestamp()) if dt_utc else 0
        is_future = (dt_utc is not None) and (dt_utc > now_utc or ts_val > now_epoch)

        if should_drop_event(name, is_future):
            filtered_past_speeches += 1
            continue

        dedup_key = ev_id or f"{country}|{name}|{dt_utc.isoformat() if dt_utc else ''}"
        region_grp = classify_region(country)
        time_mode = clean_txt(raw_ev.get("timeMode") or "")
        prior_val = raw_ev.get("revisedPrevious") if raw_ev.get("revisedPrevious") is not None else raw_ev.get("previous")

        old_ev = merged_by_id.get(dedup_key) or {}
        if is_future:
            act_str = "--"
        else:
            act_str = fmt_val(raw_ev.get("actual"))
            if act_str == "--" and old_ev.get("actual") not in (None, "", "--"):
                act_str = clean_txt(old_ev.get("actual"))

        fc_str = fmt_val(raw_ev.get("forecast"))
        if fc_str == "--" and old_ev.get("forecast") not in (None, "", "--"):
            fc_str = clean_txt(old_ev.get("forecast"))

        pr_str = fmt_val(prior_val)
        if pr_str == "--" and old_ev.get("prior") not in (None, "", "--"):
            pr_str = clean_txt(old_ev.get("prior"))

        merged_by_id[dedup_key] = {
            "event_id": dedup_key,
            "ts_epoch": ts_val if ts_val else int(old_ev.get("ts_epoch") or 0),
            "time_utc": dt_utc.isoformat() if dt_utc else clean_txt(old_ev.get("time_utc")),
            "date_ist": format_ist_display(dt_utc, time_mode) if dt_utc else (clean_txt(old_ev.get("date_ist")) or "--"),
            "is_future": is_future,
            "country": country or clean_txt(old_ev.get("country")) or "--",
            "currency": clean_txt(raw_ev.get("currency")) or clean_txt(old_ev.get("currency")) or "--",
            "region_group": region_grp,
            "indicator": name,
            "type": clean_txt(raw_ev.get("type")) or clean_txt(old_ev.get("type")) or "--",
            "importance": clean_txt(raw_ev.get("importance")) or clean_txt(old_ev.get("importance")) or "--",
            "actual": act_str,
            "forecast": fc_str,
            "prior": pr_str,
            "unit": pick_unit(raw_ev) or normalize_unit(old_ev.get("unit")),
            "multiplier": pick_multiplier(raw_ev) or normalize_multiplier(old_ev.get("multiplier")),
        }

    grouped: dict[str, list[dict]] = {g: [] for g in REGION_GROUPS}
    for ev in merged_by_id.values():
        ts = int(ev.get("ts_epoch") or 0)
        if ts != 0 and not (min_keep_epoch <= ts <= max_keep_epoch):
            continue
        is_fut = bool(ev.get("is_future")) or (ts > now_epoch)
        ind_txt = clean_txt(ev.get("indicator"))
        if should_drop_event(ind_txt, is_fut):
            continue
        reg = clean_txt(ev.get("region_group"))
        if reg not in REGION_GROUPS:
            reg = classify_region(ev.get("country") or "")
        ev["region_group"] = reg
        ev["is_future"] = is_fut
        ev["actual"] = "--" if is_fut else fmt_val(ev.get("actual"))
        ev["unit"] = normalize_unit(ev.get("unit"))
        ev["multiplier"] = normalize_multiplier(ev.get("multiplier"))
        grouped[reg].append(ev)

    for grp in REGION_GROUPS:
        grouped[grp].sort(key=lambda r: (int(r.get("ts_epoch") or 0), r.get("indicator") or ""))

    flat_sorted = [row for grp in REGION_GROUPS for row in grouped[grp]]

    store = {
        "meta": {
            "source": "biquote_calendar",
            "window": f"last_{win_days}d_to_next_{win_days}d",
            "retention_policy": "rolling_window_plus_previous_fallback",
            "from_utc": from_utc,
            "to_utc": to_utc,
            "created_at_ist": ((prev_store.get("meta") or {}).get("created_at_ist")) or ist_str,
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
        "previous_fallback": prev_fallback,
        "groups": grouped,
        "events": flat_sorted,
    }
    save_json_dict(BIQUOTE_HISTORY_FILE, store)
    print(
        f"Wrote {BIQUOTE_HISTORY_FILE}: kept={len(flat_sorted)}, "
        f"errors={len(errors)}"
    )
    return store


def main() -> None:
    seed_mode = os.environ.get("SEED_HISTORY", "").strip().lower() in ("1", "true", "yes")
    run_biquote_fetch(seed_history=seed_mode)


if __name__ == "__main__":
    main()
