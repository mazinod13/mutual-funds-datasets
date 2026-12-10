# Mutual Fund Monthly Reports (Closed-End, NEPSE)

Latest = Kartik 2083 (checked 2026-12-09). Every report below includes stock-wise holdings.
No manager's URLs can be predicted, so get them from the listing page or API.
Text PDFs use the Preeti font (needs conversion to Unicode). "image" = scanned, needs OCR.
Mirror = ShareSansar copy (the manager's own site doesn't have it yet).
**Download all:** `python download_reports.py` (saves to `reports/<year>-<MM>_<Month>/`).
**Holdings:** `python -X utf8 extract_holdings.py` (text PDFs), `python -X utf8 ocr_holdings.py` (images) → `holdings/`. **Reconcile:** `python -X utf8 reconcile_holdings.py` vs `funda.aurasrp.com.np/api/mutual-funds/<SYM>` → `holdings_monthly.by_month["2083-07"]` (qty, amount per symbol).
**OCR fixes:** `ocr_holdings.py --make-corrections` writes `corrections/<month>.csv` from the API (applied on every run). Fine-tune: `ocr_holdings.py --harvest`, then `ocr_digits.py finetune 3`.

## Himalayan Capital
- **API:** `flowvity.himalayancapital.com/adminapi/v1/public/mf-dividend?ticker=H8020&uploadType=MUTUAL_FUND_REPORT_H8020` (same platform as Prabhu)
- **Link:** `flowvity.himalayancapital.com/adminapi/v1/files/{upload YYYY-MM-DD-hh-mm-ss-AM|PM}-{filename}`
- H8020: https://flowvity.himalayancapital.com/adminapi/v1/files/2026-12-01-12-26-35-PM-2083%20Kartik%20%20NAV_Himalayan%2080-20_FH11%20Newspaper.pdf (text PDF)

## Prabhu Capital
- **API:** `prabhucapital.com/adminapi/v1/public/mf-dividend?ticker={SYM}&uploadType=MUTUAL_FUND_REPORT_{SYM}`
- **Link:** `prabhucapital.com/adminapi/v1/files/{upload timestamp}-{Fund} - {Month} {Year} NAV Report.pdf`
- PSF: https://www.prabhucapital.com/adminapi/v1/files/2026-11-30-11-55-06-AM-Prabhu%20Select%20Fund%20-%20Kartik%202083%20NAV%20Report.pdf
- PRSF: https://www.prabhucapital.com/adminapi/v1/files/2026-11-30-11-56-28-AM-Prabhu%20Smart%20Fund%20-%20Kartik%202083%20NAV%20Report.pdf

## Sanima Capital
- **API:** `sanima.capital/frontapi/en/documents/4?page=N`, newest first. Match the symbol at the start of the title.
- **Link:** `sanima.capital/public/uploads/{filename-prefix}-{random no}.pdf`
- SLCF: https://www.sanima.capital/public/uploads/slcf-nav-k-469005142.pdf
- SAGF: https://www.sanima.capital/public/uploads/sagf-nav-k-106738817.pdf
- SAEF2: https://www.sanima.capital/public/uploads/saef-ii-na-1544160716.pdf

## Global IME Capital
- **API:** `globalimecapital.com/api/v1/public/mutual-funds/{slug}?year=2083&type=monthly`
- **Link:** `globalimecapital.com/api/storage/assets/mutualfundnav/{id}/{random hash}.pdf|jpg`. Older files return 403; the script then falls back to ShareSansar.
- GBIMESY2: https://globalimecapital.com/api/storage/assets/mutualfundnav/1068/Yn1N0lOlXXmtes7ET08D74CYEW8wvwPKfwGjRroV.pdf
- GIBF1: https://globalimecapital.com/api/storage/assets/mutualfundnav/1069/ZXvtTGsJDCt1TQyzcJDYWPXvK593rACuDqMa5iBY.pdf

## Siddhartha Capital
- **List:** siddharthacapital.com/scheme-reports/annual-monthly-reports/ (plain HTML, link text "{SYM} {MONTH} {YEAR}")
- **Link:** `wp-content/uploads/{upload YYYY}/{MM}/{free-text slug}.pdf`
- SEF: https://www.siddharthacapital.com/wp-content/uploads/2026/11/2083-kartik-siddhartha-equity-fund-fh11.pdf
- SEF2: https://www.siddharthacapital.com/wp-content/uploads/2026/11/siddhartha-equity-2-kartik.pdf
- SIGS2: https://www.siddharthacapital.com/wp-content/uploads/2026/12/2083-kartik-nav-sigs-2.pdf
- SIGS3: https://www.siddharthacapital.com/wp-content/uploads/2026/11/2083-kartik-nav-sigs-3-fh11.pdf

