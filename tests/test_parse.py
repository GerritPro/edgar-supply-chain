"""Offline tests: real sentences from annual reports and a minimal XBRL instance."""
from edgar_supply_chain import dataset, parse

SEC = {
    "0": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."},
    "1": {"cik_str": 104169, "ticker": "WMT", "title": "Walmart Inc."},
    "2": {"cik_str": 1018724, "ticker": "AMZN", "title": "AMAZON COM INC"},
    "3": {"cik_str": 772406, "ticker": "CRUS", "title": "CIRRUS LOGIC, INC."},
    "4": {"cik_str": 916789, "ticker": "HELE", "title": "HELEN OF TROY LTD"},
}
R = parse.Resolver(SEC)


def rows_of(sentence: str, years: list[int], own: set[str] = frozenset()) -> list[dict]:
    return parse.doc_rows(sentence, None, years[0], R, set(own))


def test_unnamed_customer_from_text():
    rows = rows_of("For fiscal year 2026, sales to one direct customer represented 22% of total revenue.", [2026])
    assert [(r["kind"], r["pct"], r["side"]) for r in rows] == [("unnamed", 0.22, "customer")]


def test_named_listed_customer_from_text_takes_latest_year():
    rows = rows_of("For fiscal years 2026, 2025, and 2024, we had one end customer, Apple Inc., who purchased "
                   "through multiple contract manufacturers and represented approximately 91 percent, 89 percent, "
                   "and 87 percent of the Company's total net sales, respectively.", [2026], {"CRUS"})
    apple = [r for r in rows if r.get("ticker") == "AAPL"]
    assert apple and apple[0]["pct"] == 0.91


def test_government_from_text():
    rows = rows_of("In 2025, the U.S. Government accounted for 71% of our total net sales.", [2025])
    assert rows and rows[0]["kind"] == "government" and rows[0]["pct"] == 0.71


def test_no_single_customer_is_not_a_row():
    assert rows_of("No single customer accounted for more than 10% of our net sales in 2025.", [2025]) == []


def test_classify():
    assert parse.classify("Customer A")[0] == "unnamed"
    assert parse.classify("U.S. Government")[0] == "government"
    assert parse.classify("Ten largest customers")[0] == "group"


def test_uncap_keeps_company_spelling():
    assert parse._uncap("HELEN OF TROY LTD") == "Helen of Troy Ltd"  # noqa: SLF001
    assert parse._uncap("NVIDIA Corporation") == "NVIDIA Corporation"  # noqa: SLF001


INSTANCE = b"""<?xml version="1.0" encoding="utf-8"?>
<xbrl xmlns="http://www.xbrl.org/2003/instance" xmlns:xbrldi="http://xbrl.org/2006/xbrldi"
      xmlns:us-gaap="http://fasb.org/us-gaap/2025" xmlns:dei="http://xbrl.sec.gov/dei/2025"
      xmlns:crus="http://www.cirrus.com/20260328">
  <context id="FY2026">
    <entity><identifier scheme="http://www.sec.gov/CIK">0000772406</identifier></entity>
    <period><startDate>2025-03-30</startDate><endDate>2026-03-28</endDate></period>
  </context>
  <context id="FY2026_Apple">
    <entity><identifier scheme="http://www.sec.gov/CIK">0000772406</identifier>
      <segment>
        <xbrldi:explicitMember dimension="srt:MajorCustomersAxis">crus:AppleIncMember</xbrldi:explicitMember>
        <xbrldi:explicitMember dimension="us-gaap:ConcentrationRiskByBenchmarkAxis">us-gaap:RevenueFromContractWithCustomerProductAndServiceBenchmarkMember</xbrldi:explicitMember>
      </segment>
    </entity>
    <period><startDate>2025-03-30</startDate><endDate>2026-03-28</endDate></period>
  </context>
  <dei:DocumentFiscalYearFocus contextRef="FY2026">2026</dei:DocumentFiscalYearFocus>
  <dei:DocumentPeriodEndDate contextRef="FY2026">2026-03-28</dei:DocumentPeriodEndDate>
  <us-gaap:ConcentrationRiskPercentage1 contextRef="FY2026_Apple" unitRef="pure" decimals="2">0.91</us-gaap:ConcentrationRiskPercentage1>
</xbrl>"""


def test_extract_tagged_customer_from_instance():
    out = parse.extract(INSTANCE, lambda: {"crus_AppleIncMember": "Apple, Inc."}, R, {"CRUS"})
    assert out["fy"] == 2026 and out["period"] == "2026-03-28"
    assert [(r["ticker"], r["pct"], r["basis"], r["source"]) for r in out["rows"]] == [("AAPL", 0.91, "revenue", "xbrl")]


def test_flatten_columns():
    rec = {"reporter": "CRUS", "cik": "0000772406", "name": "CIRRUS LOGIC, INC.",
           "filing": {"form": "10-K", "fiscal_year": 2026, "url": "https://www.sec.gov/x.htm"},
           "rows": [{"kind": "ticker", "label": "Apple, Inc.", "ticker": "AAPL", "pct": 0.91,
                     "basis": "revenue", "side": "customer", "source": "xbrl", "evidence": "crus:AppleIncMember"}]}
    (row,) = dataset.flatten(rec, R.names)
    assert set(row) == set(dataset.COLUMNS)
    assert row["kind"] == "listed" and row["counterparty"] == "Apple Inc." and row["share"] == 0.91
