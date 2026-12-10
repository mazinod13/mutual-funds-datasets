"""Download the latest monthly NAV / holdings report of every closed-end mutual fund on NEPSE.

For each fund it asks the fund manager's own API or listing page for the newest monthly report.
If that is older than the newest month found across all funds (or the manager doesn't publish
files at all), it falls back to the ShareSansar announcement for that month.

Usage:
    python download_reports.py                  # latest month, all 47 funds
    python download_reports.py --only NICBF,GSY # some funds
    python download_reports.py --month "Kartik 2083"
    python download_reports.py --dry-run        # resolve links, download nothing

Files go to reports/<BS year>-<MM>_<Month>/<SYMBOL>.<ext>, and every run updates reports/manifest.json.
See monthlyreports.md for notes on each manager's link structure.
"""

import argparse
import datetime as dt
import json
import re
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import quote, urljoin

import requests

OUT_DIR = Path(__file__).resolve().parent / "reports"
UA = "mutual-funds-data/1.0 (monthly NAV report downloader)"
TIMEOUT = 40

# ---------------------------------------------------------------------------
# Bikram Sambat month helpers
# ---------------------------------------------------------------------------
MONTHS = ["Baisakh", "Jestha", "Ashad", "Shrawan", "Bhadra", "Ashwin",
          "Kartik", "Mangsir", "Poush", "Magh", "Falgun", "Chaitra"]
MONTH_ALIASES = {  # matched against lowercase text with all non-alphanumerics removed
    1: ["baishakh", "baisakh", "baishak", "baisak"],
    2: ["jestha", "jeshtha", "jeth"],
    3: ["ashad", "asadh", "ashar", "asar"],
    4: ["shrawan", "sharwan", "srawan", "shravan", "saun"],
    5: ["bhadra", "bhadau"],
    6: ["ashwin", "aswin", "ashoj", "asoj"],
    7: ["kartik", "karthik"],
    8: ["mangsir", "mangshir", "magsir"],
    9: ["poush", "paush", "pous"],
    10: ["magh"],
    11: ["falgun", "phalgun", "fagun"],
    12: ["chaitra", "chait"],
}
SS_MONTH_SLUGS = {1: ["baisakh", "baishakh"], 2: ["jestha"], 3: ["ashad", "ashar", "asar"],
                  4: ["shrawan"], 5: ["bhadra"], 6: ["ashwin", "asoj"], 7: ["kartik"],
                  8: ["mangsir"], 9: ["poush"], 10: ["magh"], 11: ["falgun"], 12: ["chaitra"]}


def month_label(ym):
    return f"{MONTHS[ym[1] - 1]} {ym[0]}"


def parse_month_name(text):
    """Return the BS month number named in text (typos tolerated), or None."""
    flat = re.sub(r"[^a-z0-9]", "", (text or "").lower())
    best = None
    for num, aliases in MONTH_ALIASES.items():
        for a in aliases:
            i = flat.find(a)
            if i >= 0 and (best is None or i < best[0]):
                best = (i, num)
    return best[1] if best else None


def parse_bs_year(text):
    m = re.search(r"20[6-9]\d", text or "")
    return int(m.group()) if m else None


def parse_bs_date(s):
    """'2083-07-30' -> (2083, 7)"""
    m = re.match(r"(20[6-9]\d)-(\d{1,2})", s or "")
    return (int(m.group(1)), int(m.group(2))) if m else None


def ad_monthend_to_bs(d):
    """AD date of a BS month end (~13th-17th) -> (bs_year, bs_month). Approximate but enough."""
    month = d.month if d.day >= 10 else (d.month - 1 or 12)
    year = d.year if not (d.day < 10 and d.month == 1) else d.year - 1
    bs_m = (month - 4) % 12 or 12
    return (year + (56 if bs_m >= 9 else 57), bs_m)


def report_month_from_upload(d):
    """Guess the report month from an upload date: the last BS month that ended before it."""
    d = d - dt.timedelta(days=3)
    if d.day < 17:
        d = d.replace(day=1) - dt.timedelta(days=1)
    return ad_monthend_to_bs(dt.date(d.year, d.month, 16))


