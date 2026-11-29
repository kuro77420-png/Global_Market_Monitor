from concurrent.futures import ThreadPoolExecutor, as_completed
import datetime
from email.utils import parsedate_to_datetime
import html
import json
import os
import re
import time
from urllib.parse import quote_plus
from zoneinfo import ZoneInfo

import feedparser
import requests
import yfinance as yf

IST = ZoneInfo("Asia/Kolkata")
CAL_COUNTRIES = "US,SA,AE,QA,KW,BH,OM,IN"
GCC_CODES = {"SA", "AE", "QA", "KW", "BH", "OM"}
MAX_ITEMS_PER_BUCKET = 25
MAX_SAME_EVENT = 2
HISTORY_DAYS = 400
FRED_BUDGET_SEC = 18
MAX_SCRIPT_SECONDS = 75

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
        "us_ig_oas": ("BAMLC0A0CM", "US Corporate IG OAS"),
        "us_hy_oas": ("BAMLH0A0HYM2", "US High Yield OAS"),
        "euro_hy_oas": ("BAMLHE00EHYIOAS", "Euro High Yield OAS"),
        "euro_em_corp_oas": ("BAMLEMEBCRPIEOAS", "Euro EM Corporate Plus OAS"),
        "em_corp_oas": ("BAMLEMCBPIOAS", "EM Corporate Plus OAS"),
    },
    "macro_series": {
        "us_cpi": ("CPIAUCSL", "US CPI"),
        "us_core_cpi": ("CPILFESL", "US Core CPI"),
        "us_pce": ("PCEPI", "US PCE"),
        "us_core_pce": ("PCEPILFE", "US Core PCE"),
        "us_unemp": ("UNRATE", "US Unemployment Rate"),
        "us_claims": ("ICSA", "US Initial Jobless Claims"),
        "us_gdp": ("A191RL1Q225SBEA", "US Real GDP Growth"),
    },
}

YF_TICKERS = {
    "equities": [
        ("^GSPC", "S&P 500", "US"),
        ("^NDX", "Nasdaq 100", "US"),
        ("^DJI", "Dow Jones Industrial Average", "US"),
        ("^RUT", "Russell 2000", "US"),
        ("^BVSP", "Bovespa", "Americas"),
        ("^FTSE", "FTSE 100", "UK"),
        ("^GDAXI", "DAX", "Germany"),
        ("^FCHI", "CAC 40", "France"),
        ("^STOXX50E", "EURO STOXX 50", "Eurozone"),
        ("^N225", "Nikkei 225", "Japan"),
        ("000001.SS", "Shanghai Composite", "China"),
        ("^HSI", "Hang Seng", "Hong Kong"),
        ("^STI", "Straits Times", "Singapore"),
        ("^AXJO", "S&P/ASX 200", "Australia"),
        ("^NSEI", "Nifty 50", "India"),
        ("^BSESN", "S&P BSE Sensex", "India"),
    ],
    "commodities": [
        ("BZ=F", "Brent Crude", "USD / bbl"),
        ("CL=F", "WTI Crude", "USD / bbl"),
        ("GC=F", "Gold Spot", "USD / oz"),
        ("SI=F", "Silver", "USD / oz"),
        ("HG=F", "Copper", "USD / lb"),
    ],
    "fx": [
        ("DX-Y.NYB", "DXY", ""),
        ("EURUSD=X", "EUR/USD", ""),
        ("GBPUSD=X", "GBP/USD", ""),
        ("USDJPY=X", "USD/JPY", ""),
        ("USDCHF=X", "USD/CHF", ""),
        ("USDCAD=X", "USD/CAD", ""),
        ("AUDUSD=X", "AUD/USD", ""),
        ("USDSEK=X", "USD/SEK", ""),
        ("USDNOK=X", "USD/NOK", ""),
        ("USDCNY=X", "USD/CNY", ""),
        ("USDINR=X", "USD/INR", ""),
    ],
}

NEWS_QUERIES = [
    ("US", '(US OR Fed OR FOMC OR Treasury) (bonds OR yields OR bank OR FDIC OR rating OR CPI OR PCE OR GDP OR stocks OR gold)'),
    ("GCC", '(Saudi OR UAE OR Qatar OR Kuwait OR Oman OR Bahrain OR GCC) (oil OR Brent OR OPEC OR sukuk OR bond OR rating OR bank OR sovereign)'),
    ("GCC_MACRO", '(GCC OR Saudi OR UAE OR Qatar OR Kuwait OR Oman OR Bahrain) (PMI OR GDP OR inflation OR CPI OR budget OR fiscal OR "non-oil")'),
    ("INDIA", '(India OR RBI OR Rupee OR Nifty OR Sensex OR MCX) (repo OR G-Sec OR CPI OR GDP OR inflation OR gold OR silver OR bank)'),
    ("EUROPE", '(ECB OR BoE OR Eurozone OR UK OR Germany OR France OR Italy) (Bund OR OAT OR BTP OR gilt OR rate OR inflation OR rating OR DAX OR FTSE)'),
    ("OTHER", '(BoJ OR PBOC OR RBA OR China OR Japan) (rate OR yield OR bond OR yuan OR yen OR oil OR gold OR rating)'),
    ("Credit", '("credit spread" OR OAS OR CDS OR downgrade OR upgrade OR "sovereign rating" OR sukuk OR default OR restructuring OR "bank failure")'),
    ("Rates", '(FOMC OR RBI OR MPC OR ECB OR BoE OR BoJ) ("rate cut" OR "rate hike" OR "policy rate" OR "repo rate" OR "yield curve" OR Treasury)'),
]

PREFERRED_SOURCES = (
    "reuters", "bloomberg", "cnbc", "financial times", "wall street journal",
    "wsj", "marketwatch", "yahoo finance", "investing.com", "barron's",
    "mint", "livemint", "economic times", "business standard", "moneycontrol",
    "financial express", "zawya", "arab news", "gulf news", "khaleej times",
    "the national", "al arabiya", "nikkei asia", "scmp", "ap news", "associated press"
)

CONFLICT_RE = re.compile(
    r"\b(?:war|ceasefire|truce|peace talks|airstrike|airstrikes|missile|drone strike|invasion|offensive|incursion|"
    r"escalation|de-escalation|military|troops|retaliation|strait of hormuz|hormuz|red sea|suez|bab el-mandeb|"
    r"maritime security|tanker|shipping lane|rerouting|pipeline attack|refinery strike|middle east|iran|israel|"
    r"gaza|lebanon|hezbollah|houthis|yemen|ukraine|russia|taiwan|south china sea|korean peninsula|sanctions|"
    r"sanctioned|embargo|asset freeze|secondary sanctions|geopolitical|geopolitical risk)\b",
    re.I,
)

