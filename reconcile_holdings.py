"""Reconcile holdings/*.xlsx against the funda.aurasrp.com.np mutual-fund API.

For each fund with a holdings workbook, the API's holdings for the same BS month
(holdings_monthly.by_month["2083-07"], etc.) are compared symbol by symbol:
quantity must match exactly and market value within Rs 2 (paisa rounding).

Writes a "Recon <month>" sheet into each fund's workbook and a summary workbook
holdings/_reconciliation.xlsx. API responses are cached in reports/api/<month>/.

    python -X utf8 reconcile_holdings.py                  # newest month, all funds
    python -X utf8 reconcile_holdings.py --only KSY,SAGF --refresh
"""
import argparse
import collections
import json
import re
import time

import requests
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill

from extract_holdings import FUNDS, OUT, REPORTS, safe_filename

API = "https://funda.aurasrp.com.np/api/mutual-funds/{sym}"
UA = "mutual-funds-data/1.0 (holdings reconciliation)"
VALUE_TOL = 2.0
RED = PatternFill("solid", fgColor="F8D7DA")
GREEN = PatternFill("solid", fgColor="D4EDDA")
BOLD = Font(bold=True)


def fetch(sym, month_dir, refresh, session):
    cache = REPORTS / "api" / month_dir / f"{sym}.json"
    if cache.exists() and not refresh:
        return json.loads(cache.read_text(encoding="utf-8"))
    r = session.get(API.format(sym=sym), timeout=60)
    r.raise_for_status()
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(r.text, encoding="utf-8")
    time.sleep(1)
    return r.json()


def our_holdings(path, month_label):
    """symbol -> [qty, value, [english names]] from the month sheet of a fund workbook."""
    wb = load_workbook(path, read_only=True)
    if month_label not in wb.sheetnames:
        return None
    out = collections.defaultdict(lambda: [0.0, 0.0, []])
    for r in wb[month_label].iter_rows(values_only=True):
        if r and isinstance(r[0], int) and r[1] != "Debentures":   # data rows; the API lists shares only
            o = out[r[3] or f"? {r[2]}"]
            o[0] += r[5] or 0
            o[1] += r[6] or 0
            o[2].append(r[2])
    return out


ALIASES_CSV = OUT.parent / "symbol_aliases.csv"


def symbol_aliases():
    """API symbol -> real symbol, for typos in the API data (symbol_aliases.csv)."""
    import csv
    if not ALIASES_CSV.exists():
        return {}
    with ALIASES_CSV.open(encoding="utf-8-sig") as f:
        return {r["api_symbol"].strip(): r["symbol"].strip() for r in csv.DictReader(f) if r.get("api_symbol")}


def api_holdings(data, month_bs):
    rows = ((data.get("holdings_monthly") or {}).get("by_month") or {}).get(month_bs)
    if rows is None:
        return None
    alias = symbol_aliases()
    out = collections.defaultdict(lambda: [0.0, 0.0, ""])
    for h in rows:
        a = out[alias.get(h["symbol"], h["symbol"])]
        a[0] += h.get("qty") or 0
        a[1] += h.get("amount") or 0
        a[2] = h.get("company") or a[2]
    return out


def compare(ours, api):
    lines = []
    for s in sorted(set(ours) | set(api)):
        o, a = ours.get(s), api.get(s)
        name = ", ".join(dict.fromkeys(o[2])) if o else a[2]
        if o and a:
            dq, dv = o[0] - a[0], o[1] - a[1]
            status = ("MATCH" if abs(dq) < 0.5 and abs(dv) <= VALUE_TOL else
                      "QTY DIFF" if abs(dq) >= 0.5 else "VALUE DIFF")
        else:
            dq = dv = None
            status = "ONLY IN REPORT" if o else "ONLY IN API"
        lines.append([s, name, o[0] if o else None, a[0] if a else None, dq,
                      o[1] if o else None, a[1] if a else None, dv, status])
    return lines


