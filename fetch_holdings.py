"""Holdings for one month, straight from the web: nothing is kept but the CSV.

For each fund asked for it finds that month's report on the fund manager's site (else on
ShareSansar), downloads it into memory, reads it, and writes one upload CSV:

  - PDFs with a text layer (Preeti fonts included) are parsed directly;
  - scanned PDFs and JPG/PNG reports go through PaddleOCR and the number reader in
    ocr_models/number_crnn.pt;
  - where the funda API has the fund's holdings for the month, OCR rows that disagree with it
    are corrected from it (--no-api to skip) and every fund is checked against it.

No report, OCR result, workbook or API response is written to disk: a report sits in a temporary
folder only while it is read (the PDF and image readers need a file) and is deleted right after.

    python -X utf8 fetch_holdings.py --month "Kartik 2083"                  # every fund
    python -X utf8 fetch_holdings.py --month "Kartik 2083" --only csy       # one fund
    python -X utf8 fetch_holdings.py --month "Kartik 2083" --only csy,nicbf,gsy
    python -X utf8 fetch_holdings.py                                        # newest month published
    python -X utf8 fetch_holdings.py --month "Kartik 2083" --out kartik.csv

Output: output/<month>_<year>_holdings_upload.csv (all funds) or
        output/<month>_<year>_<FUNDS>_holdings_upload.csv (--only), same columns as export_upload.py.
"""
import argparse
import collections
import statistics
import sys
import tempfile
import time
from pathlib import Path

import requests

import download_reports as D
import export_upload as X
import extract_holdings as E
import reconcile_holdings as R

ROOT = Path(__file__).resolve().parent
FUNDS = {f["sym"]: f for f in D.FUNDS}


def log(s=""):
    print(s, flush=True)


# ----------------------------------------------------------------------------- 1. find & download

def resolve(f):
    """Every (ym, url, source) the manager's own site lists for the fund."""
    if not f.get("kind"):
        return []
    try:
        return D.RESOLVERS[f["kind"]](f)
    except Exception as e:                                 # one broken site shouldn't stop the run
        log(f"  {f['sym']:<9} manager's site failed: {str(e)[:80]}")
        return []


def fetch_bytes(url):
    r = D.session.get(url, timeout=120)
    r.raise_for_status()
    ctype = r.headers.get("Content-Type", "").split(";")[0].strip().lower()
    if ctype not in D.EXT_BY_TYPE:
        raise ValueError(f"unexpected content type {ctype!r}")
    return r.content, D.EXT_BY_TYPE[ctype]


def download(f, cands, target, sharesansar=True):
    """(bytes, extension, source) of the fund's report for exactly the target month, or a reason."""
    res = D.pick(cands, target)
    if (not res or res[0] != target) and sharesansar and f.get("ss"):
        res = D.sharesansar(f, target, log) or res
    if not res or res[0] != target:
        return None, (f"only {D.month_label(res[0])} published" if res else "no report found")
    ym, url, source = res
    try:
        data, ext = fetch_bytes(url)
    except Exception as e:
        ss = D.sharesansar(f, target, log) if sharesansar and source == "official" and f.get("ss") else None
        if not ss:
            return None, f"download failed: {str(e)[:80]}"
        try:
            data, ext = fetch_bytes(ss[1])
            source = ss[2]
        except Exception as e2:
            return None, f"download failed: {str(e2)[:80]}"
    return (data, ext, source.split(" ")[0]), None


# ----------------------------------------------------------------------------- 2. read

def text_rows(path):
    """Rows of a PDF with a text layer, or None when it has none worth parsing."""
    if path.suffix.lower() != ".pdf":
        return None
    toks = E.tokens_from_pdf(path)
    if len(toks) <= 200:
        return None
    rows, checks = E.better(E.parse_tables(toks), E.parse_marker_layout(toks))
    return (rows, checks) if rows else None


