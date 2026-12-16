"""Holdings from image-only reports (JPG/PNG copies and scanned or outlined PDFs).

Pipeline per report:
  1. page images: JPG/PNG as is; PDFs at the embedded scan's own resolution, or 300 dpi
     when the text is drawn as vector outlines.
  2. text boxes: PaddleOCR detection, boxes split at table rules and wide gaps so
     neighbouring cells don't merge.
  3. recognition: PaddleOCR's Devanagari model for names; numbers re-read by the
     purpose-trained model in ocr_digits.py, which also gives alternative readings.
     Raw OCR is cached in reports/ocr/<month>/<SYM>.json.
  4. rows: boxes grouped into lines and page columns; a holding is a name that matches a
     listed company plus its units and market value.
  5. numbers: for every holding, the reading of units and value that is most likely
     and arithmetically consistent (value = units x a price in paisa; the price other
     funds report for the same stock). Then sector and grand totals are checked
     against the printed ones, and a total that is off is repaired from the
     alternatives only when exactly one change explains it.
  6. output: holdings/<Fund>_holdings.xlsx, same layout and checks as extract_holdings.py.

    python -X utf8 ocr_holdings.py                 # all image reports, newest month
    python -X utf8 ocr_holdings.py --only C30MF -v
    python -X utf8 ocr_holdings.py --reocr         # ignore the OCR cache
"""
import argparse
import collections
import io
import json
import math
import os
import re
import sys
from pathlib import Path

import cv2
import numpy as np

os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")

import extract_holdings as E

OCR_CACHE = E.REPORTS / "ocr"
DEV2ASCII = str.maketrans("०१२३४५६७८९", "0123456789")
NUMISH = re.compile(r"[\d०-९,.\s\-\]\[|़()]+")


# ----------------------------------------------------------------------------- 1. page images

def page_images(path):
    path = Path(path)
    if path.suffix.lower() in (".jpg", ".jpeg", ".png"):
        img = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
        if img is None:
            raise ValueError(f"can't read image {path.name}")
        if img.dtype != np.uint8:                                     # 16-bit scans
            img = (img / 257).astype(np.uint8)
        if img.ndim == 3 and img.shape[2] == 2:                       # grey + alpha
            img = np.dstack([img[:, :, 0]] * 3 + [img[:, :, 1]])
        if img.ndim == 3 and img.shape[2] == 4:                       # transparent PNG
            a = img[:, :, 3:4].astype(np.float32) / 255
            img = (img[:, :, :3] * a + 255 * (1 - a)).astype(np.uint8)
        if img.ndim == 2:                                             # greyscale scan
            img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
        if img.shape[1] < 1500:                                       # small copies: text ~13 px
            img = cv2.resize(img, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
        return [img]
    import fitz
    out = []
    with fitz.open(path) as doc:
        for page in doc:
            imgs = [(i[2], i[3]) for i in page.get_images(full=True)]
            big = max(imgs, key=lambda wh: wh[0] * wh[1], default=(0, 0))
            if big[0] * big[1] > 0.4 * (page.rect.width * 4) * (page.rect.height * 4):
                zoom = min(8.0, max(2.0, big[0] / page.rect.width))      # the scan's own resolution
            else:
                zoom = 300 / 72                                          # vector outlines
            pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), colorspace=fitz.csRGB)
            arr = np.frombuffer(pix.samples, np.uint8).reshape(pix.h, pix.w, 3)
            out.append(cv2.cvtColor(arr, cv2.COLOR_RGB2BGR))
    return out


# ----------------------------------------------------------------------------- 2. boxes

_models = {}


def paddle(kind):
    if kind not in _models:
        from paddleocr import TextDetection, TextRecognition
        if kind == "det":
            _models[kind] = TextDetection(model_name="PP-OCRv5_mobile_det", enable_mkldnn=False,
                                          limit_side_len=3200, limit_type="max")
        else:
            _models[kind] = TextRecognition(model_name="devanagari_PP-OCRv5_mobile_rec",
                                            enable_mkldnn=False)
    return _models[kind]


def ink(gray):
    return (gray < min(150, np.percentile(gray, 50) - 40)).astype(np.uint8)