POLITICS_RE = re.compile(
    r"\b(?:tariff|tariffs|retaliatory tariff|import duty|customs duty|trade war|trade deal|trade agreement|"
    r"trade deficit|export control|export ban|import restriction|quota|wto|supply chain|onshoring|friend-shoring|"
    r"budget|union budget|fiscal deficit|fiscal policy|debt ceiling|public debt|tax|windfall tax|subsidy|"
    r"spending bill|appropriations|government shutdown|election|elections|midterms|vote|coalition|prime minister|"
    r"president|chancellor|parliament|cabinet|minister|referendum|regulation|regulatory|antitrust|sec|sebi|"
    r"fca|esma|capital rules|basel|basel iii|compliance|policy shift|legislation|executive order|bill)\b",
    re.I,
)

CREDIT_RE = re.compile(
    r"\b(?:credit rating|sovereign rating|rating action|rating review|rating watch|creditwatch|outlook revised|"
    r"negative outlook|positive outlook|downgrade|downgraded|upgrade|upgraded|affirmed|on review|moody'?s|fitch|"
    r"s&p|standard & poor'?s|dbrs|tassnief|credit spread|spread widening|spread tightening|oas|option-adjusted spread|"
    r"cds|credit default swap|bond yield|sovereign yield|g-sec yield|bund yield|oat yield|btp yield|gilt yield|"
    r"sukuk|eurobond|senior debt|subordinated|tier 2|at1|additional tier 1|issuance|bond sale|private credit|"
    r"leveraged loan|high yield|investment grade|crossover|bank failure|failed bank|shut down|seized|receivership|"
    r"fdic|occ|bank run|deposit outflow|liquidity crunch|capital ratio|cet1|npa|non-performing|bad loan|provision|"
    r"default|missed payment|restructuring|distressed|haircut|refinancing|maturity wall|insolvency|chapter 11)\b",
    re.I,
)

RATES_RE = re.compile(
    r"\b(?:federal reserve|fed|fomc|rbi|reserve bank of india|mpc|monetary policy committee|ecb|european central bank|"
    r"boe|bank of england|boj|bank of japan|snb|swiss national bank|boc|bank of canada|rba|reserve bank of australia|"
    r"riksbank|norges bank|pboc|cbu|sama|policy rate|repo rate|reverse repo|cash rate|bank rate|fed funds|"
    r"benchmark rate|interest rate|rate cut|rate hike|rate hold|pause|pivot|hawkish|dovish|forward guidance|"
    r"dot plot|quantitative tightening|qt|quantitative easing|qe|liquidity|yield curve|curve inversion|steepening|"
    r"flattening|2s10s|3m10y|real yield|tips|swap rate|ois)\b",
    re.I,
)

MACRO_RE = re.compile(
    r"\b(?:cpi|consumer price|core cpi|pce|core pce|wpi|wholesale price|ppi|producer price|inflation|disinflation|"
    r"deflation|stagflation|yoy|mom|price pressure|food inflation|core inflation|gdp|gross domestic product|"
    r"economic growth|growth forecast|recession|contraction|pmi|manufacturing pmi|services pmi|non-oil pmi|"
    r"industrial production|iip|retail sales|consumer spending|capex|fixed investment|trade balance|current account|"
    r"balance of payments|remittances|nonfarm payrolls|payrolls|unemployment rate|jobless rate|initial jobless claims|"
    r"continuing claims|job openings|jolts|wage growth|average hourly earnings|labor market|consumer confidence|ism)\b",
    re.I,
)

OUTLOOK_RE = re.compile(
    r"\b(?:economic outlook|credit outlook|rate outlook|bond outlook|bank outlook|market outlook|sector outlook|"
    r"global outlook|outlook|economic forecast|rate forecast|forecast|forecasts|projection|projections|estimate|"
    r"estimates|target|year-end|2027 outlook|q1 2027|medium-term|long-term|strategist|strategists|chief economist|"
    r"research note|house view|base case|bull case|bear case|tail risk|scenario|overweight|underweight|neutral|"
    r"allocation|positioning|repricing|regime|valuation)\b",
    re.I,
)

REGION_GCC_RE = re.compile(r"\b(?:saudi|saudi arabia|uae|dubai|abu dhabi|qatar|kuwait|oman|bahrain|gcc|gulf|hormuz|red sea|iran|israel|middle east)\b", re.I)
REGION_INDIA_RE = re.compile(r"\b(?:india|indian|rbi|rupee|inr|nifty|sensex|mcx|mumbai|new delhi)\b", re.I)
REGION_EUROPE_RE = re.compile(r"\b(?:ukraine|russia|europe|european|eurozone|eu|ecb|uk|u\.k\.|britain|british|boe|germany|german|france|french|italy|italian|ftse|dax|bund|oat|btp|gilt)\b", re.I)
REGION_US_RE = re.compile(r"\b(?:us|u\.s\.|united states|fed|federal reserve|fomc|treasury|fdic|occ|wall street|indiana|north carolina|new york|washington)\b", re.I)

HTTP_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
}


def log_step(msg: str) -> None:
    print(msg, flush=True)


def timed_out(start_ts: float) -> bool:
    return (time.monotonic() - start_ts) >= MAX_SCRIPT_SECONDS


def load_existing_data() -> dict:
    if not os.path.exists("data.json"):
        return {}
    try:
        with open("data.json", "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_payload(payload: dict) -> None:
    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)


def to_ist_str(dt_utc: datetime.datetime, include_time: bool = True) -> str:
    ist_dt = dt_utc.astimezone(IST)
    if include_time:
        return ist_dt.strftime("%d %b %Y, %I:%M %p IST")
    return ist_dt.strftime("%d %b %Y")


def format_fred_date(dt_str: str | None, is_monthly: bool = False) -> str:
    if not dt_str:
        return "--"
    if is_monthly:
        try:
            d = datetime.date.fromisoformat(dt_str)
            return d.strftime("%b %Y")
        except ValueError:
            return dt_str
    return dt_str


def parse_entry_dt(entry: dict) -> datetime.datetime | None:
    raw = entry.get("published") or entry.get("updated") or ""
    if not raw:
        return None
    try:
        dt = parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt.astimezone(datetime.timezone.utc)
    except Exception:
        return None


def pick_lookback_val(rows: list, days_back: int):
    if not rows:
        return None
    latest_dt = datetime.date.fromisoformat(rows[-1][0])
    target = latest_dt - datetime.timedelta(days=days_back)
    best_val = rows[0][1]
    for dt_str, val in rows:
        d = datetime.date.fromisoformat(dt_str)
        if d <= target:
            best_val = val
        else:
            break
    return best_val


def pick_yoy_val(rows: list):
    if not rows:
        return None
    latest_dt = datetime.date.fromisoformat(rows[-1][0])
    target = latest_dt - datetime.timedelta(days=365)
    best_val = None
    for dt_str, val in rows:
        d = datetime.date.fromisoformat(dt_str)
        if d <= target:
            best_val = val
        else:
            break
    if best_val is None or best_val == 0:
        return None
    return round(((rows[-1][1] - best_val) / best_val) * 100.0, 2)


