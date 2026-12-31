import argparse
import inspect
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, unquote, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

try:
    import pymupdf as fitz
except ImportError:
    import fitz

from pipeline.validate import (
    save_or_reject_report,
    validate_report,
    validate_report_consistency,
)


def _load_dotenv() -> None:
    """Load key=value pairs from .env into os.environ if not already set."""
    env_path = Path(".env")
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val


_load_dotenv()


def _sanitize_url(raw: str) -> str:
    """Strip whitespace and unwrap accidental Markdown [label](url) formatting."""
    val = str(raw or "").strip()
    md_match = re.match(r"^\[[^\]]*\]\((https?://[^)\s]+)\)$", val)
    if md_match:
        return md_match.group(1)
    return val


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

DIRECT_RHP_FALLBACKS = {
    "transline-technologies": "https://translineindia.com/documents/ipo-documents/rhp.pdf",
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
    without_doc = FILING_SUFFIX_PATTERN.sub("", raw_title).strip()
    cleaned = re.sub(r"\b(limited|ltd|india|private|pvt)\b", "", without_doc, flags=re.IGNORECASE)
    return re.sub(r"[^a-z0-9]+", "-", cleaned.lower()).strip("-")[:60]


def clean_search_term(company_name: str) -> str:
    short = re.sub(
        r"\b(limited|ltd|india|private|pvt|technologies|industries|industry|systems|solutions)\b",
        "",
        company_name,
        flags=re.IGNORECASE,
    )
    words = [w for w in re.sub(r"[^a-zA-Z0-9\s]", " ", short).split() if len(w) > 2]
    return words[0] if words else company_name.split()[0]


def _extract_upper_price(ipo: dict) -> float | None:
    if ipo.get("issue_price") is not None:
        return float(ipo["issue_price"])
    band = str(ipo.get("price_band") or "")
    nums = [float(n.replace(",", "")) for n in re.findall(r"\d[\d,]*(?:\.\d+)?", band)]
    return max(nums) if nums else None


def get_pdf_page_count(pdf_path: Path) -> int:
    try:
        with fitz.open(pdf_path) as doc:
            return len(doc)
    except Exception:
        return 0


def load_existing_reports(
    data_dir: Path = Path("data"),
    raw_dir: Path = Path("raw_pdfs"),
) -> dict[str, str]:
    """
    Return slugs of valid published reports in data/*.json. Any invalid report found in
    data/ is moved to data/rejected/ and deleted from data/ so it is re-extracted.
    """
    existing: dict[str, str] = {}
    if not data_dir.exists():
        return existing

    for path in sorted(data_dir.glob("*.json")):
        if path.name == "market_feed.json":
            continue
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            rejected_dir = data_dir / "rejected"
            rejected_dir.mkdir(parents=True, exist_ok=True)
            rejected_path = rejected_dir / path.name
            rejected_path.write_text(
                json.dumps({"slug": path.stem, "validation_errors": [f"Corrupt JSON: {exc}"]}, indent=2),
                encoding="utf-8",
            )
            path.unlink(missing_ok=True)
            print(f"[Quarantined] Corrupt JSON in data/ moved -> {rejected_path}")
            continue

        slug = doc.get("slug") or path.stem
        financials = doc.get("financials") or []
        has_real_financials = any(
            f.get("revenue_cr") is not None or f.get("pat_cr") is not None
            for f in financials
        )

        errors = validate_report_consistency(doc)
        if not has_real_financials:
            errors.append("missing restated revenue_cr and pat_cr")

        cached_pdf = raw_dir / f"{slug}.pdf"
        if cached_pdf.exists():
            errors.extend(validate_report(doc, cached_pdf))

        errors = list(dict.fromkeys(errors))
        if errors:
            rejected_dir = data_dir / "rejected"
            rejected_dir.mkdir(parents=True, exist_ok=True)
            rejected_path = rejected_dir / path.name
            rejected_payload = {**doc, "validation_errors": errors}
            rejected_path.write_text(json.dumps(rejected_payload, indent=2), encoding="utf-8")
            path.unlink(missing_ok=True)
            print(f"[Quarantined] Invalid published report moved -> {rejected_path}")
            continue

        existing[slug] = str(doc.get("filing_type") or "DRHP").upper()

    return existing


def load_active_market_targets(feed_path: Path = Path("data/market_feed.json")) -> dict[str, dict]:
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
                    "upper_price": _extract_upper_price(ipo),
                    "prefix": "-".join(ipo["slug"].split("-")[:2]),
                }
        return targets
    except Exception as e:
        print(f"[Warning] Could not read {feed_path}: {e}")
        return {}


