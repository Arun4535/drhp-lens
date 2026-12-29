import argparse
import inspect
import json
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, unquote, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

# SEBI Public Issues listing pages: smid=11 is RHP, smid=10 is DRHP
SEBI_LISTING_META = {
    "RHP": {
        "smid": "11",
        "url": "https://www.sebi.gov.in/sebiweb/home/HomeAction.do?doListing=yes&sid=3&ssid=15&smid=11",
    },
    "DRHP": {
        "smid": "10",
        "url": "https://www.sebi.gov.in/sebiweb/home/HomeAction.do?doListing=yes&sid=3&ssid=15&smid=10",
    },
}

SEBI_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

SKIP_DOC_KEYWORDS = (
    "addendum",
    "corrigendum",
    "price band",
    "pre-issue advertisement",
    "post-issue advertisement",
    "basis of allotment",
)

FILING_SUFFIX_PATTERN = re.compile(
    r"\s*[-–—]\s*(draft\s+red\s+herring\s+prospectus|red\s+herring\s+prospectus|"
    r"red\s+abridged\s+prospectus|abridged\s+prospectus|drhp|rhp|prospectus).*$",
    flags=re.IGNORECASE,
)


def make_slug(raw_title: str) -> str:
    """Produce the exact same slug format as exchange_ipo_sync.py so App.jsx auto-links them."""
    without_doc = FILING_SUFFIX_PATTERN.sub("", raw_title).strip()
    cleaned = re.sub(r"\b(limited|ltd|india|private|pvt)\b", "", without_doc, flags=re.IGNORECASE)
    return re.sub(r"[^a-z0-9]+", "-", cleaned.lower()).strip("-")[:60]


def clean_search_term(company_name: str) -> str:
    """Extract core brand words for SEBI's sText search box."""
    short = re.sub(r"\b(limited|ltd|india|private|pvt)\b", "", company_name, flags=re.IGNORECASE)
    words = [w for w in re.sub(r"[^a-zA-Z0-9\s]", " ", short).split() if len(w) > 1]
    return " ".join(words[:3]) if words else company_name


def load_existing_reports(data_dir: Path = Path("data")) -> dict[str, str]:
    """Return {slug: filing_type} for reports with real extracted financials."""
    existing = {}
    for path in data_dir.glob("*.json"):
        if path.name == "market_feed.json":
            continue
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
            financials = doc.get("financials") or []
            has_real_financials = any(
                f.get("revenue_cr") is not None or f.get("pat_cr") is not None
                for f in financials
            )
            if doc.get("slug") and has_real_financials:
                existing[doc["slug"]] = str(doc.get("filing_type") or "DRHP").upper()
        except Exception:
            continue
    return existing


def load_active_market_targets(feed_path: Path = Path("data/market_feed.json")) -> dict[str, dict]:
    """Load Open & Upcoming IPOs from market_feed.json keyed by slug."""
    if not feed_path.exists():
        return {}
    try:
        feed = json.loads(feed_path.read_text(encoding="utf-8"))
        targets = {}
        for ipo in feed.get("ipos", []):
            status = ipo.get("status")
            if status in ("Open", "Upcoming") and ipo.get("slug"):
                targets[ipo["slug"]] = {
                    "company_name": ipo["company_name"],
                    "status": status,
                    "board": ipo.get("board", "Mainboard"),
                    "prefix": "-".join(ipo["slug"].split("-")[:2]),
                }
        return targets
    except Exception as e:
        print(f"[Warning] Could not read {feed_path}: {e}")
        return {}


def match_active_target(sebi_slug: str, active_targets: dict[str, dict]) -> dict | None:
    """Match a SEBI filing slug against Open/Upcoming market_feed targets."""
    if sebi_slug in active_targets:
        return active_targets[sebi_slug]
    prefix = "-".join(sebi_slug.split("-")[:2])
    if len(prefix) >= 4:
        for target in active_targets.values():
            if target["prefix"] == prefix or sebi_slug.startswith(target["prefix"]):
                return target
    return None


