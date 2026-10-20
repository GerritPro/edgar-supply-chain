"""Flat files from extracted companies: one row per disclosed concentration."""
from __future__ import annotations

import csv
import json
from pathlib import Path

from .parse import _uncap  # noqa: PLC2701

COLUMNS = [
    "reporter", "reporter_cik", "reporter_name", "counterparty", "counterparty_ticker", "as_filed",
    "kind", "side", "basis", "share", "source", "evidence",
    "form", "fiscal_year", "period_end", "filed", "accession", "filing_url",
]
REPORT_COLUMNS = ["reporter", "reporter_cik", "reporter_name", "form", "fiscal_year", "period_end", "filed",
                  "accession", "filing_url", "rows"]

KINDS = {"ticker": "listed"}  # the parser's word for a counterparty with a US listing


def flatten(rec: dict, names: dict[str, str] | None = None) -> list[dict]:
    """A company record from fetch.company() as dataset rows."""
    names = names or {}
    f = rec.get("filing") or {}
    head = {
        "reporter": rec.get("reporter"), "reporter_cik": rec.get("cik"),
        "reporter_name": _uncap(rec.get("name") or rec.get("reporter") or ""),
        "form": f.get("form"), "fiscal_year": f.get("fiscal_year"), "period_end": f.get("period_end"),
        "filed": f.get("filed"), "accession": f.get("accession"), "filing_url": f.get("url"),
    }
    out = []
    for r in rec.get("rows") or []:
        t = r.get("ticker")
        out.append({
            **head,
            "counterparty": names.get(t, r.get("label")) if t else r.get("label"),
            "counterparty_ticker": t,
            "as_filed": r.get("as") or r.get("label"),
            "kind": KINDS.get(r.get("kind"), r.get("kind")),
            "side": r.get("side"), "basis": r.get("basis"), "share": r.get("pct"),
            "source": r.get("source"), "evidence": r.get("evidence"),
        })
    return out


def report_row(rec: dict, n_rows: int) -> dict:
    f = rec.get("filing") or {}
    return {"reporter": rec.get("reporter"), "reporter_cik": rec.get("cik"),
            "reporter_name": _uncap(rec.get("name") or ""), "form": f.get("form"),
            "fiscal_year": f.get("fiscal_year"), "period_end": f.get("period_end"), "filed": f.get("filed"),
            "accession": f.get("accession"), "filing_url": f.get("url"), "rows": n_rows}


def write(out_dir: str | Path, rows: list[dict], reports: list[dict]) -> None:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    rows = sorted(rows, key=lambda r: (r["reporter"] or "", -(r["share"] or 0)))
    with open(out / "customers.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=COLUMNS)
        w.writeheader()
        w.writerows({k: r.get(k) for k in COLUMNS} for r in rows)
    with open(out / "reports.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=REPORT_COLUMNS)
        w.writeheader()
        w.writerows(sorted(reports, key=lambda r: r["reporter"] or ""))
    # The listed-to-listed graph: who sells to whom, with the share.
    edges = [{"supplier": r["reporter"] if r["side"] == "customer" else r["counterparty_ticker"],
              "customer": r["counterparty_ticker"] if r["side"] == "customer" else r["reporter"],
              "share": r["share"], "basis": r["basis"], "reported_by": r["reporter"],
              "fiscal_year": r["fiscal_year"], "filing_url": r["filing_url"]}
             for r in rows if r["kind"] == "listed" and r["counterparty_ticker"]]
    with open(out / "edges.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=["supplier", "customer", "share", "basis", "reported_by",
                                           "fiscal_year", "filing_url"])
        w.writeheader()
        w.writerows(sorted(edges, key=lambda e: -(e["share"] or 0)))
    with open(out / "customers.json", "w", encoding="utf-8") as fh:
        json.dump(rows, fh, ensure_ascii=False, indent=1)
