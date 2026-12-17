"""One month, end to end: download the reports, read them, check them, write the upload CSV.

Stages (each is also a script of its own, for running or debugging one step):
  1. download_reports.py    each fund's monthly report, from the fund manager's site or ShareSansar
                            -> reports/<YYYY-MM>_<Month>/<SYM>.pdf|jpg|png
  2. extract_holdings.py    reports with a text layer (incl. Preeti-font PDFs)
                            -> holdings/<Fund>_holdings.xlsx, a sheet per month
  3. ocr_holdings.py        scanned / image reports: PaddleOCR + the number reader in
                            ocr_models/number_crnn.pt; rows the API disagrees with are corrected
                            from the API (corrections/<month>.csv) unless --no-api
  4. reconcile_holdings.py  every fund compared with the funda API -> holdings/_reconciliation.xlsx
  5. export_upload.py       -> output/<month>_<year>_holdings_upload.csv  (the end result)

    python -X utf8 run_pipeline.py                         # newest month the managers have published
    python -X utf8 run_pipeline.py --month "Mangsir 2083"
    python -X utf8 run_pipeline.py --month 2083-07_Kartik --skip-download
    python -X utf8 run_pipeline.py --only csy --month "Kartik 2083"   # one fund, one month
    python -X utf8 run_pipeline.py --only NICBF,GSY        # some funds, newest month
                                                           # (the CSV still lists every fund that has data)
    python -X utf8 run_pipeline.py --no-api                # nothing from the API: raw OCR, no recon
"""
import argparse
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
REPORTS = ROOT / "reports"
MONTHS = ["Baisakh", "Jestha", "Ashad", "Shrawan", "Bhadra", "Ashwin",
          "Kartik", "Mangsir", "Poush", "Magh", "Falgun", "Chaitra"]
FOLDER_RE = re.compile(r"\d{4}-\d{2}_[A-Za-z]+")


def month_folder(text):
    """'2083-07_Kartik', 'Kartik 2083' or 'kartik-2083' -> '2083-07_Kartik'."""
    if FOLDER_RE.fullmatch(text):
        return text
    from download_reports import ym_from_text
    ym = ym_from_text(text)
    if not ym:
        sys.exit(f"can't read month {text!r}: use e.g. \"Kartik 2083\" or 2083-07_Kartik")
    return f"{ym[0]}-{ym[1]:02d}_{MONTHS[ym[1] - 1]}"


def newest_folder():
    folders = sorted(p.name for p in REPORTS.iterdir() if p.is_dir() and FOLDER_RE.fullmatch(p.name)) \
        if REPORTS.exists() else []
    if not folders:
        sys.exit("no report folders under reports/: run without --skip-download")
    return folders[-1]


def stage(n, title, script, *args):
    print(f"\n=== {n}/5 {title}: {script} {' '.join(args)}", flush=True)
    t = time.time()
    r = subprocess.run([sys.executable, "-X", "utf8", str(ROOT / script), *args], cwd=ROOT)
    if r.returncode != 0:
        sys.exit(f"\n{script} failed (exit {r.returncode}); fix that and rerun "
                 f"(add --skip-download to keep the files already downloaded)")
    print(f"--- {script} done in {time.time() - t:.0f}s", flush=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--month", help='"Kartik 2083" or 2083-07_Kartik (default: the newest published)')
    ap.add_argument("--only", help="fund symbol(s), any case, comma-separated: csy or NICBF,GSY")
    ap.add_argument("--skip-download", action="store_true", help="use the reports already in reports/")
    ap.add_argument("--no-sharesansar", action="store_true", help="download from the managers' sites only")
    ap.add_argument("--no-api", action="store_true",
                    help="don't correct OCR rows from the API and don't reconcile")
    ap.add_argument("--keep-corrections", action="store_true",
                    help="apply corrections/<month>.csv as it is instead of rebuilding it from the API")
    ap.add_argument("--reocr", action="store_true", help="ignore the OCR cache in reports/ocr/")
    args = ap.parse_args()
    only = []
    if args.only:
        from extract_holdings import FUNDS
        syms = [s.strip().upper() for s in args.only.split(",") if s.strip()]
        unknown = [s for s in syms if s not in FUNDS]
        if unknown:
            sys.exit(f"unknown fund symbol(s): {', '.join(unknown)}\nknown: {', '.join(sorted(FUNDS))}")
        only = ["--only", ",".join(syms)]
    month = month_folder(args.month) if args.month else None

    if args.skip_download:
        print("=== 1/5 download: skipped")
    else:
        label = ["--month", f"{month.split('_')[1]} {month[:4]}"] if month else []
        stage(1, "download", "download_reports.py", *label, *only,
              *(["--no-sharesansar"] if args.no_sharesansar else []))
    month = month or newest_folder()
    if not (REPORTS / month).is_dir():
        sys.exit(f"no reports for {month}: nothing was published or downloaded for that month yet")
    print(f"\nMonth: {month}  ({len(list((REPORTS / month).glob('*.*')))} report files)")

    m = ["--month", month]
    stage(2, "text reports", "extract_holdings.py", *m, *only)
    ocr = [*m, *only, *(["--reocr"] if args.reocr else [])]
    if not args.no_api and not args.keep_corrections:
        ocr.append("--make-corrections")
    elif args.no_api:
        ocr.append("--no-corrections")
    stage(3, "image reports (OCR)", "ocr_holdings.py", *ocr)
    if args.no_api:
        print("\n=== 4/5 reconcile with the API: skipped (--no-api)")
    else:
        stage(4, "reconcile with the API", "reconcile_holdings.py", *m, *only)
    stage(5, "upload CSV", "export_upload.py", *m)


if __name__ == "__main__":
    main()
