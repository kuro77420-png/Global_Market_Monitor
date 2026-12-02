"""
Global Market Monitor - Single Source of Truth (monitor_spec.py)
Imported by both seed_all.py and fetch_data.py so series, taxonomy,
calendar rules, source tiers, and retention windows never drift.
"""
import re

# ------------------------------------------------------------------ Retention & Windows
MARKET_RETENTION_DAYS = 730     # 2 years in Fred_history.json & yf_history.json
WINDOW_RETENTION_DAYS = 92      # 3 months in news_history.json & bq_history.json
MARKET_LOOKBACK_DAYS = 10       # Incremental overlap window (1W + buffer)
NEWS_LOOKBACK_DAYS = 3          # Incremental RSS fetch window
DATA_NEWS_DAYS = 30             # Lean data.json news window (1M)
DATA_CAL_DAYS = 14              # Lean data.json calendar window (+/- 2W)
MAX_DATA_NEWS_ITEMS = 140       # Cap lean data.json news items (prioritizing high-signal)

# ------------------------------------------------------------------ FRED Series
FRED_GROUPS = {
    "ust": {
        "1M": "DGS1MO",
        "3M": "DGS3MO",
        "6M": "DGS6MO",
        "1Y": "DGS1",
        "2Y": "DGS2",
        "3Y": "DGS3",
        "5Y": "DGS5",
        "7Y": "DGS7",
        "10Y": "DGS10",
        "20Y": "DGS20",
        "30Y": "DGS30",
    },
    "ctx": {
        "real_10y": "DFII10",
        "breakeven_10y": "T10YIE",
        "effr": "EFFR",
        "sofr": "SOFR",
        "fed_low": "DFEDTARL",
        "fed_high": "DFEDTARU",
    },
    # Monthly OECD series (sole source for sov_10y)
    "sov_10y": {
        "Euro Area": "IRLTLT01DEM156N",
        "France": "IRLTLT01FRM156N",
        "Italy": "IRLTLT01ITM156N",
        "United Kingdom": "IRLTLT01GBM156N",
        "Japan": "IRLTLT01JPM156N",
        "Switzerland": "IRLTLT01CHM156N",
        "Canada": "IRLTLT01CAM156N",
        "Australia": "IRLTLT01AUM156N",
        "India": "INDIRLTLT01STM",
    },
}

# (key, FRED series_id, display_label, parent_key)
CREDIT_OAS_SPEC = [
    ("us_ig_oas", "BAMLC0A0CM", "US Corporate IG OAS", None),
    ("us_aaa_oas", "BAMLC0A1CAAA", "AAA", "us_ig_oas"),
    ("us_aa_oas", "BAMLC0A2CAA", "AA", "us_ig_oas"),
    ("us_a_oas", "BAMLC0A3CA", "A", "us_ig_oas"),
    ("us_bbb_oas", "BAMLC0A4CBBB", "BBB", "us_ig_oas"),
    ("us_hy_oas", "BAMLH0A0HYM2", "US High Yield OAS", None),
    ("us_bb_oas", "BAMLH0A1HYBB", "BB", "us_hy_oas"),
    ("us_b_oas", "BAMLH0A2HYB", "Single-B", "us_hy_oas"),
    ("us_ccc_oas", "BAMLH0A3HYC", "CCC & Lower", "us_hy_oas"),
    ("euro_hy_oas", "BAMLHE00EHYIOAS", "Euro High Yield OAS", None),
    ("euro_em_corp_oas", "BAMLEMEBCRPIEOAS", "Euro EM Corporate Plus OAS", None),
    ("em_corp_oas", "BAMLEMCBPIOAS", "EM Corporate Plus OAS", None),
]

