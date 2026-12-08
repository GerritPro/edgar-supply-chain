"""Point in time: every annual report since 2009, read with the same rules as
the latest-report snapshot.

The SEC's Financial Statement and Notes data sets carry every XBRL fact of
every filing, dimensions included, and the text blocks of the notes
(https://www.sec.gov/data-research/sec-markets-data/financial-statement-notes-data-sets).
One archive covers a quarter until 2020 and a month since. Reading the
archives instead of 30,000 single reports costs about 40 GB of download
instead of several hundred, and it includes companies that have since been
delisted, merged or gone bankrupt, so a panel built from it carries no
survivorship bias.

Each archive is read in one pass per file:

  sub.tsv   the filings: form, fiscal year, period, and `filed`, the day the
            report reached EDGAR (the day a relationship became public)
  dim.tsv   dimension sets; only those on srt:MajorCustomersAxis matter
  num.tsv   ConcentrationRiskPercentage on that axis, revenue by customer,
            and total revenue for the share
  txt.tsv   note text blocks that state a percentage next to a customer

and handed to parse.extract_parsed(), the same function the snapshot uses for
one report's XML. What the archives lack: the label linkbase (a member's name
comes from its element name, "AppleInc" -> "Apple Inc") and the report's own
text outside the notes (Item 1 and Item 7 sentences), so a disclosure that
only appears there is in the snapshot but not in the history.
"""
from __future__ import annotations

import datetime as dt
import io
import logging
import re
import zipfile
from pathlib import Path
from typing import Iterator

from . import parse
from .sec import archive_url

log = logging.getLogger(__name__)

NO_DIMS = "0x00000000"
_TEXT_CUE = re.compile(
    r"(?i)customer|client|distributor|wholesaler|retailer|government|medicare|sales\s+to|revenues?\s+from|"
    r"purchases?\s+from|supplier|vendor"
)
_PCT = re.compile(r"%|percent", re.I)


def _iso(yyyymmdd: str) -> str | None:
    s = (yyyymmdd or "").strip()
    return f"{s[:4]}-{s[4:6]}-{s[6:8]}" if len(s) == 8 and s.isdigit() else None


def _start(end: str, qtrs: int) -> str | None:
    """The archives give an end date (rounded to a month end) and a length in
    quarters; parse wants a start date to tell a year from a quarter."""
    if qtrs <= 0:
        return None
    d = dt.date.fromisoformat(end) - dt.timedelta(days=round(qtrs * 91.3))
    return d.isoformat()


def _tsv(z: zipfile.ZipFile, name: str) -> Iterator[dict[str, str]]:
    with z.open(name) as fh:
        lines = io.TextIOWrapper(fh, encoding="utf-8", errors="replace", newline="")
        head = next(lines).rstrip("\r\n").split("\t")
        n = len(head)
        for line in lines:
            parts = line.rstrip("\r\n").split("\t")
            if len(parts) == n:
                yield dict(zip(head, parts))


def _lines(z: zipfile.ZipFile, name: str, keep: "re.Pattern[str] | _TxtKeep", adshs: set[str]) -> Iterator[dict[str, str]]:
    """_tsv() for the two big files (num.tsv over a gigabyte): a line is only
    split when its accession is wanted and the pattern matches it raw."""
    with z.open(name) as fh:
        lines = io.TextIOWrapper(fh, encoding="utf-8", errors="replace", newline="")
        head = next(lines).rstrip("\r\n").split("\t")
        n = len(head)
        for line in lines:
            if line[:20] not in adshs or not keep.search(line):
                continue
            parts = line.rstrip("\r\n").split("\t")
            if len(parts) == n:
                yield dict(zip(head, parts))


_NUM_KEEP = re.compile(r"\t(?:ConcentrationRiskPercentage\w*|" + "|".join(sorted(parse.REVENUE_CONCEPTS)) + r")\t")


