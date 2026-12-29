# mutual-funds-datasets

Stock-wise holdings of every closed-end mutual fund on NEPSE, month by month, taken from the
funds' own monthly NAV reports.

Each of the 47 funds publishes a monthly report listing every share it holds. The reports come as
text PDFs (many in the old Preeti font), scanned PDFs or JPG/PNG images, in Nepali, with a
different layout for nearly every fund manager. The scripts here download them, read them
(text parsing or OCR), match each Nepali company name to its NEPSE symbol, check the result against
the totals printed in the report and against a reference holdings API, and write one CSV per month.

## Quick start

Python 3.10+ on Windows (other systems should work, untested).

```powershell
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
```

Get a month's holdings straight from the web. Nothing is stored except the CSV:

```powershell
python -X utf8 fetch_holdings.py --month "Kartik 2083"                     # all funds
python -X utf8 fetch_holdings.py --month "Kartik 2083" --only csy          # one fund
python -X utf8 fetch_holdings.py --month "Kartik 2083" --only csy,nicbf    # some funds
python -X utf8 fetch_holdings.py                                           # newest month published
```

The result goes to `output/kartik_2083_holdings_upload.csv`, or to
`output/kartik_2083_CSY-NICBF_holdings_upload.csv` with `--only`; `--out` picks another path.
Always run with `-X utf8`: the scripts print Nepali text.

## Output

One row per fund and holding:

| Column | Meaning |
|---|---|
| Mutual Funds | fund symbol, e.g. `NICBF` |
| Month Year | Nepali (BS) month of the report, e.g. `Kartik 2083` |
| symbol | NEPSE symbol of the holding |
| Company | company name in English |
| Sector | sector, using the API's sector names (`Hydro Power`, `Microcredit`, ...) |
| %Weight | the holding's share of the fund's listed holdings, in percent; sums to 100 per fund |
| Qty | units held |
| Amount(as published) | market value as printed in the report, in NPR |
| Current Market Value, %Change Since Publication | left empty |

Debentures and bonds are left out, as they are in the API. Some reports print values rounded to
the rupee, so an amount can differ from the API's figure by less than Rs 2.

## Two ways to run it

**`fetch_holdings.py`** does everything in memory: download, read, check, CSV. Each report sits in
a temporary folder only while it is read. Nothing is cached, so every run redoes the OCR: about a
minute for one scanned fund, much longer for all 47.

**`run_pipeline.py`** runs the same steps through the individual scripts and keeps everything on
disk: the reports, the OCR results, an Excel workbook per fund, the API comparison and the CSV.
Use it to look into a fund's figures, or to work on the extraction itself.

```powershell
python -X utf8 run_pipeline.py --month "Kartik 2083"
python -X utf8 run_pipeline.py --month "Kartik 2083" --only csy --skip-download
```