def fetch_fred_series(series_id: str, cosd_str: str, compute_yoy: bool = False, is_monthly: bool = False) -> dict:
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}&cosd={cosd_str}"
    try:
        resp = requests.get(url, headers=HTTP_HEADERS, timeout=(4, 5))
        resp.raise_for_status()
        lines = [line.strip() for line in resp.text.splitlines() if line.strip()]
        rows = []
        for line in lines[1:]:
            parts = line.split(",")
            if len(parts) < 2:
                continue
            dt, val = parts[0], parts[1]
            if val in (".", "", "NaN"):
                continue
            try:
                datetime.date.fromisoformat(dt)
                rows.append((dt, float(val)))
            except ValueError:
                continue
        if not rows:
            return {"latest": None, "as_of": None, "as_of_label": "--"}

        latest_dt, latest_val = rows[-1]
        prev_1d = rows[-2][1] if len(rows) >= 2 else None
        prev_1w = pick_lookback_val(rows, 7)
        prev_1m = pick_lookback_val(rows, 30)
        prev_3m = pick_lookback_val(rows, 90)
        prev_1y = pick_lookback_val(rows, 365)

        def diff(prev):
            return round(latest_val - prev, 4) if prev is not None else None

        out = {
            "latest": round(latest_val, 4),
            "prior_1d": round(prev_1d, 4) if prev_1d is not None else None,
            "chg_1d": diff(prev_1d),
            "chg_1w": diff(prev_1w),
            "chg_1m": diff(prev_1m),
            "chg_3m": diff(prev_3m),
            "chg_1y": diff(prev_1y),
            "as_of": latest_dt,
            "as_of_label": format_fred_date(latest_dt, is_monthly=is_monthly),
        }
        if compute_yoy:
            out["yoy_pct"] = pick_yoy_val(rows)
        return out
    except Exception as exc:
        return {"error": str(exc), "latest": None, "as_of_label": "--"}


def has_valid_metric(entry: dict | None) -> bool:
    return isinstance(entry, dict) and entry.get("latest") is not None


def fetch_all_fred_bounded(errors: list, prev_data: dict, cosd_str: str) -> tuple[dict, dict, dict, dict, int]:
    prev_ust = prev_data.get("ust_curve") or {}
    prev_sov = prev_data.get("sov_10y") or {}
    prev_crd = prev_data.get("credit_oas") or {}

    ust = {k: dict(v) for k, v in prev_ust.items() if isinstance(v, dict)}
    sov_10y = {k: dict(v) for k, v in prev_sov.items() if isinstance(v, dict)}
    credit = {k: dict(v) for k, v in prev_crd.items() if isinstance(v, dict)}
    macro_series = {k: dict(v) for k, v in (prev_data.get("macro_series") or {}).items() if isinstance(v, dict)}

    pool = ThreadPoolExecutor(max_workers=6)
    fut_map = {}
    for label, sid in FRED_SERIES["ust"].items():
        fut_map[pool.submit(fetch_fred_series, sid, cosd_str, False, False)] = ("ust", label)
    for label, sid in FRED_SERIES["sov_10y"].items():
        fut_map[pool.submit(fetch_fred_series, sid, cosd_str, False, True)] = ("sov", label)
    for key, (sid, label) in FRED_SERIES["credit"].items():
        fut_map[pool.submit(fetch_fred_series, sid, cosd_str, False, False)] = ("credit", (key, label))
    for key, (sid, _) in FRED_SERIES["macro_series"].items():
        fut_map[pool.submit(
            fetch_fred_series,
            sid,
            cosd_str,
            key in ("us_cpi", "us_core_cpi", "us_pce", "us_core_pce"),
            key in ("us_cpi", "us_core_cpi", "us_pce", "us_core_pce", "us_unemp"),
        )] = ("macro", key)

    updated_count = 0
    try:
        for fut in as_completed(fut_map, timeout=FRED_BUDGET_SEC):
            kind, meta = fut_map[fut]
            try:
                res = fut.result(timeout=0.1)
            except Exception as exc:
                res = {"error": str(exc), "latest": None, "as_of_label": "--"}

            if has_valid_metric(res):
                updated_count += 1
                if kind == "ust":
                    ust[meta] = res
                elif kind == "sov":
                    sov_10y[meta] = res
                elif kind == "credit":
                    k, lbl = meta
                    credit[k] = {"label": lbl, **res}
                elif kind == "macro":
                    macro_series[meta] = res
            else:
                if kind == "ust" and not has_valid_metric(ust.get(meta)):
                    ust[meta] = res
                elif kind == "sov" and not has_valid_metric(sov_10y.get(meta)):
                    sov_10y[meta] = res
                elif kind == "credit":
                    k, lbl = meta
                    if not has_valid_metric(credit.get(k)):
                        credit[k] = {"label": lbl, **res}
    except Exception:
        pass
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    if updated_count < len(fut_map):
        errors.append(
            f"FRED: {updated_count}/{len(fut_map)} updated within {FRED_BUDGET_SEC}s (kept existing values where available)"
        )
    return ust, sov_10y, credit, macro_series, updated_count


def pick_hist_close_series(closes, days_back: int):
    if closes is None or closes.empty:
        return None
    last_ts = closes.index[-1]
    cutoff = last_ts - datetime.timedelta(days=days_back)
    sub = closes[closes.index <= cutoff]
    if not sub.empty:
        return float(sub.iloc[-1])
    return float(closes.iloc[0])


def extract_symbol_closes(df, symbol: str):
    if df is None or df.empty:
        return None
    if hasattr(df.columns, "nlevels") and df.columns.nlevels > 1:
        if symbol in df.columns.get_level_values(0):
            sub = df[symbol]
            if "Close" in sub:
                return sub["Close"].dropna()
        if "Close" in df.columns.get_level_values(0):
            c_df = df["Close"]
            if symbol in c_df:
                return c_df[symbol].dropna()
        return None
    if "Close" in df.columns:
        return df["Close"].dropna()
    return None


