import datetime
import hashlib
import html
import json
import os
import random
import re
import time
from dataclasses import dataclass
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse
from zoneinfo import ZoneInfo

import requests

IST = ZoneInfo("Asia/Kolkata")
UTC = ZoneInfo("UTC")

GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
GEMINI_URL = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
FIXED_TRIAGE_BATCHES = 10
TRIAGE_BATCH_SIZE = 15
TRIAGE_MAX_OUTPUT_TOKENS = 3800
BATCH_SLEEP_SEC = 3.5
MIN_KEEP_IMPORTANCE = 2
SCHEMA_VERSION = 7

WINDOW_RETENTION_DAYS = 45
FETCH_MERGE_LOOKBACK_DAYS = 10
MARKET_MERGE_WINDOW_SEC = 24 * 3600
MAX_RELATED_SOURCES = 4
MAX_SAME_DAY_PER_CLUSTER = 2
MAX_SAME_DAY_PER_CLUSTER_HI = 4
SIM_THRESHOLD = 0.60
REJECT_SIM_THRESHOLD = 0.72
DEDUPE_WINDOW_SEC = 72 * 3600
PENDING_EXPIRE_HOURS = 72
PENDING_MAX_TRIES = 6
PENDING_MAX = 600
REJECT_LOG_DAYS = 7
REJECT_LOG_MAX = 2500
RECENT_TITLES_FOR_TRIAGE = 30

REGIONS = ["NTAM", "LTAM", "MENA", "EURO", "APAC", "OTH"]
REGION_LABELS = {
    "NTAM": "North America",
    "LTAM": "Latin America",
    "MENA": "Middle East & North Africa",
    "EURO": "Europe",
    "APAC": "Asia & Pacific",
    "OTH": "Other / Global",
}

TOPICS = ["ALL", "MACRO", "RATE", "BOND", "CRCY", "CMDY", "CRED", "EQTY", "OTLK", "OTH"]
FEED_TOPICS = ["MACRO", "RATE", "BOND", "CRCY", "CMDY", "CRED", "EQTY", "OTLK", "OTH"]
MARKET_MOVE_TOPICS = {"RATE", "BOND", "CRCY", "CMDY", "EQTY"}
TIER_STRICT_TOPICS = {"MACRO", "RATE", "BOND", "CRCY", "EQTY"}

TOPIC_LABELS = {
    "ALL": "All Topics",
    "MACRO": "Inflation, Growth, Labour, PMI, Trade & Fiscal",
    "RATE": "Central Bank Decisions, Guidance & Policy Rates",
    "BOND": "Sovereign/MENA Issuance, Yields, Curve, Spreads, CDS & Repo",
    "CRCY": "FX Moves, Intervention, Reserves & Forecasts",
    "CMDY": "Global Commodities & MCX Gold/Silver",
    "CRED": "Ratings, Agency Research, Defaults & Distress",
    "EQTY": "Equity Indices & Market Structure",
    "OTLK": "Global, Sector & Country Outlooks",
    "OTH": "Geopolitics, Wars, Elections & Sanctions/Tariffs",
}

TAGS = [
    "Policy Rate", "Yields", "Curve", "Spreads", "CDS", "Sukuk/Issuance", "Repo/Funding",
    "FX", "Reserves",
    "Oil", "Gas", "Gold", "Silver", "Copper", "MCX",
    "Inflation", "Growth", "Labour", "PMI", "Trade", "Fiscal",
    "Sovereign Rating", "Corp Rating", "Default/Distress", "Bank",
    "Index", "War", "Election", "Sanctions/Trade", "Outlook",
]


@dataclass(frozen=True)
class Country:
    code: str
    name: str
    region: str
    tier: str
    cb: str
    rx: re.Pattern
    rx_cs: re.Pattern | None = None


def _c(code, name, region, tier, cb, pattern, cs=None):
    return Country(
        code, name, region, tier, cb,
        re.compile(r"\b(?:" + pattern + r")\b", re.I),
        re.compile(cs) if cs else None,
    )


COUNTRIES: list[Country] = [
    _c("US", "United States", "NTAM", "1", "Fed",
       r"u\.s\.|united states|american|fed|fomc|federal reserve|powell|warsh|treasur(?:y|ies)|wall street|s&p 500|nasdaq|dow jones|white house|washington",
       r"\bUS\b"),
    _c("EU", "Euro Area", "EURO", "2", "ECB",
       r"ecb|european central bank|lagarde|euro\s*area|eurozone|euro-zone|eurostat|european commission|euro\s*stoxx|eu",
       r"\b(?:EU|ECB)\b"),
    _c("GB", "United Kingdom", "EURO", "2", "BoE",
       r"u\.k\.|britain|british|united kingdom|bank of england|boe|gilts?|sterling|ftse 100|downing street|england",
       r"\bUK\b"),
    _c("IN", "India", "APAC", "2", "RBI",
       r"india|indian|rbi|reserve bank of india|rupee|nifty|sensex|mumbai|g-sec|mcx|new delhi|sebi"),
    _c("AE", "United Arab Emirates", "MENA", "2", "CBUAE",
       r"uae|united arab emirates|emirates|dubai|abu dhabi|cbuae|adnoc|adx|dfm"),
    _c("SA", "Saudi Arabia", "MENA", "2", "SAMA",
       r"saudi|saudi arabia|riyadh|sama|tadawul|aramco|saudi central bank"),
    _c("QA", "Qatar", "MENA", "2", "QCB", r"qatar|qatari|doha|qatarenergy|qia"),
    _c("KW", "Kuwait", "MENA", "2", "CBK", r"kuwait|kuwaiti"),
    _c("OM", "Oman", "MENA", "2", "CBO", r"oman|omani|muscat"),
    _c("BH", "Bahrain", "MENA", "2", "CBB", r"bahrain|bahraini|manama"),
    _c("CA", "Canada", "NTAM", "3", "BoC", r"canada|canadian|bank of canada|boc|macklem|loonie|toronto|tsx|ottawa"),
    _c("AU", "Australia", "APAC", "3", "RBA", r"australia|australian|rba|reserve bank of australia|aussie|asx|sydney|canberra"),
    _c("CN", "China", "APAC", "3", "PBoC", r"china|chinese|pboc|people's bank of china|yuan|renminbi|rmb|beijing|shanghai|csi 300|shenzhen"),
    _c("JP", "Japan", "APAC", "3", "BoJ", r"japan|japanese|boj|bank of japan|jgbs?|yen|nikkei|tokyo|topix|ueda"),
    _c("NZ", "New Zealand", "APAC", "3", "RBNZ", r"new zealand|rbnz|kiwi|nzd|wellington"),
    _c("CH", "Switzerland", "EURO", "3", "SNB", r"switzerland|swiss|snb|zurich|swiss national bank|swiss franc"),
    _c("DE", "Germany", "EURO", "3", "ECB", r"germany|german|bund|bunds|bundesbank|dax|berlin|bundestag"),
    _c("ES", "Spain", "EURO", "3", "ECB", r"spain|spanish|ibex|madrid"),
    _c("FR", "France", "EURO", "3", "ECB", r"france|french|oat|paris|cac 40|banque de france|élysée|elysee"),
    _c("IT", "Italy", "EURO", "3", "ECB", r"italy|italian|btp|rome|ftse mib|banca d'italia"),
    _c("NO", "Norway", "EURO", "3", "Norges Bank", r"norway|norwegian|norges bank|krone|oslo"),
    _c("SE", "Sweden", "EURO", "3", "Riksbank", r"sweden|swedish|riksbank|krona|stockholm"),
    _c("KR", "South Korea", "APAC", "3", "BoK", r"south korea|south korean|korea|korean|bank of korea|kospi|seoul"),
    _c("BR", "Brazil", "LTAM", "3", "BCB", r"brazil|brazilian|bcb|banco central do brasil|selic|bovespa|ibovespa|brasilia|brazilian real", r"\bBRL\b"),
    _c("MX", "Mexico", "LTAM", "3", "Banxico", r"mexico|mexican|banxico|mexican peso"),
    _c("EG", "Egypt", "MENA", "3", "CBE", r"egypt|egyptian|cairo|egyptian pound"),
    _c("TR", "Turkey", "MENA", "3", "CBRT", r"turkey|türkiye|turkiye|turkish|lira|cbrt|istanbul|ankara"),
    _c("IR", "Iran", "MENA", "G", "-", r"iran|iranian|tehran|hormuz|strait of hormuz|houthis?|red sea"),
    _c("RU", "Russia", "EURO", "G", "CBR", r"russia|russian|kremlin|moscow|ruble"),
    _c("UA", "Ukraine", "EURO", "G", "NBU", r"ukraine|ukrainian|kyiv|kiev"),
]

