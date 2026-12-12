import csv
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
SCRIPT_BUDGET_SEC = 300.0

BIQUOTE_HISTORY_FILE = "biquote_history.json"
BIQUOTE_CSV_FILE = "biquote_all_datapoints.csv"
BIQUOTE_CAL_URL = "https://biquote.io/api/calendar"

INCREMENTAL_BACKWARD_DAYS = 7
SEED_BACKWARD_DAYS = 365
FORWARD_WINDOW_DAYS = 30
CHUNK_DAYS = 30
HTTP_SLEEP_SEC = 0.15

CAL_SLICES = [
    ("GCC", "SA,AE,QA,KW,OM,BH"),
    ("MAJORS_1", "US,IN,EU,DE,FR,ES,IT,CA,JP,AU,NZ"),
    ("MAJORS_2", "GB,CH,SE,NO,KR,CN,MX,BR"),
    ("TIERB_EUR", "PL,GR,PT,TR"),
    ("TIERB_APAC", "ID,TW,HK,SG"),
    ("TIERB_LATAM", "AR,CL,CO,PE"),
    ("TIERB_MENA_ROW", "EG,IL,ZA"),
]

REGION_GROUPS = ["North America", "Europe", "GCC", "APAC", "Latin America", "Other"]
LATAM_CODES = {"BR", "MX", "CL", "CO", "AR", "PE"}
GCC_CODES = {"SA", "AE", "QA", "KW", "OM", "BH"}
NA_CODES = {"US", "CA"}
APAC_CODES = {"IN", "JP", "AU", "NZ", "CN", "KR", "SG", "HK", "TW", "TH", "MY", "ID", "PH"}
EUROPE_CODES = {
    "EU", "XM", "DE", "FR", "IT", "ES", "GB", "UK", "CH", "SE", "NO",
    "NL", "BE", "AT", "PT", "IE", "FI", "GR", "PL", "CZ", "HU", "RO", "DK", "TR",
}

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

BASE_CSV_FIELDS = [
    "region_group",
    "country",
    "currency",
    "indicator",
    "type",
    "importance",
    "unit",
    "multiplier",
    "date_ist",
    "time_utc",
    "is_future",
    "actual",
    "forecast",
    "prior",
    "slice_tag",
    "event_id",
    "ts_epoch",
    "raw_json",
]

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


def iter_date_chunks(
    start_dt: datetime.datetime,
    end_dt: datetime.datetime,
    chunk_days: int = CHUNK_DAYS,
) -> list[tuple[str, str]]:
    chunks: list[tuple[str, str]] = []
    cur = start_dt
    while cur <= end_dt:
        nxt = min(end_dt, cur + datetime.timedelta(days=chunk_days - 1))
        chunks.append((
            cur.strftime("%Y-%m-%dT00:00:00Z"),
            nxt.strftime("%Y-%m-%dT23:59:59Z"),
        ))
        cur = nxt + datetime.timedelta(days=1)
    return chunks


def fetch_calendar_slice(tag: str, params: dict, errors: list[str]) -> list[dict]:
    try:
        resp = requests.get(BIQUOTE_CAL_URL, params=params, headers=HEADERS, timeout=(8, 20))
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