def load_local_cached_candidates(
    active_targets: dict[str, dict],
    raw_dir: Path = Path("raw_pdfs"),
    data_dir: Path = Path("data"),
    min_cached_pages: int = 20,
    include_all_cached: bool = False,
) -> list[dict]:
    """Detect full PDFs cached in raw_pdfs/ for active IPOs, rejected reports, or forced re-runs."""
    cached: list[dict] = []
    if not raw_dir.exists():
        return cached

    seen_slugs: set[str] = set()

    for slug, target in active_targets.items():
        pdf_path = raw_dir / f"{slug}.pdf"
        if pdf_path.exists() and get_pdf_page_count(pdf_path) > min_cached_pages:
            seen_slugs.add(slug)
            cached.append({
                "title": target["company_name"],
                "slug": slug,
                "filing_type": "RHP",
                "is_abridged": False,
                "filed_date": "",
                "filed_dt": datetime.now(timezone.utc),
                "detail_url": f"local://{pdf_path.as_posix()}",
                "board": target["board"],
                "active_status": target["status"],
                "upper_price": target.get("upper_price"),
            })

    rejected_dir = data_dir / "rejected"
    if rejected_dir.exists():
        for rej_path in sorted(rejected_dir.glob("*.json")):
            try:
                rej_doc = json.loads(rej_path.read_text(encoding="utf-8"))
            except Exception:
                rej_doc = {}
            slug = rej_doc.get("slug") or rej_path.stem
            if slug in seen_slugs:
                continue
            pdf_path = raw_dir / f"{slug}.pdf"
            if pdf_path.exists() and get_pdf_page_count(pdf_path) > min_cached_pages:
                seen_slugs.add(slug)
                cached.append({
                    "title": rej_doc.get("company_name") or slug,
                    "slug": slug,
                    "filing_type": str(rej_doc.get("filing_type") or "RHP").upper(),
                    "is_abridged": False,
                    "filed_date": "",
                    "filed_dt": datetime.now(timezone.utc),
                    "detail_url": f"local://{pdf_path.as_posix()}",
                    "board": rej_doc.get("board") or "Mainboard",
                    "active_status": None,
                    "upper_price": None,
                })

    if include_all_cached:
        for pdf_path in sorted(raw_dir.glob("*.pdf")):
            slug = pdf_path.stem
            if slug in seen_slugs:
                continue
            if get_pdf_page_count(pdf_path) <= min_cached_pages:
                continue
            existing_meta: dict = {}
            existing_file = data_dir / f"{slug}.json"
            if existing_file.exists():
                try:
                    existing_meta = json.loads(existing_file.read_text(encoding="utf-8"))
                except Exception:
                    existing_meta = {}
            seen_slugs.add(slug)
            cached.append({
                "title": existing_meta.get("company_name") or slug,
                "slug": slug,
                "filing_type": str(existing_meta.get("filing_type") or "RHP").upper(),
                "is_abridged": False,
                "filed_date": "",
                "filed_dt": datetime.now(timezone.utc),
                "detail_url": f"local://{pdf_path.as_posix()}",
                "board": existing_meta.get("board") or "Mainboard",
                "active_status": None,
                "upper_price": None,
            })

    return cached