COUNTRY_BY_CODE = {c.code: c for c in COUNTRIES}
TIER_1_2_CODES = {c.code for c in COUNTRIES if c.tier in ("1", "2")}
TIERED_COUNTRY_CODES = {c.code for c in COUNTRIES if c.tier in ("1", "2", "3")}
EURO_MEMBER_CODES = {"DE", "FR", "IT", "ES"}
SPECIAL_CODES = {"GLOBAL", "OTHER"}
VALID_COUNTRY_CODES = set(COUNTRY_BY_CODE) | SPECIAL_CODES
CB_BY_CODE = {c.code: c.cb for c in COUNTRIES}

SOURCE_TIER_RULES = [
    (1,
     ["reuters", "bloomberg", "financial times", "ft.com", "wall street journal", "wsj", "cnbc",
      "federal reserve", "european central bank", "reserve bank of india", "bank of england",
      "bank of japan", "u.s. treasury", "moody", "fitch", "s&p global", "associated press",
      "marketwatch", "barron", "economist", "imf", "bank for international settlements", "world bank",
      "oecd", "european commission", "bank of canada", "reserve bank of australia", "people's bank of china",
      "saudi central bank", "central bank of the uae", "pib india"],
     ["reuters.com", "bloomberg.com", "ft.com", "wsj.com", "cnbc.com", "apnews.com", "economist.com",
      "marketwatch.com", "barrons.com", "federalreserve.gov", "ecb.europa.eu", "rbi.org.in", "bankofengland.co.uk",
      "boj.or.jp", "treasury.gov", "imf.org", "bis.org", "worldbank.org", "moodys.com", "fitchratings.com",
      "spglobal.com", "oecd.org", "ec.europa.eu", "bankofcanada.ca", "rba.gov.au", "pbc.gov.cn",
      "sama.gov.sa", "centralbank.ae", "pib.gov.in"]),
    (2,
     ["economic times", "business standard", "mint", "livemint", "moneycontrol", "hindu businessline",
      "financial express", "ndtv profit", "arab news", "zawya", "the national", "gulf news",
      "argaam", "al arabiya", "asharq", "khaleej times", "gulf times", "times of oman",
      "nikkei", "south china morning post", "scmp", "caixin", "the guardian", "investing.com",
      "fxstreet", "yahoo finance", "forbes", "axios", "politico", "fortune", "kitco", "oilprice",
      "le monde", "il sole 24 ore", "financial post"],
     ["economictimes.indiatimes.com", "business-standard.com", "livemint.com", "moneycontrol.com",
      "thehindubusinessline.com", "financialexpress.com", "ndtvprofit.com", "arabnews.com",
      "zawya.com", "thenationalnews.com", "gulfnews.com", "argaam.com", "alarabiya.net", "asharq.com",
      "nikkei.com", "scmp.com", "caixinglobal.com", "theguardian.com", "investing.com", "fxstreet.com",
      "finance.yahoo.com", "forbes.com", "axios.com", "politico.com", "fortune.com", "kitco.com",
      "oilprice.com", "lemonde.fr", "ilsole24ore.com", "financialpost.com"]),
]

SOURCE_BLOCK = [
    "tmgm", "pocketoption", "exness", "fxpro", "iforex", "xm.com", "stockhouse", "benzinga", "motley fool",
    "seeking alpha", "zerohedge", "tipranks", "marketbeat", "stocktwits", "pinterest", "youtube", "reddit",
    "medium.com", "tradingview", "traders union", "tradersunion", "moomoo", "invezz", "biggo", "ceo magazyn",
    "ig.com", "beincrypto", "coindesk", "cointelegraph", "fxempire", "dailyforex", "forex.com", "cmcmarkets",
    "capital.com", "plus500", "tickmill", "octafx", "roboforex", "fbs.com", "etoro", "binance", "kucoin",
    "coinmarketcap", "globenewswire", "prnewswire", "businesswire", "einpresswire", "openpr", "accesswire",
    "fool.com", "seekingalpha.com", "benzinga.com", "zerohedge.com", "investorplace.com", "247wallst",
    "gurufocus", "simplywall.st", "stockstory", "wallstreetpit", "forexlive", "babypips", "ua.news",
]

EXCLUDE_TITLE_RE = re.compile(
    r"\b(horoscope|astrology|celebrity|bollywood|hollywood|cricket|ipl|football|soccer|recipe|weight loss|"
    r"lottery|coupon code|promo code|best stocks to buy|stocks? to buy|meme coin|airdrop|penny stocks?|"
    r"price prediction|price forecast|technical analysis|elliott wave|top gainers|top losers|gold medal|"
    r"gold coast|bond price and quote|share price|stock price today|how to buy|sponsored|webinar|"
    r"bitcoin|ethereum|crypto(?:currency|currencies)?|altcoins?|solana|xrp|dogecoin|memecoin|nft)\b",
    re.I,
)

RETAIL_BULLION_RE = re.compile(
    r"\b(?:(?:gold|silver)\s+(?:rates?|prices?)\s+today|(?:18|22|24)[- ]?(?:k|kt|karat|carat)|"
    r"per\s+10\s*g(?:rams?)?|10\s*grams?|jewell?ery|bullion\s+rates?)\b",
    re.I,
)

STRUCTURED_NOISE_RE = re.compile(
    r"\b(?:rmbs|cmbs|abs|clos?|trust series|servicer|receipts|mortgage trust|auto (?:loan|receivables)|"
    r"student loan|hospital|health(?:care)?|university|college|school district|county|"
    r"municipal|muni|housing authority|cooperative|senior living|nursing|annuity insurer|heloc|lease trust)\b",
    re.I,
)
SOV_BANK_RE = re.compile(r"\b(?:sovereign|government|republic|kingdom|emirate|country|nation|central bank)\b", re.I)
MCX_RE = re.compile(r"\b(?:mcx|multi commodity exchange)\b", re.I)

ALLOWED_RATING_AGENCY_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:S&P Global Ratings|S&P Ratings|"
    r"S&P(?!\s*(?:500|400|600|/|index|indices|futures|e-?mini|\d)|\s+Global\s+(?:PMI|Market Intelligence|Commodity|Platts|Mobility))|"
    r"Moody'?s(?! Analytics)|Fitch(?: Ratings| Solutions)?)(?![A-Za-z0-9])",
    re.I,
)
RATING_STRONG_RE = re.compile(
    r"\b(?:downgrad\w*|upgrad\w*|affirm\w*|rating(?:s| action| watch| report)?|"
    r"outlook\s+(?:to\s+)?(?:negative|positive|stable)|(?:negative|positive|stable)\s+outlook|"
    r"credit\s*(?:watch|research|opinion|profile|metrics)|rating\s+agenc(?:y|ies)|"
    r"sector\s+outlook|special\s+report|junk|investment[- ]grade)\b",
    re.I,
)
RATING_CHANGE_RE = re.compile(
    r"\b(?:downgrad\w*|upgrad\w*|affirm\w*|outlook|credit\s*watch|rating\s+watch|revises?|assigns?|withdraws?|"
    r"cuts?|raises?|lowers?)\b",
    re.I,
)
AGENCY_RESEARCH_RE = re.compile(
    r"\b(?:outlook|report|research|commentary|says|expects?|forecasts?|warns?|sees|projects?|survey|review|study|"
    r"sector|credit\s+metrics|credit\s+profile)\b",
    re.I,
)
SOVEREIGN_HINT_RE = re.compile(
    r"\b(?:sovereign|government|republic|kingdom|emirate|country|nation|long-term foreign[- ]currency|"
    r"foreign[- ]currency (?:issuer )?(?:default )?rating|idr|country ceiling)\b",
    re.I,
)
GCC_CODES = {"SA", "AE", "QA", "KW", "OM", "BH"}