def fetch_yf_group(ticker_list: list, now_utc: datetime.datetime, errors: list | None = None, start_ts: float = 0.0) -> list:
    if start_ts and timed_out(start_ts):
        if errors is not None:
            errors.append("YF skipped due to time budget")
        return []
    symbols = [t[0] for t in ticker_list]
    start_dt = (now_utc.date() - datetime.timedelta(days=HISTORY_DAYS)).isoformat()
    end_dt = (now_utc.date() + datetime.timedelta(days=1)).isoformat()
    try:
        df = yf.download(
            tickers=" ".join(symbols),
            start=start_dt,
            end=end_dt,
            interval="1d",
            group_by="ticker",
            auto_adjust=False,
            threads=False,
            progress=False,
            timeout=10,
        )
    except Exception as exc:
        if errors is not None:
            errors.append(f"YF batch: {exc}")
        return []

    results = []
    for symbol, name, detail in ticker_list:
        try:
            closes = extract_symbol_closes(df, symbol)
            if closes is None or closes.empty:
                continue
            last_val = float(closes.iloc[-1])
            prev_1d = float(closes.iloc[-2]) if len(closes) >= 2 else None
            prev_1w = pick_hist_close_series(closes, 7)
            prev_1m = pick_hist_close_series(closes, 30)
            prev_3m = pick_hist_close_series(closes, 90)
            prev_1y = float(closes.iloc[0]) if len(closes) >= 2 else None

            def pct(prev):
                if prev is None or prev == 0:
                    return None
                return round(((last_val - prev) / prev) * 100.0, 2)

            decimals = 4 if symbol.endswith("=X") and symbol != "USDJPY=X" else 2
            results.append({
                "symbol": symbol,
                "name": name,
                "detail": detail,
                "price": round(last_val, decimals),
                "pct_1d": pct(prev_1d),
                "pct_1w": pct(prev_1w),
                "pct_1m": pct(prev_1m),
                "pct_3m": pct(prev_3m),
                "pct_1y": pct(prev_1y),
                "as_of": str(closes.index[-1].date()),
            })
        except Exception as exc:
            if errors is not None:
                errors.append(f"YF {symbol}: {exc}")
    return results


def merge_yf_with_fallback(fresh_list: list, prev_list: list) -> list:
    if not fresh_list:
        return list(prev_list or [])
    by_sym = {item.get("symbol"): item for item in (prev_list or []) if isinstance(item, dict)}
    for item in fresh_list:
        if item.get("price") is not None:
            by_sym[item.get("symbol")] = item
    return list(by_sym.values())


def is_preferred_source(source: str, link: str) -> bool:
    low = f"{source} {link}".lower()
    return any(p in low for p in PREFERRED_SOURCES)


def detect_topic(text_lower: str, query_bucket: str) -> str:
    if CONFLICT_RE.search(text_lower):
        return "Conflict"
    if POLITICS_RE.search(text_lower):
        return "Politics"
    if CREDIT_RE.search(text_lower):
        return "Credit"
    if RATES_RE.search(text_lower):
        return "Rates"
    if MACRO_RE.search(text_lower) or query_bucket == "GCC_MACRO":
        return "Macro"
    if OUTLOOK_RE.search(text_lower):
        return "Outlook"
    if query_bucket in ("Credit", "Rates"):
        return query_bucket
    return "Market"


def infer_region_from_text(text_lower: str, query_bucket: str) -> str:
    if query_bucket == "GCC_MACRO":
        return "GCC"
    if REGION_GCC_RE.search(text_lower):
        return "GCC"
    if REGION_INDIA_RE.search(text_lower):
        return "INDIA"
    if REGION_EUROPE_RE.search(text_lower):
        return "EUROPE"
    if REGION_US_RE.search(text_lower):
        return "US"
    if query_bucket in ("US", "GCC", "INDIA", "EUROPE", "OTHER"):
        return query_bucket
    return "OTHER"


def score_market_impact(title_lower: str, summary_lower: str, source: str, link: str) -> int:
    score = 3 if is_preferred_source(source, link) else 0
    if re.search(r"\b\d+(?:\.\d+)?\s*(?:bps|%|percent|billion|bn|trillion|₹)\b", f"{title_lower} {summary_lower}"):
        score += 3
    high_impact = (
        "bank failure", "fdic", "occ", "downgrade", "upgrade", "rating", "opec", "brent",
        "fomc", "rbi", "ecb", "boe", "boj", "cpi", "gdp", "pmi", "war", "ceasefire", "sanctions",
        "hormuz", "spread", "sukuk", "default", "tariff", "outlook", "mcx", "fiscal", "budget"
    )
    for term in high_impact:
        if term in title_lower:
            score += 2
        elif term in summary_lower:
            score += 1
    return score


def split_two_sentences(text: str, max_chars: int = 240) -> str:
    cleaned = re.sub(r"\s+", " ", (text or "")).strip()
    if not cleaned:
        return ""
    sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", cleaned) if s.strip()]
    out = " ".join(sents[:2]) if sents else cleaned
    if out and out[-1] not in ".!?":
        out += "."
    if len(out) > max_chars:
        out = out[: max_chars - 3].rsplit(" ", 1)[0].rstrip(".,;:") + "..."
    return out


def extract_clean_snippet(entry: dict, title: str, source: str) -> str:
    raw_sum = entry.get("summary") or entry.get("description") or ""
    if not raw_sum:
        return ""
    text = re.sub(r"<[^>]+>", " ", html.unescape(raw_sum))
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return ""
    norm_title = re.sub(r"\W+", "", title).lower()
    norm_src = re.sub(r"\W+", "", source).lower()
    norm_txt = re.sub(r"\W+", "", text).lower()
    if norm_txt == norm_title or norm_txt == norm_title + norm_src:
        return ""
    if text.lower().startswith(title.lower()):
        rest = text[len(title):].lstrip(" -–—:|")
        if source and rest.lower().endswith(source.lower()):
            rest = rest[:-len(source)].rstrip(" -–—:|")
        text = rest.strip()
    if len(text) < 25:
        return ""
    return split_two_sentences(text, max_chars=230)


def event_cluster_key(title: str) -> str:
    low = re.sub(r"\s+-\s+[^-]+$", "", title).lower()
    if "united fidelity" in low:
        return "event_united_fidelity_bank"
    if "rbi" in low and "gold" in low:
        return "event_rbi_gold_reserves"
    if "fomc" in low or ("federal reserve" in low and "rate" in low):
        return "event_fed_rate_path"
    if "opec" in low or "brent" in low:
        return "event_brent_opec"
    tokens = re.findall(r"[a-z0-9]+", low)
    stop = {"the", "and", "for", "with", "from", "into", "amid", "after", "over", "says", "report", "news", "as", "to", "in", "of", "on", "us", "bank", "banks"}
    key_tokens = [t for t in tokens if len(t) > 2 and t not in stop][:5]
    return " ".join(key_tokens)


def is_similar_story(sig: str, seen_sigs: list) -> bool:
    s_tokens = set(sig.split())
    if not s_tokens:
        return True
    for prev in seen_sigs:
        p_tokens = set(prev.split())
        if not p_tokens:
            continue
        if len(s_tokens & p_tokens) / max(1, min(len(s_tokens), len(p_tokens))) >= 0.6:
            return True
    return False


