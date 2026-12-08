# edgar-supply-chain

**Who depends on whom, from the companies' own annual reports.** Every major customer that 3,049 US-listed companies disclose in their latest 10-K, 20-F or 40-F, with its share of revenue and a link to the filing it came from. One CSV, plus the extractor that builds it from SEC EDGAR.

![US-listed companies whose largest named customer buys the biggest share of what they sell](docs/top-dependencies.svg)

US accounting rules make a company disclose any customer behind 10% or more of its revenue (ASC 280-10-50-42). The numbers are public, but they sit in XBRL tags with made-up member names, in tables that mix customers with customer types, and in sentences in the middle of a 200-page report. This repository reads all three and turns them into one row per disclosure.

## What the October 2026 snapshot shows

Every customer at 10% or more was checked against the text of its filing for the [Ryufin customer concentration study](https://ryufin.com/research/customer-concentration-2026). 164 of the 1,236 disclosures came out wrong as extracted (a segment's share, gross sales before rebates, a prior year, a group of customers) and were removed or corrected; each one, with the reason, is in [`data/corrections-2026-10.csv`](data/corrections-2026-10.csv). The figures below and the charts apply them.

- **643 companies** (21% of 3,049) have a customer behind 10% or more of revenue. **267** get a quarter or more from a single customer, **96** half or more, **45** three quarters or more. For 364 of the 643 the filing does not say who the largest customer is.
- **The U.S. government** is a major customer of 54 listed companies, from Lockheed Martin (71%) to SAIC (98%) and Huntington Ingalls (99.9%).
- **Walmart** is a major customer of 38 listed companies: 26% of Clorox, 22% of Campbell's, 29% of Conagra, 85% of Symbotic.
- **Apple** is 91% of Cirrus Logic's revenue and 30% of Amkor's. App makers such as Duolingo and Life360 report the App Store's share too; the study leaves those out, because their users are the customers.
- **NVIDIA** has two direct customers at 22% and 14% of revenue and names neither. Broadcom has one at 32%, Super Micro one at 28%.
- **Intel** sells 19% of its revenue to Dell, 12% to Lenovo and 12% to HP. **Hershey** sells 27% through McLane.

![How many US-listed companies name each buyer as a major customer](docs/biggest-customers.svg)

## The data

All files are in [`data/`](data), built on 20 October 2026 from the latest annual report of every US-listed company above roughly $300 million in market value (fiscal years 2025 and 2026 for almost all of them).

| File | Rows | What it holds |
| --- | ---: | --- |
| [`customers.csv`](data/customers.csv) | 1,767 | One row per disclosed customer, customer group or supplier, with share, evidence and filing link |
| [`edges.csv`](data/edges.csv) | 322 | The listed-to-listed graph: supplier ticker, customer ticker, share |
| [`reports.csv`](data/reports.csv) | 3,049 | Every annual report that was read, including the 2,138 that disclose no concentration |
| [`customers.json`](data/customers.json) | 1,767 | Same rows as the CSV, as JSON |
| [`corrections-2026-10.csv`](data/corrections-2026-10.csv) | 164 | Rows that a check against the filing removed or corrected, with the reason |

Columns of `customers.csv`:

| Column | Meaning |
| --- | --- |
| `reporter`, `reporter_cik`, `reporter_name` | The company whose annual report discloses the concentration |
| `counterparty`, `counterparty_ticker` | Who the customer (or supplier) is; the ticker when it is a US-listed company |
| `as_filed` | The name exactly as the filing spells it ("Apple, Inc.", "Customer A") |
| `kind` | `listed` (a company with a US ticker), `named` (named, not US-listed), `government`, `unnamed` (one customer the filing does not name), `group` (a sum such as "ten largest customers") |
| `side`, `basis` | `customer` with basis `revenue`, or `supplier` with basis `purchases` |
| `share` | Share of the reporter's revenue (or purchases), 0.91 = 91% |
| `source`, `evidence` | `xbrl` with the tagged member, or `text` with the sentence the number was read from |
| `form`, `fiscal_year`, `period_end`, `filed`, `accession`, `filing_url` | The annual report itself, linked on sec.gov |

Load it straight from GitHub:

```python
import pandas as pd

url = "https://raw.githubusercontent.com/GerritPro/edgar-supply-chain/main/data/customers.csv"
df = pd.read_csv(url, dtype={"reporter_cik": str})

# Who sells to Walmart, largest share first
df[(df.counterparty_ticker == "WMT") & (df.side == "customer")].sort_values("share", ascending=False)

# Companies that depend on one customer for half their revenue or more
df[(df.kind != "group") & (df.side == "customer") & (df.share >= 0.5)]
```

## Vintages and point in time

- **The snapshot: one report per company.** `customers.csv` holds what each company's latest annual report said when the snapshot was built on 20 October 2026. Those reports were filed between 25 February 2025 and 16 October 2026 (`reports.csv` lists all 3,049 with their dates).
- **Every row is dated.** `filed` is the day the report reached EDGAR, so the day the relationship became public; `period_end` is the fiscal year end it describes; `accession` names the exact filing. In a backtest, treat a row as known from `filed`, not from `period_end`. (`fiscal_year` is the company's own name for the year and can lag by one for years ending January to March; use `period_end` as the time axis.)
- **Corrections are dated too.** `corrections-2026-10.csv` lists every change made after extraction, with the reason, so the raw extraction can be rebuilt.
- **The history: every annual report since 2009.** [`data/history/`](data/history) is a point-in-time panel built from the SEC's [Financial Statement and Notes data sets](https://www.sec.gov/data-research/sec-markets-data/financial-statement-notes-data-sets), see below.

## The history panel

| File | Rows | What it holds |
| --- | ---: | --- |
| [`history/customers_panel.csv`](data/history/customers_panel.csv) | 38,577 | One row per disclosed customer, customer group or supplier in every 10-K, 20-F and 40-F filed from 2009 to November 2026; same columns as `customers.csv` plus `audited` |
| [`history/reports_panel.csv`](data/history/reports_panel.csv) | 105,987 | Every annual report that was read, with its filing date and number of rows; a report with 0 rows disclosed no concentration that could be read |

Rows by filing year: 2012: 911, 2013: 1,511, 2014: 2,175, then 2,357 to 2,475 a year to 2021 and 3,032 to 3,790 a year since 2022 (2009 to 2011 have few, because notes were tagged in detail only from 2011 or 2012 on). 4,471 reporting companies, 5,892 rows where both sides are US-listed.

How it is built and what that means for using it:

- **Same rules, every year.** The notes data sets carry every XBRL fact of every filing, with its dimensions, the members' labels and the notes' text blocks. `edgar_supply_chain.history` reads them into the same shape as one report's XBRL instance and runs the same parser as the snapshot, so a "Customer A" or a U.S. government line is read the same way in 2014 as in 2026.
- **No survivorship bias.** The panel covers every company that filed an annual report, including those since delisted, merged or bankrupt (36% of the rows). `reporter` is the company's ticker today, empty when it has none; `reporter_cik` and `reporter_name` identify it either way. A counterparty is matched to today's ticker list, so a customer that no longer exists keeps its name and no ticker.
- **Point in time.** Join on `filed <= t`. A relationship appears in the panel the day the report that discloses it was filed, and its share is the one stated for that report's fiscal year (prior-year comparatives in the same report are not used).
- **Hand-checked where the snapshot is.** For the 3,049 reports in the October 2026 snapshot (same accession), the panel carries the snapshot's checked rows, marked `audited=yes`. Every other row is machine output.
- **Checked against the snapshot.** On the 1,564 reports filed in February 2026, the history builder and the hand-checked snapshot agree on 677 of 695 tagged rows (97%). It finds 71 of the 218 rows the snapshot read from sentences: the rest sit in Item 1 or Item 7 of the report, which the notes data sets do not contain (mostly "our ten largest customers" sums). So the history has fewer text rows than the snapshot would, and more unnamed customers where only the report's prose names them.
- **Known noise.** A few labels are not customers (a market, a program or a segment the filer tagged on the customer axis, for example "Infrastructure and Manufacturing Market", 5 rows). They are few, but filter on `kind` and check `evidence` before relying on a single row.

Rebuild it (about 40 GB of downloads, read one archive at a time; a few hours):

```bash
edgar-supply-chain history --since 2009 --snapshot data/ --out data/history/
```

```python
import pandas as pd

url = "https://raw.githubusercontent.com/GerritPro/edgar-supply-chain/main/data/history/customers_panel.csv"
p = pd.read_csv(url, dtype={"reporter_cik": str}, parse_dates=["filed", "period_end"])

# Cirrus Logic's dependence on Apple, as it was known at each filing date
p[(p.reporter == "CRUS") & (p.counterparty_ticker == "AAPL")][["filed", "period_end", "share"]]

# Everything known about Walmart's suppliers on 1 January 2018
p[(p.counterparty_ticker == "WMT") & (p.filed <= "2018-01-01")].sort_values("filed").groupby("reporter_cik").tail(1)
```

## Run it yourself

The extractor needs Python 3.10+ and nothing but `requests`. The SEC asks every automated client to identify itself, so set a User-Agent with your contact address first.

```bash
pip install git+https://github.com/GerritPro/edgar-supply-chain
export SEC_USER_AGENT="Jane Doe jane@example.com"

edgar-supply-chain show CRUS NVDA LMT
```

```
Cirrus Logic, Inc. (CRUS)  10-K fiscal 2026  https://www.sec.gov/Archives/edgar/data/772406/000077240626000018/crus-20260328.htm
     96% of revenue    Ten largest customers                         [group, xbrl]
     91% of revenue    Apple Inc. (AAPL)                             [ticker, xbrl]

Nvidia Corp (NVDA)  10-K fiscal 2026  https://www.sec.gov/Archives/edgar/data/1045810/000104581026000021/nvda-20260125.htm
     22% of revenue    One direct customer                           [unnamed, text]
     14% of revenue    Another direct customer                       [unnamed, text]

Lockheed Martin Corp (LMT)  10-K fiscal 2025  https://www.sec.gov/Archives/edgar/data/936468/000162828026004195/lmt-20251231.htm
   71.2% of revenue    U.S. government                               [government, xbrl]
```

To build the files for your own list of companies, or for every company in the SEC's ticker list:

```bash
edgar-supply-chain build --file tickers.txt --out out/
edgar-supply-chain build --all --out out/      # about 10,000 companies, several hours at the SEC's rate limit
```

Per company that is five requests: the submissions list, the filing index, the XBRL instance (1 to 10 MB), the label linkbase and the first 6 MB of the report. Everything is cached in `.cache/`, so a second run only fetches companies that filed a new annual report. From Python:

```python
from edgar_supply_chain import Session, company

s = Session(cache_dir=".cache")
company(s, "SYM")["rows"]
# [{'kind': 'ticker', 'label': 'Walmart Inc.', 'ticker': 'WMT', 'pct': 0.85, 'basis': 'revenue',
#   'source': 'text', 'side': 'customer',
#   'evidence': 'Walmart, our largest customer, accounted for approximately 85%'}]
```

## How it works

Three sources inside one annual report, in this order of trust:

1. **Tagged percentages.** `ConcentrationRiskPercentage1` on `srt:MajorCustomersAxis` with a revenue benchmark (Clorox: Walmart 26%). Receivable concentration is left out on purpose, because a share of year-end receivables is not a share of the business. Supplier concentration (purchases benchmark) is kept as its own basis.
2. **Tagged amounts.** Revenue on `srt:MajorCustomersAxis` divided by total revenue in the same context (Lockheed: U.S. government 53.4 of 75.0 billion). Most of these tables split by customer type (commercial, international), so only a government, a listed company or a named counterparty survives.
3. **The report's sentences.** Many filers write the number without tagging it ("sales to one direct customer represented 22% of total revenue"). Only the latest fiscal year's figure counts when a sentence lists three years.

Member names come from the filing's label linkbase ("Company A" for Skyworks, "Apple, Inc." for Cirrus Logic). Named counterparties are matched to tickers through the SEC's company list, with an alias table for the cases a name alone gets wrong. Free text only links to one of the 4,000 largest listed companies, so a utility's own bond ticker does not turn into its customer. A short override table fixes the residual one-offs no rule can see, each with its reason in [`parse.py`](src/edgar_supply_chain/parse.py).

The parser has been run against every annual report in the snapshot and audited by hand: 327 ticker links were checked, and the rules for segments, prior years, subtotals and subsidiaries came out of that audit.

## Read it with care

- **As filed means as filed.** A "customer" can be a distributor (McKesson, Cencora and Cardinal Health for drug makers), a platform that collects payments (Apple and Google for app makers) or a payer (Medicare). The data keeps the company's own word for it.
- **No row does not mean no concentration.** Below 10% nothing has to be disclosed, and some companies stay vague above it.
- **Unnamed customers are real.** "One customer, 32%" is the finding, even when the filing will not say who.
- **Fiscal years differ.** Each row carries its own fiscal year and period end.

## Browse it

The same data, linked both ways and refreshed every night, is on [Ryufin](https://ryufin.com/supply-chain): each company's customers on its page (for example [Cirrus Logic](https://ryufin.com/stock/CRUS/business)) and each big buyer's suppliers ([Apple](https://ryufin.com/suppliers/aapl), [Walmart](https://ryufin.com/suppliers/wmt)). AI assistants can query it through Ryufin's free MCP server at `https://ryufin.com/mcp` ([setup](https://ryufin.com/developers)).

## Tests

```bash
pip install -e ".[test]"
pytest
```

The tests are offline: real sentences from annual reports and a minimal XBRL instance.

## License and citation

Code: [MIT](LICENSE). Data: [CC BY 4.0](DATA_LICENSE.md), built from public SEC EDGAR filings.

If you use the data, please cite it as: *Ryufin, edgar-supply-chain: major customers of US public companies from SEC filings (2026), https://github.com/GerritPro/edgar-supply-chain*.
