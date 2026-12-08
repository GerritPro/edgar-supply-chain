"""Offline tests for the point-in-time builder: a tiny archive in the SEC's
notes data set layout (tab-separated sub, dim, num, txt and pre files)."""
import zipfile

from edgar_supply_chain import history, parse

SEC = {
    "0": {"cik_str": 104169, "ticker": "WMT", "title": "Walmart Inc."},
    "1": {"cik_str": 91419, "ticker": "SJM", "title": "J M SMUCKER Co"},
    "2": {"cik_str": 1018724, "ticker": "AMZN", "title": "AMAZON COM INC"},
}

SUB = ("adsh\tcik\tname\tform\tperiod\tfy\tfp\tfiled\n"
       "0000091419-15-000010\t91419\tJ M SMUCKER CO\t10-K\t20150430\t2015\tFY\t20150617\n"
       "0000000001-15-000001\t1\tSOME 8-K FILER\t8-K\t20150430\t2015\tQ1\t20150501\n")
DIM = ("dimhash\tsegments\tsegt\n"
       "0x00000000\t\t0\n"
       "0xaaa\tConcentrationRiskByBenchmark=SalesRevenueNet;ConcentrationRiskByType=CustomerConcentrationRisk;"
       "MajorCustomers=WalMartStoresInc;\t0\n"
       "0xbbb\tMajorCustomers=WalMartStoresInc;ProductOrService=Coffee;\t0\n")
NUM_HEAD = "adsh\ttag\tversion\tddate\tqtrs\tuom\tdimh\tiprx\tvalue\tfootnote\tfootlen\tdimn\tcoreg\tdurp\tdatp\tdcml\n"
NUM = NUM_HEAD + "".join(
    f"{a}\t{t}\tus-gaap/2014\t{d}\t{q}\t{u}\t{h}\t0\t{v}\t\t0\t{n}\t\t0\t0\t4\n"
    for a, t, d, q, u, h, v, n in [
        # this year's share and last year's: only this year counts
        ("0000091419-15-000010", "ConcentrationRiskPercentage1", "20150430", 4, "pure", "0xaaa", "0.25", 3),
        ("0000091419-15-000010", "ConcentrationRiskPercentage1", "20140430", 4, "pure", "0xaaa", "0.26", 3),
        # a product slice of the same customer is not a customer share
        ("0000091419-15-000010", "ConcentrationRiskPercentage1", "20150430", 4, "pure", "0xbbb", "0.40", 2),
        ("0000091419-15-000010", "Revenues", "20150430", 4, "USD", "0x00000000", "5692700000", 0),
        ("0000000001-15-000001", "ConcentrationRiskPercentage1", "20150430", 4, "pure", "0xaaa", "0.50", 3),
    ])
TXT = ("adsh\ttag\tversion\tddate\tqtrs\tiprx\tlang\tdcml\tdurp\tdatp\tdimh\tdimn\tcoreg\tescaped\tsrclen\ttxtlen\t"
       "footnote\tfootlen\tcontext\tvalue\n"
       "0000091419-15-000010\tConcentrationRiskDisclosureTextBlock\tus-gaap/2014\t20150430\t4\t0\ten-US\t32767\t0\t0\t"
       "0x00000000\t0\t\t0\t0\t0\t\t0\tc1\tSales to Amazon.com accounted for approximately 11% of net sales in 2015.\n")
PRE = ("adsh\treport\tline\tstmt\tinpth\ttag\tversion\tprole\tplabel\tnegating\n"
       "0000091419-15-000010\t40\t3\tUN\t0\tWalMartStoresIncMember\tsjm/2015\tterseLabel\tWal-Mart Stores, Inc. [Member]\t0\n")


def _archive(tmp_path):
    p = tmp_path / "2015q2_notes.zip"
    with zipfile.ZipFile(p, "w") as z:
        for name, body in [("sub.tsv", SUB), ("dim.tsv", DIM), ("num.tsv", NUM), ("txt.tsv", TXT), ("pre.tsv", PRE)]:
            z.writestr(name, body)
    return p


def test_segments_and_dates():
    assert history._segments("MajorCustomers=AppleInc;ConcentrationRiskByType=CustomerConcentrationRisk;") == {
        "MajorCustomersAxis": "AppleInc", "ConcentrationRiskByTypeAxis": "CustomerConcentrationRisk"}
    assert history._iso("20150617") == "2015-06-17"
    assert history._start("2015-04-30", 4) == "2014-04-30"
    assert history._start("2015-04-30", 0) is None


def test_annual_report_from_notes_archive(tmp_path):
    names = history.Names(SEC)
    recs = list(history.records(_archive(tmp_path), parse.Resolver(SEC), names))
    assert [r["filing"]["accession"] for r in recs] == ["0000091419-15-000010"]  # the 8-K is not an annual report
    rec = recs[0]
    assert rec["reporter"] == "SJM" and rec["filing"]["filed"] == "2015-06-17" and rec["filing"]["fiscal_year"] == 2015
    got = {(r.get("ticker"), r["pct"], r["source"]) for r in rec["rows"]}
    assert ("WMT", 0.25, "xbrl") in got  # named from the presentation label, this year only
    assert ("AMZN", 0.11, "text") in got  # from the note's sentence
    assert not any(r["pct"] in (0.26, 0.40) for r in rec["rows"])