def fetch_single_rss(q_bucket: str, query: str, cutoff_utc: datetime.datetime, now_utc: datetime.datetime):
    rss_url = f"https://news.google.com/rss/search?q={quote_plus(query)}&hl=en-US&gl=US&ceid=US:en"
    resp = requests.get(rss_url, headers=HTTP_HEADERS, timeout=(4, 6))
    resp.raise_for_status()
    parsed = feedparser.parse(resp.text)
    candidates = []
    for entry in parsed.entries[:25]:
        entry_dt = parse_entry_dt(entry) or now_utc
        if entry_dt < cutoff_utc or entry_dt > now_utc + datetime.timedelta(hours=12):
            continue
        raw_title = entry.get("title", "").strip()
        if not raw_title:
            continue
        source = "Google News"
        clean_title = raw_title
        if " - " in raw_title:
            parts = raw_title.rsplit(" - ", 1)
            clean_title, source = parts[0].strip(), parts[1].strip()
        if len(clean_title) > 125:
            clean_title = clean_title[:122].rsplit(" ", 1)[0].rstrip(".,;:") + "..."
        link_url = entry.get("link", "")
        snippet_txt = extract_clean_snippet(entry, clean_title, source)
        hay_l = f"{clean_title} {snippet_txt}".lower()
        imp = score_market_impact(clean_title.lower(), snippet_txt.lower(), source, link_url)
        candidates.append((imp, entry_dt, clean_title, source, snippet_txt, link_url, hay_l))
    return len(parsed.entries), q_bucket, candidates


def fetch_news_feeds(now_utc: datetime.datetime, diag: dict, start_ts: float) -> list:
    if timed_out(start_ts):
        diag["errors"].append("RSS skipped due to time budget")
        return []

    cutoff_utc = now_utc - datetime.timedelta(days=92)
    seen_sigs = []
    event_counts = {}
    items = []
    raw_entries_total = 0

    pool = ThreadPoolExecutor(max_workers=4)
    futs = {pool.submit(fetch_single_rss, q_bucket, query, cutoff_utc, now_utc): q_bucket for q_bucket, query in NEWS_QUERIES}
    try:
        for fut in as_completed(futs, timeout=16):
            if timed_out(start_ts):
                break
            try:
                raw_cnt, q_bucket, candidates = fut.result(timeout=0.5)
                raw_entries_total += raw_cnt
                candidates.sort(key=lambda c: (-c[0], -c[1].timestamp()))
                added = 0
                for _, entry_dt, clean_title, source, snippet_txt, link_url, hay_l in candidates:
                    if added >= MAX_ITEMS_PER_BUCKET:
                        break
                    sig = event_cluster_key(clean_title)
                    if not sig or is_similar_story(sig, seen_sigs):
                        continue
                    if event_counts.get(sig, 0) >= MAX_SAME_EVENT:
                        continue
                    seen_sigs.append(sig)
                    event_counts[sig] = event_counts.get(sig, 0) + 1

                    items.append({
                        "region": infer_region_from_text(hay_l, q_bucket),
                        "topic": detect_topic(hay_l, q_bucket),
                        "title": clean_title,
                        "snippet": snippet_txt,
                        "summary": snippet_txt,
                        "source": source,
                        "source_link": link_url,
                        "published_ist": to_ist_str(entry_dt, include_time=True),
                        "ts_epoch": int(entry_dt.timestamp()),
                        "link": link_url,
                    })
                    added += 1
            except Exception as exc:
                diag["errors"].append(f"RSS {futs[fut]}: {exc}")
    except Exception as exc:
        diag["errors"].append(f"RSS pool: {exc}")
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    items.sort(key=lambda x: -x["ts_epoch"])
    diag["news_raw_entries"] = raw_entries_total
    diag["news_kept_items"] = len(items)
    return items


def curate_news_with_gemini(news_items: list, errors: list) -> list:
    if not news_items:
        return []

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        for it in news_items:
            it["summary"] = (it.get("snippet") or "").strip()
            it.pop("snippet", None)
        return news_items

    prepared = [
        {
            "idx": idx,
            "region": it.get("region", ""),
            "topic": it.get("topic", ""),
            "title": it.get("title", ""),
            "snippet": it.get("snippet", ""),
        }
        for idx, it in enumerate(news_items[:35])
    ]

    prompt = (
        "Return strict JSON array only (no markdown fences). Each element must be "
        '{"idx": <int>, "keep": <bool>, "topic": "<Market|Credit|Outlook|Macro|Rates|Politics|Conflict>", "summary": "<2 concise analytical sentences or empty string>"}. '
        "Set keep=true ONLY for financial markets, central banks, rates/yields, credit/ratings/sukuk, macro data (GDP/CPI/PMI/jobs), "
        "fiscal/trade/tariff policy, commodities/energy/bullion, equities, FX, or geopolitical/conflict risks affecting markets. "
        "Set keep=false for retail shopping/deals, school/tech product trivia, sports, entertainment, or weather. "
        "For kept items, write 2 short sentences explaining what happened and why it matters—do NOT repeat the headline verbatim or add 'via source' text:\n"
        + json.dumps(prepared, ensure_ascii=False)
    )

    valid_topics = {"Market", "Credit", "Outlook", "Macro", "Rates", "Politics", "Conflict"}
    url = "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash-lite:generateContent"
    try:
        resp = requests.post(
            url,
            params={"key": api_key},
            json={"contents": [{"parts": [{"text": prompt}]}]},
            timeout=(4, 9),
        )
        resp.raise_for_status()
        candidates = resp.json().get("candidates") or []
        raw_txt = candidates[0]["content"]["parts"][0]["text"].strip()
        raw_txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_txt, flags=re.MULTILINE).strip()
        decisions = json.loads(raw_txt)
        if not isinstance(decisions, list):
            raise ValueError("Non-list JSON from Gemini")

        by_idx = {
            d.get("idx"): d
            for d in decisions
            if isinstance(d, dict) and isinstance(d.get("idx"), int)
        }
        if not by_idx:
            raise ValueError("Empty index map from Gemini")

        filtered = []
        for idx, it in enumerate(news_items):
            if idx not in by_idx:
                it["summary"] = (it.get("snippet") or "").strip()
                it.pop("snippet", None)
                filtered.append(it)
                continue
            dec = by_idx[idx]
            if dec.get("keep") is False:
                continue
            gem_topic = str(dec.get("topic") or "").strip()
            if gem_topic in valid_topics:
                it["topic"] = gem_topic
            ai_sum = split_two_sentences(str(dec.get("summary") or ""), max_chars=240)
            it["summary"] = ai_sum if ai_sum else (it.get("snippet") or "").strip()
            it.pop("snippet", None)
            filtered.append(it)
        return filtered if filtered else news_items
    except Exception as exc:
        errors.append(f"Gemini news filter skipped: {exc}")
        for it in news_items:
            it["summary"] = (it.get("snippet") or "").strip()
            it.pop("snippet", None)
        return news_items