## LS (Laxmi Sunrise) Capital
- **API:** `lscapital.com.np/frontapi/en/reportContent?page=N&categoryid=1`. The site only goes up to Ashwin 2083.
- **Link:** `lscapital.com.np/site_uploads/{filename-prefix}-{random no}.pdf|jpg`
- LVF2: https://content.sharesansar.com/photos/shares/announcement/1796144624-LVF2.jpg (mirror)
- SFEF: https://content.sharesansar.com/photos/shares/announcement/1796144686-SFEF.jpg (mirror)
- SBCF: https://content.sharesansar.com/photos/shares/announcement/1796144705-SBCF.jpg (mirror)
- SFMF: https://content.sharesansar.com/photos/shares/announcement/1796144669-SFMF.jpg (mirror)
- LUK: https://content.sharesansar.com/photos/shares/announcement/1796144602-LUK.jpg (mirror)
- LSH12: https://content.sharesansar.com/photos/shares/announcement/1796144642-LHS12.jpg (mirror)

## Machhapuchchhre Capital (MCL)
- **API:** `mcl.com.np/api/v1/public/mutual-funds/{slug}?type=monthly`
- **Link:** `mcl.com.np/api/storage/assets/mutualfundnav/{id}/{random token}.pdf`
- MBLEF: https://mcl.com.np/api/storage/assets/mutualfundnav/460/qdACalrwG2IH7iFPooBAcMkTG7Xd60srO13f2baF.pdf (image)

## NIC Asia Capital
- **List:** nicasiacapital.com/reports/nav-reports/{scheme-slug} (HTML). `curl` gets 403.
- **Link:** `nicasiacapital.com/storage/financial-report/{upload unix ts}_{free-text title}.pdf`
- NICGF2: https://www.nicasiacapital.com/storage/financial-report/1795762554_2083%20Kartik_NIC%20Asia%20Growth%20Fund%202%20%20NAV_FH11.pdf
- NICBF: https://www.nicasiacapital.com/storage/financial-report/1795762270_2083%20Kartik%20%20NAV_%20NIC%20Asia%20Balance%20Fund_FH11.pdf
- NICEF: https://www.nicasiacapital.com/storage/financial-report/1795762508_2083%20Kartik%20NIC%20Asia%20Equity%20Opportunity%20Fund.pdf (image)
- NICFC: https://www.nicasiacapital.com/storage/financial-report/1795762308_2083%20Kartik%20%20NAV_NIC%20Asia%20Flexi%20Cap.pdf (image)
- NICSF: https://www.nicasiacapital.com/storage/financial-report/1795762372_2083%20Kartik%20NAV_%20NIC%20Asia%20Select%2030_FH11.pdf

## NIMB Ace Capital (formerly NIBL Ace, now also runs Mega)
- **List:** nimbacecapital.com/services/mutual-funds/nav-{scheme}/. The table loads via admin-ajax and needs a nonce from the page. Easier: `nimbacecapital.com/wp-json/wp/v2/media?search={name}`.
- **Link:** `wp-content/uploads/{upload YYYY}/{MM}/{free-text}.pdf`
- NIBSF2: https://nimbacecapital.com/wp-content/uploads/2026/12/2083-Kartik-NAV_NIBL-Sambriddhil-Fund-2_FH11-1.pdf
- NIBLSTF: https://nimbacecapital.com/wp-content/uploads/2026/12/NIBL-Stable-fund_kartik-4x27-1.pdf (image)
- NIBLGF: https://nimbacecapital.com/wp-content/uploads/2026/12/NIBL-Growth-fund-Kartik-4x28-1.pdf (image)
- MMF1: https://nimbacecapital.com/wp-content/uploads/2026/12/Mega-Mutual-Kartik-4x26-1.pdf

## NMB Capital
- **API:** `nmbcl.com.np/frontapi/en/getMutualFund?schemeId={6=NMBHF2, 5=NSIF2}&year={AD}&type=monthly`
- **Link:** `nmbcl.com.np/site_uploads/{filename-prefix}-{random no}.pdf`
- NMBHF2: https://www.nmbcl.com.np/site_uploads/nmbhf2-mon-499019139.pdf (image)
- NSIF2: https://www.nmbcl.com.np/site_uploads/nsif2-mont-116822563.pdf (image)

## Nabil Investment Banking
- **List:** nabilinvest.com.np/reports/nav-reports/ (plain HTML)
- **Link:** `wp-content/uploads/{upload YYYY}/{MM}/2083-{Month}_{Scheme}_FH11.pdf` (typos are common)
- NBF2: https://nabilinvest.com.np/wp-content/uploads/2026/12/2083-Kartik_Nabil-Balance-Fund-2_FH11.pdf
- NBF3: https://nabilinvest.com.np/wp-content/uploads/2026/12/2083-Kartik_Nabil-Balanced-Fund-3_FH11.pdf