# ------------------------------------------------------------------ Yahoo Finance Assets
# (symbol, name, detail, region)
YF_ASSETS = {
    "equities": [
        ("^GSPC", "S&P 500", "US", "N.AM"),
        ("^NDX", "Nasdaq 100", "US", "N.AM"),
        ("^RUT", "Russell 2000", "US", "N.AM"),
        ("^VIX", "CBOE VIX", "Volatility", "N.AM"),
        ("^STOXX50E", "EURO STOXX 50", "Eurozone", "EURO"),
        ("^GDAXI", "DAX", "Germany", "EURO"),
        ("^FTSE", "FTSE 100", "UK", "EURO"),
        ("^N225", "Nikkei 225", "Japan", "APAC"),
        ("^HSI", "Hang Seng", "Hong Kong", "APAC"),
        ("000001.SS", "Shanghai Composite", "China", "APAC"),
        ("^KS11", "KOSPI", "South Korea", "APAC"),
        ("^NSEI", "Nifty 50", "India", "APAC"),
        ("^BSESN", "S&P BSE Sensex", "India", "APAC"),
        ("^INDIAVIX", "India VIX", "Volatility", "APAC"),
        ("ACWI", "MSCI ACWI (ETF)", "Global", "GLOBAL"),
    ],
    "commodities": [
        ("BZ=F", "Brent Crude", "USD / bbl", "GLOBAL"),
        ("CL=F", "WTI Crude", "USD / bbl", "GLOBAL"),
        ("GC=F", "Gold Spot", "USD / oz", "GLOBAL"),
        ("SI=F", "Silver", "USD / oz", "GLOBAL"),
        ("HG=F", "Copper", "USD / lb", "GLOBAL"),
    ],
    "fx": [
        ("DX-Y.NYB", "DXY", "USD Index", "GLOBAL"),
        ("EURUSD=X", "EUR/USD", "Euro", "EURO"),
        ("GBPUSD=X", "GBP/USD", "Sterling", "EURO"),
        ("USDJPY=X", "USD/JPY", "Yen", "APAC"),
        ("USDCHF=X", "USD/CHF", "Swiss Franc", "EURO"),
        ("USDCNY=X", "USD/CNY", "Onshore Yuan", "APAC"),
        ("USDINR=X", "USD/INR", "Indian Rupee", "APAC"),
    ],
}

RATIOS = [
    ("gold_silver", "GC=F", "SI=F", "Gold / Silver"),
    ("brent_gold", "BZ=F", "GC=F", "Brent / Gold"),
    ("ndx_spx", "^NDX", "^GSPC", "Nasdaq 100 / S&P 500"),
]
TROY_OZ_G = 31.1035

# ------------------------------------------------------------------ Space-Savvy News Taxonomy
# FICC = Fixed Income, Interest Rates, Currencies & Commodities
# RATC = Credit Ratings & Rating Actions
NEWS_REGIONS = ["ALL", "N.AM", "MENA", "EURO", "APAC", "L.AM", "OTH"]
NEWS_TOPICS = ["ALL", "MACRO", "FICC", "RATC", "EQTY", "OTLK", "OTH"]

LEGACY_REGION_MAP = {
    "US": "N.AM",
    "NORTH AMERICA": "N.AM",
    "N.AM": "N.AM",
    "GCC": "MENA",
    "MENA": "MENA",
    "EUROPE": "EURO",
    "EURO": "EURO",
    "UK": "EURO",
    "ASIA": "APAC",
    "INDIA": "APAC",
    "APAC": "APAC",
    "LATIN AMERICA": "L.AM",
    "LATAM": "L.AM",
    "L.AM": "L.AM",
    "S.AM": "L.AM",
    "GLOBAL": "OTH",
    "OTHER": "OTH",
    "OTHERS": "OTH",
    "OTH": "OTH",
}

LEGACY_TOPIC_MAP = {
    "RATES": "FICC",
    "CREDIT": "FICC",
    "FX": "FICC",
    "COMMODITIES": "FICC",
    "COMMODITY": "FICC",
    "CMDTY": "FICC",
    "FICC": "FICC",
    "RATING": "RATC",
    "RATINGS": "RATC",
    "RATC": "RATC",
    "MACRO": "MACRO",
    "EQUITIES": "EQTY",
    "EQUITY": "EQTY",
    "EQTY": "EQTY",
    "OUTLOOK": "OTLK",
    "OTLK": "OTLK",
    "OTHER": "OTH",
    "OTHERS": "OTH",
    "OTH": "OTH",
}

