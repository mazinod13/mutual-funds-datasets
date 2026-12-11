"""Number recogniser for scanned Nepali reports (Devanagari digits).

General OCR models misread the newspaper digit faces in these reports (१/९, ५/८, ४/५),
so numbers get their own small CRNN + CTC model, trained on:
  * real number cells cut from the text-layer PDFs in reports/ (labels from the text layer),
  * random numbers drawn with the digit fonts embedded in those PDFs and Windows'
    Devanagari fonts,
both degraded to look like the scans: downscaling, blur, JPEG artefacts, watermark tint,
table rules at the edges, bold/thin strokes.

    python -X utf8 ocr_digits.py train          # builds ocr_models/number_crnn.pt
    python -X utf8 ocr_digits.py finetune 3     # adapt it to scans (after ocr_holdings.py --harvest)
    python -X utf8 ocr_digits.py read img.png   # read one crop

    from ocr_digits import NumberReader
    NumberReader().read([gray_crop, ...]) -> [(text, confidence, alternatives), ...]
"""
import io
import math
import random
import re
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent
MODELS = ROOT / "ocr_models"
CACHE = MODELS / "cache"
MODEL_PATH = MODELS / "number_crnn.pt"
REPORTS = ROOT / "reports"

ALPHABET = "0123456789,.-"
H = 32                                   # model input height
DEV = "०१२३४५६७८९"
WIN_FONTS = ["mangal.ttf", "mangalb.ttf", "kokila.ttf", "kokilab.ttf", "aparaj.ttf", "aparajb.ttf",
             "utsaah.ttf", "utsaahb.ttf", ("Nirmala.ttc", 0), ("Nirmala.ttc", 1)]
EMBEDDED_DIGIT_FONTS = ("NUM", "ARAP-11", "FontasyHimali", "Bishall", "Himalino")


# ----------------------------------------------------------------------------- training data

def random_number():
    r = random.random()
    if r < 0.03:
        return "-"
    n = random.randint(0, 10 ** random.choice([1, 2, 3, 3, 4, 4, 5, 5, 6, 6, 7, 7, 8, 9, 10]))
    s = str(n)
    style = random.random()
    if style < 0.55:
        s = f"{n:,}"                                         # 1,234,567
    elif style < 0.75 and len(s) > 3:                        # 12,34,567 (South Asian)
        head, tail = s[:-3], s[-3:]
        head = re.sub(r"(\d)(?=(\d{2})+$)", r"\1,", head)
        s = f"{head},{tail}"
    if random.random() < 0.3:
        s += "." + f"{random.randint(0, 99):02d}"
    return s


def _pil_render(fontspec, text, size=56):
    from PIL import Image, ImageDraw, ImageFont
    path, index = fontspec if isinstance(fontspec, tuple) else (fontspec, 0)
    font = ImageFont.truetype(str(path), size, index=index)
    l, t, r, b = font.getbbox(text)
    im = Image.new("L", (r - l + 20, b - t + 20), 255)
    ImageDraw.Draw(im).text((10 - l, 10 - t), text, font=font, fill=0)
    return np.array(im)


def _fitz_render(font_buffer, text, size=56):
    import fitz
    font = fitz.Font(fontbuffer=font_buffer)
    w = font.text_length(text, fontsize=size) + 20
    doc = fitz.open()
    page = doc.new_page(width=w, height=size * 1.6)
    tw = fitz.TextWriter(page.rect)
    tw.append((10, size * 1.15), text, font=font, fontsize=size)
    tw.write_text(page)
    pix = page.get_pixmap(colorspace=fitz.csGRAY)
    return np.frombuffer(pix.samples, np.uint8).reshape(pix.h, pix.w).copy()


def trim(img, pad=4):
    ys, xs = np.where(img < 160)
    if len(xs) == 0:
        return None
    return img[max(0, ys.min() - pad):ys.max() + pad + 1, max(0, xs.min() - pad):xs.max() + pad + 1]


