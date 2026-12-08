"""Parse customer and supplier concentration out of a 10-K, 20-F or 40-F.

A customer behind 10 % or more of revenue has to be disclosed
(ASC 280-10-50-42), and most filers tag it in XBRL. This module reads three
sources inside one annual report:

  1. ConcentrationRiskPercentage1 on srt:MajorCustomersAxis with a revenue
     benchmark (Clorox: Walmart 26 %). Receivable concentration is left out on
     purpose: a share of year-end receivables is not a share of the business.
     Supplier concentration (purchases benchmark) is kept as its own basis.
  2. Revenue amounts on srt:MajorCustomersAxis divided by total revenue in the
     same context (Lockheed: U.S. Government 53.4 of 75.0 billion). Most of
     these tables split by customer type (commercial, international), so only
     a government, a listed company or a named counterparty survives.
  3. The report's own sentences, for filers that write the number but do not
     tag it (NVIDIA: "sales to one direct customer represented 22% of total
     revenue"). Only the latest fiscal year's sentence counts.

A member's name comes from the filing's label linkbase ("Company A" for
Skyworks, "Apple, Inc." for Cirrus Logic). Named counterparties are matched
to tickers through the SEC's own company list. Unnamed customers ("Customer
A", "one direct customer") are kept with their share: that a single buyer is
two thirds of revenue is the finding, whether or not the company names it.

Pure parsing: no network and no disk. edgar_supply_chain.fetch feeds it.
"""
from __future__ import annotations

import html
import logging
import re
import xml.etree.ElementTree as ET

log = logging.getLogger(__name__)

PARSER_VERSION = 5
MIN_PCT = 0.05  # below this a revenue-amount row is a customer type, not a customer
ANNUAL_FORMS = {"10-K", "20-F", "40-F", "10-KT", "10-K405"}
XL = "{http://www.w3.org/1999/xlink}"

REVENUE_CONCEPTS = {
    "Revenues",
    "RevenueFromContractWithCustomerExcludingAssessedTax",
    "RevenueFromContractWithCustomerIncludingAssessedTax",
    "SalesRevenueNet",
    "SalesRevenueGoodsNet",
}
ALLOWED_DIMS = {"MajorCustomersAxis", "ConcentrationRiskByBenchmarkAxis", "ConcentrationRiskByTypeAxis"}



# ------------------------------------------------------------------ labels


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _camel(member: str) -> str:
    """'crus:AppleIncMember' -> 'Apple Inc' (the fallback when no label exists)."""
    name = member.split(":")[-1]
    name = re.sub(r"Member$", "", name)
    name = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", name)
    return name.replace("U S ", "U.S. ").strip()


def _labels(raw: bytes) -> dict[str, str]:
    """{prefix_LocalName: label} from a label linkbase (or an extension schema
    that embeds one). terseLabel wins over label, label over documentation."""
    root = ET.fromstring(raw)
    loc: dict[str, str] = {}
    arcs: dict[str, list[str]] = {}
    labels: dict[str, list[tuple[str, str]]] = {}
    for el in root.iter():
        n = _local(el.tag)
        if n == "loc":
            loc[el.get(XL + "label") or ""] = (el.get(XL + "href") or "").split("#")[-1]
        elif n == "labelArc":
            arcs.setdefault(el.get(XL + "from") or "", []).append(el.get(XL + "to") or "")
        elif n == "label":
            role = (el.get(XL + "role") or "").rsplit("/", 1)[-1]
            labels.setdefault(el.get(XL + "label") or "", []).append((role, (el.text or "").strip()))
    rank = {"terseLabel": 0, "label": 1, "verboseLabel": 2, "documentation": 3}
    out: dict[str, str] = {}
    for key, href in loc.items():
        found = [lab for to in arcs.get(key, ()) for lab in labels.get(to, ())]
        found = [f for f in found if f[1] and f[0] in rank]
        if found:
            best = min(found, key=lambda f: rank[f[0]])[1]
            out[href] = re.sub(r"\s*\[?\b(?:Member|Domain)\]?\s*$", "", best).strip()
    return out


# ------------------------------------------------------------------ classify

_NUMBER_WORDS = ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
                 "twelve", "fifteen", "twenty")
_NOUNS = (r"customer|company|client|distributor|wholesaler|retailer|oem|licensee|partner|"
          r"reseller|collaborator|collaboration\s+partner|payer|payor|bottler|franchisee|dealer|"
          r"carrier|counterparty|tenant|lessee|purchaser|buyer|vendor|supplier|entity|end[\s-]user|"
          r"insurer|lender|charterer|processor|agent|broker|platform|marketplace|manufacturer|operator|"
          r"shipper|insurance\s+company")
_UNNAMED = re.compile(
    r"(?i)^(?:(?:largest|significant|major|single|key|principal|individual|direct|first|second|"
    r"third|fourth|fifth)\s+)*(?:" + _NOUNS + r")(?:\s+group)?\s*(?:no\.?\s*|number\s+)?"
    r"(?:[a-z]|\d{1,2}|" + "|".join(_NUMBER_WORDS) + r")?$"
)
_UNNAMED_PHRASE = re.compile(
    r"(?i)^(?:(?:one|a|the|our|single|another|largest|significant|major|individual|direct|"
    r"first|second|third|fourth|fifth)\s+)+(?:" + _NOUNS + r")$"
)
# "Customer/licensee (x)", "Customer 1 (a distributor)": the noun leads and no
# name follows it.
_UNNAMED_LEAD = re.compile(r"(?i)^(?:" + _NOUNS + r")\b(?:[\s/]+(?:or\s+)?(?:" + _NOUNS
                           + r"))?\s*(?:\(\w{1,3}\)|[a-z0-9]?)\s*$|^(?:" + _NOUNS
                           + r")\s+(?:[a-z]|\d{1,2}|" + "|".join(_NUMBER_WORDS) + r")\b(?![a-z'])")
# "Distribution Channel Partner A": a role, then a letter or a number.
_UNNAMED_TAIL = re.compile(r"(?i)\b(?:" + _NOUNS + r")\s+(?:[a-z]|\d{1,2}|" + "|".join(_NUMBER_WORDS) + r")$")
# "Single Pharmacy Benefit Client": a quantifier, a description, the role.
_UNNAMED_START = re.compile(r"(?i)^(?:a|one|single|largest|major|significant|additional|another|first|second|"
                            r"third|fourth|fifth|international|domestic|external|wholesale)\b.{0,40}\b(?:"
                            + _NOUNS + r")(?:\s+(?:of|over)\b.{0,40})?$")
# "1st Customer over 10%", "Net Revenues Largest Customer"
_UNNAMED_ANY = re.compile(r"(?i)^\d+(?:st|nd|rd|th)\s+(?:" + _NOUNS + r")\b|\blargest\s+(?:single\s+)?(?:"
                          + _NOUNS + r")\b(?!s)")
# "Five Largest Credit Card Programs": a count, then a plural.
_GROUP_LEAD = re.compile(r"(?i)^(?:the\s+)?(?:top|largest|" + "|".join(_NUMBER_WORDS)
                         + r"|\d{1,2})\b(?:\s+[\w-]+){0,4}?\s+(?:customers|clients|programs|partners|accounts|"
                         r"buyers|distributors|retailers|operators|providers|purchasers|payors|payers|"
                         r"carriers|dealers|wholesalers|licensees|members|plans|brokers|agents|hospitals|"
                         r"utilities|tenants|lessees|airlines|oems|resellers|integrators)$")
# "Customer A, B & C"
_LETTER_LIST = re.compile(r"(?i)\b(?:customers?|clients?|partners?)\s+[a-z]\b(?:\s*(?:,|&|and)?\s*[a-z]\b)+")
_GROUP = re.compile(
    r"(?i)\b(?:(?:top|largest|major|significant|key|principal|" + "|".join(_NUMBER_WORDS)
    + r"|\d{1,2})\s+)+(?:largest\s+|major\s+|significant\s+|direct\s+)?(?:customers|clients|"
    r"distributors|wholesalers|retailers|oems|resellers|bottlers|dealers|tenants|vendors|suppliers|"
    r"partners|payors|payers|providers|service\s+providers|operators|carriers|brokers|agents)\b"
)
_US_GOV = re.compile(
    r"(?i)\b(?:u\.?\s?s\.?|united\s+states|federal|american)\b[^,;]{0,25}\b(?:government|gov't|"
    r"agencies|agency|army|navy|air\s+force|military|department|intelligence)\b|\bdepartment\s+of\s+"
    r"(?:defense|war|energy|veterans|homeland|health|state|justice|the\s+(?:army|navy|air))\b|"
    r"^\s*(?:dod|nasa|usg|u\.?s\.?\s+gov(?:ernment)?)\s*$|\bnational\s+aeronautics\b|"
    r"\bveterans\s+affairs\b|\bintelligence\s+community\b|\bforeign\s+military\s+sales\b|"
    r"(?-i:\bDo[DW]\b)"
)
_NON_US_GOV = re.compile(r"(?i)\b(?:non[\s-]*u\.?\s?s\.?|non[\s-]*united\s+states|foreign(?!\s+military\s+sales)|international|"
                         r"other|state\s+and\s+local|various)\b")
_PLAIN_US_GOV = re.compile(r"(?i)^\s*(?:total\s+)?(?:the\s+)?(?:u\.?\s?s\.?|united\s+states)\s+"
                           r"(?:federal\s+)?government(?:\s+(?:customers?|agencies|total))?\s*$")
# A single government line naming one agency or program, not the whole.
_ONE_AGENCY = re.compile(r"(?i)\b(?:department|dept|dod|veterans|intelligence|navy|army|air\s+force|nasa|"
                         r"program|health\s+and\s+human|homeland|energy|state\s+department|agency\s+for)\b")


def _gov_label(label: str) -> str:
    """'Department Of Defense' -> 'Department of Defense'."""
    lab = re.sub(r"\s+", " ", label).strip()
    lab = re.sub(r"\b(Of|And|The|For|On)\b", lambda m: m.group(1).lower(), lab)
    lab = re.sub(r"\bUS\b", "U.S.", lab)
    return lab[:1].upper() + lab[1:]