## Kumari Capital
- **API:** `api-web.kumaricapital.com/items/navs?filter[scheme][_eq]={3=KEF, 4=KDBY, 2=KSY}&filter[frequency][_eq]=monthly&sort=-date_ad&limit=1`. The file ID is in `monthly_nav_doc`.
- **Link:** `api-web.kumaricapital.com/assets/{uuid}`
- KEF: https://api-web.kumaricapital.com/assets/c39e557c-f645-4c6b-8ccb-fa91ca8935d9 (image)
- KDBY: https://api-web.kumaricapital.com/assets/5335243c-6019-40b3-925a-282ba1b7ba66 (image)
- KSY: https://api-web.kumaricapital.com/assets/28bdf0a1-674c-4999-9893-14e18250c674

## Himalayan Investment Banker (HIBL)
- **List:** himalayaninvest.com/himalayan-large-cap-fund-nav (links in `data-image`). The site only goes up to Bhadra 2083.
- **Link:** `himalayaninvest.com/images/nav/{BS year} {Month}_HLI Large Cap_....jpg`
- HLICF: https://content.sharesansar.com/photos/shares/announcement/1795575110-hli.png (mirror)

## Reliable Capital
- The manager doesn't publish monthly reports on its site, so ShareSansar is the only source.
- RSY: https://content.sharesansar.com/photos/shares/announcement/1796144397-RSY.jpg (mirror)
- RSY2: https://content.sharesansar.com/photos/shares/announcement/1796086272-rsy2.jpg (mirror)

## Nepal Life Capital
- The site has weekly NAV only, so ShareSansar is the only source.
- NSY: https://content.sharesansar.com/photos/shares/announcement/1795916621-nsy.jpg (mirror)

## Citizens Capital (formerly CBIL)
- **API:** `citizenscapital.com.np/frontapi/en/investors?type=1`. The site only goes up to Bhadra 2083.
- **Link:** `citizenscapital.com.np/site_uploads/{filename-prefix}-{random no}.pdf`
- C30MF: https://content.sharesansar.com/photos/shares/announcement/1796106421-c30.jpg (mirror)
- CSY: https://content.sharesansar.com/photos/shares/announcement/1796106443-santu.jpg (mirror)

## RBB Merchant Banking
- **API:** `api.rbbmbl.com.np/api/getSchemeNavs?fund={slug}&type=monthly`. Each row is labelled with its BS month.
- **Link:** `api.rbbmbl.com.np/storage/mutual_fund_navs/{random hex}.pdf`
- RMF1: https://api.rbbmbl.com.np/storage/mutual_fund_navs/f048079a1d6eb95a913a403b5b4265df445b45e099488cb4e6bf.pdf
- RMF2: https://api.rbbmbl.com.np/storage/mutual_fund_navs/a1c8dd7ec30d9eea58750815c7bdedb275ef59c547073ea29fd9.pdf (image)
- RBBF40: https://api.rbbmbl.com.np/storage/mutual_fund_navs/3e4d3bd3a87d7fe78120b13084f0f04a01c648d57c1d3e0b719b.pdf

## Garima Capital
- **API:** `garimacapital.com/nav/category-data/3`, at `tables.monthly.data[]`
- **Link:** `garimacapital.com/storage/nav_files/{unix ts}_{uniqid}.pdf|jpg`, or `/nav/download/{row id}`
- GSY: https://garimacapital.com/storage/nav_files/1796097057_6b0e44215f297.pdf (image)

## Muktinath Capital
- The site has monthly NAV numbers only, no files, so ShareSansar is the only source.
- MNMF1: https://content.sharesansar.com/photos/shares/announcement/1795752586-mnmf1.jpg (mirror)
- MNMF2: https://content.sharesansar.com/photos/shares/announcement/1795752631-mnmf2.jpg (mirror)

## ShareSansar mirror
- **Page:** `sharesansar.com/announcementdetail/{manager}-has-published-{scheme}-net-asset(s)-value-nav-till-{month}-{BS year}-{post date}`
- **File:** the page's `og:image`, named `content.sharesansar.com/photos/shares/announcement/{unix ts}-{name}.jpg`

## Open-end (skip)
PSIS, SFF, SSIS, SLK, MSIP, ELIS, NADDF, NIBLSF, NI31, NFCF, NMBSBFE, KSLY, CSBY, GSYA

## Watch
- NMB50: matured, refund under way.
- Not yet listed: C50MF, KEF2, NGF, NMBFC, MBLGF, PVF, GSIP, SSF, REF, JSLY, HDBY, MMF2 (unverified)