class _TxtKeep:
    """Text blocks that state a percentage. Plain substring tests: a regex
    with a wildcard backtracks over note texts that run to megabytes."""

    @staticmethod
    def search(line: str) -> bool:
        return ("TextBlock\t" in line or "Explanatory\t" in line) and ("%" in line or "ercent" in line)


_TXT_KEEP = _TxtKeep()


class _PreKeep:
    """Presentation rows of members (the label file's names)."""

    @staticmethod
    def search(line: str) -> bool:
        return "Member\t" in line


_PRE_KEEP = _PreKeep()


def _segments(s: str) -> dict[str, str]:
    """'MajorCustomers=AppleInc;ConcentrationRiskByType=CustomerConcentrationRisk;'
    -> {'MajorCustomersAxis': 'AppleInc', 'ConcentrationRiskByTypeAxis': ...}"""
    out = {}
    for part in s.split(";"):
        if "=" in part:
            axis, member = part.split("=", 1)
            out[axis.strip() + "Axis"] = member.strip()
    return out


def read_archive(path: str | Path, forms: set[str] | None = None) -> dict[str, dict]:
    """{accession: {"sub": filing fields, "inst": parse_instance()-shaped dict}}
    for every annual report in one notes archive."""
    forms = forms or parse.ANNUAL_FORMS
    z = zipfile.ZipFile(path)
    subs = {r["adsh"]: r for r in _tsv(z, "sub.tsv") if r.get("form") in forms}
    if not subs:
        return {}
    dims: dict[str, dict[str, str]] = {}
    for r in _tsv(z, "dim.tsv"):
        if "MajorCustomers=" in r.get("segments", ""):
            d = _segments(r["segments"])
            if "MajorCustomersAxis" in d and not (set(d) - parse.ALLOWED_DIMS):
                dims[r["dimhash"]] = d
    out: dict[str, dict] = {}

    def inst_of(adsh: str) -> dict:
        if adsh not in out:
            s = subs[adsh]
            out[adsh] = {"sub": s, "inst": {
                "dei": {"DocumentPeriodEndDate": _iso(s.get("period", "")) or "",
                        "DocumentFiscalYearFocus": s.get("fy") or ""},
                "conc": [], "amounts": [], "totals": {}, "texts": []}}
        return out[adsh]["inst"]

    adshs = set(subs)
    for r in _lines(z, "num.tsv", _NUM_KEEP, adshs):
        adsh = r["adsh"]
        if adsh not in subs or r.get("coreg"):
            continue
        tag = r["tag"]
        conc = tag.startswith("ConcentrationRiskPercentage")
        rev = tag in parse.REVENUE_CONCEPTS
        if not (conc or rev):
            continue
        dimh = r["dimh"]
        if conc and dimh not in dims:
            continue
        if rev and dimh != NO_DIMS and dimh not in dims:
            continue
        end = _iso(r["ddate"])
        try:
            qtrs = int(r["qtrs"] or 0)
            v = float(r["value"])
        except ValueError:
            continue
        if not end:
            continue
        start = _start(end, qtrs)
        inst = inst_of(adsh)
        if conc:
            pct = parse._ratio(v)  # noqa: SLF001
            if pct is None:
                continue
            d = dims[dimh]
            inst["conc"].append({"member": d["MajorCustomersAxis"], "pct": pct, "start": start, "end": end,
                                 "benchmark": d.get("ConcentrationRiskByBenchmarkAxis"),
                                 "type": d.get("ConcentrationRiskByTypeAxis")})
        elif dimh == NO_DIMS:
            inst["totals"].setdefault((tag, start, end), v)
        elif set(dims[dimh]) == {"MajorCustomersAxis"}:
            inst["amounts"].append({"concept": tag, "member": dims[dimh]["MajorCustomersAxis"], "value": v,
                                    "start": start, "end": end})

    for r in _lines(z, "txt.tsv", _TXT_KEEP, adshs):
        adsh = r["adsh"]
        if adsh not in subs or r.get("dimn") not in ("0", "") or r.get("coreg"):
            continue
        if not r["tag"].endswith(("TextBlock", "Explanatory")):
            continue
        v = r.get("value") or ""
        if _PCT.search(v) and _TEXT_CUE.search(v):
            inst_of(adsh)["texts"].append(v)

    # A member's name as the filing labels it ("Customer A" is CVS Health at
    # Harmony): the presentation file lists each member with its label per
    # report, where the dimension file only has the element name.
    wanted: dict[str, set[str]] = {}
    for adsh, item in out.items():
        inst = item["inst"]
        ms = {r["member"] for r in inst["conc"]} | {r["member"] for r in inst["amounts"]}
        if ms:
            wanted[adsh] = {m + "Member" for m in ms} | ms
    if wanted:
        for r in _lines(z, "pre.tsv", _PRE_KEEP, set(wanted)):
            tag = r.get("tag") or ""
            if tag in wanted.get(r["adsh"], ()) and r.get("plabel"):
                out[r["adsh"]].setdefault("labels", {}).setdefault(re.sub(r"Member$", "", tag), r["plabel"])

    # Reports with nothing to read still count: "no concentration" is a fact.
    for adsh in subs:
        inst_of(adsh)
    return out