def match_active_target(sebi_slug: str, active_targets: dict[str, dict]) -> dict | None:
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
    max_pages: int = 10,
    skip_sluggish: set[str] | None = None,
) -> list[dict]:
    cutoff = datetime.now(timezone.utc) - timedelta(days=lookback_days)
    seen_urls: set[str] = set()
    candidates: list[dict] = []
    waf_blocked = False
    skip_sluggish = skip_sluggish or set()

    with httpx.Client(
        headers=SEBI_HEADERS,
        timeout=25,
        follow_redirects=True,
        trust_env=False,
    ) as client:
        for filing_type, meta in SEBI_LISTING_META.items():
            if waf_blocked:
                break
            base_url = _sanitize_url(meta.get("url") or "")
            if not base_url.startswith(("http://", "https://")):
                print(f"[SEBI Warning] Invalid listing URL for {filing_type}: {base_url!r}")
                continue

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

        full_matched_slugs = set(skip_sluggish) | {
            c["slug"]
            for c in candidates
            if not c.get("is_abridged") and match_active_target(c["slug"], active_targets)
        }
        missing_mainboard = [
            (slug, t)
            for slug, t in active_targets.items()
            if slug not in full_matched_slugs and t.get("board") == "Mainboard"
        ]

        for slug, target in missing_mainboard:
            if not waf_blocked:
                query_text = clean_search_term(target["company_name"])
                for filing_type, meta in SEBI_LISTING_META.items():
                    if waf_blocked:
                        break
                    base_url = _sanitize_url(meta.get("url") or "")
                    if not base_url.startswith(("http://", "https://")):
                        continue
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

            still_matched = any(
                match_active_target(c["slug"], {slug: target}) for c in candidates
            )
            if not still_matched and slug in DIRECT_RHP_FALLBACKS:
                clean_fallback = _sanitize_url(DIRECT_RHP_FALLBACKS[slug])
                direct_url = f"direct_pdf://{clean_fallback}"
                if direct_url not in seen_urls:
                    seen_urls.add(direct_url)
                    candidates.append({
                        "title": target["company_name"],
                        "slug": slug,
                        "filing_type": "RHP",
                        "is_abridged": False,
                        "filed_date": "",
                        "filed_dt": datetime.now(timezone.utc),
                        "detail_url": direct_url,
                        "board": target["board"],
                        "active_status": target["status"],
                        "upper_price": target.get("upper_price"),
                    })

    return candidates


def prioritize_filings(
    candidates: list[dict],
    active_targets: dict[str, dict],
    existing_reports: dict[str, str],
    general_days: int = 14,
) -> list[dict]:
    general_cutoff = datetime.now(timezone.utc) - timedelta(days=general_days)
    per_slug_items: dict[str, list[dict]] = {}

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
            item["upper_price"] = matched.get("upper_price")
        else:
            if filed_dt and filed_dt < general_cutoff:
                continue
            tier = 2 if filing_type == "RHP" else 3
            item["board"] = item.get("board") or "Mainboard"
            item["active_status"] = None
            item["upper_price"] = None

        is_local = str(item.get("detail_url", "")).startswith("local://")
        doc_rank = 0 if is_local else (1 if item.get("is_abridged") else 0)
        type_rank = 0 if filing_type == "RHP" else 1
        item["_sort_key"] = (tier, doc_rank, type_rank)

        per_slug_items.setdefault(slug, []).append(item)

    flattened: list[dict] = []
    for slug_list in per_slug_items.values():
        slug_list.sort(key=lambda x: x["_sort_key"])
        flattened.extend(slug_list[:2])

    return sorted(flattened, key=lambda x: x["_sort_key"])


def _download_with_resume(
    client: httpx.Client,
    pdf_url: str,
    part_path: Path,
    pdf_path: Path,
    referer: str,
    max_retries: int = 4,
) -> Path:
    pdf_url = _sanitize_url(pdf_url)
    referer = _sanitize_url(referer)

    if part_path.exists():
        part_path.unlink()

    for attempt in range(1, max_retries + 1):
        existing_bytes = part_path.stat().st_size if part_path.exists() else 0
        req_headers = {"Referer": referer}
        if existing_bytes > 0:
            req_headers["Range"] = f"bytes={existing_bytes}-"
            print(f"    Resuming PDF download from {existing_bytes:,} bytes (attempt {attempt}/{max_retries})...")
        else:
            print(f"    Downloading PDF: {pdf_url}")

        try:
            with client.stream("GET", pdf_url, headers=req_headers) as pdf_resp:
                if existing_bytes > 0 and pdf_resp.status_code == 200:
                    existing_bytes = 0
                pdf_resp.raise_for_status()

                mode = "ab" if (existing_bytes > 0 and pdf_resp.status_code == 206) else "wb"
                with part_path.open(mode) as f:
                    for chunk in pdf_resp.iter_bytes(chunk_size=65536):
                        f.write(chunk)

            part_path.replace(pdf_path)
            return pdf_path

        except (httpx.RemoteProtocolError, httpx.ReadTimeout, httpx.ConnectError, httpx.TransportError) as err:
            print(f"    [Download Interrupted] Attempt {attempt}/{max_retries} failed: {err}")
            if attempt == max_retries:
                raise
            time.sleep(2.0 * attempt)

    return pdf_path


