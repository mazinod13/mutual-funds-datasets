"""Convert text typed in Preeti-layout legacy Nepali fonts (Preeti, Nagarik, Himali, Himchuli,
Annapurna, Kantipur, ...) to Unicode Devanagari.

    >>> to_unicode("lxdfnog *)@)")
    'हिमालयन ८०२०'
"""

import re

# Multi-character sequences, replaced before the single-character map.
_PRE = [
    ("cf}", "औ"), ("cf]", "ओ"), ("cf", "आ"), ("P]", "ऐ"), ("O{", "ई"), ("pm", "ऊ"),
    ("km", "फ"), ("Km", "फ्"), ("em", "झ"), ("Em", "झ्"), ("qm", "क्र"), ("Qm", "क्त"),
    ("If", "क्ष"),
]

_REPH = ""  # placeholder for the reph typed after its syllable ("{")

_MAP = {
    "a": "ब", "b": "द", "c": "अ", "d": "म", "e": "भ", "f": "ा", "g": "न", "h": "ज", "i": "ष्",
    "j": "व", "k": "प", "l": "ि", "m": "", "n": "ल", "o": "य", "p": "उ", "q": "त्र", "r": "च",
    "s": "क", "t": "त", "u": "ग", "v": "ख", "w": "ध", "x": "ह", "y": "थ", "z": "श",
    "A": "ब्", "B": "द्य", "C": "ऋ", "D": "म्", "E": "भ्", "F": "ँ", "G": "न्", "H": "ज्",
    "I": "क्ष्", "J": "व्", "K": "प्", "L": "ी", "M": "ः", "N": "ल्", "O": "इ", "P": "ए",
    "Q": "त्त", "R": "च्", "S": "क्", "T": "त्", "U": "ग्", "V": "ख्", "W": "ध्", "X": "ह्",
    "Y": "थ्", "Z": "श्",
    "0": "ण्", "1": "ज्ञ", "2": "द्द", "3": "घ", "4": "द्ध", "5": "छ", "6": "ट", "7": "ठ",
    "8": "ड", "9": "ढ",
    ")": "०", "!": "१", "@": "२", "#": "३", "$": "४", "%": "५", "^": "६", "&": "७", "*": "८",
    "(": "९",
    "`": "ञ", "~": "ञ्", "'": "ु", '"': "ू", "[": "ृ", "]": "े", "{": _REPH, "}": "ै",
    "\\": "्", "|": "्र", ";": "स", ":": "स्", "/": "र", "?": "रु", ".": "।", ",": ",",
    "<": "?", ">": "श्र", "=": ".", "+": "ं", "-": "(", "_": ")",
    "÷": "/", "Ë": "ङ्ग", "ª": "ङ", "Í": "ङ्क", "Î": "ङ्ख", "«": "्र", "¿": "रू", "Ø": "्य",
    "å": "द्व", "§": "ट्ट", "°": "ड्ड", "¶": "ठ्ठ", "Œ": "त्त्", "ß": "द्म", "›": "द्र",
    "‹": "ङ्घ", "•": "ड्ढ", "Å": "हृ", "ç": "ॐ", "Ö": "=", "Ù": ";", "Ü": "%", "±": "+",
    "¥": "र्‍", "¢": "द्घ", "£": "घ्", "¤": "झ्", "´": "झ", "ˆ": "फ्", "Ý": "ट्ठ", "Ì": "न्न",
    "„": "द्य", "Æ": "“", "…": "‘", "Ú": "’", "–": "-", "—": "-", "�": "-",
}

_C = "[क-हक़-य़]"  # consonant
_CLUSTER = f"{_C}(?:्{_C})*"   # consonant cluster: C(्C)*
_MATRA = "[ािीुूृेैोौंँः]"


def _c1_to_cp1252(text):
    # Some PDFs hand back cp1252 glyph codes (0x80-0x9F) as C1 control characters.
    return "".join(bytes([ord(c)]).decode("cp1252", errors="ignore") if 0x80 <= ord(c) <= 0x9F else c
                   for c in text)


def to_unicode(text):
    text = _c1_to_cp1252(text)
    for a, b in _PRE:
        text = text.replace(a, b)
    text = "".join(_MAP.get(ch, ch) for ch in text)
    # i-matra is typed before its consonant cluster: move it after.
    text = re.sub(f"ि({_CLUSTER})", r"\1ि", text)
    # half consonant + aa-stick = full consonant
    text = text.replace("्ा", "")
    # reph is typed after the syllable it belongs to: move "र्" before that syllable.
    text = re.sub(f"({_CLUSTER})({_MATRA}*){_REPH}", r"र्\1\2", text)
    text = text.replace(_REPH, "र्")
    text = (text.replace("ाे", "ो").replace("ाै", "ौ").replace("अा", "आ")
            .replace("े्", "्े").replace("््", "्"))
    return text


_NEP_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")


def nep_digits_to_ascii(text):
    return text.translate(_NEP_DIGITS)


if __name__ == "__main__":
    tests = ["lxdfnog *)@)", "Do'r'cn km08", "lgb]{lzsf", "sfo{", "a}+s", "k|fKt", "laqmL",
             "lzv/ OG:of]/]G; sDkgL lnld6]8", "6«]l8Ë", "glan a}+s lnld6]8", "784,620,029=00"]
    for t in tests:
        print(f"{t!r:40} -> {to_unicode(t)}")
