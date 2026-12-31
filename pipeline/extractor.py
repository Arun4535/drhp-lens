import json
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

try:
    import pymupdf as fitz
except ImportError:
    import fitz

import httpx
from pydantic import ValidationError

from pipeline.schema import DRHPReport

logger = logging.getLogger(__name__)


def _load_dotenv() -> None:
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

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
OPENROUTER_MODELS_URL = "https://openrouter.ai/api/v1/models"

DEFAULT_FREE_MODELS = [
    "particle-ai/particle-1:free",
    "nvidia/nemotron-3.5-lightning:free",
    "google/gemma-4-31b-it:free",
    "google/gemma-4-26b-a4b-it:free",
    "nvidia/nemotron-3.5-super-vl:free",
    "z-ai/glm-5.3:free",
    "openrouter/free",
]

SECTION_PATTERNS = {
    "THE_OFFER": re.compile(r"\b(?:the\s+offer|the\s+issue|terms\s+of\s+the\s+offer)\b", re.IGNORECASE),
    "SUMMARY_FINANCIALS": re.compile(
        r"\bsummary\s+of\s+(?:restated\s+)?financial", re.IGNORECASE
    ),
    "OBJECTS_OF_OFFER": re.compile(r"\bobjects\s+of\s+the\s+(?:offer|issue)\b", re.IGNORECASE),
    "BASIS_FOR_ISSUE_PRICE": re.compile(
        r"\bbasis\s+for\s+(?:the\s+)?(?:offer|issue)\s+price\b", re.IGNORECASE
    ),
    "RISK_FACTORS": re.compile(r"\b(?:internal\s+)?risk\s+factors\b", re.IGNORECASE),
    "RESTATED_FINANCIALS": re.compile(
        r"\brestated\s+(?:consolidated\s+)?financial\s+(?:information|statements)\b",
        re.IGNORECASE,
    ),
    "LITIGATION": re.compile(
        r"\b(?:outstanding\s+litigation\s+and\s+material\s+developments|summary\s+of\s+outstanding\s+litigation|legal\s+and\s+other\s+information)\b",
        re.IGNORECASE,
    ),
}

SECTION_WINDOW_PAGES = {
    "THE_OFFER": 7,
    "SUMMARY_FINANCIALS": 5,
    "OBJECTS_OF_OFFER": 6,
    "BASIS_FOR_ISSUE_PRICE": 7,
    "RISK_FACTORS": 5,
    "RESTATED_FINANCIALS": 8,
    "LITIGATION": 8,
}

# Dedicated character budget weights per section (sum = 1.00) so verbose early chapters
# cannot starve Restated Financials or Litigation.
SECTION_BUDGET_WEIGHTS = {
    "COVER": 0.05,
    "THE_OFFER": 0.13,
    "SUMMARY_FINANCIALS": 0.11,
    "OBJECTS_OF_OFFER": 0.10,
    "BASIS_FOR_ISSUE_PRICE": 0.14,
    "RISK_FACTORS": 0.12,
    "RESTATED_FINANCIALS": 0.21,
    "LITIGATION": 0.14,
}