GCC_BANK_RE = re.compile(
    r"\b(?:"
    r"bank|banks|banking|islamic\s+bank|"
    # UAE
    r"fab|first\s+abu\s+dhabi|enbd|emirates\s+nbd|adcb|dib|mashreq|cbd|commercial\s+bank\s+of\s+dubai|rakbank|sib|sharjah\s+islamic|ajman\s+bank|"
    # Saudi Arabia
    r"snb|saudi\s+national|al\s+rajhi|riyad\s+bank|bsf|banque\s+saudi\s+fransi|anb|arab\s+national|sabb|alinma|saib|saudi\s+investment|bank\s+aljazira|"
    # Qatar
    r"qnb|qatar\s+national|cbq|commercial\s+bank\s+of\s+qatar|qib|qatar\s+islamic|masraf\s+al\s+rayan|dukhan\s+bank|doha\s+bank|"
    # Kuwait
    r"nbk|national\s+bank\s+of\s+kuwait|kfh|kuwait\s+finance\s+house|burgan|gulf\s+bank|boubyan|warba\s+bank|abk|ahli\s+united|"
    # Oman
    r"bank\s+muscat|bank\s+dhofar|nbo|national\s+bank\s+of\s+oman|ahlibank|sohar\s+international|bank\s+nizwa|"
    # Bahrain
    r"aub|nbb|national\s+bank\s+of\s+bahrain|bbk|gfh|al\s+baraka|arab\s+banking\s+corporation|bank\s+abc"
    r")\b",
    re.I,
)

CORP_SUFFIX_RE = re.compile(
    r"\b(?:inc|ltd|llc|corp(?:oration)?|plc|holdings?|group|company|bank|bancorp|insurance|insurer|n\.?v|ag|"
    r"trust|fund|airlines?|energy|petroleum|oil|gas|telecom|utility|utilities|steel|cement|properties)\b",
    re.I,
)
ANALYST_NOISE_RE = re.compile(
    r"\b(?:price targets?|buy rating|sell rating|hold rating|overweight|underweight|outperform|stock upgrade|stock downgrade)\b",
    re.I,
)
CREDIT_EVENT_RE = re.compile(
    r"\b(?:default(?:s|ed|ing)?|bankrupt\w*|insolven\w*|restructur\w+|debt (?:crisis|distress)|distressed debt|"
    r"missed (?:a )?(?:coupon|payment)|haircut|bank (?:failure|run|collapse|rescue|bailout)|credit event|bailout|"
    r"chapter 11)\b",
    re.I,
)
OUTLOOK_RE = re.compile(
    r"\b(?:global|macro|fixed[- ]income|credit|rate|market|economic|annual|mid-year)\s+outlook|20\d\d\s+outlook|"
    r"research\s+(?:report|note)|house\s+view|strategists\s+(?:see|expect|forecast)\b|world economic outlook",
    re.I,
)
SUB_BB_RATING_RE = re.compile(
    r"(?i:\b(?:to|at|from|rated|rating|affirms?|affirmed|assigns?|assigned|cuts?|lowers?|raises?|"
    r"upgrades?|downgrades?|withdraws?)\s+(?:its\s+|the\s+)?['\"\u2018\u201c]?(?:long-term\s+)?)"
    r"(?:B\+|B-|B|B1|B2|B3|CCC\+|CCC-|CCC|CC|SD|RD|Caa1|Caa2|Caa3|Ca)(?![A-Za-z0-9+\-])"
)
INVESTABLE_RATING_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:BB[+-]?|BBB[+-]?|AA[+-]?|AAA|A[+-]|Ba[1-3]|Baa[1-3]|Aa[1-3]|Aaa|A[1-3])(?![A-Za-z0-9+\-])"
)

MACRO_FINANCE_RE = re.compile(
    r"\b(fed|fomc|powell|warsh|treasur(?:y|ies)|yields?|curve|bonds?|spreads?|oas|cds|credit default|"
    r"credit|ratings?|downgrades?|upgrades?|moody'?s|fitch|s&p|sukuk|sovereign|inflation|disinflation|"
    r"stagflation|cpi|pce|gdp|pmi|ism|unemployment|payrolls?|wage growth|consumer spending|slowdown|recession|"
    r"rates?|rbi|ecb|boe|boj|snb|boc|rba|rbnz|riksbank|sama|cbuae|qcb|cbk|cbo|cbb|"
    r"opec\+?|brent|wti|crude|oil|gold|silver|copper|natural gas|xau|xag|mcx|rupee|inr|dollar|euro|yen|nifty|"
    r"sensex|kospi|s&p 500|nasdaq|stocks|equities|banks?|liquidity|repo|g-sec|bund|gilts?|jgbs?|default|issuance|"
    r"central bank|monetary|fiscal|budget|imf|world bank|outlook|tariffs?|sanctions?)\b",
    re.I,
)
GEO_RE = re.compile(
    r"\b(war|ceasefire|cease-fire|sanctions?|tariffs?|embargo|invasion|missile|strike|attack|escalat\w+|"
    r"election|coalition|referendum|coup|government collapse|trade deal|trade war|hormuz|red sea|shutdown)\b",
    re.I,
)

BANK_KEYS = {
    "ECB": re.compile(r"\b(?:ECB|Lagarde)\b", re.I),
    "BoE": re.compile(r"\b(?:Bank of England|BoE)\b", re.I),
    "BoJ": re.compile(r"\b(?:Bank of Japan|BoJ|Ueda)\b", re.I),
    "SNB": re.compile(r"\b(?:SNB|Swiss National Bank)\b", re.I),
    "BoC": re.compile(r"\b(?:Bank of Canada|BoC|Macklem)\b", re.I),
    "RBA": re.compile(r"\b(?:RBA|Reserve Bank of Australia)\b", re.I),
    "RBNZ": re.compile(r"\bRBNZ\b", re.I),
    "Riksbank": re.compile(r"\bRiksbank\b", re.I),
    "Norges": re.compile(r"\bNorges Bank\b", re.I),
    "RBI": re.compile(r"\b(?:RBI|Reserve Bank of India)\b", re.I),
    "Fed": re.compile(r"\b(?:Federal Reserve|FOMC|the Fed)\b", re.I),
    "SAMA": re.compile(r"\b(?:SAMA|Saudi Central Bank)\b", re.I),
    "CBUAE": re.compile(r"\b(?:CBUAE|UAE Central Bank)\b", re.I),
}
COMMODITY_KEYS = {
    "Oil": re.compile(r"\b(?:Brent|WTI|crude|oil|OPEC\+?)\b", re.I),
    "Gold": re.compile(r"\b(?:gold|XAU|bullion|MCX\s+gold)\b", re.I),
    "Silver": re.compile(r"\b(?:silver|XAG|MCX\s+silver)\b", re.I),
    "Copper": re.compile(r"\bcopper\b", re.I),
    "Nat Gas": re.compile(r"\bnatural gas\b", re.I),
}
TAG_RULES = [
    ("Policy Rate", re.compile(r"\b(?:rate\s+(?:cut|hike|decision|hold|path)s?|policy\s+rates?|repo\s+rate|interest\s+rates?|fomc|mpc|monetary\s+policy|central\s+bank)\b", re.I)),
    ("CDS", re.compile(r"\b(?:cds|credit default swaps?)\b", re.I)),
    ("Spreads", re.compile(r"\b(?:cds|credit default swaps?|credit spreads?|oas|yield spread|sovereign spread|corporate spread|gcc spreads?)\b", re.I)),
    ("Curve", re.compile(r"\b(?:yield curve|curve flattening|curve steepening|2s10s|2s/10s)\b", re.I)),
    ("Yields", re.compile(r"\b(?:yields?|treasur(?:y|ies)|bunds?|gilts?|jgbs?|g-sec|auctions?)\b", re.I)),
    ("Sukuk/Issuance", re.compile(r"\b(?:sukuk|bond sale|issuance|eurobonds?|debt sale|panda bond)\b", re.I)),
    ("Repo/Funding", re.compile(r"\b(?:repo|sofr|funding|liquidity)\b", re.I)),
    ("Sovereign Rating", re.compile(r"\bsovereign\b.*\b(?:rating|downgrad\w*|upgrad\w*|outlook|affirm\w*)\b", re.I)),
    ("Corp Rating", re.compile(r"\b(?:moody'?s|fitch|s&p)\b.*\b(?:downgrad\w*|upgrad\w*|affirm\w*|outlook|rating)\b", re.I)),
    ("Default/Distress", CREDIT_EVENT_RE),
    ("Inflation", re.compile(r"\b(?:inflation|disinflation|stagflation|cpi|pce|ppi)\b", re.I)),
    ("Labour", re.compile(r"\b(?:payrolls?|unemployment|jobless|jobs report|employment|labou?r market|wage growth)\b", re.I)),
    ("Growth", re.compile(r"\b(?:gdp|recession|economic growth|slowdown|consumer spending|soft landing)\b", re.I)),
    ("PMI", re.compile(r"\b(?:pmi|ism)\b", re.I)),
    ("Trade", re.compile(r"\b(?:trade balance|trade deficit|trade surplus|exports|imports|current account)\b", re.I)),
    ("Fiscal", re.compile(r"\b(?:budget|fiscal|deficit|debt ceiling|stimulus|public debt|government spending)\b", re.I)),
    ("MCX", MCX_RE),
    ("Oil", re.compile(r"\b(?:brent|wti|crude|opec\+?|oil)\b", re.I)),
    ("Gas", re.compile(r"\b(?:natural gas|lng)\b", re.I)),
    ("Gold", re.compile(r"\b(?:gold|xau|bullion)\b", re.I)),
    ("Silver", re.compile(r"\b(?:silver|xag)\b", re.I)),
    ("Copper", re.compile(r"\bcopper\b", re.I)),
    ("Reserves", re.compile(r"\b(?:forex reserves|fx reserves|foreign exchange reserves)\b", re.I)),
    ("FX", re.compile(r"\b(?:dollar|dxy|euro|yen|rupee|yuan|pound|sterling|franc|peso|riyal|dirham|currency|currencies|fx|forex)\b", re.I)),
    ("Index", re.compile(r"\b(?:stocks?|equities|index|s&p 500|nasdaq|nifty|sensex|kospi|nikkei|dax|ftse|hang seng|shares)\b", re.I)),
    ("War", re.compile(r"\b(?:war|ceasefire|cease-fire|missile|invasion|conflict|airstrikes?)\b", re.I)),
    ("Election", re.compile(r"\b(?:election|coalition|referendum|snap poll)\b", re.I)),
    ("Sanctions/Trade", re.compile(r"\b(?:sanctions?|tariffs?|trade war|trade deal|export controls?|embargo)\b", re.I)),
    ("Outlook", OUTLOOK_RE),
]