_PAYER = re.compile(r"(?i)\b(?:medicare|medicaid)\b")
# A label made only of these words is a customer TYPE, not a customer.
_GENERIC = set("""
u.s. us u s united states america american north south latin central european asian international domestic
foreign non nonus non-u.s. commercial other others and of the all total customer customers client clients
distributor distributors distribution wholesale wholesaler wholesalers retail retailer retailers oem oems
original equipment manufacturer manufacturers contract contracts direct indirect end users user channel
channels partner partners reseller resellers government governments federal state local municipal agency
agencies private public sector segment segments market markets consumer consumers hospital hospitals utility
utilities enterprise enterprises institutional individual residential industrial affiliated unaffiliated
related party parties third top largest major principal key significant primary single one two three four
five six seven eight nine ten group groups account accounts sales revenue revenues europe asia china japan
canada mexico pacific emea apac americas worldwide global region regional rest world outside inside within
national nationwide military service services product products program programs insurance insurers payers
payors managed care plans plan health healthcare systems system self-pay selfpay pay providers provider
network networks carrier carriers operator operators dealer dealers airline airlines automotive auto
aerospace defense energy oil gas mining financial institutions banks bank telecom telecommunications
cable wireless data center centers cloud hyperscale hyperscalers corporate education educational
schools universities school university nonprofit non-profit hospitality travel e-commerce ecommerce
online mass merchant merchants club clubs grocery drug store stores chain chains department specialty
independent pharmacies pharmacy pharmaceutical biotech biotechnology medical device devices life sciences
research academic institutions institution home improvement retailer's subsidiaries subsidiary affiliates
affiliate joint venture ventures jv equity method investee investees licensees licensee collaborators
collaborator collaboration royalty royalties reinsurance reinsurers policyholders members member
transportation logistics shipping marine rail trucking residential-commercial builders builder
homebuilders contractors contractor installers installer integrators integrator value-added var vars
system-integrators tier tier-one tier1 tier-1 hyperscale large small medium mid-sized smb smbs
regulated unregulated wholesale-retail municipalities cooperatives cooperative coop co-op
organizations organization purchasing gpo gpos various manufacturing construction non-residential
nonresidential agricultural agriculture food beverage restaurants restaurant government-sponsored
transactions transaction heavy light u.s telecommunication as percentage net base air railroad catch-up
fees fee consignment arrangements arrangement with patient patients industry semiconductor supply
installation repair remodel new external capacity solutions entities subtotal benefit benefits
up e commerce commodity transition multi modal transport electric natural coal authority street lighting
""".split())
# A member whose own NAME is a plural is a customer class or a sum of
# customers, whatever its label says (CHD's "Major Customer" is
# MajorCustomersMember, 44 %; FAST's "Manufacturing" is ManufacturingCustomersMember).
_PLURAL_MEMBER = re.compile(r"(?:Customers|Clients|Distributors|Dealers|Organizations|Payors|Payers|"
                            r"Governments|Users|Partners|Suppliers|Vendors|Retailers|Wholesalers|Accounts)"
                            r"(?:Member|Domain)?$")
_LEGAL = set("inc inc. incorporated corp corp. corporation co co. company companies ltd ltd. limited plc llc l.l.c. lp l.p. "
             "llp holdings holding group sa s.a. nv n.v. ag se spa s.p.a. bv b.v. gmbh kk ab asa oyj "
             "and its affiliates affiliate subsidiaries subsidiary the &".split())


def _tokens(label: str) -> list[str]:
    return [t for t in re.split(r"[\s,/()\-–]+", label.lower().replace("’", "'")) if t]


def is_generic(label: str) -> bool:
    toks = [t.strip(".'-") for t in _tokens(label)]
    toks = [t for t in toks if t and t not in _LEGAL]
    return not toks or all(t in _GENERIC or t.rstrip("s") in _GENERIC for t in toks)


def _plural(label: str) -> str:
    """'Two specialty pharmacy' -> 'Two specialty pharmacies'."""
    if re.search(r"[^aeiou]y$", label):
        return label[:-1] + "ies"
    return label + "s"


def _sentence_case(s: str) -> str:
    """'Second Largest Customer' -> 'Second largest customer' for a label
    that names no one. Single letters ('Customer A') and acronyms ('OEM',
    'U.S.') keep their capitals."""
    words = s.split()
    out = [words[0][:1].upper() + words[0][1:]] if words else []
    for w in words[1:]:
        acronym = sum(1 for c in w if c.isupper()) >= 2
        keep = len(w) == 1 or acronym or not w[:1].isupper()
        out.append(w if keep else w.lower())
    return " ".join(out)


_GENERIC_WORDS_CASE = set(_NUMBER_WORDS) | {
    "largest", "customer", "customers", "client", "clients", "distributor", "distributors", "partner",
    "partners", "reseller", "resellers", "major", "significant", "single", "direct", "first", "second",
    "third", "fourth", "fifth", "top", "number", "group", "payor", "payer", "entity", "end-user", "user",
    "company", "company's", "wholesaler", "wholesalers", "retailer", "retailers", "key", "principal",
    "licensee", "bottler", "dealer", "dealers", "vendor", "supplier", "suppliers", "tenant", "tenants",
}


def classify(label: str, member: str = "") -> tuple[str, str]:
    """(kind, display label) for one member label: government, group (a sum
    of customers), unnamed (one customer the filing does not name), named, or
    generic (a customer TYPE: dropped)."""
    lab = re.sub(r"\s+", " ", label).strip(" -,")
    local = member.split(":")[-1]
    if re.fullmatch(r"(?:[A-Z]\s){2,}[A-Z]", lab):
        lab = lab.replace(" ", "")  # 'H A P A G L L O Y D'
    if re.match(r"(?i)^(?:no|none)\b", lab) or re.match(r"^(?:No|None)[A-Z][a-z]", local):
        return "generic", lab  # "No channel partner or customer" is the 10 % threshold itself
    camel = _camel(member) if member else ""
    for text in (lab, camel):
        if _PAYER.search(text):
            # "Medicaid MCO" stays apart from "Medicaid"; a "Subtotal" row
            # is named by its member (PNTG: MedicareAndMedicaidMember)
            return "government", re.sub(r"(?i)^total\s+", "", text).replace(" And ", " and ")
        if _US_GOV.search(text) and not _NON_US_GOV.search(text):
            return "government", "U.S. government"
    if re.match(r"(?i)^(?:all\s+)?others?\b|^total\s+other", lab):
        return "generic", lab  # "Other customer", "All others individually less than 10%": the rest
    if re.search(r"(?i)\bcombined\b", lab):
        return "group", lab  # "Delta, United and Continental Combined": names keep their capitals
    if re.fullmatch(r"(?i)(?:the\s+)?(?:" + _NOUNS + r")", lab):
        return "unnamed", "One " + re.sub(r"(?i)^the\s+", "", lab).lower()  # "Customer" alone
    m = re.fullmatch(r"(?i)(customer|client|partner|distributor|payor|payer)s\s+(\w+)", lab)
    if m and (_count_word(m.group(2)) or len(m.group(2)) == 1):
        return "unnamed", _sentence_case(f"{m.group(1)} {m.group(2)}")  # "Customers two"
    n_lead = _count_word(lab.split()[0]) if re.match(r"(?i)^(?:two|three|four|five|six|seven|eight|nine|ten|"
                                                     r"twelve|fifteen|twenty|\d{1,2})\b", lab) else None
    if n_lead and n_lead >= 2:
        if n_lead > 20:
            return "generic", lab
        return "group", _sentence_case(lab if re.search(r"s\b", lab.split()[-1]) or len(lab.split()) > 3
                                       else _plural(lab))  # "Two customer" means two of them
    if _GROUP.search(lab) or _GROUP_LEAD.match(lab) or _LETTER_LIST.search(lab):
        n = _count_word(lab)
        if n == 1 and re.match(r"(?i)^one\b", lab):
            return "unnamed", _sentence_case(re.sub(r"s$", "", lab))  # "One Customers"
        return ("generic", lab) if n and n > 20 else ("group", _sentence_case(lab))
    plural = bool(_PLURAL_MEMBER.search(local))
    quantified = bool(re.search(r"(?i)\b(?:top|largest|major|significant|key|principal|\d+|"
                                + "|".join(_NUMBER_WORDS) + r")\b", lab))
    words = lab.split()
    tail_role = len(words) >= 2 and re.fullmatch(r"(?i)(?:" + _NOUNS + r")", words[-1]) and is_generic(" ".join(words[:-1]))
    if (_UNNAMED.match(lab) or _UNNAMED_PHRASE.match(lab) or _UNNAMED_LEAD.match(lab)
            or _UNNAMED_TAIL.search(lab) or _UNNAMED_START.match(lab) or _UNNAMED_ANY.search(lab)
            or tail_role):
        if plural and not re.match(r"(?i)^(?:one|a|single)\b", lab):
            # a plural member under a singular label: a sum when it is
            # counted or ranked ("Major customers"), else every customer
            if not quantified:
                return "generic", lab
            return "group", _sentence_case(lab if lab.endswith("s") else _plural(lab))
        return "unnamed", _sentence_case(lab)
    if re.search(r"(?i)\b(?:customers|clients|distributors|others?|segments?|organizations|tenants|"
                 r"entities|agencies|governments|programs|platforms|partners|users|providers|payors|"
                 r"payers|plans|members|patients|brokers|agents)\b", lab):
        # a plural with a count is a group of customers, without one a class
        return ("group", _sentence_case(lab)) if _count_word(lab) else ("generic", lab)
    if plural or is_generic(lab):
        return "generic", lab
    return "named", lab


# ------------------------------------------------------------------ names -> tickers