def bs_month_end_ad(ym):
    """Approximate AD date when BS month ym ends."""
    y, m = ym
    ad_m = (m + 3) % 12 + 1
    return dt.date(y - (56 if m >= 9 else 57), ad_m, 15)


def ym_from_text(text, fallback_year=None):
    m = parse_month_name(text)
    y = parse_bs_year(text) or fallback_year
    return (y, m) if m and y else None


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------
session = requests.Session()
session.headers["User-Agent"] = UA


def _ca_bundle():
    """certifi's CAs plus intermediates that some servers forget to send.

    globalimecapital.com serves only its leaf cert (no RapidSSL G5 intermediate), which browsers
    and Windows curl repair by themselves but Python doesn't. Certificate checks stay on.
    """
    import certifi
    extra = sorted((Path(__file__).resolve().parent / "certs").glob("*.pem"))
    if not extra:
        return True
    bundle = Path(tempfile.gettempdir()) / "mutual-funds-data-ca.pem"
    bundle.write_text(Path(certifi.where()).read_text("utf-8") + "\n" +
                      "\n".join(p.read_text("utf-8") for p in extra), "utf-8")
    return str(bundle)


session.verify = _ca_bundle()


def get(url, **kw):
    r = session.get(url, timeout=TIMEOUT, **kw)
    r.raise_for_status()
    return r


def get_json(url, **kw):
    return get(url, **kw).json()


def clean(cands):
    """Keep only well-formed (ym, url, source) candidates."""
    return [c for c in (cands or []) if c and c[0] and c[0][0] and c[0][1] and c[1]]


def newest(cands):
    """cands: list of (ym, url, source). Return the newest one, or None."""
    cands = clean(cands)
    return max(cands, key=lambda c: c[0]) if cands else None


def pick(cands, target):
    """The report for exactly the target month, else the newest older one (stale), else None."""
    cands = clean(cands)
    exact = [c for c in cands if c[0] == target]
    if exact:
        return exact[0]
    return newest([c for c in cands if c[0] < target])


# Month asked for with --month (None = newest). Paged resolvers keep paging until they reach it.
WANT = None


def reached(cands):
    """True once the pages read so far go back far enough."""
    cands = clean(cands)
    return bool(cands) and (WANT is None or min(c[0] for c in cands) <= WANT)


# ---------------------------------------------------------------------------
# Resolvers: each returns a list of (ym, url, source), one per monthly report it lists
# ---------------------------------------------------------------------------
def r_flowvity(f):
    """Prabhu Capital / Himalayan Capital: same admin platform."""
    base, t = f["base"], f["ticker"]
    data = get_json(f"{base}/adminapi/v1/public/mf-dividend",
                    params={"ticker": t, "uploadType": f"MUTUAL_FUND_REPORT_{t}"})
    cands = []
    for x in data["data"]["mutualFundFile"]:
        if x.get("duration") != "Monthly":
            continue
        ym = ym_from_text(x.get("title")) or ym_from_text(x.get("fileLink"))
        cands.append((ym, f"{base}/" + quote(x["fileLink"]), "official"))
    return cands


def r_sanima(f):
    cands = []
    for page in (1, 2):
        data = get_json("https://www.sanima.capital/frontapi/en/documents/4", params={"page": page})
        for x in data["downloads"]["data"]:
            name = x.get("name", "")
            if name.upper().startswith(f["sym"] + ":") and "monthly" in name.lower() and x.get("files"):
                cands.append((ym_from_text(name), x["files"][0]["location"], "official"))
        if reached(cands):
            break
    return cands


def r_globalime(f):
    data = get_json(f"https://globalimecapital.com/api/v1/public/mutual-funds/{f['slug']}",
                    params={"type": "monthly"})
    cands = [(ym_from_text(x.get("name")),
              "https://globalimecapital.com/api/storage/" + x["file"] if x.get("file") else None,
              "official")
             for x in data["data"]["scheme"].get("chart_data", [])]
    return cands