def sanitize_err(msg: str, api_key: str = "") -> str:
    txt = str(msg or "")
    if api_key:
        txt = txt.replace(api_key, "[redacted]")
    txt = re.sub(r"https?://\S+", "[redacted-url]", txt)
    txt = re.sub(r"(?:api_key|key)=[^&\s]+", "key=[redacted]", txt, flags=re.I)
    txt = re.sub(r"AIza[0-9A-Za-z\-_]{10,}", "[redacted]", txt)
    return txt[:240]


def clean_txt(val: object) -> str:
    if val is None:
        return ""
    txt = html.unescape(str(val))
    txt = re.sub(r"<[^>]+>", " ", txt)
    return re.sub(r"\s+", " ", txt).strip()


def norm_region(val: object, default: str = "OTH") -> str:
    r = str(val or "").strip().upper()
    return r if r in REGIONS else default


def norm_topic(val: object, default: str = "OTH") -> str:
    t = str(val or "").strip().upper()
    if t == "FICC":
        return "RATE"
    return t if t in FEED_TOPICS else default


def norm_tags(val: object) -> list[str]:
    if not isinstance(val, list):
        return []
    valid = {t.lower(): t for t in TAGS}
    out: list[str] = []
    for t in val:
        k = str(t or "").strip().lower()
        if k in valid and valid[k] not in out:
            out.append(valid[k])
    return out[:3]


def normalize_link(url: str) -> str:
    u = (url or "").strip()
    if not u:
        return ""
    try:
        p = urlparse(u)
        qs = parse_qs(p.query)
        clean_qs = {
            k: v for k, v in qs.items()
            if not k.lower().startswith("utm_") and k.lower() not in ("oc", "ved", "usg")
        }
        return urlunparse((p.scheme, p.netloc.lower(), p.path.rstrip("/"), "", urlencode(clean_qs, doseq=True), ""))
    except Exception:
        return u


_STOP = {
    "the", "a", "an", "in", "on", "at", "to", "for", "of", "and", "or", "as", "by", "with", "from", "is", "are",
    "after", "amid", "over", "says", "report", "news", "today", "update", "updates", "market", "markets",
    "will", "its", "has", "have", "this", "that", "what", "how", "why", "new", "year", "week",
}


def title_tokens(title: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]{3,}", (title or "").lower()) if w not in _STOP}


def token_similarity(a: set[str], b: set[str]) -> float:
    if len(a) < 4 or len(b) < 4:
        return 0.0
    return len(a & b) / max(1, min(len(a), len(b)))


def domain_of(url: str) -> str:
    try:
        host = urlparse(url or "").netloc.lower()
        return host[4:] if host.startswith("www.") else host
    except Exception:
        return ""


def source_tier(name: str | None, domain: str = "") -> int:
    n = (name or "").lower()
    d = (domain or "").lower()
    for tier, names, domains in SOURCE_TIER_RULES:
        if any(s in n for s in names):
            return tier
        if d and any(d == x or d.endswith("." + x) for x in domains):
            return tier
    return 3


_BLOCK_RX = re.compile(
    r"(?<![a-z0-9])(?:" + "|".join(re.escape(b) for b in sorted(SOURCE_BLOCK, key=len, reverse=True)) + r")(?![a-z0-9])",
    re.I,
)


def is_blocked_source(source: str, link: str = "", domain: str = "") -> bool:
    d = (domain or domain_of(link) or "").lower()
    return bool(_BLOCK_RX.search((source or "").lower()) or _BLOCK_RX.search(d))


def is_noise_title(title: str) -> bool:
    t = title or ""
    if EXCLUDE_TITLE_RE.search(t):
        return True
    return bool(RETAIL_BULLION_RE.search(t) and not MCX_RE.search(t) and not re.search(r"\bfutures?\b", t, re.I))


def is_rating_story(title: str, summary: str = "") -> bool:
    if ANALYST_NOISE_RE.search(title or ""):
        return False
    combined = f"{title or ''} {summary or ''}"
    return bool(ALLOWED_RATING_AGENCY_RE.search(combined) and RATING_STRONG_RE.search(combined))


def is_agency_research(title: str, summary: str = "") -> bool:
    combined = f"{title or ''} {summary or ''}"
    return bool(
        ALLOWED_RATING_AGENCY_RE.search(combined)
        and AGENCY_RESEARCH_RE.search(combined)
        and not ANALYST_NOISE_RE.search(title or "")
    )


def is_structured_rating_noise(title: str) -> bool:
    t = title or ""
    return bool(STRUCTURED_NOISE_RE.search(t) and not SOV_BANK_RE.search(t) and ALLOWED_RATING_AGENCY_RE.search(t))


def is_sovereign_rating_action(title: str, summary: str = "") -> bool:
    if not is_rating_story(title, summary):
        return False
    combined = f"{title or ''} {summary or ''}"
    if not RATING_CHANGE_RE.search(combined) or STRUCTURED_NOISE_RE.search(title or ""):
        return False
    return bool(SOVEREIGN_HINT_RE.search(combined) or not CORP_SUFFIX_RE.search(title or ""))

def passes_rating_scope(country: str, title: str, summary: str = "") -> bool:
    if not is_rating_story(title, summary):
        return True
    combined = f"{title or ''} {summary or ''}"
    has_event = bool(CREDIT_EVENT_RE.search(combined))
    if country in GCC_CODES and GCC_BANK_RE.search(combined):
        return True
    if is_sovereign_rating_action(title, summary):
        if country in TIERED_COUNTRY_CODES:
            return True
        if SUB_BB_RATING_RE.search(combined) and not INVESTABLE_RATING_RE.search(combined) and not has_event:
            return False
        return True
    if is_agency_research(title, summary) or has_event:
        return True
    return country != "OTHER"

def is_credit_story(title: str, summary: str = "") -> bool:
    if STRUCTURED_NOISE_RE.search(title or "") and not SOV_BANK_RE.search(title or ""):
        return False
    return is_rating_story(title, summary) or bool(CREDIT_EVENT_RE.search(f"{title or ''} {summary or ''}"))


