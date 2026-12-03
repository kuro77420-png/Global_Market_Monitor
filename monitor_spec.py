"""
Global Market Monitor - Single Source of Truth (monitor_spec.py)
Shared by news_engine.py, fetch_data.py, and seed_all.py.
"""
import re

# ------------------------------------------------------------------ Retention & Windows
MARKET_RETENTION_DAYS = 730     # 2 years in Fred_history.json & yf_history.json
WINDOW_RETENTION_DAYS = 92      # 3 months in news_history.json & bq_history.json
MARKET_LOOKBACK_DAYS = 14       # Incremental overlap window
NEWS_LOOKBACK_DAYS = 3          # Incremental RSS fetch window
DATA_NEWS_DAYS = 30             # Lean data.json news window (1M)
DATA_CAL_DAYS = 14              # Lean data.json calendar window (+/- 2W)
MAX_DATA_NEWS_ITEMS = 140       # Cap lean data.json news items


def _wb(*terms, cs=False):
    """Word-bounded alternation avoiding substring false positives (e.g., 'boe' in Boeing)."""
    pat = r"(?<![A-Za-z0-9])(?:" + "|".join(terms) + r")(?![A-Za-z0-9])"
    return re.compile(pat, 0 if cs else re.I)


# ------------------------------------------------------------------ FRED Series
FRED_GROUPS = {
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
        "United States": "DGS10",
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
    "credit": {
        "us_ig_oas": "BAMLC0A0CM",
        "us_aaa_oas": "BAMLC0A1CAAA",
        "us_aa_oas": "BAMLC0A2CAA",
        "us_a_oas": "BAMLC0A3CA",
        "us_bbb_oas": "BAMLC0A4CBBB",
        "us_hy_oas": "BAMLH0A0HYM2",
        "us_bb_oas": "BAMLH0A1HYBB",
        "us_b_oas": "BAMLH0A2HYB",
        "us_ccc_oas": "BAMLH0A3HYC",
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

CREDIT_OAS_LABELS = {
    "us_ig_oas": "US Corporate IG OAS",
    "us_aaa_oas": "US IG AAA OAS",
    "us_aa_oas": "US IG AA OAS",
    "us_a_oas": "US IG A OAS",
    "us_bbb_oas": "US IG BBB OAS",
    "us_hy_oas": "US High Yield OAS",
    "us_bb_oas": "US HY BB OAS",
    "us_b_oas": "US HY Single-B OAS",
    "us_ccc_oas": "US HY CCC & Lower OAS",
    "euro_hy_oas": "Euro High Yield OAS",
    "euro_em_corp_oas": "Euro EM Corporate Plus OAS",
    "em_corp_oas": "EM Corporate Plus OAS",
}

# ------------------------------------------------------------------ Yahoo Finance Assets
YF_ASSETS = {
    "equities": [
        ("^GSPC", "S&P 500", "N.AM"),
        ("^NDX", "Nasdaq 100", "N.AM"),
        ("^DJI", "Dow Jones Industrial Average", "N.AM"),
        ("^RUT", "Russell 2000", "N.AM"),
        ("^FTSE", "FTSE 100", "EURO"),
        ("^GDAXI", "DAX", "EURO"),
        ("^STOXX50E", "EURO STOXX 50", "EURO"),
        ("^NSEI", "Nifty 50", "APAC"),
        ("^BSESN", "S&P BSE Sensex", "APAC"),
        ("^N225", "Nikkei 225", "APAC"),
        ("^KS11", "KOSPI", "APAC"),
        ("^HSI", "Hang Seng", "APAC"),
        ("000001.SS", "Shanghai Composite", "APAC"),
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
        ("USDCNY=X", "USD/CNY", ""),
        ("USDINR=X", "USD/INR", ""),
    ],
}

# ------------------------------------------------------------------ News Taxonomy & Rules
NEWS_REGIONS = ["ALL", "N.AM", "MENA", "EURO", "APAC", "L.AM", "OTH"]
NEWS_TOPICS = ["ALL", "MACRO", "FICC", "RATC", "EQTY", "OTLK", "OTH"]

LEGACY_REGION_MAP = {
    "US": "N.AM", "NORTH AMERICA": "N.AM", "N.AM": "N.AM",
    "GCC": "MENA", "MIDDLE EAST": "MENA", "MENA": "MENA",
    "EUROPE": "EURO", "EU": "EURO", "UK": "EURO", "EURO": "EURO",
    "ASIA": "APAC", "INDIA": "APAC", "APAC": "APAC",
    "LATIN AMERICA": "L.AM", "LATAM": "L.AM", "L.AM": "L.AM", "S.AM": "L.AM",
    "GLOBAL": "OTH", "OTHER": "OTH", "OTHERS": "OTH", "OTH": "OTH",
}

LEGACY_TOPIC_MAP = {
    "RATES": "FICC", "CREDIT": "FICC", "FX": "FICC", "CURRENCY": "FICC",
    "COMMODITIES": "FICC", "COMMODITY": "FICC", "CMDTY": "FICC", "FICC": "FICC",
    "RATING": "RATC", "RATINGS": "RATC", "RATC": "RATC",
    "MACRO": "MACRO",
    "EQUITIES": "EQTY", "EQUITY": "EQTY", "EQTY": "EQTY",
    "OUTLOOK": "OTLK", "OTLK": "OTLK",
    "OTHER": "OTH", "OTHERS": "OTH", "OTH": "OTH",
}

EXCLUDE_TITLE_RE = _wb(
    "horoscope", "astrology", "celebrity", "bollywood", "hollywood", "cricket", "IPL", "football",
    "soccer", "recipe", "weight loss", "lottery", "coupon code", "promo code", "best stocks to buy",
    "meme coin", "airdrop", "penny stocks?", "price prediction", "technical analysis", "elliott wave",
    "top gainers", "top losers", "gold medal", "gold coast",
)

MACRO_FINANCE_RE = _wb(
    "fed", "fomc", "powell", "treasur(?:y|ies)", "yields?", "bonds?", "spreads?", "oas", "cds", "credit",
    "ratings?", "downgrades?", "upgrades?", "moody'?s", "fitch", "sukuk", "sovereign", "inflation", "cpi",
    "pce", "gdp", "pmi", "ism", "unemployment", "payrolls?", "rates?", "rbi", "ecb", "boe", "boj", "snb",
    "boc", "rba", "rbnz", "riksbank", "opec\\+?", "brent", "wti", "crude", "gold", "silver", "copper",
    "xau", "xag", "rupee", "inr", "dollar", "euro", "yen", "nifty", "sensex", "kospi", "s&p 500", "nasdaq",
    "stocks", "equities", "banks?", "liquidity", "repo", "g-sec", "bund", "gilts?", "jgbs?", "default",
    "issuance", "private credit", "fedwatch",
)

REGION_SIGNALS = {
    "N.AM": [
        (_wb("Fed", "FED", "FOMC", cs=True), 3),
        (_wb("Federal Reserve", "Powell", "Bank of Canada", "BoC", "Wall Street", "Dow Jones", "Nasdaq",
             "S&P 500", "Russell 2000", "Treasury yields?", "Treasuries", "Treasury auctions?"), 3),
        (_wb("US", "U\\.S\\.", cs=True), 2),
        (_wb("American", "Canada", "Canadian", "Washington", "Treasury", "Ottawa"), 2),
    ],
    "EURO": [
        (_wb("ECB", "Lagarde", "Bank of England", "BoE", "Bundesbank", "SNB", "Swiss National Bank",
             "Riksbank", "Norges Bank", "Eurozone", "euro area", "euro zone", "FTSE 100", "DAX"), 3),
        (_wb("UK", "U\\.K\\.", cs=True), 2),
        (_wb("Germany", "German", "Bunds?", "France", "French", "OATs?", "Italy", "Italian", "BTPs?", "Spain",
             "Britain", "British", "gilts?", "Swiss", "Switzerland", "Sweden", "Norway", "Europe", "European",
             "London", "STOXX"), 2),
        (_wb("euro"), 1),
    ],
    "APAC": [
        (_wb("RBI", "BoJ", "PBoC", "RBA", "RBNZ", "Bank of Japan", "Reserve Bank of (?:India|Australia|New Zealand)",
             "Nifty", "Sensex", "Nikkei", "KOSPI", "Hang Seng", "G-Sec"), 3),
        (_wb("India", "Indian", "rupee", "Mumbai", "Japan", "Japanese", "JGBs?", "yen", "China", "Chinese",
             "yuan", "Korea", "Korean", "Hong Kong", "Australia", "Australian", "New Zealand", "Singapore",
             "Taiwan", "Asia", "Asian", "MCX"), 2),
    ],
    "MENA": [
        (_wb("Saudi", "Aramco", "UAE", "Dubai", "Abu Dhabi", "Qatar", "Kuwait", "Oman", "Bahrain", "GCC",
             "Tadawul"), 3),
        (_wb("Iran", "Iranian", "Israel", "Gaza", "Egypt", "Egyptian", "Middle East"), 2),
        (_wb("Hormuz", "OPEC\\+?"), 1),
    ],
    "L.AM": [
        (_wb("Banxico", "Bovespa", "Brazil", "Brazilian", "Mexico", "Mexican", "Argentina", "Chile",
             "Colombia", "Peru", "Latin America", "LatAm"), 3),
    ],
}

THEME_SIGNALS = {
    "UST": [
        (_wb("Treasur(?:y|ies) (?:yields?|curve|auctions?|notes?|bonds?|market|selloff|rally|bills?)",
             "Treasuries", "T-bills?"), 3),
        (_wb("(?:2|5|10|30)[- ]year (?:yields?|notes?|bonds?|Treasur\\w+)", "yield curve", "term premium",
             "bond yields?", "bear (?:steepen|flatten)\\w*", "bull (?:steepen|flatten)\\w*"), 2),
    ],
    "FED": [
        (_wb("Fed", "FED", "FOMC", cs=True), 3),
        (_wb("Federal Reserve", "Fed (?:officials?|governors?|chair|minutes)", "FedWatch", "dot plot",
             "fed funds"), 3),
        (_wb("rate (?:cuts?|hikes?)", "interest[- ]rate (?:cuts?|path|expectations)", "rate expectations",
             "Powell", "Waller", "Bowman"), 2),
    ],
    "G10": [
        (_wb("ECB", "Lagarde", "Bank of England", "BoE", "Bank of Japan", "BoJ", "Ueda", "SNB",
             "Swiss National Bank", "Bank of Canada", "BoC", "Macklem", "RBA", "Reserve Bank of Australia",
             "RBNZ", "Riksbank", "Norges Bank", "Bundesbank"), 3),
        (_wb("gilts?", "Bunds?", "JGBs?", "BTPs?", "OATs?"), 2),
    ],
    "CMDTY": [
        (_wb("Brent", "WTI", "crude", "oil prices?", "OPEC\\+?", "natural gas", "gold", "silver", "copper",
             "XAU", "XAG", "bullion", "gold prices?"), 3),
        (_wb("Hormuz"), 1),
    ],
    "EQTY": [
        (_wb("stock market", "Wall Street", "S&P 500", "Nasdaq", "Dow Jones", "Nifty", "Sensex", "Nikkei",
             "KOSPI", "Hang Seng", "DAX", "FTSE 100", "STOXX", "Shanghai Composite", "Russell 2000"), 3),
        (_wb("stocks", "equities", "equity markets?", "indices", "indexes"), 2),
    ],
    "FX": [
        (_wb("DXY", "dollar index", "greenback", "forex", "USD/(?:INR|JPY|CNY|CHF)", "EUR/USD", "GBP/USD",
             "(?:US|U\\.S\\.) dollar", "dollar (?:rises?|falls?|slips?|gains?|weakens?|strengthens?|jumps?)",
             "euro (?:falls?|rises?|slips?|gains?|weakens?|strengthens?)", "yen", "rupee", "sterling",
             "Swiss franc"), 3),
    ],
    "CREDIT": [
        (_wb("credit spreads?", "high[- ]yield", "investment[- ]grade", "private credit", "leveraged loans?",
             "junk bonds?", "sukuk", "corporate bonds?", "bond (?:sale|issuance)", "debt issuance"), 3),
        (_wb("defaults?", "restructuring"), 1),
    ],
    "MACRO": [
        (_wb("CPI", "PCE", "inflation", "GDP", "PMI", "ISM", "unemployment", "payrolls?", "nonfarm",
             "jobless claims", "JOLTS", "job openings", "retail sales", "PPI", "jobs (?:report|data)"), 3),
        (_wb("budget deficit", "fiscal deficit", "trade deficit", "current account"), 2),
    ],
}

THEME_TOPIC = {
    "UST": "FICC", "FED": "FICC", "G10": "FICC", "CMDTY": "FICC",
    "FX": "FICC", "CREDIT": "FICC", "MACRO": "MACRO", "EQTY": "EQTY",
}

# Rating agency names + credit/rating action words (explicitly excluding stock-analyst noise)
RATING_AGENCY_RE = _wb(
    "Moody'?s(?! Analytics)", "Fitch(?: Ratings)?", "S&P Global Ratings", "S&P Global",
    "S&P Ratings", "DBRS(?: Morningstar)?", "KBRA", "Scope Ratings", "CRISIL", "ICRA",
    "CARE Ratings", "JCR", "R&I", "Tassnief",
)
RATING_CONTEXT_WORDS_RE = _wb(
    "downgrad\\w*", "upgrad\\w*", "affirm\\w*", "rating(?:s| action| watch)?",
    "outlook (?:to )?(?:negative|positive|stable)", "(?:negative|positive|stable) outlook",
    "credit watch", "sovereign", "issuer", "junk", "investment[- ]grade", "sukuk", "bonds?",
    "issuance", "default", "cuts? (?:\\w+ )?to", "raises? (?:\\w+ )?to",
)
ANALYST_NOISE_RE = _wb(
    "price targets?", "buy rating", "sell rating", "hold rating", "overweight",
    "underweight", "outperform", "stock upgrade", "stock downgrade",
)

OUTLOOK_REPORT_RE = _wb(
    "(?:global|macro|fixed[- ]income|credit|rate|market|economic|annual|mid-year) outlook",
    "20\\d\\d outlook", "research (?:report|note)", "house view", "strategists (?:see|expect|forecast)",
)

BANK_KEYS = {
    "ECB": _wb("ECB", "Lagarde"),
    "BoE": _wb("Bank of England", "BoE"),
    "BoJ": _wb("Bank of Japan", "BoJ", "Ueda"),
    "SNB": _wb("SNB", "Swiss National Bank"),
    "BoC": _wb("Bank of Canada", "BoC", "Macklem"),
    "RBA": _wb("RBA", "Reserve Bank of Australia"),
    "RBNZ": _wb("RBNZ"),
    "Riksbank": _wb("Riksbank"),
    "Norges": _wb("Norges Bank"),
    "RBI": _wb("RBI", "Reserve Bank of India"),
}

COMMODITY_KEYS = {
    "Oil": _wb("Brent", "WTI", "crude", "oil prices?", "OPEC\\+?"),
    "Gold": _wb("gold", "XAU", "bullion"),
    "Silver": _wb("silver", "XAG"),
    "Copper": _wb("copper"),
    "Nat Gas": _wb("natural gas"),
}

NEWS_QUERIES = [
    ("N.AM", "FICC", '(Treasury yields OR "Treasury auction" OR "yield curve" OR "10-year yield") when:3d'),
    ("N.AM", "FICC", '(Fed OR FOMC OR FedWatch OR "rate cut" OR "rate hike" OR "Fed officials") when:3d'),
    ("N.AM", "MACRO", '(US OR "U.S.") (CPI OR PCE OR payrolls OR GDP OR PMI OR ISM OR "jobless claims" OR JOLTS) when:3d'),
    ("N.AM", "FICC", '("investment grade" OR "high yield" OR "private credit" OR "credit spreads") (US OR corporate) when:3d'),
    ("EURO", "FICC", '(ECB OR "Bank of England" OR SNB OR Bund OR gilt OR BTP) (yields OR rate OR inflation OR spreads) when:3d'),
    ("EURO", "FICC", '(Riksbank OR "Norges Bank" OR Bundesbank OR Lagarde) (rate OR decision OR outlook) when:3d'),
    ("APAC", "FICC", '(RBI OR "G-Sec" OR "10-year bond" OR rupee OR repo) India when:3d'),
    ("APAC", "FICC", '(BoJ OR JGB OR PBoC OR yuan OR yen OR RBA OR RBNZ) (yields OR rate OR inflation OR bond) when:3d'),
    ("N.AM", "FICC", '("Bank of Canada" OR BoC OR Macklem) (rate OR decision OR inflation) when:3d'),
    ("MENA", "FICC", '(Saudi OR UAE OR Qatar OR Kuwait OR Oman OR Bahrain OR GCC) (sukuk OR "bond sale" OR "debt issuance" OR yields) when:3d'),
    ("L.AM", "MACRO", '(Brazil OR Mexico OR Chile OR Colombia OR Banxico) (rate OR inflation OR bond OR peso) when:3d'),
    ("OTH", "FICC", '(Brent OR WTI OR OPEC OR "oil prices") (price OR rally OR slump OR output) when:3d'),
    ("OTH", "FICC", '(gold OR silver OR copper OR XAU OR XAG OR bullion) (price OR rally OR slump OR record) when:3d'),
    ("OTH", "RATC", '("sovereign rating" OR "credit rating" OR Moody\'s OR Fitch OR "S&P Global Ratings" OR DBRS OR CRISIL) (downgrade OR upgrade OR outlook OR affirmed) when:3d'),
    ("N.AM", "EQTY", '("Wall Street" OR "S&P 500" OR Nasdaq OR "Dow Jones") (stocks OR close OR rally OR selloff) when:3d'),
    ("APAC", "EQTY", '(Nifty OR Sensex OR Nikkei OR KOSPI OR "Hang Seng") (stocks OR close OR rally OR selloff) when:3d'),
    ("EURO", "EQTY", '(STOXX OR DAX OR "FTSE 100") (stocks OR close OR rally OR selloff) when:3d'),
    ("OTH", "OTLK", '("global outlook" OR "macro outlook" OR "fixed income outlook" OR "credit outlook" OR "2027 outlook") (bonds OR yields OR Fed OR RBI) when:3d'),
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

POLICY_REGISTRY = [
    {"key": "United States", "label": "United States (Fed)", "cb": "Fed", "rate": "3.75–4.00%", "chg_1m": "0 bps", "note": "Daily 10Y UST (FRED DGS10); tracks Fed rate path, inflation & Treasury supply.", "kw": ["fed", "fomc", "powell", "treasury", "10-year"]},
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