class Names:
    """Tickers and names from the SEC's current company list, by CIK. A
    reporter that is no longer listed keeps its CIK and filed name."""

    def __init__(self, sec_tickers: dict) -> None:
        self.tickers_of: dict[str, set[str]] = {}
        self.primary: dict[str, str] = {}
        for r in sec_tickers.values():
            t = str(r.get("ticker") or "").upper().replace(".", "-")
            cik = str(r.get("cik_str") or "").zfill(10)
            if t and cik.strip("0"):
                self.tickers_of.setdefault(cik, set()).add(t)
                self.primary.setdefault(cik, t)


def records(path: str | Path, resolver: parse.Resolver, names: Names) -> Iterator[dict]:
    """fetch.company()-shaped records, one per annual report in the archive."""
    for adsh, item in read_archive(path).items():
        s = item["sub"]
        cik = str(s.get("cik") or "").zfill(10)
        own = names.tickers_of.get(cik, set())
        rep = names.primary.get(cik, "")
        try:
            labels = item.get("labels") or {}
            res = parse.extract_parsed(item["inst"], lambda: labels, resolver, own)
        except Exception as exc:  # noqa: BLE001 — one odd filing must not stop an archive
            log.warning("%s %s: %s", rep or cik, adsh, exc)
            continue
        rows = parse._override(rep, res["rows"]) if rep else res["rows"]  # noqa: SLF001
        rows = [r for r in rows if not (r.get("ticker") and r["ticker"] in own)]
        yield {
            "reporter": rep, "cik": cik, "name": s.get("name") or rep,
            "filing": {"form": s.get("form"), "accession": adsh, "filed": _iso(s.get("filed", "")),
                       "period": _iso(s.get("period", "")), "fiscal_year": res["fy"],
                       "period_end": res["period"], "url": archive_url(cik, adsh)},
            "rows": rows,
        }


# ------------------------------------------------------------------ archives

NOTES_LANDING = "https://www.sec.gov/data-research/sec-markets-data/financial-statement-notes-data-sets"
_NOTES_HREF = re.compile(r'href="([^"]*financial-statement-notes-data-sets/[^"]*notes\.zip)"', re.I)


def archive_urls(client) -> list[str]:
    """Every notes archive the SEC lists, oldest first (2009q1_notes.zip ...
    2026_11_notes.zip)."""
    html_text = client.get(NOTES_LANDING).text
    urls = []
    for href in _NOTES_HREF.findall(html_text):
        url = href if href.startswith("http") else "https://www.sec.gov" + href
        if url not in urls:
            urls.append(url)
    return sorted(urls)