# Renamed, abbreviated or differently styled names a filing uses for a
# counterparty, mapped to its US ticker. None = a real,
# named counterparty with no US listing (it stays named, unlinked).
ALIASES: dict[str, str | None] = {
    "walmart": "WMT", "wal mart": "WMT", "wal-mart": "WMT", "walmart stores": "WMT", "sam's club": "WMT",
    "amazon": "AMZN", "amazon com": "AMZN", "amazon web services": "AMZN", "aws": "AMZN",
    "apple": "AAPL", "mckesson": "MCK", "cardinal health": "CAH", "cardinal": "CAH",
    "amerisourcebergen": "COR", "cencora": "COR", "amerisource bergen": "COR",
    "home depot": "HD", "the home depot": "HD", "lowe's": "LOW", "lowes": "LOW", "costco": "COST",
    "costco wholesale": "COST", "target": "TGT", "kroger": "KR", "dollar general": "DG",
    "dollar tree": "DLTR", "cvs": "CVS", "cvs health": "CVS", "cvs caremark": "CVS", "best buy": "BBY",
    "tractor supply": "TSCO", "autozone": "AZO", "o'reilly": "ORLY", "o'reilly automotive": "ORLY",
    "boeing": "BA", "general motors": "GM", "gm": "GM", "ford": "F", "ford motor": "F", "stellantis": "STLA",
    "tesla": "TSLA", "microsoft": "MSFT", "google": "GOOGL", "alphabet": "GOOGL", "meta": "META",
    "meta platforms": "META", "facebook": "META", "oracle": "ORCL", "dell": "DELL", "dell technologies": "DELL",
    "hp": "HPQ", "hp inc": "HPQ", "hewlett packard": "HPQ", "hewlett packard enterprise": "HPE", "hpe": "HPE",
    "cisco": "CSCO", "intel": "INTC", "qualcomm": "QCOM", "broadcom": "AVGO", "nvidia": "NVDA", "amd": "AMD",
    "advanced micro devices": "AMD", "micron": "MU", "arrow": "ARW", "arrow electronics": "ARW",
    "avnet": "AVT", "verizon": "VZ", "at&t": "T", "at t": "T", "t-mobile": "TMUS", "t mobile": "TMUS",
    "comcast": "CMCSA", "charter": "CHTR", "charter communications": "CHTR", "unitedhealth": "UNH",
    "unitedhealth group": "UNH", "optum": "UNH", "humana": "HUM", "anthem": "ELV", "elevance": "ELV",
    "elevance health": "ELV", "cigna": "CI", "express scripts": "CI", "caterpillar": "CAT", "deere": "DE",
    "john deere": "DE", "lockheed martin": "LMT", "lockheed": "LMT", "raytheon": "RTX", "rtx": "RTX",
    "northrop grumman": "NOC", "general dynamics": "GD", "l3harris": "LHX", "exxonmobil": "XOM",
    "exxon mobil": "XOM", "chevron": "CVX", "shell": "SHEL", "pepsico": "PEP", "coca-cola": "KO",
    "coca cola": "KO", "sysco": "SYY", "us foods": "USFD", "nike": "NKE", "pfizer": "PFE",
    "taiwan semiconductor": "TSM", "tsmc": "TSM", "toyota": "TM", "honda": "HMC", "sony": "SONY",
    "jabil": "JBL", "flex": "FLEX", "flextronics": "FLEX", "sanmina": "SANM", "celestica": "CLS",
    "ups": "UPS", "united parcel service": "UPS", "fedex": "FDX", "union pacific": "UNP",
    "medtronic": "MDT", "abbott": "ABT", "johnson & johnson": "JNJ", "j&j": "JNJ", "merck": "MRK",
    "bristol-myers squibb": "BMY", "bristol myers squibb": "BMY", "eli lilly": "LLY", "lilly": "LLY",
    "novartis": "NVS", "astrazeneca": "AZN", "gsk": "GSK", "sanofi": "SNY", "roche": None,
    "walgreens": None, "walgreens boots alliance": None, "publix": None, "h-e-b": None, "heb": None,
    "aldi": None, "ahold delhaize": None, "loblaw": None, "foxconn": None, "hon hai": None,
    "hon hai precision": None, "samsung": None, "samsung electronics": None, "huawei": None,
    "pegatron": None, "luxshare": None, "wistron": None, "quanta computer": None, "compal": None,
    "inventec": None, "xiaomi": None, "oppo": None, "vivo": None, "lenovo": "LNVGY", "byd": None,
    "airbus": None, "siemens": None, "bosch": None, "robert bosch": None, "continental": None,
    "denso": None, "zf": None, "magna": "MGA", "volkswagen": None, "bmw": None, "mercedes-benz": None,
    "hyundai": None, "kia": None, "nissan": None, "mitsubishi": None, "hitachi": None, "panasonic": None,
    "lg": None, "lg electronics": None, "lg energy solution": None, "sk hynix": None, "asus": None,
    "acer": None, "kaiser permanente": None, "vizient": None, "premier": "PINC", "medline": None,
    "owens & minor": "OMI", "henry schein": "HSIC", "patterson": None, "nestle": None, "unilever": "UL",
    "procter & gamble": "PG", "procter and gamble": "PG", "johnson and johnson": "JNJ", "p&g": "PG", "mondelez": "MDLZ",
    "general mills": "GIS", "kellogg": "K", "kraft heinz": "KHC", "tyson": "TSN", "mcdonald's": "MCD",
    "mcdonalds": "MCD", "starbucks": "SBUX", "yum": "YUM", "chipotle": "CMG", "darden": "DRI",
    "pjm": None, "ercot": None, "caiso": None, "evernorth": "CI", "evernorth health services": "CI",
    "accredo": "CI", "caremark": "CVS", "optumrx": "UNH", "mclane": None, "mclane company": None,
    "northrop": "NOC", "tech data": "SNX", "bp": "BP", "royal dutch shell": "SHEL", "petrobras": "PBR",
    "zim": "ZIM", "cliffs": "CLF", "cleveland cliffs": "CLF", "plains marketing": "PAA", "valero": "VLO",
    "valero marketing": "VLO", "targa": "TRGP", "targa pipeline": "TRGP", "enterprise crude oil": "EPD",
    "chase": "JPM", "chase bank": "JPM", "jpmorgan": "JPM", "jpmorgan chase": "JPM", "deutsche bank": "DB",
    "takeda": "TAK", "astra zeneca": "AZN", "maersk": None, "hapaglloyd": None, "hapag lloyd": None,
    "cma cgm": None, "msc": None, "glencore": None, "safran": None, "sephora": None, "kioxia": None,
    "dow silicones": "DOW", "dow chemical": "DOW", "the dow chemical": "DOW", "gilead": "GILD",
    "gilead sciences": "GILD", "occidental": "OXY", "oxy": "OXY", "c&s wholesale grocers": None, "unfi": "UNFI", "united natural foods": "UNFI", "kehe": None,
    "core-mark": None, "dot foods": None, "ingram micro": "INGM", "td synnex": "SNX", "synnex": "SNX",
    "wpg": None, "wpg holdings": None, "world peace industrial": None, "edom": None,
    # three-letter names the one-word guard would refuse
    "tjx": "TJX", "tjx companies": "TJX", "ibm": "IBM", "hca": "HCA", "hca healthcare": "HCA", "csx": "CSX",
    "archer daniels midland": "ADM", "kla": "KLAC", "bj's": "BJ", "bj's wholesale": "BJ",
}

_DROPPABLE = set("stores store group holdings holding international worldwide global usa us u s america americas "
                 "north corporation company companies inc incorporated co services service trading marketing "
                 "supply affiliates subsidiaries its account accounts customer member wholesale retail "
                 "technologies technology systems solutions enterprises industries brands".split())
_OTHER_PARTY = set("bottlers bottler bottling bottlers' dealers dealer franchisees franchisee cooperative "
                   "members employees licensees".split())


def _norm(name: str) -> str:
    s = name.lower().replace("’", "'").replace("&amp;", "&")
    s = re.sub(r"\.com\b", "", s)
    s = re.sub(r"\([^)]*\)", " ", s)
    s = re.sub(r"[,.]", " ", s).replace("-", " ")
    toks = [t for t in s.split() if t]
    while toks and toks[0] == "the":
        toks = toks[1:]
    while toks and toks[-1] in _LEGAL:
        toks = toks[:-1]
    # "Walmart Inc. and its affiliates" -> walmart
    for stop in ("and its", "and affiliates", "and subsidiaries", "and its affiliates"):
        j = " ".join(toks).find(" " + stop)
        if j > 0:
            toks = " ".join(toks)[:j].split()
    while toks and toks[-1] in _LEGAL:
        toks = toks[:-1]
    return " ".join(toks)


_ALIAS_N = {_norm(k): v for k, v in ALIASES.items()}
# Display spellings a label cannot carry ("HAPAGLLOYD" on a spaced-out label).
_FIXUPS = {"hapaglloyd": "Hapag-Lloyd"}
_TEXT_ONLY_PRIVATE = {_norm(k) for k, v in ALIASES.items() if v is None}


class Resolver:
    """Company name -> ticker, from the SEC's own list of listed companies
    (https://www.sec.gov/files/company_tickers.json). That list is ordered by
    size, so the largest company wins a shared name (GOOGL over GOOG)."""

    def __init__(self, sec_tickers: dict | None = None, linkable: int = 4000) -> None:
        self.index: dict[str, str] = {}
        self.names: dict[str, str] = {}
        self.sec_names: dict[str, str] = {}
        # A name found in free text links only to one of the `linkable`
        # largest companies: Georgia Power's bond line or Entergy Arkansas's
        # notes carry tickers too, and they are the reporter's subsidiaries,
        # not its customers. Tagged XBRL members link to any listed name.
        self.pages: set[str] = set()
        for i, r in enumerate((sec_tickers or {}).values()):
            title = str(r.get("title") or "")
            t = str(r.get("ticker") or "").upper().replace(".", "-")
            n = _norm(title)
            if n and t:
                self.index.setdefault(n, t)
                self.sec_names.setdefault(t, title)
                self.names.setdefault(t, _uncap(title))
                if i < linkable:
                    self.pages.add(t)

    def display(self, ticker: str, label: str) -> str:
        """The company's name for a listed ticker, otherwise the filing's label."""
        return self.names.get(ticker) or _clean_name(label)

    def ticker(self, name: str, *, prefix: bool = True, strict: bool = False) -> tuple[str | None, bool]:
        """(ticker, known) for a counterparty name. known=True with ticker None
        means a recognised company without a US listing. `strict` (free text)
        refuses a bare one-word name a listed company happens to share with an
        ordinary word ('the Pool', 'gold'): it needs an alias or a legal
        suffix ('Pool Corporation') to count."""
        n = _norm(name)
        if not n:
            return None, False
        suffixed = any(w.lower().strip(".,") in _LEGAL - {"the", "and", "&", "its"} for w in name.split()[1:])
        toks = n.split()
        for k in range(len(toks), 0, -1) if prefix else (len(toks),):
            cand = " ".join(toks[:k])
            # "DoW and U.S. Intelligence Community" is not Dow Inc.: a shorter
            # name never ends where the label goes on with "and".
            if k < len(toks) and toks[k] in ("and", "&", "or", "/"):
                continue
            if k == 1 and (cand in _GENERIC or len(cand) < 4) and cand not in _ALIAS_N:
                break
            # "Coca-Cola Bottlers' Sales & Services" buys for the bottlers,
            # not for The Coca-Cola Company: a cut that drops a word naming
            # other parties leaves a different buyer.
            if k < len(toks) and set(toks[k:]) & _OTHER_PARTY:
                continue
            if cand in _ALIAS_N:
                return _ALIAS_N[cand], True
            if cand in self.index:
                if strict and k == 1 and not suffixed:
                    return None, False
                # One word left of a longer name is a guess ("Southern Wine
                # and Spirits" is not Southern Company, "Freedom Roads" not
                # Freedom Holdings) unless all that was cut is corporate
                # filler ("Walmart Stores", "Nokia Group").
                if k == 1 < len(toks) and not set(toks[1:]) <= _DROPPABLE:
                    return None, False
                return self.index[cand], True
        return None, False