COMPACT_OUTPUT_TEMPLATE = """{
  "company_name": "FULL LEGAL NAME OF COMPANY",
  "issue_structure": {
    "fresh_issue_cr": 120.79,
    "ofs_cr": 29.64,
    "ofs_shares": 5200000,
    "ofs_percentage": 19.7,
    "objects_summary": ["Repayment of borrowings", "Capital expenditure", "General corporate purposes"],
    "source_page": 1
  },
  "financials": [
    {"fiscal_year": "FY24", "revenue_cr": 410.5, "pat_cr": 18.2, "non_current_borrowings_cr": 45.0, "current_borrowings_cr": 20.0, "total_debt_cr": 65.0, "source_page": 1, "balance_sheet_page": 1},
    {"fiscal_year": "FY25", "revenue_cr": 512.0, "pat_cr": 25.4, "non_current_borrowings_cr": 50.1, "current_borrowings_cr": 22.0, "total_debt_cr": 72.1, "source_page": 1, "balance_sheet_page": 1},
    {"fiscal_year": "FY26", "revenue_cr": 620.3, "pat_cr": 32.8, "non_current_borrowings_cr": 48.5, "current_borrowings_cr": 22.0, "total_debt_cr": 70.5, "source_page": 1, "balance_sheet_page": 1}
  ],
  "litigation": {
    "parties_covered": ["Company", "Promoters", "Directors", "Subsidiaries"],
    "coverage_note": "Covers litigation involving the Company, Promoters, Directors, and Subsidiaries per summary table",
    "company_cases_count": 4,
    "promoter_cases_count": 2,
    "directors_cases_count": 1,
    "subsidiary_cases_count": 0,
    "group_companies_cases_count": null,
    "company_amount_cr": 8.20,
    "promoter_amount_cr": 3.10,
    "directors_amount_cr": 1.15,
    "subsidiary_amount_cr": null,
    "group_companies_amount_cr": null,
    "total_amount_involved_cr": 12.45,
    "source_page": 1
  },
  "valuation": {
    "issue_pe_upper": 18.5,
    "peer_avg_pe": 24.2,
    "peer_min_pe": 15.0,
    "peer_max_pe": 34.0,
    "ronw_pct": 20.02,
    "nav_per_share": 42.15,
    "source_page": 1
  },
  "top_risk_factors": [
    {
      "category": "Customer Concentration",
      "headline": "Concise risk headline",
      "detail": "Factual summary under 380 characters.",
      "source_page": 1
    }
  ]
}"""


def _is_toc_page(text: str) -> bool:
    """Return True if a front-matter page is a Table of Contents page."""
    head = text[:600].lower()
    if "table of contents" in head:
        return True
    toc_like_lines = 0
    for line in text.splitlines():
        clean = " ".join(line.split())
        if re.search(r"(?:\.{2,}|\s)\d{1,3}\s*$", clean) and not re.search(r"\d+\.\d+", clean):
            toc_like_lines += 1
    return toc_like_lines >= 6


def detect_section_pages(doc: fitz.Document) -> dict[str, int]:
    """
    Resolve 1-indexed PDF page numbers for target RHP/DRHP sections:
    1. Embedded PDF bookmarks (doc.get_toc()), which store 1-indexed PDF page numbers.
    2. Printed Table of Contents entries calibrated via printed-to-PDF page offset and
       verified against actual body page headings (never treating raw printed page numbers
       as PDF page numbers without heading verification).
    3. Body page header scan starting after the Table of Contents pages.
    """
    total_pages = len(doc)
    detected: dict[str, int] = {}

    try:
        for _level, title, page_num in doc.get_toc():
            if not (2 <= page_num <= total_pages):
                continue
            for sec_name, pattern in SECTION_PATTERNS.items():
                if sec_name not in detected and pattern.search(title):
                    detected[sec_name] = page_num
    except Exception:
        pass

    toc_scan_limit = min(total_pages, 25)
    toc_end_idx = 1
    toc_printed_hints: dict[str, int] = {}

    for page_idx in range(1, toc_scan_limit):
        text = doc[page_idx].get_text("text")
        if not _is_toc_page(text):
            continue
        toc_end_idx = page_idx + 1
        for line in text.splitlines():
            clean_line = " ".join(line.split())
            page_match = re.search(r"(?:\.{2,}|\s)(\d{1,4})\s*$", clean_line)
            if not page_match:
                continue
            printed_pg = int(page_match.group(1))
            if printed_pg < 1 or printed_pg > total_pages:
                continue
            for sec_name, pattern in SECTION_PATTERNS.items():
                if sec_name not in toc_printed_hints and pattern.search(clean_line):
                    toc_printed_hints[sec_name] = printed_pg

    body_start_page = max(toc_end_idx + 1, 2)
    learned_offsets: list[int] = []

    def _page_has_section_heading(pdf_page: int, pattern: re.Pattern) -> bool:
        if pdf_page < body_start_page or pdf_page > total_pages:
            return False
        page_text = doc[pdf_page - 1].get_text("text")
        if pdf_page <= toc_scan_limit and _is_toc_page(page_text):
            return False
        lines = page_text.splitlines()[:25]
        header_block = " ".join(" ".join(lines).split())
        return bool(pattern.search(header_block))

    for sec_name, printed_pg in toc_printed_hints.items():
        if sec_name in detected:
            continue
        pattern = SECTION_PATTERNS[sec_name]
        candidate_offsets = list(dict.fromkeys([*learned_offsets, 0, *range(1, 80), *range(-15, 0)]))
        for offset in candidate_offsets:
            cand_pdf_pg = printed_pg + offset
            if _page_has_section_heading(cand_pdf_pg, pattern):
                detected[sec_name] = cand_pdf_pg
                if offset not in learned_offsets:
                    learned_offsets.insert(0, offset)
                break

    for sec_name, pattern in SECTION_PATTERNS.items():
        if sec_name in detected:
            continue
        for pdf_pg in range(body_start_page, total_pages + 1):
            if _page_has_section_heading(pdf_pg, pattern):
                detected[sec_name] = pdf_pg
                break

    return detected


