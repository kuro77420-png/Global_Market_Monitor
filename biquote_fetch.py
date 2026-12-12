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
SCRIPT_BUDGET_SEC = 240.0

BIQUOTE_HISTORY_FILE = "biquote_history.json"
BIQUOTE_CAL_URL = "https://biquote.io/api/calendar"

INCREMENTAL_WINDOW_DAYS = 7
SEED_WINDOW_DAYS = 90
HISTORY_RETENTION_DAYS = 90
FORWARD_WINDOW_DAYS = 14
CHUNK_DAYS = 30
HTTP_SLEEP_SEC = 0.15

TIER_1_COUNTRIES = {"US"}
TIER_2_COUNTRIES = {"EU", "GB", "IN", "AE", "SA"}
TIER_3_COUNTRIES = {
    "CA", "AU", "CN", "JP", "NZ", "CH", "DE", "ES", "FR", "IT",
    "NO", "SE", "KR", "BR", "MX", "EG", "TR",
}
ALLOWED_COUNTRIES = TIER_1_COUNTRIES | TIER_2_COUNTRIES | TIER_3_COUNTRIES

CAL_SLICES = [
    ("TIER_1", "US"),
    ("TIER_2", "EU,GB,IN,AE,SA"),
    ("TIER_3_A", "CA,AU,CN,JP,NZ,CH"),
    ("TIER_3_B", "DE,ES,FR,IT,NO,SE"),
    ("TIER_3_C", "KR,BR,MX,EG,TR"),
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

INTEREST_RATE_DECISION_RE = re.compile(r"\binterest\s+rate\s+decision\b", re.I)
PMI_RE = re.compile(r"\bpmi\b", re.I)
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


def get_country_tier(country_code: str) -> int | None:
    c = str(country_code or "").strip().upper()
    if c in TIER_1_COUNTRIES:
        return 1
    if c in TIER_2_COUNTRIES:
        return 2
    if c in TIER_3_COUNTRIES:
        return 3
    return None


def normalize_unit(val: object) -> str:
    s = clean_txt(val)
    if not s or s.lower() in ("none", "null", "--", "nan"):
        return ""
    low = s.lower()
    if low in ("currency", "position"):
        return low
    if PERCENT_WORD_RE.search(low) or low == "%":
        return "%"
    if low in ("usd", "$"):
        return "$"
    if low in ("barrel", "barrels", "bbl"):
        return "bbl"
    if low in ("cubic feet", "cubicfeet", "cubic_feet", "cft"):
        return "cft"
    if low in ("hour", "hours", "hr"):
        return "hr"
    return s


def normalize_multiplier(val: object) -> str:
    s = clean_txt(val)
    if not s or s.lower() in ("none", "null", "--", "nan"):
        return ""
    low = s.lower()
    if low in ("t", "trillion", "trillions") or "trillion" in low:
        return "T"
    if low in ("b", "billion", "billions") or "billion" in low:
        return "B"
    if low in ("m", "million", "millions") or "million" in low:
        return "M"
    if low in ("k", "thousand", "thousands") or "thousand" in low:
        return "K"
    return s


def restrict_decimals_str(val: object, decimals: int = 2) -> str:
    if val is None:
        return "--"
    s = clean_txt(val)
    if not s or s.lower() in ("--", "none", "null", "nan"):
        return "--"
    s = PERCENT_WORD_RE.sub("%", s)
    s = re.sub(r"\s*%\s*", "%", s)
    try:
        num = round(float(s), decimals)
        formatted = f"{num:.{decimals}f}".rstrip("0").rstrip(".")
        return formatted if formatted else "0"
    except ValueError:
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


def evaluate_event_rules(
    country: str,
    indicator: str,
    sector: str,
    unit_norm: str,
    importance: str,
) -> tuple[bool, str | None]:
    tier = get_country_tier(country)
    if tier is None:
        return False, None

    if unit_norm in ("currency", "position"):
        return False, None

    sec_low = clean_txt(sector).lower()
    imp_low = clean_txt(importance).lower()

    is_ird = bool(INTEREST_RATE_DECISION_RE.search(indicator))
    is_pmi = bool(PMI_RE.search(indicator))
    is_inflation = (sec_low == "prices" and unit_norm == "%")
    is_gdp_allowed = (sec_low == "gdp" and tier in (1, 2))
    is_t1_high = (tier == 1 and imp_low == "high")

    if not (is_ird or is_pmi or is_inflation or is_gdp_allowed or is_t1_high):
        return False, None

    if is_inflation:
        tag = "inflation"
    elif sec_low == "gdp":
        tag = "gdp"
    elif is_ird:
        tag = "rates"
    elif is_pmi:
        tag = "pmi"
    elif imp_low == "high":
        tag = "high"
    else:
        tag = sec_low or "other"

    return True, tag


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


def run_biquote_fetch(seed_history: bool = False) -> dict:
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    now_epoch = int(now_utc.timestamp())
    cutoff_90d_epoch = int((now_utc - datetime.timedelta(days=HISTORY_RETENTION_DAYS)).timestamp())
    ist_str = now_utc.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST")

    back_days = SEED_WINDOW_DAYS if seed_history else INCREMENTAL_WINDOW_DAYS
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

    # Keep older events within 90 days; drop anything older than 90 days
    merged_by_id: dict[str, dict] = {}
    for ev in prev_events:
        if not isinstance(ev, dict):
            continue
        eid = clean_txt(ev.get("event_id"))
        ts = int(ev.get("ts_epoch") or 0)
        if not eid:
            continue
        if ts != 0 and ts < cutoff_90d_epoch:
            continue
        merged_by_id[eid] = dict(ev)

    chunks = iter_date_chunks(from_dt, to_dt, chunk_days=CHUNK_DAYS)
    raw_fetched_count = 0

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
            raw_fetched_count += len(rows)

            for raw_ev in rows:
                ev_id = clean_txt(raw_ev.get("eventId") or raw_ev.get("id"))
                country = clean_txt(raw_ev.get("countryCode") or raw_ev.get("country")).upper()
                name = clean_txt(raw_ev.get("name") or raw_ev.get("title") or raw_ev.get("indicator"))
                if not name:
                    continue

                dt_utc = parse_event_dt(raw_ev.get("time") or raw_ev.get("date"))
                ts_val = int(dt_utc.timestamp()) if dt_utc else 0
                if ts_val != 0 and ts_val < cutoff_90d_epoch:
                    continue

                is_future = (dt_utc is not None) and (dt_utc > now_utc or ts_val > now_epoch)
                sector_val = clean_txt(raw_ev.get("sector"))
                importance_val = clean_txt(raw_ev.get("importance"))
                unit_val = pick_unit(raw_ev)
                mult_val = pick_multiplier(raw_ev)

                keep, tag_val = evaluate_event_rules(
                    country=country,
                    indicator=name,
                    sector=sector_val,
                    unit_norm=unit_val,
                    importance=importance_val,
                )
                if not keep:
                    continue

                dedup_key = ev_id or f"{country}|{name}|{dt_utc.isoformat() if dt_utc else ''}"
                tier_num = get_country_tier(country)
                region_grp = classify_region(country)
                time_mode = clean_txt(raw_ev.get("timeMode") or "")
                prior_raw = raw_ev.get("revisedPrevious") if raw_ev.get("revisedPrevious") is not None else raw_ev.get("previous")

                old_ev = merged_by_id.get(dedup_key) or {}
                if is_future:
                    act_str = "--"
                else:
                    act_str = restrict_decimals_str(raw_ev.get("actual"), 2)
                    if act_str == "--" and old_ev.get("actual") not in (None, "", "--"):
                        act_str = restrict_decimals_str(old_ev.get("actual"), 2)

                fc_str = restrict_decimals_str(raw_ev.get("forecast"), 2)
                if fc_str == "--" and old_ev.get("forecast") not in (None, "", "--"):
                    fc_str = restrict_decimals_str(old_ev.get("forecast"), 2)

                pr_str = restrict_decimals_str(prior_raw, 2)
                if pr_str == "--" and old_ev.get("prior") not in (None, "", "--"):
                    pr_str = restrict_decimals_str(old_ev.get("prior"), 2)

                merged_by_id[dedup_key] = {
                    "event_id": dedup_key,
                    "tier": tier_num,
                    "tag": tag_val,
                    "sector": sector_val or clean_txt(old_ev.get("sector")),
                    "ts_epoch": ts_val if ts_val else int(old_ev.get("ts_epoch") or 0),
                    "time_utc": dt_utc.isoformat() if dt_utc else clean_txt(old_ev.get("time_utc")),
                    "date_ist": format_ist_display(dt_utc, time_mode) if dt_utc else (clean_txt(old_ev.get("date_ist")) or "--"),
                    "is_future": is_future,
                    "country": country or clean_txt(old_ev.get("country")) or "--",
                    "currency": clean_txt(raw_ev.get("currency")) or clean_txt(old_ev.get("currency")) or "--",
                    "region_group": region_grp,
                    "indicator": name,
                    "type": clean_txt(raw_ev.get("type")) or clean_txt(old_ev.get("type")) or "--",
                    "importance": importance_val or clean_txt(old_ev.get("importance")) or "--",
                    "actual": act_str,
                    "forecast": fc_str,
                    "prior": pr_str,
                    "unit": unit_val or normalize_unit(old_ev.get("unit")),
                    "multiplier": mult_val or normalize_multiplier(old_ev.get("multiplier")),
                }

            time.sleep(HTTP_SLEEP_SEC)
        if time_left() < 10:
            break

    grouped: dict[str, list[dict]] = {g: [] for g in REGION_GROUPS}
    for ev in merged_by_id.values():
        ts = int(ev.get("ts_epoch") or 0)
        if ts != 0 and ts < cutoff_90d_epoch:
            continue
        country = clean_txt(ev.get("country")).upper()
        name = clean_txt(ev.get("indicator"))
        unit_norm = normalize_unit(ev.get("unit"))
        sector_val = clean_txt(ev.get("sector"))
        importance_val = clean_txt(ev.get("importance"))

        keep, tag_val = evaluate_event_rules(
            country=country,
            indicator=name,
            sector=sector_val,
            unit_norm=unit_norm,
            importance=importance_val,
        )
        if not keep:
            continue

        is_fut = (ts > now_epoch) if ts > 0 else bool(ev.get("is_future"))
        reg = clean_txt(ev.get("region_group"))
        if reg not in REGION_GROUPS:
            reg = classify_region(country)

        ev["country"] = country
        ev["tier"] = get_country_tier(country)
        ev["tag"] = tag_val
        ev["sector"] = sector_val
        ev["region_group"] = reg
        ev["is_future"] = is_fut
        ev["actual"] = "--" if is_fut else restrict_decimals_str(ev.get("actual"), 2)
        ev["forecast"] = restrict_decimals_str(ev.get("forecast"), 2)
        ev["prior"] = restrict_decimals_str(ev.get("prior"), 2)
        ev["unit"] = unit_norm
        ev["multiplier"] = normalize_multiplier(ev.get("multiplier"))
        grouped[reg].append(ev)

    for grp in REGION_GROUPS:
        grouped[grp].sort(key=lambda r: (int(r.get("ts_epoch") or 0), r.get("indicator") or ""))

    flat_sorted = [row for grp in REGION_GROUPS for row in grouped[grp]]

    store = {
        "meta": {
            "source": "biquote_calendar",
            "window": f"last_{back_days}d_to_next_{FORWARD_WINDOW_DAYS}d",
            "retention_days": HISTORY_RETENTION_DAYS,
            "retention_policy": "keep_up_to_90d_delete_older",
            "from_utc": from_utc,
            "to_utc": to_utc,
            "created_at_ist": ((prev_store.get("meta") or {}).get("created_at_ist")) or ist_str,
            "last_updated_ist": ist_str,
            "last_updated_utc": now_utc.isoformat(),
            "diagnostics": {
                "seed_history": seed_history,
                "raw_fetched_count": raw_fetched_count,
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
        f"Wrote {BIQUOTE_HISTORY_FILE}: kept={len(flat_sorted)}, "
        f"errors={len(errors)}"
    )
    return store


def main() -> None:
    seed_mode = os.environ.get("SEED_HISTORY", "false").strip().lower() in ("1", "true", "yes")
    run_biquote_fetch(seed_history=seed_mode)


if __name__ == "__main__":
    main()
