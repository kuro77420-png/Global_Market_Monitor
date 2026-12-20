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

INCREMENTAL_WINDOW_DAYS = 14
SEED_WINDOW_DAYS = 28
HISTORY_RETENTION_DAYS = 28
FORWARD_WINDOW_DAYS = 14
CHUNK_DAYS = 28
HTTP_SLEEP_SEC = 0.15

TIER_1_COUNTRIES = {"US"}
TIER_2_COUNTRIES = {
    "EU", "GB", "IN", "AE", "SA",
    "CA", "AU", "CN", "JP", "NZ", "CH", "DE", "ES", "FR", "IT",
    "NO", "SE", "KR", "BR", "MX", "EG", "TR",
}

CAL_SLICES = [
    ("TIER_1", "US"),
    ("TIER_2_A", "EU,GB,IN,AE,SA"),
    ("TIER_2_B", "CA,AU,CN,JP,NZ,CH"),
    ("TIER_2_C", "DE,ES,FR,IT,NO,SE"),
    ("TIER_2_D", "KR,BR,MX,EG,TR"),
]

REGION_GROUPS = ["NTAM", "EURO", "MENA", "APAC", "LTAM", "OTH"]
MENA_CODES = {"SA", "AE", "TR", "EG"}
NA_CODES = {"US", "CA"}
APAC_CODES = {"IN", "JP", "AU", "NZ", "CN", "KR"}
LATAM_CODES = {"BR", "MX"}
EUROPE_CODES = {"EU", "GB", "CH", "DE", "ES", "FR", "IT", "NO", "SE"}

NSA_OR_SA_RE = re.compile(r"\b(?:n\.?\s*s\.?\s*a\.?|s\.?\s*a\.?)\b", re.I)
PPI_NAME_RE = re.compile(r"(?<![A-Za-z0-9])ppi(?![A-Za-z0-9])", re.I)
FED_DISTRICT_RE = re.compile(
    r"\b(?:boston|new\s+york|ny|philadelphia|cleveland|richmond|atlanta|chicago|st\.?\s*louis|minneapolis|kansas\s+city|dallas|san\s+francisco)\b.*\bfed\b|\bfed\b.*\b(?:boston|new\s+york|ny|philadelphia|cleveland|richmond|atlanta|chicago|st\.?\s*louis|minneapolis|kansas\s+city|dallas|san\s+francisco)\b",
    re.I,
)
SP_GLOBAL_RE = re.compile(r"\bs&p\s+global\b", re.I)
GLOBAL_EXCLUDED_RE = re.compile(
    r"(?:"
    r"\b(?:import|export)\s+price\s+index\b|"
    r"\b(?:government|manufacturing)\s+payrolls\b|"
    r"\bnonfarm\s+productivity\s+q/q\s*\(%\)|"
    r"\bdurable\s+goods\s+orders\b|"
    r"\bcapital\s+goods\b|"
    r"\bniesr\b|"
    r"\bcar\s+registrations\b|"
    r"\bindustrial\s+production\b|"
    r"\bcard\s+retail\s+sales\b|"
    r"\bboj\s+tankan\b|"
    r"\borders\b|"
    r"\bai\s+group\b"
    r")",
    re.I,
)
ISM_US_PMI_RE = re.compile(
    r"\bism\b.*\bpmi\b.*\b(?:manufacturing|non-?manufacturing|services)\b|\b(?:manufacturing|non-?manufacturing|services)\b.*\bism\b.*\bpmi\b",
    re.I,
)
TIER2_EXCLUDED_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:"
    r"ippi|wpi|rmpi|cfpi|"
    r"gdt\s+price\s+index|food\s+price\s+index|"
    r"energy|unprocessed\s+food|"
    r"common\s+cpi|wholesale\s+price(?:\s+index)?|producer\s+price(?:\s+index)?|"
    r"export|tokyo|import|commodity|corporate|median|tobacco|trade|fgv\s+igp-?di|fipe"
    r")(?![A-Za-z0-9])",
    re.I,
)
INTEREST_RATE_DECISION_RE = re.compile(r"\binterest\s+rate\s+decision\b", re.I)
PMI_RE = re.compile(r"\bpmi\b", re.I)
GDP_RE = re.compile(r"\bgdp\b", re.I)
HICP_RE = re.compile(r"\bhicp\b", re.I)
PERCENT_WORD_RE = re.compile(r"\bpercent(?:age(?:\s+points?)?)?\b", re.I)
UNEMPLOYMENT_RE = re.compile(r"\bunemployment\b", re.I)