def embedded_fonts():
    """Digit fonts embedded in the text-layer PDFs: name -> (buffer, set of codes with glyphs)."""
    import fitz
    fonts = {}
    for pdf in sorted(REPORTS.glob("*/*.pdf")):
        with fitz.open(pdf) as doc:
            for page in doc:
                for xref, _, _, name, *_ in page.get_fonts(full=True):
                    base = name.split("+")[-1]
                    if base in fonts or not any(k in base for k in EMBEDDED_DIGIT_FONTS):
                        continue
                    _, _, _, buf = doc.extract_font(xref)
                    if not buf:
                        continue
                    have = {c for c in "0123456789,.-" if _has_ink(buf, c)}
                    if len(have & set("0123456789")) >= 8:
                        fonts[base] = (buf, have)
    return fonts


def _has_ink(buf, ch):
    """True if the (possibly subset) font draws something for ch: has_glyph() isn't enough."""
    try:
        img = _fitz_render(buf, ch, size=40)
    except Exception:
        return False
    return (img < 128).sum() > (4 if ch in ",.-" else 20)


def real_crops(zoom=4.0):
    """Number cells from the text-layer PDFs, labelled from their text layer."""
    import fitz
    from extract_holdings import font_kinds, raw_words
    out = []
    for pdf in sorted(REPORTS.glob("*/*.pdf")):
        with fitz.open(pdf) as doc:
            for page in doc:
                words = raw_words(page)
                if len(words) < 200:
                    continue
                kinds = font_kinds(words)
                pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), colorspace=fitz.csGRAY)
                img = np.frombuffer(pix.samples, np.uint8).reshape(pix.h, pix.w)
                for w in words:
                    raw = w["raw"].replace("=", ".")
                    if kinds[w["font"]] != "num" or not re.fullmatch(r"[\d,.\-]+", raw) \
                            or not re.search(r"\d", raw):
                        continue
                    h = (w["bottom"] - w["top"]) * zoom
                    x0, x1 = int(w["x0"] * zoom - 0.25 * h), int(w["x1"] * zoom + 0.25 * h)
                    y0, y1 = int(w["top"] * zoom - 0.1 * h), int(w["bottom"] * zoom + 0.1 * h)
                    crop = img[max(0, y0):y1, max(0, x0):x1]
                    crop = trim(crop) if crop.size else None
                    if crop is not None and crop.shape[0] > 8:
                        out.append((crop.copy(), raw))
    return out


def synthetic(n_per_font=2500):
    out = []
    winfonts = Path("C:/Windows/Fonts")
    for spec in WIN_FONTS:
        path, idx = spec if isinstance(spec, tuple) else (spec, 0)
        if not (winfonts / path).exists():
            continue
        for _ in range(n_per_font):
            s = random_number()
            shown = s.translate(str.maketrans("0123456789", DEV))
            if random.random() < 0.5:
                shown = shown.replace(".", "।")          # many reports print the decimal point as a danda
            img = trim(_pil_render((winfonts / path, idx), shown, size=random.choice([44, 56, 64])))
            if img is not None:
                out.append((img, s))
    for name, (buf, have) in embedded_fonts().items():
        for _ in range(n_per_font * 2):
            s = random_number()
            if not set(s) <= have:
                continue
            img = trim(_fitz_render(buf, s, size=random.choice([44, 56, 64])))
            if img is not None:
                out.append((img, s))
    return out


def build_dataset(force=False):
    CACHE.mkdir(parents=True, exist_ok=True)
    f = CACHE / "numbers.npz"
    if f.exists() and not force:
        d = np.load(f, allow_pickle=True)
        return list(zip(d["imgs"], d["labels"]))
    random.seed(7)
    real = real_crops()
    synth = synthetic()
    data = real * 3 + synth                      # real cells weigh more
    print(f"dataset: {len(real)} real cells, {len(synth)} synthetic", flush=True)
    np.savez_compressed(f, imgs=np.array([d[0] for d in data], dtype=object),
                        labels=np.array([d[1] for d in data]))
    return data


