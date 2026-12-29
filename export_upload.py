"""Write each month's holdings, every fund, as one upload CSV.

Reads the month's sheet from every holdings/*_holdings.xlsx and writes
output/<month>_<year>_holdings_upload.csv with the columns

    Mutual Funds, Month Year, symbol, Company, Sector, %Weight, Qty,
    Amount(as published), Current Market Value, %Change Since Publication

- Rows are the fund's listed shares and fund units: debentures and names without a symbol are left out.
- Sector is the funda API's sector for the symbol (reports/api cache), so all funds share one set
  of sector names; the report's own sector headings vary too much from fund to fund.
- Company is the name earlier upload files used for the symbol (output_temp/*_holdings_upload.csv),
  else the ground-truth English name, else the workbook's.
- %Weight is the row's share of the fund's exported rows, in percent.
- Current Market Value and %Change Since Publication are left empty.

    python -X utf8 export_upload.py                       # every month with a sheet
    python -X utf8 export_upload.py --month 2083-07_Kartik
"""
import argparse
import collections
import csv
import json
import re
from pathlib import Path

from openpyxl import load_workbook

import extract_holdings as E

ROOT = Path(__file__).resolve().parent
OUT_DIR = ROOT / "output"
REFERENCE = ROOT / "output_temp"
API_DIR = E.REPORTS / "api"
COLUMNS = ["Mutual Funds", "Month Year", "symbol", "Company", "Sector", "%Weight", "Qty",
           "Amount(as published)", "Current Market Value", "%Change Since Publication"]

# our sector headings -> the API's sector names, for a symbol the API has never listed
SECTOR_FALLBACK = {
    "Commercial Banks": "Commercial Banks", "Development Banks": "Development Bank",
    "Finance": "Finance", "Hotels & Tourism": "Hotels", "Hydropower": "Hydro Power",
    "Life Insurance": "Life Insurance", "Non-Life Insurance": "Non Life Insurance",
    "Reinsurance": "ReInsurance", "Manufacturing & Processing": "Manufacturing And Processing",
    "Microfinance": "Microcredit", "Mutual Funds": "Mutual Fund", "Trading": "Trading",
    "Investment": "Organized Fund",
}


def api_sectors():
    """symbol -> the sector the API gives it most often, over every cached month; for a symbol
    with no cached API data, the sector column of company_names.csv (same sector names)."""
    out = {}
    if E.NAMES_CSV.exists():
        with E.NAMES_CSV.open(encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                if r.get("symbol") and r.get("sector"):
                    out.setdefault(r["symbol"], r["sector"])
    seen = collections.defaultdict(collections.Counter)
    for p in API_DIR.glob("*/*.json"):
        try:
            d = json.loads(p.read_text("utf-8"))
        except ValueError:
            continue
        for holdings in ((d.get("holdings_monthly") or {}).get("by_month") or {}).values():
            for h in holdings:
                if h.get("symbol") and h.get("sector"):
                    seen[h["symbol"]][h["sector"]] += 1
    out.update({s: c.most_common(1)[0][0] for s, c in seen.items()})
    return out


def company_names():
    """symbol -> English name: earlier upload files first, then the ground truth."""
    out = {}
    if E.GROUND_TRUTH.exists():
        for c in json.loads(E.GROUND_TRUTH.read_text("utf-8"))["companies"]:
            out.setdefault(c["symbol"], c["name_en"])
    for p in sorted(REFERENCE.glob("*_holdings_upload.csv")):
        with p.open(encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                if r.get("symbol") and r.get("Company"):
                    out[r["symbol"]] = r["Company"]
    return out


def number(x):
    """12345.0 -> "12345", 31325718.90 -> "31325718.9"."""
    return f"{x:.2f}".rstrip("0").rstrip(".")


def month_rows(fund_sym, path, label):
    """The fund's (symbol, english, sector, units, value) rows from the month's sheet, or None."""
    wb = load_workbook(path, read_only=True)
    if label not in wb.sheetnames:
        return None
    rows = []
    for r in wb[label].iter_rows(min_row=6, values_only=True):
        if not (r and isinstance(r[0], int)):
            continue
        sector, eng, sym, units, value = r[1], r[2], r[3], r[5], r[6]
        if not sym or sector == "Debentures" or not value:
            continue
        rows.append((sym, eng or "", sector or "", units or 0, value))
    return rows


def fund_lines(fund_sym, label, rows, sectors, names):
    """CSV lines for one fund: rows are (symbol, english, sector, units, value), debentures and
    rows without a symbol already left out. A symbol listed twice becomes one line."""
    merged = {}
    for sym, eng, sector, units, value in rows:
        m = merged.setdefault(sym, [eng, sector, 0, 0.0])
        m[2] += units or 0
        m[3] += value or 0
    total = sum(m[3] for m in merged.values()) or 1
    out = []
    for sym in sorted(merged):
        eng, sector, units, value = merged[sym]
        company = names.get(sym) or re.sub(r"\s*\((Promoter)\)", r" \1", eng or "")
        out.append([fund_sym, label, sym, company, sectors.get(sym) or SECTOR_FALLBACK.get(sector, sector),
                    number(round(value / total * 100, 2)), number(units), number(value), "", ""])
    return out


def write_csv(path, lines):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(COLUMNS)
        w.writerows(lines)


def export(month_dir, sectors, names):
    label = f"{month_dir.split('_')[1]} {month_dir[:4]}"
    out_rows, skipped = [], []
    for fund_sym in sorted(E.FUNDS):
        path = E.OUT / f"{E.safe_filename(E.FUNDS[fund_sym][0])}_holdings.xlsx"
        rows = month_rows(fund_sym, path, label) if path.exists() else None
        if not rows:
            skipped.append(fund_sym)
            continue
        out_rows += fund_lines(fund_sym, label, rows, sectors, names)
    if not out_rows:
        return None, skipped
    month, year = label.split()
    p = OUT_DIR / f"{month.lower()}_{year}_holdings_upload.csv"
    write_csv(p, out_rows)
    return p, skipped, len(out_rows), len({r[0] for r in out_rows})


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--month", help="month folder under reports/, e.g. 2083-07_Kartik (default: all)")
    args = ap.parse_args()
    months = [args.month] if args.month else sorted(
        p.name for p in E.REPORTS.iterdir() if p.is_dir() and re.match(r"\d{4}-\d{2}_", p.name))
    sectors, names = api_sectors(), company_names()
    for m in months:
        p, skipped, *n = export(m, sectors, names)
        if p is None:
            print(f"{m}: no holdings sheets")
            continue
        print(f"{m}: {n[0]} rows, {n[1]} funds -> {p.relative_to(ROOT)}"
              + (f"  (no sheet: {', '.join(skipped)})" if skipped else ""))


if __name__ == "__main__":
    main()