def extract_mcx_from_news(news_items: list) -> list:
    out = []
    for metal, pattern_10g_or_kg in [
        ("MCX Gold", re.compile(r"mcx\s+gold[^₹\d]{0,60}₹\s*([0-9,]+(?:\.[0-9]+)?)\s*(?:per\s*10\s*g|/\s*10\s*g)?", re.I)),
        ("MCX Silver", re.compile(r"mcx\s+silver[^₹\d]{0,60}₹\s*([0-9,]+(?:\.[0-9]+)?)\s*(?:per\s*kg|/\s*kg)?", re.I)),
    ]:
        for n in news_items:
            blob = f"{n.get('title', '')} {n.get('summary', '')}"
            if metal.lower() not in blob.lower() and "mcx" not in blob.lower():
                continue
            m = pattern_10g_or_kg.search(blob)
            if not m:
                continue
            raw_num = float(m.group(1).replace(",", ""))
            if "Gold" in metal:
                per_gram = round(raw_num / 10.0, 2) if raw_num > 20000 else round(raw_num, 2)
                quote_str = f"₹{raw_num:,.0f}/10g (₹{per_gram:,.2f}/g)"
            else:
                per_gram = round(raw_num / 1000.0, 2) if raw_num > 1000 else round(raw_num, 2)
                quote_str = f"₹{raw_num:,.0f}/kg (₹{per_gram:,.2f}/g)"
            out.append({
                "metal": metal,
                "quote": quote_str,
                "per_gram_inr": per_gram,
                "headline": n.get("title", ""),
                "source": n.get("source", "News"),
                "published_ist": n.get("published_ist", ""),
                "link": n.get("link", ""),
            })
            break
    return out


def matches_calendar_event(name_lower: str) -> bool:
    allowed = (
        "gdp", "cpi", "core cpi", "pce", "core pce", "unemployment",
        "jobless claims", "initial jobless", "nonfarm payrolls", "payrolls",
        "jolts", "fomc", "interest rate decision", "rate decision",
        "rbi", "ecb", "boe", "boj",
    )
    return any(k in name_lower for k in allowed)


def normalize_unit_symbol(unit: str, has_multiplier: bool = False) -> str:
    u = str(unit or "").strip()
    if not u or u.lower() in ("none", "null"):
        return ""
    if u.lower() in ("percent", "percentage", "pct"):
        return "%"
    if has_multiplier and u.lower() in ("job", "jobs", "person", "persons"):
        return ""
    return u


def fmt_cal_num(val, unit: str = "", multiplier: str = "", is_yoy: bool = False) -> str:
    if val is None or val == "":
        return "--"
    try:
        s = f"{float(val):g}"
    except (TypeError, ValueError):
        s = str(val).strip()
    s = re.sub(r"\s*\b(?:percent|percentage)\b", "%", s, flags=re.I)
    mult = str(multiplier or "").strip()
    has_mult = bool(mult and mult.lower() not in ("none", "null"))
    u = normalize_unit_symbol(unit, has_multiplier=has_mult)
    if has_mult:
        s = f"{s} {mult}"
    if u == "%":
        if not s.endswith("%"):
            s = f"{s}%"
    elif u:
        s = f"{s} {u}"
    if is_yoy and "yoy" not in s.lower():
        s = f"{s} YoY".strip()
    return s.strip()


def parse_cal_events(events: list, now_utc: datetime.datetime, force_future: bool = False) -> list:
    out = []
    for ev in events:
        name = str(ev.get("name") or ev.get("event") or "").strip()
        name_l = name.lower()
        if not name or not matches_calendar_event(name_l):
            continue
        cc = str(ev.get("countryCode") or ev.get("country") or "").upper()
        region = "GCC" if cc in GCC_CODES else ("INDIA" if cc == "IN" else ("US" if cc == "US" else cc))
        if region not in ("US", "GCC", "INDIA"):
            continue
        raw_t = ev.get("time") or ev.get("date") or ""
        ev_dt = None
        if raw_t:
            try:
                ev_dt = datetime.datetime.fromisoformat(str(raw_t).replace("Z", "+00:00"))
                if ev_dt.tzinfo is None:
                    ev_dt = ev_dt.replace(tzinfo=datetime.timezone.utc)
            except ValueError:
                ev_dt = None
        is_future = force_future or bool(ev_dt and ev_dt > now_utc)
        mode = str(ev.get("timeMode") or "").lower()
        date_ist = to_ist_str(ev_dt, include_time=(is_future and mode == "exact")) if ev_dt else "--"
        is_yoy = bool(re.search(r"\b(?:yoy|y/y)\b", name_l))
        act = fmt_cal_num(ev.get("actual"), str(ev.get("unit") or ""), str(ev.get("multiplier") or ""), is_yoy=is_yoy)
        fcst = fmt_cal_num(ev.get("forecast"), str(ev.get("unit") or ""), str(ev.get("multiplier") or ""), is_yoy=is_yoy)
        prior_raw = ev.get("revisedPrevious") if ev.get("revisedPrevious") is not None else ev.get("previous")
        prior = fmt_cal_num(prior_raw, str(ev.get("unit") or ""), str(ev.get("multiplier") or ""), is_yoy=is_yoy)
        out.append({
            "date_ist": date_ist,
            "region": region,
            "indicator": f"{name} ({cc})" if region == "GCC" else name,
            "actual": act,
            "forecast": fcst,
            "prior": prior,
            "_is_future": is_future,
            "_ts": ev_dt.timestamp() if ev_dt else 0,
        })
    return out


def fetch_api_calendar(now_utc: datetime.datetime) -> tuple[list, list] | None:
    start_utc = (now_utc - datetime.timedelta(days=14)).strftime("%Y-%m-%dT00:00:00Z")
    end_utc = (now_utc + datetime.timedelta(days=14)).strftime("%Y-%m-%dT23:59:59Z")
    range_url = f"https://biquote.io/api/calendar?from={quote_plus(start_utc)}&to={quote_plus(end_utc)}&countries={CAL_COUNTRIES}&limit=200"
    up_url = f"https://biquote.io/api/calendar/upcoming?countries={CAL_COUNTRIES}&limit=200"
    recent, upcoming = [], []
    got_any = False

    for url, is_up in ((range_url, False), (up_url, True)):
        try:
            resp = requests.get(url, headers=HTTP_HEADERS, timeout=(4, 6))
            resp.raise_for_status()
            payload = resp.json()
            events = payload if isinstance(payload, list) else payload.get("events") or payload.get("data") or []
            if isinstance(events, list) and events:
                got_any = True
                cutoff_ts = (now_utc + datetime.timedelta(days=14)).timestamp()
                for row in parse_cal_events(events, now_utc, force_future=is_up):
                    if is_up:
                        if row["_ts"] and row["_ts"] <= cutoff_ts:
                            upcoming.append(row)
                    elif row["_is_future"]:
                        upcoming.append(row)
                    else:
                        recent.append(row)
        except Exception:
            pass

    if not got_any:
        return None

    def dedup_rows(rows, desc=False):
        seen, out = set(), []
        for r in sorted(rows, key=lambda x: (-x["_ts"] if desc else x["_ts"])):
            key = (r["date_ist"], r["region"], r["indicator"])
            if key in seen:
                continue
            seen.add(key)
            r.pop("_is_future", None)
            r.pop("_ts", None)
            out.append(r)
        return out[:25]

    return dedup_rows(recent, desc=True), dedup_rows(upcoming, desc=False)