def is_corporate_item(it: dict) -> bool:
    if it.get("corporate") is True:
        return True
    if it.get("corporate") is False:
        return False
    title = it.get("title", "")
    summary = it.get("summary", "")
    if "Corp Rating" in (it.get("tags") or []):
        return True
    return bool(
        it.get("topic") == "CRED"
        and CORP_SUFFIX_RE.search(title)
        and not is_sovereign_rating_action(title, summary)
        and not is_agency_research(title, summary)
    )


def bank_key(text: str) -> str | None:
    return next((k for k, rx in BANK_KEYS.items() if rx.search(text or "")), None)


def commodity_key(text: str) -> str | None:
    t = text or ""
    if MCX_RE.search(t):
        if COMMODITY_KEYS["Silver"].search(t):
            return "MCX Silver"
        if COMMODITY_KEYS["Gold"].search(t):
            return "MCX Gold"
        return "MCX"
    return next((k for k, rx in COMMODITY_KEYS.items() if rx.search(t)), None)


def commodity_from_tags(tags) -> str | None:
    t = set(tags or [])
    if "MCX" in t:
        return "MCX Silver" if "Silver" in t else ("MCX Gold" if "Gold" in t else "MCX")
    for tag, key in (("Oil", "Oil"), ("Gas", "Nat Gas"), ("Gold", "Gold"), ("Silver", "Silver"), ("Copper", "Copper")):
        if tag in t:
            return key
    return None


def rule_tags(title: str, snippet: str = "", topic: str = "") -> list[str]:
    out: list[str] = []
    if MCX_RE.search(f"{title or ''} {snippet or ''}"):
        out.append("MCX")
    if is_sovereign_rating_action(title, snippet):
        out.append("Sovereign Rating")
    for hay in (title or "", f"{title or ''} {snippet or ''}"):
        for tag, rx in TAG_RULES:
            if tag in out or (tag == "Corp Rating" and "Sovereign Rating" in out):
                continue
            if rx.search(hay):
                out.append(tag)
            if len(out) >= 3:
                return out
    return out[:3]


def rule_topic(title: str, snippet: str, fallback: str = "OTH") -> str:
    t = title or ""
    hay = f"{t} {snippet}".lower()
    if is_credit_story(t, snippet):
        return "CRED"
    if re.search(r"\b(?:rate\s+(?:cut|hike|decision|hold|path)s?|policy\s+rates?|repo\s+rate|fomc|mpc|dot plot|central bank)\b", hay):
        return "RATE"
    if re.search(r"\b(?:sukuk|bond sale|issuance|eurobonds?|yields?|curve|2s10s|spreads?|oas|cds|credit default|repo|sofr|bunds?|gilts?|jgbs?|g-sec)\b", hay):
        return "BOND"
    if re.search(r"\b(?:fx|forex|dxy|dollar|rupee|yen|yuan|sterling|euro|currency|currencies|forex reserves)\b", hay):
        return "CRCY"
    if re.search(r"\b(?:brent|wti|crude|opec\+?|mcx|gold|silver|copper|natural gas|lng)\b", hay):
        return "CMDY"
    if re.search(r"\b(?:cpi|pce|ppi|inflation|disinflation|stagflation|gdp|recession|payrolls?|unemployment|pmi|ism|fiscal|budget|deficit|trade balance)\b", hay):
        return "MACRO"
    if re.search(r"\b(?:stocks?|equities|index|s&p 500|nasdaq|nifty|sensex|kospi|nikkei|dax|ftse)\b", hay):
        return "EQTY"
    if OUTLOOK_RE.search(t):
        return "OTLK"
    if GEO_RE.search(hay):
        return "OTH"
    return norm_topic(fallback, "OTH")


def region_of(code: str, fallback: str = "OTH") -> str:
    c = COUNTRY_BY_CODE.get(code)
    if c:
        return norm_region(c.region, "OTH")
    return norm_region(fallback, "OTH")


def detect_country(title: str, snippet: str = "") -> str | None:
    best, best_sc = None, 0
    for c in COUNTRIES:
        sc = 0
        for text, w in ((title or "", 3), (snippet or "", 1)):
            if not text:
                continue
            n = len(c.rx.findall(text))
            if c.rx_cs:
                n += len(c.rx_cs.findall(text))
            sc += min(n, 2) * w
        if sc > best_sc:
            best, best_sc = c.code, sc
    return best


def tier_allows(code: str, topic: str, importance: int = 2, title: str = "", summary: str = "") -> bool:
    if title and not passes_rating_scope(code, title, summary):
        return False
    if topic in ("CRED", "OTLK", "OTH"):
        return True
    if topic == "CMDY":
        return code in ("GLOBAL", "OTHER") or code in TIER_1_2_CODES
    if topic in TIER_STRICT_TOPICS:
        return code in TIER_1_2_CODES
    return False


def is_noise_item(it: dict) -> bool:
    title = it.get("title", "")
    if is_blocked_source(it.get("source", ""), it.get("link", ""), it.get("domain", "")):
        return True
    if is_noise_title(title) or is_structured_rating_noise(title):
        return True
    return not passes_rating_scope(it.get("country", ""), title, it.get("summary") or it.get("snippet", ""))


def country_catalog_text() -> str:
    def grp(tier: str) -> str:
        return ", ".join(f"{c.code}={c.name}" for c in COUNTRIES if c.tier == tier)
    return (
        f"TIER 1: {grp('1')}\n"
        f"TIER 2 (includes GCC): {grp('2')}\n"
        f"TIER 3: {grp('3')}\n"
        f"WATCH/GEO: {grp('G')}\n"
        "GLOBAL = cross-border / global commodities / global macro. OTHER = any other country."
    )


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
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def parse_json_loose(text: str):
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", (text or "").strip()).strip()
    try:
        return json.loads(t)
    except Exception:
        if t.startswith("["):
            cut = t.rfind("}")
            while cut > 0:
                try:
                    return json.loads(t[: cut + 1] + "]")
                except Exception:
                    cut = t.rfind("}", 0, cut)
        raise


def gemini_json(
    prompt: str,
    api_key: str,
    max_tokens: int = 3200,
    temperature: float = 0.1,
    read_timeout: int = 40,
    time_left=None,
):
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": temperature,
            "maxOutputTokens": max_tokens,
            "responseMimeType": "application/json",
        },
    }
    attempts = 3
    for attempt in range(attempts):
        try:
            resp = requests.post(
                GEMINI_URL,
                headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
                json=body,
                timeout=(6, read_timeout),
            )
            if resp.status_code in (429, 500, 502, 503, 504) and attempt < attempts - 1:
                if time_left is None or time_left() > 25:
                    time.sleep(min(12.0, (2.0 ** attempt) + random.uniform(0.3, 1.0)))
                    continue
            resp.raise_for_status()
            data = resp.json()
            text = (
                data.get("candidates", [{}])[0]
                .get("content", {})
                .get("parts", [{}])[0]
                .get("text", "")
                or ""
            )
            return parse_json_loose(text), None
        except Exception as exc:
            if attempt < attempts - 1 and (time_left is None or time_left() > 25):
                time.sleep(min(12.0, (2.0 ** attempt) + random.uniform(0.3, 1.0)))
                continue
            return None, sanitize_err(exc, api_key=api_key)
    return None, "Gemini retries exhausted"


