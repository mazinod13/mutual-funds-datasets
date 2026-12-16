"""Extract stock-wise holdings from the monthly NAV reports and write one Excel file per fund.

Reads reports/<month>/<SYMBOL>.pdf (text PDFs in Preeti-layout fonts), converts the Nepali to
Unicode, maps company names to English with company_names.csv, checks every sector against
its printed total, and writes holdings/<Fund Name>_holdings.xlsx with one sheet per month.

Image reports (scans / ShareSansar JPGs) have no text layer; their rows come from
transcriptions in transcribed/<month>/<SYMBOL>.csv when present (see README notes).

Usage:
    python extract_holdings.py                    # newest month folder, all funds
    python extract_holdings.py --month 2083-07_Kartik --only H8020,PSF
    python extract_holdings.py --dump-names       # list Nepali names missing from company_names.csv
"""

import argparse
import collections
import csv
import re
import sys
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from preeti import nep_digits_to_ascii, to_unicode

ROOT = Path(__file__).resolve().parent
REPORTS = ROOT / "reports"
OUT = ROOT / "holdings"
NAMES_CSV = ROOT / "company_names.csv"
TRANSCRIBED = ROOT / "transcribed"

FUNDS = {  # symbol -> (fund name, manager)
    "H8020": ("Himalayan 80-20", "Himalayan Capital"),
    "PSF": ("Prabhu Select Fund", "Prabhu Capital"),
    "PRSF": ("Prabhu Smart Fund", "Prabhu Capital"),
    "SLCF": ("Sanima Large Cap Fund", "Sanima Capital"),
    "SAGF": ("Sanima Growth Fund", "Sanima Capital"),
    "SAEF2": ("Sanima Equity Fund II", "Sanima Capital"),
    "GBIMESY2": ("Global IME Samunnat Yojana II", "Global IME Capital"),
    "GIBF1": ("Global IME Balance Fund I", "Global IME Capital"),
    "SEF": ("Siddhartha Equity Fund", "Siddhartha Capital"),
    "SEF2": ("Siddhartha Equity Fund 2", "Siddhartha Capital"),
    "SIGS2": ("Siddhartha Investment Growth Scheme 2", "Siddhartha Capital"),
    "SIGS3": ("Siddhartha Investment Growth Scheme 3", "Siddhartha Capital"),
    "LVF2": ("Laxmi Value Fund II", "LS Capital"),
    "SFEF": ("Sunrise Focused Equity Fund", "LS Capital"),
    "SBCF": ("Sunrise Bluechip Fund", "LS Capital"),
    "SFMF": ("Sunrise First Mutual Fund", "LS Capital"),
    "LUK": ("Laxmi Unnati Kosh", "LS Capital"),
    "LSH12": ("LS Horizon 12", "LS Capital"),
    "MBLEF": ("MBL Equity Fund", "Machhapuchchhre Capital"),
    "NICGF2": ("NIC Asia Growth Fund 2", "NIC Asia Capital"),
    "NICBF": ("NIC Asia Balanced Fund", "NIC Asia Capital"),
    "NICEF": ("NIC Asia Equity Opportunity Fund", "NIC Asia Capital"),
    "NICFC": ("NIC Asia Flexi Cap Fund", "NIC Asia Capital"),
    "NICSF": ("NIC Asia Select 30", "NIC Asia Capital"),
    "NIBSF2": ("NIBL Samriddhi Fund 2", "NIMB Ace Capital"),
    "NIBLSTF": ("NIBL Stable Fund", "NIMB Ace Capital"),
    "NIBLGF": ("NIBL Growth Fund", "NIMB Ace Capital"),
    "MMF1": ("Mega Mutual Fund 1", "NIMB Ace Capital"),
    "NMBHF2": ("NMB Hybrid Fund L-II", "NMB Capital"),
    "NSIF2": ("NMB Sulav Investment Fund II", "NMB Capital"),
    "NBF2": ("Nabil Balanced Fund 2", "Nabil Investment Banking"),
    "NBF3": ("Nabil Balanced Fund 3", "Nabil Investment Banking"),
    "KEF": ("Kumari Equity Fund", "Kumari Capital"),
    "KDBY": ("Kumari Dhanabriddhi Yojana", "Kumari Capital"),
    "KSY": ("Kumari Sabal Yojana", "Kumari Capital"),
    "HLICF": ("HLI Large Cap Fund", "Himalayan Investment Banker"),
    "RSY": ("Reliable Samriddhi Yojana", "Reliable Capital"),
    "RSY2": ("Reliable Samriddhi Yojana 2", "Reliable Capital"),
    "NSY": ("Nepal Life Samriddhi Lagani Yojana", "Nepal Life Capital"),
    "C30MF": ("Citizens Super 30 Mutual Fund", "Citizens Capital"),
    "CSY": ("Citizens Santulit Yojana", "Citizens Capital"),
    "RMF1": ("RBB Mutual Fund 1", "RBB Merchant Banking"),
    "RMF2": ("RBB Mutual Fund 2", "RBB Merchant Banking"),
    "RBBF40": ("RBB Focus 40", "RBB Merchant Banking"),
    "GSY": ("Garima Samriddhi Yojana", "Garima Capital"),
    "MNMF1": ("Muktinath Mutual Fund 1", "Muktinath Capital"),
    "MNMF2": ("Muktinath Mutual Fund 2", "Muktinath Capital"),
}