UNIT_KEYS = ("unit", "units", "unitOfMeasure", "uom", "scale")
MULTIPLIER_KEYS = (
    "multiplier",
    "multipliers",
    "unitMultiplier",
    "scaleMultiplier",
    "magnitude",
    "factor",
)
MULTIPLIER_MAP = {
    "t": "T",
    "trillion": "T",
    "trillions": "T",
    "b": "B",
    "billion": "B",
    "billions": "B",
    "m": "M",
    "million": "M",
    "millions": "M",
    "k": "K",
    "thousand": "K",
    "thousands": "K",
}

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
    return re.sub(r"\s+", " ", txt).strip()


def normalize_country_code(raw_code: object) -> str:
    c = clean_txt(raw_code).upper()
    if c in ("EU", "XM", "EURO", "ECB"):
        return "EU"
    if c == "UK":
        return "GB"
    return c


def get_country_tier(country_code: str) -> int | None:
    c = normalize_country_code(country_code)
    if c in TIER_1_COUNTRIES:
        return 1
    if c in TIER_2_COUNTRIES:
        return 2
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
    if low in MULTIPLIER_MAP:
        return MULTIPLIER_MAP[low]
    for token, code in (("trillion", "T"), ("billion", "B"), ("million", "M"), ("thousand", "K")):
        if token in low:
            return code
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


def _pick_normalized(raw_ev: dict, keys: tuple[str, ...], normalizer) -> str:
    for k in keys:
        val = normalizer(raw_ev.get(k))
        if val:
            return val
    return ""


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
    c = normalize_country_code(country_code)
    if c in MENA_CODES:
        return "MENA"
    if c in NA_CODES:
        return "NTAM"
    if c in APAC_CODES:
        return "APAC"
    if c in LATAM_CODES:
        return "LTAM"
    if c in EUROPE_CODES:
        return "EURO"
    return "OTH"


def format_ist_display(dt_utc: datetime.datetime | None, time_mode: str) -> str:
    if dt_utc is None:
        return "--"
    dt_ist = dt_utc.astimezone(IST)
    if str(time_mode or "").strip().lower() != "exact":
        return dt_ist.strftime("%d %b %Y")
    return dt_ist.strftime("%d %b %Y, %I:%M %p IST")

def classify_event_type(indicator: str, sector: str) -> str:
    sec_low = clean_txt(sector).lower()
    if INTEREST_RATE_DECISION_RE.search(indicator):
        return "Policy Rate"
    if PMI_RE.search(indicator) or sec_low in ("consumer", "business", "housing"):
        return "Sentiment"
    if sec_low == "prices" or re.search(r"\bprice?\b", indicator, re.I):
        return "Inflation"
    if GDP_RE.search(indicator) or sec_low == "gdp":
        return "GDP"
    if sec_low == "jobs":
        return "Labor"
    return "Others"