TRIAGE_RUBRIC = f"""You are the editor of a curated news feed for a fixed-income, sovereign-credit, and cross-asset analyst.
Each input item includes a pre-assigned 4-level tag (region, country, topic, tags). Rectify any wrong tag, confirm keep/drop, and write a crisp summary.

Return ONLY a JSON array with one object per input item:
{{"idx": int, "keep": bool, "drop_reason": "noise"|"scope"|"dup"|"minor" (only when keep=false), "country": code, "region": code, "topic": code, "tags": [..], "importance": 1-3, "corporate": bool, "event_date": "dd-mmm or ''", "summary": str}}

REGIONS: NTAM, EURO, MENA, APAC, LTAM, OTH.
COUNTRY CODES:
{country_catalog_text()}
Use EU for Euro Area / ECB.

TOPIC PRIORITY (first match wins):
 1. CRED  = Sovereign/corporate rating actions/outlooks (Moody's, S&P, Fitch), GCC bank rating actions/outlooks (always keep regardless of asset-size limit), agency research/commentary, defaults/distress. Tiered countries bypass BB- sovereign floor; non-tiered sovereigns require BB-/Ba3+ unless distress/default.
 2. RATE  = Central bank decisions, guidance, policy rates, dot plots/minutes.
 3. BOND  = Sovereign bond/sukuk issuance (all tiered countries), significant MENA/corporate bond/sukuk issuance (~$500M+ eq when stated), yields, curve, spreads/OAS, CDS, repo/funding.
 4. CRCY  = FX moves, intervention, reserves, FX forecasts.
 5. CMDY  = Global commodities (oil, gas, gold, silver, copper) & MCX gold/silver moves.
 6. MACRO = Inflation, growth, labour, PMI, trade, fiscal (Tier 1-2).
 7. EQTY  = Equity index moves & market structure (Tier 1-2).
 8. OTLK  = Global/sector/country outlooks (not rating actions).
 9. OTH   = Geopolitics, wars, elections, sanctions/tariffs.

TAGS (0-3 from): {", ".join(TAGS)}
DROP: retail gold/silver rates, crypto/meme coins, stock tips, structured/muni noise, duplicates of RECENTLY KEPT.
CORPORATE: true for single-company stories, false for sovereign/macro/market-wide.
SUMMARY (only when keep=true): 2-3 crisp sentences, MAX 60 words, plain prose, NO URLs, NO source names.
- Use dd-mmm ONLY for the actual occurred event date stated in the text (never copy article publish date or guess from "today/yesterday").
- Use mmm-yy for data releases.
- Use standard abbreviations (CPI, Inflation, GDP, PMI, FOMC, ECB, RBI, BoE, BoJ, UST, CDS, OAS, FX) and plain English.
"""


def build_triage_prompt(batch: list[dict], recent_titles: list[str] | None = None) -> str:
    payload = [
        {
            "idx": i,
            "source": it.get("source") or "News",
            "tier": it.get("tier") or source_tier(it.get("source"), it.get("domain", "")),
            "published_ist": it.get("published_ist") or "--",
            "pre_tags": {
                "region": it.get("region") or "OTH",
                "country": it.get("country") or "GLOBAL",
                "topic": it.get("topic") or "OTH",
                "tags": it.get("tags") or [],
            },
            "title": it.get("title") or "",
            "snippet": (it.get("snippet") or "")[:400],
        }
        for i, it in enumerate(batch)
    ]
    recent = ""
    if recent_titles:
        lines = "\n".join(f"- {clean_txt(t)[:110]}" for t in recent_titles[:RECENT_TITLES_FOR_TRIAGE])
        recent = f"RECENTLY KEPT (duplicate check only):\n{lines}\n\n"
    return f"{TRIAGE_RUBRIC}\n{recent}Items:\n{json.dumps(payload, ensure_ascii=False)}"


def triage_batch(batch: list[dict], api_key: str, time_left=None, recent_titles: list[str] | None = None):
    parsed, err = gemini_json(
        build_triage_prompt(batch, recent_titles),
        api_key,
        max_tokens=TRIAGE_MAX_OUTPUT_TOKENS,
        read_timeout=45,
        time_left=time_left,
    )
    if err:
        return {}, err
    if not isinstance(parsed, list):
        return {}, "Gemini returned non-list JSON"
    return {r["idx"]: r for r in parsed if isinstance(r, dict) and isinstance(r.get("idx"), int)}, None


def apply_decision(item: dict, dec: dict) -> bool:
    if dec.get("keep") is False:
        item["_drop"] = str(dec.get("drop_reason") or "triage")[:20]
        return False
    title = item.get("title", "")
    snippet = item.get("snippet", "")
    summary = clean_txt(dec.get("summary"))
    if not summary:
        item["_drop"] = "nosummary"
        return False

    code = str(dec.get("country") or "").strip().upper()
    if code in ("EA", "XM", "EURO", "ECB"):
        code = "EU"
    elif code == "UK":
        code = "GB"
    if code not in VALID_COUNTRY_CODES:
        code = item.get("country") if item.get("country") in VALID_COUNTRY_CODES else (detect_country(title, snippet) or "GLOBAL")

    topic = norm_topic(dec.get("topic"), norm_topic(item.get("topic"), "OTH"))
    try:
        imp = max(1, min(3, int(dec.get("importance"))))
    except Exception:
        imp = 2

    if topic == "CRED" and not is_credit_story(title, summary):
        topic = rule_topic(title, snippet, "RATE")
    if imp < MIN_KEEP_IMPORTANCE:
        item["_drop"] = "minor"
        return False
    if not tier_allows(code, topic, imp, title, summary):
        item["_drop"] = "scope"
        return False

    hay = f"{title} {snippet}"
    tags = norm_tags(dec.get("tags")) or rule_tags(title, snippet, topic)

    item.update({
        "country": code,
        "region": region_of(code, norm_region(dec.get("region"), "OTH")),
        "topic": topic,
        "tags": tags,
        "importance_base": imp,
        "importance": imp,
        "event_date": clean_txt(dec.get("event_date"))[:16],
        "summary": summary,
        "summarized": True,
        "corporate": dec.get("corporate") is True,
        "bank": bank_key(hay),
        "commodity": commodity_key(title) or commodity_from_tags(tags),
        "triage_flag": "done",
        "v": SCHEMA_VERSION,
    })
    item.pop("_tries", None)
    item.pop("_drop", None)
    return True


def run_triage(
    items: list[dict],
    api_key: str,
    max_batches: int,
    time_left=None,
    min_time: float = 25.0,
    recent_titles: list[str] | None = None,
) -> dict:
    kept, remaining, rejected, errors = [], [], [], []
    batches = 0
    stop = False
    for start in range(0, len(items), TRIAGE_BATCH_SIZE):
        batch = items[start : start + TRIAGE_BATCH_SIZE]
        if stop or batches >= max_batches or (time_left is not None and time_left() < min_time):
            if not stop and batches >= max_batches:
                errors.append(f"Triage batch cap ({max_batches}) reached; rest queued for next run")
            elif not stop:
                errors.append("Triage paused: time budget; rest queued for next run")
            stop = True
            remaining.extend(batch)
            continue
        if batches > 0:
            time.sleep(BATCH_SLEEP_SEC)
        batches += 1
        decisions, err = triage_batch(batch, api_key, time_left=time_left, recent_titles=recent_titles)
        if err:
            errors.append(f"Triage batch {batches}: {err}")
            for it in batch:
                it["_tries"] = int(it.get("_tries") or 0) + 1
            remaining.extend(batch)
            stop = True
            continue
        for idx, it in enumerate(batch):
            dec = decisions.get(idx)
            if dec is None or (dec.get("keep") is not False and not clean_txt(dec.get("summary"))):
                it["_tries"] = int(it.get("_tries") or 0) + 1
                remaining.append(it)
            elif apply_decision(it, dec):
                kept.append(it)
            else:
                rejected.append((it, it.pop("_drop", "triage")))
    return {"kept": kept, "rejected": rejected, "dropped": len(rejected), "remaining": remaining, "errors": errors, "batches": batches}


def normalize_stored_item(it: dict) -> dict:
    it["topic"] = norm_topic(it.get("topic"), "OTH")
    title = clean_txt(it.get("title"))
    snippet = clean_txt(it.get("snippet"))
    it["title"], it["snippet"] = title, snippet
    it["summary"] = clean_txt(it.get("summary"))
    cc = str(it.get("country") or "").strip().upper()
    if cc in ("EA", "XM", "EURO", "ECB"):
        cc = "EU"
    elif cc == "UK":
        cc = "GB"
    it["country"] = cc if cc in VALID_COUNTRY_CODES else (detect_country(title, snippet) or "GLOBAL")
    it["region"] = region_of(it["country"], norm_region(it.get("region"), "OTH"))
    tags = norm_tags(it.get("tags"))
    it["tags"] = tags or rule_tags(title, snippet, it["topic"])
    try:
        it["importance"] = int(it.get("importance") or 2)
    except Exception:
        it["importance"] = 2
    it.setdefault("importance_base", it["importance"])
    it["related_sources"] = [r for r in (it.get("related_sources") or []) if isinstance(r, dict)][:MAX_RELATED_SOURCES]
    it.setdefault("v", SCHEMA_VERSION)
    if "commodity" not in it:
        it["commodity"] = commodity_key(title)
    if "bank" not in it:
        it["bank"] = bank_key(f"{title} {snippet}")
    it.setdefault("corr", len(it["related_sources"]))
    it.setdefault("origin", "rss")
    return it


def _src_key(r: dict) -> tuple[str, str]:
    return (clean_txt(r.get("source")), normalize_link(r.get("link") or ""))