def build_sliced_context(doc: fitz.Document, max_chars: int = 92_000) -> str:
    """
    Slice key chapters with an isolated character budget per section and log any cut or
    truncated pages so early verbose chapters cannot starve later sections.
    """
    total_pages = len(doc)
    detected = detect_section_pages(doc)
    print(f"Detected section start pages: {detected}")

    sorted_starts = sorted(set(detected.values()))
    first_detected = sorted_starts[0] if sorted_starts else (total_pages + 1)

    section_pages: list[tuple[str, list[int]]] = [
        ("COVER", [p for p in range(1, min(total_pages + 1, min(4, first_detected)))])
    ]
    for sec_name, window in SECTION_WINDOW_PAGES.items():
        start_pg = detected.get(sec_name)
        if not start_pg:
            print(f"Warning: Could not locate section {sec_name}")
            continue
        next_starts = [s for s in sorted_starts if s > start_pg]
        end_bound = min(total_pages + 1, start_pg + window)
        if next_starts:
            end_bound = min(end_bound, next_starts[0])
        section_pages.append((sec_name, list(range(start_pg, end_bound))))

    if len(section_pages) == 1 and total_pages > 3:
        section_pages.append(
            ("FALLBACK_EARLY", [p for p in range(4, min(total_pages + 1, 20))])
        )

    total_weight = (
        sum(SECTION_BUDGET_WEIGHTS.get(sec_name, 0.12) for sec_name, _ in section_pages) or 1.0
    )

    selected_blocks: dict[int, str] = {}

    for sec_name, pages in section_pages:
        weight = SECTION_BUDGET_WEIGHTS.get(sec_name, 0.12)
        sec_budget = int(max_chars * (weight / total_weight))
        sec_used = 0
        cut_pages: list[int] = []
        truncated_note: Optional[str] = None

        for pg in pages:
            if pg in selected_blocks:
                continue
            raw_text = doc[pg - 1].get_text("text").strip()
            if not raw_text:
                continue

            header = f"\n--- [PAGE {pg}] ---\n"
            block = f"{header}{raw_text}\n"

            if sec_used + len(block) <= sec_budget:
                selected_blocks[pg] = block
                sec_used += len(block)
            elif sec_used == 0 and sec_budget > len(header) + 20:
                keep_chars = sec_budget - len(header) - 1
                trimmed_block = f"{header}{raw_text[:keep_chars].rstrip()}\n"
                selected_blocks[pg] = trimmed_block
                sec_used += len(trimmed_block)
                truncated_note = (
                    f"truncated page {pg} ({len(block)}->{len(trimmed_block)} chars)"
                )
            else:
                cut_pages.append(pg)

        if truncated_note or cut_pages:
            parts = [
                part
                for part in (
                    truncated_note,
                    f"cut pages {cut_pages}" if cut_pages else None,
                )
                if part
            ]
            cut_msg = f"[Budget Cut] {sec_name}: {', '.join(parts)} (budget {sec_budget:,} chars)"
            logger.warning(cut_msg)
            print(cut_msg)

    ordered_blocks = [block for _, block in sorted(selected_blocks.items())]
    used_chars = sum(len(b) for b in ordered_blocks)
    est_tokens = used_chars // 4
    print(f"Sliced {len(ordered_blocks)}/{total_pages} pages (~{est_tokens:,} estimated tokens)")
    return "".join(ordered_blocks)


def _strip_json_fences(raw: str) -> str:
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    first_brace = cleaned.find("{")
    last_brace = cleaned.rfind("}")
    if first_brace != -1 and last_brace != -1 and last_brace > first_brace:
        cleaned = cleaned[first_brace : last_brace + 1]
    return cleaned.strip()


