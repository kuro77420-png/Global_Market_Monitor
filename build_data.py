import datetime
import html
import json
import os
import re
import time
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
START_TS = time.monotonic()

NEWS_HISTORY_FILE = "news_history.json"
BIQUOTE_HISTORY_FILE = "biquote_history.json"
FED_HISTORY_FILE = "fed_history.json"
WGB_HISTORY_FILE = "wgb_history.json"
YFINANCE_HISTORY_FILE = "yfinance_history.json"
OUT_DATA_FILE = "data.json"

REGION_GROUPS = ["North America", "Europe", "GCC", "APAC"]
SOV_REGION_ORDER = ["North America", "Europe", "APAC", "Latin America", "Other"]
NEWS_REGIONS = ["N.AM", "MENA", "EURO", "APAC", "L.AM", "OTH"]
NEWS_TOPICS = ["MACRO", "FICC", "RATC", "EQTY", "OTLK", "OTH"]

SOV_IMPORTANCE_RANK = {
SOV_IMPORTANCE_RANK = {
    "US": 1,
    "CA": 2,
    "DE": 3,
    "FR": 4,
    "IT": 5,
    "GB": 6,
    "NO": 7,
    "SE": 8,
    "CH": 9,
    "AU": 10,
    "NZ": 11,
    "JP": 12,
    "KR": 13,
    "CN": 14,
    "IN": 15,
    "MX": 16,
    "BR": 17,
}

CODE_TO_CANONICAL_COUNTRY = {
    "US": "United States",
    "CA": "Canada",
    "DE": "Germany",
    "FR": "France",
    "IT": "Italy",
    "GB": "United Kingdom",
    "CH": "Switzerland",
    "SE": "Sweden",
    "NO": "Norway",
    "JP": "Japan",
    "AU": "Australia",
    "NZ": "New Zealand",
    "IN": "India",
    "CN": "China",
    "KR": "South Korea",
    "BR": "Brazil",
    "MX": "Mexico",
}

NAME_TO_CODE = {
    "united states": "US",
    "usa": "US",
    "canada": "CA",
    "germany": "DE",
    "france": "FR",
    "italy": "IT",
    "united kingdom": "GB",
    "uk": "GB",
    "switzerland": "CH",
    "sweden": "SE",
    "norway": "NO",
    "japan": "JP",
    "australia": "AU",
    "new zealand": "NZ",
    "india": "IN",
    "china": "CN",
    "south korea": "KR",
    "korea": "KR",
    "brazil": "BR",
    "mexico": "MX",
}

BIS_DEFAULT_REGION = {
    "US": "North America",
    "CA": "North America",
    "DE": "Europe",
    "FR": "Europe",
    "IT": "Europe",
    "GB": "Europe",
    "CH": "Europe",
    "SE": "Europe",
    "NO": "Europe",
    "JP": "APAC",
    "AU": "APAC",
    "NZ": "APAC",
    "IN": "APAC",
    "CN": "APAC",
    "KR": "APAC",
    "BR": "Latin America",
    "MX": "Latin America",
}

SPEECH_SUMMIT_RE = re.compile(
    r"\b(speech|speeches|speaks|remarks|summit|forum|symposium|conference|testimony|address)\b",
    re.I,
)
ALLOWED_RATING_AGENCY_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:S&P Global Ratings|S&P Ratings|S&P|Moody'?s(?! Analytics)|Fitch(?: Ratings)?|DBRS(?: Morningstar)?)(?![A-Za-z0-9])",
    re.I,
)
RATING_ACTION_WORDS_RE = re.compile(
    r"\b(?:downgrad\w*|upgrad\w*|affirm\w*|rating(?:s| action| watch)?|"
    r"outlook\s+(?:to\s+)?(?:negative|positive|stable)|(?:negative|positive|stable)\s+outlook|"
    r"credit\s+watch|sovereign|issuer|junk|investment[- ]grade|sukuk|bonds?|issuance|default)\b",
    re.I,
)
ANALYST_NOISE_RE = re.compile(
    r"\b(?:price targets?|buy rating|sell rating|hold rating|overweight|underweight|outperform|stock upgrade|stock downgrade)\b",
    re.I,
)