def parse_sebi_date(date_str: str) -> datetime | None:
    for fmt in ("%b %d, %Y", "%d %b, %Y", "%d-%b-%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(date_str.strip(), fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def parse_sebi_table(html: str, base_url: str, filing_type: str) -> list[dict]:
    """Extract filing rows from a single SEBI listing HTML response."""
    soup = BeautifulSoup(html, "html.parser")
    rows_out = []
    for tr in soup.select("table tbody tr"):
        cols = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
        links = tr.find_all("a", href=True)
        if len(cols) < 2 or not links:
            continue

        chosen_link = links[0]
        for a in links:
            txt = a.get_text(" ", strip=True).lower()
            if "abridged" not in txt:
                chosen_link = a
                break

        title = chosen_link.get_text(" ", strip=True)
        title_lower = title.lower()
        if any(w in title_lower for w in SKIP_DOC_KEYWORDS):
            continue

        rows_out.append({
            "title": title,
            "slug": make_slug(title),
            "filing_type": filing_type,
            "is_abridged": "abridged" in title_lower,
            "filed_date": cols[0],
            "filed_dt": parse_sebi_date(cols[0]),
            "detail_url": urljoin(base_url, chosen_link["href"]),
        })
    return rows_out


def fetch_sebi_candidates(
    active_targets: dict[str, dict],
    lookback_days: int = 14,
    max_pages: int = 3,
) -> list[dict]:
    """
    1. Crawl up to `max_pages` (default 3) of SEBI RHP and DRHP listings.
    2. For Mainboard Open/Upcoming IPOs not yet matched, run a polite server-side `sText` search.
    """
    cutoff = datetime.now(timezone.utc) - timedelta(days=lookback_days)
    seen_urls: set[str] = set()
    candidates: list[dict] = []
    waf_blocked = False

    with httpx.Client(headers=SEBI_HEADERS, timeout=25, follow_redirects=True) as client:
        for filing_type, meta in SEBI_LISTING_META.items():
            if waf_blocked:
                break
            base_url = meta["url"]
            for page in range(1, max_pages + 1):
                try:
                    if page == 1:
                        resp = client.get(base_url)
                    else:
                        resp = client.post(
                            base_url,
                            headers={"Referer": base_url, "Origin": "https://www.sebi.gov.in"},
                            data={
                                "nextValue": str(page),
                                "next": "n",
                                "doListing": "yes",
                                "sid": "3",
                                "ssid": "15",
                                "smid": meta["smid"],
                            },
                        )
                    if resp.status_code in (403, 530):
                        print(f"[SEBI Warning] WAF blocked ({resp.status_code}); stopping further SEBI queries.")
                        waf_blocked = True
                        break
                    resp.raise_for_status()
                    page_rows = parse_sebi_table(resp.text, base_url, filing_type)
                    if not page_rows:
                        break

                    oldest_on_page = None
                    for row in page_rows:
                        if row["detail_url"] not in seen_urls:
                            seen_urls.add(row["detail_url"])
                            candidates.append(row)
                        if row["filed_dt"]:
                            oldest_on_page = row["filed_dt"]

                    if oldest_on_page and oldest_on_page < cutoff:
                        break
                except Exception as e:
                    print(f"[SEBI Warning] {filing_type} page {page} failed: {e}")
                    break
                time.sleep(1.2)

        matched_slugs = {
            c["slug"] for c in candidates if match_active_target(c["slug"], active_targets)
        }
        missing_mainboard = [
            t
            for slug, t in active_targets.items()
            if slug not in matched_slugs and t.get("board") == "Mainboard"
        ]

        for target in missing_mainboard:
            if waf_blocked:
                break
            query_text = clean_search_term(target["company_name"])
            for filing_type, meta in SEBI_LISTING_META.items():
                if waf_blocked:
                    break
                base_url = meta["url"]
                try:
                    resp = client.post(
                        base_url,
                        headers={"Referer": base_url, "Origin": "https://www.sebi.gov.in"},
                        data={
                            "sText": query_text,
                            "doListing": "yes",
                            "sid": "3",
                            "ssid": "15",
                            "smid": meta["smid"],
                        },
                    )
                    if resp.status_code in (403, 530):
                        print(f"[SEBI Warning] WAF blocked ({resp.status_code}); stopping further SEBI searches.")
                        waf_blocked = True
                        break
                    resp.raise_for_status()
                    for row in parse_sebi_table(resp.text, base_url, filing_type):
                        if row["detail_url"] not in seen_urls:
                            seen_urls.add(row["detail_url"])
                            candidates.append(row)
                except Exception as e:
                    print(f"[SEBI Warning] Search '{query_text}' ({filing_type}) failed: {e}")
                time.sleep(1.5)

    return candidates


def prioritize_filings(
    candidates: list[dict],
    active_targets: dict[str, dict],
    existing_reports: dict[str, str],
    general_days: int = 14,
) -> list[dict]:
    """
    Order candidates so Open & Upcoming IPOs run first, preferring full RHP/DRHP over Abridged Prospectus.
    """
    general_cutoff = datetime.now(timezone.utc) - timedelta(days=general_days)
    best_per_slug: dict[str, dict] = {}

    for item in candidates:
        slug = item["slug"]
        filing_type = item["filing_type"]
        existing_type = existing_reports.get(slug)

        if existing_type == "RHP":
            continue
        if existing_type == "DRHP" and filing_type == "DRHP":
            continue

        matched = match_active_target(slug, active_targets)
        filed_dt = item.get("filed_dt")

        if matched:
            tier = 0 if matched["status"] == "Open" else 1
            item["board"] = matched["board"]
            item["active_status"] = matched["status"]
        else:
            if filed_dt and filed_dt < general_cutoff:
                continue
            tier = 2 if filing_type == "RHP" else 3
            item["board"] = "Mainboard"
            item["active_status"] = None

        type_rank = 0 if filing_type == "RHP" else 1
        doc_rank = 1 if item.get("is_abridged") else 0
        item["_sort_key"] = (tier, type_rank, doc_rank)

        prev = best_per_slug.get(slug)
        if prev is None or item["_sort_key"] < prev["_sort_key"]:
            best_per_slug[slug] = item

    return sorted(best_per_slug.values(), key=lambda x: x["_sort_key"])


def resolve_and_download_pdf(detail_url: str, slug: str, out_dir: Path = Path("raw_pdfs")) -> Path | None:
    """Open the SEBI filing detail page, prefer full RHP (/attachdocs/) over Abridged (/commondocs/), and download it."""
    out_dir.mkdir(exist_ok=True)
    pdf_path = out_dir / f"{slug}.pdf"

    with httpx.Client(headers=SEBI_HEADERS, timeout=60, follow_redirects=True) as client:
        resp = client.get(detail_url)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")

        pdf_candidates = []
        seen_pdfs = set()
        for tag in soup.find_all(["iframe", "embed", "a"]):
            src = tag.get("src") or tag.get("href") or ""
            if ".pdf" not in src.lower():
                continue
            full_src = urljoin(detail_url, src)
            parsed = urlparse(full_src)
            file_param = parse_qs(parsed.query).get("file")
            candidate_url = urljoin(detail_url, file_param[0]) if file_param else full_src
            if candidate_url in seen_pdfs:
                continue
            seen_pdfs.add(candidate_url)

            decoded = unquote(f"{tag.get_text(' ', strip=True)} {candidate_url}").lower()
            is_abridged = (
                "abridged" in decoded
                or bool(re.search(r"[\s_-]ap[\s_.-]", decoded))
                or "/commondocs/" in decoded
            )
            pdf_candidates.append((is_abridged, candidate_url))

        if not pdf_candidates:
            print(f"    [Warning] No PDF link found on {detail_url}")
            return None

        pdf_candidates.sort(key=lambda x: x[0])
        print(f"    Found {len(pdf_candidates)} PDF link(s); selected full_doc={not pdf_candidates[0][0]}")
        pdf_url = pdf_candidates[0][1]

        print(f"    Downloading PDF: {pdf_url}")
        with client.stream("GET", pdf_url) as pdf_resp:
            pdf_resp.raise_for_status()
            with pdf_path.open("wb") as f:
                for chunk in pdf_resp.iter_bytes(chunk_size=65536):
                    f.write(chunk)

    return pdf_path


def run_extractor(pdf_path: Path, item: dict) -> dict | None:
    """Auto-detect and invoke the PDF extraction function in pipeline.extractor."""
    from pipeline import extractor

    local_funcs = [
        (name, fn)
        for name, fn in inspect.getmembers(extractor, inspect.isfunction)
        if fn.__module__ == extractor.__name__ and not name.startswith("_")
    ]

    target_fn = None
    for name, fn in local_funcs:
        params = list(inspect.signature(fn).parameters.values())
        if not params:
            continue
        first_name = params[0].name.lower()
        if any(k in first_name for k in ("pdf", "path", "file", "doc")):
            target_fn = fn
            break

    if target_fn is None:
        available = [name for name, _ in local_funcs]
        raise RuntimeError(
            f"No PDF extraction function found in pipeline/extractor.py. Available functions: {available}"
        )

    sig = inspect.signature(target_fn)
    has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
    kwargs = {}
    if "slug" in sig.parameters or has_var_kw:
        kwargs["slug"] = item["slug"]
    if "filing_type" in sig.parameters or has_var_kw:
        kwargs["filing_type"] = item["filing_type"]
    if "board" in sig.parameters or has_var_kw:
        kwargs["board"] = item["board"]
    if "company_name" in sig.parameters or has_var_kw:
        kwargs["company_name"] = item["title"]

    result = target_fn(pdf_path, **kwargs)
    if hasattr(result, "model_dump"):
        return result.model_dump()
    if isinstance(result, dict):
        return result
    return None


def main():
    parser = argparse.ArgumentParser(description="Crawl and extract SEBI RHP/DRHP filings")
    parser.add_argument("--days", type=int, default=14, help="Lookback days for non-active filings")
    parser.add_argument("--max-pages", type=int, default=3, help="Max SEBI index pages to scan (out of 199)")
    parser.add_argument("--limit", type=int, default=5, help="Max filings to extract per run")
    parser.add_argument(
        "--active-only",
        action="store_true",
        help="Only extract filings matching Open or Upcoming IPOs in market_feed.json",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="List prioritized filings without downloading PDFs or calling OpenRouter",
    )
    args = parser.parse_args()

    active_targets = load_active_market_targets()
    existing_reports = load_existing_reports()
    print(f"Loaded {len(active_targets)} Open/Upcoming targets from market_feed.json")

    raw_candidates = fetch_sebi_candidates(
        active_targets=active_targets,
        lookback_days=args.days,
        max_pages=args.max_pages,
    )
    queue = prioritize_filings(
        raw_candidates,
        active_targets,
        existing_reports,
        general_days=args.days,
    )

    if args.active_only:
        queue = [q for q in queue if q.get("active_status") in ("Open", "Upcoming")]

    print(f"Prioritized queue: {len(queue)} filings (processing up to {args.limit})")
    for item in queue[: args.limit]:
        tag = (
            f"[{item['active_status']} {item['filing_type']}]"
            if item.get("active_status")
            else f"[{item['filing_type']}]"
        )
        print(f" -> {tag} {item['title']} (slug={item['slug']})")

        if args.dry_run:
            continue

        pdf_path = resolve_and_download_pdf(item["detail_url"], item["slug"])
        if not pdf_path:
            continue

        report_dict = run_extractor(pdf_path, item)
        if report_dict:
            report_dict["slug"] = item["slug"]
            report_dict["filing_type"] = item["filing_type"]
            report_dict["board"] = item["board"]
            out_file = Path("data") / f"{item['slug']}.json"
            out_file.write_text(json.dumps(report_dict, indent=2), encoding="utf-8")
            print(f"    Saved {out_file}")


if __name__ == "__main__":
    main()