def _discover_live_free_models() -> list[str]:
    try:
        resp = httpx.get(OPENROUTER_MODELS_URL, timeout=15)
        if resp.status_code != 200:
            return []
        models = resp.json().get("data") or []
        discovered = []
        skip_words = ("embed", "tts", "stt", "transcribe", "safety", "guard", "audio", "voice", "toolcall")
        for m in models:
            mid = str(m.get("id") or "")
            ctx = int(m.get("context_length") or 0)
            if mid.startswith("~") or not mid.endswith(":free") or ctx < 64_000:
                continue
            if any(w in mid.lower() for w in skip_words):
                continue
            discovered.append(mid)
        return discovered
    except Exception:
        return []


def _get_models_list() -> list[str]:
    env_models = os.getenv("OPENROUTER_MODELS", "").strip()
    if env_models:
        return [m.strip() for m in env_models.split(",") if m.strip()]

    ordered: list[str] = list(DEFAULT_FREE_MODELS)
    for live_id in _discover_live_free_models():
        if live_id not in ordered:
            ordered.append(live_id)
    return ordered


def _enrich_with_upper_price(parsed: dict, upper_price: float | None) -> dict:
    """Compute OFS Cr and OFS % deterministically when RHP left rupee totals as [●] placeholders."""
    issue = parsed.get("issue_structure")
    if isinstance(issue, dict):
        ofs_shares = issue.get("ofs_shares")
        if issue.get("ofs_cr") is None and ofs_shares and upper_price:
            issue["ofs_cr"] = round((float(ofs_shares) * float(upper_price)) / 1e7, 2)

        fresh_cr = issue.get("fresh_issue_cr") or 0.0
        ofs_cr = issue.get("ofs_cr")
        if issue.get("ofs_percentage") is None and ofs_cr is not None:
            total_cr = float(fresh_cr) + float(ofs_cr)
            if total_cr > 0:
                issue["ofs_percentage"] = round((float(ofs_cr) / total_cr) * 100, 1)
    return parsed


