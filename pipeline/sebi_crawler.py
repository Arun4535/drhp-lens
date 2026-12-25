import argparse
import re
import time
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from pipeline.extractor import extract_drhp_report

SEBI_BASE = "https://www.sebi.gov.in"

# SEBI Public Issues listing pages: RHP (smid=11) and DRHP/UDRHP (smid=10)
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
    """Normalize a SEBI filing title into a clean URL/filename slug."""
    cleaned = re.split(
        r"[-–—]\s*(?:u?drhp|rhp|draft|red herring|prospectus)",
        title,
        flags=re.IGNORECASE,
    )[0]
    cleaned = re.sub(r"\b(limited|ltd|india|private|pvt)\b", "", cleaned, flags=re.IGNORECASE)
    slug = re.sub(r"[^a-z0-9]+", "-", cleaned.lower()).strip("-")
    return slug[:60]


def parse_sebi_date(date_str: str) -> datetime | None:
    """Parse SEBI's table date formats (e.g., 'Dec 24, 2026')."""
    for fmt in ("%b %d, %Y", "%B %d, %Y", "%d %b %Y"):
        try:
            return datetime.strptime(date_str.strip(), fmt)
        except ValueError:
            continue
    return None


def fetch_listing(url: str, default_type: str, cutoff_date: datetime) -> list[dict]:
    """Scrape SEBI's Public Issues table and keep filings within the lookback window."""
    resp = requests.get(url, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    items = []
    for row in soup.select("table tr"):
        cols = row.find_all("td")
        if len(cols) < 2:
            continue

        filing_date_str = cols[0].get_text(strip=True)
        parsed_date = parse_sebi_date(filing_date_str)
        if parsed_date and parsed_date < cutoff_date:
            continue

        link_tag = cols[1].find("a", href=True)
        if not link_tag:
            continue

        title = link_tag.get_text(strip=True)
        if any(kw in title.lower() for kw in SKIP_KEYWORDS):
            continue

        items.append(
            {
                "title": title,
                "slug": make_slug(title),
                "filing_date": filing_date_str,
                "filing_type": default_type,
                "detail_url": urljoin(SEBI_BASE, link_tag["href"]),
            }
        )
    return items


def resolve_pdf_url(detail_url: str) -> str | None:
    """Extract the direct .pdf URL from SEBI's embedded viewer iframe or link."""
    resp = requests.get(detail_url, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    for iframe in soup.find_all("iframe", src=True):
        src = iframe["src"]
        if "file=" in src:
            qs = parse_qs(urlparse(src).query)
            if "file" in qs:
                return qs["file"][0]
        if src.lower().endswith(".pdf"):
            return urljoin(SEBI_BASE, src)

    for a in soup.find_all("a", href=True):
        if a["href"].lower().endswith(".pdf"):
            return urljoin(SEBI_BASE, a["href"])

    return None


def download_pdf(pdf_url: str, dest: Path) -> Path:
    """Stream large SEBI PDFs to disk in 256 KB chunks."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    with requests.get(pdf_url, headers=HEADERS, stream=True, timeout=120) as r:
        r.raise_for_status()
        with open(dest, "wb") as f:
            for chunk in r.iter_content(chunk_size=1024 * 256):
                if chunk:
                    f.write(chunk)
    return dest


def run_crawler(days: int = 30, limit: int = 20, keep_pdf: bool = False):
    data_dir = Path("data")
    data_dir.mkdir(exist_ok=True)
    raw_dir = Path("raw_pdfs")
    cutoff_date = datetime.now() - timedelta(days=days)

    print(
        f"Fetching SEBI filings from the last {days} days "
        f"(since {cutoff_date.strftime('%b %d, %Y')})..."
    )

    processed = 0
    for filing_type, feed_url in SEBI_FEEDS.items():
        print(f"\nScanning SEBI {filing_type} filings...")
        try:
            filings = fetch_listing(feed_url, filing_type, cutoff_date)
            print(f"Found {len(filings)} {filing_type} filings in last {days} days.")
        except Exception as e:
            print(f"Failed to fetch {filing_type} feed: {e}")
            continue

        for item in filings:
            if processed >= limit:
                print(f"\nReached batch limit ({limit}). Stopping to protect free LLM quota.")
                return

            out_file = data_dir / f"{item['slug']}.json"
            if out_file.exists():
                print(f"Skipping {item['slug']} (already extracted)")
                continue

            print(
                f"\n---> [{processed + 1}/{limit}] New {filing_type}: "
                f"{item['title']} ({item['filing_date']})"
            )
            pdf_url = resolve_pdf_url(item["detail_url"])
            if not pdf_url:
                print(f"  Could not find PDF link on {item['detail_url']}. Skipping.")
                continue

            pdf_path = raw_dir / f"{item['slug']}.pdf"
            try:
                print(f"  Downloading {pdf_url} ...")
                download_pdf(pdf_url, pdf_path)

                report = extract_drhp_report(str(pdf_path), item["slug"])
                report.filing_type = item["filing_type"]  # Lock official SEBI feed type
                report.board = "Mainboard"
                out_file.write_text(report.model_dump_json(indent=2), encoding="utf-8")
                print(f"  Saved {out_file}")
                processed += 1
            except Exception as e:
                print(f"  Failed on {item['slug']}: {e}")
            finally:
                if not keep_pdf and pdf_path.exists():
                    pdf_path.unlink()

            time.sleep(4)  # Stay under OpenRouter free-tier RPM limits


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Auto-download and extract SEBI IPOs from the last N days."
    )
    parser.add_argument(
        "--days", type=int, default=30, help="Lookback window in days (default: 30)"
    )
    parser.add_argument(
        "--limit", type=int, default=20, help="Max new IPOs to process per run (default: 20)"
    )
    parser.add_argument(
        "--keep-pdf", action="store_true", help="Keep downloaded PDFs in raw_pdfs/"
    )
    args = parser.parse_args()

    run_crawler(days=args.days, limit=args.limit, keep_pdf=args.keep_pdf)