def write_recon_sheet(path, month_label, lines, verdict):
    wb = load_workbook(path)
    title = f"Recon {month_label}"
    if title in wb.sheetnames:
        del wb[title]
    ws = wb.create_sheet(title)
    ws.append([f"Reconciliation vs {API.split('/api')[0]} ({month_label})"])
    ws.append([verdict])
    ws.append([])
    ws.append(["Symbol", "Company", "Units (report)", "Units (API)", "Units diff",
               "Value (report)", "Value (API)", "Value diff", "Status"])
    for c in ws[4]:
        c.font = BOLD
    for ln in lines:
        ws.append(ln)
        ws.cell(ws.max_row, 9).fill = GREEN if ln[8] == "MATCH" else RED
    for col, w in zip("ABCDEFGHI", (10, 45, 14, 14, 11, 17, 17, 11, 15)):
        ws.column_dimensions[col].width = w
    wb.save(path)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--month", help="month folder under reports/, e.g. 2083-07_Kartik (default newest)")
    ap.add_argument("--only", help="comma-separated symbols")
    ap.add_argument("--refresh", action="store_true", help="re-download API data even if cached")
    args = ap.parse_args()

    months = sorted(p.name for p in REPORTS.iterdir() if p.is_dir() and re.match(r"\d{4}-\d{2}_", p.name))
    month_dir = args.month or months[-1]
    month_bs, month_label = month_dir[:7], f"{month_dir.split('_')[1]} {month_dir[:4]}"
    syms = [s.strip().upper() for s in args.only.split(",")] if args.only else list(FUNDS)

    session = requests.Session()
    session.headers["User-Agent"] = UA
    summary = []
    for sym in syms:
        path = OUT / f"{safe_filename(FUNDS[sym][0])}_holdings.xlsx"
        ours = our_holdings(path, month_label) if path.exists() else None
        if ours is None:
            continue                                   # not converted (e.g. image report)
        try:
            data = fetch(sym, month_dir, args.refresh, session)
        except (requests.RequestException, ValueError) as e:
            summary.append([sym, "API ERROR", str(e)[:80], len(ours), None, 0, 0, 0])
            print(f"{sym:<9} API error: {e}")
            continue
        api = api_holdings(data, month_bs)
        if api is None:
            have = [m["month_bs"] for m in (data.get("holdings_monthly") or {}).get("months", [])]
            note = f"API has no {month_bs} holdings (latest: {max(have) if have else 'none'})"
            summary.append([sym, "NOT IN API", note, len(ours), None, 0, 0, 0])
            print(f"{sym:<9} {note}")
            continue
        lines = compare(ours, api)
        bad = [ln for ln in lines if ln[8] != "MATCH"]
        tv_o, tv_a = sum(v[1] for v in ours.values()), sum(v[1] for v in api.values())
        verdict = ("RECONCILED - all %d holdings match on units and value" % len(lines) if not bad else
                   "DIFFERENCES - %d of %d holdings differ: %s" %
                   (len(bad), len(lines), ", ".join(f"{b[0]} ({b[8]})" for b in bad)))
        write_recon_sheet(path, month_label, lines, verdict)
        summary.append([sym, "RECONCILED" if not bad else "DIFFERENCES", verdict, len(ours), len(api),
                        round(tv_o, 2), round(tv_a, 2), round(tv_o - tv_a, 2)])
        print(f"{sym:<9} {verdict}")

    summary_path = OUT / "_reconciliation.xlsx"
    if args.only and summary_path.exists():
        # some funds only: keep the other funds' lines from the same month's summary
        old = load_workbook(summary_path, read_only=True)
        if f"Summary {month_label}" in old.sheetnames:
            done = {s[0] for s in summary}
            kept = [list(r) for r in old[f"Summary {month_label}"].iter_rows(min_row=2, values_only=True)
                    if r and r[0] and r[0] not in done]
            old.close()
            order = {s: i for i, s in enumerate(FUNDS)}
            summary = sorted(kept + summary, key=lambda s: order.get(s[0], len(order)))

    wb = Workbook()
    ws = wb.active
    ws.title = f"Summary {month_label}"
    ws.append(["Fund", "Status", "Detail", "Holdings (report)", "Holdings (API)",
               "Total value (report)", "Total value (API)", "Diff"])
    for c in ws[1]:
        c.font = BOLD
    for s in summary:
        ws.append(s)
        ws.cell(ws.max_row, 2).fill = GREEN if s[1] == "RECONCILED" else RED
    for col, w in zip("ABCDEFGH", (10, 14, 70, 10, 10, 18, 18, 8)):
        ws.column_dimensions[col].width = w
    wb.save(summary_path)
    ok = sum(1 for s in summary if s[1] == "RECONCILED")
    print(f"\n{ok}/{len(summary)} funds reconciled -> {OUT / '_reconciliation.xlsx'}")


if __name__ == "__main__":
    main()
