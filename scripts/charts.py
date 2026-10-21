"""Draw the two README charts from data/customers.csv (standard library only).

    python scripts/charts.py
"""
from __future__ import annotations

import csv
import re
from collections import defaultdict
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INK, MUTED, BAR, TRACK, BG = "#111827", "#6b7280", "#0f766e", "#e5e7eb", "#ffffff"
FONT = "-apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif"


SUFFIX = re.compile(r"(?i),?\s+(?:inc\.?|corp\.?|corporation|co\.|company|ltd\.?|limited|plc|n\.?v\.?|"
                    r"holdings)$")


def short(name: str) -> str:
    """'Science Applications International Corporation' -> 'Science Applications'."""
    prev = None
    while prev != name:
        prev, name = name, SUFFIX.sub("", name).strip(" ,")
    return name if len(name) <= 34 else name[:33].rstrip() + "…"


def load() -> list[dict]:
    """The rows as extracted, with the hand-checked corrections applied
    (data/corrections-2026-10.csv: removed rows go, corrected ones take the new share)."""
    with open(ROOT / "data" / "customers.csv", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    path = ROOT / "data" / "corrections-2026-10.csv"
    if not path.exists():
        return rows
    with open(path, encoding="utf-8") as fh:
        fixes = {(c["reporter"], c["counterparty"], c["share_extracted"]): c for c in csv.DictReader(fh)}
    out = []
    for r in rows:
        c = fixes.get((r["reporter"], r["counterparty"], r["share"]))
        if c and c["action"] == "removed":
            continue
        if c and c["action"] == "corrected":
            r = {**r, "share": c["share_corrected"], "counterparty": c["counterparty_corrected"] or r["counterparty"]}
        out.append(r)
    return out


# Agencies of the federal government count as one customer, as ASC 280 has it.
FEDERAL = {"U.S. government", "Department of War", "Department of War and U.S. Intelligence Community",
           "DoW and U.S. Intelligence Community", "Department of Health and Human Services"}


def pct(v: float) -> str:
    """0.999 -> '99.9%', 0.91 -> '91%': rounding never turns a share into 100%."""
    return f"{v * 100:.1f}".rstrip("0").rstrip(".") + "%"


def bars(path: Path, title: str, subtitle: str, items: list[tuple[str, str, float, str]], scale_max: float) -> None:
    """items: (left label, right label, value, value text)."""
    w, left, row, top = 920, 330, 30, 96
    h = top + row * len(items) + 44
    bar_w = w - left - 150
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" '
           f'font-family="{FONT}">',
           f'<rect width="{w}" height="{h}" fill="{BG}"/>',
           f'<text x="24" y="40" font-size="22" font-weight="600" fill="{INK}">{escape(title)}</text>',
           f'<text x="24" y="66" font-size="14" fill="{MUTED}">{escape(subtitle)}</text>']
    for i, (a, b, v, vt) in enumerate(items):
        y = top + i * row
        lw = bar_w * min(v / scale_max, 1)
        out += [f'<text x="{left - 12}" y="{y + 15}" font-size="14" fill="{INK}" text-anchor="end">{escape(a)}</text>',
                f'<rect x="{left}" y="{y + 3}" width="{bar_w}" height="16" rx="3" fill="{TRACK}"/>',
                f'<rect x="{left}" y="{y + 3}" width="{lw:.1f}" height="16" rx="3" fill="{BAR}"/>',
                f'<text x="{left + bar_w + 10}" y="{y + 15}" font-size="14" font-weight="600" fill="{INK}">'
                f'{escape(vt)}</text>',
                f'<text x="{left + 8}" y="{y + 15}" font-size="12" fill="#ffffff">{escape(b)}</text>']
    out.append(f'<text x="24" y="{h - 16}" font-size="12" fill="{MUTED}">Source: latest 10-K, 20-F or 40-F on SEC '
               f'EDGAR, checked against each filing. github.com/GerritPro/edgar-supply-chain · ryufin.com/supply-chain</text>')
    out.append("</svg>")
    path.write_text("\n".join(out) + "\n", encoding="utf-8")


def main() -> None:
    rows = load()
    named = [r for r in rows if r["side"] == "customer" and r["basis"] == "revenue"
             and r["kind"] in ("listed", "named", "government") and float(r["share"]) >= 0.10]
    best: dict[str, dict] = {}
    for r in named:
        if r["reporter"] not in best or float(r["share"]) > float(best[r["reporter"]]["share"]):
            best[r["reporter"]] = r
    top = sorted(best.values(), key=lambda r: -float(r["share"]))[:20]
    bars(ROOT / "docs" / "top-dependencies.svg",
         "One customer, most of the revenue",
         "US-listed companies whose largest named customer buys the biggest share of what they sell",
         [(f'{short(r["reporter_name"])} ({r["reporter"]})', short(r["counterparty"]), float(r["share"]),
           pct(float(r["share"]))) for r in top], 1.0)

    suppliers: dict[str, set[str]] = defaultdict(set)
    label: dict[str, str] = {}
    for r in named:
        if r["kind"] == "government" and r["counterparty"] in FEDERAL:
            r = {**r, "counterparty": "U.S. government"}
        elif r["kind"] == "government" and r["counterparty"] not in ("Medicare", "Medicare Part D"):
            continue
        key = r["counterparty_ticker"] or ("Medicare" if r["counterparty"].startswith("Medicare") else r["counterparty"])
        suppliers[key].add(r["reporter"])
        label.setdefault(key, short(r["counterparty"]) + (f' ({r["counterparty_ticker"]})' if r["counterparty_ticker"] else ""))
    hubs = sorted(suppliers, key=lambda k: -len(suppliers[k]))[:12]
    peak = len(suppliers[hubs[0]])
    bars(ROOT / "docs" / "biggest-customers.svg",
         "The customers everyone depends on",
         "How many US-listed companies name each buyer as a major customer in their latest annual report",
         [(label[k], "", len(suppliers[k]), f"{len(suppliers[k])} companies") for k in hubs], peak)


if __name__ == "__main__":
    main()