def resolve_and_download_pdf(
    detail_url: str,
    slug: str,
    out_dir: Path = Path("raw_pdfs"),
    max_retries: int = 4,
    redownload: bool = False,
    min_cached_pages: int = 20,
) -> Path | None:
    out_dir.mkdir(exist_ok=True)
    pdf_path = out_dir / f"{slug}.pdf"
    part_path = out_dir / f"{slug}.pdf.part"

    if detail_url.startswith("local://") or (
        not redownload and pdf_path.exists() and get_pdf_page_count(pdf_path) > min_cached_pages
    ):
        print(f"    Using cached full PDF: {pdf_path}")
        return pdf_path

    timeout = httpx.Timeout(connect=25.0, read=120.0, write=30.0, pool=25.0)
    with httpx.Client(
        headers=SEBI_HEADERS,
        timeout=timeout,
        follow_redirects=True,
        trust_env=False,
    ) as client:
        if detail_url.startswith("direct_pdf://"):
            direct_pdf_url = _sanitize_url(detail_url.removeprefix("direct_pdf://"))
            return _download_with_resume(
                client, direct_pdf_url, part_path, pdf_path, direct_pdf_url, max_retries
            )

        clean_detail_url = _sanitize_url(detail_url)
        if not clean_detail_url.startswith(("http://", "https://")):
            print(f"    [Warning] Skipping invalid detail URL: {clean_detail_url!r}")
            return None

        resp = client.get(clean_detail_url)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")

        pdf_candidates = []
        seen_pdfs = set()
        for tag in soup.find_all(["iframe", "embed", "a"]):
            src = tag.get("src") or tag.get("href") or ""
            if ".pdf" not in src.lower():
                continue
            full_src = urljoin(clean_detail_url, src)
            parsed = urlparse(full_src)
            file_param = parse_qs(parsed.query).get("file")
            candidate_url = urljoin(clean_detail_url, file_param[0]) if file_param else full_src
            if candidate_url in seen_pdfs:
                continue
            seen_pdfs.add(candidate_url)

            decoded_url = unquote(candidate_url).lower()
            is_abridged = (
                "/commondocs/" in decoded_url
                or "abridged" in decoded_url
                or bool(re.search(r"[\s_-]ap[\s_.-]", decoded_url))
            )
            is_attachdocs = "/attachdocs/" in decoded_url
            pdf_candidates.append((is_abridged, not is_attachdocs, candidate_url))

        if not pdf_candidates:
            print(f"    [Warning] No PDF link found on {clean_detail_url}")
            return None

        pdf_candidates.sort(key=lambda x: (x[0], x[1]))
        for idx, (is_abr, _, u) in enumerate(pdf_candidates, start=1):
            print(f"    PDF candidate {idx}: abridged={is_abr} -> {u}")
        pdf_url = pdf_candidates[0][2]

        return _download_with_resume(
            client, pdf_url, part_path, pdf_path, clean_detail_url, max_retries
        )


def run_extractor(pdf_path: Path, item: dict) -> dict | None:
    from pipeline import extractor

    target_fn = None
    for preferred_name in ("extract_drhp_report", "extract_drhp", "extract_filing", "process_pdf"):
        candidate = getattr(extractor, preferred_name, None)
        if callable(candidate):
            target_fn = candidate
            break

    if target_fn is None:
        raise RuntimeError("Could not find extract_drhp_report in pipeline/extractor.py")

    sig = inspect.signature(target_fn)
    has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
    kwargs = {}
    for key in ("slug", "filing_type", "board", "company_name", "upper_price"):
        val = item["title"] if key == "company_name" else item.get(key)
        if (key in sig.parameters or has_var_kw) and val is not None:
            kwargs[key] = val

    result = target_fn(pdf_path, **kwargs)
    if hasattr(result, "model_dump"):
        return result.model_dump()
    if isinstance(result, dict):
        return result
    return None


