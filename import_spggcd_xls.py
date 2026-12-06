import datetime
import json
import os
import pandas as pd

YFINANCE_HISTORY_FILE = "yfinance_history.json"
DEFAULT_XLS_PATH = "PerformanceGraphExport (1).xls"
MARKET_RETENTION_DAYS = 730
IST_OFFSET = datetime.timezone(datetime.timedelta(hours=5, minutes=30))


def load_json_dict(path: str, fallback: dict) -> dict:
    if not os.path.exists(path):
        return json.loads(json.dumps(fallback))
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return data if isinstance(data, dict) else json.loads(json.dumps(fallback))


def save_json_dict(path: str, payload: dict) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)


def parse_sp_xls_prices(xls_path: str) -> dict[str, float]:
    raw = pd.read_excel(xls_path, sheet_name="Performance Graph", header=None)
    hdr_matches = raw.index[
        raw.iloc[:, 0].astype(str).str.strip().str.lower() == "effective date"
    ].tolist()
    if not hdr_matches:
        raise ValueError(f"Could not find 'Effective date' header in {xls_path}")

    start_row = hdr_matches[0] + 1
    sub = raw.iloc[start_row:, :2].copy()
    sub.columns = ["dt", "px"]
    sub["dt_clean"] = pd.to_datetime(sub["dt"], errors="coerce")
    sub["px_clean"] = pd.to_numeric(sub["px"], errors="coerce")
    sub = sub.dropna(subset=["dt_clean", "px_clean"])

    parsed: dict[str, float] = {}
    for _, row in sub.iterrows():
        px = float(row["px_clean"])
        if px > 0:
            iso_dt = row["dt_clean"].date().isoformat()
            parsed[iso_dt] = px
    return dict(sorted(parsed.items()))


def compute_pct_changes(price_map: dict[str, float]) -> dict:
    ordered = sorted((k, float(v)) for k, v in (price_map or {}).items())
    if not ordered:
        return {"current": None, "as_of": None}

    latest_dt_str, latest_val = ordered[-1]
    latest_dt = datetime.date.fromisoformat(latest_dt_str)

    def val_on_or_before_days(days_back: int) -> float | None:
        cutoff = latest_dt - datetime.timedelta(days=days_back)
        cands = [v for d, v in ordered if datetime.date.fromisoformat(d) <= cutoff]
        return cands[-1] if cands else None

    prior_1d = ordered[-2][1] if len(ordered) >= 2 else None

    def pct(ref: float | None) -> float | None:
        if ref is None or ref == 0:
            return None
        return round(((latest_val - ref) / ref) * 100.0, 2)

    return {
        "current": round(latest_val, 2),
        "as_of": latest_dt_str,
        "pct_1d": pct(prior_1d),
        "pct_1w": pct(val_on_or_before_days(7)),
        "pct_1m": pct(val_on_or_before_days(30)),
        "pct_3m": pct(val_on_or_before_days(91)),
        "pct_1y": pct(val_on_or_before_days(365)),
    }


def run_import(xls_path: str = DEFAULT_XLS_PATH) -> None:
    if not os.path.exists(xls_path):
        raise FileNotFoundError(f"S&P XLS file not found: {xls_path}")

    sp_prices = parse_sp_xls_prices(xls_path)
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    now_ist = now_utc.astimezone(IST_OFFSET)
    ist_str = now_ist.strftime("%d %b %Y, %I:%M %p IST")
    cutoff_iso = (now_utc.date() - datetime.timedelta(days=MARKET_RETENTION_DAYS)).isoformat()
    max_iso = now_ist.date().isoformat()

    store = load_json_dict(YFINANCE_HISTORY_FILE, {
        "meta": {
            "source": "yfinance",
            "created_at_ist": ist_str,
            "last_updated_ist": ist_str,
            "retention_days": MARKET_RETENTION_DAYS,
        },
        "tickers": {},
    })
    tickers_store = store.setdefault("tickers", {})

    t_entry = tickers_store.setdefault("^SPGGCD", {
        "name": "S&P GCC Composite (GCC)",
        "category": "equities",
        "detail": "GCC",
        "prices": {},
    })
    t_entry["name"] = "S&P GCC Composite (GCC)"
    t_entry["category"] = "equities"
    t_entry["detail"] = "GCC"

    existing_prices = t_entry.setdefault("prices", {})
    added_count = 0
    for dt_str, val in sp_prices.items():
        if dt_str not in existing_prices:
            existing_prices[dt_str] = float(val)
            added_count += 1

    cleaned = {}
    for dt_str, val in existing_prices.items():
        if isinstance(dt_str, str) and cutoff_iso <= dt_str <= max_iso:
            try:
                datetime.date.fromisoformat(dt_str)
                cleaned[dt_str] = float(val)
            except (ValueError, TypeError):
                continue
    t_entry["prices"] = dict(sorted(cleaned.items()))

    # Refresh ^SPGGCD entry inside latest_snapshot if present
    snap = store.get("latest_snapshot")
    if isinstance(snap, dict) and isinstance(snap.get("equities"), list):
        st = compute_pct_changes(t_entry["prices"])
        for r in snap["equities"]:
            if isinstance(r, dict) and r.get("symbol") == "^SPGGCD":
                r.update({
                    "current": st.get("current"),
                    "pct_1d": st.get("pct_1d"),
                    "pct_1w": st.get("pct_1w"),
                    "pct_1m": st.get("pct_1m"),
                    "pct_3m": st.get("pct_3m"),
                    "pct_1y": st.get("pct_1y"),
                })

    store.setdefault("meta", {})
    store["meta"]["last_updated_ist"] = ist_str
    store["meta"]["last_updated_utc"] = now_utc.isoformat()
    save_json_dict(YFINANCE_HISTORY_FILE, store)
    print(f"Imported ^SPGGCD from {xls_path}: added {added_count} new dates (total stored={len(t_entry['prices'])}).")


if __name__ == "__main__":
    xls_arg = os.environ.get("SPGGCD_XLS_PATH", DEFAULT_XLS_PATH).strip() or DEFAULT_XLS_PATH
    run_import(xls_arg)
