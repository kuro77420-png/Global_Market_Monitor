import datetime
import html
import json
import os
import re
import time
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
import requests

IST = ZoneInfo("Asia/Kolkata")

CB_RATES_URL = "https://www.worldgovernmentbonds.com/central-bank-rates/"
SPREADS_URL = "https://www.worldgovernmentbonds.com/spread-historical-data/"
COUNTRY_URL_TMPL = "https://www.worldgovernmentbonds.com/country/{slug}/"

OUT_JSON_FILE = "wgb_data.json"
HISTORY_JSON_FILE = "wgb_history.json"

TARGET_COUNTRIES = [
    ("United States", "united-states"),
    ("Germany", "germany"),
    ("France", "france"),
    ("Italy", "italy"),
    ("Spain", "spain"),
    ("United Kingdom", "united-kingdom"),
    ("Switzerland", "switzerland"),
    ("Canada", "canada"),
    ("Australia", "australia"),
    ("New Zealand", "new-zealand"),
    ("Japan", "japan"),
    ("India", "india"),
    ("China", "china"),
    ("South Korea", "south-korea"),
    ("Saudi Arabia", "saudi-arabia"),
    ("United Arab Emirates", "united-arab-emirates"),
    ("Qatar", "qatar"),
    ("Kuwait", "kuwait"),
    ("Bahrain", "bahrain"),
    ("Oman", "oman"),
]

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.worldgovernmentbonds.com/",
}

VALID_RATING_RE = re.compile(
    r"^(?:AAA|AA\+|AA|AA-|A\+|A|A-|BBB\+|BBB|BBB-|BB\+|BB|BB-|B\+|B|B-|CCC\+|CCC|CCC-|CC|C|SD|D|NR|RD)(?:\s*\([^)]+\))?$",
    re.I,
)


def clean_txt(val: str | None) -> str:
    if not val:
        return ""
    txt = html.unescape(str(val))
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt


def parse_float(val: str | None) -> float | None:
    if not val:
        return None
    m = re.search(r"([+-]?\d+(?:\.\d+)?)", str(val).replace(",", ""))
    if not m:
        return None
    try:
        return float(m.group(1))
    except ValueError:
        return None


def load_json(path: str, default: dict) -> dict:
    if not os.path.exists(path):
        return json.loads(json.dumps(default))
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else json.loads(json.dumps(default))
    except Exception:
        return json.loads(json.dumps(default))


def save_json(path: str, payload: dict) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)


def fetch_html_with_diag(url: str, errors: list[str], label: str) -> tuple[str | None, dict]:
    diag = {
        "status": None,
        "bytes": 0,
        "title": "--",
        "table_count": 0,
        "async_vars": [],
        "has_loading_msg": False,
        "text_preview": "",
    }
    try:
        resp = requests.get(url, headers=HEADERS, timeout=(8, 20))
        diag["status"] = resp.status_code
        body = resp.text or ""
        diag["bytes"] = len(body)
        resp.raise_for_status()

        soup = BeautifulSoup(body, "html.parser")
        if soup.title and soup.title.string:
            diag["title"] = clean_txt(soup.title.string)[:100]
        diag["table_count"] = len(soup.find_all("table"))
        async_els = soup.select("[data-async-variable]")
        diag["async_vars"] = [
            f"{el.get('data-async-variable')}:{el.get('data-async-loaded', 'unset')}"
            for el in async_els[:10]
        ]
        plain = clean_txt(soup.get_text(" "))
        diag["has_loading_msg"] = ("loading data" in plain.lower()) or ("please wait" in plain.lower())
        diag["text_preview"] = plain[:220]
        return body, diag
    except Exception as exc:
        errors.append(f"{label}: {str(exc)[:180]}")
        return None, diag