# ----------------------------------------------------------------------------- augmentation

def degrade(img, rng=random):
    """Make a clean, high-resolution number image look like a newspaper scan crop."""
    img = img.astype(np.float32)
    h0 = img.shape[0]
    # stroke weight
    if rng.random() < 0.4:
        k = np.ones((2, 2), np.uint8)
        img = cv2.erode(img, k) if rng.random() < 0.6 else cv2.dilate(img, k)
    # padding, sometimes with table rules at the edges
    p = [int(h0 * rng.uniform(0.02, 0.35)) for _ in range(4)]
    img = cv2.copyMakeBorder(img, p[0], p[1], p[2], p[3], cv2.BORDER_CONSTANT, value=255)
    hh, ww = img.shape
    if rng.random() < 0.35:
        x = rng.choice([rng.randint(0, max(1, p[2])), ww - 1 - rng.randint(0, max(1, p[3]))])
        cv2.line(img, (x, 0), (x, hh), rng.uniform(0, 140), rng.randint(1, max(2, h0 // 20)))
    if rng.random() < 0.25:
        y = rng.choice([rng.randint(0, max(1, p[0] // 2)), hh - 1 - rng.randint(0, max(1, p[1] // 2))])
        cv2.line(img, (0, y), (ww, y), rng.uniform(0, 160), rng.randint(1, max(1, h0 // 16)))
    # slight rotation / shear
    if rng.random() < 0.5:
        a = rng.uniform(-1.5, 1.5)
        sh = rng.uniform(-0.08, 0.08)
        M = cv2.getRotationMatrix2D((ww / 2, hh / 2), a, 1.0)
        M[0, 1] += sh
        img = cv2.warpAffine(img, M, (ww, hh), borderValue=255)
    # contrast: paper and ink levels
    paper, ink = rng.uniform(190, 255), rng.uniform(0, 90)
    img = ink + (img / 255.0) * (paper - ink)
    # watermark tint (orange/grey shapes become light grey in greyscale)
    if rng.random() < 0.4:
        mask = np.zeros_like(img)
        for _ in range(rng.randint(1, 3)):
            c = (rng.randint(-ww // 2, ww * 3 // 2), rng.randint(-hh, hh * 2))
            cv2.ellipse(mask, c, (rng.randint(ww // 6, ww), rng.randint(hh // 3, hh * 2)),
                        rng.uniform(0, 180), 0, 360, 1.0, -1)
        img = img * (1 - mask * rng.uniform(0.08, 0.3))
    # scale down to scan resolution, compress, blur
    target_h = rng.uniform(12, 30) * hh / h0
    s = target_h / hh
    small = cv2.resize(img, (max(4, int(ww * s)), max(4, int(hh * s))), interpolation=cv2.INTER_AREA)
    if rng.random() < 0.5:
        small = cv2.GaussianBlur(small, (3, 3), rng.uniform(0.3, 0.9))
    small = np.clip(small + np.random.normal(0, rng.uniform(0, 8), small.shape), 0, 255).astype(np.uint8)
    if rng.random() < 0.8:
        ok, enc = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, rng.randint(15, 90)])
        small = cv2.imdecode(enc, cv2.IMREAD_GRAYSCALE)
    return small


def to_input(gray):
    """Greyscale crop -> float32 array of height H (width follows aspect), ink high."""
    if gray.ndim == 3:
        gray = cv2.cvtColor(gray, cv2.COLOR_BGR2GRAY)
    h, w = gray.shape
    nw = max(8, int(round(w * H / h)))
    x = cv2.resize(gray, (nw, H), interpolation=cv2.INTER_AREA if h > H else cv2.INTER_CUBIC)
    x = x.astype(np.float32)
    lo, hi = np.percentile(x, 2), np.percentile(x, 98)
    x = np.clip((hi - x) / max(hi - lo, 1.0), 0, 1)
    return x


# ----------------------------------------------------------------------------- model

def make_model():
    import torch.nn as nn

    class CRNN(nn.Module):
        def __init__(self, n=len(ALPHABET) + 1):
            super().__init__()

            def blk(i, o):
                return [nn.Conv2d(i, o, 3, padding=1), nn.BatchNorm2d(o), nn.ReLU(inplace=True)]
            self.cnn = nn.Sequential(
                *blk(1, 32), nn.MaxPool2d(2, 2),                    # 16 x W/2
                *blk(32, 64), nn.MaxPool2d(2, 2),                   # 8 x W/4
                *blk(64, 128), *blk(128, 128), nn.MaxPool2d((2, 1)),  # 4 x W/4
                *blk(128, 192), nn.MaxPool2d((4, 1)),               # 1 x W/4
                nn.Dropout(0.2))
            self.rnn = nn.LSTM(192, 128, num_layers=2, bidirectional=True, batch_first=True, dropout=0.2)
            self.fc = nn.Linear(256, n)

        def forward(self, x):                   # x: B x 1 x H x W
            f = self.cnn(x).squeeze(2).permute(0, 2, 1)   # B x T x C
            f, _ = self.rnn(f)
            return self.fc(f)                   # B x T x classes (0 = blank)
    return CRNN()


def _batch(samples):
    import torch
    xs = [to_input(img) for img, _ in samples]
    W = max(x.shape[1] for x in xs)
    W = int(math.ceil(W / 4) * 4)
    arr = np.zeros((len(xs), 1, H, W), np.float32)
    for i, x in enumerate(xs):
        arr[i, 0, :, :x.shape[1]] = x
    return torch.from_numpy(arr), [x.shape[1] for x in xs]


def train(epochs=30, batch=64, lr=2e-3, force_data=False, init=None):
    import torch
    import torch.nn.functional as F
    torch.set_num_threads(max(1, (torch.get_num_threads())))
    data = build_dataset(force_data)
    random.seed(1)
    random.shuffle(data)
    nval = max(500, len(data) // 20)
    val, tr = data[:nval], data[nval:]
    val_deg = [(degrade(img), lab) for img, lab in val]
    model = make_model()
    if init:
        model.load_state_dict(torch.load(init, map_location="cpu"))
        print(f"continuing from {init}", flush=True)
    opt = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=1e-4)
    steps = epochs * (len(tr) // batch)
    sched = torch.optim.lr_scheduler.OneCycleLR(opt, max_lr=lr, total_steps=steps)
    ctc = torch.nn.CTCLoss(blank=0, zero_infinity=True)
    best = 0
    for ep in range(epochs):
        model.train()
        random.shuffle(tr)
        tot = 0
        for i in range(0, len(tr) - batch + 1, batch):
            chunk = [(degrade(img), lab) for img, lab in tr[i:i + batch]]
            x, widths = _batch(chunk)
            logp = F.log_softmax(model(x), -1).permute(1, 0, 2)          # T x B x C
            T = logp.shape[0]
            targets = torch.tensor([ALPHABET.index(c) + 1 for _, lab in chunk for c in lab])
            tl = torch.tensor([len(lab) for _, lab in chunk])
            il = torch.tensor([min(T, int(math.ceil(w / 4))) for w in widths])
            loss = ctc(logp, targets, il, tl)
            opt.zero_grad()
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 5)
            opt.step()
            sched.step()
            tot += loss.item()
        acc = evaluate(model, val_deg)
        print(f"epoch {ep + 1}/{epochs}  loss {tot / max(1, len(tr) // batch):.3f}  val exact {acc:.3f}",
              flush=True)
        if acc >= best:
            best = acc
            MODELS.mkdir(exist_ok=True)
            torch.save(model.state_dict(), MODEL_PATH)
    print(f"best val exact {best:.3f} -> {MODEL_PATH}")


def evaluate(model, samples):
    r = NumberReader(model=model)
    preds = r.read([img for img, _ in samples], alternatives=0)
    return sum(p[0] == lab for p, (_, lab) in zip(preds, samples)) / len(samples)


# ----------------------------------------------------------------------------- inference

class NumberReader:
    def __init__(self, model=None, path=MODEL_PATH):
        import torch
        self.torch = torch
        if model is None:
            model = make_model()
            model.load_state_dict(torch.load(path, map_location="cpu"))
        self.model = model

    def read(self, crops, alternatives=8, batch=64):
        """-> [(best_text, confidence, [(text, prob), ...]), ...] for greyscale/BGR crops."""
        import torch.nn.functional as F
        self.model.eval()
        out = []
        with self.torch.no_grad():
            for i in range(0, len(crops), batch):
                chunk = [(c, "") for c in crops[i:i + batch]]
                x, widths = _batch(chunk)
                probs = F.softmax(self.model(x), -1).numpy()
                for p, w in zip(probs, widths):
                    p = p[:max(1, int(math.ceil(w / 4)))]
                    best = greedy(p)
                    alts = beam(p, alternatives) if alternatives else []
                    conf = float(np.prod(p.max(1)))
                    out.append((best, conf, alts))
        return out


def greedy(p):
    ids = p.argmax(1)
    s, prev = [], 0
    for k in ids:
        if k != prev and k != 0:
            s.append(ALPHABET[k - 1])
        prev = k
    return "".join(s)


def beam(p, k=8, width=24):
    """CTC prefix beam search: the k most likely readings with their probabilities."""
    beams = {"": (1.0, 0.0)}          # prefix -> (p ending in blank, p ending in non-blank)
    for t in range(p.shape[0]):
        pt = p[t]
        cand = np.argsort(pt)[::-1][:5]
        nb = {}
        for prefix, (pb, pnb) in beams.items():
            tot = pb + pnb
            b0, n0 = nb.get(prefix, (0.0, 0.0))
            nb[prefix] = (b0 + tot * pt[0], n0)
            for c in cand:
                if c == 0:
                    continue
                ch = ALPHABET[c - 1]
                np_ = prefix + ch
                b1, n1 = nb.get(np_, (0.0, 0.0))
                if prefix and prefix[-1] == ch:
                    nb[np_] = (b1, n1 + pb * pt[c])          # repeat needs a blank between
                    b2, n2 = nb[prefix]
                    nb[prefix] = (b2, n2 + pnb * pt[c])      # collapse into the same char
                else:
                    nb[np_] = (b1, n1 + tot * pt[c])
        beams = dict(sorted(nb.items(), key=lambda kv: -(kv[1][0] + kv[1][1]))[:width])
    ranked = sorted(((s, b + n) for s, (b, n) in beams.items()), key=lambda x: -x[1])
    return ranked[:k]


# ----------------------------------------------------------------------------- fine-tuning on scans

def light(img, rng=random):
    """Scan crops are already degraded: only jitter the margins and contrast a little."""
    h, w = img.shape[:2]
    t, b = rng.randint(0, max(1, h // 8)), rng.randint(0, max(1, h // 8))
    l, r = rng.randint(0, 3), rng.randint(0, 3)
    img = img[t:h - b or h, l:w - r or w]
    img = img.astype(np.float32)
    img = np.clip(128 + (img - 128) * rng.uniform(0.8, 1.2) + rng.uniform(-15, 15), 0, 255)
    return img.astype(np.uint8)


def finetune(epochs=3, batch=64, lr=5e-4, holdout=None, old_sample=15000, scan_weight=4):
    """Continue training the current model on API-labelled scan crops (ocr_holdings.py --harvest),
    mixed with part of the original data so it doesn't forget. Held-out funds are only scored."""
    import shutil
    import torch
    import torch.nn.functional as F
    from ocr_holdings import HOLDOUT
    holdout = set(holdout or HOLDOUT)
    scans, months = [], []
    for f in sorted(CACHE.glob("scan_crops_*.npz")):         # every harvested month
        d = np.load(f, allow_pickle=True)
        scans += list(zip(d["imgs"], d["labels"], d["funds"]))
        months.append(f.stem.replace("scan_crops_", ""))
    if not scans:
        sys.exit("no harvested crops: run  python -X utf8 ocr_holdings.py --harvest --month <month>  first")
    print(f"harvested months: {', '.join(months)}", flush=True)
    test = [(i, l) for i, l, f in scans if f in holdout]
    pool = [(i, l) for i, l, f in scans if f not in holdout]
    random.seed(3)
    random.shuffle(pool)
    nval = max(100, len(pool) // 10)
    val_scan, tr_scan = pool[:nval], pool[nval:]
    old = build_dataset()
    random.shuffle(old)
    val_old = [(degrade(img), lab) for img, lab in old[:500]]
    tr = [(i, l, "scan") for i, l in tr_scan] * scan_weight + [(i, l, "old") for i, l in old[500:500 + old_sample]]
    print(f"scan crops: {len(tr_scan)} train, {len(val_scan)} val, {len(test)} held out "
          f"({', '.join(sorted(holdout))}); {old_sample} original samples", flush=True)
    model = make_model()
    model.load_state_dict(torch.load(MODEL_PATH, map_location="cpu"))
    import time
    backup = CACHE / f"number_crnn_before_finetune_{time.strftime('%Y%m%d-%H%M')}.pt"
    shutil.copy(MODEL_PATH, backup)                            # each fine-tune keeps the model it started from
    def scores():
        return evaluate(model, val_scan), evaluate(model, val_old), evaluate(model, test)
    vs, vo, te = scores()
    print(f"start      val scan {vs:.3f}  val original {vo:.3f}  held-out funds {te:.3f}", flush=True)
    best = vs + 0.5 * vo
    opt = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=1e-4)
    steps = max(1, epochs * (len(tr) // batch))
    sched = torch.optim.lr_scheduler.OneCycleLR(opt, max_lr=lr, total_steps=steps)
    ctc = torch.nn.CTCLoss(blank=0, zero_infinity=True)
    for ep in range(epochs):
        model.train()
        random.shuffle(tr)
        tot = 0
        for i in range(0, len(tr) - batch + 1, batch):
            chunk = [(light(img) if kind == "scan" else degrade(img), lab) for img, lab, kind in tr[i:i + batch]]
            x, widths = _batch(chunk)
            logp = F.log_softmax(model(x), -1).permute(1, 0, 2)
            T = logp.shape[0]
            targets = torch.tensor([ALPHABET.index(c) + 1 for _, lab in chunk for c in lab])
            tl = torch.tensor([len(lab) for _, lab in chunk])
            il = torch.tensor([min(T, int(math.ceil(w / 4))) for w in widths])
            loss = ctc(logp, targets, il, tl)
            opt.zero_grad()
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 5)
            opt.step()
            sched.step()
            tot += loss.item()
        vs, vo, te = scores()
        print(f"epoch {ep + 1}/{epochs}  loss {tot / max(1, len(tr) // batch):.3f}  val scan {vs:.3f}  "
              f"val original {vo:.3f}  held-out funds {te:.3f}", flush=True)
        if vs + 0.5 * vo > best:
            best = vs + 0.5 * vo
            torch.save(model.state_dict(), MODEL_PATH)
            print(f"  saved -> {MODEL_PATH}", flush=True)
    print(f"done; previous model kept at {backup}")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "finetune":
        finetune(epochs=int(sys.argv[2]) if len(sys.argv) > 2 else 3)
    elif len(sys.argv) > 1 and sys.argv[1] == "train":
        init = next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--init=")), None)
        train(epochs=int(sys.argv[2]) if len(sys.argv) > 2 else 30,
              force_data="--rebuild" in sys.argv, init=init)
    elif len(sys.argv) > 2 and sys.argv[1] == "read":
        r = NumberReader()
        for f in sys.argv[2:]:
            print(f, r.read([cv2.imread(f, cv2.IMREAD_GRAYSCALE)])[0])
    else:
        print(__doc__)