def merge_related(target: dict, donor: dict, corroborate: bool = True) -> bool:
    """Merge donor into target, keeping oldest ts_epoch and up to MAX_RELATED_SOURCES links.
    Returns True if a higher-tier outlet joined a lower-tier target.
    """
    t_ts = int(target.get("ts_epoch") or 0)
    d_ts = int(donor.get("ts_epoch") or 0)
    if d_ts > 0 and (t_ts <= 0 or d_ts > t_ts):
        target["ts_epoch"] = d_ts
        if donor.get("published_ist"):
            target["published_ist"] = donor["published_ist"]

    rel = [r for r in (target.get("related_sources") or []) if isinstance(r, dict)]
    seen = {_src_key(r) for r in rel}
    names = {k[0].lower() for k in seen}
    own = (clean_txt(target.get("source")), normalize_link(target.get("link") or ""))
    seen.add(own)
    names.add(own[0].lower())

    cands = list(donor.get("related_sources") or []) + [
        {"source": clean_txt(donor.get("source")) or "News", "link": normalize_link(donor.get("link") or ""),
         "tier": donor.get("tier") or source_tier(donor.get("source"), donor.get("domain", ""))}
    ]
    cands.sort(key=lambda r: int(r.get("tier") or 3))

    if donor.get("id"):
        mids = list(target.get("merged_ids") or [])
        for x in list(donor.get("merged_ids") or []) + [donor["id"]]:
            if x not in mids:
                mids.append(x)
        target["merged_ids"] = mids[-20:]

    new_outlets = 0
    upgraded_tier = False
    target_tier = int(target.get("tier") or source_tier(target.get("source"), target.get("domain", "")))
    for r in cands:
        k = _src_key(r)
        r_tier = int(r.get("tier") or 3)
        if r_tier < target_tier:
            upgraded_tier = True
        if k[0] and k not in seen and len(rel) < MAX_RELATED_SOURCES:
            seen.add(k)
            rel.append({"source": k[0], "link": k[1]})
            if k[0].lower() not in names:
                names.add(k[0].lower())
                new_outlets += 1
    target["related_sources"] = rel[:MAX_RELATED_SOURCES]
    if corroborate:
        target["corr"] = int(target.get("corr") or 0) + new_outlets
    for key in ("summary", "snippet"):
        if not clean_txt(target.get(key)) and clean_txt(donor.get(key)):
            target[key] = clean_txt(donor.get(key))
    target["tags"] = (norm_tags(target.get("tags")) + [t for t in norm_tags(donor.get("tags")) if t not in (target.get("tags") or [])])[:3]
    base = max(int(target.get("importance_base") or target.get("importance") or 2), int(donor.get("importance_base") or donor.get("importance") or 2))
    target["importance_base"] = base
    return upgraded_tier


def finalize_importance(it: dict) -> None:
    base = int(it.get("importance_base") or it.get("importance") or 2)
    corr = int(it.get("corr") or 0)
    tier = int(it.get("tier") or source_tier(it.get("source"), it.get("domain", "")))
    boost = 1 if (corr >= 2 and tier <= 2) else 0
    it["importance"] = max(1, min(3, base + boost))


def _countries_conflict(a: dict, b: dict) -> bool:
    ca, cb = a.get("country"), b.get("country")
    return bool(ca and cb and ca != cb and ca not in SPECIAL_CODES and cb not in SPECIAL_CODES)


def _ist_day(ts: int) -> str:
    if ts <= 0:
        return ""
    return datetime.datetime.fromtimestamp(ts, tz=UTC).astimezone(IST).date().isoformat()


def item_id(link: str, title: str) -> str:
    return hashlib.sha1((normalize_link(link) or clean_txt(title).lower()).encode("utf-8")).hexdigest()[:16]


def cluster_key(it: dict) -> str | None:
    if it.get("origin") == "calendar":
        return None
    topic = it.get("topic")
    tags = set(it.get("tags") or [])
    country = it.get("country") or "GLOBAL"
    cm = clean_txt(it.get("commodity")) or commodity_from_tags(tags)
    if topic == "CMDY" or cm:
        return f"cm:{cm or 'GLOBAL'}"
    if topic == "OTH":
        return f"geo:{country}"
    if topic == "EQTY":
        return f"eq:{country}"
    if topic == "RATE":
        return f"pol:{it.get('bank') or country}"
    if topic == "BOND":
        return f"bnd:{country}"
    if topic == "CRCY":
        return f"fx:{country}"
    return None


def cap_clusters(items: list[dict], cap: int = MAX_SAME_DAY_PER_CLUSTER, cap_hi: int = MAX_SAME_DAY_PER_CLUSTER_HI) -> tuple[list[dict], int]:
    if cap <= 0:
        return items, 0
    groups: dict[tuple[str, str], list[dict]] = {}
    for it in items:
        k = cluster_key(it)
        d = _ist_day(int(it.get("ts_epoch") or 0))
        if k and d:
            groups.setdefault((k, d), []).append(it)
    drop: set[int] = set()
    for g in groups.values():
        if len(g) <= cap:
            continue
        g.sort(key=lambda x: (-int(x.get("importance_base") or x.get("importance") or 2), source_tier(x.get("source"), x.get("domain", "")), -int(x.get("ts_epoch") or 0)))
        keep: list[dict] = []
        for it in g:
            imp = int(it.get("importance_base") or it.get("importance") or 2)
            if len(keep) < (cap_hi if imp >= 3 else cap):
                keep.append(it)
            else:
                merge_related(keep[0], it, corroborate=False)
                drop.add(id(it))
    return [it for it in items if id(it) not in drop], len(drop)


def deduplicate(items: list[dict], sim_threshold: float = SIM_THRESHOLD, window_sec: int = DEDUPE_WINDOW_SEC) -> tuple[list[dict], int]:
    srt = sorted((dict(it) for it in items if isinstance(it, dict) and clean_txt(it.get("title"))), key=lambda x: int(x.get("ts_epoch") or 0))
    removed = 0
    by_key: dict[str, dict] = {}
    for it in srt:
        it["link"] = normalize_link(it.get("link") or "") or clean_txt(it.get("link"))
        key = clean_txt(it.get("id")) if it.get("origin") == "calendar" else (it["link"] or clean_txt(it.get("id")) or it["title"].lower())
        if key in by_key:
            ex = by_key[key]
            removed += 1
            if it.get("origin") == "calendar":
                continue
            if source_tier(it.get("source"), it.get("domain", "")) < source_tier(ex.get("source"), ex.get("domain", "")):
                merge_related(it, ex)
                by_key[key] = it
            else:
                merge_related(ex, it)
        else:
            by_key[key] = it

    uniq = sorted(by_key.values(), key=lambda x: int(x.get("ts_epoch") or 0))
    kept: list[dict] = []
    toks: list[set[str]] = []
    for it in uniq:
        if it.get("origin") == "calendar":
            kept.append(it)
            toks.append(set())
            continue
        ts = int(it.get("ts_epoch") or 0)
        t = title_tokens(it["title"])
        match_i = None
        for i in range(len(kept) - 1, -1, -1):
            other = kept[i]
            gap = abs(ts - int(other.get("ts_epoch") or 0))
            if gap > window_sec:
                continue
            if it.get("topic") in MARKET_MOVE_TOPICS and gap > MARKET_MERGE_WINDOW_SEC:
                continue
            if _countries_conflict(it, other):
                continue
            if token_similarity(t, toks[i]) >= sim_threshold:
                match_i = i
                break
        if match_i is None:
            kept.append(it)
            toks.append(t)
            continue
        parent = kept[match_i]
        removed += 1
        if source_tier(it.get("source"), it.get("domain", "")) < source_tier(parent.get("source"), parent.get("domain", "")):
            merge_related(it, parent)
            kept[match_i] = it
            toks[match_i] = t
        else:
            merge_related(parent, it)

    kept, capped = cap_clusters(kept)
    removed += capped
    for it in kept:
        finalize_importance(it)
    kept.sort(key=lambda x: -int(x.get("ts_epoch") or 0))
    return kept, removed


def reject_log_add(store: dict, item: dict, reason: str, now_ts: int) -> None:
    store.setdefault("rejected", []).append({
        "id": item.get("id") or item_id(item.get("link", ""), item.get("title", "")),
        "title": clean_txt(item.get("title"))[:160],
        "ts_epoch": int(item.get("ts_epoch") or 0),
        "reason": reason,
        "at": now_ts,
    })