# ------------------------------------------------------------------ instance


def _num(text: str | None) -> float | None:
    try:
        return float((text or "").strip())
    except ValueError:
        return None


def _ratio(v: float) -> float | None:
    """A concentration fact as a fraction. Some filers tag 16 for 16 %."""
    if v is None or v <= 0:
        return None
    if v > 1.0:
        v = v / 100.0 if v <= 100 else None
    return v if v and v <= 1.0 else None


def _benchmark(member: str | None) -> str | None:
    m = (member or "").split(":")[-1].lower()
    if not m:
        return None
    if re.search(r"receivable|deposit|loan|asset|inventor(?:y|ies)|backlog|payable|volume|unitssold|"
                 r"gallons|barrels", m):
        return "other"  # Coca-Cola Consolidated's "bottle/can sales volume": cases, not revenue
    if re.search(r"segment", m) or (not (member or "").startswith("us-gaap:") and re.search(
            r"collaborat|supplyagreement|licens|royalt|grant|productline|subscription", m)):
        return "other"  # a share of one kind of revenue (ARS Pharma's "revenue under collaboration agreements")
    if re.search(r"purchase|costofgoods|costofrevenue|costofsales|supplier|vendor|material", m):
        return "purchases"
    if re.search(r"revenue|sales|income", m):
        return "revenue"
    return "other"


def parse_instance(raw: bytes) -> dict:
    """Concentration facts, revenue-by-customer amounts and the note text of
    one annual report's instance."""
    root = ET.fromstring(raw)
    contexts: dict[str, tuple[dict[str, str], str | None, str | None]] = {}
    for el in root:
        if _local(el.tag) != "context":
            continue
        dims: dict[str, str] = {}
        start = end = None
        for sub in el.iter():
            n = _local(sub.tag)
            if n in ("explicitMember", "typedMember"):
                dims[(sub.get("dimension") or "").split(":")[-1]] = (sub.text or "").strip()
            elif n == "startDate":
                start = (sub.text or "").strip()
            elif n in ("endDate", "instant"):
                end = (sub.text or "").strip()
        contexts[el.get("id") or ""] = (dims, start, end)

    dei: dict[str, str] = {}
    conc: list[dict] = []
    amounts: list[dict] = []
    totals: dict[tuple[str, str | None, str | None], float] = {}
    texts: list[str] = []
    for el in root:
        name = _local(el.tag)
        if name in ("DocumentFiscalYearFocus", "DocumentPeriodEndDate", "DocumentType",
                    "EntityRegistrantName", "CurrentFiscalYearEndDate"):
            dei.setdefault(name, (el.text or "").strip())
            continue
        if name.endswith("TextBlock") or name.endswith("Explanatory"):
            if el.text and re.search(r"%|percent", el.text):
                texts.append(el.text)
            continue
        ctx = contexts.get(el.get("contextRef") or "")
        if not ctx:
            continue
        dims, start, end = ctx
        if name.startswith("ConcentrationRiskPercentage"):
            if "MajorCustomersAxis" not in dims or set(dims) - ALLOWED_DIMS:
                continue
            v = _ratio(_num(el.text))
            if v is None:
                continue
            conc.append({"member": dims["MajorCustomersAxis"], "pct": v, "start": start, "end": end,
                         "benchmark": dims.get("ConcentrationRiskByBenchmarkAxis"),
                         "type": dims.get("ConcentrationRiskByTypeAxis")})
        elif name in REVENUE_CONCEPTS:
            v = _num(el.text)
            if v is None:
                continue
            if not dims:
                totals.setdefault((name, start, end), v)
            elif set(dims) == {"MajorCustomersAxis"}:
                amounts.append({"concept": name, "member": dims["MajorCustomersAxis"], "value": v,
                                "start": start, "end": end})
    return {"dei": dei, "conc": conc, "amounts": amounts, "totals": totals, "texts": texts}


def _days(a: str | None, b: str | None) -> int:
    import datetime as dt
    try:
        return (dt.date.fromisoformat(b[:10]) - dt.date.fromisoformat(a[:10])).days
    except (TypeError, ValueError):
        return 0


def _sane_fy(fy: int | None, period_end: str | None) -> int | None:
    """The fiscal year a report names itself by. A few filers carry last
    year's DocumentFiscalYearFocus into the new report (Post Holdings' year to
    September 2025 tagged 2024, Federal Realty's calendar 2025 tagged 2024):
    a year ending April or later is named by its end year, one ending January
    to March by either year."""
    try:
        y, m = int(str(period_end)[:4]), int(str(period_end)[5:7])
    except (TypeError, ValueError):
        return fy
    if fy in ({y} if m >= 4 else {y - 1, y}):
        return fy
    return y if m >= 3 else y - 1


def _latest_annual(rows: list[dict], period_end: str | None) -> list[dict]:
    """The facts of the latest full fiscal year (duration 300+ days)."""
    full = [r for r in rows if r.get("start") and _days(r["start"], r["end"]) >= 300]
    if not full:
        return []
    end = max(r["end"] for r in full)
    if period_end and abs(_days(end, period_end)) > 40:
        return []  # the newest tagged year is not the report's year
    return [r for r in full if r["end"] == end]


# ------------------------------------------------------------------ text

_ABBR = [("U.S.", "US"), ("U. S.", "US"), ("Inc.", "Inc"), ("Corp.", "Corp"), ("Co.", "Co"),
         ("Ltd.", "Ltd"), ("No.", "No"), ("L.P.", "LP"), ("N.V.", "NV"), ("S.A.", "SA"), ("approx.", "approximately"),
         ("i.e.", "ie"), ("e.g.", "eg"), ("vs.", "vs"), ("Dept.", "Department")]
_PCT = r"(\d{1,3}(?:\.\d+)?)\s?(?:%|percent\b)"
_VERB = (r"(?:accounted\s+for|represented|comprised|constituted|made\s+up|amounted\s+to|totaled|"
         r"were|was)")
_QUAL = (r"(?:\s+(?:approximately|about|roughly|nearly|almost|over|more\s+than|less\s+than|around|"
         r"an\s+aggregate\s+of|in\s+the\s+aggregate|a\s+combined|combined|each|individually|"
         r"collectively|in\s+total|a\s+total\s+of|of|for))*")
_RX = re.compile(
    rf"(?i)\b{_VERB}{_QUAL}\s+(?P<pcts>{_PCT}(?:\s*(?:,|and|,\s*and)\s*{_PCT})*)(?=(?P<tail>[^;]{{0,140}}))"
)
_TAIL_REVENUE = re.compile(
    r"(?i)^[^;]{0,90}?\b(?:revenue|revenues|net\s+sales|sales|turnover|net\s+product\s+sales)\b"
)
_TAIL_PURCHASES = re.compile(
    r"(?i)^[^;]{0,90}?\b(?:purchases|cost\s+of\s+(?:goods|sales|revenue|products)|inventory\s+purchases|"
    r"raw\s+materials?\s+purchases)\b"
)
_NEG = re.compile(r"(?i)\b(?:no\s+(?:single|one|other|individual)|none\s+of|did\s+not|neither|no\s+customer|"
                  r"no\s+customers|not\s+(?:more|exceed)|less\s+than\s+10|any\s+(?:one|single)\s+customer)\b")
_GEO = re.compile(r"(?i)\b(?:outside|international|foreign|countr(?:y|ies)|region|headquartered|located|"
                  r"domestic|europe|asia|china|japan|americas|emea|apac|geographic|territor|by\s+state)")
_PRODUCT = re.compile(r"(?i)\b(?:product|products|program|programs|segment|segments|brand|brands|"
                      r"category|categories|platform|franchise|drug|therap|vaccine|sales\s+of|"
                      r"subscription|license|royalt)")
_SUPPLIERISH = re.compile(r"(?i)\b(?:suppliers?|vendors?|branded|manufactured\s+by|purchased\s+from|"
                          r"products\s+(?:from|of|manufactured)|"
                          r"sourced\s+from|licensors?)\b")
_CUSTOMERISH = re.compile(r"(?i)\b(?:customers?|clients?|distributors?|wholesalers?|retailers?|"
                          r"licensees?|partners?|purchasers?|buyers?|sales\s+to|sold\s+to|revenue\s+from|"
                          r"revenues\s+from)\b")
_UNNAMED_TEXT = re.compile(
    r"(?i)\b(?:customer|client|distributor|wholesaler|retailer|oem|licensee|partner)\s+(?:[A-Z]|\d{1,2})\b"
    r"(?![a-z])|\b(?:one|a|single|another|our\s+largest|the\s+largest|largest|our\s+most\s+significant)"
    r"(?:\s+(?:significant|major|large|individual|direct|other|commercial))*\s+"
    r"(?:customer|client|distributor|wholesaler|retailer|oem|licensee|partner)\b"
)
_TEXT_GROUP = re.compile(
    r"(?i)\b(?:(?:our|the)\s+)?(?:(?:top|largest|next|" + "|".join(_NUMBER_WORDS) + r"|\d{1,2})\s+)+"
    r"(?:(?:largest|major|significant|direct)\s+)*(?:customers|clients|distributors|"
    r"wholesalers|retailers)\b"
)
_STOP_CAPS = set("""
sales revenue revenues net our the a an in for during fiscal year years company company's customer customers
one two three four five largest total product products services service united states government federal
department of and its no each as at by from to these this that such these with approximately percent
international domestic other others significant major we management segment segments note notes table
during annual quarter quarters first second third fourth period periods
""".split())


def _protect(text: str) -> str:
    for a, b in _ABBR:
        text = text.replace(a, b)
    return text


def _plain(fragment: str) -> str:
    t = html.unescape(re.sub(r"<[^>]+>", " ", html.unescape(fragment)))
    t = t.replace("\xa0", " ").replace("​", " ")
    return re.sub(r"\s+", " ", t).strip()