def run_crawl(
    days: int = 14,
    max_pages: int = 10,
    limit: int = 5,
    active_only: bool = False,
    force: bool = False,
    redownload: bool = False,
    dry_run: bool = False,
    data_dir: Path = Path("data"),
    raw_dir: Path = Path("raw_pdfs"),
    feed_path: Path = Path("data/market_feed.json"),
    min_cached_pages: int = 20,
) -> set[str]:
    active_targets = load_active_market_targets(feed_path=feed_path)
    valid_existing = load_existing_reports(data_dir=data_dir, raw_dir=raw_dir)
    existing_reports = {} if force else valid_existing
    print(f"Loaded {len(active_targets)} Open/Upcoming targets from {feed_path}")

    local_cached = (
        []
        if redownload
        else load_local_cached_candidates(
            active_targets,
            raw_dir=raw_dir,
            data_dir=data_dir,
            min_cached_pages=min_cached_pages,
            include_all_cached=force and not active_only,
        )
    )
    cached_slugs = {c["slug"] for c in local_cached}
    if local_cached:
        print(f"Found {len(local_cached)} cached full RHP PDF(s) in {raw_dir}: {sorted(cached_slugs)}")

    raw_candidates = list(local_cached)
    if not (active_only and len(cached_slugs) >= len(active_targets)):
        raw_candidates.extend(
            fetch_sebi_candidates(
                active_targets=active_targets,
                lookback_days=days,
                max_pages=max_pages,
                skip_sluggish=cached_slugs,
            )
        )

    queue = prioritize_filings(
        raw_candidates,
        active_targets,
        existing_reports,
        general_days=days,
    )

    if active_only:
        queue = [q for q in queue if q.get("active_status") in ("Open", "Upcoming")]

    slug_candidate_counts: dict[str, int] = {}
    for q in queue:
        slug_candidate_counts[q["slug"]] = slug_candidate_counts.get(q["slug"], 0) + 1

    print(f"Prioritized queue: {len(queue)} candidate(s) (processing up to {limit} unique IPOs)")
    completed_slugs: set[str] = set()
    attempted_per_slug: dict[str, int] = {}

    for item in queue:
        if len(completed_slugs) >= limit:
            break
        slug = item["slug"]
        if slug in completed_slugs:
            continue

        attempted_per_slug[slug] = attempted_per_slug.get(slug, 0) + 1
        tag = (
            f"[{item['active_status']} {item['filing_type']}]"
            if item.get("active_status")
            else f"[{item['filing_type']}]"
        )
        print(f" -> {tag} {item['title']} (slug={slug})")

        if dry_run:
            completed_slugs.add(slug)
            continue

        pdf_path = resolve_and_download_pdf(
            item["detail_url"],
            slug,
            out_dir=raw_dir,
            redownload=redownload,
            min_cached_pages=min_cached_pages,
        )
        if not pdf_path:
            continue

        page_count = get_pdf_page_count(pdf_path)
        if page_count == 0:
            print(f"    [Warning] Downloaded file for {slug} is not a valid PDF; skipping.")
            pdf_path.unlink(missing_ok=True)
            continue

        has_more_candidates = attempted_per_slug[slug] < slug_candidate_counts[slug]
        if page_count <= min_cached_pages and has_more_candidates:
            print(
                f"    Skipping {page_count}-page Abridged PDF; trying next full filing candidate for {slug}..."
            )
            continue

        report_dict = run_extractor(pdf_path, item)
        if report_dict:
            report_dict["slug"] = slug
            report_dict["filing_type"] = item["filing_type"]
            report_dict["board"] = item["board"]
            written_path = save_or_reject_report(report_dict, pdf_path, data_dir=data_dir)
            if "rejected" in written_path.parts:
                print(f"    [Rejected] Grounding check failed -> {written_path}")
            else:
                print(f"    Saved {written_path}")
                completed_slugs.add(slug)

    return completed_slugs


def main():
    parser = argparse.ArgumentParser(description="Crawl and extract SEBI RHP/DRHP filings")
    parser.add_argument("--days", type=int, default=14, help="Lookback days for non-active filings")
    parser.add_argument("--max-pages", type=int, default=10, help="Max SEBI index pages to scan (out of 199)")
    parser.add_argument("--limit", type=int, default=5, help="Max filings to extract per run")
    parser.add_argument(
        "--active-only",
        action="store_true",
        help="Only extract filings matching Open or Upcoming IPOs in market_feed.json",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-extract filings even if a report already exists in data/",
    )
    parser.add_argument(
        "--redownload",
        action="store_true",
        help="Force re-downloading PDFs even if cached in raw_pdfs/",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="List prioritized filings without downloading PDFs or calling OpenRouter",
    )
    args = parser.parse_args()

    run_crawl(
        days=args.days,
        max_pages=args.max_pages,
        limit=args.limit,
        active_only=args.active_only,
        force=args.force,
        redownload=args.redownload,
        dry_run=args.dry_run,
    )


if __name__ == "__main__":
    main()