def prune_store(store: dict, now_ts: int) -> dict:
    cutoff = now_ts - WINDOW_RETENTION_DAYS * 86400
    items: list[dict] = []
    expired = pruned = calendar_purged = 0
    for it in [x for x in (store.get("items") or []) if isinstance(x, dict)]:
        if int(it.get("ts_epoch") or 0) < cutoff:
            expired += 1
            continue
        if it.get("origin") == "calendar":
            calendar_purged += 1
            continue
        it = normalize_stored_item(it)
        text = it.get("summary") or it.get("snippet", "")
        if it["topic"] == "CRED" and not is_credit_story(it["title"], text):
            it["topic"] = rule_topic(it["title"], text, "RATE")
        if is_noise_item(it) or not tier_allows(it["country"], it["topic"], it["importance"], it["title"], text):
            pruned += 1
            continue
        items.append(it)
    store["items"] = items
    store["pending"] = [p for p in (store.get("pending") or []) if isinstance(p, dict) and int(p.get("ts_epoch") or 0) >= cutoff]
    rej_cut = now_ts - REJECT_LOG_DAYS * 86400
    store["rejected"] = [r for r in (store.get("rejected") or []) if isinstance(r, dict) and int(r.get("at") or 0) >= rej_cut][-REJECT_LOG_MAX:]
    return {"expired": expired, "pruned": pruned, "calendar_purged": calendar_purged}


def prefilter_and_merge_fetch(cands: list[dict], store: dict, now_ts: int) -> tuple[list[dict], dict]:
    """Merge duplicates against the last 10 days of items + pending (keeping oldest ts_epoch, up to 4 links).
    Flags surviving items as 'new' or 'merged_refresh'.
    """
    stats = {"seen": 0, "merged_silent": 0, "merged_refresh": 0, "rejected_dup": 0, "accepted": 0}
    items = [it for it in (store.get("items") or []) if it.get("origin") != "calendar"]
    pend = store.get("pending") or []
    rej = store.get("rejected") or []
    known = {x.get("id") for x in items + pend + rej if x.get("id")}
    for x in items + pend:
        known.update(x.get("merged_ids") or [])

    lookback_cut = now_ts - FETCH_MERGE_LOOKBACK_DAYS * 86400
    pool = [(title_tokens(x.get("title", "")), x) for x in items + pend if int(x.get("ts_epoch") or 0) >= lookback_cut]
    rej_pool = [title_tokens(r.get("title", "")) for r in rej if int(r.get("ts_epoch") or 0) >= now_ts - DEDUPE_WINDOW_SEC]

    accepted: list[dict] = []
    ordered = sorted(cands, key=lambda c: (source_tier(c.get("source"), c.get("domain", "")), -int(c.get("ts_epoch") or 0)))
    for c in ordered:
        if c.get("id") in known:
            stats["seen"] += 1
            continue
        t = title_tokens(c.get("title", ""))
        parent = None
        for pt, p in pool:
            if _countries_conflict(c, p):
                continue
            gap = abs(int(c.get("ts_epoch") or 0) - int(p.get("ts_epoch") or 0))
            if c.get("topic") in MARKET_MOVE_TOPICS and gap > MARKET_MERGE_WINDOW_SEC:
                continue
            if token_similarity(t, pt) >= SIM_THRESHOLD:
                parent = p
                break
        if parent is not None:
            upgraded = merge_related(parent, c)
            known.add(c["id"])
            if upgraded and parent.get("summarized"):
                parent["triage_flag"] = "merged_refresh"
                parent["summarized"] = False
                stats["merged_refresh"] += 1
            else:
                stats["merged_silent"] += 1
            continue
        if any(token_similarity(t, rt) >= REJECT_SIM_THRESHOLD for rt in rej_pool):
            known.add(c["id"])
            stats["rejected_dup"] += 1
            continue
        c["triage_flag"] = "new"
        accepted.append(c)
        pool.append((t, c))
        known.add(c["id"])
    stats["accepted"] = len(accepted)
    return accepted, stats


def triage_and_dedupe(
    store: dict,
    api_key: str,
    max_batches: int,
    now_ts: int,
    time_left=None,
    retag_days: int = 0,
    min_time: float = 25.0,
    resummarize_all: bool = False,
) -> dict:
    items: list[dict] = list(store.get("items") or [])
    pending: list[dict] = list(store.get("pending") or [])
    errors: list[str] = []

    pending.sort(key=lambda p: (source_tier(p.get("source"), p.get("domain", "")), -int(p.get("ts_epoch") or 0)))
    retag_cut = now_ts - retag_days * 86400
    reproc = [
        it for it in items
        if it.get("origin") != "calendar" and (
            resummarize_all
            or it.get("triage_flag") == "merged_refresh"
            or (not it.get("summarized") or not clean_txt(it.get("summary")))
            or (retag_days > 0 and int(it.get("v") or 1) < SCHEMA_VERSION and int(it.get("ts_epoch") or 0) >= retag_cut)
        )
    ]
    reproc.sort(key=lambda x: -int(x.get("ts_epoch") or 0))
    queue = pending + reproc
    pend_ids = {id(p) for p in pending}
    reproc_ids = {id(r) for r in reproc}

    recent = sorted(
        (it for it in items if it.get("origin") != "calendar" and int(it.get("ts_epoch") or 0) >= now_ts - 86400 and id(it) not in reproc_ids),
        key=lambda x: (-int(x.get("importance") or 2), -int(x.get("ts_epoch") or 0)),
    )
    recent_titles = [it.get("title", "") for it in recent[:RECENT_TITLES_FOR_TRIAGE]]

    res = {"kept": [], "rejected": [], "remaining": queue, "errors": [], "batches": 0, "dropped": 0}
    if queue and api_key and max_batches > 0:
        res = run_triage(queue, api_key, max_batches, time_left=time_left, min_time=min_time, recent_titles=recent_titles)
    elif queue and not api_key:
        errors.append("GEMINI_API_KEY not set; triage skipped")
    errors.extend(res["errors"])

    rejected_reproc: set[int] = set()
    for it, reason in res["rejected"]:
        reject_log_add(store, it, reason, now_ts)
        if id(it) in reproc_ids:
            rejected_reproc.add(id(it))
    items = [it for it in items if id(it) not in rejected_reproc]
    items.extend(it for it in res["kept"] if id(it) in pend_ids)

    next_pending: list[dict] = []
    expired_pending = 0
    for p in res["remaining"]:
        if id(p) not in pend_ids:
            continue
        age_h = (now_ts - int(p.get("queued_ts") or p.get("ts_epoch") or now_ts)) / 3600.0
        if age_h >= PENDING_EXPIRE_HOURS or int(p.get("_tries") or 0) >= PENDING_MAX_TRIES:
            expired_pending += 1
        else:
            next_pending.append(p)
    if len(next_pending) > PENDING_MAX:
        next_pending.sort(key=lambda p: (source_tier(p.get("source"), p.get("domain", "")), -int(p.get("ts_epoch") or 0)))
        next_pending = next_pending[:PENDING_MAX]

    items, removed = deduplicate(items)
    store["items"] = items
    store["pending"] = next_pending
    store["rejected"] = (store.get("rejected") or [])[-REJECT_LOG_MAX:]
    return {
        "triaged_batches": res["batches"],
        "kept_from_pending": sum(1 for it in res["kept"] if id(it) in pend_ids),
        "retriaged_kept": sum(1 for it in res["kept"] if id(it) in reproc_ids),
        "rejected": len(res["rejected"]),
        "pending_expired": expired_pending,
        "dedupe_removed": removed,
        "pending_left": len(next_pending),
        "errors": errors,
    }


def taxonomy_meta() -> dict:
    return {
        "regions": REGION_LABELS,
        "region_codes": REGIONS,
        "topics": TOPIC_LABELS,
        "topic_codes": TOPICS,
        "feed_topic_codes": FEED_TOPICS,
        "tags": TAGS,
        "retention_days": WINDOW_RETENTION_DAYS,
        "min_keep_importance": MIN_KEEP_IMPORTANCE,
        "schema_version": SCHEMA_VERSION,
    }


def sig_of(parts: list[str]) -> str:
    return hashlib.sha1("|".join(sorted(parts)).encode("utf-8")).hexdigest()[:16]