# (region_hint, topic_hint, base_query)
NEWS_QUERIES = [
    ("N.AM", "FICC", '(Treasury OR Fed OR FOMC) (yields OR curve OR auction OR "rate cut" OR "rate hike" OR FedWatch)'),
    ("N.AM", "MACRO", '(US OR "U.S.") (CPI OR PCE OR payrolls OR GDP OR PMI OR ISM OR jobless OR JOLTS)'),
    ("N.AM", "FICC", '(investment grade OR "high yield" OR "private credit" OR "credit spreads" OR sukuk OR bond OR default) (US OR bank OR corporate)'),
    ("EURO", "FICC", '(ECB OR BoE OR SNB OR Eurozone OR gilt OR Bund OR BTP OR OAT) (yields OR rate OR inflation OR spreads OR euro OR pound)'),
    ("APAC", "FICC", '(RBI OR "G-Sec" OR "10-year bond" OR rupee OR repo OR "bond yield" OR MCX) India'),
    ("APAC", "FICC", '(BoJ OR JGB OR PBoC OR yuan OR yen OR KOSPI OR Nikkei OR India) (yields OR rate OR inflation OR bond OR stocks)'),
    ("MENA", "FICC", '(Saudi OR UAE OR Qatar OR Kuwait OR Oman OR Bahrain OR GCC) (sukuk OR "bond sale" OR "debt issuance" OR spreads OR yields)'),
    ("L.AM", "MACRO", '(Brazil OR Mexico OR Chile OR Colombia OR Argentina OR Banxico OR BCB) (rate OR inflation OR bond OR real OR peso)'),
    ("OTH", "FICC", '(Brent OR WTI OR OPEC OR gold OR silver OR copper OR XAU OR XAG) (price OR rally OR slump OR output OR Hormuz)'),
    ("OTH", "RATC", '("credit rating" OR "sovereign rating" OR "Moody\'s" OR Fitch OR "S&P Global Ratings" OR S&P) (downgrade OR upgrade OR outlook OR affirmed OR watchlist)'),
    ("OTH", "EQTY", '(stocks OR equities OR "S&P 500" OR Nasdaq OR Nifty OR Sensex OR KOSPI) (selloff OR rally OR record OR earnings)'),
    ("OTH", "OTLK", '("global outlook" OR "macro outlook" OR "fixed income outlook" OR "credit outlook" OR "rate outlook" OR "2027 outlook" OR "research report") (bonds OR yields OR economy OR Fed OR RBI)'),
]

SOURCE_TIERS = [
    (1, [
        "reuters", "bloomberg", "financial times", "ft.com", "wall street journal", "wsj", "cnbc",
        "federal reserve", "european central bank", "reserve bank of india", "bank of england",
        "bank of japan", "u.s. treasury", "moody", "fitch", "s&p global", "associated press",
        "marketwatch", "barron", "economist",
    ]),
    (2, [
        "economic times", "business standard", "mint", "livemint", "moneycontrol", "hindu businessline",
        "financial express", "ndtv profit", "arab news", "zawya", "the national", "gulf news",
        "argaam", "al arabiya", "asharq", "nikkei", "south china morning post", "scmp",
        "the guardian", "investing.com", "fxstreet", "yahoo finance", "forbes", "axios",
        "politico", "fortune", "morningstar", "kitco", "oilprice", "mining.com",
        "business insider", "the hindu", "korea times", "channel newsasia",
    ]),
]

SOURCE_BLOCK = [
    "tmgm", "pocketoption", "exness", "fxpro", "iforex", "xm.com", "stockhouse",
    "benzinga", "motley fool", "seeking alpha", "zerohedge", "tipranks", "marketbeat",
    "stocktwits", "pinterest", "youtube", "reddit", "medium.com",
]

EXCLUDE_TITLE_RE = re.compile(
    r"(horoscope|astrology|celebrity|bollywood|hollywood|cricket|ipl|football|soccer|"
    r"recipe|weight loss|lottery|coupon|promo code|best stocks to buy|meme coin|airdrop|"
    r"penny stock|price prediction|technical analysis|elliott|top gainers|top losers)",
    re.I,
)

MACRO_FINANCE_RE = re.compile(
    r"(fed|fomc|powell|treasury|yield|yields|bond|bonds|spread|oas|cds|credit|rating|downgrade|upgrade|"
    r"moody|fitch|sukuk|sovereign|inflation|cpi|pce|gdp|pmi|ism|unemployment|payrolls|jobs|rate|rates|"
    r"rbi|ecb|boe|boj|snb|boc|rba|opec|brent|wti|crude|oil|gold|silver|copper|xau|xag|rupee|inr|dollar|euro|yen|"
    r"nifty|sensex|kospi|s&p 500|nasdaq|stocks|equities|bank|banking|liquidity|repo|g-sec|bund|gilt|jgb|"
    r"bankruptcy|default|issuance|private credit|outlook|forecast|report|fedwatch)",
    re.I,
)

