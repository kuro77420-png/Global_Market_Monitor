import datetime
import html
import json
import os
import re
import time
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
START_TS = time.monotonic()

NEWS_HISTORY_FILE = "news_history"
BIQUOTE_HISTORY_FILE = "biquote_history"
FED_HISTORY_FILE = "fed_history"
YFINANCE_HISTORY_FILE = "yfinance_history"
WGB_HISTORY_FILE = "wgb_history"
OUT_DATA_FILE = "data.json"

REGION_GROUPS = ["North America", "Europe", "GCC", "APAC"]
NEWS_REGIONS = ["N.AM", "MENA", "EURO", "APAC", "L.AM", "OTH"]
NEWS_TOPICS = ["MACRO", "FICC", "RATC", "EQTY", "OTLK", "OTH"]

TAKEAWAY_REFRESH_HOURS_UTC = {3, 14}
TAKEAWAY_MIN_AGE_HOURS = 8.0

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
SPEECH_SUMMIT_RE = re.compile(
    r"\b(speech|speeches|speaks|remarks|summit|forum|symposium|conference|testimony|address)\b",
    re.I,
)
UST_NEWS_RE = re.compile(
    r"\b(treasury|treasuries|ust|10-year|2-year|30-year|yield curve|curve steepen\w*|curve flatten\w*|fomc|fed)\b",
    re.I,
)
SOV_NEWS_RE = re.compile(
    r"\b(central bank|rbi|ecb|boe|boj|snb|boc|rba|rate cut|rate hike|policy rate|sovereign|10y|yield|spread|cds|gilt|bund|jgb|g-sec|saudi|uae|qatar|gcc)\b",
    re.I,
)


