import datetime
import json
import os
import re
import time
from zoneinfo import ZoneInfo

import requests

IST = ZoneInfo("Asia/Kolkata")
HISTORY_FILE = "history.json"
CHUNK_DAYS = 92  # ~3 months per step
MAX_CHUNKS = 10
REQUEST_SLEEP_SEC = 0.6

FRED_SERIES = {
    "ust": {
        "1M": "DGS1MO",
        "3M": "DGS3MO",
        "6M": "DGS6MO",
        "1Y": "DGS1",
        "2Y": "DGS2",
        "5Y": "DGS5",
        "10Y": "DGS10",
        "30Y": "DGS30",
    },
    "sov_10y": {
        "Euro Area": "IRLTLT01DEM156N",
        "France": "IRLTLT01FRM156N",
        "Italy": "IRLTLT01ITM156N",
        "United Kingdom": "IRLTLT01GBM156N",
        "Japan": "IRLTLT01JPM156N",
        "Switzerland": "IRLTLT01CHM156N",
        "Canada": "IRLTLT01CAM156N",
        "Australia": "IRLTLT01AUM156N",
        "Sweden": "IRLTLT01SEM156N",
        "Norway": "IRLTLT01NOM156N",
        "India": "INDIRLTLT01STM",
    },
    "credit": {
        "us_ig_oas": "BAMLC0A0CM",
        "us_hy_oas": "BAMLH0A0HYM2",
        "euro_hy_oas": "BAMLHE00EHYIOAS",
        "euro_em_corp_oas": "BAMLEMEBCRPIEOAS",
        "em_corp_oas": "BAMLEMCBPIOAS",
    },
    "macro_series": {
        "us_cpi": "CPIAUCSL",
        "us_core_cpi": "CPILFESL",
        "us_pce": "PCEPI",
        "us_core_pce": "PCEPILFE",
        "us_unemp": "UNRATE",
        "us_claims": "ICSA",
        "us_gdp": "A191RL1Q225SBEA",
    },
}

HTTP_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
}


def sanitize_err(msg: str) -> str:
    txt = str(msg or "")
    txt = re.sub(r"https?://\S+", "[redacted-url]", txt)
    txt = re.sub(r"(?:key|api_key)=[^&\s]+", "key=[redacted]", txt, flags=re.I)
    txt = re.sub(r"AIza[0-9A-Za-z\-_]{10,}", "[redacted-key]", txt)
    return txt[:240]


def load_history() -> dict:
    if not os.path.exists(HISTORY_FILE):
        return {
            "meta": {"created_at_ist": None, "last_updated_ist": None, "runs": []},
            "fred": {},
        }
    try:
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, dict):
                data.setdefault("meta", {"created_at_ist": None, "last_updated_ist": None, "runs": []})
                data["meta"].setdefault("runs", [])
                data.setdefault("fred", {})
                return data
    except Exception:
        pass
    return {
        "meta": {"created_at_ist": None, "last_updated_ist": None, "runs": []},
        "fred": {},
    }


def save_history(data: dict) -> None:
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def get_chunk_window(now_utc: datetime.datetime, chunk_idx: int) -> tuple[str, str]:
    idx = max(0, min(chunk_idx, MAX_CHUNKS - 1))
    end_date = now_utc.date() - datetime.timedelta(days=idx * CHUNK_DAYS)
    start_date = end_date - datetime.timedelta(days=CHUNK_DAYS)
    return start_date.isoformat(), end_date.isoformat()


def fetch_fred_chunk(series_id: str, cosd_str: str, coed_str: str) -> tuple[list[dict], str | None]:
    url = (
        f"https://fred.stlouisfed.org/graph/fredgraph.csv"
        f"?id={series_id}&cosd={cosd_str}&coed={coed_str}"
    )
    try:
        resp = requests.get(url, headers=HTTP_HEADERS, timeout=(5, 10))
        resp.raise_for_status()
        lines = [line.strip() for line in resp.text.splitlines() if line.strip()]
        rows = []
        for line in lines[1:]:
            parts = line.split(",")
            if len(parts) < 2:
                continue
            dt, val = parts[0].strip(), parts[1].strip()
            if val in (".", "", "NaN", "None"):
                continue
            try:
                datetime.date.fromisoformat(dt)
                rows.append({"date": dt, "value": float(val)})
            except ValueError:
                continue
        return rows, None
    except Exception as exc:
        return [], sanitize_err(exc)


def main() -> None:
    start_ts = time.monotonic()
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    now_ist_str = now_utc.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST")

    raw_chunk = os.environ.get("CHUNK_INDEX", "0").strip()
    try:
        chunk_idx = int(raw_chunk)
    except ValueError:
        chunk_idx = 0

    cosd_str, coed_str = get_chunk_window(now_utc, chunk_idx)
    store = load_history()
    if not store["meta"].get("created_at_ist"):
        store["meta"]["created_at_ist"] = now_ist_str

    fred_store = store["fred"]
    errors = []
    series_ok = 0
    rows_appended_total = 0

    # Single worker: strictly sequential requests
    for group_name, mapping in FRED_SERIES.items():
        fred_store.setdefault(group_name, {})
        for label, series_id in mapping.items():
            fred_store[group_name].setdefault(label, {
                "series_id": series_id,
                "observations": [],
            })
            entry = fred_store[group_name][label]
            entry["series_id"] = series_id
            obs_list = entry.setdefault("observations", [])

            rows, err = fetch_fred_chunk(series_id, cosd_str, coed_str)
            if err:
                errors.append(f"{group_name}.{label} ({series_id}): {err}")
            else:
                series_ok += 1
                for r in rows:
                    obs_list.append({
                        **r,
                        "chunk_index": chunk_idx,
                        "fetched_ist": now_ist_str,
                    })
                    rows_appended_total += 1

            time.sleep(REQUEST_SLEEP_SEC)

    store["meta"]["last_updated_ist"] = now_ist_str
    store["meta"]["runs"].append({
        "run_at_ist": now_ist_str,
        "chunk_index": chunk_idx,
        "window": {"cosd": cosd_str, "coed": coed_str},
        "series_ok": series_ok,
        "rows_appended": rows_appended_total,
        "errors_count": len(errors),
        "errors": errors,
        "elapsed_sec": round(time.monotonic() - start_ts, 1),
    })

    save_history(store)
    print(
        f"Chunk {chunk_idx} ({cosd_str} to {coed_str}): "
        f"{series_ok} series ok, {rows_appended_total} rows appended, "
        f"{len(errors)} errors in {store['meta']['runs'][-1]['elapsed_sec']}s.",
        flush=True,
    )


if __name__ == "__main__":
    main()