def ocr_rows(path, ref):
    """Rows of a scanned or image report: the OCR steps of ocr_holdings.py without its cache."""
    import ocr_holdings as O
    images = O.page_images(path)
    pages = [dict(size=[img.shape[1], img.shape[0]], items=O.ocr_page(img)) for img in images]
    for page, img in zip(pages, images):
        O.split_tall(page, img)
    O.read_numbers(pages, images)
    return O.parse(pages, ref)


def holdings(rows, names):
    """(symbol, english, sector, units, value) of the listed shares, and names with no symbol."""
    out, unknown = [], []
    for r in rows:
        if r.get("sector") == "Debentures" or not r.get("value"):
            continue
        own = (r.get("english", ""), r.get("symbol", ""), r.get("gt_sector", ""))
        eng, sym, sec = own if r.get("symbol") else (E.lookup_row(names, r) or own)
        if not sym:
            unknown.append(r.get("name_np", ""))
            continue
        out.append((sym, eng, sec or r.get("sector", ""), r.get("units") or 0, r["value"]))
    return out, unknown


# ----------------------------------------------------------------------------- 3. the API

def api_month(sym, month_bs, session):
    """(symbol -> [qty, amount, company], symbol -> sector) for the month, or (None, {})."""
    try:
        r = session.get(R.API.format(sym=sym), timeout=60)
        if r.status_code == 404:
            return None, {}
        r.raise_for_status()
        data = r.json()
    except (requests.RequestException, ValueError) as e:
        log(f"  {sym:<9} API error: {str(e)[:80]}")
        return None, {}
    finally:
        time.sleep(0.5)
    alias = R.symbol_aliases()
    sectors = {}
    for month_rows in ((data.get("holdings_monthly") or {}).get("by_month") or {}).values():
        for h in month_rows:
            if h.get("symbol") and h.get("sector"):
                sectors[alias.get(h["symbol"], h["symbol"])] = h["sector"]
    return R.api_holdings(data, month_bs), sectors


def compare(ours, api):
    """How our holdings stand against the API's."""
    if api is None:
        return "no API data"
    mine = collections.defaultdict(lambda: [0.0, 0.0])
    for sym, _, _, units, value in ours:
        mine[sym][0] += units
        mine[sym][1] += value
    bad = sorted(s for s in set(mine) | set(api)
                 if s not in mine or s not in api
                 or abs(mine[s][0] - api[s][0]) >= 0.5 or abs(mine[s][1] - api[s][1]) > 2)
    return "matches API" if not bad else f"{len(bad)} differ from API: {', '.join(bad[:6])}"