def archive_name(url: str) -> str:
    return url.rsplit("/", 1)[-1].removesuffix(".zip")


def archive_year(name: str) -> int | None:
    m = re.match(r"(\d{4})", name)
    return int(m.group(1)) if m else None


def download(client, url: str, dest: Path) -> Path:
    """Stream one archive to disk (70 MB to 1 GB)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(".part")
    resp = client.get(url, stream=True)
    with open(part, "wb") as fh:
        for chunk in resp.iter_content(1 << 20):
            fh.write(chunk)
    resp.close()
    part.replace(dest)
    return dest


def build_records(client, resolver: parse.Resolver, names: Names, cache_dir: Path, since: int = 2009) -> list[Path]:
    """Download, read and drop each archive in turn, keeping one JSON-lines
    file of records per archive in cache_dir/history (resumable: an archive
    with a records file is skipped)."""
    import json

    out_dir = cache_dir / "history"
    out_dir.mkdir(parents=True, exist_ok=True)
    done: list[Path] = []
    for url in archive_urls(client):
        name = archive_name(url)
        year = archive_year(name)
        if year is not None and year < since:
            continue
        out = out_dir / f"{name}.jsonl"
        if not out.exists():
            z = download(client, url, out_dir / f"{name}.zip")
            part = out.with_suffix(".part")
            with open(part, "w", encoding="utf-8") as fh:
                for rec in records(z, resolver, names):
                    fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            part.replace(out)
            z.unlink()
            log.info("%s: read", name)
        done.append(out)
    return done


# --------------------------------------------------------------------- panel


def write_panel(record_files: list[Path], out_dir: str | Path, names: dict[str, str],
                snapshot_dir: str | Path | None = None, since: int = 2009) -> dict:
    """customers_panel.csv and reports_panel.csv: one row per disclosed
    concentration in every annual report, dated by `filed`.

    Where the snapshot in snapshot_dir holds the same report (same accession),
    its hand-checked rows replace the machine's and carry audited=yes."""
    import csv
    import json

    from . import dataset

    cols = dataset.COLUMNS + ["audited"]
    rep_cols = dataset.REPORT_COLUMNS + ["audited"]
    audited_rows: dict[str, list[dict]] = {}
    if snapshot_dir:
        snap = Path(snapshot_dir)
        with open(snap / "customers.csv", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                audited_rows.setdefault(r["accession"], []).append(r)
        with open(snap / "reports.csv", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                audited_rows.setdefault(r["accession"], [])
    rows: list[dict] = []
    reports: list[dict] = []
    seen: set[str] = set()
    for f in sorted(record_files):
        with open(f, encoding="utf-8") as fh:
            for line in fh:
                rec = json.loads(line)
                acc = (rec.get("filing") or {}).get("accession")
                if not acc or acc in seen:
                    continue
                seen.add(acc)
                fy = (rec.get("filing") or {}).get("fiscal_year")
                filed = (rec.get("filing") or {}).get("filed") or ""
                if filed[:4].isdigit() and int(filed[:4]) < since:
                    continue
                if acc in audited_rows:
                    flat = [{**{k: r.get(k) for k in dataset.COLUMNS}, "audited": "yes"} for r in audited_rows[acc]]
                    audited = "yes"
                else:
                    flat = [{**r, "audited": ""} for r in dataset.flatten(rec, names)]
                    audited = ""
                rows.extend(flat)
                reports.append({**dataset.report_row(rec, len(flat)), "audited": audited, "fiscal_year": fy})
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    rows.sort(key=lambda r: (r.get("filed") or "", str(r.get("reporter_cik") or ""), -float(r.get("share") or 0)))
    reports.sort(key=lambda r: (r.get("filed") or "", str(r.get("reporter_cik") or "")))
    with open(out / "customers_panel.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    with open(out / "reports_panel.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=rep_cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(reports)
    return {"reports": len(reports), "rows": len(rows), "audited_reports": sum(1 for r in reports if r["audited"])}
