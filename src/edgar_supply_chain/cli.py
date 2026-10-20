"""edgar-supply-chain: major customers from SEC annual reports.

    edgar-supply-chain show CRUS NVDA LMT
    edgar-supply-chain build --file tickers.txt --out data/
    edgar-supply-chain build --all --limit 500 --out data/
"""
from __future__ import annotations

import argparse
import logging
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed

from . import dataset, fetch
from .sec import UserAgentMissing


def _pct(p: float | None) -> str:
    return "" if p is None else f"{p * 100:.1f}%".replace(".0%", "%")


def show(session: fetch.Session, tickers: list[str]) -> None:
    for t in tickers:
        try:
            rec = fetch.company(session, t)
        except Exception as exc:  # noqa: BLE001
            print(f"{t}: {exc}")
            continue
        f = rec.get("filing") or {}
        print(f"\n{rec['name']} ({rec['reporter']})  {f.get('form', '')} fiscal {f.get('fiscal_year', '')}  "
              f"{f.get('url', '')}")
        if not rec["rows"]:
            print("  no customer or supplier at 10% or more disclosed" if not rec.get("error") else f"  {rec['error']}")
        for r in rec["rows"]:
            who = r["label"] + (f" ({r['ticker']})" if r.get("ticker") else "")
            what = "of revenue" if r["side"] == "customer" else f"of {r['basis']}"
            print(f"  {_pct(r['pct']):>6} {what:<13} {who:<45} [{r['kind']}, {r['source']}]")


def build(session: fetch.Session, tickers: list[str], out: str, workers: int) -> None:
    rows: list[dict] = []
    reports: list[dict] = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(fetch.company, session, t): t for t in tickers}
        for i, fut in enumerate(as_completed(futures), 1):
            t = futures[fut]
            try:
                rec = fut.result()
            except Exception as exc:  # noqa: BLE001
                logging.warning("%s: %s", t, exc)
                continue
            if rec.get("filing") and not rec.get("error"):
                flat = dataset.flatten(rec, session.resolver.names)
                rows.extend(flat)
                reports.append(dataset.report_row(rec, len(flat)))
            if i % 100 == 0:
                logging.info("%d/%d companies, %d rows", i, len(tickers), len(rows))
    dataset.write(out, rows, reports)
    print(f"{len(reports)} annual reports, {len(rows)} rows -> {out}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="edgar-supply-chain", description=__doc__.split("\n")[0])
    ap.add_argument("--cache", default=".cache", help="cache directory (default .cache)")
    ap.add_argument("--user-agent", help="overrides SEC_USER_AGENT")
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("show", help="print the customers of a few companies")
    s.add_argument("tickers", nargs="+")
    b = sub.add_parser("build", help="write customers.csv, edges.csv, reports.csv and customers.json")
    b.add_argument("tickers", nargs="*")
    b.add_argument("--file", help="a text file with one ticker or CIK per line")
    b.add_argument("--all", action="store_true", help="every company in the SEC's ticker list")
    b.add_argument("--limit", type=int, default=0)
    b.add_argument("--out", default="out")
    b.add_argument("--workers", type=int, default=4)
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO if a.verbose or a.cmd == "build" else logging.WARNING,
                        format="%(levelname)s %(message)s")
    try:
        session = fetch.Session(fetch.Client(a.user_agent) if a.user_agent else None, a.cache)
    except UserAgentMissing as exc:
        print(exc, file=sys.stderr)
        return 2
    if a.cmd == "show":
        show(session, a.tickers)
        return 0
    tickers = list(a.tickers)
    if a.file:
        with open(a.file, encoding="utf-8") as fh:
            tickers += [ln.strip() for ln in fh if ln.strip() and not ln.startswith("#")]
    if a.all:
        tickers += sorted(set(session.primary.values()))
    tickers = list(dict.fromkeys(t.upper() for t in tickers))
    if a.limit:
        tickers = tickers[: a.limit]
    if not tickers:
        ap.error("build needs tickers, --file or --all")
    build(session, tickers, a.out, a.workers)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