def _sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.;])\s+(?=[A-Z(])", _protect(text)) if s]


def _caps_spans(subject: str) -> list[tuple[str, int]]:
    """Capitalised runs ('Walmart Inc and its affiliates' -> 'Walmart Inc')
    close enough to the verb to be its subject: within 110 characters, and
    no figure in between. A name further back sits in some table the
    sentence splitter glued on ('Gold $ 11,880,601 ... In 2025, precious
    metals accounted for 99.5%'). With each span, where it starts."""
    out = []
    # "and" splits: "RTX Corporation and GE Aerospace" are two buyers
    for m in re.finditer(r"(?:[A-Z][\w'&.\-]*|&)(?:\s+(?:[A-Z][\w'&.\-]*|&|of|de))*", subject):
        gap = subject[m.end():]
        if len(gap) > 110 or "$" in gap or re.search(r"\d", re.sub(r"\b(?:19|20)\d\d\b", "", gap)):
            continue
        words = m.group(0).split()
        start = m.start()
        while words and words[0].lower() in _STOP_CAPS:
            start += len(words[0]) + 1
            words = words[1:]
        if words:
            out.append((" ".join(words), start))
    return out


def _year_list(sentence: str) -> list[int]:
    """The years a sentence LISTS ('in 2025, 2024 and 2023'), in order. A
    period's two ends ('September 30, 2025 to June 28, 2026') are no list."""
    m = re.search(r"\b20\d\d(?:\s*,\s*(?:and\s+)?20\d\d|\s+and\s+20\d\d)+\b", sentence)
    return [int(y) for y in re.findall(r"20\d\d", m.group(0))] if m else []


def _pick_pct(pcts: list[float], sentence: str, years_wanted: list[int]) -> float | None:
    """The latest year's share from '21%, 19% and 18% ... in 2025, 2024 and
    2023' (either order), or the only one when the sentence names one year."""
    years = list(dict.fromkeys(int(y) for y in re.findall(r"\b(20\d\d)\b", sentence)))
    if not years or not years_wanted:
        return pcts[0] if len(pcts) == 1 or not years else None
    key = next((y for y in years_wanted if y in years), None)
    if key is None:
        return None  # a sentence about an earlier year
    if len(pcts) == 1:
        listed = _year_list(sentence)
        return pcts[0] if len(years) == 1 or (listed and listed[0] == key) or years[0] == key else None
    listed = _year_list(sentence) or years
    if len(pcts) == len(listed) and key in listed:
        return pcts[listed.index(key)]
    return None


# "Southern Power's largest customer", "CompX's ten largest customers": a
# subsidiary's own count, inside its parent's report
_OTHER_ENTITY = re.compile(r"\b[A-Z][\w&.]*(?:\s+[A-Z][\w&.]*)*['’]s?\s+(?:(?:\w+|\d+)\s+)?"
                           r"(?:largest|major|significant|top|principal)\b")
_AT_DATE = re.compile(r"(?i)\b(?:as\s+of|at)\s+(?:the\s+end\s+of|(?:january|february|march|april|may|june|july|"
                      r"august|september|october|november|december)\b)")
_SENT_CUE = re.compile(r"(?i)\b(?:customers?|clients?|sales\s+to|sold\s+to|revenues?\s+from|distributors?|"
                       r"wholesalers?|retailers?|licensees?|purchas\w*|buyers?|payors?|payers?)\b")


_MONTHS = r"(?:January|February|March|April|May|June|July|August|September|October|November|December)"
_DEN = re.compile(r"(?i)\bof\s+(?P<den>[^.;%]{0,80}?)\b(?:sales|revenues?|turnover|purchases)\b")
_DEN_FILLER = re.compile(r"(?i)(?:\s+(?:net|total|consolidated|annual|gross|aggregate|product|operating|"
                         r"worldwide|global))+\s*$")
_POSSESSIVE = re.compile(r"([A-Z][\w&.\-]*(?:\s+(?:[A-Z][\w&.\-]*|&|of))*)\s*['’]s?\s*$")


def _own_denominator(clause: str, self_words: set[str], subject: str = "") -> bool:
    """Whether the share in front of `clause` is of the REPORTER's sales:
    not a segment's ('of our Garden segment's net sales', 'customers in our
    Flavor Solutions segment ... of our global Flavor Solutions sales') and
    not another entity's ('of Weetabix's net sales'). 'Of HP's net revenue'
    in HP's own report is its own."""
    m = _DEN.search(clause)
    if not m:
        return True
    raw = m.group("den")
    den = _DEN_FILLER.sub("", " " + raw.strip()).strip()
    if re.search(r"(?i)\bsegments?\b|\bdivisions?\b|\bbusiness\s+units?\b|\breportable\b", den):
        return False
    if re.search(r"(?i)\bsegments?\b", subject[-200:]) and not re.search(
            r"(?i)\b(?:consolidated|total|company|our|we|group)\b", raw):
        return False  # "the Renewables Segment has two customers that each accounted for 50% of its net sales"
    for seg in re.findall(r"([A-Z][\w&]*(?:\s+[A-Z][\w&]*)*)\s+(?:segment|division)", subject[-240:]):
        if seg.lower() not in ("our", "the", "each") and seg in den:
            return False
    p = _POSSESSIVE.search(den)
    if not p:
        return True
    words = {w.lower() for w in re.findall(r"[A-Za-z]+", p.group(1))} - {"of", "the", "and"}
    return not words or words <= self_words


def text_rows(texts: list[str], years_wanted: list[int], resolver: Resolver, self_tickers: set[str]) -> list[dict]:
    rows: list[dict] = []
    self_words = {"company", "group", "inc", "corporation", "corp", "holdings"} | {t.lower() for t in self_tickers}
    for t in self_tickers:
        self_words |= {w.lower() for w in re.findall(r"[A-Za-z]+", resolver.names.get(t, ""))}
    for frag in texts:
        for sent in _sentences(_plain(frag)):
            if len(sent) > 900 or not re.search(r"%|percent", sent):
                continue
            last = 0
            found_rx = list(_RX.finditer(sent))
            for mi, m in enumerate(found_rx):
                subject = sent[last:m.start()]
                last = m.end()
                tail = m.group("tail")
                basis = ("revenue" if _TAIL_REVENUE.search(tail)
                         else "purchases" if _TAIL_PURCHASES.search(tail) else None)
                if basis is None:
                    continue
                if re.search(r"(?i)^[^;]{0,60}?\bsegment", tail) or re.search(
                        r"(?i)\beach\s+segment|\bsegment['’]s\s+(?:total|net)", sent[:m.start()]):
                    continue  # "...24% of each segment's net sales": not the company's revenue
                # what this share is OF, up to the next share in the sentence;
                # a bracketed aside ("(2024 - three customers ... 99%)") is
                # last year's and says nothing about this one
                # The denominator of a list ("Home Depot 37%, Walmart 29% and
                # Lowe's 14% of our Garden segment's net sales") comes after
                # the last share; the year of each share before the next one.
                rest = re.sub(r"\([^)]*\)", " ", sent[m.end("pcts"):].split(";", 1)[0])
                stop = found_rx[mi + 1].start() if mi + 1 < len(found_rx) else len(sent)
                clause = re.sub(r"\([^)]*(?:\)|$)", " ", sent[m.end("pcts"):stop].split(";", 1)[0])
                if not _own_denominator(rest, self_words, sent[:m.start()]):
                    continue  # "29.9% of Post Consumer Brands's net sales": a segment's, not the company's
                clause_years = {int(y) for y in re.findall(r"\b(20\d\d)\b", clause)}
                if clause_years and years_wanted and not clause_years & set(years_wanted):
                    continue  # "... 29.2% and 15.4%, respectively, of our net sales for 2024": last year
                dated = {int(y) for y in re.findall(_MONTHS + r"\s+\d{1,2},?\s+(20\d\d)", clause)}
                if dated and years_wanted and years_wanted[0] not in dated:
                    continue  # "for the year ended January 31, 2025" in the report to January 2026
                subj = subject[-220:]
                if _NEG.search(subj) or (_GEO.search(subj) and not _US_GOV.search(subj)):
                    continue
                if _AT_DATE.search(subj):
                    continue  # "At December 31, one customer accounted for 10%": a receivable
                if re.search(r"(?i)\b(?:one|two|three|four|five|six)\s*,\s*(?:and\s+)?(?:one|two|three|four|five|six)\b", subj):
                    continue  # "three, two, and two significant customers, respectively": counts per year
                oe = _OTHER_ENTITY.search(subj)
                if oe and not re.search(r"(?i)\bcompany['’]s\b", subj) and not (
                        {w.lower() for w in re.findall(r"[A-Za-z]+", oe.group(0).split("'")[0].split("’")[0])}
                        - _STOP_CAPS <= self_words):
                    continue  # "Southern Power's largest customer": a subsidiary's own count ("Titan's" in Titan's own report is fine)
                near_years = [int(y) for y in re.findall(r"\b(20\d\d)\b", subj[-80:])]
                if near_years and years_wanted and not set(near_years) & set(years_wanted) \
                        and len(_year_list(subj)) < 2:
                    continue  # "(2024 - three customers accounted for 99%": last year's count
                if basis == "revenue" and (_SUPPLIERISH.search(subj) or _SUPPLIERISH.search(sent[:m.start()])):
                    continue  # "three branded suppliers ... 46% of our net sales": a vendor share
                if re.match(r"(?i)\s*(?:were|was)\b", sent[m.start():]) and not (
                        _CUSTOMERISH.search(subj) or _US_GOV.search(subj) or re.search(r"(?i)\bmedicare\b", subj)):
                    continue  # "...rate of return ... was 8.43%": 'was' needs a buyer in the subject
                pcts = [float(x) / 100 for x in re.findall(_PCT, m.group("pcts"))]
                pcts = [p for p in pcts if 0 < p <= 1]
                if not pcts:
                    continue
                # "accounted for more than 10%" restates the disclosure
                # threshold; "less than 1%" is a bound. Neither is a share.
                lead = sent[max(0, m.start("pcts") - 30):m.start("pcts")]
                after = sent[m.end("pcts"):m.end("pcts") + 20]
                if re.search(r"(?i)(?:less\s+than|under|below|up\s+to)\s*$", lead):
                    continue
                if any(abs(p - 0.10) < 1e-9 for p in pcts) and (
                        re.search(r"(?i)(?:more\s+than|over|greater\s+than|in\s+excess\s+of|at\s+least|exceed\w*)\s*$", lead)
                        or re.search(r"(?i)^\s*(?:or\s+(?:more|greater)|and\s+above)", after)):
                    continue
                respectively = bool(re.search(r"(?i)\brespectively\b", tail + m.group(0)[:40]))
                found = _subject_entities(subj, resolver, self_tickers)
                if not found:
                    continue
                if any(f["kind"] in ("ticker", "named") for f in found) and not _SENT_CUE.search(sent):
                    continue  # "BMW accounted for 19%": a brand's share of sales, not a buyer
                n_group = _count_word(found[0]["label"]) if found[0]["kind"] == "group" else None
                year_mapped = len(_year_list(sent)) == len(pcts)
                lettered = len(found) > 1 and all(f["kind"] == "unnamed" for f in found)
                summed = re.search(r"(?i)\b(?:aggregate|collectively|combined|together|in\s+total)\b", subj)
                if len(found) > 1 and (respectively or lettered) and len(pcts) == len(found):
                    pairs = list(zip(found, pcts))
                elif len(found) == 1 and n_group and n_group == len(pcts) >= 2 and not year_mapped and not summed:
                    # "two customers represented 11% and 27%": one row each,
                    # named by rank because the filing names none of them
                    noun = re.sub(r"s$", "", found[0]["label"].split()[-1].lower())
                    ranks = ["Largest", "Second largest", "Third largest", "Fourth largest", "Fifth largest"]
                    if re.search(r"(?i)\bnext\b", subj):
                        ranks = ranks[1:]  # "our next two largest customers"
                    pairs = [({"kind": "unnamed", "label": f"{ranks[i] if i < len(ranks) else 'Another'} {noun}",
                               "ticker": None}, p)
                             for i, p in enumerate(sorted(pcts, reverse=True))]
                else:
                    pct = _pick_pct(pcts, sent, years_wanted)
                    if pct is None:
                        continue
                    # "two customers each accounted for 11%", not "in each of the years"
                    each = bool(re.search(r"(?i)\b(?:customers?|clients?|distributors?|which|that|who)\s+each\b|"
                                          r"\beach\s+(?:accounted|represented|comprised|of\s+(?:these|which|whom))\b",
                                          subj + m.group(0)[:60]))
                    if found[0]["kind"] == "group" and each:
                        n = _count_word(found[0]["label"])
                        pairs = [({"kind": "unnamed", "label": "One customer", "ticker": None}, pct)] * (n or 1)
                    elif each and len(found) > 1:
                        pairs = [(e, pct) for e in found]  # "RTX and GE Aerospace each represented 11%"
                    elif len(found) > 1 and re.search(
                            r"(?i)\b(?:collectively|combined|together|in\s+the\s+aggregate)\b", subj + m.group(0)[:60]):
                        continue  # a sum over several names belongs to none of them
                    elif any(f.get("_listed") for f in found) and not each:
                        continue  # "Occidental ("Oxy") and Devon ... 59 percent": a sum, not one buyer
                    else:
                        pairs = [(found[0], pct)]
                for ent, pct in pairs:
                    if _PRODUCT.search(subj) and ent["kind"] in ("unnamed", "group") and not _CUSTOMERISH.search(subj):
                        continue
                    if pct < 0.095:
                        continue  # below the 10 % disclosure line a sentence is about something else
                    if ent["kind"] == "government" and basis == "purchases":
                        continue  # the government sells nothing here: a tariff or a quota sentence
                    ent = {k: v for k, v in ent.items() if not k.startswith("_")}
                    rows.append({**ent, "pct": round(pct, 4), "basis": basis, "source": "text",
                                 "side": "supplier" if basis == "purchases" else "customer",
                                 "evidence": (subj[-120:] + m.group(0)[:120]).strip()[:240]})
            # The other word order, the buyer after the share: "We derived
            # 72% of our total consolidated sales from the US Government",
            # "81%, 80%, and 81%, respectively, of our revenues were
            # generated from the US Navy". Government only: a company named
            # this way is too often a product line.
            for g in _RX_GOV_TAIL.finditer(sent):
                if _NEG.search(sent[max(0, g.start() - 60):g.start()]):
                    continue
                pcts = [float(x) / 100 for x in re.findall(_PCT, g.group("pcts"))]
                pct = _pick_pct(pcts, sent, years_wanted) if pcts else None
                if pct is None or not (0.095 <= pct <= 1):
                    continue
                rows.append({"kind": "government", "label": "U.S. government", "ticker": None,
                             "pct": round(pct, 4), "basis": "revenue", "source": "text", "side": "customer",
                             "evidence": g.group(0)[:240]})
    return rows


_RX_GOV_TAIL = re.compile(
    rf"(?i)(?P<pcts>{_PCT}(?:\s*(?:,|and|,\s*and)\s*{_PCT})*)(?:,?\s*respectively,?)?\s+of\s+"
    r"(?:our|its|the\s+company['’]s|total|consolidated)\b[^.;%]{0,50}?\b(?:revenues?|sales)\b[^.;%]{0,60}?"
    r"\b(?:from|to|with)\s+(?:the\s+)?(?:US|U\.\s?S\.|United\s+States|federal)\s+(?:federal\s+)?"
    r"(?:government|navy|army|air\s+force|military)\b"
)


def _clean_name(name: str) -> str:
    """'McLane Company, Inc.' -> 'McLane'; 'SAFRAN' -> 'Safran' (a filer's
    capitals are its typography, not the name; short acronyms stay)."""
    name = re.sub(r"\s*\((?:[\"“”']|the\s)[^)]*\)?\s*$", "", name)  # 'BP Gas Marketing Limited ("BP")'
    words = name.replace(",", " ").split()
    legal = {w.strip(".") for w in _LEGAL}
    while words and words[-1].lower().strip(".") in legal:
        words = words[:-1]
    words = [w.capitalize() if w.isupper() and len(w) > 4 and w.isalpha() else w for w in words]
    out = " ".join(words) or name
    return out[:1].upper() + out[1:]


def _short_name(name: str) -> str:
    """'The Kroger Co.' -> 'Kroger', 'Walmart Inc.' -> 'Walmart': a name
    inside a sentence-like label."""
    name = re.sub(r"\s*\((?:The|the)\)$", "", name)
    name = re.sub(r"^The\s+", "", name)
    return _clean_name(name)


_SMALL_WORDS = {"of", "and", "the", "de", "for"}


def _uncap(name: str) -> str:
    """A company name the SEC spells in capitals ('HELEN OF TROY LTD') in
    ordinary case ('Helen of Troy Ltd'). A name with any lower case letter is
    the company's own spelling and stays ('NVIDIA Corporation', 'TD SYNNEX
    Corporation'); so does a one-word brand ('HEICO') and a short or mixed
    token ('W&T', 'B'). A listing's 'J.M. Smucker Company (The)' gets its
    article back in front."""
    name = re.sub(r"^(.+?),?\s+\(([A-Z][a-z]+)\)$", r"\2 \1", name)  # 'Lilly (Eli)' -> 'Eli Lilly'
    words = name.split()
    if len(words) < 2:
        return name
    if any(c.islower() for c in name):
        # a mixed-case name keeps its spelling but not a capitalised
        # filler word: 'Plains ALL American Pipeline'
        filler = {"ALL": "All", "AND": "and", "OF": "of", "THE": "the"}
        return " ".join(filler.get(w, w) if i else w for i, w in enumerate(words))
    out = []
    for i, w in enumerate(words):
        core = w.strip(".,")
        if i and core.lower() in _SMALL_WORDS:
            out.append(w.lower())
        elif core.isalpha() and len(core) > 2:
            out.append(w.capitalize())
        else:
            out.append(w)
    return " ".join(out)


def _count_word(label: str) -> int | None:
    for w in re.findall(r"(?i)\b(\w+)\b", label):
        w = w.lower()
        if w.isdigit():
            return int(w)
        if w in _NUMBER_WORDS:
            return _NUMBER_WORDS.index(w) + 1 if w != "twelve" else 12
    return None


def _subject_entities(subj: str, resolver: Resolver, self_tickers: set[str]) -> list[dict]:
    """The counterparties a sentence's subject names, in order."""
    out: list[dict] = []
    if _US_GOV.search(subj) and not _NON_US_GOV.search(subj) and not re.search(
            r"(?i)\b(?:gpos?|group\s+purchasing|distributors|wholesalers|retailers|commercial)\b", subj):
        out.append({"kind": "government", "label": "U.S. government", "ticker": None})
    if re.search(r"(?i)\bmedicare\b", subj) and not out:
        both = re.search(r"(?i)\bmedicaid\b", subj)
        out.append({"kind": "government", "label": "Medicare and Medicaid" if both else "Medicare", "ticker": None})
    for span, start in _caps_spans(subj):
        if _US_GOV.search(span):
            continue
        # "Revenues from Gilead accounted for 97%": a bare one-word name is
        # trusted when the sentence itself says it is a buyer.
        cue = re.search(r"(?i)(?:sales\s+to|revenues?\s+from|customer,?|client,?)\s*$", subj[:start]) or \
            len(subj) - (start + len(span)) <= 2
        t, known = resolver.ticker(span, strict=not cue)
        if not known:
            continue
        norm = _norm(span)
        if t is None and not any(norm.startswith(k) for k in _TEXT_ONLY_PRIVATE):
            continue
        if t and t in self_tickers:
            continue
        # Free text only links to one of the largest listed companies (or one
        # we know by name): Georgia Power's bond line or Entergy Arkansas's
        # notes are the reporter's own subsidiaries, not its customers.
        if t and t not in resolver.pages and norm not in _ALIAS_N:
            continue
        label = resolver.display(t, span) if t else _clean_name(span)
        if any(e.get("ticker") == t and t for e in out):
            continue
        out.append({"kind": "ticker" if t else "named", "label": label, "ticker": t,
                    # "...and Devon", "...four customers, including PACCAR": one of several
                    "_listed": bool(re.search(r"\band\s*(?:\([^)]*\)\s*)?$", subj[:start])
                                    or re.search(r"(?i)\bincluding\b", subj[:start])
                                    # "Stellantis, Renault, Toyota, Ford ... 50%": a list
                                    or re.match(r",\s*(?!(?:Inc|Corp|LLC|Ltd|LP|L\.P|NV|N\.V|SA|S\.A|plc|PLC|Co|"
                                                r"Company|AG|SE)\b)[A-Z]", subj[start + len(span):])
                                    or re.search(r"(?i)\b(?:collectively|combined|in\s+the\s+aggregate|"
                                                 r"in\s+aggregate|together)\b", subj))})
    if out:
        return out
    def near(m: re.Match | None) -> re.Match | None:
        # the phrase must be the verb's subject, not a row of some table
        # further back ('Customer A 21.7% 19.7% ... one service provider')
        if m is None:
            return None
        gap = subj[m.end():]
        return None if "$" in gap or re.search(r"\d", re.sub(r"\b(?:19|20)\d\d\b", "", gap)) else m
    # "Customer D, Customer E and Customer G accounted for 50%, 20% and 10%"
    lettered = [m for m in _UNNAMED_TEXT.finditer(subj) if re.search(r"\s(?:[A-Z]|\d{1,2})$", m.group(0))]
    if len(lettered) >= 2 and near(lettered[-1]):
        seq = [lettered[-1]]
        for prev in reversed(lettered[:-1]):
            if re.fullmatch(r"\s*(?:,|and|&|,\s*and)\s*", subj[prev.end():seq[0].start()]):
                seq.insert(0, prev)
            else:
                break
        if len(seq) >= 2:
            return [{"kind": "unnamed", "label": _sentence_case(m.group(0).strip()), "ticker": None} for m in seq]
    g = near(([None] + list(_TEXT_GROUP.finditer(subj)))[-1])
    # "top 10 end customers, either directly or through a distributor": a
    # buyer after 'through' or 'via' is the channel, not the subject.
    u = near(([None] + [x for x in _UNNAMED_TEXT.finditer(subj)
                        if not re.search(r"(?i)\b(?:through|via|by|or)\s+$", subj[:x.start()])])[-1])
    if u and (not g or u.start() > g.start()):
        lab = re.sub(r"\s+", " ", u.group(0)).strip()
        lab = re.sub(r"(?i)^(?:a|our|the)\s+", "", lab)
        if re.fullmatch(r"(?i)(?:" + _NOUNS + r")", lab):
            lab = "One " + lab.lower()
        return [{"kind": "unnamed", "label": _sentence_case(lab), "ticker": None}]
    if g:
        lab = re.sub(r"(?i)^(?:our|the)\s+", "", re.sub(r"\s+", " ", g.group(0)).strip())
        n = _count_word(lab)
        if n and n > 20:
            return []
        return [{"kind": "group", "label": _sentence_case(lab), "ticker": None}]
    return []


# ------------------------------------------------------------------ one filing


def extract(raw: bytes, label_raw_fn, resolver: Resolver, self_tickers: set[str]) -> dict:
    return extract_parsed(parse_instance(raw), label_raw_fn, resolver, self_tickers)


def extract_parsed(inst: dict, label_raw_fn, resolver: Resolver, self_tickers: set[str]) -> dict:
    """extract() on an instance already read into parse_instance()'s shape:
    the history builder feeds it the SEC's notes data sets instead of one
    filing's XML, so the same rules apply to every year."""
    dei = inst["dei"]
    period_end = dei.get("DocumentPeriodEndDate")
    try:
        fy = int(dei.get("DocumentFiscalYearFocus") or 0) or None
    except ValueError:
        fy = None
    fy = _sane_fy(fy, period_end)

    conc = _latest_annual(inst["conc"], period_end)
    amounts = _latest_annual(inst["amounts"], period_end)
    members = {r["member"] for r in conc} | {r["member"] for r in amounts}
    custom = {m for m in members if not m.startswith(("us-gaap:", "srt:", "dei:"))}
    labels: dict[str, str] = {}
    if custom:
        try:
            labels = label_raw_fn() or {}
        except Exception as exc:  # noqa: BLE001 — camel-case names still work
            log.info("customers: labels unavailable: %s", exc)

    def label_of(member: str) -> str:
        lab = labels.get(member.replace(":", "_")) or _camel(member)
        return re.sub(r"\s*\[?\b(?:Member|Domain)\]?\s*$", "", lab).strip() or _camel(member)

    # A bare "Customer" member that carries the total of the lettered ones
    # (BUUU: "Customer" 60.1 % = Customer A to E; Charge's "One Customer"
    # 100 % beside its Customer A 100 %) is a sum, not one more buyer.
    def bare(member: str) -> bool:
        return bool(re.fullmatch(r"(?i)(?:one\s+|other\s+)?(?:customer|supplier|client|vendor)s?", label_of(member)))
    totals: set[int] = set()
    by_bench: dict[tuple, list[dict]] = {}
    for r in conc:
        by_bench.setdefault((r["benchmark"], r["type"]), []).append(r)
    for rs in by_bench.values():
        for r in rs:
            if bare(r["member"]):
                rest = sum(x["pct"] for x in rs if x is not r and not bare(x["member"]))
                if rest and abs(rest - r["pct"]) <= 0.011:
                    totals.add(id(r))

    rows: list[dict] = []
    gov: list[tuple[str, str, float, str]] = []  # (raw label, basis, pct, member) per U.S. government line
    for r in conc:
        if id(r) in totals:
            continue
        bench = _benchmark(r["benchmark"])
        typ = (r["type"] or "").split(":")[-1]
        if bench == "revenue" and (not typ or "Customer" in typ or "Credit" in typ):
            side, basis = "customer", "revenue"
        elif "Supplier" in typ and bench == "revenue":
            # Ingram Micro: Apple's products are 21 % of its net sales. A
            # supplier, measured against the reporter's sales.
            side, basis = "supplier", "sales"
        elif bench == "purchases" or ("Supplier" in typ and bench is None):
            # a supplier measured against payables (Magnitude's 92.6 %) is no purchases share
            side, basis = "supplier", "purchases"
        else:
            continue
        if r["pct"] < MIN_PCT:
            continue  # "largest customer: 1 %" says there is no concentration
        lab = label_of(r["member"])
        kind, disp = classify(lab, r["member"])
        if kind == "generic":
            continue
        if kind == "government" and basis != "revenue":
            continue  # InnovAge's "Medicare Part D" against purchases: a cost share, no supplier
        if kind == "government" and disp == "U.S. government":
            gov.append((lab, basis, r["pct"], r["member"]))
            continue
        ent = _entity(kind, disp, r["member"], resolver, self_tickers)
        if ent:
            rows.append({**ent, "pct": round(r["pct"], 4), "basis": basis, "side": side,
                         "source": "xbrl", "evidence": r["member"]})

    for a in amounts:
        total = inst["totals"].get((a["concept"], a["start"], a["end"]))
        if not total or total <= 0 or a["value"] <= 0:
            continue
        pct = a["value"] / total
        if not (MIN_PCT <= pct <= 1.0):
            continue
        lab = label_of(a["member"])
        kind, disp = classify(lab, a["member"])
        # Revenue tables split by customer TYPE far more often than by
        # customer: only a government or a resolvable company is a customer.
        if kind not in ("government", "named"):
            continue
        if kind == "government" and disp == "U.S. government":
            gov.append((lab, "revenue", pct, a["member"]))
            continue
        ent = _entity(kind, disp, a["member"], resolver, self_tickers)
        if ent and (ent["kind"] != "named"):
            rows.append({**ent, "pct": round(pct, 4), "basis": "revenue", "side": "customer",
                         "source": "xbrl", "evidence": a["member"]})

    # The U.S. government is one customer however the filing slices it.
    # A plain "U.S. Government" line is the total (General Dynamics tags it
    # beside its Department of War, other agencies and FMS parts); without
    # one the parts add up (RTX: sales excluding FMS, plus FMS).
    # The government sells nothing to a filer: a "Medicare Part D" line
    # against purchases is a cost share, not a supplier.
    lines = [g for g in gov if g[1] == "revenue"]
    if lines:
        label = "U.S. government"
        plain = [g for g in lines if _PLAIN_US_GOV.match(g[0])]
        if plain:
            pct, member = max((g[2], g[3]) for g in plain)
        else:
            parts = {}
            for g in lines:
                parts.setdefault(g[3], (g[2], g[0]))
            pct, member = min(1.0, sum(v[0] for v in parts.values())), "+".join(sorted(parts))
            if len(parts) == 1:
                # One agency alone is that agency, not the whole government
                # (SAIC's 52 % is its Department of Defense work; its civil
                # and intelligence work comes on top).
                only = next(iter(parts.values()))[1]
                if _ONE_AGENCY.search(only):
                    label = _gov_label(only)
        rows.append({"kind": "government", "label": label, "ticker": None, "pct": round(pct, 4),
                     "basis": "revenue", "side": "customer", "source": "xbrl", "evidence": member[:150]})

    # "Medicaid and Medicare 69.5 %" beside its own parts counts the payers
    # twice: the parts stay, the sum goes.
    tagged = [r for r in rows if r["basis"] == "revenue"]
    # The report's own year first ("fiscal year 2026" for a January year
    # end), then the focus year a retailer names its year by.
    end_year = int(period_end[:4]) if period_end and period_end[:4].isdigit() else None
    years_wanted = list(dict.fromkeys(y for y in (end_year, fy, (fy + 1) if fy else None) if y))
    for t in text_rows(inst["texts"], years_wanted, resolver, self_tickers):
        if any(_same(t, r) for r in rows):
            continue
        # A tagged table is the company's own count; a sentence that only
        # repeats an unnamed share of it adds nothing.
        if tagged and t["kind"] in ("unnamed", "group") and any(abs(t["pct"] - r["pct"]) < 0.006 for r in tagged):
            continue
        if t["kind"] == "unnamed" and _has_tagged_customers(rows, t["basis"]):
            continue  # the tagged table is the company's own count of its large customers
        rows.append(t)
    rows = [r for r in rows if r["pct"] >= MIN_PCT]
    # The notes often name what the table keeps anonymous (Helen of Troy's
    # "largest customer, Amazon.com, accounted for approximately 20%"): a
    # named row replaces the one unnamed row with the same share.
    return {"fy": fy, "period": period_end, "rows": _dedupe(_drop_payer_sums(_drop_twins(rows)))}


def _entity(kind: str, label: str, member: str, resolver: Resolver, self_tickers: set[str]) -> dict | None:
    if kind == "named":
        t = None
        # "Channel Partner (Apple)": the name in brackets is the counterparty.
        inner = re.findall(r"\(([^)]{3,60})\)", label)
        # "Affiliates of Cencora" buy as Cencora.
        bare = re.sub(r"(?i)^(?:affiliates?|subsidiaries|members)\s+of\s+(?:the\s+)?", "", label)
        # "Wal-Mart Stores, Inc And The Kroger Company" is one share for two
        # buyers (Coca-Cola Consolidated tags both apart as well): neither
        # alone. Checked before the prefix match, which would stop at Wal-Mart.
        halves = re.split(r"\s+[Aa]nd\s+(?=[Tt]he\s+[A-Z]|[A-Z])", label, maxsplit=1)
        if len(halves) == 2 and not resolver.ticker(label, prefix=False)[0] and all(
                resolver.ticker(h)[1] for h in halves):
            both = [resolver.ticker(h)[0] for h in halves]
            names = [_short_name(resolver.display(t, h)) if t else _clean_name(h) for t, h in zip(both, halves)]
            return {"kind": "group", "label": " and ".join(names), "ticker": None}
        # The member's own name only stands in for a label that names no
        # other party: Ball's TheCocaColaCompanyMember is labelled "Coca-Cola
        # Bottlers' Sales & Services Company LLC", the bottlers' buying arm.
        fallback = [] if set(_norm(label).split()) & _OTHER_PARTY else [_camel(member)]
        for cand in [*inner, bare, *fallback]:
            t, known = resolver.ticker(cand)
            if t or known:
                break
        if t and t in self_tickers:
            return None
        if t:
            return {"kind": "ticker", "label": resolver.display(t, label), "ticker": t, "as": label}
        halves = re.split(r"\s+and\s+", label, maxsplit=1)
        if len(halves) == 2 and all(resolver.ticker(h)[1] for h in halves):
            # "Expedia and Booking": two buyers in one line, neither alone
            return {"kind": "group", "label": _clean_name(label), "ticker": None}
        return {"kind": "named", "label": _FIXUPS.get(_norm(label), _clean_name(label)), "ticker": None}
    return {"kind": kind, "label": label, "ticker": None}


def _drop_twins(rows: list[dict]) -> list[dict]:
    """A named row replaces the anonymous row it names: the closest share
    within half a point, and only one. G-III tags customers of 20.6, 11.4 and
    11.0 percent and its text names Ross at 11.0: Ross replaces the third,
    the 11.4 stays (TJX, when the text names it)."""
    unnamed = [i for i, r in enumerate(rows) if r["kind"] == "unnamed"]
    drop: set[int] = set()
    for n in sorted((r for r in rows if r["kind"] in ("ticker", "named", "government")), key=lambda r: -r["pct"]):
        near = [(abs(n["pct"] - rows[i]["pct"]), i) for i in unnamed
                if i not in drop and rows[i]["basis"] == n["basis"] and abs(n["pct"] - rows[i]["pct"]) < 0.006]
        if near:
            drop.add(min(near)[1])
    return [r for i, r in enumerate(rows) if i not in drop]


def _drop_payer_sums(rows: list[dict]) -> list[dict]:
    """"Medicaid and Medicare 69.5 %" beside its own parts counts the payers
    twice: the parts stay, the sum goes."""
    payers = {r["label"].lower() for r in rows if r["kind"] == "government"}
    return [r for r in rows if not (r["kind"] == "government" and " and " in r["label"].lower() and all(
        h.strip() in payers for h in r["label"].lower().split(" and ", 1)))]


def _has_tagged_customers(rows: list[dict], basis: str) -> bool:
    return any(r.get("source") == "xbrl" and r["basis"] == basis and r["kind"] in ("unnamed", "ticker", "named")
               for r in rows)


def _same(a: dict, b: dict) -> bool:
    if a["basis"] != b["basis"]:
        return False
    if a.get("ticker") and a.get("ticker") == b.get("ticker"):
        return True
    if a["kind"] == b["kind"] == "government" and a["label"] == b["label"]:
        return True
    if a["kind"] == b["kind"] == "named":
        x, y = _norm(a["label"]), _norm(b["label"])
        return bool(x and y) and (x.startswith(y) or y.startswith(x))
    return a["kind"] == b["kind"] and a["label"].lower() == b["label"].lower()


def _dedupe(rows: list[dict]) -> list[dict]:
    """One row per counterparty and basis; the government keeps its total
    (Lockheed's 'U.S. Government' over the Department of War line)."""
    out: list[dict] = []
    for r in sorted(rows, key=lambda r: (r["source"] != "xbrl", -r["pct"])):
        if any(_same(r, o) for o in out):
            continue
        if r["kind"] == "government" and any(o["kind"] == "government" and o["basis"] == r["basis"]
                                             and abs(o["pct"] - r["pct"]) < 0.006 for o in out):
            continue  # "Medicare 83%" beside "federal government 83%": one buyer, two names
        if r["kind"] in ("unnamed",) and r["source"] == "text" and \
                sum(1 for o in out if o["kind"] == "unnamed" and abs(o["pct"] - r["pct"]) < 0.006) >= 1 \
                and not re.search(r"(?i)another|second|other", r["label"]):
            continue
        out.append(r)
    return sorted(out, key=lambda r: -r["pct"])


# ------------------------------------------------------------------ report text


DOC_MAX_BYTES = 6_000_000  # Items 1 to 7 sit in the first few megabytes


def _years_for(period: str | None, fy: int | None = None) -> list[int]:
    """The years a report's own sentences call 'this year'."""
    try:
        year, month = int(str(period)[:4]), int(str(period)[5:7])
    except (TypeError, ValueError):
        return [fy] if fy else []
    out = [year] + ([fy] if fy and fy != year else [])
    if month <= 3 and not fy:
        out.append(year - 1)  # a January year end may be named by the year it began
    return out


def _candidate_text(html_text: str) -> str:
    """Only the sentences that could carry a share, so a re-parse can keep
    them (a few kilobytes instead of the whole report)."""
    keep = [s for s in _sentences(_plain(html_text)) if len(s) <= 900 and re.search(r"%|percent", s)
            and _SENT_CUE.search(s) or (re.search(r"%|percent", s) and _US_GOV.search(s))]
    return "\n".join(keep)


def doc_rows(text: str, period: str | None, fy: int | None, resolver: "Resolver",
             self_tickers: set[str]) -> list[dict]:
    rows = text_rows(text.split("\n"), _years_for(period, fy), resolver, self_tickers)
    return _dedupe([{**r, "source": "text"} for r in rows])


def _merge_doc(rows: list[dict], extra: list[dict]) -> list[dict]:
    """Instance rows first; the report's sentences add what they do not
    already say, and name what the notes leave anonymous."""
    out = list(rows)
    tagged_gov = any(r["kind"] == "government" for r in rows)
    for t in extra:
        if any(_same(t, r) for r in out):
            continue
        if t["kind"] == "government" and tagged_gov:
            continue  # a tagged government share beats a sentence's
        if t["kind"] in ("unnamed", "group", "government") and any(
                r["basis"] == t["basis"] and abs(r["pct"] - t["pct"]) < 0.006 for r in out):
            continue
        if t["kind"] == "unnamed" and _has_tagged_customers(rows, t["basis"]):
            continue  # an anonymous sentence beside a tagged table counts someone twice
        out.append(t)
    return sorted(_drop_payer_sums(_drop_twins(out)), key=lambda r: -r["pct"])


# ------------------------------------------------------------------ overrides
#
# Residual one-offs no rule can see, by reporter ticker and XBRL member. The
# replacement row keeps the filing's share and year; only who it is changes.

OVERRIDES: dict[tuple[str, str], dict | None] = {
    # Natural Gas Services tags 59 % on its Oxy member; its own text gives the
    # 59 % as Occidental and Devon "on a combined basis".
    ("NGS", "ngs:OxyMember"): {"kind": "group", "label": "Occidental and Devon", "ticker": None},
    # Allison still writes "Daimler AG" for its truck customer (Daimler Truck
    # since the 2021 spin-off), not Mercedes-Benz Group, which the old
    # Daimler AG became: kept as filed, without a link to either.
    ("ALSN", "alsn:DaimlerAgMember"): {"kind": "named", "label": "Daimler AG", "ticker": None},
    # ARS Pharma tags each customer against revenue sub-types (collaboration,
    # supply, product line), 79 % to 94 % apiece: no share of total revenue.
    ("SPRY", "spry:CustomerOneMember"): None,
    ("SPRY", "spry:CustomerTwoMember"): None,
    ("SPRY", "spry:CustomerThreeMember"): None,
    ("SPRY", "spry:CustomerFourMember"): None,
    # Royal Gold's buyers are BMO and StoneX; Centerra, Barrick and Nevada
    # Gold Mines are the stream and royalty sources (operators), tagged in
    # the same table: the operators are no customers.
    ("RGLD", "rgld:CenterraGoldInc.Member"): None,
    ("RGLD", "rgld:BarrickGoldMember"): None,
    ("RGLD", "rgld:NevadaGoldMinesMember"): None,
    # Revenue by its own hotel, terminal or fee type, not by customer.
    ("DRH", "drh:ChicagoMarriottMember"): None,
    ("FIP", "ftai:JeffersonTerminalMember"): None,
    ("RPC", "rpc:CatchUpFeesMember"): None,
    # Labels that name the buyer only in part.
    ("NGVC", "ngvc:VendorAndSubsidiariesMember"): {"kind": "unnamed", "label": "One supplier"},
    ("NKTR", "nktr:BaxaltaIncorporatedOrTakedaPLCMember"): {"kind": "named", "label": "Takeda (Baxalta)"},
    ("AMBA", "amba:WTMember"): {"kind": "named", "label": "WT Microelectronics"},
    # One line for two buyers: a combined share.
    ("WLDN", "wldn:SouthernCaliforniaEdisonAndClarkCountySchoolDistrictMember"): {"kind": "group"},
    ("WMS", "wms:FergusonEnterprisesAndCoreAndMainMember"): {"kind": "group"},
    ("GLNG", "glng:PerencoandSNHMember"): {"kind": "group"},
    # Sentences a rule reads too wide (matched by their opening words).
    ("MANU", "Our second largest customer was adidas"): {"kind": "named", "label": "adidas"},
    ("CW", "Revenues derived directly and indirectly from government sources"):
        {"label": "Government (mostly U.S.)"},
    ("VVX", "Our US government contracts operating internationally"):
        {"label": "U.S. government contracts abroad"},
    ("NTAP", "rkets (including the US federal government"): {"label": "U.S. public sector"},
    # "...US military project revenue, which represented 26% of 2025 sales"
    # is the Winchester segment; the next sentence gives all U.S. government
    # sales as "approximately 13% of sales in 2025".
    ("OLN", "nition and components, industrial cartridges"): {"pct": 0.13},
}


def _override(rep: str, rows: list[dict]) -> list[dict]:
    out = []
    for r in rows:
        ev = r.get("evidence") or ""
        key = next((k for k in OVERRIDES if k[0] == rep and (ev == k[1] or (len(k[1]) > 25 and ev.startswith(k[1])))),
                   None)
        if key is None:
            out.append(r)
        elif OVERRIDES[key] is not None:
            out.append({**r, **OVERRIDES[key], "as": r.get("label")})
    return out



def _fmt_pct(p: float) -> str:
    v = p * 100
    return f"{v:.0f}%" if v >= 9.95 or abs(v - round(v)) < 0.05 else f"{v:.1f}%"