def r_siddhartha(f):
    html = get("https://www.siddharthacapital.com/scheme-reports/annual-monthly-reports/").text
    cands = []
    for href, text in re.findall(r"<a[^>]+href=[\"']?([^\"'\s>]+\.pdf)[\"']?[^>]*>([^<]+)</a>", html, re.I):
        m = re.match(r"\s*([A-Za-z]+(?:[\s-]*\d+)?)\s+([A-Za-z]+)\s+(20[6-9]\d)", text)
        if m and re.sub(r"[\s-]", "", m.group(1)).upper() == f["sym"]:
            cands.append((ym_from_text(text), href, "official"))
    return cands


def r_lscapital(f):
    cands = []
    for page in (1, 2, 3):
        data = get_json("https://lscapital.com.np/frontapi/en/reportContent",
                        params={"page": page, "categoryid": 1})
        for x in data["data"]["report_content"]["data"]:
            name = x.get("name", "")
            sym = re.sub(r"\s", "", name.upper().split("MONTHLY")[0])
            if sym == f["sym"] and x.get("files"):
                cands.append((ym_from_text(name), x["files"][0]["location"], "official"))
        if reached(cands):
            break
    return cands


def r_mcl(f):
    data = get_json(f"https://mcl.com.np/api/v1/public/mutual-funds/{f['slug']}",
                    params={"type": "monthly", "page": 1, "per_page": 10})
    cands = []
    for x in data["data"]["scheme"].get("nav_table", []):
        if x.get("file_url") and x.get("published_date"):
            ym = ad_monthend_to_bs(dt.date.fromisoformat(x["published_date"][:10]))
            cands.append((ym, x["file_url"], "official"))
    return cands


def r_nimb(f):
    items = get_json("https://nimbacecapital.com/wp-json/wp/v2/media",
                     params={"per_page": 50, "_fields": "date,source_url"})
    hits = [x for x in items
            if re.search(f["pattern"], x["source_url"].rsplit("/", 1)[-1], re.I)
            and re.search(r"\.(pdf|jpe?g|png)$", x["source_url"], re.I)]
    cands = []
    for x in sorted(hits, key=lambda h: h["date"], reverse=True):
        name = x["source_url"].rsplit("/", 1)[-1]
        guess = report_month_from_upload(dt.date.fromisoformat(x["date"][:10]))
        m, y = parse_month_name(name), parse_bs_year(name)
        cands.append(((y or guess[0], m or guess[1]), x["source_url"], "official"))
    return cands


def r_nmb(f):
    data = get_json("https://www.nmbcl.com.np/frontapi/en/getMutualFund",
                    params={"schemeId": f["scheme_id"], "type": "monthly"})
    cands = [(parse_bs_date(x.get("monthly_np")), x["files"][0]["location"] if x.get("files") else None,
              "official") for x in data["navtables"]["data"]]
    return cands


def r_nabil(f):
    html = get("https://nabilinvest.com.np/reports/nav-reports/").text
    for section in re.split(r"<h3[^>]*>", html)[1:]:
        heading = re.sub(r"<[^>]+>", "", section.split("</h3>")[0]).strip()
        if heading != f["heading"]:
            continue
        cands = [(ym_from_text(text), urljoin("https://nabilinvest.com.np/", href), "official")
                 for href, text in re.findall(r"<a[^>]+href=\"([^\"]+\.pdf)\"[^>]*>([^<]+)</a>", section)]
        return cands
    return None


def r_kumari(f):
    data = get_json("https://api-web.kumaricapital.com/items/navs", params={
        "filter[scheme][_eq]": f["scheme_id"], "filter[frequency][_eq]": "monthly",
        "sort": "-date_ad", "limit": 12})
    cands = [(parse_bs_date(x.get("date_bs")),
              f"https://api-web.kumaricapital.com/assets/{x['monthly_nav_doc']}" if x.get("monthly_nav_doc") else None,
              "official") for x in data["data"]]
    return cands