def clean_txt(val: object) -> str:
    if val is None:
        return ""
    txt = html.unescape(str(val))
    txt = re.sub(r"<[^>]+>", " ", txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt


def resolve_country_code(raw_code: object, raw_name: object) -> str:
    c = clean_txt(raw_code).upper()
    n = clean_txt(raw_name).lower()
    if c == "SA" or n == "saudi arabia":
        return ""
    if c == "XM" and n == "germany":
        return "DE"
    if c in CODE_TO_CANONICAL_COUNTRY:
        return c
    if n in NAME_TO_CODE:
        return NAME_TO_CODE[n]
    return c or clean_txt(raw_name).upper()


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


def is_strict_rating_story(title: str, summary: str) -> bool:
    if ANALYST_NOISE_RE.search(title or ""):
        return False
    combined = f"{title or ''} {summary or ''}"
    return bool(ALLOWED_RATING_AGENCY_RE.search(combined) and RATING_ACTION_WORDS_RE.search(combined))


def build_news_section(news_store: dict, now_utc: datetime.datetime) -> list[dict]:
    cutoff_30d = int((now_utc - datetime.timedelta(days=30)).timestamp())
    raw_items = [it for it in (news_store.get("items") or []) if isinstance(it, dict)]
    cleaned: list[dict] = []

    for it in raw_items:
        ts = int(it.get("ts_epoch") or 0)
        if ts < cutoff_30d:
            continue
        title = clean_txt(it.get("title"))
        if not title:
            continue
        reg = str(it.get("region") or "OTH").upper()
        if reg not in NEWS_REGIONS:
            reg = "OTH"
        top = str(it.get("topic") or "OTH").upper()
        if top not in NEWS_TOPICS:
            top = "OTH"
        summ = clean_txt(it.get("summary") or it.get("snippet"))

        if top == "RATC" and not is_strict_rating_story(title, summ):
            top = "FICC"

        rel_out: list[dict] = []
        for r in (it.get("related_sources") or []):
            if isinstance(r, dict):
                rn = clean_txt(r.get("source"))
                rl = clean_txt(r.get("link"))
                if rn:
                    rel_out.append({"source": rn, "link": rl})

        cleaned.append({
            "id": clean_txt(it.get("id")) or f"{ts}-{abs(hash(title))}",
            "region": reg,
            "topic": top,
            "bank": it.get("bank"),
            "commodity": it.get("commodity"),
            "title": title,
            "summary": summ,
            "source": clean_txt(it.get("source")) or "News",
            "published_ist": clean_txt(it.get("published_ist")) or "--",
            "ts_epoch": ts,
            "link": clean_txt(it.get("link")),
            "importance": int(it.get("importance") or 2),
            "related_sources": rel_out[:5],
        })

    cleaned.sort(key=lambda x: -int(x.get("ts_epoch") or 0))
    return cleaned[:180]


def extract_mcx_from_news(news_items: list[dict]) -> list[dict]:
    mcx_hits = []
    mcx_re = re.compile(r"\b(mcx|gold|silver)\b.*?(?:₹|rs\.?|inr)\s*[0-9,]+(?:\.[0-9]+)?", re.I)
    for it in news_items:
        hay = f"{it.get('title', '')} {it.get('summary', '')}"
        if "mcx" in hay.lower() or "₹" in hay:
            m = mcx_re.search(hay)
            if m:
                metal = "Silver" if "silver" in m.group(1).lower() else "Gold"
                mcx_hits.append({
                    "metal": metal,
                    "quote": m.group(0)[:80],
                    "source": it.get("source", "News"),
                    "link": it.get("link", ""),
                })
                if len(mcx_hits) >= 3:
                    break
    return mcx_hits


def build_calendar_section(bq_store: dict, now_utc: datetime.datetime) -> dict[str, list[dict]]:
    grouped: dict[str, list[dict]] = {g: [] for g in REGION_GROUPS}
    raw_events = bq_store.get("events")
    if not isinstance(raw_events, list) or not raw_events:
        grp_src = bq_store.get("groups") or {}
        raw_events = [ev for g in REGION_GROUPS for ev in (grp_src.get(g) or [])]

    now_epoch = int(now_utc.timestamp())
    seen: set[str] = set()

    for ev in (raw_events or []):
        if not isinstance(ev, dict):
            continue
        indicator = clean_txt(ev.get("indicator") or ev.get("name"))
        if not indicator:
            continue
        ts = int(ev.get("ts_epoch") or 0)
        is_future = bool(ev.get("is_future")) or (ts > now_epoch)
        if SPEECH_SUMMIT_RE.search(indicator) and not is_future:
            continue

        reg = clean_txt(ev.get("region_group"))
        if reg not in REGION_GROUPS:
            cc = clean_txt(ev.get("country")).upper()
            if cc in {"AE", "QA", "KW", "OM", "BH"}:
                reg = "GCC"
            elif cc in {"US", "CA"}:
                reg = "North America"
            elif cc in {"IN", "JP", "AU", "NZ", "CN", "KR", "SG", "HK", "TW", "TH", "MY", "ID", "PH"}:
                reg = "APAC"
            else:
                reg = "Europe"

        eid = clean_txt(ev.get("event_id")) or f"{reg}|{ts}|{indicator}"
        if eid in seen:
            continue
        seen.add(eid)

        grouped[reg].append({
            "event_id": eid,
            "ts_epoch": ts,
            "date_ist": clean_txt(ev.get("date_ist")) or "--",
            "is_future": is_future,
            "country": clean_txt(ev.get("country")) or "--",
            "currency": clean_txt(ev.get("currency")) or "--",
            "region_group": reg,
            "indicator": indicator,
            "importance": clean_txt(ev.get("importance")) or "--",
            "actual": clean_txt(ev.get("actual")) or "--",
            "forecast": clean_txt(ev.get("forecast")) or "--",
            "prior": clean_txt(ev.get("prior")) or "--",
        })

    for g in REGION_GROUPS:
        grouped[g].sort(key=lambda r: (int(r.get("ts_epoch") or 0), r.get("indicator") or ""))

    return grouped


def _compute_series_stats_from_obs(obs_map: dict, is_bps_diff: bool = False, whole_bps: bool = False) -> dict:
    ordered = []
    for k, v in (obs_map or {}).items():
        if isinstance(k, str) and v is not None:
            try:
                datetime.date.fromisoformat(k)
                ordered.append((k, float(v)))
            except (ValueError, TypeError):
                continue
    ordered.sort(key=lambda x: x[0])
    if not ordered:
        return {"close": None, "as_of": None, "chg_1d": None, "chg_1w": None, "chg_1m": None, "chg_3m": None, "chg_1y": None}

    latest_dt_str, latest_val = ordered[-1]
    latest_dt = datetime.date.fromisoformat(latest_dt_str)

    def val_on_or_before(days_back: int) -> float | None:
        cutoff = latest_dt - datetime.timedelta(days=days_back)
        cands = [val for dt_s, val in ordered if datetime.date.fromisoformat(dt_s) <= cutoff]
        return cands[-1] if cands else None

    prior_1d = ordered[-2][1] if len(ordered) >= 2 else None

    def delta(ref: float | None) -> float | int | None:
        if ref is None:
            return None
        if is_bps_diff:
            raw_bp = (latest_val - ref) * 100.0
            return int(round(raw_bp)) if whole_bps else round(raw_bp, 1)
        return round(latest_val - ref, 4)

    return {
        "close": round(latest_val, 4),
        "as_of": latest_dt_str,
        "chg_1d": delta(prior_1d),
        "chg_1w": delta(val_on_or_before(7)),
        "chg_1m": delta(val_on_or_before(30)),
        "chg_3m": delta(val_on_or_before(91)),
        "chg_1y": delta(val_on_or_before(365)),
    }


def _snap_stats(snap_item: dict, fallback_as_of: str | None = None, whole_bps: bool = False) -> dict:
    s = snap_item or {}
    out = {}
    for hk in ("chg_1d", "chg_1w", "chg_1m", "chg_3m", "chg_1y"):
        v = s.get(hk)
        if whole_bps and isinstance(v, (int, float)):
            out[hk] = int(round(float(v)))
        else:
            out[hk] = v
    return {
        "close": s.get("latest") if s.get("latest") is not None else s.get("close"),
        "as_of": s.get("as_of") or fallback_as_of,
        **out,
    }


def build_fed_sections(fed_store: dict) -> tuple[dict, dict, dict, dict, dict, str | None, str | None]:
    ust_tenors_store = (fed_store.get("ust_par") or {}).get("tenors") or {}
    fred_series_store = (fed_store.get("fred") or {}).get("series") or {}
    latest_snap = fed_store.get("latest_snapshot") or {}

    ust_curve = {}
    tenor_order = ["1M", "2M", "3M", "6M", "1Y", "2Y", "3Y", "5Y", "7Y", "10Y", "20Y", "30Y"]
    as_of_dates = []

    for tenor in tenor_order:
        obs = (ust_tenors_store.get(tenor) or {}).get("observations") or {}
        st = (
            _compute_series_stats_from_obs(obs)
            if obs
            else _snap_stats((latest_snap.get("ust_curve") or {}).get(tenor) or {})
        )
        ust_curve[tenor] = st
        if st.get("as_of"):
            as_of_dates.append(st["as_of"])

    ust_as_of = max(as_of_dates) if as_of_dates else None

    spread_defs = [
        ("2s10s_bps", "2Y", "10Y"),
        ("5s10s_bps", "5Y", "10Y"),
        ("2s30s_bps", "2Y", "30Y"),
    ]
    yield_spreads = {}
    for sp_key, s_t, l_t in spread_defs:
        s_obs = (ust_tenors_store.get(s_t) or {}).get("observations") or {}
        l_obs = (ust_tenors_store.get(l_t) or {}).get("observations") or {}
        if s_obs and l_obs:
            common = {d: (l_obs[d] - s_obs[d]) for d in l_obs.keys() & s_obs.keys()}
            yield_spreads[sp_key] = _compute_series_stats_from_obs(common, is_bps_diff=True, whole_bps=True)
        else:
            yield_spreads[sp_key] = _snap_stats(
                (latest_snap.get("yield_spreads") or {}).get(sp_key) or {},
                fallback_as_of=ust_as_of,
                whole_bps=True,
            )

    curve_movement = {}
    for field_key in ("chg_1d", "chg_1w", "chg_1m", "chg_3m", "chg_1y"):
        vals = [
            float(ust_curve[t][field_key]) * 100.0
            for t in tenor_order
            if isinstance((ust_curve.get(t) or {}).get(field_key), (int, float))
        ]
        curve_movement[field_key] = int(round(sum(vals) / len(vals))) if vals else None

    credit_oas = {}
    oas_as_of_dates = []
    credit_keys = [
        ("us_ig_oas", "BAMLC0A0CM", "US Corporate IG OAS", "us_ig", None),
        ("us_aaa_oas", "BAMLC0A1CAAA", "US IG AAA OAS", "us_ig", "rating"),
        ("us_aa_oas", "BAMLC0A2CAA", "US IG AA OAS", "us_ig", "rating"),
        ("us_a_oas", "BAMLC0A3CA", "US IG A OAS", "us_ig", "rating"),
        ("us_bbb_oas", "BAMLC0A4CBBB", "US IG BBB OAS", "us_ig", "rating"),
        ("us_hy_oas", "BAMLH0A0HYM2", "US High Yield OAS", "us_hy", None),
        ("us_bb_oas", "BAMLH0A1HYBB", "US HY BB OAS", "us_hy", "rating"),
        ("us_b_oas", "BAMLH0A2HYB", "US HY Single-B OAS", "us_hy", "rating"),
        ("us_ccc_oas", "BAMLH0A3HYC", "US HY CCC & Lower OAS", "us_hy", "rating"),
        ("euro_hy_oas", "BAMLHE00EHYIOAS", "Euro High Yield OAS", "global_em", None),
        ("em_corp_oas", "BAMLEMCBPIOAS", "EM Corporate Plus OAS", "global_em", None),
        ("em_hg_corp_oas", "BAMLEMIBHGCRPIOAS", "Investment Grade", "em_rating", "rating"),
        ("em_hy_corp_oas", "BAMLEMHBHYCRPIOAS", "High Yield", "em_rating", "rating"),
        ("euro_em_corp_oas", "BAMLEMEBCRPIEOAS", "Euro Area", "em_region", "region"),
        ("asia_em_corp_oas", "BAMLEMRACRPIASIAOAS", "Asia", "em_region", "region"),
        ("emea_em_corp_oas", "BAMLEMRECRPIEMEAOAS", "EMEA", "em_region", "region"),
        ("latam_em_corp_oas", "BAMLEMRLCRPILAOAS", "Latin America", "em_region", "region"),
    ]
    for key_name, sid, label, bucket_key, split_kind in credit_keys:
        obs = (fred_series_store.get(sid) or {}).get("observations") or {}
        st = (
            _compute_series_stats_from_obs(obs)
            if obs
            else _snap_stats((latest_snap.get("credit_oas") or {}).get(key_name) or {})
        )
        st["label"] = label
        st["bucket"] = bucket_key
        st["split"] = split_kind
        credit_oas[key_name] = st
        if st.get("as_of"):
            oas_as_of_dates.append(st["as_of"])

    obs_ig = (fred_series_store.get("BAMLC0A0CM") or {}).get("observations") or {}
    obs_hy = (fred_series_store.get("BAMLH0A0HYM2") or {}).get("observations") or {}
    if obs_ig and obs_hy:
        common_hy_ig = {d: (obs_hy[d] - obs_ig[d]) for d in obs_hy.keys() & obs_ig.keys()}
        hy_ig_st = _compute_series_stats_from_obs(common_hy_ig)
    else:
        hy_ig_st = _snap_stats((latest_snap.get("credit_oas") or {}).get("us_hy_ig_spread") or {})
    hy_ig_st["label"] = "US HY − IG Spread"
    hy_ig_st["bucket"] = "us_hy"
    hy_ig_st["split"] = "spread"
    credit_oas["us_hy_ig_spread"] = hy_ig_st

    funding_and_breakevens = {}
    for diag_key, sid, label in [
        ("sofr", "SOFR", "SOFR (Overnight Repo)"),
        ("breakeven_5y", "T5YIE", "5-Year Breakeven Inflation Rate"),
        ("breakeven_10y", "T10YIE", "10-Year Breakeven Inflation Rate"),
        ("real_10y", "DFII10", "10-Year TIPS Real Yield"),
    ]:
        obs = (fred_series_store.get(sid) or {}).get("observations") or {}
        st = _compute_series_stats_from_obs(obs)
        st["label"] = label
        funding_and_breakevens[diag_key] = st

    oas_as_of = max(oas_as_of_dates) if oas_as_of_dates else None
    return ust_curve, yield_spreads, curve_movement, credit_oas, funding_and_breakevens, ust_as_of, oas_as_of


str, dict] = {}
    for k, c_obj in latest_cds_raw.items():
        if isinstance(c_obj, dict):
            code = resolve_country_code(c_obj.get("code") or k, c_obj.get("country"))
            if code:
                latest_cds[code] = {**c_obj, "code": code}

    all_codes: list[str] = []
    for c in list(bis_by_code.keys()) + list(wgb_by_code.keys()) + list(latest_10y.keys()) + list(latest_cds.keys()):
        if c and c != "SA" and c not in all_codes:
            all_codes.append(c)

    merged_rows: list[dict] = []
    sovereign_curves: dict[str, list] = {}

    for code in all_codes:
        b_row = bis_by_code.get(code) or {}
        w_row = wgb_by_code.get(code) or {}
        y_row = latest_10y.get(code) or {}
        c_row = latest_cds.get(code) or {}

        country_name = CODE_TO_CANONICAL_COUNTRY.get(
            code,
            clean_txt(w_row.get("country") or y_row.get("country") or b_row.get("country") or code),
        )
        cb_name = clean_txt(b_row.get("central_bank"))
        raw_reg = clean_txt(
            w_row.get("region")
            or y_row.get("region")
            or c_row.get("region")
            or BIS_DEFAULT_REGION.get(code)
            or "Other"
        )
        region = raw_reg if raw_reg in SOV_REGION_ORDER else "Other"

        policy_val = b_row.get("current")
        p_1m = b_row.get("chg_1m_bps")
        p_3m = b_row.get("chg_3m_bps")
        p_6m = b_row.get("chg_6m_bps")
        p_1y = b_row.get("chg_1y_bps")

        if code == "US" and isinstance(ust_curve.get("10Y"), dict) and ust_curve["10Y"].get("close") is not None:
            u10 = ust_curve["10Y"]
            y10_val = u10.get("close")
            y_1m = round(float(u10["chg_1m"]) * 100.0, 1) if isinstance(u10.get("chg_1m"), (int, float)) else None
            y_6m = y_row.get("chg_6m_bps") if y_row.get("chg_6m_bps") is not None else w_row.get("y10_chg_6m_bp")
            y_1y = round(float(u10["chg_1y"]) * 100.0, 1) if isinstance(u10.get("chg_1y"), (int, float)) else None
            y_as_of = u10.get("as_of") or "--"
        else:
            y10_val = (
                y_row.get("current")
                if y_row.get("current") is not None
                else w_row.get("yield_10y_pct")
            )
            y_1m = (
                y_row.get("chg_1m_bps")
                if y_row.get("chg_1m_bps") is not None
                else (w_row.get("y10_chg_1m_bp") if w_row.get("y10_chg_1m_bp") is not None else w_row.get("chg_1m_bp"))
            )
            y_6m = (
                y_row.get("chg_6m_bps")
                if y_row.get("chg_6m_bps") is not None
                else (w_row.get("y10_chg_6m_bp") if w_row.get("y10_chg_6m_bp") is not None else w_row.get("chg_6m_bp"))
            )
            y_1y = (
                y_row.get("chg_1y_bps")
                if y_row.get("chg_1y_bps") is not None
                else (w_row.get("y10_chg_12m_bp") if w_row.get("y10_chg_12m_bp") is not None else w_row.get("chg_12m_bp"))
            )
            y_as_of = y_row.get("as_of") or w_row.get("as_of_wgb") or w_row.get("last_update_wgb") or "--"

        cds_val = c_row.get("cds_5y_bp") if c_row.get("cds_5y_bp") is not None else w_row.get("cds_5y_bp")
        cds_1m = (
            c_row.get("chg_1m")
            if c_row.get("chg_1m") is not None
            else (c_row.get("var_1m_pct") if c_row.get("var_1m_pct") is not None else w_row.get("cds_var_1m_pct"))
        )
        cds_6m = (
            c_row.get("chg_6m")
            if c_row.get("chg_6m") is not None
            else (c_row.get("var_6m_pct") if c_row.get("var_6m_pct") is not None else w_row.get("cds_var_6m_pct"))

b_row = bis_by_code.get(code) or {}
        w_row = wgb_by_code.get(code) or {}
        y_row = latest_10y.get(code) or {}
        c_row = latest_cds.get(code) or {}

        country_name = CODE_TO_CANONICAL_COUNTRY.get(
            code,
            clean_txt(w_row.get("country") or y_row.get("country") or b_row.get("country") or code),
        )
        cb_name = clean_txt(b_row.get("central_bank"))
        raw_reg = clean_txt(
            w_row.get("region")
            or y_row.get("region")
            or c_row.get("region")
            or BIS_DEFAULT_REGION.get(code)
            or "Other"
        )
        region = raw_reg if raw_reg in SOV_REGION_ORDER else "Other"

        policy_val = b_row.get("current")
        p_1m = b_row.get("chg_1m_bps")
        p_3m = b_row.get("chg_3m_bps")
        p_6m = b_row.get("chg_6m_bps")
        p_1y = b_row.get("chg_1y_bps")

        if code == "US" and isinstance(ust_curve.get("10Y"), dict) and ust_curve["10Y"].get("close") is not None:
            u10 = ust_curve["10Y"]
            y10_val = u10.get("close")
            y_1m = round(float(u10["chg_1m"]) * 100.0, 1) if isinstance(u10.get("chg_1m"), (int, float)) else None
            y_6m = y_row.get("chg_6m_bps") if y_row.get("chg_6m_bps") is not None else w_row.get("y10_chg_6m_bp")
            y_1y = round(float(u10["chg_1y"]) * 100.0, 1) if isinstance(u10.get("chg_1y"), (int, float)) else None
            y_as_of = u10.get("as_of") or "--"
        else:
            y10_val = (
                y_row.get("current")
                if y_row.get("current") is not None
                else w_row.get("yield_10y_pct")
            )
            y_1m = (
                y_row.get("chg_1m_bps")
                if y_row.get("chg_1m_bps") is not None
                else (w_row.get("y10_chg_1m_bp") if w_row.get("y10_chg_1m_bp") is not None else w_row.get("chg_1m_bp"))
            )
            y_6m = (
                y_row.get("chg_6m_bps")
                if y_row.get("chg_6m_bps") is not None
                else (w_row.get("y10_chg_6m_bp") if w_row.get("y10_chg_6m_bp") is not None else w_row.get("chg_6m_bp"))
            )
            y_1y = (
                y_row.get("chg_1y_bps")
                if y_row.get("chg_1y_bps") is not None
                else (w_row.get("y10_chg_12m_bp") if w_row.get("y10_chg_12m_bp") is not None else w_row.get("chg_12m_bp"))
            )
            y_as_of = y_row.get("as_of") or w_row.get("as_of_wgb") or w_row.get("last_update_wgb") or "--"

        cds_val = c_row.get("cds_5y_bp") if c_row.get("cds_5y_bp") is not None else w_row.get("cds_5y_bp")
        cds_1m = (
            c_row.get("chg_1m")
            if c_row.get("chg_1m") is not None
            else (c_row.get("var_1m_pct") if c_row.get("var_1m_pct") is not None else w_row.get("cds_var_1m_pct"))
        )
        cds_6m = (
            c_row.get("chg_6m")
            if c_row.get("chg_6m") is not None
            else (c_row.get("var_6m_pct") if c_row.get("var_6m_pct") is not None else w_row.get("cds_var_6m_pct"))
        )
        cds_pd = c_row.get("cds_pd_pct") if c_row.get("cds_pd_pct") is not None else w_row.get("cds_pd_pct")
        sp_rating = clean_txt(
            w_row.get("sp_rating")
            or c_row.get("sp_rating")
            or w_row.get("credit_rating")
            or c_row.get("credit_rating")
        ) or "--"

        merged_rows.append({
            "code": code,
            "country": country_name,
            "central_bank": cb_name,
            "region": region,
            "importance_rank": SOV_IMPORTANCE_RANK.get(code, 999),
            "rating": sp_rating,
            "policy_rate": policy_val,
            "policy_chg_1m_bps": p_1m,
            "policy_chg_3m_bps": p_3m,


def build_merged_rates_and_wgb_sections(
    wgb_store: dict,
    ust_curve: dict,
) -> tuple[list[dict], dict[str, dict], dict[str, dict], dict[str, list], dict]:
    wgb_root = (
        wgb_store.get("latest_fallback")
        if isinstance(wgb_store.get("latest_fallback"), dict)
        else wgb_store
    )
    bis_merged = wgb_store.get("bis_merged") if isinstance(wgb_store.get("bis_merged"), dict) else {}
    bis_snap_list = bis_merged.get("latest_snapshot") if isinstance(bis_merged.get("latest_snapshot"), list) else []
    euro_aliases = bis_merged.get("euro_area_member_policy") if isinstance(bis_merged.get("euro_area_member_policy"), dict) else {}

    bis_by_code: dict[str, dict] = {}
    xm_row_raw: dict = {}
    for r in bis_snap_list:
        if not isinstance(r, dict):
            continue
        raw_c = clean_txt(r.get("code")).upper()
        if raw_c == "XM":
            xm_row_raw = r
            continue
        code = resolve_country_code(raw_c, r.get("country"))
        if code:
            bis_by_code[code] = r

    for m_code in ("DE", "FR", "IT"):
        if isinstance(euro_aliases.get(m_code), dict):
            bis_by_code[m_code] = euro_aliases[m_code]
        elif xm_row_raw:
            bis_by_code[m_code] = {**xm_row_raw, "code": m_code, "country": CODE_TO_CANONICAL_COUNTRY[m_code]}

    wgb_countries = wgb_root.get("countries") if isinstance(wgb_root.get("countries"), dict) else {}
    latest_10y_raw = wgb_root.get("latest_10y") if isinstance(wgb_root.get("latest_10y"), dict) else {}
    latest_cds_raw = wgb_root.get("latest_cds") if isinstance(wgb_root.get("latest_cds"), dict) else {}

    wgb_by_code: dict[str, dict] = {}
    for k, c_obj in wgb_countries.items():
        if isinstance(c_obj, dict):
            code = resolve_country_code(c_obj.get("code"), c_obj.get("country") or k)
            if code:
                wgb_by_code[code] = c_obj

    latest_10y: dict[str, dict] = {}
    for k, y_obj in latest_10y_raw.items():
        if isinstance(y_obj, dict):
            code = resolve_country_code(y_obj.get("code") or k, y_obj.get("country"))
            if code:
                latest_10y[code] = {**y_obj, "code": code}

    latest_cds: dict[str, dict] = {}
    for k, c_obj in latest_cds_raw.items():
        if isinstance(c_obj, dict):
            code = resolve_country_code(c_obj.get("code") or k, c_obj.get("country"))
            if code:
                latest_cds[code] = {**c_obj, "code": code}

    all_codes: list[str] = []
    for c in list(bis_by_code.keys()) + list(wgb_by_code.keys()) + list(latest_10y.keys()) + list(latest_cds.keys()):
        if c and c not in ("SA", "XM") and c not in all_codes:
            all_codes.append(c)

    merged_rows: list[dict] = []
    sovereign_curves: dict[str, list] = {}

    for code in all_codes:
        b_row = bis_by_code.get(code) or {}
        w_row = wgb_by_code.get(code) or {}
        y_row = latest_10y.get(code) or {}
        c_row = latest_cds.get(code) or {}

        country_name = CODE_TO_CANONICAL_COUNTRY.get(
            code,
            clean_txt(w_row.get("country") or y_row.get("country") or b_row.get("country") or code),
        )
        cb_name = clean_txt(b_row.get("central_bank"))
        raw_reg = clean_txt(
            w_row.get("region")
            or y_row.get("region")
            or c_row.get("region")
            or BIS_DEFAULT_REGION.get(code)
            or "Other"
        )
        region = raw_reg if raw_reg in SOV_REGION_ORDER else "Other"

        policy_val = b_row.get("current")
        p_1m = b_row.get("chg_1m_bps")
        p_3m = b_row.get("chg_3m_bps")
        p_6m = b_row.get("chg_6m_bps")
        p_1y = b_row.get("chg_1y_bps")

        if code == "US" and isinstance(ust_curve.get("10Y"), dict) and ust_curve["10Y"].get("close") is not None:
            u10 = ust_curve["10Y"]
            y10_val = u10.get("close")
            y_1m = round(float(u10["chg_1m"]) * 100.0, 1) if isinstance(u10.get("chg_1m"), (int, float)) else None
            y_6m = y_row.get("chg_6m_bps") if y_row.get("chg_6m_bps") is not None else w_row.get("y10_chg_6m_bp")
            y_1y = round(float(u10["chg_1y"]) * 100.0, 1) if isinstance(u10.get("chg_1y"), (int, float)) else None
            y_as_of = u10.get("as_of") or "--"
        else:
            y10_val = (
                y_row.get("current")
                if y_row.get("current") is not None
                else w_row.get("yield_10y_pct")
            )
            y_1m = (
                y_row.get("chg_1m_bps")
                if y_row.get("chg_1m_bps") is not None
                else (w_row.get("y10_chg_1m_bp") if w_row.get("y10_chg_1m_bp") is not None else w_row.get("chg_1m_bp"))
            )
            y_6m = (
                y_row.get("chg_6m_bps")
                if y_row.get("chg_6m_bps") is not None
                else (w_row.get("y10_chg_6m_bp") if w_row.get("y10_chg_6m_bp") is not None else w_row.get("chg_6m_bp"))
            )
            y_1y = (
                y_row.get("chg_1y_bps")
                if y_row.get("chg_1y_bps") is not None
                else (w_row.get("y10_chg_12m_bp") if w_row.get("y10_chg_12m_bp") is not None else w_row.get("chg_12m_bp"))
            )
            y_as_of = y_row.get("as_of") or w_row.get("as_of_wgb") or w_row.get("last_update_wgb") or "--"

        cds_val = c_row.get("cds_5y_bp") if c_row.get("cds_5y_bp") is not None else w_row.get("cds_5y_bp")
        cds_1m = (
            c_row.get("chg_1m")
            if c_row.get("chg_1m") is not None
            else (c_row.get("var_1m_pct") if c_row.get("var_1m_pct") is not None else w_row.get("cds_var_1m_pct"))
        )
        cds_6m = (
            c_row.get("chg_6m")
            if c_row.get("chg_6m") is not None
            else (c_row.get("var_6m_pct") if c_row.get("var_6m_pct") is not None else w_row.get("cds_var_6m_pct"))
        )
        cds_pd = c_row.get("cds_pd_pct") if c_row.get("cds_pd_pct") is not None else w_row.get("cds_pd_pct")
        sp_rating = clean_txt(
            w_row.get("sp_rating")
            or c_row.get("sp_rating")
            or w_row.get("credit_rating")
            or c_row.get("credit_rating")
        ) or "--"

        merged_rows.append({
            "code": code,
            "country": country_name,
            "central_bank": cb_name,
            "region": region,
            "importance_rank": SOV_IMPORTANCE_RANK.get(code, 999),
            "rating": sp_rating,
            "policy_rate": policy_val,
            "policy_chg_1m_bps": p_1m,
            "policy_chg_3m_bps": p_3m,
            "policy_chg_6m_bps": p_6m,
            "policy_chg_1y_bps": p_1y,
            "yield_10y": y10_val,
            "y10_chg_1m_bps": y_1m,
            "y10_chg_3m_bps": None,
            "y10_chg_6m_bps": y_6m,
            "y10_chg_1y_bps": y_1y,
            "cds_5y_bp": cds_val,
            "cds_chg_1m": cds_1m,
            "cds_chg_6m": cds_6m,
            "cds_pd_pct": cds_pd,
            "as_of": y_as_of,
        })

        if isinstance(w_row.get("curve"), list) and w_row.get("curve"):
            sovereign_curves[country_name] = w_row["curve"]

    merged_rows.sort(key=lambda r: (
        SOV_REGION_ORDER.index(r["region"]) if r["region"] in SOV_REGION_ORDER else len(SOV_REGION_ORDER),
        int(r.get("importance_rank") or 999),
        r.get("country") or "",
    ))

    return merged_rows, latest_10y, latest_cds, sovereign_curves, bis_merged
            
def build_yfinance_sections(yf_store: dict) -> tuple[dict, dict]:
    snap = yf_store.get("latest_snapshot") or {}
    meta_as_of = yf_store.get("common_as_of") or ((yf_store.get("meta") or {}).get("common_as_of")) or {}
    sections: dict[str, object] = {}
    common_as_of: dict[str, str | None] = {}

    for cat in ("equities", "commodities", "fx"):
        rows = snap.get(cat) if isinstance(snap.get(cat), list) else []
        cleaned_rows = []
        row_dates = []
        for r in rows:
            if not isinstance(r, dict):
                continue
            d_as = r.get("as_of")
            if d_as:
                row_dates.append(str(d_as))
            cleaned_rows.append({
                "symbol": clean_txt(r.get("symbol")),
                "name": clean_txt(r.get("name")),
                "detail": clean_txt(r.get("detail")),
                "current": r.get("current"),
                "as_of": d_as or meta_as_of.get(cat),
                "pct_1d": r.get("pct_1d"),
                "pct_1w": r.get("pct_1w"),
                "pct_1m": r.get("pct_1m"),
                "pct_3m": r.get("pct_3m"),
                "pct_1y": r.get("pct_1y"),
            })
        sections[cat] = cleaned_rows
        common_as_of[cat] = meta_as_of.get(cat) or (max(row_dates) if row_dates else None)

    sections["ratios"] = snap.get("ratios") if isinstance(snap.get("ratios"), dict) else {}
    return sections, common_as_of


def main() -> None:
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    ist_str = now_utc.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST")
    prev_data = load_json_dict(OUT_DATA_FILE, {})

    news_store = load_json_dict(NEWS_HISTORY_FILE, {"items": [], "takeaways": [], "meta": {}})
    bq_store = load_json_dict(BIQUOTE_HISTORY_FILE, {"groups": {}, "events": [], "meta": {}})
    fed_store = load_json_dict(FED_HISTORY_FILE, {"ust_par": {"tenors": {}}, "fred": {"series": {}}, "latest_snapshot": {}, "meta": {}})
    wgb_store = load_json_dict(WGB_HISTORY_FILE, {"latest_fallback": {"countries": {}, "by_region": {}, "latest_10y": {}, "latest_cds": {}}, "bis_merged": {}, "meta": {}})
    yf_store = load_json_dict(YFINANCE_HISTORY_FILE, {"tickers": {}, "latest_snapshot": {}, "common_as_of": {}, "meta": {}})

    wgb_root = (
        wgb_store.get("latest_fallback")
        if isinstance(wgb_store.get("latest_fallback"), dict)
        else wgb_store
    )

    news_feed = build_news_section(news_store, now_utc)
    mcx_news = extract_mcx_from_news(news_feed)
    calendar_groups = build_calendar_section(bq_store, now_utc)
    ust_curve, yield_spreads, curve_movement, credit_oas, funding_and_breakevens, ust_as_of, oas_as_of = build_fed_sections(fed_store)
    sovereign_rates, sovereign_10y, sovereign_cds, sovereign_curves, bis_merged = build_merged_rates_and_wgb_sections(
        wgb_store, ust_curve
    )
    yf_sections, yf_common_as_of = build_yfinance_sections(yf_store)

    takeaways = (
        news_store.get("takeaways")
        if isinstance(news_store.get("takeaways"), list) and news_store.get("takeaways")
        else (prev_data.get("takeaways") if isinstance(prev_data.get("takeaways"), list) else [])
    )
    takeaways_updated_utc = news_store.get("takeaways_updated_utc") or prev_data.get("takeaways_updated_utc") or ""

    bis_common_as_of = (bis_merged.get("common_as_of") or (wgb_store.get("meta") or {}).get("common_as_of"))
    rates_as_of = (wgb_store.get("meta") or {}).get("last_updated_ist") or bis_common_as_of

    payload = {
        "generated_at_utc": now_utc.isoformat(),
        "generated_at_ist": ist_str,
        "takeaways_updated_utc": takeaways_updated_utc,
        "as_of": {
            "bis": bis_common_as_of,
            "wgb_rates": rates_as_of,
            "ust_par": ust_as_of,
            "credit_oas": oas_as_of,
            "equities": yf_common_as_of.get("equities"),
            "commodities": yf_common_as_of.get("commodities"),
            "fx": yf_common_as_of.get("fx"),
        },
        "news": news_feed,
        "takeaways": takeaways,
        "mcx_news": mcx_news,
        "calendar_groups": calendar_groups,
        "sovereign_rates": sovereign_rates,
        "sovereign_10y": sovereign_10y,
        "sovereign_cds": sovereign_cds,
        "sovereign_curves": sovereign_curves,
        "bis_merged": bis_merged,
        "wgb_history": wgb_store,
        "ust_curve": ust_curve,
        "yield_spreads": yield_spreads,
        "curve_movement": curve_movement,
        "credit_oas": credit_oas,
        "funding_and_breakevens": funding_and_breakevens,
        "equities": yf_sections.get("equities") or [],
        "commodities": yf_sections.get("commodities") or [],
        "fx": yf_sections.get("fx") or [],
        "ratios": yf_sections.get("ratios") or {},
        "diagnostics": {
            "news": (news_store.get("meta") or {}).get("diagnostics") or {},
            "biquote": (bq_store.get("meta") or {}).get("diagnostics") or {},
            "fed": (fed_store.get("meta") or {}).get("diagnostics") or {},
            "wgb_rates": (wgb_store.get("meta") or {}).get("diagnostics") or {},
            "yfinance": (yf_store.get("meta") or {}).get("diagnostics") or {},
            "elapsed_sec": round(time.monotonic() - START_TS, 1),
        },
    }

    save_json_dict(OUT_DATA_FILE, payload)
    print(
        f"Assembled {OUT_DATA_FILE}: news={len(news_feed)}, sov_rates={len(sovereign_rates)}, "
        f"wgb_countries={len(wgb_root.get('countries') or {})}, "
        f"cal={sum(len(v) for v in calendar_groups.values())}, "
        f"eq={len(payload['equities'])}, comm={len(payload['commodities'])}, fx={len(payload['fx'])}"
    )


if __name__ == "__main__":
    main()