SECTORS = [  # (keyword in Nepali heading, English sector) -- first match wins
    ("वाणिज्य", "Commercial Banks"), ("बाणिज्य", "Commercial Banks"), ("वाि0ाज्य", "Commercial Banks"), ("विकास बैंक", "Development Banks"),
    ("लघुवित्त", "Microfinance"), ("लघु वित्त", "Microfinance"), ("फाइनान्स", "Finance"),
    ("वित्त कम्पनी", "Finance"), ("पुनर्बीमा", "Reinsurance"), ("पुनर्बिमा", "Reinsurance"),
    ("निर्जीवन", "Non-Life Insurance"), ("निर्जिवन", "Non-Life Insurance"),
    ("जीवन", "Life Insurance"), ("जिवन", "Life Insurance"), ("जलविद्युत", "Hydropower"),
    ("जल विद्युत", "Hydropower"), ("हाइड्रो", "Hydropower"), ("हाइ8्रो", "Hydropower"), ("उत्पादन", "Manufacturing & Processing"),
    ("होटल", "Hotels & Tourism"), ("होटेल", "Hotels & Tourism"), ("व्यापार", "Trading"),
    ("ट्रेडिङ", "Trading"), ("ट्रेडिंग", "Trading"),
    ("सामूहिक", "Mutual Funds"), ("सामुहिक", "Mutual Funds"), ("म्युचुअल", "Mutual Funds"),
    ("ऋणपत्र", "Debentures"), ("डिबेन्चर", "Debentures"), ("बण्ड", "Debentures"),
    ("लगानी", "Investment"), ("अन्य", "Others"), ("बीमा", "Insurance"), ("बिमा", "Insurance"),
]

LATIN_FONTS = ("calibri", "roboto", "arial", "times", "minion", "garamond", "antonio", "hebrew",
               "wingdings", "symbol", "helvetica")
NUM_RE = re.compile(r"^\(?-?\d[\d,]*(?:\.\d+)?\)?$")
SERIAL_RE = re.compile(r"^\d{1,3}\.?$")
HEADING_RE = re.compile(r"^\(([क-ह]{1,2})\)$|^[क-ह]{1,2}[.)]$")
TOTAL_WORDS = ("जम्मा", "कुल", "कूल", "जमा")


# ---------------------------------------------------------------------------
# PDF -> tokens
# ---------------------------------------------------------------------------
def font_kinds(words):
    by = collections.defaultdict(list)
    for w in words:
        by[w["font"]].append(w["raw"])
    kinds = {}
    for f, texts in by.items():
        if any(k in f.lower() for k in LATIN_FONTS):
            kinds[f] = "latin"
        elif sum(bool(re.match(r"^[\d,.=]+$", t)) for t in texts) >= 0.8 * len(texts):
            kinds[f] = "num"
        else:
            kinds[f] = "preeti"
    return kinds


def raw_words(page):
    """Words split on the PDF's own spaces (PyMuPDF spans), with font and bbox."""
    words, seen = [], set()
    for b in page.get_text("rawdict")["blocks"]:
        for line in b.get("lines", []):
            for span in line["spans"]:
                chars = span["chars"]
                text = "".join(c["c"] for c in chars)
                key = (text, round(span["bbox"][0] / 2), round(span["bbox"][1] / 2))
                if not text.strip() or key in seen:      # fake-bold text is drawn twice
                    continue
                seen.add(key)
                font = span["font"].split("+")[-1]
                cur = []
                for c in chars + [None]:
                    if c is None or c["c"].isspace():
                        if cur:
                            words.append(dict(raw="".join(x["c"] for x in cur), font=font,
                                              x0=cur[0]["bbox"][0], x1=cur[-1]["bbox"][2],
                                              top=min(x["bbox"][1] for x in cur),
                                              bottom=max(x["bbox"][3] for x in cur), size=span["size"]))
                        cur = []
                    else:
                        cur.append(c)
    return words


def tokens_from_pdf(path):
    import fitz
    toks = []
    with fitz.open(path) as doc:
        for pno, page in enumerate(doc):
            words = raw_words(page)
            kinds = font_kinds(words)
            has_preeti = "preeti" in kinds.values()
            prev = None
            for w in words:
                raw = w["raw"]
                number = bool(re.match(r"^[\d,.=]+$", raw) and re.search(r"\d", raw))
                if number:
                    text = raw.replace("=", ".")          # a number, whatever the font
                elif kinds[w["font"]] == "preeti" or kinds[w["font"]] == "num" and has_preeti \
                        and re.search(r"[A-Za-z]", raw):
                    # (a Preeti "NUM" font also draws the odd letter: "g" = न)
                    text = nep_digits_to_ascii(to_unicode(raw))
                else:
                    text = raw
                if not text.strip():
                    continue
                if prev is not None and not number and not prev["_number"] \
                        and abs(w["top"] - prev["top"]) < 1.5 and 0 <= w["x0"] - prev["_x1"] < 0.8:
                    prev["text"] += text                  # one word drawn in two fonts: "न" + "ेपाल"
                    prev["x1"], prev["_x1"] = w["x1"] + pno * 10000, w["x1"]
                    continue
                prev = dict(text=text, x0=w["x0"] + pno * 10000, x1=w["x1"] + pno * 10000,
                            top=w["top"], bottom=w["bottom"], size=w["size"],
                            cy=(w["top"] + w["bottom"]) / 2, _number=number, _x1=w["x1"])
                toks.append(prev)
    for t in toks:
        del t["_number"], t["_x1"]
    return toks


def to_number(text):
    t = text.strip("()").replace(",", "")
    try:
        return float(t)
    except ValueError:
        return None


def is_num(tok):
    return bool(NUM_RE.match(tok["text"])) and to_number(tok["text"]) is not None


# ---------------------------------------------------------------------------
# Layout: column blocks and lines
# ---------------------------------------------------------------------------
def group_lines(toks, tol=2.6):
    lines = []
    for t in sorted(toks, key=lambda t: t["cy"]):
        if lines and abs(t["cy"] - lines[-1]["cy"]) <= tol:
            lines[-1]["toks"].append(t)
            n = len(lines[-1]["toks"])
            lines[-1]["cy"] += (t["cy"] - lines[-1]["cy"]) / n
        else:
            lines.append(dict(cy=t["cy"], toks=[t]))
    for ln in lines:
        ln["toks"].sort(key=lambda t: t["x0"])
    return lines