def r_rbb(f):
    data = get_json("https://api.rbbmbl.com.np/api/getSchemeNavs",
                    params={"fund": f["slug"], "type": "monthly", "pagination_count": 12})
    cands = [(ym_from_text(x.get("month")),
              "https://api.rbbmbl.com.np/storage/" + x["file"] if x.get("file") else None,
              "official") for x in data["data"]["data"]]
    return cands


def r_garima(f):
    data = get_json(f"https://garimacapital.com/nav/category-data/{f['cat_id']}")
    cands = [(parse_bs_date(x.get("publish_at_bs")),
              "https://garimacapital.com/storage/" + x["file"] if x.get("file") else None,
              "official") for x in data["tables"]["monthly"]["data"]]
    return cands


def r_citizens(f):
    data = get_json("https://citizenscapital.com.np/frontapi/en/investors", params={"type": 1})
    for s in data["investors"]:
        if s["id"] == f["investor_id"]:
            return [(ym_from_text(x.get("name")), x.get("location"), "official")
                    for x in s.get("files", [])]
    return []


def r_hibl(f):
    html = get("https://himalayaninvest.com/himalayan-large-cap-fund-nav").text
    cands = []
    for src in re.findall(r'data-image="([^"#]+)', html):
        name = requests.utils.unquote(src.rsplit("/", 1)[-1])
        cands.append((ym_from_text(name), urljoin("https://himalayaninvest.com/", src), "official"))
    return cands


RESOLVERS = {
    "flowvity": r_flowvity, "sanima": r_sanima, "globalime": r_globalime,
    "siddhartha": r_siddhartha, "lscapital": r_lscapital, "mcl": r_mcl, "nimb": r_nimb,
    "nmb": r_nmb, "nabil": r_nabil, "kumari": r_kumari, "rbb": r_rbb, "garima": r_garima,
    "citizens": r_citizens, "hibl": r_hibl,
}


# ---------------------------------------------------------------------------
# ShareSansar fallback: guess the announcement page by trying posting dates
# ---------------------------------------------------------------------------
def sharesansar(f, ym, log):
    ss = f.get("ss")
    if not ss:
        return None
    prefix, noun = ss
    nouns = [noun, "net-assets-value" if noun == "net-asset-value" else "net-asset-value"]
    prefixes = [prefix]
    if "-has-published-the-" in prefix:
        prefixes.append(prefix.replace("-has-published-the-", "-has-published-"))
    else:
        prefixes.append(prefix.replace("-has-published-", "-has-published-the-"))
    start = bs_month_end_ad(ym) + dt.timedelta(days=5)
    days = [start + dt.timedelta(days=i) for i in range(26) if start + dt.timedelta(days=i) <= dt.date.today()]
    tries = 0
    for p in prefixes:
        for n in nouns:
            for mon in SS_MONTH_SLUGS[ym[1]]:
                for day in days:
                    url = (f"https://www.sharesansar.com/announcementdetail/"
                           f"{p}-{n}-nav-till-{mon}-{ym[0]}-{day.isoformat()}")
                    tries += 1
                    time.sleep(0.25)
                    try:
                        r = session.head(url, timeout=TIMEOUT, allow_redirects=True)
                    except requests.RequestException:
                        continue
                    if r.status_code != 200:
                        continue
                    page = get(url).text
                    m = re.search(r'<meta[^>]+property="og:image"[^>]+content="([^"]+)"', page)
                    if m and "/announcement/" in m.group(1):
                        return (ym, m.group(1), f"sharesansar ({url})")
            if tries > 120:  # don't hammer the site
                log(f"    ShareSansar: gave up after {tries} tries")
                return None
    return None