def parse_central_bank_rates(html_str: str | None) -> tuple[dict[str, dict], dict]:
    """Parse /central-bank-rates/ table -> ({country_lower: {...}}, parse_diag)."""
    out: dict[str, dict] = {}
    pdiag = {"candidate_tables": 0, "rows_seen": 0, "rows_parsed": 0}
    if not html_str:
        return out, pdiag

    soup = BeautifulSoup(html_str, "html.parser")
    tables = soup.find_all("table")
    pdiag["candidate_tables"] = len(tables)

    for tbl in tables:
        tbody = tbl.find("tbody") or tbl
        trs = tbody.find_all("tr")
        for tr in trs:
            tds = tr.find_all("td")
            if len(tds) < 4:
                continue
            pdiag["rows_seen"] += 1
            country_td = tds[1] if len(tds) >= 5 else tds[0]
            rate_td = tds[2] if len(tds) >= 5 else tds[1]
            var_td = tds[3] if len(tds) >= 5 else tds[2]
            period_td = tds[4] if len(tds) >= 5 else tds[3]

            country_name = clean_txt(country_td.get("sorttable_customkey") or country_td.get_text())
            rate_txt = clean_txt(rate_td.get_text())
            if not country_name or "%" not in rate_txt and parse_float(rate_txt) is None:
                continue

            var_txt = clean_txt(var_td.get_text()) or "--"
            period_display = clean_txt(period_td.get_text())
            period_date = clean_txt(period_td.get("sorttable_customkey") or period_display)

            out[country_name.lower()] = {
                "country": country_name,
                "policy_rate_pct": parse_float(rate_td.get("sorttable_customkey") or rate_txt),
                "policy_rate_str": rate_txt or "--",
                "variation_pct": parse_float(var_td.get("sorttable_customkey") or var_txt),
                "variation_str": var_txt,
                "period_label": period_display or "--",
                "period_date": period_date or "--",
            }
            pdiag["rows_parsed"] += 1
        if pdiag["rows_parsed"] > 0:
            break

    return out, pdiag


def parse_spreads_page(html_str: str | None) -> tuple[dict[str, dict], str, dict]:
    """Parse /spread-historical-data/ table -> ({country_lower: {...}}, last_update_str, parse_diag)."""
    out: dict[str, dict] = {}
    last_update = "--"
    pdiag = {"candidate_tables": 0, "rows_seen": 0, "rows_parsed": 0}
    if not html_str:
        return out, last_update, pdiag

    m_upd = re.search(r"Last Update:\s*([^<\n]+)", html_str, re.I)
    if m_upd:
        last_update = clean_txt(m_upd.group(1))

    soup = BeautifulSoup(html_str, "html.parser")
    tables = soup.find_all("table")
    pdiag["candidate_tables"] = len(tables)

    for tbl in tables:
        tbody = tbl.find("tbody") or tbl
        trs = tbody.find_all("tr")
        for tr in trs:
            tds = tr.find_all("td")
            if len(tds) < 3:
                continue
            pdiag["rows_seen"] += 1
            country_td = tds[1] if len(tds) >= 3 else tds[0]
            y10_td = tds[2] if len(tds) >= 3 else tds[1]
            raw_label = clean_txt(country_td.get_text())
            country_name = clean_txt(country_td.get("sorttable_customkey") or raw_label.replace("(*)", ""))
            y10_raw = clean_txt(y10_td.get_text())
            y10_val = parse_float(y10_td.get("sorttable_customkey") or y10_raw)
            if not country_name or y10_val is None:
                continue

            out[country_name.lower()] = {
                "country": country_name,
                "synthetic_10y": "(*)" in raw_label,
                "yield_10y_pct": y10_val,
                "yield_10y_str": y10_raw or f"{y10_val:.3f}%",
                "spread_vs_de_bp": parse_float(tds[3].get("sorttable_customkey") or tds[3].get_text()) if len(tds) > 3 else None,
                "spread_vs_us_bp": parse_float(tds[4].get("sorttable_customkey") or tds[4].get_text()) if len(tds) > 4 else None,
                "spread_vs_cn_bp": parse_float(tds[5].get("sorttable_customkey") or tds[5].get_text()) if len(tds) > 5 else None,
                "spread_vs_au_bp": parse_float(tds[6].get("sorttable_customkey") or tds[6].get_text()) if len(tds) > 6 else None,
                "last_update_wgb": last_update,
            }
            pdiag["rows_parsed"] += 1
        if pdiag["rows_parsed"] > 0:
            break

    return out, last_update, pdiag