def column_lefts(toks):
    """x positions where table columns start: serial numbers / sector headings."""
    lines = group_lines(toks)
    xs = []
    for ln in lines:
        ts = ln["toks"]
        for i, t in enumerate(ts[:-1]):
            nxt = ts[i + 1]
            if SERIAL_RE.match(t["text"]) and not is_num(nxt) \
                    and nxt["x0"] - t["x1"] < 25 and (i == 0 or not SERIAL_RE.match(ts[i - 1]["text"])):
                xs.append(t["x0"])
    xs.sort()
    clusters = []
    for x in xs:
        if clusters and x - clusters[-1][-1] < 15:
            clusters[-1].append(x)
        else:
            clusters.append([x])
    lefts = []
    for c in clusters:
        if len(c) < 4:
            continue
        if lefts and min(c) - lefts[-1] < 80:   # same column, e.g. "(क)" a little left of "१"
            continue
        lefts.append(sorted(c)[len(c) // 2])   # median: robust to stray tokens
    return lefts


def split_blocks(toks):
    lefts = column_lefts(toks)
    if not lefts:
        return [(toks, min(t["x0"] for t in toks))]
    edges = [l - 20 for l in lefts] + [float("inf")]
    edges[0] = float("-inf")
    blocks = [[] for _ in lefts]
    for t in toks:
        for i in range(len(lefts)):
            if edges[i] <= t["x0"] < edges[i + 1]:
                blocks[i].append(t)
                break
    return list(zip(blocks, lefts))


# ---------------------------------------------------------------------------
# Table parsing
# ---------------------------------------------------------------------------
def line_text(ts):
    return " ".join(t["text"] for t in ts if not is_num(t))


def classify_line(ln):
    ts = ln["toks"]
    words = [t for t in ts if not is_num(t)]
    nums = [t for t in ts if is_num(t)]
    txt = line_text(ts)
    first = ts[0]["text"]
    if any(w in txt.split() or txt.startswith(w) for w in TOTAL_WORDS) and len(words) <= 4:
        return "total"
    if "समूह" in txt and not (SERIAL_RE.match(first) and len(nums) >= 2):
        return "heading"
    if SERIAL_RE.match(first) and len(ts) > 1 and not is_num(ts[1]):
        return "row"
    if HEADING_RE.match(first) and not nums:
        return "heading"
    if words and not nums:
        return "text"
    if nums and not words:
        return "nums"
    return "mixed"


def sector_name(heading):
    h = re.sub(r"^\(?[क-ह]{1,2}[.)]\s*", "", heading).strip()
    for k, v in SECTORS:
        if k in h:
            return v
    return h


def is_heading(txt):
    return "समूह" in txt or bool(re.match(r"^\(?[क-ह]{1,2}[.)]", txt)) and len(txt.split()) <= 6


def is_total(txt):
    w = txt.split()
    return bool(w) and (w[0] in TOTAL_WORDS or txt.startswith(TOTAL_WORDS)) and len(w) <= 4


def is_grand_total(txt):
    return txt.startswith(("कुल", "कूल")) or "कुल जम्मा" in txt or "कूल जम्मा" in txt


def is_table_header(txt):
    return bool(re.search(r"क्र\.?\s?सं|सि\.?\s?नं|सि\.?\s?न", txt)) and bool(re.search(r"संख्या|सख्ं", txt))


SECTOR_HINTS = [  # used only when the report has no sector headings
    ("लघुवित्त", "Microfinance"), ("माइक्रोफाइनान्स", "Microfinance"),
    ("विकास बैंक", "Development Banks"), ("डेभलपमेन्ट बैंक", "Development Banks"),
    ("डेभलपमेण्ट बैंक", "Development Banks"), ("इन्फ्रास्ट्रक्चर बैंक", "Investment"),
    ("इन्प्रास्ट्रक्चर बैंक", "Investment"), ("बैंक", "Commercial Banks"), ("बंैक", "Commercial Banks"),
    ("फाइनान्स", "Finance"), ("पुनर्बीमा", "Reinsurance"), ("रिइन्स्योरेन्स", "Reinsurance"),
    ("लाइफ", "Life Insurance"), ("लाईफ", "Life Insurance"), ("जीवन बीमा", "Life Insurance"),
    ("इन्स्योरेन्स", "Non-Life Insurance"), ("हाइड्रो", "Hydropower"), ("हाईड्रो", "Hydropower"),
    ("पावर", "Hydropower"), ("जलविद्युत", "Hydropower"), ("इनर्जी", "Hydropower"), ("उर्जा", "Hydropower"),
    ("विद्युत", "Hydropower"), ("होटल", "Hotels & Tourism"), ("रिसोर्ट", "Hotels & Tourism"),
    ("केवलकार", "Hotels & Tourism"), ("फण्ड", "Mutual Funds"), ("योजना", "Mutual Funds"),
    ("कोष", "Investment"), ("होल्डिङ्ग", "Investment"), ("इन्भेष्टमेन्ट", "Investment"),
    ("ट्रेडिङ", "Trading"), ("सिमेन्ट", "Manufacturing & Processing"),
    ("इण्डष्ट्रिज", "Manufacturing & Processing"), ("इन्डस्ट्रिज", "Manufacturing & Processing"),
    ("उद्योग", "Manufacturing & Processing"), ("ऋणपत्र", "Debentures"), ("डिबेन्चर", "Debentures"),
]


def infer_sector(name):
    for k, v in SECTOR_HINTS:
        if k in name:
            return v
    return "Others"


EXPENSE_RE = re.compile(r"(शुल्क|खर्च|आम्दानी|आय)\s*$")   # income-statement lines, not holdings


def unlabeled_sector_start(lines, left, limit):
    for k in range(min(limit, len(lines))):
        if not is_total(line_text(lines[k]["toks"])):
            continue
        tnums = [to_number(t["text"]) for t in lines[k]["toks"] if is_num(t)]
        if not tnums:
            continue
        total, vals, j = tnums[-1], [], k - 1
        while j >= 0:
            ts = lines[j]["toks"]
            ntoks = [t for t in ts[1:] if is_num(t)]
            nums = [to_number(t["text"]) for t in ntoks]
            # holdings rows: whole-number units, then value (NAV-statement rows have two amounts)
            negative = any(t["text"].startswith("(") for t in ntoks)    # "(6,829,746)": a NAV line
            if SERIAL_RE.match(ts[0]["text"]) and abs(ts[0]["x0"] - left) < 14 and len(nums) >= 2 \
                    and not negative and not EXPENSE_RE.search(line_text(ts)) and "." not in ntoks[-2]["text"] and nums[-2] and 1.5 < nums[-1] / nums[-2] < 50000:
                vals.append(nums[-1])
                j -= 1
            else:
                break
        if vals and abs(sum(vals) - total) <= max(2, total * 0.0005):
            return j + 1
    return None


def number_columns(toks):
    """Right edges of the two rightmost numeric columns (units, value) among toks."""
    nums = sorted((t for t in toks if is_num(t) and ("," in t["text"] or "." in t["text"]
                                                     or to_number(t["text"]) >= 100)),
                  key=lambda t: t["x1"])
    clusters = []
    for t in nums:
        if clusters and t["x1"] - clusters[-1][-1]["x1"] < 14:
            clusters[-1].append(t)
        else:
            clusters.append([t])
    clusters = [c for c in clusters if len(c) >= 3] or clusters   # short blocks: take what's there
    if not clusters:
        return None, None
    edges = [sum(t["x1"] for t in c) / len(c) for c in clusters]
    return (edges[-2] if len(edges) >= 2 else None), edges[-1]


def align(anchors, numrows, skip=14.0):
    """Monotone alignment of anchors to number rows by vertical distance (DP)."""
    n, m = len(anchors), len(numrows)
    inf = float("inf")
    cost = [[inf] * (m + 1) for _ in range(n + 1)]
    back = [[None] * (m + 1) for _ in range(n + 1)]
    cost[0][0] = 0
    for i in range(n + 1):
        for j in range(m + 1):
            c = cost[i][j]
            if c == inf:
                continue
            if i < n and j < m:
                d = abs(anchors[i]["cy"] - numrows[j]["cy"])
                if d < 14 and c + d < cost[i + 1][j + 1]:
                    cost[i + 1][j + 1], back[i + 1][j + 1] = c + d, (i, j, True)
            if i < n and c + skip < cost[i + 1][j]:
                cost[i + 1][j], back[i + 1][j] = c + skip, (i, j, False)
            if j < m and c + skip < cost[i][j + 1]:
                cost[i][j + 1], back[i][j + 1] = c + skip, (i, j, False)
    pairs, i, j = {}, n, m
    while (i, j) != (0, 0):
        pi, pj, matched = back[i][j]
        if matched:
            pairs[pi] = pj
        i, j = pi, pj
    return pairs


def parse_tables(toks):
    """Return (rows, checks). rows: dicts with sector, name_np, units, value."""
    rows, checks = [], []
    in_table = False
    sector, sector_rows = None, []

    def close_sector(total_vals):
        got = sum(r["value"] or 0 for r in sector_rows)
        want = max(total_vals) if total_vals else None
        checks.append(dict(sector=sector or "(no heading)", rows=len(sector_rows), parsed=got, printed=want,
                           ok=None if want is None else abs(got - want) <= max(2, want * 0.0005)))

    for block, left in split_blocks(toks):
        lines = group_lines(block)
        if not lines:
            continue
        # The holdings table starts at the first sector heading (or at the top of the block
        # when the table continues from the previous column) and ends at the grand total.
        start = 0 if in_table else next((k for k, ln in enumerate(lines)
                                         if "समूह" in line_text(ln["toks"])
                                         or is_table_header(line_text(ln["toks"]))), None)
        if not in_table:
            # A sector whose heading isn't in the text layer (drawn as graphics): numbered
            # rows directly followed by a total equal to their sum.
            early = unlabeled_sector_start(lines, left, start if start is not None else len(lines))
            if early is not None:
                start = early
                in_table, sector, sector_rows = True, "", []
        if start is None:
            continue
        if not in_table and is_table_header(line_text(lines[start]["toks"])):
            in_table, sector, sector_rows = True, "", []
        region = [t for ln in lines[start:] for t in ln["toks"]]
        units_x, value_x = number_columns(region)
        if value_x is None:
            continue

        def col(t):
            if not is_num(t):
                return None
            if abs(t["x1"] - value_x) < 14:
                return "value"
            if units_x is not None and abs(t["x1"] - units_x) < 14:
                return "units"
            return None

        numtoks = [t for t in region if col(t)]
        # ". 40" split off a value's decimals lands right of the units column: not text
        texttoks = [t for t in region if not col(t) and not (
            re.fullmatch(r"[.\d]+", t["text"]) and t["x0"] > (units_x or value_x) - 10)]
        numrows = group_lines(numtoks)
        tlines = group_lines(texttoks)

        anchors = []   # rows and totals, in reading order
        orphan = None  # the last text line nothing took: a name the serial sits below the middle of
        for ln in tlines:
            ts = ln["toks"]
            while ts and (re.fullmatch(r"[-–—।|:]+", ts[0]["text"]) or
                          ts[0]["x0"] < left - 10 and not HEADING_RE.match(ts[0]["text"]) or
                          # a bit of the neighbouring column's text, wholly left of the serials
                          ts[0]["x1"] <= left + 1 and len(ts) > 1 and not SERIAL_RE.match(ts[0]["text"])
                          and not HEADING_RE.match(ts[0]["text"]) and not is_num(ts[0])):
                ts = ts[1:]                         # strays from the neighbouring column
            if not ts:
                continue
            txt = " ".join(t["text"] for t in ts)
            first = ts[0]
            roman = bool(re.fullmatch(r"[IVX]{1,4}\.?", first["text"])) and "समूह" not in txt
            if (SERIAL_RE.match(first["text"]) or roman) and abs(first["x0"] - left) < 14 and len(ts) > 1:
                anchors.append(dict(kind="row", cy=ln["cy"], last_cy=ln["cy"],
                                    name=[" ".join(t["text"] for t in ts[1:])]))
            elif SERIAL_RE.match(first["text"]) and abs(first["x0"] - left) < 14 and len(ts) == 1 \
                    and orphan and 0 < ln["cy"] - orphan[0] < 12:
                # a lone serial, vertically centred on a name wrapped above and below it
                anchors.append(dict(kind="row", cy=ln["cy"], last_cy=ln["cy"], name=[orphan[1]]))
                orphan = None
            elif is_total(txt):
                anchors.append(dict(kind="total", cy=ln["cy"], txt=txt))
            elif is_heading(txt) and "समूह" in txt and not txt.startswith("-"):
                anchors.append(dict(kind="heading", cy=ln["cy"], txt=txt))
            elif HEADING_RE.match(first["text"]) and abs(first["x0"] - left) < 14 and len(ts) <= 6 \
                    and not re.search(r"लिमिटेड|लि\.|[,।]", txt):
                # "झ. होटल एण्ड टुरिजम": a heading without "समूह" (only counts inside a table)
                anchors.append(dict(kind="heading", cy=ln["cy"], txt=txt, soft=True))
            elif anchors and anchors[-1]["kind"] == "row" and re.match(r"-?\s*संस्थापक", txt)                     and ln["cy"] - anchors[-1]["last_cy"] < 13:
                anchors[-1]["name"].append(txt)       # "-संस्थापक समूह" = promoter shares, part of the name
                anchors[-1]["last_cy"] = ln["cy"]
            elif anchors and anchors[-1]["kind"] == "row" and not re.search(
                    r"क्र\.?सं|सि\.?नं|विवरण|संख्या|मूल्य|मुल्य|जम्मा|कुल|कूल|समूह|समुह|लगानी विवरण", txt)                     and ln["cy"] - anchors[-1]["last_cy"] < 13:
                anchors[-1]["name"].append(txt)       # name wrapped onto the next line
                anchors[-1]["last_cy"] = ln["cy"]
            else:
                orphan = (ln["cy"], txt)
        slots = [a for a in anchors if a["kind"] in ("row", "total")]
        pairs = align(slots, numrows)
        for k, a in enumerate(slots):
            nr = numrows[pairs[k]]["toks"] if k in pairs else []
            a["units"] = next((to_number(t["text"]) for t in nr if col(t) == "units"), None)
            a["value"] = next((to_number(t["text"]) for t in nr if col(t) == "value"), None)
            a["negative"] = any(t["text"].startswith("(") for t in nr)

        for a in anchors:
            if a["kind"] == "heading":
                if a.get("soft") and not in_table:
                    continue
                if in_table and sector is not None and sector_rows:
                    close_sector([])
                in_table = True
                sector, sector_rows = sector_name(a["txt"]), []
            elif a["kind"] == "row" and in_table and not a.get("negative"):   # holdings are never negative
                nm = re.sub(r"^\d+\s+", "", " ".join(a["name"]).strip())  # 2nd digit of a split serial
                if a["units"] is None and ("।" in nm or len(nm.split()) > 10 or a["value"] is None
                                         or re.search(r"गतेसम्म|परल|मूल्य|मुल्य|[(:]", nm)):
                    continue                    # a numbered footnote, not a holding
                nm = clean_name(nm)
                if EXPENSE_RE.search(nm):
                    continue                    # "योजना व्यवस्थापक शुल्क": a fee line of the income statement
                r = dict(sector=sector or infer_sector(nm), inferred=not sector, name_np=nm,
                         units=a["units"], value=a["value"])
                rows.append(r)
                sector_rows.append(r)
            elif a["kind"] == "total" and in_table:
                # Sector total or grand total? Templates word them differently ("जम्मा",
                # "कुल", "कूल जम्मा"), so decide by value: the grand total equals all rows.
                v = a["value"]
                vals = [x for x in (a["units"], v) if x is not None]
                close = lambda a_, b_: a_ is not None and abs(a_ - b_) <= max(2, b_ * 0.0005)
                sec_sum = sum(r["value"] or 0 for r in sector_rows)
                all_sum = sum(r["value"] or 0 for r in rows)
                if sector is not None and (close(v, sec_sum) or not close(v, all_sum)):
                    close_sector(vals)
                    sector, sector_rows = None, []
                    if not (close(v, all_sum) and is_grand_total(a["txt"])):
                        continue
                elif sector is not None:
                    close_sector([])
                    sector, sector_rows = None, []
                if rows and v and (close(v, all_sum) or is_grand_total(a["txt"])):
                    checks.append(dict(sector="GRAND TOTAL", rows=len(rows), parsed=all_sum,
                                       printed=v, ok=close(v, all_sum)))
                    in_table = False
    if in_table and sector is not None and sector_rows:
        close_sector([])
    # Templates without a total line for a sector (or the table): accept the parsed sum if
    # that exact figure is printed somewhere in the report (e.g. the NAV statement).
    printed = [to_number(t["text"]) for t in toks if is_num(t) and "," in t["text"]]
    def printed_match(v):
        return next((p for p in printed if v and abs(p - v) <= max(2, v * 0.0002)), None)
    for c in checks:
        if c["printed"] is None and c["parsed"] and printed_match(c["parsed"]):
            c["printed"], c["ok"] = printed_match(c["parsed"]), True
    if rows and not any(c["sector"] == "GRAND TOTAL" for c in checks):
        got = sum(r["value"] or 0 for r in rows)
        p = printed_match(got)
        checks.append(dict(sector="GRAND TOTAL", rows=len(rows), parsed=got, printed=p, ok=p is not None))
    return rows, checks


MARKER_TOK_RE = re.compile(r"^\(?([क-ञ]|\d{1,2})[.)]?$")


def parse_marker_layout(toks):
    """Citizens-style table (from Bhadra 2083): a 'क्र.सं. ... संख्या' header, then sector
    headings '<letter> <sector> <units> <value>' that carry the sector total, unnumbered
    company rows '<name> <units> <value>', a 'कुल' grand total. It may wrap into a
    second column. Returns (rows, checks) like parse_tables."""
    lines_all = group_lines(toks)
    hdr = None
    for ln in lines_all:
        ts = ln["toks"]
        if is_table_header(line_text(ts)):
            k = next((t for t in ts if re.match(r"क्र|सि", t["text"])), None)
            if k:
                hdr = (k["x0"], ln["cy"])
                break
    if hdr is None:
        return [], []

    def nums_words(ts):
        return [t for t in ts if is_num(t)], [t for t in ts if not is_num(t)]

    # marker columns: x of single-letter markers that open a line of words + two numbers
    xs = [hdr[0]]
    for ln in lines_all:
        ts = ln["toks"]
        for i, t in enumerate(ts[:-2]):
            starts = i == 0 or ts[i - 1]["x1"] < t["x0"] - 40     # first thing in its column
            if starts and MARKER_TOK_RE.match(t["text"]) and not is_num(ts[i + 1]):
                nums, words = nums_words(ts[i + 1:])
                if len(nums) >= 2 and words:
                    xs.append(t["x0"])
    xs.sort()
    cols = []
    for x in xs:
        if cols and x - cols[-1][-1] < 12:
            cols[-1].append(x)
        else:
            cols.append([x])
    cols = [min(c) for c in cols if len(c) >= 2 or hdr[0] in c]
    cols = [c for c in cols if c >= hdr[0] - 12 or c // 10000 != hdr[0] // 10000]  # left of the header: not table
    rows, checks = [], []
    sector, sec_rows, sec_total, started, done = None, [], None, False, False

    def close():
        if sector is None:
            return
        got = sum(r["value"] or 0 for r in sec_rows)
        checks.append(dict(sector=sector, rows=len(sec_rows), parsed=got, printed=sec_total,
                           ok=None if sec_total is None else abs(got - sec_total) <= max(2, sec_total * 0.0005)))

    for ci, cx in enumerate(cols):
        right = cols[ci + 1] - 8 if ci + 1 < len(cols) else float("inf")
        region = [t for t in toks if cx - 8 <= t["x0"] < right]
        for ln in group_lines(region):
            ts = ln["toks"]
            if done:
                break
            if not started:
                if (cx, ln["cy"]) == hdr or (abs(cx - hdr[0]) < 12 and abs(ln["cy"] - hdr[1]) < 3):
                    started = True
                continue
            txt = line_text(ts)
            if txt.startswith(("नोट", "द्रष्टव्य")):
                done = True
                break
            nums, words = nums_words(ts)
            if is_total(txt) and nums:
                v = to_number(nums[-1]["text"])
                close()
                sector, sec_rows, sec_total = None, [], None
                all_sum = sum(r["value"] or 0 for r in rows)
                checks.append(dict(sector="GRAND TOTAL", rows=len(rows), parsed=all_sum, printed=v,
                                   ok=abs(all_sum - v) <= max(2, v * 0.0005)))
                done = True
                break
            if len(nums) < 2 or not words:
                continue
            units, value = to_number(nums[-2]["text"]), to_number(nums[-1]["text"])
            if MARKER_TOK_RE.match(ts[0]["text"]) and len(ts) > 3:
                close()
                head = " ".join(t["text"] for t in ts[1:] if not is_num(t))
                sector, sec_rows, sec_total = sector_name(head), [], value
                continue
            nm = clean_name(" ".join(t["text"] for t in words))
            if EXPENSE_RE.search(nm):
                continue
            r = dict(sector=sector or infer_sector(nm), inferred=not sector, name_np=nm,
                     units=units, value=value)
            rows.append(r)
            sec_rows.append(r)
        if done:
            break
    if not done:
        close()
    return rows, checks


def better(a, b):
    """a (the usual parse) unless only b's rows add up to a printed grand total."""
    def gt_ok(p):
        return bool(p[0]) and any(c["sector"] == "GRAND TOTAL" and c["ok"] for c in p[1])
    return b if gt_ok(b) and not gt_ok(a) else a


# ---------------------------------------------------------------------------
# Names
# ---------------------------------------------------------------------------
def clean_name(s):
    s = re.sub("[\U000E0100-\U000E01EF\uFE00-\uFE0F\u200B\uFEFF]", "", s)     # invisible selectors
    s = re.split(r"\s(?:योजना व्यवस्थापक|योजना ग्लोबल|कोष प्र[वब]र्द्धक|पोष्ट बक्स|फोन|E-mail)", s)[0]  # letterhead
    s = " ".join(w for w in s.split() if not re.search(r"[A-Za-z_]", w))     # unconverted junk
    s = re.split(r"\s(?:\(?[क-ह]\)?\.?\s)?\S*समु?ूह", s)[0]                     # a glued-on heading
    s = re.sub(r"\s+\.\d+$", "", s)                                              # "... लिमिटेड .00"
    return re.sub(r"\s+", " ", s).strip(" -–,")


def norm_np(s):
    s = re.sub(r"\s+", " ", s).strip(" -–,")
    s = s.replace("लिमिटेड.", "लिमिटेड").replace("लि.", "लिमिटेड")
    return s


_SKEL_DROP = re.compile(r"[़ा-्ँ-ःॢॣ\s.,()\-–'\"/]")
_SKEL_MAP = str.maketrans({"व": "ब", "श": "स", "ष": "स", "ण": "न", "ङ": "न", "ञ": "न", "ई": "इ",
                           "ऊ": "उ", "ऐ": "ए", "औ": "ओ", "ढ": "ड", "ध": "द", "भ": "ब", "थ": "त",
                           "घ": "ग", "फ": "प", "छ": "च", "झ": "ज", "ख": "क", "ठ": "ट"})
_FILLER = ("लिमिटेड", "लिमिटड", "लिमिटडे", "लि", "कम्पनी", "कम्पनि", "वित्तीय", "वित्तिय", "संस्था",
           "सस्ं था", "प्रा", "लिमिटेड।")


def skeleton(name):
    """Spelling-tolerant key for a Nepali company name."""
    promoter = bool(re.search(r"संस्थापक|सस्ंथापक|संथापक|प्रमोटर|प्रवर्द्धक|प्रबर्द्धक", name))
    words = [w for w in re.split(r"[\s()]+", name) if w and w.strip(".-") not in _FILLER
             and not re.search(r"संस्थापक|सस्ंथापक|संथापक|प्रमोटर|प्रवर्द्धक|प्रबर्द्धक|सेयर|शेयर", w)]
    key = _SKEL_DROP.sub("", "".join(words)).translate(_SKEL_MAP)
    key = nep_digits_to_ascii(key)
    # र moves around in garbled text (reph / ra-phala order), so keep only how many there are:
    # that still tells "नेपाल इन्स्योरेन्स" from "नेपाल रिइन्स्योरेन्स".
    return key.replace("र", "") + f"#r{key.count('र')}" + ("#P" if promoter else "")


GROUND_TRUTH = ROOT / "ground_truths" / "nepse_companies.json"
GT_SECTOR = {"Non Life Insurance": "Non-Life Insurance", "Hydro Power": "Hydropower",
             "Manufacturing And Processing": "Manufacturing & Processing",
             "Hotels And Tourism": "Hotels & Tourism", "Mutual Fund": "Mutual Funds"}


class Names(dict):
    """skeleton -> (english, symbol, sector); .alts keeps every spelling of a skeleton that
    two companies share ("महिला" and "महुली" both reduce to महल...)."""
    alts = {}

    def best(self, sk, name_np):
        alts = self.alts.get(sk)
        if not alts:
            return self.get(sk)
        from rapidfuzz import fuzz
        t = clean_name(name_np)
        return max(alts, key=lambda a: fuzz.ratio(t, a[0]))[1]


def load_names():
    """skeleton -> (english, symbol, sector). Ground truth first, then company_names.csv."""
    import json
    m, every = Names(), {}
    if GROUND_TRUTH.exists():
        for c in json.loads(GROUND_TRUTH.read_text("utf-8"))["companies"]:
            v = (c["name_en"], c["symbol"], GT_SECTOR.get(c["sector_en"], c["sector_en"]))
            m.setdefault(skeleton(c["name_np"]), v)
            every.setdefault(skeleton(c["name_np"]), []).append((clean_name(c["name_np"]), v))
    if NAMES_CSV.exists():
        with NAMES_CSV.open(encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                v = (r["english"], r.get("symbol", ""), "")
                m.setdefault(skeleton(r["nepali"]), v)
                every.setdefault(skeleton(r["nepali"]), []).append((clean_name(r["nepali"]), v))
    m.alts = {k: a for k, a in every.items() if len({v[1] for _, v in a if v[1]}) > 1}
    return m


def lookup(names, name_np):
    sk = skeleton(name_np)
    return names.best(sk, name_np) if isinstance(names, Names) else names.get(sk)


PROMOTER_RE = re.compile(r"संस्थापक|सस्ंथापक|संथापक|प्रमोटर|प्रवर्द्धक|प्रबर्द्धक")


def lookup_row(names, r):
    """lookup() for a parsed row: under a promoter heading the shares are promoter shares
    even when the name itself doesn't say so."""
    if (PROMOTER_RE.search(r.get("sector") or "") or r.get("sector") == "Promoter Shares") \
            and not PROMOTER_RE.search(r["name_np"]):
        hit = lookup(names, r["name_np"] + " संस्थापक")
        if hit:
            return hit
    return lookup(names, r["name_np"])


_TR = {**dict(zip("अआइईउऊऋएऐओऔ", ["a", "aa", "i", "ee", "u", "oo", "ri", "e", "ai", "o", "au"])),
       **dict(zip("कखगघङचछजझञटठडढणतथदधनपफबभमयरलवशषसह",
                  "k kh g gh ng ch chh j jh ny t th d dh n t th d dh n p ph b bh m y r l w sh sh s h".split()))}
_MATRA_TR = dict(zip("ािीुूृेैोौ", ["a", "i", "ee", "u", "oo", "ri", "e", "ai", "o", "au"]))


def transliterate(s):
    out, i = [], 0
    while i < len(s):
        ch = s[i]
        if ch in _TR and ch not in "अआइईउऊऋएऐओऔ":
            nxt = s[i + 1] if i + 1 < len(s) else ""
            out.append(_TR[ch])
            if nxt == "्":
                i += 1
            elif nxt in _MATRA_TR:
                out.append(_MATRA_TR[nxt])
                i += 1
            elif nxt not in "ंँः" and not (nxt == " " or nxt == ""):
                out.append("a")
        elif ch in _TR:
            out.append(_TR[ch])
        elif ch in "ंँ":
            out.append("n")
        elif ch in "ः":
            out.append("")
        else:
            out.append(ch)
        i += 1
    return " ".join(w.capitalize() for w in "".join(out).split())


# ---------------------------------------------------------------------------
# Excel
# ---------------------------------------------------------------------------
def verdict(checks):
    if not checks:
        return "NOT VERIFIED (transcribed, no totals given)"
    bad = [c for c in checks if c["ok"] is False]
    grand = next((c for c in checks if c["sector"] == "GRAND TOTAL"), None)
    sec = [c for c in checks if c["sector"] != "GRAND TOTAL" and c["ok"] is not None]
    if bad:
        return f"MISMATCH in {', '.join(c['sector'] for c in bad)} - see Checks sheet"
    if grand and grand["ok"]:
        return f"OK - grand total and {len(sec)} sector totals match"
    return f"PARTIAL - {len(sec)} sector totals match, grand total not found"


def safe_filename(s):
    return re.sub(r'[\\/:*?"<>|]', "-", s).strip()


def write_excel(sym, month_label, rows, checks, source, names):
    fund, manager = FUNDS[sym]
    OUT.mkdir(exist_ok=True)
    path = OUT / f"{safe_filename(fund)}_holdings.xlsx"
    wb = load_workbook(path) if path.exists() else Workbook()
    if "Sheet" in wb.sheetnames and len(wb.sheetnames) == 1 and wb["Sheet"].max_row == 1:
        del wb["Sheet"]
    if month_label in wb.sheetnames:
        del wb[month_label]
    ws = wb.create_sheet(month_label, 0)

    total = sum(r["value"] or 0 for r in rows) or 1
    ws.append([f"{fund} ({sym})", "", f"Manager: {manager}", "", f"Month: {month_label}"])
    ws.append([f"Source: {source}"])
    ws.append([f"Check against printed totals: {verdict(checks)}"])
    ws.append([])
    header = ["S.N.", "Sector", "Company", "Symbol", "Company (Nepali)", "Units", "Market Value (Rs)", "Weight %"]
    flagged = any("check" in r for r in rows)          # OCR rows carry a per-row check
    if flagged:
        header.append("Row check (OCR)")
    ws.append(header)
    hdr_row = ws.max_row
    for c in ws[hdr_row]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="305496")
        c.alignment = Alignment(horizontal="center")
    ws["A1"].font = Font(bold=True, size=13)
    for n, r in enumerate(rows, 1):
        own = (r.get("english", ""), r.get("symbol", ""), r.get("gt_sector", ""))
        eng, symb, gsec = own if r.get("symbol") else (lookup_row(names, r) or own)  # OCR rows: keep their match
        sec = gsec if (r.get("inferred") and gsec) else r["sector"]
        ws.append([n, sec, eng or transliterate(r["name_np"]), symb, r["name_np"],
                   r["units"], r["value"], round((r["value"] or 0) / total * 100, 2)]
                  + ([r.get("check", "")] if flagged else []))
        if flagged and r.get("check", "").startswith("CHECK"):
            ws.cell(ws.max_row, 9).fill = PatternFill("solid", fgColor="F8D7DA")
        elif flagged and r.get("check", "").startswith(("corrected", "added")):
            ws.cell(ws.max_row, 9).fill = PatternFill("solid", fgColor="FFF3CD")   # fixed from the API
    ws.append(["", "", "Total", "", "", None, round(sum(r["value"] or 0 for r in rows), 2), 100.0])
    for c in ws[ws.max_row]:
        c.font = Font(bold=True)
    for row in ws.iter_rows(min_row=hdr_row + 1):
        row[5].number_format = "#,##0"
        row[6].number_format = "#,##0.00"
        row[7].number_format = "0.00"
    for col, width in zip("ABCDEFGHI", (6, 26, 48, 10, 44, 13, 18, 10, 44)):
        ws.column_dimensions[col].width = width
    ws.freeze_panes = ws.cell(row=hdr_row + 1, column=1)

    cname = f"Checks {month_label}"[:31]
    if cname in wb.sheetnames:
        del wb[cname]
    cs = wb.create_sheet(cname)
    cs.append(["Sector", "Rows", "Parsed total", "Printed total", "Match"])
    for c in checks:
        cs.append([c["sector"], c["rows"], c["parsed"], c["printed"],
                   {True: "yes", False: "NO", None: "n/a (no printed total)"}[c["ok"]]])
    for col, width in zip("ABCDE", (28, 6, 18, 18, 7)):
        cs.column_dimensions[col].width = width
    wb.save(path)
    return path


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def load_transcribed(month_dir, sym):
    p = TRANSCRIBED / month_dir / f"{sym}.csv"
    if not p.exists():
        return None
    rows = []
    with p.open(encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            rows.append(dict(sector=r["sector"], name_np=r.get("name_np", ""), english=r.get("company", ""),
                             units=to_number(r["units"]) if r.get("units") else None,
                             value=to_number(r["value"]) if r.get("value") else None))
    return rows


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--month", help="month folder under reports/, e.g. 2083-07_Kartik (default newest)")
    ap.add_argument("--only", help="comma-separated symbols")
    ap.add_argument("--dump-names", action="store_true", help="print names missing from company_names.csv")
    args = ap.parse_args()

    months = sorted(p.name for p in REPORTS.iterdir() if p.is_dir() and re.match(r"\d{4}-\d{2}_", p.name))
    month_dir = args.month or months[-1]
    mdir = REPORTS / month_dir
    label = f"{month_dir.split('_')[1]} {month_dir[:4]}"
    syms = [s.strip().upper() for s in args.only.split(",")] if args.only else list(FUNDS)
    names = load_names()
    missing = collections.Counter()
    summary = []

    for sym in syms:
        files = list(mdir.glob(f"{sym}.*"))
        if not files:
            summary.append((sym, "no report file"))
            continue
        f = files[0]
        rows, checks, source = None, [], f.name
        if f.suffix.lower() == ".pdf":
            toks = tokens_from_pdf(f)
            if len(toks) > 200:
                rows, checks = better(parse_tables(toks), parse_marker_layout(toks))
        if not rows:
            t = load_transcribed(month_dir, sym)
            if t is None:
                summary.append((sym, "image report: run ocr_holdings.py (or add transcribed/%s/%s.csv)" % (month_dir, sym)))
                continue
            rows, source = t, f"{f.name} (transcribed)"
            for r in rows:
                if r.get("english") and lookup(names, r["name_np"]) is None:
                    names[skeleton(r["name_np"])] = (r["english"], r.get("symbol", ""), "")
        for r in rows:
            if lookup_row(names, r) is None:
                missing[norm_np(r["name_np"])] += 1
        if args.dump_names:
            continue
        path = write_excel(sym, label, rows, checks, source, names)
        status = f"{len(rows)} rows, " + verdict(checks)
        summary.append((sym, status + f" -> {path.name}"))

    if args.dump_names:
        for n, c in missing.most_common():
            print(f"{c}\t{n}")
        return
    for sym, s in summary:
        print(f"{sym:<9} {s}")
    if missing:
        print(f"\n{len(missing)} company names not in company_names.csv (transliterated for now)."
              " Run with --dump-names to list them.")


if __name__ == "__main__":
    main()