def build_calendar_window(now_ist: datetime.datetime, now_utc: datetime.datetime, macro_series: dict) -> dict:
    today_ist = now_ist.date()
    start_past = today_ist - datetime.timedelta(days=14)
    end_future = today_ist + datetime.timedelta(days=14)

    api_res = fetch_api_calendar(now_utc)
    if api_res is not None and (api_res[0] or api_res[1]):
        return {
            "source": "biquote",
            "as_of_ist": to_ist_str(now_utc, include_time=True),
            "as_of_date_ist": today_ist.isoformat(),
            "window_start_ist": start_past.isoformat(),
            "window_end_ist": end_future.isoformat(),
            "recent": api_res[0],
            "upcoming": api_res[1],
        }

    def fmt_fred_metric(key: str, yoy: bool = False):
        d = macro_series.get(key) or {}
        if yoy and d.get("yoy_pct") is not None:
            cur = f"{d['yoy_pct']:.2f}% YoY"
            pr = f"{(d['yoy_pct'] - d['chg_1m']):.2f}% YoY" if isinstance(d.get("chg_1m"), (int, float)) else "--"
            return cur, pr
        if d.get("latest") is not None:
            v = float(d["latest"])
            pv = float(d["prior_1d"]) if d.get("prior_1d") is not None else None
            if key == "us_claims":
                return f"{int(round(v)):,}", f"{int(round(pv)):,}" if pv is not None else "--"
            if key == "us_unemp":
                return f"{v:.1f}%", f"{pv:.1f}%" if pv is not None else "--"
            return f"{v:.2f}%", f"{pv:.2f}%" if pv is not None else "--"
        return "--", "--"

    gdp_act, gdp_pr = fmt_fred_metric("us_gdp")
    pce_act, pce_pr = fmt_fred_metric("us_pce", yoy=True)
    cpce_act, cpce_pr = fmt_fred_metric("us_core_pce", yoy=True)
    clm_act, clm_pr = fmt_fred_metric("us_claims")
    _, unemp_pr = fmt_fred_metric("us_unemp")
    _, cpi_pr = fmt_fred_metric("us_cpi", yoy=True)
    _, ccpi_pr = fmt_fred_metric("us_core_cpi", yoy=True)
    fallback_month_lbl = format_fred_date(macro_series.get("us_cpi", {}).get("as_of"), is_monthly=True)
    if fallback_month_lbl == "--":
        fallback_month_lbl = today_ist.strftime("%b %Y")

    recent = [
        {"date_ist": macro_series.get("us_gdp", {}).get("as_of") or str(today_ist - datetime.timedelta(days=2)), "region": "US", "indicator": "GDP Growth (YoY)", "actual": gdp_act, "forecast": "--", "prior": gdp_pr},
        {"date_ist": macro_series.get("us_pce", {}).get("as_of") or str(today_ist - datetime.timedelta(days=4)), "region": "US", "indicator": "PCE (YoY)", "actual": pce_act, "forecast": "--", "prior": pce_pr},
        {"date_ist": macro_series.get("us_core_pce", {}).get("as_of") or str(today_ist - datetime.timedelta(days=4)), "region": "US", "indicator": "Core PCE (YoY)", "actual": cpce_act, "forecast": "--", "prior": cpce_pr},
        {"date_ist": macro_series.get("us_claims", {}).get("as_of") or str(today_ist - datetime.timedelta(days=3)), "region": "US", "indicator": "Initial Jobless Claims", "actual": clm_act, "forecast": "--", "prior": clm_pr},
        {"date_ist": fallback_month_lbl, "region": "INDIA", "indicator": "CPI (YoY)", "actual": "6.09% YoY", "forecast": "--", "prior": "5.54% YoY"},
        {"date_ist": fallback_month_lbl, "region": "GCC", "indicator": "CPI (YoY)", "actual": "--", "forecast": "--", "prior": "--"},
    ]

    upcoming_candidates = [
        (datetime.date(2026, 11, 30), "30 Nov 2026, 10:30 AM IST", "INDIA", "GDP Growth (YoY)", "--", "--", "--"),
        (datetime.date(2026, 12, 4), "04 Dec 2026, 10:00 AM IST", "INDIA", "CPI (YoY) & RBI MPC", "--", "--", "6.09% YoY"),
        (datetime.date(2026, 12, 4), "04 Dec 2026, 07:00 PM IST", "US", "Unemployment Rate & Payrolls", "--", "--", unemp_pr),
        (datetime.date(2026, 12, 10), "10 Dec 2026, 12:30 AM IST", "US", "FOMC Rate Decision", "--", "--", "4.00% (upper)"),
        (datetime.date(2026, 12, 10), "10 Dec 2026, 07:00 PM IST", "US", "CPI (YoY) & Core CPI (YoY)", "--", "--", f"CPI {cpi_pr} / Core {ccpi_pr}"),
    ]

    upcoming = [
        {"date_ist": lbl, "region": reg, "indicator": ind, "actual": a, "forecast": f, "prior": p}
        for ev_d, lbl, reg, ind, a, f, p in upcoming_candidates
        if today_ist <= ev_d <= end_future
    ]
    if not upcoming:
        upcoming = [
            {"date_ist": f"By {end_future.strftime('%d %b %Y')} (IST)", "region": "US", "indicator": "CPI (YoY) / Core CPI (YoY) / FOMC", "actual": "--", "forecast": "--", "prior": f"CPI {cpi_pr} / Core {ccpi_pr}"},
            {"date_ist": f"By {end_future.strftime('%d %b %Y')} (IST)", "region": "INDIA", "indicator": "CPI (YoY) / GDP (YoY) / RBI MPC", "actual": "--", "forecast": "--", "prior": "6.09% YoY"},
            {"date_ist": f"By {end_future.strftime('%d %b %Y')} (IST)", "region": "GCC", "indicator": "CPI (YoY) / GDP (YoY)", "actual": "--", "forecast": "--", "prior": "--"},
        ]

    return {
        "source": "fred_fallback",
        "as_of_ist": to_ist_str(now_utc, include_time=True),
        "as_of_date_ist": today_ist.isoformat(),
        "window_start_ist": start_past.isoformat(),
        "window_end_ist": end_future.isoformat(),
        "recent": recent,
        "upcoming": upcoming,
    }