def parse_country_page(html_str: str | None) -> tuple[dict, dict]:
    """Extract main indicators, 5Y CDS, last update, and maturity curve rows from /country/<slug>/."""
    result = {
        "last_update_wgb": "--",
        "central_bank_rate_str": "--",
        "central_bank_rate_pct": None,
        "credit_rating": "--",
        "cds_5y_bp": None,
        "cds_5y_str": "--",
        "curve_tenors": [],
    }
    cdiag = {
        "bytes": len(html_str or ""),
        "tables": 0,
        "found_10y": False,
        "found_cds": False,
        "found_cb": False,
    }
    if not html_str:
        return result, cdiag

    m_upd = re.search(r"Last Update:\s*([^<\n]+)", html_str, re.I)
    if m_upd:
        result["last_update_wgb"] = clean_txt(m_upd.group(1))

    soup = BeautifulSoup(html_str, "html.parser")
    cdiag["tables"] = len(soup.find_all("table"))
    full_text = clean_txt(soup.get_text(" "))

    m_cb = re.search(r"Central Bank Rate[:\s]*([0-9]+(?:\.[0-9]+)?\s*%[^0-9\n]{0,30})", full_text, re.I)
    if m_cb:
        cb_str = clean_txt(m_cb.group(1)).split("5Y Credit")[0].split("Credit Default")[0].strip(" ,;")
        result["central_bank_rate_str"] = cb_str
        result["central_bank_rate_pct"] = parse_float(cb_str)
        cdiag["found_cb"] = result["central_bank_rate_pct"] is not None

    m_cds = re.search(
        r"(?:5Y\s*Credit\s*Default\s*Swap|5-Year\s*CDS|Credit\s*Default\s*Swap)[:\s]*([+-]?[0-9]+(?:\.[0-9]+)?\s*bp(?:s)?)",
        full_text,
        re.I,
    )
    if m_cds:
        cds_str = clean_txt(m_cds.group(1))
        result["cds_5y_str"] = cds_str
        result["cds_5y_bp"] = parse_float(cds_str)
        cdiag["found_cds"] = result["cds_5y_bp"] is not None

    m_rtg = re.search(
        r"(?:S&P|Moody'?s|Fitch|DBRS)\s*(?:Credit\s*)?Rating[:\s]*([A-Za-z0-9+\-]+(?:\s*\([^)]+\))?)",
        full_text,
        re.I,
    )
    if m_rtg:
        cand_rtg = clean_txt(m_rtg.group(1))
        if VALID_RATING_RE.match(cand_rtg):
            result["credit_rating"] = cand_rtg

    for tbl in soup.find_all("table"):
        headers = [clean_txt(th.get_text()).lower() for th in tbl.find_all("th")]
        if not headers:
            continue
        if any("maturity" in h or "tenor" in h or "residual" in h or "bond" in h for h in headers) and any("yield" in h for h in headers):
            tbody = tbl.find("tbody") or tbl
            for tr in tbody.find_all("tr"):
                cells = [clean_txt(td.get_text()) for td in tr.find_all("td")]
                if len(cells) >= 2 and cells[0]:
                    y_val = parse_float(cells[1])
                    result["curve_tenors"].append({
                        "tenor": cells[0],
                        "values": cells[1:],
                        "yield_pct": y_val,
                    })
                    if "10" in cells[0] and y_val is not None:
                        cdiag["found_10y"] = True
            if result["curve_tenors"]:
                break

    return result, cdiag


def match_entry(map_obj: dict[str, dict], country_name: str) -> dict:
    key = country_name.lower()
    if key in map_obj:
        return map_obj[key]
    for k, v in map_obj.items():
        if key in k or k in key:
            return v
    return {}