def evaluate_event_rules(
    country: str,
    indicator: str,
    sector: str,
    unit_norm: str,
    importance: str,
) -> tuple[bool, str]:
    c_up = normalize_country_code(country)
    tier = get_country_tier(c_up)
    event_type = classify_event_type(indicator, sector)
    if tier is None or unit_norm in ("currency", "position"):
        return False, event_type

    sec_low = clean_txt(sector).lower()
    if sec_low == "prices" and unit_norm != "%":
        return False, event_type

    # Global removals (Tier 1 & Tier 2)
    if (
        NSA_OR_SA_RE.search(indicator)
        or PPI_NAME_RE.search(indicator)
        or FED_DISTRICT_RE.search(indicator)
        or GLOBAL_EXCLUDED_RE.search(indicator)
    ):
        return False, event_type

    imp_low = clean_txt(importance).lower()
    has_gdp = bool(GDP_RE.search(indicator) or sec_low == "gdp")
    has_ird = bool(INTEREST_RATE_DECISION_RE.search(indicator))
    has_prices_pct = sec_low == "prices" and unit_norm == "%"

    if tier == 1:
        if SP_GLOBAL_RE.search(indicator):
            return False, event_type
        keep = (
            imp_low == "high"
            or bool(ISM_US_PMI_RE.search(indicator))
            or has_gdp
            or has_prices_pct
            or has_ird
        )
        return keep, event_type

    # Tier 2 (merged non-US)
    if TIER2_EXCLUDED_RE.search(indicator):
        return False, event_type
    if HICP_RE.search(indicator) and c_up != "EU":
        return False, event_type

    has_pmi = bool(PMI_RE.search(indicator))
    has_price_pct_in_name = bool(
        (sec_low == "prices" or "price" in indicator.lower())
        and ("%" in indicator or unit_norm == "%")
    )
    has_tier2_unemployment = bool(UNEMPLOYMENT_RE.search(indicator) and unit_norm == "%")
    keep = has_pmi or has_price_pct_in_name or has_gdp or has_ird or has_tier2_unemployment
    return keep, event_type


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
    cutoff_epoch = int((now_utc - datetime.timedelta(days=HISTORY_RETENTION_DAYS)).timestamp())
    ist_str = now_utc.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST")

    back_days = SEED_WINDOW_DAYS if seed_history else INCREMENTAL_WINDOW_DAYS
    from_dt = now_utc - datetime.timedelta(days=back_days)
    to_dt = now_utc + datetime.timedelta(days=FORWARD_WINDOW_DAYS)
    from_utc = from_dt.strftime("%Y-%m-%dT00:00:00Z")
    to_utc = to_dt.strftime("%Y-%m-%dT23:59:59Z")
    errors: list[str] = []

    prev_store = {} if seed_history else load_json_dict(BIQUOTE_HISTORY_FILE, {})
    prev_fallback = {
        "groups": prev_store.get("groups") if isinstance(prev_store.get("groups"), dict) else {},
        "last_updated_ist": (prev_store.get("meta") or {}).get("last_updated_ist"),
    }

    records_by_id: dict[str, dict] = {}
    if not seed_history and isinstance(prev_store.get("groups"), dict):
        for grp_list in prev_store["groups"].values():
            for ev in (grp_list or []):
                if not isinstance(ev, dict):
                    continue
                eid = clean_txt(ev.get("event_id"))
                ts = int(ev.get("ts_epoch") or 0)
                if not eid or (ts != 0 and ts < cutoff_epoch):
                    continue
                country = normalize_country_code(ev.get("country"))
                name = clean_txt(ev.get("indicator"))
                unit_norm = normalize_unit(ev.get("unit"))
                ev_type = clean_txt(ev.get("type")) or classify_event_type(name, "")
                keep, resolved_type = evaluate_event_rules(country, name, ev_type, unit_norm, "")
                if not keep:
                    continue
                is_fut = (ts > now_epoch) if ts > 0 else bool(ev.get("is_future"))
                records_by_id[eid] = {
                    "event_id": eid,
                    "tier": get_country_tier(country),
                    "ts_epoch": ts,
                    "date_ist": clean_txt(ev.get("date_ist")) or "--",
                    "is_future": is_fut,
                    "country": country or "--",
                    "currency": clean_txt(ev.get("currency")) or "--",
                    "region_group": classify_region(country),
                    "indicator": name,
                    "type": resolved_type,
                    "actual": "--" if is_fut else restrict_decimals_str(ev.get("actual"), 2),
                    "forecast": restrict_decimals_str(ev.get("forecast"), 2),
                    "prior": restrict_decimals_str(ev.get("prior"), 2),
                    "unit": unit_norm,
                    "multiplier": normalize_multiplier(ev.get("multiplier")),
                }

    chunks = iter_date_chunks(from_dt, to_dt, chunk_days=CHUNK_DAYS)
    raw_fetched_count = 0
    timed_out = False

    for tag, countries in CAL_SLICES:
        for c_from, c_to in chunks:
            if time_left() < 10:
                errors.append(f"Biquote paused at {tag} ({c_from[:10]}): time budget")
                timed_out = True
                break
            rows = fetch_calendar_slice(
                f"{tag}:{c_from[:10]}..{c_to[:10]}",
                {"countries": countries, "from": c_from, "to": c_to, "limit": 1000},
                errors,
            )
            raw_fetched_count += len(rows)

            for raw_ev in rows:
                ev_id = clean_txt(raw_ev.get("eventId") or raw_ev.get("id"))
                country = normalize_country_code(raw_ev.get("countryCode") or raw_ev.get("country"))
                name = clean_txt(raw_ev.get("name") or raw_ev.get("title") or raw_ev.get("indicator"))
                if not name:
                    continue

                dt_utc = parse_event_dt(raw_ev.get("time") or raw_ev.get("date"))
                ts_val = int(dt_utc.timestamp()) if dt_utc else 0
                if ts_val != 0 and ts_val < cutoff_epoch:
                    continue

                is_future = (dt_utc is not None) and (dt_utc > now_utc or ts_val > now_epoch)
                sector_val = clean_txt(raw_ev.get("sector"))
                importance_val = clean_txt(raw_ev.get("importance"))
                unit_val = _pick_normalized(raw_ev, UNIT_KEYS, normalize_unit)
                mult_val = _pick_normalized(raw_ev, MULTIPLIER_KEYS, normalize_multiplier)

                keep, event_type = evaluate_event_rules(
                    country=country,
                    indicator=name,
                    sector=sector_val,
                    unit_norm=unit_val,
                    importance=importance_val,
                )
                if not keep:
                    continue

                dedup_key = ev_id or f"{country}|{name}|{dt_utc.isoformat() if dt_utc else ''}"
                prior_raw = (
                    raw_ev.get("revisedPrevious")
                    if raw_ev.get("revisedPrevious") is not None
                    else raw_ev.get("previous")
                )

                records_by_id[dedup_key] = {
                    "event_id": dedup_key,
                    "tier": get_country_tier(country),
                    "ts_epoch": ts_val,
                    "date_ist": format_ist_display(dt_utc, clean_txt(raw_ev.get("timeMode"))) if dt_utc else "--",
                    "is_future": is_future,
                    "country": country or "--",
                    "currency": clean_txt(raw_ev.get("currency")) or "--",
                    "region_group": classify_region(country),
                    "indicator": name,
                    "type": event_type,
                    "actual": "--" if is_future else restrict_decimals_str(raw_ev.get("actual"), 2),
                    "forecast": restrict_decimals_str(raw_ev.get("forecast"), 2),
                    "prior": restrict_decimals_str(prior_raw, 2),
                    "unit": unit_val,
                    "multiplier": mult_val,
                }

            time.sleep(HTTP_SLEEP_SEC)
        if timed_out:
            break

    grouped: dict[str, list[dict]] = {g: [] for g in REGION_GROUPS}
    for ev in records_by_id.values():
        ts = int(ev.get("ts_epoch") or 0)
        is_fut = (ts > now_epoch) if ts > 0 else bool(ev.get("is_future"))
        reg = ev.get("region_group") if ev.get("region_group") in REGION_GROUPS else classify_region(ev.get("country") or "")
        ev["region_group"] = reg
        ev["is_future"] = is_fut
        ev["actual"] = "--" if is_fut else restrict_decimals_str(ev.get("actual"), 2)
        grouped[reg].append(ev)

    total_kept = sum(len(grouped[g]) for g in REGION_GROUPS)
    prior_created_ist = None if seed_history else (prev_store.get("meta") or {}).get("created_at_ist")

    store = {
        "meta": {
            "source": "biquote_calendar",
            "window": f"last_{back_days}d_to_next_{FORWARD_WINDOW_DAYS}d",
            "retention_days": HISTORY_RETENTION_DAYS,
            "retention_policy": "wipe_on_seed_else_keep_retention_days",
            "from_utc": from_utc,
            "to_utc": to_utc,
            "created_at_ist": prior_created_ist or ist_str,
            "last_updated_ist": ist_str,
            "last_updated_utc": now_utc.isoformat(),
            "diagnostics": {
                "seed_history": seed_history,
                "raw_fetched_count": raw_fetched_count,
                "kept_total": total_kept,
                "counts_by_group": {g: len(grouped[g]) for g in REGION_GROUPS},
                "errors": errors,
                "elapsed_sec": round(time.monotonic() - START_TS, 1),
            },
        },
        "previous_fallback": prev_fallback,
        "groups": grouped,
    }
    save_json_dict(BIQUOTE_HISTORY_FILE, store)
    print(f"Wrote {BIQUOTE_HISTORY_FILE}: kept={total_kept}, errors={len(errors)}")
    return store


def main() -> None:
    seed_mode = os.environ.get("SEED_HISTORY", "false").strip().lower() in ("1", "true", "yes")
    run_biquote_fetch(seed_history=seed_mode)


if __name__ == "__main__":
    main()