# ---------------------------------------------------------------------------
# Funds (closed-end only). "ss" = (ShareSansar slug up to the fund name, NAV wording).
# ---------------------------------------------------------------------------
PRABHU = "https://www.prabhucapital.com"
HIMCAP = "https://flowvity.himalayancapital.com"
SSP = "-has-published-"
FUNDS = [
    dict(sym="H8020", manager="Himalayan Capital", kind="flowvity", base=HIMCAP, ticker="H8020"),
    dict(sym="PSF", manager="Prabhu Capital", kind="flowvity", base=PRABHU, ticker="PSF"),
    dict(sym="PRSF", manager="Prabhu Capital", kind="flowvity", base=PRABHU, ticker="PRSF"),
    dict(sym="SLCF", manager="Sanima Capital", kind="sanima"),
    dict(sym="SAGF", manager="Sanima Capital", kind="sanima"),
    dict(sym="SAEF2", manager="Sanima Capital", kind="sanima"),
    dict(sym="GBIMESY2", manager="Global IME Capital", kind="globalime", slug="global-ime-samunnat-yojana-ii",
         ss=("global-ime-capital-limited" + SSP + "global-ime-samunnat-yojana-ii", "net-assets-value")),
    dict(sym="GIBF1", manager="Global IME Capital", kind="globalime", slug="global-ime-balance-fund",
         ss=("global-ime-capital-limited" + SSP + "global-ime-balanced-fund-1", "net-assets-value")),
    dict(sym="SEF", manager="Siddhartha Capital", kind="siddhartha"),
    dict(sym="SEF2", manager="Siddhartha Capital", kind="siddhartha"),
    dict(sym="SIGS2", manager="Siddhartha Capital", kind="siddhartha"),
    dict(sym="SIGS3", manager="Siddhartha Capital", kind="siddhartha"),
    dict(sym="LVF2", manager="LS Capital", kind="lscapital",
         ss=("ls-capital-limited" + SSP + "the-laxmi-value-fund-ii", "net-asset-value")),
    dict(sym="SFEF", manager="LS Capital", kind="lscapital",
         ss=("ls-capital-limited" + SSP + "the-sunrise-focused-equity-fund", "net-asset-value")),
    dict(sym="SBCF", manager="LS Capital", kind="lscapital",
         ss=("ls-capital-limited" + SSP + "the-sunrise-bluechip-fund", "net-asset-value")),
    dict(sym="SFMF", manager="LS Capital", kind="lscapital",
         ss=("ls-capital-limited" + SSP + "sunrise-first-mutual-fund", "net-asset-value")),
    dict(sym="LUK", manager="LS Capital", kind="lscapital",
         ss=("ls-capital-limited" + SSP + "the-laxmi-unnati-kosh", "net-asset-value")),
    dict(sym="LSH12", manager="LS Capital", kind="lscapital",
         ss=("ls-capital-limited" + SSP + "the-ls-horizon-12", "net-asset-value")),
    dict(sym="MBLEF", manager="Machhapuchchhre Capital", kind="mcl", slug="mbl-equity-fund",
         ss=("machhapuchchhre-capital-limited" + SSP + "mbl-equity-fund", "net-asset-value")),
    # NIC Asia's own site refuses non-browser clients (HTTP 403), so ShareSansar only.
    dict(sym="NICGF2", manager="NIC Asia Capital", kind=None,
         ss=("nic-asia-capital-limited" + SSP + "nic-asia-growth-fund-2", "net-assets-value")),
    dict(sym="NICBF", manager="NIC Asia Capital", kind=None,
         ss=("nic-asia-capital-limited" + SSP + "nic-asia-balanced-fund", "net-assets-value")),
    dict(sym="NICEF", manager="NIC Asia Capital", kind=None,
         ss=("nic-asia-capital-limited" + SSP + "nic-asia-equity-opportunity-fund", "net-assets-value")),
    dict(sym="NICFC", manager="NIC Asia Capital", kind=None,
         ss=("nic-asia-capital-limited" + SSP + "nic-asia-flexi-cap-fund", "net-assets-value")),
    dict(sym="NICSF", manager="NIC Asia Capital", kind=None,
         ss=("nic-asia-capital-limited" + SSP + "nic-asia-select-30-index-fund", "net-assets-value")),
    dict(sym="NIBSF2", manager="NIMB Ace Capital", kind="nimb", pattern=r"samb?ri+d+hi"),
    dict(sym="NIBLSTF", manager="NIMB Ace Capital", kind="nimb", pattern=r"stable"),
    dict(sym="NIBLGF", manager="NIMB Ace Capital", kind="nimb", pattern=r"growth"),
    dict(sym="MMF1", manager="NIMB Ace Capital", kind="nimb", pattern=r"mega"),
    dict(sym="NMBHF2", manager="NMB Capital", kind="nmb", scheme_id=6),
    dict(sym="NSIF2", manager="NMB Capital", kind="nmb", scheme_id=5),
    dict(sym="NBF2", manager="Nabil Investment Banking", kind="nabil", heading="Nabil Balanced Fund - II"),
    dict(sym="NBF3", manager="Nabil Investment Banking", kind="nabil", heading="Nabil Balanced Fund - III"),
    dict(sym="KEF", manager="Kumari Capital", kind="kumari", scheme_id=3),
    dict(sym="KDBY", manager="Kumari Capital", kind="kumari", scheme_id=4),
    dict(sym="KSY", manager="Kumari Capital", kind="kumari", scheme_id=2),
    dict(sym="HLICF", manager="Himalayan Investment Banker", kind="hibl",
         ss=("himalayan-investment-banker-limited" + SSP + "hli-large-cap-fund", "net-assets-value")),
    dict(sym="RSY", manager="Reliable Capital", kind=None,
         ss=("reliable-investment-and-merchant-capital-limited" + SSP + "reliable-samriddhi-yojana", "net-assets-value")),
    dict(sym="RSY2", manager="Reliable Capital", kind=None,
         ss=("reliable-investment-and-merchant-capital-limited" + SSP + "reliable-samriddhi-yojana-2", "net-assets-value")),
    dict(sym="NSY", manager="Nepal Life Capital", kind=None,
         ss=("nepal-life-capital-limited" + SSP + "nepal-life-samriddhi-lagani-yojana", "net-asset-value")),
    dict(sym="C30MF", manager="Citizens Capital", kind="citizens", investor_id=9,
         ss=("citizens-capital-limited" + SSP + "citizens-super-30-mutual-fund", "net-assets-value")),
    dict(sym="CSY", manager="Citizens Capital", kind="citizens", investor_id=19,
         ss=("citizens-capital-limited" + SSP + "citizens-santulit-yojana", "net-assets-value")),
    dict(sym="RMF1", manager="RBB Merchant Banking", kind="rbb", slug="rbb-mutual-fund-1"),
    dict(sym="RMF2", manager="RBB Merchant Banking", kind="rbb", slug="rbb-mutual-fund-2"),
    dict(sym="RBBF40", manager="RBB Merchant Banking", kind="rbb", slug="rbb-focus-40"),
    dict(sym="GSY", manager="Garima Capital", kind="garima", cat_id=3),
    dict(sym="MNMF1", manager="Muktinath Capital", kind=None,
         ss=("muktinath-capital-limited" + SSP + "muktinath-mutual-fund-1", "net-assets-value")),
    dict(sym="MNMF2", manager="Muktinath Capital", kind=None,
         ss=("muktinath-capital-limited" + SSP + "muktinath-mutual-fund-2", "net-assets-value")),
]

