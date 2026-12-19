import datetime
import html
import json
import math
import os
import re
import time
from zoneinfo import ZoneInfo

# ============================================================================
# 1.0 COMMON AREA
# ============================================================================

# 1.1 File Paths, Retention & Constants
IST = ZoneInfo("Asia/Kolkata")
START_TS = time.monotonic()

NEWS_HISTORY_FILE = "news_history.json"
BIQUOTE_HISTORY_FILE = "biquote_history.json"
FED_HISTORY_FILE = "fed_history.json"
WGB_HISTORY_FILE = "wgb_history.json"
YFINANCE_HISTORY_FILE = "yfinance_history.json"
OUT_DATA_FILE = "data.json"

WINDOW_RETENTION_DAYS = 45
NO_POLICY_GAP_CODES = {"FR", "IT", "ES"}

CAL_REGION_GROUPS = ["NTAM", "EURO", "MENA", "APAC", "LTAM", "OTH"]
NEWS_REGIONS = ["NTAM", "LTAM", "MENA", "EURO", "APAC", "OTH"]
SOV_REGION_ORDER = ["North America", "Europe", "MENA", "APAC", "Latin America", "Other"]
SHORT_TENORS = ["1M", "3M", "6M", "1Y"]
CURVE_TENORS = ["1M", "3M", "6M", "1Y", "3Y", "5Y", "7Y", "10Y", "20Y"]
NEWS_TOPICS = ["ALL", "MACRO", "RATE", "BOND", "CRCY", "CMDY", "CRED", "EQTY", "OTLK", "OTH"]
LEGACY_TOPIC_MAP = {
    "RATC": "CRED",
    "CREDIT": "CRED",
    "FICC": "RATE",
    "RATES": "RATE",
    "FX": "CRCY",
    "CMD": "CMDY",
    "COMMODITIES": "CMDY",
    "EQUITY": "EQTY",
    "EQUITIES": "EQTY",
    "OUTLOOK": "OTLK",
    "OTHER": "OTH",
}
MENA_COUNTRY_CODES = {"SA", "AE", "QA", "KW", "OM", "BH", "EG", "TR"}

SOV_IMPORTANCE_RANK = {
    "US": 1,
    "CA": 2,
    "EA": 3,
    "EU": 3,
    "DE": 4,
    "FR": 5,
    "IT": 6,
    "ES": 7,
    "GB": 8,
    "CH": 9,
    "SE": 10,
    "NO": 11,
    "AU": 12,
    "NZ": 13,
    "KR": 14,
    "JP": 15,
    "CN": 16,
    "IN": 17,
    "MX": 18,
    "BR": 19,
    "SA": 20,
    "AE": 21,
    "QA": 22,
    "KW": 23,
    "OM": 24,
    "BH": 25,
    "TR": 26,
    "EG": 27,
}

CODE_TO_CANONICAL_COUNTRY = {
    "US": "United States",
    "CA": "Canada",
    "EA": "Euro Area",
    "EU": "Euro Area",
    "DE": "Germany",
    "FR": "France",
    "IT": "Italy",
    "ES": "Spain",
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
    "TR": "Turkey",
    "EG": "Egypt",
}

NAME_TO_CODE = {
    "united states": "US",
    "usa": "US",
    "canada": "CA",
    "euro area": "EA",
    "eurozone": "EA",
    "eu": "EA",
    "ecb": "EA",
    "germany": "DE",
    "france": "FR",
    "italy": "IT",
    "spain": "ES",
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
    "turkey": "TR",
    "türkiye": "TR",
    "turkiye": "TR",
    "egypt": "EG",
}