def clean_txt(val: object) -> str:
    if val is None:
        return ""
    txt = html.unescape(str(val))
    txt = re.sub(r"<[^>]+>", " ", txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt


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


def build_news_section(news_store: dict, now_utc: datetime.datetime) -> tuple[list[dict], list[dict]]:
    cutoff_30d = int((now_utc - datetime.timedelta(days=30)).timestamp())
    cutoff_3d = int((now_utc - datetime.timedelta(days=3)).timestamp())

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
            "id": clean_txt(it.get("id")) or f"{ts}-{hash(title)}",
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
    feed_items = cleaned[:180]
    recent_3d = [x for x in cleaned if int(x.get("ts_epoch") or 0) >= cutoff_3d]
    sov_notes = [
        {
            "title": x["title"],
            "summary": x["summary"],
            "source": x["source"],
            "published_ist": x["published_ist"],
            "region": x["region"],
            "link": x["link"],
        }
        for x in recent_3d
        if SOV_NEWS_RE.search(f"{x['title']} {x['summary']}")
    ][:25]

    return feed_items, sov_notes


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


def should_refresh_takeaways(prev_data: dict, now_utc: datetime.datetime) -> bool:
    prev_tk = prev_data.get("takeaways")
    if not isinstance(prev_tk, list) or not prev_tk:
        return True
    last_tk_utc = prev_data.get("takeaways_updated_utc")
    if not last_tk_utc:
        return True
    try:
        prev_dt = datetime.datetime.fromisoformat(str(last_tk_utc))
        if prev_dt.tzinfo is None:
            prev_dt = prev_dt.replace(tzinfo=datetime.timezone.utc)
        age_hours = (now_utc - prev_dt).total_seconds() / 3600.0
        if age_hours >= 13.0:
            return True
        if now_utc.hour in TAKEAWAY_REFRESH_HOURS_UTC and age_hours >= TAKEAWAY_MIN_AGE_HOURS:
            return True
    except Exception:
        return True
    return False


def build_takeaways(
    prev_data: dict,
    ust_curve: dict,
    yield_spreads: dict,
    credit_oas: dict,
    yf_sections: dict,
    news_items: list[dict],
    now_utc: datetime.datetime,
) -> tuple[list[dict], str]:
    if not should_refresh_takeaways(prev_data, now_utc):
        return prev_data.get("takeaways") or [], str(prev_data.get("takeaways_updated_utc") or now_utc.isoformat())

    cutoff_3d_ts = int((now_utc - datetime.timedelta(days=3)).timestamp())
    news_3d = [n for n in news_items if int(n.get("ts_epoch") or 0) >= cutoff_3d_ts] or news_items[:25]

    def pick_links(kws: list[str], topics: list[str]) -> list[dict]:
        out_links = []
        seen = set()
        for n in news_3d:
            hay = f"{n.get('title', '')} {n.get('summary', '')}".lower()
            if any(re.search(rf"\b{re.escape(k)}\b", hay) for k in kws):
                lk = n.get("link") or ""
                if lk and lk not in seen:
                    seen.add(lk)
                    out_links.append({"source": n.get("source", "News"), "link": lk})
                    if len(out_links) >= 3:
                        return out_links
        for n in news_3d:
            if (n.get("topic") or "").upper() in topics:
                lk = n.get("link") or ""
                if lk and lk not in seen:
                    seen.add(lk)
                    out_links.append({"source": n.get("source", "News"), "link": lk})
                    if len(out_links) >= 3:
                        break
        return out_links

    takeaways = []
    y10 = (ust_curve.get("10Y") or {}).get("close")
    y2 = (ust_curve.get("2Y") or {}).get("close")
    s210 = (yield_spreads.get("2s10s_bps") or {}).get("close")
    if isinstance(y10, (int, float)) and isinstance(y2, (int, float)):
        s_txt = f"{s210:+.1f} bps" if isinstance(s210, (int, float)) else "--"
        takeaways.append({
            "theme": "Rates & Curve",
            "text": f"10Y Treasury par yield is {y10:.2f}% vs 2Y at {y2:.2f}% (2s10s spread: {s_txt}).",
            "links": pick_links(["treasury", "yield", "curve", "bond"], ["FICC"]),
        })

    takeaways.append({
        "theme": "US Rate Expectations",
        "text": "Rate expectations remain anchored to incoming labor/inflation prints, Treasury auctions, and central bank guidance.",
        "links": pick_links(["fed", "fomc", "powell", "rate hike", "rate cut"], ["FICC", "MACRO"]),
    })

    hy_c = (credit_oas.get("us_hy_oas") or {}).get("close")
    ig_c = (credit_oas.get("us_ig_oas") or {}).get("close")
    if isinstance(hy_c, (int, float)) and isinstance(ig_c, (int, float)):
        takeaways.append({
            "theme": "Credit",
            "text": f"US HY OAS stands at {round(hy_c * 100)} bps vs US IG OAS at {round(ig_c * 100)} bps.",
            "links": pick_links(["credit", "rating", "sukuk", "spread", "default", "bank"], ["RATC", "FICC"]),
        })

    commods = {r["symbol"]: r for r in (yf_sections.get("commodities") or [])}
    if "BZ=F" in commods and commods["BZ=F"].get("current") is not None:
        brent = commods["BZ=F"]
        gold = commods.get("GC=F") or {}
        g_txt = f"; Gold at ${gold['current']:,.2f} (1D {gold.get('pct_1d', 0):+.2f}%)" if gold.get("current") is not None else ""
        takeaways.append({
            "theme": "Commodities",
            "text": f"Brent crude is at ${brent['current']:.2f} (1D {brent.get('pct_1d', 0):+.2f}%){g_txt}.",
            "links": pick_links(["oil", "brent", "opec", "gold", "silver", "copper"], ["FICC"]),
        })

    eqs = {r["symbol"]: r for r in (yf_sections.get("equities") or [])}
    if "^GSPC" in eqs and eqs["^GSPC"].get("current") is not None:
        spx = eqs["^GSPC"]
        nifty = eqs.get("^NSEI") or {}
        n_txt = f"; Nifty 50 at {nifty['current']:,.2f} (1D {nifty.get('pct_1d', 0):+.2f}%)" if nifty.get("current") is not None else ""
        takeaways.append({
            "theme": "Equities",
            "text": f"S&P 500 is at {spx['current']:,.2f} (1D {spx.get('pct_1d', 0):+.2f}%){n_txt}.",
            "links": pick_links(["stocks", "equities", "s&p", "nasdaq", "nifty", "sensex", "kospi"], ["EQTY"]),
        })

    fxs = {r["symbol"]: r for r in (yf_sections.get("fx") or [])}
    if "DX-Y.NYB" in fxs and fxs["DX-Y.NYB"].get("current") is not None:
        dxy = fxs["DX-Y.NYB"]
        inr = fxs.get("USDINR=X") or {}
        i_txt = f"; USD/INR at {inr['current']:.2f} (1D {inr.get('pct_1d', 0):+.2f}%)" if inr.get("current") is not None else ""
        takeaways.append({
            "theme": "FX",
            "text": f"DXY is at {dxy['current']:.2f} (1D {dxy.get('pct_1d', 0):+.2f}%){i_txt}.",
            "links": pick_links(["dollar", "dxy", "rupee", "yen", "euro", "fx", "currency"], ["FICC"]),
        })

    return takeaways, now_utc.isoformat()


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
            if cc in {"SA", "AE", "QA", "KW", "OM", "BH"}:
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


def _compute_series_stats_from_obs(obs_map: dict, is_bps_diff: bool = False) -> dict:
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

    def delta(ref: float | None) -> float | None:
        if ref is None:
            return None
        if is_bps_diff:
            return round((latest_val - ref) * 100.0, 1)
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


def build_fed_sections(fed_store: dict) -> tuple[dict, dict, dict, dict, str | None, str | None]:
    ust_tenors_store = (fed_store.get("ust_par") or {}).get("tenors") or {}
    fred_series_store = (fed_store.get("fred") or {}).get("series") or {}
    latest_snap = fed_store.get("latest_snapshot") or {}

    ust_curve = {}
    tenor_order = ["1M", "2M", "3M", "6M", "1Y", "2Y", "3Y", "5Y", "7Y", "10Y", "20Y", "30Y"]
    as_of_dates = []

    for tenor in tenor_order:
        obs = (ust_tenors_store.get(tenor) or {}).get("observations") or {}
        if obs:
            st = _compute_series_stats_from_obs(obs)
        else:
            snap_t = (latest_snap.get("ust_curve") or {}).get(tenor) or {}
            st = {
                "close": snap_t.get("latest") if snap_t.get("latest") is not None else snap_t.get("close"),
                "as_of": snap_t.get("as_of"),
                "chg_1d": snap_t.get("chg_1d"),
                "chg_1w": snap_t.get("chg_1w"),
                "chg_1m": snap_t.get("chg_1m"),
                "chg_3m": snap_t.get("chg_3m"),
                "chg_1y": snap_t.get("chg_1y"),
            }
        ust_curve[tenor] = st
        if st.get("as_of"):
            as_of_dates.append(st["as_of"])

    ust_as_of = max(as_of_dates) if as_of_dates else None

    spread_defs = [
        ("2s5s_bps", "2Y", "5Y"),
        ("2s10s_bps", "2Y", "10Y"),
        ("5s10s_bps", "5Y", "10Y"),
        ("2s30s_bps", "2Y", "30Y"),
        ("5s30s_bps", "5Y", "30Y"),
    ]
    yield_spreads = {}
    for sp_key, s_t, l_t in spread_defs:
        s_obs = (ust_tenors_store.get(s_t) or {}).get("observations") or {}
        l_obs = (ust_tenors_store.get(l_t) or {}).get("observations") or {}
        if s_obs and l_obs:
            common = {d: (l_obs[d] - s_obs[d]) for d in l_obs.keys() & s_obs.keys()}
            yield_spreads[sp_key] = _compute_series_stats_from_obs(common, is_bps_diff=True)
        else:
            snap_sp = (latest_snap.get("yield_spreads") or {}).get(sp_key) or {}
            yield_spreads[sp_key] = {
                "close": snap_sp.get("latest") if snap_sp.get("latest") is not None else snap_sp.get("close"),
                "as_of": snap_sp.get("as_of") or ust_as_of,
                "chg_1d": snap_sp.get("chg_1d"),
                "chg_1w": snap_sp.get("chg_1w"),
                "chg_1m": snap_sp.get("chg_1m"),
                "chg_3m": snap_sp.get("chg_3m"),
                "chg_1y": snap_sp.get("chg_1y"),
            }

    curve_movement = {}
    for field_key in ("chg_1d", "chg_1w", "chg_1m", "chg_3m", "chg_1y"):
        vals = [
            float(ust_curve[t][field_key]) * 100.0
            for t in tenor_order
            if isinstance((ust_curve.get(t) or {}).get(field_key), (int, float))
        ]
        curve_movement[field_key] = round(sum(vals) / len(vals), 1) if vals else None

    credit_oas = {}
    oas_as_of_dates = []
    credit_keys = [
        ("us_ig_oas", "BAMLC0A0CM", "US Corporate IG OAS"),
        ("us_aaa_oas", "BAMLC0A1CAAA", "US IG AAA OAS"),
        ("us_aa_oas", "BAMLC0A2CAA", "US IG AA OAS"),
        ("us_a_oas", "BAMLC0A3CA", "US IG A OAS"),
        ("us_bbb_oas", "BAMLC0A4CBBB", "US IG BBB OAS"),
        ("us_hy_oas", "BAMLH0A0HYM2", "US High Yield OAS"),
        ("us_bb_oas", "BAMLH0A1HYBB", "US HY BB OAS"),
        ("us_b_oas", "BAMLH0A2HYB", "US HY Single-B OAS"),
        ("us_ccc_oas", "BAMLH0A3HYC", "US HY CCC & Lower OAS"),
        ("euro_hy_oas", "BAMLHE00EHYIOAS", "Euro High Yield OAS"),
        ("euro_em_corp_oas", "BAMLEMEBCRPIEOAS", "Euro EM Corporate Plus OAS"),
        ("em_corp_oas", "BAMLEMCBPIOAS", "EM Corporate Plus OAS"),
    ]
    for key_name, sid, label in credit_keys:
        obs = (fred_series_store.get(sid) or {}).get("observations") or {}
        if obs:
            st = _compute_series_stats_from_obs(obs)
        else:
            snap_c = (latest_snap.get("credit_oas") or {}).get(key_name) or {}
            st = {
                "close": snap_c.get("latest") if snap_c.get("latest") is not None else snap_c.get("close"),
                "as_of": snap_c.get("as_of"),
                "chg_1d": snap_c.get("chg_1d"),
                "chg_1w": snap_c.get("chg_1w"),
                "chg_1m": snap_c.get("chg_1m"),
                "chg_3m": snap_c.get("chg_3m"),
                "chg_1y": snap_c.get("chg_1y"),
            }
        st["label"] = label
        credit_oas[key_name] = st
        if st.get("as_of"):
            oas_as_of_dates.append(st["as_of"])

    obs_ig = (fred_series_store.get("BAMLC0A0CM") or {}).get("observations") or {}
    obs_hy = (fred_series_store.get("BAMLH0A0HYM2") or {}).get("observations") or {}
    if obs_ig and obs_hy:
        common_hy_ig = {d: (obs_hy[d] - obs_ig[d]) for d in obs_hy.keys() & obs_ig.keys()}
        hy_ig_st = _compute_series_stats_from_obs(common_hy_ig)
    else:
        snap_h = (latest_snap.get("credit_oas") or {}).get("us_hy_ig_spread") or {}
        hy_ig_st = {
            "close": snap_h.get("latest") if snap_h.get("latest") is not None else snap_h.get("close"),
            "as_of": snap_h.get("as_of"),
            "chg_1d": snap_h.get("chg_1d"),
            "chg_1w": snap_h.get("chg_1w"),
            "chg_1m": snap_h.get("chg_1m"),
            "chg_3m": snap_h.get("chg_3m"),
            "chg_1y": snap_h.get("chg_1y"),
        }
    hy_ig_st["label"] = "US HY − IG Spread"
    credit_oas["us_hy_ig_spread"] = hy_ig_st

    oas_as_of = max(oas_as_of_dates) if oas_as_of_dates else None
    return ust_curve, yield_spreads, curve_movement, credit_oas, ust_as_of, oas_as_of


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


def build_sovereign_section(wgb_history: dict, sov_news: list[dict]) -> tuple[list[dict], str | None]:
    countries = wgb_history.get("latest_countries") if isinstance(wgb_history, dict) else []
    if not isinstance(countries, list) or not countries:
        snaps = (wgb_history.get("snapshots") or {}) if isinstance(wgb_history, dict) else {}
        if snaps:
            latest_day = sorted(snaps.keys())[-1]
            c_map = (snaps.get(latest_day) or {}).get("countries") or {}
            countries = list(c_map.values()) if isinstance(c_map, dict) else []
        else:
            countries = []

    meta = wgb_history.get("meta") if isinstance(wgb_history, dict) else {}
    as_of_candidates = []
    meta_upd = clean_txt((meta or {}).get("spreads_last_update_wgb"))
    if meta_upd not in ("", "--"):
        as_of_candidates.append(meta_upd)

    out_rows: list[dict] = []
    for c in countries:
        if not isinstance(c, dict):
            continue
        name = clean_txt(c.get("country"))
        if not name:
            continue
        c_as_of = clean_txt(c.get("as_of_wgb")) or "--"
        if c_as_of != "--":
            as_of_candidates.append(c_as_of)

        low_name = name.lower()
        matching_news = [
            n for n in sov_news
            if low_name in f"{n.get('title', '')} {n.get('summary', '')}".lower()
        ][:2]

        out_rows.append({
            "country": name,
            "slug": clean_txt(c.get("slug")),
            "as_of_wgb": c_as_of,
            "policy_rate": clean_txt(c.get("policy_rate_str")) or "--",
            "policy_rate_pct": c.get("policy_rate_pct"),
            "chg_prev_meeting": clean_txt(c.get("policy_variation_str")) or "--",
            "policy_period": clean_txt(c.get("policy_period_label")) or "--",
            "yield_10y": clean_txt(c.get("yield_10y_str")) or "--",
            "yield_10y_pct": c.get("yield_10y_pct"),
            "synthetic_10y": bool(c.get("synthetic_10y", False)),
            "cds_5y": clean_txt(c.get("cds_5y_str")) or "--",
            "cds_5y_bp": c.get("cds_5y_bp"),
            "credit_rating": clean_txt(c.get("credit_rating")) or "--",
            "curve_tenors": c.get("curve_tenors") if isinstance(c.get("curve_tenors"), list) else [],
            "recent_news": matching_news,
        })

    common_wgb_as_of = as_of_candidates[0] if as_of_candidates else None
    return out_rows, common_wgb_as_of


def main() -> None:
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    ist_str = now_utc.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST")
    prev_data = load_json_dict(OUT_DATA_FILE, {})

    news_store = load_json_dict(NEWS_HISTORY_FILE, {"items": [], "meta": {}})
    bq_store = load_json_dict(BIQUOTE_HISTORY_FILE, {"groups": {}, "events": [], "meta": {}})
    fed_store = load_json_dict(FED_HISTORY_FILE, {"ust_par": {"tenors": {}}, "fred": {"series": {}}, "latest_snapshot": {}, "meta": {}})
    yf_store = load_json_dict(YFINANCE_HISTORY_FILE, {"tickers": {}, "latest_snapshot": {}, "common_as_of": {}, "meta": {}})
    wgb_history = load_json_dict(WGB_HISTORY_FILE, {"snapshots": {}, "latest_countries": [], "meta": {}})

    news_feed, sov_news = build_news_section(news_store, now_utc)
    mcx_news = extract_mcx_from_news(news_feed)
    calendar_groups = build_calendar_section(bq_store, now_utc)
    ust_curve, yield_spreads, curve_movement, credit_oas, ust_as_of, oas_as_of = build_fed_sections(fed_store)
    yf_sections, yf_common_as_of = build_yfinance_sections(yf_store)
    sovereigns, wgb_as_of = build_sovereign_section(wgb_history, sov_news)
    takeaways, takeaways_ts = build_takeaways(
        prev_data, ust_curve, yield_spreads, credit_oas, yf_sections, news_feed, now_utc
    )

    payload = {
        "generated_at_utc": now_utc.isoformat(),
        "generated_at_ist": ist_str,
        "takeaways_updated_utc": takeaways_ts,
        "as_of": {
            "ust_par": ust_as_of,
            "credit_oas": oas_as_of,
            "equities": yf_common_as_of.get("equities"),
            "commodities": yf_common_as_of.get("commodities"),
            "fx": yf_common_as_of.get("fx"),
            "sovereign_wgb": wgb_as_of,
        },
        "news": news_feed,
        "takeaways": takeaways,
        "mcx_news": mcx_news,
        "sovereign_news_2_3d": sov_news,
        "calendar_groups": calendar_groups,
        "ust_curve": ust_curve,
        "yield_spreads": yield_spreads,
        "curve_movement": curve_movement,
        "credit_oas": credit_oas,
        "sovereigns": sovereigns,
        "equities": yf_sections.get("equities") or [],
        "commodities": yf_sections.get("commodities") or [],
        "fx": yf_sections.get("fx") or [],
        "ratios": yf_sections.get("ratios") or {},
        "diagnostics": {
            "news": (news_store.get("meta") or {}).get("diagnostics") or {},
            "biquote": (bq_store.get("meta") or {}).get("diagnostics") or {},
            "fed": (fed_store.get("meta") or {}).get("diagnostics") or {},
            "yfinance": (yf_store.get("meta") or {}).get("diagnostics") or {},
            "wgb": ((wgb_history.get("meta") or {}).get("diagnostics")) or {},
            "elapsed_sec": round(time.monotonic() - START_TS, 1),
        },
    }

    save_json_dict(OUT_DATA_FILE, payload)
    print(
        f"Assembled {OUT_DATA_FILE}: news={len(news_feed)}, "
        f"cal={sum(len(v) for v in calendar_groups.values())}, "
        f"sov={len(sovereigns)}, eq={len(payload['equities'])}, "
        f"comm={len(payload['commodities'])}, fx={len(payload['fx'])}"
    )


if __name__ == "__main__":
    main()