def synthesize_gemini_brief(ust: dict, sov_10y: dict, credit: dict, equities: list, commodities: list, mcx_news: list, fx: list, news: list, errors: list) -> dict | None:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return None

    compact_ctx = {
        "ust_10y": ust.get("10Y"),
        "ust_2y": ust.get("2Y"),
        "ust_30y": ust.get("30Y"),
        "sov_10y": sov_10y,
        "credit": credit,
        "top_equities": [{"name": x.get("name"), "pct_1w": x.get("pct_1w")} for x in equities[:6]],
        "commodities": [{"name": x.get("name"), "price": x.get("price"), "pct_1w": x.get("pct_1w")} for x in commodities[:5]],
        "mcx_news": mcx_news,
        "top_fx": [{"name": x.get("name"), "price": x.get("price"), "pct_1w": x.get("pct_1w")} for x in fx[:6]],
        "headlines": [{"region": n.get("region"), "topic": n.get("topic"), "title": n.get("title")} for n in news[:15]],
    }

    prompt = (
        "Return strict JSON only (no markdown fences) with keys "
        "'credit_note', 'commodities_note', 'equities_note', 'fx_note'. "
        "Each value must be 1-2 short analytical sentences grounded strictly in the provided data/headlines:\n"
        + json.dumps(compact_ctx, ensure_ascii=False)
    )

    url = "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash-lite:generateContent"
    try:
        resp = requests.post(
            url,
            params={"key": api_key},
            json={"contents": [{"parts": [{"text": prompt}]}]},
            timeout=(4, 7),
        )
        resp.raise_for_status()
        candidates = resp.json().get("candidates") or []
        raw_txt = candidates[0]["content"]["parts"][0]["text"].strip()
        raw_txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_txt, flags=re.MULTILINE).strip()
        parsed = json.loads(raw_txt)
        if isinstance(parsed, dict):
            return parsed
    except Exception as exc:
        errors.append(f"Gemini skipped: {exc}")
        return None
    return None


def main():
    start_ts = time.monotonic()
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    now_ist = now_utc.astimezone(IST)

    if os.environ.get("GITHUB_EVENT_NAME") == "schedule" and not (8 <= now_ist.hour <= 22):
        log_step("Outside 08:00-22:00 IST scheduled window; exiting.")
        return

    prev_data = load_existing_data()
    cosd_str = (now_utc.date() - datetime.timedelta(days=HISTORY_DAYS)).isoformat()
    today_ist_str = now_ist.date().isoformat()
    errors = []
    diag = {"errors": errors}
    payload = {
        "generated_at_utc": now_utc.isoformat(),
        "generated_at_ist": to_ist_str(now_utc, include_time=True),
        "fred_last_fetched_date_ist": prev_data.get("fred_last_fetched_date_ist"),
        "diagnostics": diag,
        "ust_curve": prev_data.get("ust_curve") or {},
        "sov_10y": prev_data.get("sov_10y") or {},
        "credit_oas": prev_data.get("credit_oas") or {},
        "macro_series": prev_data.get("macro_series") or {},
        "equities": prev_data.get("equities") or [],
        "commodities": prev_data.get("commodities") or [],
        "mcx_news": [],
        "fx": prev_data.get("fx") or [],
        "calendar": prev_data.get("calendar") or {"recent": [], "upcoming": []},
        "ai_notes": None,
        "news": [],
    }

    force_fred = os.environ.get("FORCE_FRED", "").strip() == "1"
    has_cached_fred = bool(
        any(has_valid_metric(v) for v in (prev_data.get("ust_curve") or {}).values())
        and any(has_valid_metric(v) for v in (prev_data.get("credit_oas") or {}).values())
    )
    fred_already_fetched_today = (
        not force_fred
        and has_cached_fred
        and prev_data.get("fred_last_fetched_date_ist") == today_ist_str
    )

    if fred_already_fetched_today:
        log_step(f"1/4 Skipping FRED (already fetched today {today_ist_str} IST)...")
        ust = payload["ust_curve"]
        sov_10y = payload["sov_10y"]
        credit = payload["credit_oas"]
        macro_series = payload["macro_series"]
        diag["fred_skipped_daily_cache"] = True
        payload["fred_last_fetched_date_ist"] = today_ist_str
    else:
        log_step("1/4 Fetching FRED series (once daily, 400d window, 18s cap)...")
        ust, sov_10y, credit, macro_series, fred_updated = fetch_all_fred_bounded(errors, prev_data, cosd_str)
        payload.update({
            "ust_curve": ust,
            "sov_10y": sov_10y,
            "credit_oas": credit,
            "macro_series": macro_series,
        })
        diag["fred_skipped_daily_cache"] = False
        if fred_updated > 0:
            payload["fred_last_fetched_date_ist"] = today_ist_str

    diag["fred_ust_ok"] = sum(1 for v in ust.values() if has_valid_metric(v))
    diag["fred_sov_ok"] = sum(1 for v in sov_10y.values() if has_valid_metric(v))
    diag["fred_oas_ok"] = sum(1 for v in credit.values() if has_valid_metric(v))
    save_payload(payload)

    log_step("2/4 Fetching Yahoo Finance groups (400d window)...")
    eq_fresh = fetch_yf_group(YF_TICKERS["equities"], now_utc, errors=errors, start_ts=start_ts)
    comm_fresh = fetch_yf_group(YF_TICKERS["commodities"], now_utc, errors=errors, start_ts=start_ts)
    fx_fresh = fetch_yf_group(YF_TICKERS["fx"], now_utc, errors=errors, start_ts=start_ts)
    payload["equities"] = merge_yf_with_fallback(eq_fresh, prev_data.get("equities") or [])
    payload["commodities"] = merge_yf_with_fallback(comm_fresh, prev_data.get("commodities") or [])
    payload["fx"] = merge_yf_with_fallback(fx_fresh, prev_data.get("fx") or [])
    diag["yf_ok"] = sum(1 for grp in (payload["equities"], payload["commodities"], payload["fx"]) for x in grp if x.get("price") is not None)
    save_payload(payload)

    log_step("3/4 Fetching calendar & curating news items...")
    payload["calendar"] = build_calendar_window(now_ist, now_utc, macro_series)
    raw_news = fetch_news_feeds(now_utc, diag=diag, start_ts=start_ts)
    news = curate_news_with_gemini(raw_news, errors) if not timed_out(start_ts) else [
        {**{k: v for k, v in n.items() if k != "snippet"}, "summary": (n.get("snippet") or "").strip()}
        for n in raw_news
    ]
    diag["news_kept_items"] = len(news)
    payload["news"] = news
    payload["mcx_news"] = extract_mcx_from_news(news)
    save_payload(payload)

    log_step("4/4 Synthesizing optional Gemini brief...")
    if not timed_out(start_ts):
        payload["ai_notes"] = synthesize_gemini_brief(
            payload["ust_curve"],
            payload["sov_10y"],
            payload["credit_oas"],
            payload["equities"],
            payload["commodities"],
            payload["mcx_news"],
            payload["fx"],
            payload["news"],
            errors,
        )
    diag["elapsed_sec"] = round(time.monotonic() - start_ts, 1)
    save_payload(payload)
    log_step(f"Done in {diag['elapsed_sec']}s.")


if __name__ == "__main__":
    main()