BIS_DEFAULT_REGION = {
    "US": "North America",
    "CA": "North America",
    "EA": "Europe",
    "EU": "Europe",
    "DE": "Europe",
    "FR": "Europe",
    "IT": "Europe",
    "ES": "Europe",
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
    "TR": "MENA",
    "EG": "MENA",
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
ECB_ARROW_RE = re.compile(r"\bECB\s*(?:→|->|=>)\s*[A-Z]{2}\b", re.I)


# 1.2 Text, JSON & Normalization Helpers
def clean_txt(val: object) -> str:
    if val is None:
        return ""
    txt = html.unescape(str(val))
    txt = re.sub(r"<[^>]+>", " ", txt)
    return re.sub(r"\s+", " ", txt).strip()


def _clean_cb_name(raw_cb: object) -> str:
    s = clean_txt(raw_cb)
    if not s or s == "--":
        return ""
    if ECB_ARROW_RE.search(s) or "→" in s or "->" in s or "=>" in s:
        return ""
    return re.sub(r"\s*\(XM\)", "", s, flags=re.I).strip()


def _non_zero_or_none(val: object) -> float | int | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
    except (ValueError, TypeError):
        return None
    if not math.isfinite(f) or abs(f) < 1e-9:
        return None
    if isinstance(val, int):
        return val
    return round(f, 2) if abs(f - round(f, 2)) < 1e-7 else round(f, 4)


def _gap_bps_or_none(code: str, tenor: str, raw_gap: object, yield_pct: object, policy_rate: object) -> int | None:
    if code in NO_POLICY_GAP_CODES or tenor not in SHORT_TENORS:
        return None
    if raw_gap is not None and not isinstance(raw_gap, bool):
        try:
            g = float(raw_gap)
            if math.isfinite(g):
                return int(round(g))
        except (ValueError, TypeError):
            pass
    if (
        isinstance(yield_pct, (int, float))
        and not isinstance(yield_pct, bool)
        and isinstance(policy_rate, (int, float))
        and not isinstance(policy_rate, bool)
    ):
        return int(round((float(yield_pct) - float(policy_rate)) * 100.0))
    return None


def resolve_country_code(raw_code: object, raw_name: object = "") -> str:
    c = clean_txt(raw_code).upper()
    n = clean_txt(raw_name).lower()
    if c == "SA" or n == "saudi arabia":
        return ""
    if c == "XM" and n == "germany":
        return "DE"
    if c in ("EU", "XM", "EURO", "ECB", "EA"):
        return "EU"
    if c == "UK":
        return "GB"
    if c in CODE_TO_CANONICAL_COUNTRY:
        return c
    if n in NAME_TO_CODE:
        return NAME_TO_CODE[n]
    return c or clean_txt(raw_name).upper()


def classify_sov_region(country_code: str, raw_region: object = "") -> str:
    cc = resolve_country_code(country_code)
    if cc in MENA_COUNTRY_CODES:
        return "MENA"
    if cc in {"US", "CA"}:
        return "North America"
    if cc in {"IN", "JP", "AU", "NZ", "CN", "KR", "SG", "HK", "TW", "TH", "MY", "ID", "PH"}:
        return "APAC"
    if cc in {"BR", "MX", "CL", "CO", "AR", "PE"}:
        return "Latin America"
    if cc in {"EA", "DE", "FR", "IT", "ES", "GB", "CH", "SE", "NO"}:
        return "Europe"
    reg = clean_txt(raw_region)
    if reg in ("GCC", "MENA"):
        return "MENA"
    if reg in ("LATAM", "LTAM", "Latin America"):
        return "Latin America"
    if reg in ("EURO", "Europe"):
        return "Europe"
    if reg in ("NTAM", "North America"):
        return "North America"
    if reg in ("APAC",):
        return "APAC"
    return "Other"


def normalize_region_code(val: object, country_code: str = "") -> str:
    cc = resolve_country_code(country_code)
    if cc in MENA_COUNTRY_CODES:
        return "MENA"
    if cc in {"US", "CA"}:
        return "NTAM"
    if cc in {"EA", "DE", "FR", "IT", "ES", "GB", "CH", "SE", "NO"}:
        return "EURO"
    if cc in {"IN", "JP", "AU", "NZ", "CN", "KR"}:
        return "APAC"
    if cc in {"BR", "MX"}:
        return "LTAM"
    reg = clean_txt(val).upper()
    if reg in NEWS_REGIONS:
        return reg
    return "OTH"


def normalize_topic_code(val: object, title: str = "", summary: str = "") -> str:
    top = clean_txt(val).upper()
    mapped = top if top in NEWS_TOPICS else LEGACY_TOPIC_MAP.get(top, "OTH")
    if mapped == "CRED" and not is_strict_rating_story(title, summary):
        return "FICC"
    return mapped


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


# ============================================================================
# 2.0 MARKETS
# ============================================================================

# 2.1 FED, UST Curve, Spreads & Credit OAS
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
    return (
        ust_curve,
        yield_spreads,
        curve_movement,
        credit_oas,
        funding_and_breakevens,
        ust_as_of,
        oas_as_of,
    )


# 2.2 Yahoo Finance Assets & Ratios
def build_yfinance_sections(yf_store: dict) -> tuple[dict, dict]:
    snap = yf_store.get("latest_snapshot") or {}
    meta_as_of = yf_store.get("common_as_of") or ((yf_store.get("meta") or {}).get("common_as_of")) or {}
    sections: dict[str, object] = {}
    common_as_of: dict[str, str | None] = {}

    for cat in ("equities", "commodities", "fx"):
        rows = snap.get(cat) if isinstance(snap.get(cat), list) else []
        cat_header_date = meta_as_of.get(cat)
        row_dates = [str(r.get("as_of")) for r in rows if isinstance(r, dict) and r.get("as_of")]
        if not cat_header_date and row_dates:
            cat_header_date = max(row_dates)

        cleaned_rows = []
        for r in rows:
            if not isinstance(r, dict):
                continue
            d_as = str(r.get("as_of") or cat_header_date or "") or None
            date_mismatch = bool(cat_header_date and d_as and d_as != str(cat_header_date))
            cleaned_rows.append({
                "symbol": clean_txt(r.get("symbol")),
                "name": clean_txt(r.get("name")),
                "detail": clean_txt(r.get("detail")),
                "current": r.get("current"),
                "as_of": d_as,
                "header_date": cat_header_date,
                "date_mismatch": date_mismatch,
                "pct_1d": r.get("pct_1d"),
                "pct_1w": r.get("pct_1w"),
                "pct_1m": r.get("pct_1m"),
                "pct_3m": r.get("pct_3m"),
                "pct_1y": r.get("pct_1y"),
            })
        sections[cat] = cleaned_rows
        common_as_of[cat] = cat_header_date

    ratios = snap.get("ratios") if isinstance(snap.get("ratios"), dict) else {}
    sections["ratios"] = ratios
    return sections, common_as_of


# ============================================================================
# 3.0 RATES
# ============================================================================

# 3.1 Sovereign Rates, BIS Policy & WGB Curves
def build_merged_rates_and_wgb_sections(
    wgb_store: dict,
    ust_curve: dict,
    header_date_hint: str | None = None,
) -> tuple[list[dict], dict[str, list]]:
    wgb_root = (
        wgb_store.get("latest_fallback")
        if isinstance(wgb_store.get("latest_fallback"), dict)
        else wgb_store
    )
    bis_merged = wgb_store.get("bis_merged") if isinstance(wgb_store.get("bis_merged"), dict) else {}
    bis_snap_list = bis_merged.get("latest_snapshot") if isinstance(bis_merged.get("latest_snapshot"), list) else []
    euro_aliases = bis_merged.get("euro_area_member_policy") if isinstance(bis_merged.get("euro_area_member_policy"), dict) else {}
    policy_gaps_src = wgb_root.get("policy_gaps") if isinstance(wgb_root.get("policy_gaps"), dict) else {}

    bis_by_code: dict[str, dict] = {}
    xm_row_raw: dict = {}
    for r in bis_snap_list:
        if not isinstance(r, dict):
            continue
        raw_c = clean_txt(r.get("code")).upper()
        if raw_c in ("XM", "EA", "EU"):
            xm_row_raw = r
            continue
        code = resolve_country_code(raw_c, r.get("country"))
        if code:
            bis_by_code[code] = r

    for m_code in ("DE", "FR", "IT", "ES"):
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
                c_1m = _non_zero_or_none(c_obj.get("chg_1m") if c_obj.get("chg_1m") is not None else c_obj.get("var_1m_pct"))
                c_6m = _non_zero_or_none(c_obj.get("chg_6m") if c_obj.get("chg_6m") is not None else c_obj.get("var_6m_pct"))
                latest_cds[code] = {
                    **c_obj,
                    "code": code,
                    "chg_1m": c_1m,
                    "chg_6m": c_6m,
                }

    all_codes: list[str] = []
    for c in list(bis_by_code.keys()) + list(wgb_by_code.keys()) + list(latest_10y.keys()) + list(latest_cds.keys()):
        if c and c not in ("SA", "XM", "EA", "EU") and c not in all_codes:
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
        g_row = policy_gaps_src.get(country_name) if isinstance(policy_gaps_src.get(country_name), dict) else {}
        cb_name = _clean_cb_name(b_row.get("central_bank") or g_row.get("central_bank"))

        raw_reg = (
            w_row.get("region")
            or y_row.get("region")
            or c_row.get("region")
            or BIS_DEFAULT_REGION.get(code)
            or "Other"
        )
        region_grp = classify_sov_region(code, raw_reg)
        region = region_grp if region_grp in SOV_REGION_ORDER else "Other"

        policy_val = b_row.get("current") if b_row.get("current") is not None else g_row.get("policy_rate_pct")
        policy_period = clean_txt(b_row.get("period") or b_row.get("wgb_period")) or "--"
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
            y10_val = y_row.get("current") if y_row.get("current") is not None else w_row.get("yield_10y_pct")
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
        raw_cds_1m = (
            c_row.get("chg_1m")
            if c_row.get("chg_1m") is not None
            else (c_row.get("var_1m_pct") if c_row.get("var_1m_pct") is not None else w_row.get("cds_var_1m_pct"))
        )
        raw_cds_6m = (
            c_row.get("chg_6m")
            if c_row.get("chg_6m") is not None
            else (c_row.get("var_6m_pct") if c_row.get("var_6m_pct") is not None else w_row.get("cds_var_6m_pct"))
        )
        cds_1m = _non_zero_or_none(raw_cds_1m)
        cds_6m = _non_zero_or_none(raw_cds_6m)
        cds_pd = c_row.get("cds_pd_pct") if c_row.get("cds_pd_pct") is not None else w_row.get("cds_pd_pct")
        sp_rating = clean_txt(
            w_row.get("sp_rating")
            or c_row.get("sp_rating")
            or w_row.get("credit_rating")
            or c_row.get("credit_rating")
        ) or "--"

        raw_curve = w_row.get("curve") if isinstance(w_row.get("curve"), list) else []
        by_t = {
            str(pt.get("tenor") or "").upper(): pt
            for pt in raw_curve
            if isinstance(pt, dict) and str(pt.get("tenor") or "").upper() in CURVE_TENORS
        }

        short_yields: dict[str, float | None] = {}
        for t_lbl in SHORT_TENORS:
            y_key = f"yield_{t_lbl.lower()}_pct"
            val = w_row.get(y_key)
            if val is None and g_row.get(y_key) is not None:
                val = g_row.get(y_key)
            if val is None and t_lbl in by_t and by_t[t_lbl].get("yield_pct") is not None:
                val = by_t[t_lbl]["yield_pct"]
            if val is None and code == "US" and isinstance(ust_curve.get(t_lbl), dict) and ust_curve[t_lbl].get("close") is not None:
                val = ust_curve[t_lbl]["close"]
            short_yields[t_lbl] = float(val) if isinstance(val, (int, float)) and not isinstance(val, bool) else None

        gap_1m = _gap_bps_or_none(
            code, "1M",
            w_row.get("policy_gap_1m_bps") if w_row.get("policy_gap_1m_bps") is not None else g_row.get("policy_gap_1m_bps"),
            short_yields["1M"], policy_val,
        )
        gap_3m = _gap_bps_or_none(
            code, "3M",
            w_row.get("policy_gap_3m_bps") if w_row.get("policy_gap_3m_bps") is not None else g_row.get("policy_gap_3m_bps"),
            short_yields["3M"], policy_val,
        )
        gap_6m = _gap_bps_or_none(
            code, "6M",
            w_row.get("policy_gap_6m_bps") if w_row.get("policy_gap_6m_bps") is not None else g_row.get("policy_gap_6m_bps"),
            short_yields["6M"], policy_val,
        )
        gap_1y = _gap_bps_or_none(
            code, "1Y",
            w_row.get("policy_gap_1y_bps") if w_row.get("policy_gap_1y_bps") is not None else g_row.get("policy_gap_1y_bps"),
            short_yields["1Y"], policy_val,
        )

        ordered_curve = [by_t[t] for t in CURVE_TENORS if t in by_t]
        ticker_as_of = str(y_as_of or "--")
        date_mismatch = bool(
            header_date_hint
            and ticker_as_of
            and ticker_as_of != "--"
            and ticker_as_of != str(header_date_hint)
        )

        merged_rows.append({
            "code": code,
            "country": country_name,
            "central_bank": cb_name,
            "region": region,
            "importance_rank": SOV_IMPORTANCE_RANK.get(code, 999),
            "rating": sp_rating,
            "policy_rate": policy_val,
            "policy_period": policy_period,
            "policy_chg_1m_bps": p_1m,
            "policy_chg_3m_bps": p_3m,
            "policy_chg_6m_bps": p_6m,
            "policy_chg_1y_bps": p_1y,
            "yield_1m_pct": short_yields["1M"],
            "yield_3m_pct": short_yields["3M"],
            "yield_6m_pct": short_yields["6M"],
            "yield_1y_pct": short_yields["1Y"],
            "yield_10y": y10_val,
            "y10_chg_1m_bps": y_1m,
            "y10_chg_3m_bps": None,
            "y10_chg_6m_bps": y_6m,
            "y10_chg_1y_bps": y_1y,
            "policy_gap_1m_bps": gap_1m,
            "policy_gap_3m_bps": gap_3m,
            "policy_gap_6m_bps": gap_6m,
            "policy_gap_1y_bps": gap_1y,
            "available_tenors": [pt.get("tenor") for pt in ordered_curve if pt.get("tenor")],
            "cds_5y_bp": cds_val,
            "cds_chg_1m": cds_1m,
            "cds_chg_6m": cds_6m,
            "cds_pd_pct": cds_pd,
            "as_of": ticker_as_of,
            "header_date": header_date_hint,
            "date_mismatch": date_mismatch,
        })

        if ordered_curve:
            sovereign_curves[country_name] = ordered_curve

    merged_rows.sort(key=lambda r: (
        SOV_REGION_ORDER.index(r["region"]) if r["region"] in SOV_REGION_ORDER else len(SOV_REGION_ORDER),
        int(r.get("importance_rank") or 999),
        r.get("country") or "",
    ))

    return merged_rows, sovereign_curves


# ============================================================================
# 4.0 CALENDAR
# ============================================================================

# 4.1 Calendar Builder, Tier Backfill & Sorting
def build_calendar_section(bq_store: dict, now_utc: datetime.datetime) -> dict[str, list[dict]]:
    grouped: dict[str, list[dict]] = {g: [] for g in CAL_REGION_GROUPS}
    grp_src = bq_store.get("groups") if isinstance(bq_store.get("groups"), dict) else {}
    raw_events = [ev for g in grp_src.values() for ev in (g or []) if isinstance(ev, dict)]
    if not raw_events and isinstance(bq_store.get("events"), list):
        raw_events = [ev for ev in bq_store["events"] if isinstance(ev, dict)]

    now_epoch = int(now_utc.timestamp())
    seen: set[str] = set()

    for ev in raw_events:
        indicator = clean_txt(ev.get("indicator") or ev.get("name"))
        if not indicator:
            continue
        ts = int(ev.get("ts_epoch") or 0)
        is_future = (ts > now_epoch) if ts > 0 else bool(ev.get("is_future"))
        if SPEECH_SUMMIT_RE.search(indicator) and not is_future:
            continue

        raw_c = clean_txt(ev.get("country")).upper()
        cc = "SA" if raw_c == "SA" else (resolve_country_code(raw_c) or raw_c)
        reg = normalize_region_code(ev.get("region_group"), country_code=cc)
        if reg not in grouped:
            reg = "OTH"

        raw_tier = ev.get("tier")
        tier = int(raw_tier) if raw_tier in (1, 2, "1", "2") else (1 if cc == "US" else 2)

        eid = clean_txt(ev.get("event_id")) or f"{reg}|{ts}|{indicator}"
        if eid in seen:
            continue
        seen.add(eid)

        grouped[reg].append({
            "event_id": eid,
            "tier": tier,
            "ts_epoch": ts,
            "date_ist": clean_txt(ev.get("date_ist")) or "--",
            "is_future": is_future,
            "country": cc or "--",
            "currency": clean_txt(ev.get("currency")) or "--",
            "region_group": reg,
            "indicator": indicator,
            "type": clean_txt(ev.get("type")) or "Others",
            "actual": "--" if is_future else (clean_txt(ev.get("actual")) or "--"),
            "forecast": clean_txt(ev.get("forecast")) or "--",
            "prior": clean_txt(ev.get("prior")) or "--",
            "unit": clean_txt(ev.get("unit")),
            "multiplier": clean_txt(ev.get("multiplier")),
        })

    for g in CAL_REGION_GROUPS:
        grouped[g].sort(key=lambda r: (
            CAL_REGION_GROUPS.index(str(r.get("region_group") or "OTH"))
            if str(r.get("region_group") or "OTH") in CAL_REGION_GROUPS
            else len(CAL_REGION_GROUPS),
            SOV_IMPORTANCE_RANK.get(str(r.get("country") or "").upper(), 999),
            int(r.get("ts_epoch") or 0),
            str(r.get("indicator") or ""),
        ))

    return grouped


# ============================================================================
# 5.0 NEWS
# ============================================================================

# 5.1 News Feed, Rating Filter & Policy Expectations
def is_strict_rating_story(title: str, summary: str) -> bool:
    if ANALYST_NOISE_RE.search(title or ""):
        return False
    combined = f"{title or ''} {summary or ''}"
    return bool(ALLOWED_RATING_AGENCY_RE.search(combined) and RATING_ACTION_WORDS_RE.search(combined))


def _policy_map_from_store(news_store: dict) -> dict[str, str]:
    tk = news_store.get("takeaways")
    pol = tk.get("policy") if isinstance(tk, dict) else {}
    if not isinstance(pol, dict):
        return {}
    out: dict[str, str] = {}
    for k, v in pol.items():
        code = resolve_country_code(k)
        if isinstance(v, dict) and clean_txt(v.get("text")):
            out[code] = clean_txt(v.get("text"))
        elif isinstance(v, str) and clean_txt(v):
            out[code] = clean_txt(v)
    return out


def _policy_sources_from_store(news_store: dict) -> dict[str, list[dict]]:
    tk = news_store.get("takeaways")
    pol = tk.get("policy") if isinstance(tk, dict) else {}
    out: dict[str, list[dict]] = {}
    if isinstance(pol, dict):
        for k, v in pol.items():
            code = resolve_country_code(k)
            if isinstance(v, dict) and isinstance(v.get("sources"), list):
                out[code] = [
                    {
                        "title": clean_txt(x.get("title")),
                        "source": clean_txt(x.get("source")),
                        "link": clean_txt(x.get("link")),
                        "when": clean_txt(x.get("when")),
                    }
                    for x in v["sources"]
                    if isinstance(x, dict) and clean_txt(x.get("link"))
                ]
    return out


def _policy_meta_from_store(news_store: dict) -> dict[str, dict]:
    tk = news_store.get("takeaways")
    pol = tk.get("policy") if isinstance(tk, dict) else {}
    out: dict[str, dict] = {}
    if isinstance(pol, dict):
        for k, v in pol.items():
            code = resolve_country_code(k)
            if isinstance(v, dict) and clean_txt(v.get("text")):
                out[code] = {
                    "stance": clean_txt(v.get("stance")).lower(),
                    "mode": clean_txt(v.get("mode")) or "policy",
                }
    return out


def build_news_section(news_store: dict, now_utc: datetime.datetime) -> tuple[list[dict], dict[str, object]]:
    cutoff_ts = int((now_utc - datetime.timedelta(days=WINDOW_RETENTION_DAYS)).timestamp())
    raw_items = [it for it in (news_store.get("items") or []) if isinstance(it, dict)]
    policy_texts = _policy_map_from_store(news_store)
    policy_srcs = _policy_sources_from_store(news_store)
    policy_meta = _policy_meta_from_store(news_store)

    cleaned: list[dict] = []
    country_bucket: dict[str, object] = {}

    for it in raw_items:
        ts = int(it.get("ts_epoch") or 0)
        if ts and ts < cutoff_ts:
            continue
        title = clean_txt(it.get("title"))
        if not title:
            continue
        summ = clean_txt(it.get("summary"))
        if it.get("origin") == "calendar" or not summ:
            continue
        raw_cc = clean_txt(it.get("country")).upper()
        cc = "GLOBAL" if raw_cc in ("GLOBAL", "OTHER", "") else (resolve_country_code(raw_cc) or raw_cc)
        reg = normalize_region_code(it.get("region"), country_code=cc)
        top = normalize_topic_code(it.get("topic"), title, summ)
        tags = [clean_txt(t) for t in (it.get("tags") or []) if clean_txt(t)]
        imp = int(it.get("importance") or 2)

        rel_out = [
            {"source": clean_txt(r.get("source")), "link": clean_txt(r.get("link"))}
            for r in (it.get("related_sources") or [])
            if isinstance(r, dict) and clean_txt(r.get("source"))
        ]

        cleaned.append({
            "id": clean_txt(it.get("id")) or f"{ts}-{abs(hash(title))}",
            "region": reg,
            "topic": top,
            "country": cc,
            "bank": _clean_cb_name(it.get("bank")) or None,
            "commodity": it.get("commodity"),
            "title": title,
            "summary": summ,
            "tags": tags,
            "source": clean_txt(it.get("source")) or "News",
            "published_ist": clean_txt(it.get("published_ist")) or "--",
            "ts_epoch": ts,
            "link": clean_txt(it.get("link")),
            "importance": imp,
            "related_sources": rel_out[:5],
        })

        if cc not in ("GLOBAL", "OTHER", ""):
            entry = country_bucket.setdefault(
                cc,
                {
                    "country": cc,
                    "region": reg,
                    "item_count": 0,
                    "latest_headline": title,
                    "latest_summary": summ,
                    "policy_summary": "",
                    "latest_ts_epoch": ts,
                    "stance": "",
                },
            )
            if isinstance(entry, dict):
                entry["item_count"] = int(entry.get("item_count") or 0) + 1
                if ts >= int(entry.get("latest_ts_epoch") or 0):
                    entry["latest_ts_epoch"] = ts
                    entry["latest_headline"] = title
                    entry["latest_summary"] = summ

    for cc in policy_texts:
        if cc not in country_bucket and cc not in ("GLOBAL", "OTHER", ""):
            country_bucket[cc] = {
                "country": cc,
                "region": normalize_region_code(None, country_code=cc),
                "item_count": 0,
                "latest_headline": "",
                "latest_summary": "",
                "policy_summary": "",
                "latest_ts_epoch": 0,
                "stance": "",
            }

    for cc, entry in country_bucket.items():
        if not isinstance(entry, dict):
            continue
        entry["policy_summary"] = policy_texts.get(cc, "")
        pm = policy_meta.get(cc)
        entry["stance"] = (pm["stance"] if pm and pm["mode"] != "spread" else "")
        entry["policy_sources"] = policy_srcs.get(cc, [])

    pol_missing = (news_store.get("takeaways") or {}).get("policy_missing")
    if isinstance(pol_missing, list):
        country_bucket["_missing_countries"] = [clean_txt(x) for x in pol_missing if clean_txt(x)]

    cleaned.sort(key=lambda x: -int(x.get("ts_epoch") or 0))
    return cleaned[:180], country_bucket


# ============================================================================
# 6.0 ORCHESTRATOR
# ============================================================================

# 6.1 Payload Assembly & Output
def main() -> None:
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    ist_str = now_utc.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST")
    prev_data = load_json_dict(OUT_DATA_FILE, {})

    news_store = load_json_dict(NEWS_HISTORY_FILE, {"items": [], "takeaways": {}, "meta": {}})
    bq_store = load_json_dict(BIQUOTE_HISTORY_FILE, {"groups": {}, "meta": {}})
    fed_store = load_json_dict(FED_HISTORY_FILE, {"ust_par": {"tenors": {}}, "fred": {"series": {}}, "latest_snapshot": {}, "meta": {}})
    wgb_store = load_json_dict(WGB_HISTORY_FILE, {"latest_fallback": {"countries": {}, "by_region": {}, "latest_10y": {}, "latest_cds": {}}, "bis_merged": {}, "meta": {}})
    yf_store = load_json_dict(YFINANCE_HISTORY_FILE, {"tickers": {}, "latest_snapshot": {}, "common_as_of": {}, "meta": {}})

    wgb_root = (
        wgb_store.get("latest_fallback")
        if isinstance(wgb_store.get("latest_fallback"), dict)
        else wgb_store
    )

    bis_merged_pre = wgb_store.get("bis_merged") if isinstance(wgb_store.get("bis_merged"), dict) else {}
    bis_common_as_of = bis_merged_pre.get("common_as_of") or (wgb_store.get("meta") or {}).get("common_as_of")
    rates_as_of = (wgb_store.get("meta") or {}).get("last_updated_ist") or bis_common_as_of

    news_feed, country_expectations = build_news_section(news_store, now_utc)
    calendar_groups = build_calendar_section(bq_store, now_utc)
    (
        ust_curve,
        yield_spreads,
        curve_movement,
        credit_oas,
        funding_and_breakevens,
        ust_as_of,
        oas_as_of,
    ) = build_fed_sections(fed_store)
    sovereign_rates, sovereign_curves = build_merged_rates_and_wgb_sections(
        wgb_store, ust_curve, header_date_hint=rates_as_of
    )
    yf_sections, yf_common_as_of = build_yfinance_sections(yf_store)

    takeaways = news_store.get("takeaways") if news_store.get("takeaways") else (prev_data.get("takeaways") or {})

    payload = {
        "generated_at_utc": now_utc.isoformat(),
        "generated_at_ist": ist_str,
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
        "country_policy_expectations": country_expectations,
        "calendar_groups": calendar_groups,
        "sovereign_rates": sovereign_rates,
        "sovereign_curves": sovereign_curves,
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