def vertical_rules(gray):
    bw = ink(gray)
    k = cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(25, gray.shape[0] // 80)))
    return cv2.morphologyEx(bw, cv2.MORPH_OPEN, k)


def split_box(gray, rules, box):
    """Split a detected box at table rules and wide blank gaps; trim each piece to its ink."""
    x0, y0, x1, y1 = box
    h = y1 - y0
    if h < 6 or x1 - x0 < 4:
        return []
    bw = ink(gray[y0:y1, x0:x1])
    rl = rules[y0:y1, x0:x1].sum(0) >= 0.6 * h
    bw[:, rl] = 0
    col = bw.sum(0) > 0
    pieces, start, gap = [], None, 0
    for i, c in enumerate(list(col) + [False] * int(h)):
        if c:
            if start is None:
                start = i
            gap, end = 0, i
        elif start is not None:
            gap += 1
            if gap >= 0.85 * h or (i < len(rl) and rl[i]):
                pieces.append((start, end + 1))
                start, gap = None, 0
    out = []
    for a, b in pieces:
        sub = bw[:, a:b]
        rows = np.where(sub.sum(1) > 0)[0]
        if len(rows) == 0 or (b - a) * len(rows) < 12:
            continue
        out.append([int(x0 + a), int(y0 + rows[0]), int(x0 + b), int(y0 + rows[-1] + 1)])
    return out


def ocr_page(img):
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    rules = vertical_rules(gray)
    det = paddle("det").predict(img)[0]
    boxes = []
    for poly in det["dt_polys"]:
        poly = np.array(poly)
        x0, y0 = poly.min(0)
        x1, y1 = poly.max(0)
        boxes += split_box(gray, rules, [int(x0), int(y0), int(x1) + 1, int(y1) + 1])
    boxes = [b for b in boxes if b[2] - b[0] >= 0.5 * (b[3] - b[1])]        # rule fragments
    crops = [img[max(0, y0 - 2):y1 + 2, max(0, x0 - 3):x1 + 3] for x0, y0, x1, y1 in boxes]
    texts = paddle("rec").predict(input=crops) if crops else []
    return [dict(box=b, text=t["rec_text"], score=round(float(t["rec_score"]), 3))
            for b, t in zip(boxes, texts)]


def split_tall(page, img):
    """Split boxes the detector drew over two text lines (tightly set tables) at the blank
    row between them, and recognise the halves again. Returns True if anything changed."""
    hs = sorted(it["box"][3] - it["box"][1] for it in page["items"])
    if not hs:
        return False
    med = hs[len(hs) // 2]
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    keep, new = [], []
    for it in page["items"]:
        x0, y0, x1, y1 = it["box"]
        if y1 - y0 < 1.6 * med or it.get("split"):
            keep.append(it)
            continue
        prof = ink(gray[y0:y1, x0:x1]).sum(1).astype(float)
        lo, hi = int(0.3 * len(prof)), int(0.7 * len(prof))
        if hi <= lo:
            keep.append(it)
            continue
        cut = lo + int(np.argmin(prof[lo:hi]))
        if prof[cut] > 0.15 * prof.max():
            keep.append(it)                          # no clear gap: a tall glyph, not two lines
            continue
        for a, b in ((y0, y0 + cut), (y0 + cut, y1)):
            new.append(dict(box=[int(x0), int(a), int(x1), int(b)], split=True))
    if not new:
        return False
    crops = [img[max(0, b[1] - 2):b[3] + 2, max(0, b[0] - 3):b[2] + 3] for b in (n["box"] for n in new)]
    for n, t in zip(new, paddle("rec").predict(input=crops)):
        n["text"], n["score"] = t["rec_text"], round(float(t["rec_score"]), 3)
    page["items"] = keep + new
    return True


def ocr_report(path, month_dir, sym, reocr=False):
    cache = OCR_CACHE / month_dir / f"{sym}.json"
    images = page_images(path)
    if cache.exists() and not reocr:
        pages = json.loads(cache.read_text(encoding="utf-8"))
        changed = False
    else:
        pages = [dict(size=[img.shape[1], img.shape[0]], items=ocr_page(img)) for img in images]
        changed = True
    for page, img in zip(pages, images):
        if not page.get("tall_checked"):
            split_tall(page, img)
            page["tall_checked"] = True
            changed = True
    if changed:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(pages, ensure_ascii=False), encoding="utf-8")
    return pages


# ----------------------------------------------------------------------------- 3. numbers

def is_numeric(text):
    t = text.replace(" ", "")
    d = sum(ch.isdigit() for ch in t.translate(DEV2ASCII))
    return d >= 1 and d >= 0.6 * len(t)


def skew_slope(img):
    """dy/dx of the page's long horizontal table rules (0 when there are none)."""
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    h, w = g.shape
    bw = (g < 140).astype(np.uint8)
    k = cv2.getStructuringElement(cv2.MORPH_RECT, (max(40, w // 25), 1))
    lines = cv2.morphologyEx(bw, cv2.MORPH_OPEN, k)
    n, lab, st, _ = cv2.connectedComponentsWithStats(lines)
    slopes, wts = [], []
    for i in range(1, n):
        x, y, ww, hh, _ = st[i]
        if ww < w // 8 or hh > 40:
            continue
        ys, xs = np.where(lab[y:y + hh, x:x + ww] == i)
        slopes.append(np.polyfit(xs, ys, 1)[0])
        wts.append(ww)
    return float(np.average(slopes, weights=wts)) if slopes else 0.0


def row_rules(img, text_h=30):
    """Horizontal table rules as curves: [(x0, x1, poly, chain id)], following any page curl.

    Pieces must be much longer than a word, so the headline stroke along the top of
    Devanagari words isn't taken for a rule."""
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    h, w = g.shape
    bw = (g < 150).astype(np.uint8)
    klen = int(max(w // 14, 7 * text_h))
    k = cv2.getStructuringElement(cv2.MORPH_RECT, (klen, 1))
    lines = cv2.morphologyEx(bw, cv2.MORPH_OPEN, k)
    lines = cv2.dilate(lines, np.ones((3, 1), np.uint8))
    n, lab, st, _ = cv2.connectedComponentsWithStats(lines)
    out = []
    for i in range(1, n):
        x, y, ww, hh, _ = st[i]
        if ww < klen or hh > max(12, text_h // 2):
            continue
        ys, xs = np.where(lab[y:y + hh, x:x + ww] == i)
        deg = 2 if ww > w // 4 else 1
        out.append((int(x), int(x + ww), np.polyfit(xs + x, ys + y, deg)))
    # pieces of one printed rule (broken under text or at cell borders) share a chain id
    out.sort(key=lambda r: r[0])
    chain = list(range(len(out)))

    def find(i):
        while chain[i] != i:
            chain[i] = chain[chain[i]]
            i = chain[i]
        return i
    for i, (a0, a1, pa) in enumerate(out):
        for j in range(i + 1, len(out)):
            b0, b1, pb = out[j]
            if b0 > a1 + 0.06 * w:
                break
            xj = (min(a1, b1) + max(a0, b0)) / 2 if b0 < a1 else (a1 + b0) / 2
            if abs(np.polyval(pa, xj) - np.polyval(pb, xj)) < 7:
                chain[find(j)] = find(i)
    return [(x0, x1, poly, find(i)) for i, (x0, x1, poly) in enumerate(out)]


def number_crop(gray, rules, box):
    """The image the number reader sees for a box: padded, table rules whitened."""
    x0, y0, x1, y1 = box
    p = max(2, (y1 - y0) // 5)
    ya, yb, xa, xb = max(0, y0 - p), y1 + p, max(0, x0 - 3), x1 + 3
    c = gray[ya:yb, xa:xb].copy()
    c[rules[ya:yb, xa:xb] > 0] = 255                     # table rules beside the digits read as 1 or 9
    return c


def read_numbers(pages, images):
    from ocr_digits import NumberReader
    reader = NumberReader()
    for page, img in zip(pages, images):
        page["slope"] = skew_slope(img)
        hs = sorted(it["box"][3] - it["box"][1] for it in page["items"]) or [30]
        page["rules"] = row_rules(img, hs[len(hs) // 2])
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        rules = vertical_rules(gray)
        # numbers, plus short non-Devanagari boxes Paddle may have garbled ("tr40oo")
        nums = [it for it in page["items"] if is_numeric(it["text"]) or (
            len(it["text"]) <= 14 and not re.search(r"[ऀ-ॣ॰-ॿ]", it["text"]))]
        nums = merge_fragments(page, nums)
        crops = [number_crop(gray, rules, it["box"]) for it in nums]
        found = recover_missed(page, gray, rules, reader, hs[len(hs) // 2])
        read = []
        for it, c, (best, conf, alts) in zip(nums, crops, reader.read(crops)):
            if not is_numeric(it["text"]) and not (conf > 0.2 and re.search(r"\d", best)
                                                   and well_formed(normalize(best))):
                continue
            it["num"], it["conf"], it["alts"] = best, conf, alts
            read.append((it, c))
        read = join_stacked(page, gray, rules, reader, read)
        for it, c in read:
            if not well_formed(normalize(it["num"])):
                split_merged(it, c, reader, page)
        recover_names(page, img, gray, rules, hs[len(hs) // 2])


def recover_names(page, img, gray, vrules, med_h):
    """A row of numbers with no text box anywhere to its left: the detector missed the name.
    Recognise the ink just left of the numbers as text."""
    W = page["size"][0]
    def overlap(a, b):
        return min(a[3], b[3]) - max(a[1], b[1]) > 0.4 * min(a[3] - a[1], b[3] - b[1])
    items = page["items"]
    crops, boxes = [], []
    for it in items:
        if "num" not in it or value_of(normalize(it["num"])) is None:
            continue
        b = it["box"]
        if any(o is not it and overlap(o["box"], b) and o["box"][2] <= b[0] + 2
               and b[0] - o["box"][2] < 0.5 * W for o in items):
            continue                                   # something (text or a number) left of it
        y0, y1 = b[1], b[3]
        xa = max(0, int(b[0] - 0.45 * W))
        bw = ink(gray[y0:y1, xa:b[0]])
        bw[vrules[y0:y1, xa:b[0]] > 0] = 0
        col = bw.sum(0) > 0
        xs = np.nonzero(col)[0]
        if len(xs) == 0:
            continue
        clusters = [[xs[0], xs[0]]]
        for x in xs[1:]:
            if x - clusters[-1][1] > 1.2 * med_h:
                clusters.append([x, x])
            else:
                clusters[-1][1] = x
        wide = [c for c in clusters if c[1] - c[0] >= 2 * med_h]
        if not wide:
            continue
        left, right = wide[-1]                         # the name: wide ink nearest the numbers
        box = [xa + int(left), y0, xa + int(right) + 1, y1]
        boxes.append(box)
        crops.append(img[max(0, y0 - 2):y1 + 2, max(0, box[0] - 3):box[2] + 3])
    if not crops:
        return
    for box, t in zip(boxes, paddle("rec").predict(input=crops)):
        txt = t["rec_text"]
        if t["rec_score"] > 0.5 and len(re.findall(r"[क-ह]", txt)) >= 3:
            items.append(dict(box=box, text=txt, score=round(float(t["rec_score"]), 3), recovered=True))


def join_stacked(page, gray, vrules, reader, read):
    """One number cut into a top and a bottom half (same columns, touching rows): join them
    when a half reads malformed and the whole reads well-formed."""
    hs = sorted(it["box"][3] - it["box"][1] for it in page["items"]) or [30]
    med_h = hs[len(hs) // 2]
    def ok(it):
        return it["conf"] > 0.5 and well_formed(normalize(it["num"]))
    read = sorted(read, key=lambda r: r[0]["box"][1])
    gone = set()
    for k, (a, _) in enumerate(read):
        if id(a) in gone:
            continue
        for b, _ in read[k + 1:]:
            if id(b) in gone:
                continue
            A, B = a["box"], b["box"]
            xo = min(A[2], B[2]) - max(A[0], B[0])
            if not (xo > 0.7 * min(A[2] - A[0], B[2] - B[0]) and -2 <= B[1] - A[3] <= 3
                    and B[3] - A[1] <= 1.8 * med_h) or (ok(a) and ok(b)):
                continue
            x0, x1 = max(A[0], B[0]), min(A[2], B[2])
            yb = (A[3] + B[1]) // 2
            cov = ink(gray[max(0, yb - 1):yb + 2, x0:x1]).max(0).mean() if x1 > x0 else 0
            if not 0.1 < cov < 0.8:
                continue                          # blank (or a rule) between: two rows, not halves
            U = [min(A[0], B[0]), A[1], max(A[2], B[2]), B[3]]
            c = gray[U[1]:U[3], max(0, U[0] - 3):U[2] + 3].copy()
            c[vrules[U[1]:U[3], max(0, U[0] - 3):U[2] + 3] > 0] = 255
            best, conf, alts = reader.read([c])[0]
            if conf > 0.5 and well_formed(normalize(best)):
                a.update(box=U, text=best, num=best, conf=conf, alts=alts)
                gone.add(id(b))
                page["items"].remove(b)
                break
    return [(it, c) for it, c in read if id(it) not in gone]


def merge_fragments(page, nums):
    """The detector sometimes cuts one number into overlapping pieces ("५३," "०२" "२०"):
    join number boxes on the same line that overlap or nearly touch."""
    def same_line(a, b):
        return min(a[3], b[3]) - max(a[1], b[1]) > 0.5 * min(a[3] - a[1], b[3] - b[1])
    hs = sorted(it["box"][3] - it["box"][1] for it in page["items"]) or [30]
    med_h = hs[len(hs) // 2]
    nums = sorted(nums, key=lambda it: it["box"][0])
    out = []
    for it in nums:
        b = it["box"]
        h = b[3] - b[1]
        host = None
        if h >= 0.5 * med_h and it["text"].strip():
            host = next((o for o in reversed(out) if same_line(o["box"], b)
                         and o["box"][3] - o["box"][1] >= 0.5 * med_h
                         and b[0] < o["box"][2] - 2), None)       # truly overlapping pieces
        if host is None:
            out.append(it)
            continue
        hb = host["box"]
        host["box"] = [min(hb[0], b[0]), min(hb[1], b[1]), max(hb[2], b[2]), max(hb[3], b[3])]
        host["text"] = host["text"] + it["text"]
        page["items"].remove(it)
    return out


def recover_missed(page, gray, vrules, reader, med_h):
    """Numbers the text detector skipped: ink outside every box, grouped into word-sized blobs
    and read with the number model. Kept only when confident, well-formed and free of the
    Devanagari headline stroke."""
    bw = ink(gray)
    bw[vrules > 0] = 0
    hk = cv2.getStructuringElement(cv2.MORPH_RECT, (max(40, 4 * med_h), 1))
    bw[cv2.morphologyEx(bw, cv2.MORPH_OPEN, hk) > 0] = 0          # horizontal rules
    for it in page["items"]:
        x0, y0, x1, y1 = it["box"]
        bw[max(0, y0 - 3):y1 + 3, max(0, x0 - 3):x1 + 3] = 0
    k = cv2.getStructuringElement(cv2.MORPH_RECT, (max(3, int(0.45 * med_h)), 1))
    n, _, stats, _ = cv2.connectedComponentsWithStats(cv2.dilate(bw, k), connectivity=8)
    boxes = []
    for x, y, w, h, area in stats[1:]:
        if 0.55 * med_h <= h <= 1.5 * med_h and w >= 1.5 * med_h and w <= 14 * med_h:
            sub = bw[y:y + h, x:x + w]
            if sub.sum() < 0.08 * w * h:
                continue
            if (sub[: h // 2].sum(1) > 0.7 * w).any():          # a headline: Devanagari words
                continue
            boxes.append([int(x), int(y), int(x + w), int(y + h)])
    if not boxes:
        return 0
    crops = []
    for x0, y0, x1, y1 in boxes:
        p = max(2, (y1 - y0) // 5)
        c = gray[max(0, y0 - p):y1 + p, max(0, x0 - 3):x1 + 3].copy()
        c[vrules[max(0, y0 - p):y1 + p, max(0, x0 - 3):x1 + 3] > 0] = 255
        crops.append(c)
    added = 0
    for b, (best, conf, alts) in zip(boxes, reader.read(crops)):
        nb = normalize(best)
        if conf > 0.5 and len(re.sub(r"\D", "", nb)) >= 3 and well_formed(nb):
            page["items"].append(dict(box=b, text=best, num=best, conf=conf, alts=alts, recovered=True))
            added += 1
    return added


def split_merged(it, crop, reader, page):
    """Two cells read as one ("105,00034,965,000"): split the crop at its widest blank gap
    and keep the split when both halves read as well-formed numbers."""
    h = it["box"][3] - it["box"][1]
    n = crop.shape[0]
    col = ink(crop)[n // 4: n - n // 4].sum(0) > 0      # the middle rows: clear of table rules
    gaps, start = [], None
    for i, c in enumerate(col):
        if not c and start is None:
            start = i
        elif c and start is not None:
            if start > 0:
                gaps.append((i - start, start, i))
            start = None
    gaps = [g for g in gaps if g[0] >= 0.25 * h and g[1] >= 1.2 * h and crop.shape[1] - g[2] >= 1.2 * h]
    if not gaps:
        return
    _, a, b = max(gaps)
    halves = [crop[:, :a + 2], crop[:, b - 2:]]
    read = reader.read(halves)
    if not all(r[1] > 0.2 and well_formed(normalize(r[0])) and len(re.sub(r"\D", "", r[0])) >= 3
               for r in read):
        return
    x0, y0, x1, y1 = it["box"]
    cut = x0 - 3 + (a + b) // 2
    second = dict(it, box=[cut + 1, y0, x1, y1], text=read[1][0], num=read[1][0],
                  conf=read[1][1], alts=read[1][2])
    it.update(box=[x0, y0, cut, y1], text=read[0][0], num=read[0][0], conf=read[0][1], alts=read[0][2])
    page["items"].append(second)


def value_of(s):
    """'1,234.50' -> 1234.5; None when it isn't a well-formed number."""
    s = s.strip(",.")
    if not s or s == "-" or not re.fullmatch(r"\d[\d,]*(\.\d{1,2})?", s):
        return None
    return float(s.replace(",", ""))


# ----------------------------------------------------------------------------- 4. rows

def rule_above(it, rules, med_h=None):
    """Id of the nearest table rule above a box's centre, measured at its own x."""
    cx = (it["box"][0] + it["box"][2]) / 2
    cy = (it["box"][1] + it["box"][3]) / 2
    h = max(it["box"][3] - it["box"][1], med_h or 0)        # a short box (digits) counts as a line
    best = None
    for x0, x1, poly, cid in rules:
        if not (x0 - 5 <= cx <= x1 + 5):
            continue
        y = np.polyval(poly, cx)
        if y < cy and cy - y < 2.2 * h and (best is None or y > best[1]):
            best = (cid, y)
    return best[0] if best else None


def lines_of(items, slope=0.0, rules=(), med_h=None):
    """Group boxes into lines: by the table rule above them where the table is ruled,
    else by vertical overlap after taking out the page's skew."""
    def ycen(it):
        return (it["box"][1] + it["box"][3]) / 2 - slope * (it["box"][0] + it["box"][2]) / 2
    lines, loose = [], []
    banded = collections.defaultdict(list)
    if med_h is None and items:
        hs0 = sorted(it["box"][3] - it["box"][1] for it in items)
        med_h = hs0[len(hs0) // 2]
    for it in items:
        r = rule_above(it, rules, med_h) if rules else None
        (banded[r].append(it) if r is not None else loose.append(it))
    for r, its in banded.items():
        hs = sorted(it["box"][3] - it["box"][1] for it in its)
        cys = [(it["box"][1] + it["box"][3]) / 2 for it in its]
        numeric = [it for it in its if "num" in it or is_numeric(it["text"])]
        stacked = any(a is not b and a["box"][0] < b["box"][2] and b["box"][0] < a["box"][2]
                      and abs((a["box"][1] + a["box"][3]) - (b["box"][1] + b["box"][3])) / 2 > 0.5 * hs[len(hs) // 2]
                      for a in numeric for b in numeric)
        mh = hs[len(hs) // 2]
        centre = (min(cys) + max(cys)) / 2
        # one tall row (a wrapped name): its numbers sit midway between the text lines
        wrapped = (numeric and not stacked and max(cys) - min(cys) <= 2.5 * mh and all(
            abs((it["box"][1] + it["box"][3]) / 2 - centre) < 0.35 * mh for it in numeric))
        if max(cys) - min(cys) <= 0.8 * mh or wrapped:
            lines.append(dict(cy=float(np.median(cys)), h=hs[len(hs) // 2], items=its))
        else:                                   # a missing rule: several rows in one band
            lines += lines_of(its, slope, med_h=med_h)
    items = sorted(loose, key=ycen)
    if med_h is None:
        hs = sorted(it["box"][3] - it["box"][1] for it in (items or [x for l in lines for x in l["items"]])) or [30]
        med_h = hs[len(hs) // 2]
    loose_lines = []
    for it in items:
        y0, y1 = it["box"][1], it["box"][3]
        cy = ycen(it)
        near = [ln for ln in loose_lines[-6:] if abs(ln["cy"] - cy) < 0.5 * med_h]
        if near:
            ln = min(near, key=lambda l: abs(l["cy"] - cy))
            ln["items"].append(it)
            ln["cy"] = float(np.median([ycen(x) for x in ln["items"]]))   # follow the row
        else:
            loose_lines.append(dict(cy=cy, h=y1 - y0, items=[it]))
    lines += loose_lines
    return merge_side_by_side(lines, med_h)


def merge_side_by_side(lines, med_h):
    """Lines at the same height whose boxes don't overlap horizontally are one row
    (a rule that spans only part of the row put them in different bands)."""
    lines = sorted(lines, key=lambda ln: ln["cy"])
    out = []
    for ln in lines:
        near = [p for p in out[-8:] if abs(p["cy"] - ln["cy"]) < 0.45 * med_h and not any(
                a["box"][0] < b["box"][2] and b["box"][0] < a["box"][2]
                for a in p["items"] for b in ln["items"])]
        if near:
            prev = min(near, key=lambda p: abs(p["cy"] - ln["cy"]))
            prev["items"] = prev["items"] + ln["items"]
            prev["cy"] = float(np.median([(it["box"][1] + it["box"][3]) / 2 for it in prev["items"]]))
            continue
        out.append(dict(ln))
    return out


def column_bounds(page):
    """x positions of the gutters between page columns.

    A gutter is a vertical strip that (almost) no box crosses, with mostly text, not
    numbers, starting just right of it: the blank strip between a table's name column
    and its number columns has numbers on its right, so it isn't mistaken for one."""
    W = page["size"][0]
    cov = np.zeros(W + 1)
    for it in page["items"]:
        if not usable(it):
            continue
        x0, _, x1, _ = it["box"]
        cov[max(0, x0):min(W, x1)] += 1
    low = cov <= max(1, 0.02 * cov.max())
    bounds, x = [], int(0.12 * W)
    while x < 0.88 * W:
        if low[x]:
            e = x
            while e < W and low[e]:
                e += 1
            if e - x >= 0.004 * W:
                right = [it for it in page["items"] if usable(it) and e - 2 <= it["box"][0] < e + 0.1 * W]
                text = sum(not is_numeric(it["text"]) for it in right)
                if right and text >= 0.5 * len(right):
                    bounds.append((x + e) / 2)
            x = e
        x += 1
    return bounds


def col_index(x, bounds):
    return sum(x >= b for b in bounds)


def usable(it):
    """Drop rule fragments and stray marks the detector picks up."""
    x0, y0, x1, y1 = it["box"]
    t = it["text"].strip()
    if not t or re.fullmatch(r"[\[\]|+()/\.,:;'\-–_]+", t):
        return False
    return x1 - x0 >= 0.5 * (y1 - y0) or "num" in it


def segments(page):
    """Split each line into row segments: [serial] name-parts numbers... ."""
    W = page["size"][0]
    page = dict(page, items=[it for it in page["items"] if usable(it)])
    bounds = column_bounds(page)
    out = []
    for ln in lines_of(page["items"], page.get("slope", 0.0), page.get("rules", ())):
        its = sorted(ln["items"], key=lambda it: it["box"][0])
        seg = None
        for k, it in enumerate(its):
            ci = col_index(it["box"][0], bounds)
            if seg is not None and ci != seg["col"]:
                seg = None                                   # crossed into the next page column
            num = "num" in it
            nxt = its[k + 1] if k + 1 < len(its) else None
            serial = (num and nxt is not None and "num" not in nxt and len(it["num"]) <= 3
                      and "," not in it["num"] and nxt["box"][0] - it["box"][2] < 0.04 * W)
            if seg is None or (not num and seg["nums"]) or (serial and (seg["nums"] or seg["name"])):
                seg = dict(cy=ln["cy"], h=ln["h"], x0=it["box"][0], name=[], nums=[], serial=None, col=ci)
                out.append(seg)
            if serial and not seg["name"]:
                seg["serial"] = it["num"]
            elif num:
                seg["nums"].append(it)
            else:
                seg["name"].append(it)
            seg["x1"] = it["box"][2]
    for s in out:
        # a name wrapped onto a second line: join the parts top to bottom, then left to right
        h = max(8, s["h"])
        parts = sorted(s["name"], key=lambda it: (round(it["box"][1] / (0.7 * h)), it["box"][0]))
        s["text"] = " ".join(it["text"] for it in parts).strip()
    return out


def column_order(segs, W):
    """Reading order: page columns left to right, then top-down."""
    return sorted(segs, key=lambda s: (s["col"], s["cy"]))


# ----------------------------------------------------------------------------- names

_name_index = None


def name_index():
    """(names, base skeleton -> [(full key, (english, symbol, sector))], list of bases)."""
    global _name_index
    if _name_index is None:
        names = E.load_names()
        sym_sector = {v[1]: v[2] for v in names.values() if v[1] and v[2]}
        keys = {}
        for k, v in names.items():
            v = (v[0], v[1], v[2] or sym_sector.get(v[1], ""))
            keys.setdefault(k.split("#")[0], []).append((k, v))
        _name_index = (names, keys, list(keys))
        promoter = {}
        for k, v in names.items():
            if "#P" in k:
                base = k.replace("#P", "")
                plain = names.get(base)
                if plain and plain[1] and v[1] and plain[1] != v[1]:
                    promoter[plain[1]] = v
        _name_index = (names, keys, list(keys), promoter)
    return _name_index


def drop_fillers(t):
    """Drop misspelt filler words ("कमपनी", "लिमटेड") that skeleton() only knows spelt right."""
    from rapidfuzz import fuzz
    def sk(w):
        return E._SKEL_DROP.sub("", w).translate(E._SKEL_MAP)
    fill = [sk(f) for f in E._FILLER if len(sk(f)) >= 3]
    # a filler misspelt keeps about its length: "स्वस्तिक" (सबसतक) is not "संस्था" (ससत)
    keep = [w for w in t.split() if len(sk(w)) < 3
            or not any(fuzz.ratio(sk(w), f) >= 75 and len(sk(w)) <= len(f) + 1 for f in fill)]
    return " ".join(keep)


def company_candidates(text, limit=8, cutoff=45):
    """Closest listed companies to an OCR'd name: [(english, symbol, sector, score)]."""
    from rapidfuzz import fuzz, process
    names, keys, bases, _ = name_index()
    t = drop_fillers(E.clean_name(text))
    if len(t) < 4:
        return []
    sk = E.skeleton(t)
    hit = names.best(sk, t) if isinstance(names, E.Names) else names.get(sk)
    out, seen = [], set()
    if hit:
        out.append((*hit, 100.0))
        seen.add(hit[1])
    base = sk.split("#")[0]
    if len(base) < 3:
        return out
    promoter = "#P" in sk
    for b, score, _ in process.extract(base, bases, scorer=fuzz.ratio, limit=limit, score_cutoff=cutoff):
        cands = [c for c in keys[b] if ("#P" in c[0]) == promoter] or keys[b]
        rn = re.search(r"#r\d+", sk).group()    # same letters, र count decides: NICL vs NRIC
        k, v = next(((k, v) for k, v in cands if rn in k), cands[0])
        if isinstance(names, E.Names) and k in names.alts:   # "महिला" or "महुली": the closer spelling
            alt = names.best(k, t)
            if alt[1] != v[1]:
                v = (alt[0], alt[1], alt[2] or symbol_info().get(alt[1], ("", ""))[1])
        if hit and b == base:
            continue                             # the exact hit already chose among these
        if v[1] not in seen:
            seen.add(v[1])
            out.append((*v, float(score)))
    return out


def match_company(text):
    c = company_candidates(text, cutoff=72)
    return c[0] if c else None


# ----------------------------------------------------------------------------- 5. numbers -> holdings

def price_ok(units, value):
    """value equals units x a price in paisa, allowing value rounded to the rupee."""
    if not units or not value or units <= 0:
        return False
    p = round(value / units, 2)
    return abs(units * p - value) <= 1.0 + 1e-6


def ref_prices(month_label=None):
    """symbol -> price per unit that month, from the fund workbooks built from text PDFs
    (prices move month to month, so only the same month's sheet counts)."""
    from openpyxl import load_workbook
    prices = collections.defaultdict(list)
    for f in E.OUT.glob("*_holdings.xlsx"):
        wb = load_workbook(f, read_only=True)
        if month_label is not None and month_label not in wb.sheetnames:
            continue
        ws = wb[month_label] if month_label is not None else wb.worksheets[0]
        src = next((r[0] for r in ws.iter_rows(max_row=3, values_only=True)
                    if r[0] and str(r[0]).startswith("Source:")), "")
        if "OCR" in str(src):
            continue
        for r in ws.iter_rows(values_only=True):
            if r and isinstance(r[0], int) and r[3] and r[5] and r[6]:
                prices[r[3]].append(r[6] / r[5])
    return {k: float(np.median(v)) for k, v in prices.items()}


def normalize(s):
    """Fix separator misreads: a lost decimal point, a thousands comma read as a dot."""
    s = s.strip(",.")
    s = re.sub(r"\.(?=\d{3}(?:[,.]|$))", ",", s)          # "7,137.000" -> "7,137,000"
    if re.fullmatch(r"\d[\d,]*,\d{5}", s):
        s = s[:-2] + "." + s[-2:]                           # "29,974,28000": decimal point lost
    return s


GROUPED = re.compile(r"\d{1,3}(,\d{3})*(\.\d{1,2})?|\d{1,2}(,\d{2})*,\d{3}(\.\d{1,2})?")


def well_formed(s):
    """Printed amounts of 1,000 and more carry thousands separators in proper groups."""
    whole = s.split(".")[0].replace(",", "")
    return bool(GROUPED.fullmatch(s)) and (len(whole) < 4 or "," in s)


def candidates(it, k=8):
    out = {}
    for s, p in [(it["num"], it["conf"])] + list(it.get("alts", [])):
        s = normalize(s)
        variants = [(s, 1.0)]
        m = re.fullmatch(r"\d,(.+)", s)
        if m and not well_formed(s) and well_formed(m.group(1)):
            variants.append((m.group(1), 0.5))          # a stray mark read as a leading digit
        for vs, w in variants:
            v = value_of(vs)
            if v is None:
                continue
            q = max(p, 1e-9) * w * (1.0 if well_formed(vs) else 0.05)
            out[v] = max(out.get(v, 0), q)
    return sorted(out.items(), key=lambda kv: -kv[1])[:k]


def choose_numbers(units_it, value_it, ref):
    """Best (units, value) pair: likely readings, consistent price, near the reference price."""
    cu = candidates(units_it) if units_it else [(None, 1.0)]
    cv = candidates(value_it)
    if ref and cu[0][0] and cv:
        v0 = cv[0][0]
        u2 = round(v0 / ref)                     # units the reference price implies
        if u2 and u2 != cu[0][0] and abs(v0 / u2 / ref - 1) < 0.0005 and price_ok(u2, v0)                 and u2 in one_digit_variants(cu[0][0]):
            cu = cu + [(float(u2), 0.1)]          # one digit misread ("106,008" for "106,000")
    best = None
    for u, pu in cu:
        for v, pv in cv:
            score = math.log(pu) + math.log(pv)
            if u is not None:
                if u != int(u):
                    score -= 4                                   # units are whole numbers
                if price_ok(u, v):
                    score += 3 if u >= 100 else 0.5
                if ref:
                    r = v / u / ref if u else 0
                    score += 6 if 0.995 < r < 1.005 else (2 if 0.97 < r < 1.03 else -2)
            if best is None or score > best[0]:
                best = (score, u, v)
    return best


def match_row(txt, units_it, value_it, sector, ref):
    """Pick the company and its numbers together: name similarity, the sector heading the row
    sits under, and whether value / units agrees with that company's price elsewhere."""
    best = None
    promoter = sector == "Promoter Shares" or bool(re.search(r"संस्थापक|सस्ंथापक|संथापक|प्रमोटर|प्रवर्द्धक", txt))
    pmap = name_index()[3]
    cands = company_candidates(txt)
    top = max((c[3] for c in cands), default=0)
    txt_digits = re.findall(r"\d+", E.nep_digits_to_ascii(txt))
    def num_of(sym):
        d = re.findall(r"\d+", sym)
        return d[-1] if d else None
    # "... फण्ड १" is fund 1, not fund 2: when one candidate's number is in the text, the others lose
    num_hit = any(num_of(c[1]) in txt_digits for c in cands if num_of(c[1]))
    for eng, sym, sec, fz in cands:
        if promoter and sym in pmap:
            eng, sym = pmap[sym][0], pmap[sym][1]      # the promoter line of that company
        if num_hit and num_of(sym) and num_of(sym) not in txt_digits:
            fz -= 30
        p = ref.get(sym)
        nb = choose_numbers(units_it, value_it, p)
        u, v = nb[1], nb[2]
        close = fz >= top - 12                   # a bonus mustn't lift a clearly worse name
        price_hit = bool(close and p and u and v and 0.99 < v / u / p < 1.01
                         and (not promoter or "promoter" in eng.lower()))
        if not promoter and "promoter" in eng.lower() and not price_hit:
            continue                             # promoter shares: under their heading, or by price
        # a promoter row's heading names the ordinary shares' sector: no bonus for those
        same_sector = bool(close and sector and sec and sec == sector and not promoter)
        score = fz + (12 if same_sector else 0) + (25 if price_hit else 0)
        if fz < 72 and not (fz >= 50 and (price_hit or same_sector)):
            continue
        if best is None or score > best[0]:
            best = (score, (eng, sym, sec, fz), nb)
    return best


DEBENTURE_RE = re.compile(r"डि[बव]े?न्[चव]र|ऋणपत्र|बण्ड")
TOTAL_RE = re.compile(r"जम्मा|कुल|कूल|जमा|^\s*कल\s*$")
MARKER_RE = re.compile(r"^\(?[क-ञ]{1,2}\s?[.)॰:]?\s+|^[\dIl]{1,2}[.)]\s*")
SUBHEADING_RE = re.compile(r"सर्वसाधारण|साधारण शेयर|ordinary", re.I)
EXTRA_SECTORS = [("संस्थापक", "Promoter Shares"), ("म्युचुअल", "Mutual Funds"), ("म्यूचुअल", "Mutual Funds"),
                 ("म्यानुफ्या", "Manufacturing & Processing"), ("प्रोशेसि", "Manufacturing & Processing"),
                 ("प्रशोधन", "Manufacturing & Processing"), ("फाईनान्स", "Finance"), ("फाइनान्स", "Finance"),
                 ("होटल", "Hotels & Tourism"), ("पर्यटन", "Hotels & Tourism"), ("दूरसंचार", "Others")]


def heading_sector(txt):
    """Sector named by a heading line, '' for a sub-heading to ignore, None if not a heading."""
    t = MARKER_RE.sub("", txt).strip()
    words = t.split()
    if not words or re.search(r"लिमिटेड|लिमटेड|लिमिटड|लि\.", t):
        return None
    if "समूह" not in t:
        if len(words) > 4:
            return None
        m = match_company(t)
        if m and m[3] >= 92:                     # "नागरिक लगानी कोष" is a company, not a sector
            return None
    if DEBENTURE_RE.search(t) and "समूह" in t:
        return "Debentures"
    if re.search(r"ल[िी]?[मप][िी]?ट", t):          # "... लिमिटेड" (or its misreads) is a company
        return None
    if SUBHEADING_RE.search(t):
        return ""
    for k, v in EXTRA_SECTORS + E.SECTORS:
        if k in t:
            return v
    from rapidfuzz import fuzz                    # OCR-garbled heading: compare skeletons
    st = E.skeleton(t).split("#")[0]
    best = max(((fuzz.partial_ratio(E.skeleton(k).split("#")[0], st), v)
                for k, v in EXTRA_SECTORS + E.SECTORS if len(k) >= 4), default=(0, None))
    if best[0] >= 85:
        return best[1]
    return re.sub(r"\s*समूह\s*$", "", t) if "समूह" in t else None


def join_label_numbers(events):
    """A heading or total label whose numbers came out as the next, slightly lower line."""
    out = []
    for s in events:
        prev = out[-1] if out else None
        if prev is not None and not s["text"].strip() and s["nums"] and not prev["nums"]                 and prev["col"] == s["col"] and 0 <= s["cy"] - prev["cy"] < 1.0 * max(s["h"], prev["h"])                 and (TOTAL_RE.search(prev["text"]) or heading_sector(prev["text"]) is not None):
            out[-1] = dict(prev, nums=s["nums"])
            continue
        out.append(s)
    return out


def parse(pages, ref):
    rows, checks = [], []
    sector, sector_rows, in_table, header_seen = None, [], False, False
    section = 0                     # table parts, counted at each grand total
    heading_total = [None]          # some reports print the sector total on the heading line
    parent_sector = [None]          # the sector a promoter part sits in
    events = []
    for page in pages:
        events += column_order(segments(page), page["size"][0])
    events = join_label_numbers(events)

    def total(rows_):
        return sum(r["value"] or 0 for r in rows_)

    def close_sector(printed_it, units_it=None):
        nonlocal sector_rows
        if printed_it is None and heading_total[0] is not None:
            printed_it, units_it = heading_total[0]
        heading_total[0] = None
        if not sector_rows:
            return
        parsed = total(sector_rows)
        note = []
        printed = choose_total(printed_it, parsed, note)
        checks.append(dict(sector=sector or "(no heading)", rows=len(sector_rows), parsed=parsed,
                           printed=printed, ok=None if printed is None else abs(printed - parsed) <= 2,
                           _rows=list(sector_rows), _it=printed_it, _note=note, _units_it=units_it))
        sector_rows = []

    def grand(it):
        nonlocal in_table, header_seen, section
        section += 1
        close_sector(None)
        checks[:] = [c for c in checks if c["sector"] != "GRAND TOTAL"]   # one grand total, all rows
        all_sum = total(rows)
        note = []
        v = choose_total(it, all_sum, note)
        checks.append(dict(sector="GRAND TOTAL", rows=len(rows), parsed=all_sum, printed=v,
                           ok=None if v is None else abs(v - all_sum) <= 2, _rows=list(rows), _it=it,
                           _note=note))
        in_table = header_seen = False             # what follows the grand total isn't holdings

    prev_text = None                # a text-only line: maybe the first half of a wrapped name
    last_heading = None
    for s in events:
        txt = s["text"]
        nums = [n for n in s["nums"] if candidates(n)]
        if re.search(r"संख्य|कित्त|किता", txt) and re.search(r"म[ूुृ]?[लत]्य|रकम", txt)                 or re.search(r"लगानी\s*(को)?\s*विवरण|लगाती विवरण", txt):
            header_seen = True                       # the holdings table starts here
            prev_text = None
            continue
        if txt and not nums and not TOTAL_RE.search(txt) and heading_sector(txt) is None:
            prev_text = s
            continue
        words = MARKER_RE.sub("", txt).split()
        if TOTAL_RE.search(txt) and len(words) <= 5 and not re.search(r"लिमिटेड|लिमटेड", txt):
            if not in_table or not nums or not rows:
                continue
            v = candidates(nums[-1])[0][0]
            all_sum, sec_sum = total(rows), total(sector_rows)
            if v < 1000 or (sector_rows and v < 0.3 * sec_sum):
                continue                                   # not a money total (a stray mark)
            # sector or grand total? A sector total sits near its own rows' sum; one far
            # above it (or equal to everything so far) closes the table.
            near_sector = sector_rows and sec_sum > 0 and 0.5 <= v / sec_sum <= 2
            if abs(v - all_sum) <= 2 or not near_sector:
                if len(rows) > len(sector_rows) or not sector_rows or abs(v - all_sum) <= 2:
                    grand(nums[-1])
                    continue
            close_sector(nums[-1], nums[-2] if len(nums) >= 2 else None)
            continue
        sec = heading_sector(txt) if (header_seen or "समूह" in txt) else None
        if sec is not None:
            if sec == "" and sector == "Promoter Shares" and parent_sector[0]:
                close_sector(None)                             # "ordinary shares" ends the promoter part
                sector = parent_sector[0]
                continue
            if sec == "" or (sec not in dict(E.SECTORS + EXTRA_SECTORS).values()
                             and sector and not sector_rows):
                continue                                       # a sub-heading inside a sector
            close_sector(None)
            parent_sector[0] = sector if sec == "Promoter Shares" and sector != "Promoter Shares" else None
            sector = sec
            in_table = True
            heading_total[0] = ((nums[-1], nums[-2] if len(nums) >= 2 else None)
                                if nums and candidates(nums[-1])[0][0] >= 1000 else None)
            last_heading = s
            continue
        if not nums:
            continue
        if not txt.strip() and last_heading is not None and last_heading["col"] == s["col"]                 and abs(s["cy"] - last_heading["cy"]) < s["h"] and len(last_heading["nums"]) == 1:
            heading_total[0] = (nums[-1], last_heading["nums"][0])   # value printed a little lower
            last_heading = None
            continue
        last_heading = None
        if not txt.strip() and in_table and len(sector_rows) >= 2 and len(nums) <= 2:
            sec_sum = total(sector_rows)            # an unlabelled sector total under its rows
            if any(abs(v - sec_sum) <= 2 for v, _ in candidates(nums[-1])) or (
                    sec_sum and 0.9 <= candidates(nums[-1])[0][0] / sec_sum <= 1.1):
                close_sector(nums[-1], nums[-2] if len(nums) == 2 else None)
                continue
        units_it = nums[-2] if len(nums) >= 2 else None
        if (DEBENTURE_RE.search(txt) or sector == "Debentures") and (header_seen or in_table):
            best = choose_numbers(units_it, nums[-1], None)
            if not DEBENTURE_RE.search(txt) and (not best[2] or best[2] < 1000 or len(E.clean_name(txt)) < 4):
                continue                                 # a stray line after the debenture total
            name = E.clean_name(txt)
            r = dict(sector="Debentures", inferred=False, name_np=name, units=best[1], value=best[2],
                     english=E.transliterate(name), symbol="", gt_sector="Debentures",
                     _units_it=units_it, _value_it=nums[-1], _match=("", "", "Debentures", 100), _section=section)
            rows.append(r)
            sector_rows.append(r)
            continue
        hit = match_row(txt, units_it, nums[-1], sector, ref)
        if prev_text is not None and prev_text["col"] == s["col"] and 0 < s["cy"] - prev_text["cy"] < 1.8 * s["h"]:
            joined = match_row(prev_text["text"] + " " + txt, units_it, nums[-1], sector, ref)
            if joined and (not hit or joined[0] > hit[0] + 5):
                hit, txt = joined, prev_text["text"] + " " + txt      # name wrapped above its numbers
        prev_text = None
        if not hit or not (header_seen or in_table or hit[1][3] >= 90):
            continue
        in_table = True
        _, m, best = hit
        if sector == "Promoter Shares" and m[1] in name_index()[3]:
            pv = name_index()[3][m[1]]
            m = (pv[0], pv[1], m[2], m[3])          # listed under promoter shares
        r = dict(sector=sector or E.infer_sector(E.clean_name(txt)), inferred=not sector,
                 name_np=E.clean_name(txt), units=best[1], value=best[2],
                 english=m[0], symbol=m[1], gt_sector=m[2],
                 _units_it=units_it, _value_it=nums[-1], _match=m, _section=section)
        rows.append(r)
        sector_rows.append(r)
    if in_table and rows:
        close_sector(None)
        if not any(c["sector"] == "GRAND TOTAL" for c in checks):
            checks.append(dict(sector="GRAND TOTAL", rows=len(rows), parsed=total(rows), printed=None,
                               ok=None, _rows=list(rows), _it=None))
    rows = drop_repeats(rows, checks)
    repair(rows, checks, ref)
    for r in rows:
        r["check"] = row_check(r, ref)
    return rows, checks


def row_check(r, ref):
    """Per-row evidence for an OCR'd holding, shown in the workbook."""
    u, v, p = r["units"], r["value"], ref.get(r["symbol"])
    if r["sector"] == "Debentures":
        return "debenture (not price-checked)"
    if not u or not v:
        return "CHECK: units or value not read"
    if p:
        dev = v / u / p - 1
        if abs(dev) <= 0.01:
            return f"ok: price {v / u:,.2f} matches other funds"
        return f"CHECK: price {v / u:,.2f} vs {p:,.2f} in other funds"
    if u >= 100 and not price_ok(u, v):
        return f"CHECK: value / units = {v / u:,.4f} is not a price in paisa"
    return "no reference price"


def drop_repeats(rows, checks):
    """A later table that mostly repeats holdings already read (a detail table with prices,
    a continuation page) is dropped, so nothing is counted twice."""
    seen, keep_sections = set(), set()
    for sec in sorted({r["_section"] for r in rows}):
        part = [r for r in rows if r["_section"] == sec and r["symbol"]]
        dup = sum(r["symbol"] in seen for r in part)
        if part and dup >= 0.5 * len(part):
            continue
        keep_sections.add(sec)
        seen |= {r["symbol"] for r in part}
    kept = [r for r in rows if r["_section"] in keep_sections]
    if len(kept) < len(rows):
        ids = {id(r) for r in kept}
        for c in checks:
            c["_rows"] = [r for r in c["_rows"] if id(r) in ids]
            c["rows"] = len(c["_rows"])
        checks[:] = [c for c in checks if c["_rows"] or c["sector"] == "GRAND TOTAL"]
    return kept


def repair(rows, checks, ref):
    """Close a sector's gap to its printed total when exactly one row's alternative reading
    (of its value, or of its units at a known price) explains it; then refresh the checks."""
    def tot(rs):
        return sum(r["value"] or 0 for r in rs)
    for c in checks:
        if c["sector"] == "GRAND TOTAL" or c["ok"] is not False or c["_it"] is None:
            continue
        rs = c["_rows"]
        fixes = []
        for t_val, _ in candidates(c["_it"]):          # the printed total may be misread too
            gap = t_val - tot(rs)
            for r in rs:
                for v, _ in candidates(r["_value_it"]):
                    if v != r["value"] and abs((v - (r["value"] or 0)) - gap) <= 2:
                        fixes.append((t_val, r, r["units"], v))
                if r["_units_it"] and ref.get(r["symbol"]):
                    for u, _ in candidates(r["_units_it"]):
                        v = r["value"]
                        if u and u != r["units"] and v and 0.99 < v / u / ref[r["symbol"]] < 1.01 and abs(gap) <= 2:
                            fixes.append((t_val, r, u, v))
            if fixes:
                break
        if len({(id(f[1]), f[2], f[3]) for f in fixes}) == 1:
            t_val, r, u, v = fixes[0]
            r["units"], r["value"] = u, v
            c["printed"] = t_val
        c["parsed"] = tot(rs)
        if c["_it"] is not None:
            c["_note"] = []
            c["printed"] = choose_total(c["_it"], c["parsed"], c["_note"])
        if c["printed"] is not None:
            c["ok"] = abs(c["printed"] - c["parsed"]) <= 2
    for c in checks:                                    # units: printed unit totals per sector
        uit = c.get("_units_it")
        if c["sector"] == "GRAND TOTAL" or uit is None:
            continue
        rs = c["_rows"]
        usum = sum(r["units"] or 0 for r in rs)
        def unit_fixes(gap, only_bad=False):
            fixes = []
            for r in rs:
                if only_bad and r["units"] and price_ok(r["units"], r["value"]):
                    continue                             # its units already fit its value
                opts = [u for u, _ in candidates(r["_units_it"])] if r["_units_it"] else []
                opts += one_digit_variants(r["units"] or 0)
                for u in opts:
                    if abs((u - (r["units"] or 0)) - gap) < 0.5 and u == int(u) and price_ok(u, r["value"]):
                        p = ref.get(r["symbol"])
                        if not p or 0.99 < r["value"] / u / p < 1.01:
                            fixes.append((r, u))
            return fixes if len({(id(r), u) for r, u in fixes}) == 1 else []
        ut = next((u for u, _ in candidates(uit) if abs(u - usum) < 0.5), None)
        if ut is None:
            ut = candidates(uit)[0][0] if candidates(uit) else None
            if ut is not None and usum and not unit_fixes(ut - usum, only_bad=True)                     and any(abs(x - usum) < 0.5 for x in one_digit_variants(ut)):
                ut = usum                                # the printed units total read one digit off
        c["units_printed"] = ut
        if ut is None or abs(ut - usum) < 0.5:
            continue
        fixes = unit_fixes(ut - usum, only_bad=True) or unit_fixes(ut - usum)
        if fixes:
            fixes[0][0]["units"] = fixes[0][1]
    for c in checks:
        if c["sector"] == "GRAND TOTAL":
            c["parsed"] = tot(c["_rows"])
            if c["_it"] is not None:
                c["_note"] = []
                c["printed"] = choose_total(c["_it"], c["parsed"], c["_note"])
                c["ok"] = abs(c["printed"] - c["parsed"]) <= 2


def one_digit_variants(v):
    """Numbers differing from v in exactly one digit (same length, same decimals)."""
    s = f"{v:.2f}"
    out = []
    for i, ch in enumerate(s):
        if ch.isdigit():
            for d in "0123456789":
                if d != ch and not (i == 0 and d == "0"):
                    out.append(float(s[:i] + d + s[i + 1:]))
    return out


def choose_total(it, target, note=None):
    """Printed total: the likely reading that equals the parsed sum, else the best reading.
    A reading one digit away from the parsed sum counts as that sum (a 9-digit total
    agreeing in all other digits by accident is practically impossible); such matches are
    noted in `note`."""
    if it is None:
        return None
    cands = candidates(it)
    if not cands:
        return None
    hit = [v for v, p in cands if abs(v - target) <= 2]
    if hit:
        return hit[0]
    if target >= 10000:
        for v, p in cands[:3]:
            if any(abs(x - target) <= 0.01 for x in one_digit_variants(v)):
                if note is not None:
                    note.append(v)
                return target
    return cands[0][0]


# ----------------------------------------------------------------------------- main

def image_report(path):
    p = Path(path)
    if p.suffix.lower() in (".jpg", ".jpeg", ".png"):
        return True
    import fitz
    with fitz.open(p) as doc:
        return sum(len(pg.get_text("words")) for pg in doc) <= 200


# ----------------------------------------------------------------------------- corrections
# The funda API is the reference. corrections/<month>.csv lists, per fund, how the raw OCR
# rows differ from it; ocr_holdings.py applies the file on every run so fixes survive re-runs.

CORRECTIONS = E.ROOT / "corrections"
CORR_FIELDS = ["fund", "action", "row_symbol", "symbol", "company", "sector", "units", "value",
               "ocr_units", "ocr_value"]


def api_for(sym, month_dir, session=None):
    """The fund's API holdings for the month (cached under reports/api), or None."""
    import requests
    import reconcile_holdings as R
    if session is None:
        session = requests.Session()
        session.headers["User-Agent"] = R.UA
    try:
        data = R.fetch(sym, month_dir, False, session)
    except Exception as e:                       # 404: the API doesn't cover this fund
        print(f"{sym:<9} no API data ({str(e)[:60]})")
        return None
    return R.api_holdings(data, month_dir[:7])


def symbol_info():
    """symbol -> (english, sector) from the ground truth and company_names.csv."""
    out = {}
    for eng, sym, sec in E.load_names().values():
        if sym and (sym not in out or (sec and not out[sym][1])):
            out[sym] = (eng, sec)
    return out


def make_corrections(fund, rows, api):
    """Actions that turn the raw OCR rows into the API's holdings (debentures aside)."""
    ours = collections.defaultdict(list)
    for r in rows:
        if r["sector"] != "Debentures" and r["symbol"]:
            ours[r["symbol"]].append(r)
    def tot(rs):
        return sum(r["units"] or 0 for r in rs), sum(r["value"] or 0 for r in rs)
    info = symbol_info()
    out = []
    def entry(action, row_sym, sym, q=None, a=None, company="", sector="", rs=()):
        u, v = tot(rs) if rs else (None, None)
        out.append(dict(fund=fund, action=action, row_symbol=row_sym, symbol=sym, company=company,
                        sector=sector, units=q, value=a, ocr_units=u, ocr_value=v))
    for sym in sorted(set(ours) & set(api)):
        q, a, comp = api[sym]
        u, v = tot(ours[sym])
        if abs(u - q) >= 0.5 or abs(v - a) > 2:
            entry("fix", sym, sym, q, a, comp, rs=ours[sym])
    only_ours = [s for s in ours if s not in api]
    only_api = [s for s in api if s not in ours]
    for s in list(only_ours):                       # a misread name: same numbers, other symbol
        u, v = tot(ours[s])
        hit = next((a for a in only_api if abs(api[a][0] - u) < 0.5), None) or \
              next((a for a in only_api if abs(api[a][1] - v) <= 2), None)
        if hit:
            q, a, comp = api[hit]
            entry("relabel", s, hit, q, a, comp, info.get(hit, ("", ""))[1], ours[s])
            only_ours.remove(s)
            only_api.remove(hit)
    for a_sym in sorted(only_api):
        q, a, comp = api[a_sym]
        entry("add", "", a_sym, q, a, comp, info.get(a_sym, ("", ""))[1])
    for s in sorted(only_ours):
        entry("drop", s, "", rs=ours[s])
    return out


def load_corrections(month_dir):
    p = CORRECTIONS / f"{month_dir}.csv"
    out = collections.defaultdict(list)
    if p.exists():
        import csv
        with p.open(encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                for k in ("units", "value", "ocr_units", "ocr_value"):
                    r[k] = float(r[k]) if r.get(k) not in (None, "") else None
                out[r["fund"]].append(r)
    return out


def save_corrections(month_dir, by_fund):
    import csv
    CORRECTIONS.mkdir(exist_ok=True)
    p = CORRECTIONS / f"{month_dir}.csv"
    with p.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=CORR_FIELDS)
        w.writeheader()
        for fund in sorted(by_fund):
            for e in by_fund[fund]:
                w.writerow({k: ("" if e.get(k) is None else e[k]) for k in CORR_FIELDS})
    return p


def apply_corrections(rows, checks, corr):
    """Apply one fund's corrections in place; returns how many were applied."""
    info = symbol_info()
    n = 0
    def num(x):
        return f"{x:,.2f}".rstrip("0").rstrip(".") if x is not None else "-"
    for c in corr:
        act = c["action"]
        if act in ("fix", "relabel", "drop"):
            hit = [r for r in rows if r["symbol"] == c["row_symbol"] and r["sector"] != "Debentures"]
            if not hit:
                continue                                   # the OCR no longer reads that row
            for r in hit[1:]:
                rows.remove(r)
            r = hit[0]
            if act == "drop":
                rows.remove(r)
                n += 1
                continue
            r["check"] = (f"corrected from API (OCR read {num(r['units'])} units, {num(r['value'])}"
                          + (f", as {r['symbol']}" if act == "relabel" else "") + ")")
            r["units"], r["value"] = c["units"], c["value"]
            if act == "relabel":
                eng, sec = info.get(c["symbol"], (c["company"], c["sector"]))
                r.update(symbol=c["symbol"], english=eng or c["company"], gt_sector=sec or c["sector"])
            n += 1
        elif act == "add" and not any(r["symbol"] == c["symbol"] for r in rows):
            eng, sec = info.get(c["symbol"], (c["company"], c["sector"]))
            sec = sec or c["sector"] or "Others"
            r = dict(sector=sec, inferred=False, name_np="", units=c["units"], value=c["value"],
                     english=eng or c["company"], symbol=c["symbol"], gt_sector=sec,
                     check="added from API (the OCR missed this row)", _section=0)
            at = max((i for i, x in enumerate(rows) if x["sector"] == sec), default=len(rows) - 1)
            rows.insert(at + 1, r)
            for ch in checks:
                if ch["sector"] in (sec, "GRAND TOTAL") and "_rows" in ch:
                    ch["_rows"].append(r)
            n += 1
    alive = {id(r) for r in rows}
    for ch in checks:                                   # totals over the corrected rows
        if "_rows" not in ch:
            continue
        ch["_rows"] = [r for r in ch["_rows"] if id(r) in alive]
        ch["rows"] = len(ch["_rows"])
        ch["parsed"] = sum(r["value"] or 0 for r in ch["_rows"])
        if ch.get("printed") is not None:
            ch["ok"] = abs(ch["printed"] - ch["parsed"]) <= 2
    return n


# ----------------------------------------------------------------------------- harvest
# Training data for the number reader from the scanned reports themselves: each matched row's
# units and value crops, labelled with the API's numbers written the way the report prints them.

HOLDOUT = ("NICGF2", "HLICF", "RSY", "CSY", "LUK", "NSY")     # never trained on: honest test set


def printed_label(reading, true):
    """The API number written like the OCR reading: same decimals, same comma style."""
    norm = normalize(reading)
    m = re.search(r"\.(\d+)$", norm)
    d = len(m.group(1)) if m else 0
    if d == 0 and abs(true - round(true)) > 0.004:
        return None                               # printed with decimals the reading lost: unsure
    s = f"{true:.{d}f}"
    whole, _, frac = s.partition(".")
    if re.search(r"\d,\d\d,\d{3}", norm):           # lakh grouping: 12,34,567
        head, tail = whole[:-3], whole[-3:]
        groups = [head[max(0, i - 2):i] for i in range(len(head), 0, -2)][::-1]
        whole = ",".join(groups + [tail]) if head else tail
    else:
        whole = f"{int(whole):,}"
    return whole + ("." + frac if frac else "")


def harvest(month_dir, syms):
    from rapidfuzz.distance import Levenshtein
    imgs_out, labels, funds, wrong = [], [], [], 0
    ref = ref_prices(f"{month_dir.split('_')[1]} {month_dir[:4]}")
    for sym in syms:
        files = list((E.REPORTS / month_dir).glob(f"{sym}.*"))
        if not files or not image_report(files[0]):
            continue
        api = api_for(sym, month_dir)
        if not api:
            continue
        pages = ocr_report(files[0], month_dir, sym)
        images = page_images(files[0])
        read_numbers(pages, images)
        rows, _ = parse(pages, ref)
        count = collections.Counter(r["symbol"] for r in rows)
        it_page = {}
        for k, page in enumerate(pages):
            for it in page["items"]:
                it_page[id(it)] = k
        grays = [cv2.cvtColor(im, cv2.COLOR_BGR2GRAY) for im in images]
        vr = [vertical_rules(g) for g in grays]
        n = 0
        for r in rows:
            if r["sector"] == "Debentures" or count[r["symbol"]] != 1 or r["symbol"] not in api:
                continue
            q, a, _ = api[r["symbol"]]
            cells = []
            for it, true in ((r.get("_units_it"), q), (r.get("_value_it"), a)):
                if it and "num" in it and id(it) in it_page:
                    cells.append((it, printed_label(it["num"], true), normalize(it["num"])))
            # one cell read exactly right: the row is aligned, so its other cell is the right crop
            aligned = any(lab == norm for _, lab, norm in cells) and len(cells) == 2
            for it, lab, norm in cells:
                limit = len(lab or "") if aligned else max(2, len(lab or "") // 4)
                if not lab or Levenshtein.distance(lab, norm) > limit:
                    continue                      # too far from what was read: maybe another cell
                k = it_page[id(it)]
                imgs_out.append(number_crop(grays[k], vr[k], it["box"]))
                labels.append(lab)
                funds.append(sym)
                wrong += lab != norm
                n += 1
        print(f"{sym:<9} {n} crops", flush=True)
    import ocr_digits as D
    D.CACHE.mkdir(parents=True, exist_ok=True)
    out = D.CACHE / f"scan_crops_{month_dir}.npz"               # one file per month; finetune reads all
    np.savez_compressed(out, imgs=np.array(imgs_out, dtype=object), labels=np.array(labels),
                        funds=np.array(funds))
    print(f"{len(labels)} crops ({wrong} the reader got wrong) from {len(set(funds))} funds -> {out}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--month")
    ap.add_argument("--only")
    ap.add_argument("--reocr", action="store_true")
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("--dump", action="store_true", help="print row segments and stop")
    ap.add_argument("--make-corrections", action="store_true",
                    help="compare the raw OCR with the API and (re)write corrections/<month>.csv")
    ap.add_argument("--no-corrections", action="store_true", help="write the raw OCR, uncorrected")
    ap.add_argument("--harvest", action="store_true",
                    help="save API-labelled number crops for fine-tuning the reader, then stop")
    args = ap.parse_args()
    months = sorted(p.name for p in E.REPORTS.iterdir() if p.is_dir() and re.match(r"\d{4}-\d{2}_", p.name))
    month_dir = args.month or months[-1]
    mdir = E.REPORTS / month_dir
    label = f"{month_dir.split('_')[1]} {month_dir[:4]}"
    syms = [s.strip().upper() for s in args.only.split(",")] if args.only else list(E.FUNDS)
    if args.harvest:
        harvest(month_dir, syms)
        return
    ref = ref_prices(label)
    if not ref:
        print(f"note: no text-PDF workbooks for {label} yet; run extract_holdings.py --month {month_dir} "
              "first for price checks")
    corrections = load_corrections(month_dir)
    made = 0
    for sym in syms:
        files = list(mdir.glob(f"{sym}.*"))
        if not files or not image_report(files[0]):
            continue
        f = files[0]
        pages = ocr_report(f, month_dir, sym, args.reocr)
        images = page_images(f)
        read_numbers(pages, images)
        if args.dump:
            for page in pages:
                for s in column_order(segments(page), page["size"][0]):
                    print(f"{int(s['x0']):5} {int(s['cy']):5} {s['serial'] or '':>3} | {s['text'][:50]:<50} | "
                          + "  ".join(n["num"] for n in s["nums"]))
            continue
        rows, checks = parse(pages, ref)
        if args.make_corrections:
            api = api_for(sym, month_dir)
            if api:
                corrections[sym] = make_corrections(sym, rows, api)
                made += 1
        applied = 0 if args.no_corrections else apply_corrections(rows, checks, corrections.get(sym, []))
        names = E.load_names()
        clean = [{k: v for k, v in r.items() if not k.startswith("_")} for r in rows]
        clean_checks = [{k: v for k, v in c.items() if not k.startswith("_")} for c in checks]
        fixed = sum(1 for c in checks if c.get("_note") and c["ok"])
        src = (f"{f.name} (OCR" + (f"; {fixed} printed total(s) read one digit off and matched" if fixed else "")
               + (f"; {applied} row(s) corrected from the API, see corrections/{month_dir}.csv" if applied else "")
               + ")")
        out = E.write_excel(sym, label, clean, clean_checks, src, names) if rows else None
        print(f"{sym:<9} {len(rows)} rows, {applied} corrected, {E.verdict(checks)}"
              + (f" -> {Path(out).name}" if out else ""))
        if args.verbose:
            for c in checks:
                print(f"    {str(c['ok']):<5} {c['sector'][:28]:<28} n={c['rows']:<3} parsed={c['parsed']:>16,.2f} "
                      f"printed={c['printed']}")
            for r in rows:
                m = r.get("_match") or ("", r["symbol"], "", 0)
                print(f"      {m[1]:<9} {m[3]:>5.0f} {r['name_np'][:40]:<40} {r['units']} {r['value']}")
    if args.make_corrections:
        p = save_corrections(month_dir, corrections)
        print(f"corrections for {made} fund(s) -> {p}")


if __name__ == "__main__":
    main()