def main() -> None:
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    now_ist_str = now_utc.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST")
    run_date_iso = now_utc.astimezone(IST).date().isoformat()
    errors: list[str] = []

    cb_html, cb_http_diag = fetch_html_with_diag(CB_RATES_URL, errors, "WGB Central Bank Rates")
    sp_html, sp_http_diag = fetch_html_with_diag(SPREADS_URL, errors, "WGB Spreads")

    cb_map, cb_parse_diag = parse_central_bank_rates(cb_html)
    sp_map, spreads_last_update, sp_parse_diag = parse_spreads_page(sp_html)

    history = load_json(
        HISTORY_JSON_FILE,
        {"meta": {"created_at_ist": now_ist_str}, "snapshots": {}},
    )
    snapshots = history.setdefault("snapshots", {})
    day_snap = snapshots.setdefault(run_date_iso, {"fetched_at_ist": now_ist_str, "countries": {}})
    day_snap["fetched_at_ist"] = now_ist_str

    countries_out = []
    country_diags: dict[str, dict] = {}
    countries_with_10y = 0
    countries_with_cb = 0
    countries_with_cds = 0

    for country_name, slug in TARGET_COUNTRIES:
        c_html, c_http_diag = fetch_html_with_diag(COUNTRY_URL_TMPL.format(slug=slug), errors, f"WGB Country {slug}")
        c_info, c_parse_diag = parse_country_page(c_html)
        cb_info = match_entry(cb_map, country_name)
        sp_info = match_entry(sp_map, country_name)

        policy_rate_str = cb_info.get("policy_rate_str") or c_info.get("central_bank_rate_str") or "--"
        policy_rate_pct = cb_info.get("policy_rate_pct")
        if policy_rate_pct is None:
            policy_rate_pct = c_info.get("central_bank_rate_pct")

        yield_10y_pct = sp_info.get("yield_10y_pct")
        if yield_10y_pct is None and c_info.get("curve_tenors"):
            t10 = next((x for x in c_info["curve_tenors"] if "10" in str(x.get("tenor", ""))), None)
            if t10:
                yield_10y_pct = t10.get("yield_pct")

        if policy_rate_pct is not None:
            countries_with_cb += 1
        if yield_10y_pct is not None:
            countries_with_10y += 1
        if c_info.get("cds_5y_bp") is not None:
            countries_with_cds += 1

        as_of_wgb = (
            c_info.get("last_update_wgb")
            if c_info.get("last_update_wgb") not in (None, "", "--")
            else (sp_info.get("last_update_wgb") or spreads_last_update or "--")
        )

        record = {
            "country": country_name,
            "slug": slug,
            "as_of_wgb": as_of_wgb,
            "policy_rate_pct": policy_rate_pct,
            "policy_rate_str": policy_rate_str,
            "policy_variation_str": cb_info.get("variation_str") or "--",
            "policy_variation_pct": cb_info.get("variation_pct"),
            "policy_period_label": cb_info.get("period_label") or "--",
            "policy_period_date": cb_info.get("period_date") or "--",
            "yield_10y_pct": yield_10y_pct,
            "yield_10y_str": sp_info.get("yield_10y_str") or (f"{yield_10y_pct:.3f}%" if yield_10y_pct is not None else "--"),
            "synthetic_10y": bool(sp_info.get("synthetic_10y", False)),
            "spread_vs_de_bp": sp_info.get("spread_vs_de_bp"),
            "spread_vs_us_bp": sp_info.get("spread_vs_us_bp"),
            "spread_vs_cn_bp": sp_info.get("spread_vs_cn_bp"),
            "spread_vs_au_bp": sp_info.get("spread_vs_au_bp"),
            "cds_5y_bp": c_info.get("cds_5y_bp"),
            "cds_5y_str": c_info.get("cds_5y_str") or "--",
            "credit_rating": c_info.get("credit_rating") or "--",
            "curve_tenors": c_info.get("curve_tenors") or [],
        }

        prior_dates = sorted(d for d in snapshots.keys() if d < run_date_iso)
        prev_rec = snapshots[prior_dates[-1]]["countries"].get(country_name) if prior_dates else None
        if prev_rec and isinstance(prev_rec.get("yield_10y_pct"), (int, float)) and isinstance(yield_10y_pct, (int, float)):
            record["prev_snapshot_date"] = prior_dates[-1]
            record["prev_snapshot_10y_pct"] = prev_rec["yield_10y_pct"]
            record["chg_vs_prev_snapshot_bp"] = round((yield_10y_pct - prev_rec["yield_10y_pct"]) * 100.0, 2)
        else:
            record["prev_snapshot_date"] = prior_dates[-1] if prior_dates else None
            record["prev_snapshot_10y_pct"] = None
            record["chg_vs_prev_snapshot_bp"] = None

        day_snap["countries"][country_name] = record
        countries_out.append(record)
        country_diags[slug] = {**c_http_diag, **c_parse_diag}
        time.sleep(0.25)

    history["meta"]["last_updated_ist"] = now_ist_str
    history["meta"]["total_days_stored"] = len(snapshots)
    save_json(HISTORY_JSON_FILE, history)

    output = {
        "generated_at_utc": now_utc.isoformat(),
        "generated_at_ist": now_ist_str,
        "spreads_last_update_wgb": spreads_last_update,
        "sources": {
            "central_bank_rates": CB_RATES_URL,
            "spreads": SPREADS_URL,
            "country_template": COUNTRY_URL_TMPL,
        },
        "diagnostics": {
            "countries_requested": len(TARGET_COUNTRIES),
            "cb_rates_parsed": len(cb_map),
            "spreads_rows_parsed": len(sp_map),
            "countries_with_cb": countries_with_cb,
            "countries_with_10y": countries_with_10y,
            "countries_with_cds": countries_with_cds,
            "cb_page": {**cb_http_diag, **cb_parse_diag},
            "spreads_page": {**sp_http_diag, **sp_parse_diag},
            "sample_country_diag": {
                k: country_diags[k]
                for k in ("united-states", "germany", "india", "australia", "saudi-arabia")
                if k in country_diags
            },
            "errors": errors,
        },
        "countries": countries_out,
    }
    save_json(OUT_JSON_FILE, output)
    print(
        f"Wrote {OUT_JSON_FILE}: cb_rows={len(cb_map)}, spread_rows={len(sp_map)}, "
        f"with_cb={countries_with_cb}, with_10y={countries_with_10y}, with_cds={countries_with_cds}, errors={len(errors)}"
    )


if __name__ == "__main__":
    main()