def export_all_datapoints_csv(events: list[dict], path: str = BIQUOTE_CSV_FILE) -> None:
    raw_extra_keys: list[str] = []
    seen_extra: set[str] = set()
    for ev in events:
        if not isinstance(ev, dict):
            continue
        raw_obj = ev.get("raw")
        if isinstance(raw_obj, dict):
            for k in raw_obj.keys():
                col = f"raw_{k}"
                if col not in BASE_CSV_FIELDS and col not in seen_extra:
                    seen_extra.add(col)
                    raw_extra_keys.append(col)

    fieldnames = BASE_CSV_FIELDS + raw_extra_keys
    sorted_rows = sorted(
        events,
        key=lambda r: (
            str(r.get("region_group") or ""),
            str(r.get("country") or ""),
            str(r.get("indicator") or ""),
            int(r.get("ts_epoch") or 0),
        ),
    )

    with open(path, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for ev in sorted_rows:
            raw_obj = ev.get("raw") if isinstance(ev.get("raw"), dict) else {}
            row = {k: ev.get(k, "") for k in BASE_CSV_FIELDS if k != "raw_json"}
            row["raw_json"] = json.dumps(raw_obj, ensure_ascii=False) if raw_obj else ""
            for k, v in raw_obj.items():
                col = f"raw_{k}"
                if col in seen_extra:
                    row[col] = json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v
            writer.writerow(row)


def run_biquote_fetch(seed_history: bool = False) -> dict:
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    now_epoch = int(now_utc.timestamp())
    ist_str = now_utc.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST")

    back_days = SEED_BACKWARD_DAYS if seed_history else INCREMENTAL_BACKWARD_DAYS
    from_dt = now_utc - datetime.timedelta(days=back_days)
    to_dt = now_utc + datetime.timedelta(days=FORWARD_WINDOW_DAYS)
    from_utc = from_dt.strftime("%Y-%m-%dT00:00:00Z")
    to_utc = to_dt.strftime("%Y-%m-%dT23:59:59Z")
    errors: list[str] = []

    prev_store = load_json_dict(BIQUOTE_HISTORY_FILE, {})
    prev_events = prev_store.get("events") if isinstance(prev_store.get("events"), list) else []
    prev_fallback = {
        "groups": prev_store.get("groups") if isinstance(prev_store.get("groups"), dict) else {},
        "events": prev_events,
        "last_updated_ist": (prev_store.get("meta") or {}).get("last_updated_ist"),
    }

    # Preserve all prior events without deleting older history
    merged_by_id: dict[str, dict] = {}
    for ev in prev_events:
        if isinstance(ev, dict):
            eid = clean_txt(ev.get("event_id"))
            if eid:
                merged_by_id[eid] = dict(ev)

    chunks = iter_date_chunks(from_dt, to_dt, chunk_days=CHUNK_DAYS)
    slice_counts: dict[str, int] = {tag: 0 for tag, _ in CAL_SLICES}
    all_raw: list[tuple[str, dict]] = []

    for tag, countries in CAL_SLICES:
        for c_from, c_to in chunks:
            if time_left() < 10:
                errors.append(f"Biquote paused at {tag} ({c_from[:10]}): time budget")
                break
            rows = fetch_calendar_slice(
                f"{tag}:{c_from[:10]}..{c_to[:10]}",
                {"countries": countries, "from": c_from, "to": c_to, "limit": 1000},
                errors,
            )
            slice_counts[tag] += len(rows)
            all_raw.extend((tag, ev) for ev in rows)
            time.sleep(HTTP_SLEEP_SEC)
        if time_left() < 10:
            break

    for tag, raw_ev in all_raw:
        ev_id = clean_txt(raw_ev.get("eventId") or raw_ev.get("id"))
        country = clean_txt(raw_ev.get("countryCode") or raw_ev.get("country")).upper()
        name = clean_txt(raw_ev.get("name") or raw_ev.get("title") or raw_ev.get("indicator"))
        if not name:
            continue

        dt_utc = parse_event_dt(raw_ev.get("time") or raw_ev.get("date"))
        ts_val = int(dt_utc.timestamp()) if dt_utc else 0
        is_future = (dt_utc is not None) and (dt_utc > now_utc or ts_val > now_epoch)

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
            "slice_tag": tag,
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
            "raw": raw_ev,
        }

    grouped: dict[str, list[dict]] = {g: [] for g in REGION_GROUPS}
    for ev in merged_by_id.values():
        ts = int(ev.get("ts_epoch") or 0)
        is_fut = (ts > now_epoch) if ts > 0 else bool(ev.get("is_future"))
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
    export_all_datapoints_csv(flat_sorted, BIQUOTE_CSV_FILE)

    store = {
        "meta": {
            "source": "biquote_calendar",
            "window": f"last_{back_days}d_to_next_{FORWARD_WINDOW_DAYS}d",
            "retention_policy": "preserve_all_historical_events",
            "from_utc": from_utc,
            "to_utc": to_utc,
            "csv_export_file": BIQUOTE_CSV_FILE,
            "created_at_ist": ((prev_store.get("meta") or {}).get("created_at_ist")) or ist_str,
            "last_updated_ist": ist_str,
            "last_updated_utc": now_utc.isoformat(),
            "diagnostics": {
                "seed_history": seed_history,
                "chunks_count": len(chunks),
                "raw_count_by_slice": slice_counts,
                "kept_total": len(flat_sorted),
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
        f"Wrote {BIQUOTE_HISTORY_FILE} and {BIQUOTE_CSV_FILE}: kept={len(flat_sorted)}, "
        f"errors={len(errors)}"
    )
    return store


def main() -> None:
    seed_mode = os.environ.get("SEED_HISTORY", "false").strip().lower() in ("1", "true", "yes")
    run_biquote_fetch(seed_history=seed_mode)


if __name__ == "__main__":
    main()