Options shared by both scripts: `--month`, `--only` (any case, comma-separated), `--no-api` (no API
corrections and no API check), `--no-sharesansar` (managers' own sites only). `run_pipeline.py` also
has `--skip-download`, `--keep-corrections` and `--reocr`.

## How it works

1. **Download** (`download_reports.py`). Fund managers' report URLs can't be guessed, so for each
   manager it reads the site's API or listing page. If a manager hasn't posted the month, it falls
   back to the ShareSansar announcement. Notes on each manager's site are in
   [monthlyreports.md](monthlyreports.md).
2. **Text PDFs** (`extract_holdings.py`, `preeti.py`). Words are read with their positions and
   grouped into table rows; Preeti-font text is converted to Unicode. Every sector subtotal and the
   grand total are compared with the printed ones.
3. **Scans and images** (`ocr_holdings.py`, `ocr_digits.py`). PaddleOCR finds the text boxes and
   reads the Devanagari names. Numbers are read again by a small model trained for the digit faces
   these reports use (`ocr_models/number_crnn.pt`), which also offers alternative readings. For each
   row the reader picks the units and value that agree with each other (value = units × a price)
   and with the price other funds report for the same share that month.
4. **Names to symbols**. Nepali names are spelt many ways, and OCR garbles them further. Each name
   is reduced to a spelling-tolerant key and matched against
   [ground_truths/nepse_companies.json](ground_truths/nepse_companies.json) and
   [company_names.csv](company_names.csv), with fuzzy matching for the rest.
5. **Check against the API**. The reference API has holdings for most funds. OCR rows that differ
   from it are corrected from it, and the corrections are listed in `corrections/<month>.csv`.
   Text-PDF rows are never changed; they are only compared (`reconcile_holdings.py`).
6. **Export** (`export_upload.py`): one CSV per month in the format above.

## Files

| Path | What it is |
|---|---|
| `fetch_holdings.py` | web to CSV in one go, nothing stored |
| `run_pipeline.py` | the same steps through the scripts below, keeping every intermediate file |
| `download_reports.py` | finds and downloads each fund's monthly report |
| `extract_holdings.py` | parses text PDFs; name matching; writes the fund workbooks |
| `preeti.py` | Preeti legacy font to Unicode |
| `ocr_holdings.py` | OCR of scanned and image reports; API corrections |
| `ocr_digits.py` | the number-reading model: training, fine-tuning, reading |
| `reconcile_holdings.py` | compares each fund workbook with the API |
| `export_upload.py` | builds the monthly CSVs from the fund workbooks |
| `company_names.csv` | Nepali spellings → English name, symbol, sector |
| `ground_truths/nepse_companies.json` | NEPSE company list: symbol, English and Nepali names, sector |
| `symbol_aliases.csv` | typos in the API's symbols (e.g. `NICEOF` → `NICEF`) |
| `corrections/<month>.csv` | how the raw OCR differed from the API, per fund (generated) |
| `ocr_models/number_crnn.pt` | the trained number reader |
| `certs/` | an intermediate certificate one manager's site doesn't send |
| `monthlyreports.md` | each manager's report links and quirks |
| `capitals.md` | the closed-end funds and their managers |
| `reports/` | downloaded reports, OCR and API cache (`run_pipeline.py` only; not in git) |
| `holdings/` | one Excel workbook per fund: a sheet per month, its checks and its API comparison |
| `output/` | the monthly upload CSVs |

## When something is wrong

**A company comes out under the wrong symbol.** The report spells it in a way the name list doesn't
have, so the matcher picked the closest name it knows. Add the spelling exactly as the report
prints it, even if misspelt, to `company_names.csv`:

```
<Nepali name as printed>,<English name>,<SYMBOL>,<API sector>,manual
```

To find these, look for `relabel` lines in `corrections/<month>.csv`: each one is a row the OCR gave
symbol `row_symbol` and the API says is `symbol`. Don't edit the corrections files by hand; the next
run rewrites them.

**Names not in company_names.csv.** `extract_holdings.py` prints how many names it couldn't match;
`--dump-names` lists them.

**The OCR misreads numbers.** Fine-tune the number reader on the month's scans, using the API's
figures as labels:

```powershell
python -X utf8 ocr_holdings.py --month 2083-07_Kartik --harvest
python -X utf8 ocr_digits.py finetune 3
```

Then rerun the month and compare the counts of `fix` lines in its corrections file.

## Known gaps

- NICEF and MNMF2 have no API data, so their OCR rows can't be corrected or checked.
- SLCF's report leaves "माथिल्लो" out of Mathillo Mailung Khola's name, so it comes out as MKJC where
  the API has MMKJL.
- A few reports disagree with the API on what a holding is (the name points to one company, the
  price to another). The API is taken as correct for OCR funds; text-PDF funds keep what the report
  says.
- Some reports for Ashad to Bhadra 2083 aren't downloaded (NMBHF2, NSIF2, and SLCF for Ashad), so
  those months have fewer funds.

## Sources

Reports come from the fund managers' websites and ShareSansar.
Requests identify themselves as `mutual-funds-data/1.0` and are spaced out. Nicasia Capital's site
refuses automated requests, so its funds come from ShareSansar.