OUTLOOK_REPORT_RE = re.compile(
    r"(global outlook|macro outlook|fixed income outlook|credit outlook|rate outlook|market outlook|"
    r"2027 outlook|2026 outlook|economic outlook|research report|research note|strategists see|"
    r"outlook report|house view|mid-year outlook|annual outlook)",
    re.I,
)

RATING_ACTION_RE = re.compile(
    r"(credit rating|sovereign rating|issuer rating|moody'?s|fitch|s&p global|s&p ratings|tassnief|"
    r"downgraded?|upgraded?|affirmed|rating watch|negative outlook|positive outlook|stable outlook|"
    r"junk status|investment grade rating|ba[123]|baa[123]|caa[123]|bbb[+-]?|bb[+-]?|ccc[+-]?)",
    re.I,
)

REGION_RULES = [
    ("APAC", ["india", "rbi", "rupee", "nifty", "sensex", "mumbai", "g-sec", "mcx", "boj", "japan", "jgb", "yen", "china", "pboc", "yuan", "korea", "kospi", "hong kong", "asia", "rba", "australia"]),
    ("MENA", ["saudi", "uae", "dubai", "abu dhabi", "qatar", "kuwait", "oman", "bahrain", "gcc", "aramco", "sukuk", "hormuz", "opec"]),
    ("EURO", ["ecb", "boe", "eurozone", "euro area", "germany", "bund", "france", "oat", "italy", "btp", "uk ", "u.k.", "britain", "gilt", "ftse", "dax", "snb", "swiss"]),
    ("L.AM", ["brazil", "bovespa", "mexico", "banxico", "argentina", "chile", "colombia", "peru", "latin america"]),
    ("N.AM", ["fed", "fomc", "powell", "treasury", "wall street", "s&p 500", "nasdaq", "u.s.", "us ", "canada", "boc"]),
]

# FICC covers Fixed Income, Interest Rates, Currencies, and Commodities (including XAU/USD = Gold, XAG/USD = Silver)
TOPIC_RULES = [
    ("OTLK", ["global outlook", "macro outlook", "fixed income outlook", "credit outlook", "rate outlook", "2027 outlook", "economic outlook", "research report", "outlook report"]),
    ("RATC", ["credit rating", "sovereign rating", "moody", "fitch", "s&p global", "downgrade", "upgrade", "affirmed", "watchlist"]),
    ("FICC", [
        "yield", "treasury", "fomc", "fedwatch", "rate cut", "rate hike", "repo", "bund", "gilt", "jgb", "g-sec", "curve",
        "central bank", "spread", "oas", "cds", "default", "restructuring", "sukuk", "high yield", "investment grade",
        "private credit", "issuance", "bond", "fixed income",
        "currency", "dollar", "dxy", "yen", "rupee", "euro", "sterling", "fx", "exchange rate",
        "oil", "brent", "wti", "opec", "gold", "silver", "copper", "commodity", "commodities", "mcx", "bullion", "xau", "xag",
    ]),
    ("MACRO", ["cpi", "pce", "inflation", "gdp", "pmi", "ism", "unemployment", "payrolls", "jobs", "budget", "fiscal"]),
    ("EQTY", ["stocks", "equities", "nifty", "sensex", "nasdaq", "s&p 500", "kospi", "nikkei", "shares", "index"]),
]

