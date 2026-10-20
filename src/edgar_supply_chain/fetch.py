"""One company, end to end: find its latest annual report on EDGAR, read the
XBRL instance and the report's text, and return the concentration rows.

Per company that is the filing index, the instance (1 to 10 MB), the label
linkbase when a custom member needs a name, and the first 6 MB of the report
itself. Results are cached per CIK and accession, so a second run only
fetches companies that filed a new annual report.
"""
from __future__ import annotations

import html
import json
import logging
import re
from pathlib import Path

from . import parse
from .sec import Client, archive_url

log = logging.getLogger(__name__)


class Session:
    """A client, the name resolver and the cache directory, shared across
    companies."""

    def __init__(self, client: Client | None = None, cache_dir: str | Path = ".cache") -> None:
        self.client = client or Client()
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.tickers = self.client.company_tickers(self.cache_dir)
        self.resolver = parse.Resolver(self.tickers)
        self.cik_of: dict[str, str] = {}
        self.tickers_of: dict[str, set[str]] = {}
        self.primary: dict[str, str] = {}  # CIK -> its first (largest) ticker in the SEC list
        for r in self.tickers.values():
            t = str(r.get("ticker") or "").upper().replace(".", "-")
            cik = str(r.get("cik_str") or "").zfill(10)
            if t and cik.strip("0"):
                self.cik_of.setdefault(t, cik)
                self.tickers_of.setdefault(cik, set()).add(t)
                self.primary.setdefault(cik, t)

    def cik(self, ticker_or_cik: str) -> str:
        s = ticker_or_cik.strip().upper().replace(".", "-")
        if s.isdigit():
            return s.zfill(10)
        if s not in self.cik_of:
            raise KeyError(f"{ticker_or_cik}: not in the SEC's list of listed companies")
        return self.cik_of[s]


def latest_annual(client: Client, cik: str) -> dict | None:
    """The newest 10-K, 20-F or 40-F with XBRL, from the submissions list."""
    recent = (client.submissions(cik).get("filings") or {}).get("recent") or {}
    for i, form in enumerate(recent.get("form") or []):
        if form not in parse.ANNUAL_FORMS:
            continue
        try:
            if not recent["isXBRL"][i]:
                continue
            return {"form": form, "accession": recent["accessionNumber"][i], "filed": recent["filingDate"][i],
                    "period": recent["reportDate"][i], "doc": recent["primaryDocument"][i]}
        except (KeyError, IndexError):
            continue
    return None


def _instance_name(names: list[str]) -> str | None:
    inline = [n for n in names if n.endswith("_htm.xml")]
    if inline:
        return inline[0]
    plain = [n for n in names if n.endswith(".xml") and not re.search(
        r"(?i)(FilingSummary|MetaLinks|_cal\.|_def\.|_lab\.|_pre\.|\.xsd)", n)]
    return plain[0] if plain else None


def report_text(raw: bytes) -> str:
    text = html.unescape(re.sub(r"<[^>]+>", " ", raw.decode("utf-8", errors="replace")))
    return re.sub(r"\s+", " ", text.replace("​", " ").replace("\xa0", " "))


def company(session: Session, ticker_or_cik: str, *, force: bool = False) -> dict:
    """{reporter, cik, name, filing, rows} for one company's latest annual
    report. rows are sorted by share, largest first."""
    client = session.client
    cik = session.cik(ticker_or_cik)
    own = session.tickers_of.get(cik, set())
    rep = session.primary.get(cik) or ticker_or_cik.upper()
    filing = latest_annual(client, cik)
    head = {"reporter": rep, "cik": cik, "name": session.resolver.names.get(rep, rep)}
    if filing is None:
        return {**head, "filing": None, "rows": [], "error": "no annual report with XBRL"}
    path = session.cache_dir / "companies" / f"{cik}-{filing['accession']}-v{parse.PARSER_VERSION}.json"
    if path.exists() and not force:
        return json.loads(path.read_text(encoding="utf-8"))

    base = archive_url(cik, filing["accession"])
    idx = client.get_json(base + "index.json")
    names = [it.get("name", "") for it in (idx.get("directory") or {}).get("item") or []]
    inst = _instance_name(names)
    if not inst:
        return {**head, "filing": filing, "rows": [], "error": "no XBRL instance in the filing index"}

    def labels() -> dict[str, str]:
        lab = [n for n in names if n.endswith("_lab.xml")] or [n for n in names if n.endswith(".xsd")]
        return parse._labels(client.get_bytes(base + lab[0])) if lab else {}  # noqa: SLF001

    out = parse.extract(client.get_bytes(base + inst), labels, session.resolver, own)
    rows = out["rows"]
    try:
        raw = client.get_head(base + filing["doc"], parse.DOC_MAX_BYTES)
        text = parse._candidate_text(report_text(raw))  # noqa: SLF001
        rows = parse._merge_doc(rows, parse.doc_rows(text, out["period"], out["fy"], session.resolver, own))  # noqa: SLF001
    except Exception as exc:  # noqa: BLE001 — the tagged rows stand on their own
        log.warning("%s: report text unavailable: %s", rep, exc)
    rows = parse._override(rep, rows)  # noqa: SLF001
    rows = [r for r in rows if not (r.get("ticker") and (r["ticker"] in own))]
    rec = {**head, "filing": {**filing, "fiscal_year": out["fy"], "period_end": out["period"],
                              "url": base + filing["doc"]},
           "rows": rows}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
    return rec