def extract_drhp_report(
    pdf_path: str | Path,
    slug: str,
    filing_type: str = "DRHP",
    board: str = "Mainboard",
    company_name: str | None = None,
    upper_price: float | None = None,
) -> DRHPReport:
    """Slice key sections from a SEBI DRHP/RHP PDF and extract structured JSON via OpenRouter."""
    _load_dotenv()
    api_key = os.getenv("OPENROUTER_API_KEY")
    if not api_key:
        raise RuntimeError(
            "OPENROUTER_API_KEY is not set. Run `set OPENROUTER_API_KEY=your_key` in CMD or add it to .env."
        )

    pdf_path = Path(pdf_path)
    doc = fitz.open(pdf_path)
    print(f"Opened {pdf_path} ({len(doc)} pages)")
    context_text = build_sliced_context(doc)
    doc.close()

    price_hint = (
        f"Known Upper Price Band from exchange filing: ₹{upper_price}. "
        f"Use ₹{upper_price} to calculate `fresh_issue_cr`, `ofs_cr` (= shares * {upper_price} / 10^7), "
        f"and `issue_pe_upper` (= {upper_price} / latest FY basic or diluted EPS) wherever the RHP has '[●]' blanks."
        if upper_price
        else ""
    )

    system_prompt = (
        "You are a precision Indian SEBI IPO filing parser. Extract strictly factual data "
        "from the provided DRHP/RHP page excerpts into valid JSON matching the template. "
        "Never guess or invent numbers—use null when a metric is not disclosed. "
        "Convert all monetary values into INR Crores (10 million = 1 Crore; 1,000 lakhs = 10 Crores). "
        "Cite exact integer PDF page numbers from the [PAGE N] markers. Output ONLY valid JSON."
    )

    user_prompt = f"""Extract the IPO filing report for `{slug}` (filing_type: `{filing_type}`, board: `{board}`).
{price_hint}

Rules:
1. `company_name`: Full legal company name from the cover page{f' (hint: {company_name})' if company_name else ''}.
2. `issue_structure`: `fresh_issue_cr` and `ofs_cr` in INR Crores (divide ₹ million by 10); integer `ofs_shares`; `ofs_percentage` = `round(ofs_cr / ((fresh_issue_cr or 0) + ofs_cr) * 100, 1)` when `ofs_cr` is known; `objects_summary` (3-6 concise bullets from Objects of the Offer, or `["100% Offer for Sale (Company receives no proceeds)"]` if pure OFS); `source_page` (integer).
3. `financials`: Restated consolidated figures for each full fiscal year disclosed (e.g. FY24, FY25, FY26) with `revenue_cr`, `pat_cr` (from Restated P&L, `source_page`), plus `non_current_borrowings_cr`, `current_borrowings_cr`, and `total_debt_cr` (= `non_current_borrowings_cr + current_borrowings_cr` from Restated Balance Sheet, `balance_sheet_page`). Leave any undisclosed value as null, never 0.
4. `litigation`: Extract ONLY from the Outstanding Litigation summary table on `source_page`: `parties_covered` (exact list of party groups covered in the summary table, e.g. `["Company", "Promoters", "Directors", "Subsidiaries"]`), `coverage_note` (one sentence stating which parties the totals cover), case counts (`company_cases_count`, `promoter_cases_count`, `directors_cases_count`, `subsidiary_cases_count`, `group_companies_cases_count`), per-party quantifiable amounts in INR Crores (`company_amount_cr`, `promoter_amount_cr`, `directors_amount_cr`, `subsidiary_amount_cr`, `group_companies_amount_cr`), and `total_amount_involved_cr` (grand total from the summary table). Leave any party not in the summary table or undisclosed value as null, never 0.
5. `valuation`: From "Basis for Issue Price" / "Basis for Offer Price": `issue_pe_upper` (at upper price band), `peer_avg_pe` (industry composite or average of listed peers), `peer_min_pe`, `peer_max_pe`, `ronw_pct` (Return on Net Worth % for latest full FY), `nav_per_share` (₹), and `source_page` (integer).
6. `top_risk_factors`: 6 to 8 material business/operational/regulatory risks from the Risk Factors chapter (skip generic cover disclaimers). Keep each `detail` under 380 characters and cite integer `source_page`.

Required JSON Structure (replace sample values with extracted figures or null):
{COMPACT_OUTPUT_TEMPLATE}

Return ONLY raw JSON (no markdown fences, no commentary).

Filing Excerpts:
{context_text}
"""

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "HTTP-Referer": "[https://drhp-lens.arunkhanchandani05.workers.dev](https://drhp-lens.arunkhanchandani05.workers.dev)",
        "X-Title": "DRHP Lens",
    }
    timeout = httpx.Timeout(connect=20.0, read=180.0, write=30.0, pool=20.0)

    last_error = None
    for model in _get_models_list():
        print(f"\nTrying model: {model} ...")
        try:
            resp = httpx.post(
                OPENROUTER_URL,
                headers=headers,
                json={
                    "model": model,
                    "temperature": 0.1,
                    "max_tokens": 8192,
                    "reasoning": {"max_tokens": 512, "exclude": True},
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                },
                timeout=timeout,
            )
            if resp.status_code != 200:
                print(f"HTTP {resp.status_code} on {model}: {resp.text[:250]}")
                continue

            data = resp.json()
            choices = data.get("choices") or []
            if not choices:
                print(f"Empty choices returned by {model}; falling back...")
                continue

            message = choices[0].get("message") or {}
            raw_content = message.get("content")
            if not raw_content or not str(raw_content).strip():
                print(f"Empty message content on {model} (reasoning exhausted tokens); falling back...")
                continue

            parsed = json.loads(_strip_json_fences(str(raw_content)))
            parsed = _enrich_with_upper_price(parsed, upper_price)

            parsed["slug"] = slug
            parsed["filing_type"] = filing_type
            parsed["board"] = board
            parsed["extracted_at"] = datetime.now(timezone.utc).isoformat()

            report = DRHPReport.model_validate(parsed)
            used_model = data.get("model") or model
            print(f"Success with {used_model}! Passed Pydantic validation.")
            return report

        except ValidationError as ve:
            last_error = ve
            print(f"Pydantic validation failed on {model}:\n{ve}\nFalling back...")
        except Exception as exc:
            last_error = exc
            print(f"Extraction error on {model}: {exc}\nFalling back...")

    raise RuntimeError(f"All OpenRouter models failed for {slug}. Last error: {last_error}")