# Policy-rate registry (baseline values updated dynamically from calendar rate decisions)
POLICY_REGISTRY = [
    {"key": "Euro Area", "label": "Euro Area (ECB)", "cb": "ECB", "rate": "2.50%", "chg_1m": "0 bps", "note": "10Y benchmarked to German Bund; tracks Eurozone inflation & ECB path.", "kw": ["ecb", "eurozone", "euro area", "bund", "germany"]},
    {"key": "France", "label": "France (ECB)", "cb": "ECB", "rate": "2.50%", "chg_1m": "0 bps", "note": "Under ECB policy rate; OAT spreads reflect fiscal & budget trajectory.", "kw": ["france", "french", "oat"]},
    {"key": "Italy", "label": "Italy (ECB)", "cb": "ECB", "rate": "2.50%", "chg_1m": "0 bps", "note": "Under ECB policy rate; BTP yields track sovereign spread & fiscal path.", "kw": ["italy", "italian", "btp"]},
    {"key": "United Kingdom", "label": "United Kingdom (BoE)", "cb": "BoE", "rate": "4.00%", "chg_1m": "0 bps", "note": "Gilts weigh UK services inflation, fiscal supply & BoE rate path.", "kw": ["uk", "u.k.", "britain", "boe", "gilt"]},
    {"key": "Japan", "label": "Japan (BoJ)", "cb": "BoJ", "rate": "1.25%", "chg_1m": "0 bps", "note": "JGBs track BoJ normalization, wage/CPI momentum & USD/JPY.", "kw": ["japan", "boj", "jgb", "yen"]},
    {"key": "Switzerland", "label": "Switzerland (SNB)", "cb": "SNB", "rate": "0.50%", "chg_1m": "0 bps", "note": "Low Swiss yields reflect CHF safe-haven demand & muted CPI.", "kw": ["switzerland", "swiss", "snb", "chf"]},
    {"key": "Canada", "label": "Canada (BoC)", "cb": "BoC", "rate": "3.25%", "chg_1m": "0 bps", "note": "GoC yields balance domestic growth/CPI against UST & oil.", "kw": ["canada", "canadian", "boc"]},
    {"key": "Australia", "label": "Australia (RBA)", "cb": "RBA", "rate": "4.85%", "chg_1m": "0 bps", "note": "ACGBs track sticky domestic inflation & RBA rate guidance.", "kw": ["australia", "australian", "rba"]},
    {"key": "India", "label": "India (RBI)", "cb": "RBI", "rate": "5.50%", "chg_1m": "0 bps", "note": "IGB 10Y weighs GDP/CPI prints, RBI repo stance, INR & FPI debt flows.", "kw": ["india", "indian", "rbi", "g-sec", "rupee"]},
]

# ------------------------------------------------------------------ Economic Calendar Rules
CAL_EXCLUDE_RE = re.compile(
    r"(n\.s\.a|continuing|4-week|private nonfarm|government payrolls|manufacturing payrolls|u6|real pce|"
    r"gdp price|gdp sales|dallas|trimmed|reverse repo|standing deposit|price index q/q|core pce price index m/m|"
    r"^pce price index m/m|^cpi m/m|^core cpi$|m3 money|monetary and credit|current account|"
    r"ism .*(prices|employment|new orders|inventories|backlog|deliveries))",
    re.I,
)

CAL_CORE = {
    "US": re.compile(
        r"(fomc (statement|minutes|economic projections|press conference)|^nonfarm payrolls$|"
        r"^unemployment rate$|^initial jobless claims$|jolts|^cpi y/y$|^core cpi (y/y|m/m)$|"
        r"^pce price index y/y$|^core pce price index y/y$|^gdp q/q$|pmi|^ism|"
        r"^retail sales m/m$|^ppi y/y$|note auction|bond auction|interest rate decision)",
        re.I,
    ),
    "INDIA": re.compile(
        r"(^cpi|^gdp|industrial production|^iip|pmi|trade balance|forex reserves|"
        r"foreign exchange reserves|cash reserve ratio|repo rate|interest rate decision)",
        re.I,
    ),
    "GCC": re.compile(r"(pmi|gdp|cpi|interest rate decision|policy rate|opec)", re.I),
}

CB_RATE_RE = re.compile(
    r"(interest rate decision|policy rate|bank rate|cash rate|refinancing rate|"
    r"funds rate|rate decision|repo rate|rate statement)",
    re.I,
)

CAL_NO_NUMERIC_ACTUAL_RE = re.compile(
    r"(statement|minutes|press conference|projections|speech|meeting)",
    re.I,
)

FF_CURRENCY_REGION = {
    "USD": "US",
    "EUR": "EURO",
    "GBP": "UK",
    "JPY": "JAPAN",
    "CHF": "SWITZERLAND",
    "CAD": "CANADA",
    "AUD": "AUSTRALIA",
    "CNY": "CHINA",
}

FF_URLS = [
    "https://nfs.faireconomy.media/ff_calendar_thisweek.json",
    "https://nfs.faireconomy.media/ff_calendar_nextweek.json",
]
