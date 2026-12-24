import argparse
import re
import time
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from pipeline.extractor import extract_drhp_report

SEBI_BASE = "https://www.sebi.gov.in"

# SEBI Public Issues listing pages: DRHP/UDRHP (smid=10) and RHP (smid=11)
SEBI_FEEDS = {
    "RHP": "https://www.sebi.gov.in/sebiweb/home/HomeAction.do?doListing=yes&sid=3&ssid=15&smid=11",
    "DRHP": "https://www.sebi.gov.in/sebiweb/home/HomeAction.do?doListing=yes&sid=3&ssid=15&smid=10",
}

SKIP_KEYWORDS = ("addendum", "corrigendum", "abridged", "supplement")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )
}


def make_slug(title: str) -> str:
    """Turn 'Acko Technology & Services Limited - DRHP' into 'acko-technology-services'."""
    cleaned = re.split(r"[-–—]\s*(?:u?drhp|rhp|draft|red herring)", title, flags=re.IGNORECASE)[0]
    cleaned = re.sub(r"\b(limited|ltd|india|private|pvt)\b", "", cleaned, flags=re.IGNORECASE)
    slug = re.sub(r"[^a-z0-9]+", "-", cleaned.lower()).strip("-")
    return slug[:60]


def fetch_listing(url: str, default_type: str) -> list[dict]:
    """Scrape the first page of SEBI's Public Issues table."""
    resp = requests.get(url, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    items = []
    for row in soup.select("table tr"):
        cols = row.find_all("td")
        if len(cols) < 2:
            continue

        filing_date = cols[0].get_text(strip=True)
        link_tag = cols[1].find("a", href=True)
        if not link_tag:
            continue

        title = link_tag.get_text(strip=True)
        lower_title = title.lower()
        if any(kw in lower_title for kw in SKIP_KEYWORDS):
            continue

        items.append(
            {
                "title": title,
                "slug": make_slug(title),
                "filing_date": filing_date,
                "filing_type": default_type,
                "detail_url": urljoin(SEBI_BASE, link_tag["href"]),
            }
        )
    return items


def resolve_pdf_url(detail_url: str) -> str | None:
    """Open a SEBI filing page and extract the direct .pdf URL from its viewer iframe."""
    resp = requests.get(detail_url, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    # 1. SEBI usually embeds PDFs in an iframe like: /web/?file=https://www.sebi.gov.in/sebi_data/attachdocs/...pdf
    for iframe in soup.find_all("iframe", src=True):
        src = iframe["src"]
        if "file=" in src:
            qs = parse_qs(urlparse(src).query)
            if "file" in qs:
                return qs["file"][0]
        if src.lower().endswith(".pdf"):
            return urljoin(SEBI_BASE, src)

    # 2. Fallback: direct <a> link to a PDF
    for a in soup.find_all("a", href=True):
        if a["href"].lower().endswith(".pdf"):
            return urljoin(SEBI_BASE, a["href"])

    return None


def download_pdf(pdf_url: str, dest: Path) -> Path:
    """Stream a large SEBI PDF to disk without holding it all in RAM."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    with requests.get(pdf_url, headers=HEADERS, stream=True, timeout=120) as r:
        r.raise_for_status()
        with open(dest, "wb") as f:
            for chunk in r.iter_content(chunk_size=1024 * 256):
                if chunk:
                    f.write(chunk)
    return dest


def run_crawler(limit: int = 3, keep_pdf: bool = False):
    data_dir = Path("data")
    data_dir.mkdir(exist_ok=True)
    raw_dir = Path("raw_pdfs")

    processed = 0
    for filing_type, feed_url in SEBI_FEEDS.items():
        print(f"\nScanning SEBI {filing_type} filings...")
        try:
            filings = fetch_listing(feed_url, filing_type)
        except Exception as e:
            print(f"Failed to fetch {filing_type} feed: {e}")
            continue

        for item in filings:
            if processed >= limit:
                print(f"\nReached batch limit ({limit}). Stopping to stay within free LLM quota.")
                return

            out_file = data_dir / f"{item['slug']}.json"
            if out_file.exists():
                print(f"Skipping {item['slug']} (already extracted)")
                continue

            print(f"\n---> New {filing_type}: {item['title']} ({item['filing_date']})")
            pdf_url = resolve_pdf_url(item["detail_url"])
            if not pdf_url:
                print(f"  Could not find PDF link on {item['detail_url']}. Skipping.")
                continue

            pdf_path = raw_dir / f"{item['slug']}.pdf"
            try:
                print(f"  Downloading {pdf_url} ...")
                download_pdf(pdf_url, pdf_path)

                report = extract_drhp_report(str(pdf_path), item["slug"])
                report.filing_type = item["filing_type"]
                out_file.write_text(report.model_dump_json(indent=2), encoding="utf-8")
                print(f"  Saved {out_file}")
                processed += 1
            except Exception as e:
                print(f"  Failed on {item['slug']}: {e}")
            finally:
                if not keep_pdf and pdf_path.exists():
                    pdf_path.unlink()

            time.sleep(2)  # Polite delay between SEBI requests


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Auto-download and extract upcoming SEBI IPOs.")
    parser.add_argument("--limit", type=int, default=3, help="Max new IPOs to process per run")
    parser.add_argument("--keep-pdf", action="store_true", help="Keep downloaded PDFs in raw_pdfs/")
    args = parser.parse_args()

    run_crawler(limit=args.limit, keep_pdf=args.keep_pdf)