# ----------------------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--month", help='"Kartik 2083" (default: the newest month published)')
    ap.add_argument("--only", help="fund symbol(s), any case, comma-separated: csy or NICBF,GSY")
    ap.add_argument("--out", type=Path, help="CSV path (default under output/)")
    ap.add_argument("--no-api", action="store_true", help="no API: raw OCR, no check against the API")
    ap.add_argument("--no-sharesansar", action="store_true", help="the managers' own sites only")
    args = ap.parse_args()

    syms = list(FUNDS)
    if args.only:
        syms = [s.strip().upper() for s in args.only.split(",") if s.strip()]
        unknown = [s for s in syms if s not in FUNDS]
        if unknown:
            sys.exit(f"unknown fund symbol(s): {', '.join(unknown)}\nknown: {', '.join(sorted(FUNDS))}")
    target = None
    if args.month:
        target = D.ym_from_text(args.month)
        if not target:
            sys.exit(f"can't read month {args.month!r}: use e.g. \"Kartik 2083\"")
        D.WANT = target                                    # paged sites read back to that month

    t0 = time.time()
    log(f"Finding reports for {len(syms)} fund(s)...")
    found = {s: resolve(FUNDS[s]) for s in syms}
    if target is None:
        months = [D.newest(c)[0] for c in found.values() if D.newest(c)]
        if not months:
            sys.exit("no reports found: give --month")
        target = max(months)
    label = D.month_label(target)
    month_bs = f"{target[0]}-{target[1]:02d}"
    log(f"Month: {label}\n")

    reports, status = {}, {}
    for s in syms:
        rep, why = download(FUNDS[s], found[s], target, not args.no_sharesansar)
        if rep:
            reports[s] = rep
            log(f"  {s:<9} {rep[2]:<12} {len(rep[0]) // 1024:>6} KB {rep[1]}")
        else:
            status[s] = why
            log(f"  {s:<9} {why}")
    if not reports:
        sys.exit(f"\nno reports for {label}")

    api, sectors = {}, X.api_sectors()                     # sectors: earlier API data, if any on disk
    if not args.no_api:
        log("\nAPI holdings for the month...")
        session = requests.Session()
        session.headers["User-Agent"] = R.UA
        for s in reports:
            api[s], sec = api_month(s, month_bs, session)
            sectors.update(sec)

    names = E.load_names()
    gt_sector = {v[1]: v[2] for v in names.values() if v[1] and v[2]}
    prices = collections.defaultdict(list)                 # symbol -> prices seen this month
    for a in api.values():
        for sym, (q, amt, _) in (a or {}).items():
            if q:
                prices[sym].append(amt / q)

    lines, kinds = {}, {}
    with tempfile.TemporaryDirectory(prefix="mf-report-") as tmp:
        files = {}
        for s, (data, ext, _) in reports.items():
            files[s] = Path(tmp) / f"{s}{ext}"
            files[s].write_bytes(data)
        log("\nReading text reports...")
        parsed, scans = {}, []
        for s, path in files.items():
            try:
                got = text_rows(path)
            except Exception as e:
                got = None
                log(f"  {s:<9} text layer unreadable ({str(e)[:60]}); trying OCR")
            if got:
                parsed[s] = got
                kinds[s] = "text"
                for sym, _, _, u, v in holdings(got[0], names)[0]:
                    if u:
                        prices[sym].append(v / u)
            else:
                scans.append(s)
        ref = {s: statistics.median(p) for s, p in prices.items()}
        if scans:
            log(f"Reading {len(scans)} scanned/image report(s) with OCR...")
            import ocr_holdings as O
        for s in scans:
            try:
                rows, checks = ocr_rows(files[s], ref)
            except Exception as e:
                status[s] = f"OCR failed: {str(e)[:80]}"
                log(f"  {s:<9} {status[s]}")
                continue
            if api.get(s):
                n = O.apply_corrections(rows, checks, O.make_corrections(s, rows, api[s]))
                kinds[s] = f"OCR, {n} row(s) corrected from API" if n else "OCR"
            else:
                kinds[s] = "OCR"
            parsed[s] = (rows, checks)
            log(f"  {s:<9} {len(rows)} rows")
    # the temporary folder and every report in it are gone here

    company = X.company_names()
    for s in syms:
        if s not in parsed:
            continue
        rows, unknown = holdings(parsed[s][0], names)
        rows = [(sym, eng, sectors.get(sym) or gt_sector.get(sym) or sec, u, v)
                for sym, eng, sec, u, v in rows]
        lines[s] = X.fund_lines(s, label, rows, sectors, company)
        status[s] = (f"{len(lines[s])} holdings ({kinds[s]}; {E.verdict(parsed[s][1])})"
                     + ("" if args.no_api else f"; {compare(rows, api.get(s))}")
                     + (f"; {len(unknown)} name(s) not recognised, left out" if unknown else ""))

    month, year = label.split()
    out = args.out or (ROOT / "output" / (f"{month.lower()}_{year}_holdings_upload.csv" if not args.only else
                                          f"{month.lower()}_{year}_{'-'.join(syms)}_holdings_upload.csv"))
    all_lines = [ln for s in sorted(lines) for ln in lines[s]]
    log(f"\n{label}")
    for s in syms:
        log(f"  {s:<9} {status.get(s, '')}")
    if not all_lines:
        sys.exit("\nnothing to write")
    X.write_csv(out, all_lines)
    log(f"\n{len(all_lines)} holdings from {len(lines)} fund(s) -> {out}   ({time.time() - t0:.0f}s)")


if __name__ == "__main__":
    main()