EXT_BY_TYPE = {"application/pdf": ".pdf", "image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def download(url, dest_stem):
    r = session.get(url, timeout=120)
    r.raise_for_status()
    ctype = r.headers.get("Content-Type", "").split(";")[0].strip().lower()
    if ctype not in EXT_BY_TYPE:
        raise ValueError(f"unexpected content type {ctype!r}")
    dest = dest_stem.with_suffix(EXT_BY_TYPE[ctype])
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(r.content)
    return dest


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", help="comma-separated symbols")
    ap.add_argument("--month", help='target month, e.g. "Kartik 2083" (default: newest found)')
    ap.add_argument("--out", type=Path, default=OUT_DIR)
    ap.add_argument("--dry-run", action="store_true", help="resolve links only")
    ap.add_argument("--no-sharesansar", action="store_true", help="never fall back to ShareSansar")
    args = ap.parse_args()

    funds = FUNDS
    if args.only:
        wanted = {s.strip().upper() for s in args.only.split(",")}
        funds = [f for f in FUNDS if f["sym"] in wanted]
        missing = wanted - {f["sym"] for f in funds}
        if missing:
            sys.exit(f"unknown symbols: {', '.join(sorted(missing))}")

    log = lambda s: print(s, flush=True)
    manifest_path = args.out / "manifest.json"
    manifest = json.loads(manifest_path.read_text("utf-8")) if manifest_path.exists() else {}

    global WANT
    if args.month:
        WANT = ym_from_text(args.month)
        if not WANT:
            sys.exit(f"can't read month {args.month!r}")

    # 1) ask each manager's own source (every report it lists)
    found = {}
    for f in funds:
        if not f["kind"]:
            continue
        try:
            found[f["sym"]] = RESOLVERS[f["kind"]](f)
        except Exception as e:  # keep going: one broken site shouldn't stop the run
            log(f"  {f['sym']:<9} official source failed: {e}")
            found[f["sym"]] = []

    # 2) decide the target month
    if WANT:
        target = WANT
    else:
        months = [newest(c)[0] for c in found.values() if newest(c)]
        target = max(months) if months else report_month_from_upload(dt.date.today())
    log(f"Target month: {month_label(target)}\n")

    # 3) per fund: official if it has the target month, else ShareSansar, else stale official
    results = []
    for f in funds:
        sym = f["sym"]
        res = pick(found.get(sym), target)
        folder = args.out / f"{target[0]}-{target[1]:02d}_{MONTHS[target[1] - 1]}"
        existing = list(folder.glob(f"{sym}.*")) if folder.exists() else []
        if existing and not args.dry_run:
            log(f"  {sym:<9} already downloaded: {existing[0].relative_to(args.out)}")
            results.append((sym, "exists"))
            continue
        if (not res or res[0] < target) and not args.no_sharesansar and f.get("ss"):
            ss = sharesansar(f, target, log)
            if ss:
                res = ss
        if not res:
            log(f"  {sym:<9} NOT FOUND for {month_label(target)}")
            results.append((sym, "not found"))
            continue
        ym, url, source = res
        stale = ym != target
        tag = f"{month_label(ym)}{' (OLDER than target)' if stale else ''}"
        if args.dry_run:
            log(f"  {sym:<9} {tag:<28} {source.split(' ')[0]:<12} {url}")
            results.append((sym, "stale" if stale else "ok"))
            continue
        dest_folder = args.out / f"{ym[0]}-{ym[1]:02d}_{MONTHS[ym[1] - 1]}"
        try:
            dest = download(url, dest_folder / sym)
        except Exception as e:
            # e.g. Global IME answers 403 for every month but the latest: try ShareSansar instead
            ss = None
            if source == "official" and not args.no_sharesansar and f.get("ss"):
                log(f"  {sym:<9} official download failed ({e}); trying ShareSansar")
                ss = sharesansar(f, ym, log)
            try:
                if not ss:
                    raise e
                ym, url, source = ss
                dest = download(url, dest_folder / sym)
            except Exception as e2:
                log(f"  {sym:<9} download failed ({url}): {e2}")
                results.append((sym, "failed"))
                continue
        manifest.setdefault(sym, {})[month_label(ym)] = {
            "url": url, "source": source, "file": str(dest.relative_to(args.out)).replace("\\", "/"),
            "manager": f["manager"], "downloaded": dt.datetime.now().isoformat(timespec="seconds")}
        log(f"  {sym:<9} {tag:<28} -> {dest.relative_to(args.out)}")
        results.append((sym, "stale" if stale else "ok"))

    if not args.dry_run:
        args.out.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), "utf-8")

    counts = {}
    for _, s in results:
        counts[s] = counts.get(s, 0) + 1
    log("\nSummary: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))
    bad = [s for s, st in results if st in ("not found", "failed", "stale")]
    if bad:
        log("Check: " + ", ".join(bad))


if __name__ == "__main__":
    main()
