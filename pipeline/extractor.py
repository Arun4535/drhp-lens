import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

import fitz  # PyMuPDF
import httpx
from pydantic import ValidationError

from pipeline.schema import DRHPReport

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"

DEFAULT_FREE_MODELS = [
    "nvidia/nemotron-3.5-super-vl:free",
    "nvidia/nemotron-3.5-lightning:free",
    "google/gemma-3-27b-it:free",
    "meta-llama/llama-3.3-70b-instruct:free",
    "qwen/qwen-2.5-72b-instruct:free",
]

SECTION_PATTERNS = {
    "THE_OFFER": re.compile(r"\b(?:the\s+offer|the\s+issue|terms\s+of\s+the\s+offer)\b", re.IGNORECASE),
    "OBJECTS_OF_OFFER": re.compile(r"\bobjects\s+of\s+the\s+(?:offer|issue)\b", re.IGNORECASE),
    "BASIS_FOR_ISSUE_PRICE": re.compile(
        r"\bbasis\s+for\s+(?:the\s+)?(?:offer|issue)\s+price\b", re.IGNORECASE
    ),
    "RISK_FACTORS": re.compile(r"\b(?:internal\s+)?risk\s+factors\b", re.IGNORECASE),
    "FINANCIAL_SUMMARY": re.compile(
        r"\b(?:summary\s+of\s+restated|restated\s+(?:consolidated\s+)?financial|financial\s+information)\b",
        re.IGNORECASE,
    ),
    "LITIGATION": re.compile(
        r"\boutstanding\s+litigation\s+and\s+material\s+developments\b", re.IGNORECASE
    ),
}

SECTION_WINDOW_PAGES = {
    "THE_OFFER": 4,
    "OBJECTS_OF_OFFER": 5,
    "BASIS_FOR_ISSUE_PRICE": 6,
    "RISK_FACTORS": 8,
    "FINANCIAL_SUMMARY": 6,
    "LITIGATION": 5,
}


def detect_section_pages(doc: fitz.Document) -> dict[str, int]:
    """
    1. Check embedded PDF bookmarks (doc.get_toc()).
    2. Scan early Table of Contents pages (pages 2-20) for chapter titles + page numbers.
    3. Fall back to scanning body page headers.
    """
    total_pages = len(doc)
    detected: dict[str, int] = {}

    # 1. Embedded PDF bookmarks / outline
    try:
        for _level, title, page_num in doc.get_toc():
            if not (2 <= page_num <= total_pages):
                continue
            for sec_name, pattern in SECTION_PATTERNS.items():
                if sec_name not in detected and pattern.search(title):
                    detected[sec_name] = page_num
    except Exception:
        pass

    # 2. Early Table of Contents pages (pages 2-20)
    toc_scan_limit = min(total_pages, 20)
    for page_idx in range(1, toc_scan_limit):
        if len(detected) == len(SECTION_PATTERNS):
            break
        text = doc[page_idx].get_text("text")
        for line in text.splitlines():
            clean_line = " ".join(line.split())
            page_match = re.search(r"(\d{1,4})\s*$", clean_line)
            if not page_match:
                continue
            target_pg = int(page_match.group(1))
            if target_pg < 2 or target_pg > total_pages:
                continue
            for sec_name, pattern in SECTION_PATTERNS.items():
                if sec_name not in detected and pattern.search(clean_line):
                    detected[sec_name] = target_pg

    # 3. Body page header fallback
    for sec_name, pattern in SECTION_PATTERNS.items():
        if sec_name in detected:
            continue
        for page_idx in range(2, total_pages):
            lines = doc[page_idx].get_text("text").splitlines()[:15]
            header_block = " ".join(" ".join(lines).split())
            if pattern.search(header_block):
                detected[sec_name] = page_idx + 1
                break

    return detected


def build_sliced_context(doc: fitz.Document, max_chars: int = 115_000) -> str:
    """Assemble targeted page excerpts tagged with explicit [PAGE N] markers."""
    total_pages = len(doc)
    detected = detect_section_pages(doc)
    print(f"Detected section start pages: {detected}")

    pages_to_include: set[int] = set()
    for p in range(1, min(total_pages + 1, 5)):
        pages_to_include.add(p)

    for sec_name, window in SECTION_WINDOW_PAGES.items():
        start_pg = detected.get(sec_name)
        if not start_pg:
            print(f"Warning: Could not locate section {sec_name}")
            continue
        for p in range(start_pg, min(total_pages + 1, start_pg + window)):
            pages_to_include.add(p)

    if len(pages_to_include) <= 4 and total_pages > 4:
        for p in range(1, min(total_pages + 1, 25)):
            pages_to_include.add(p)

    ordered_pages = sorted(pages_to_include)
    chunks: list[str] = []
    used_chars = 0
    included_count = 0

    for pg in ordered_pages:
        raw_text = doc[pg - 1].get_text("text").strip()
        if not raw_text:
            continue
        block = f"\n--- [PAGE {pg}] ---\n{raw_text}\n"
        if used_chars + len(block) > max_chars:
            break
        chunks.append(block)
        used_chars += len(block)
        included_count += 1

    est_tokens = used_chars // 4
    print(f"Sliced {included_count}/{total_pages} pages (~{est_tokens:,} estimated tokens)")
    return "".join(chunks)


def _strip_json_fences(raw: str) -> str:
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned.strip()


def _get_models_list() -> list[str]:
    env_models = os.getenv("OPENROUTER_MODELS", "").strip()
    if env_models:
        return [m.strip() for m in env_models.split(",") if m.strip()]
    return DEFAULT_FREE_MODELS


def extract_drhp_report(
    pdf_path: str | Path,
    slug: str,
    filing_type: str = "DRHP",
    board: str = "Mainboard",
    company_name: str | None = None,
) -> DRHPReport:
    """Slice key sections from a SEBI DRHP/RHP PDF and extract structured JSON via OpenRouter."""
    api_key = os.getenv("OPENROUTER_API_KEY")
    if not api_key:
        raise RuntimeError("OPENROUTER_API_KEY environment variable is not set.")

    pdf_path = Path(pdf_path)
    doc = fitz.open(pdf_path)
    print(f"Opened {pdf_path} ({len(doc)} pages)")
    context_text = build_sliced_context(doc)
    doc.close()

    schema_json = json.dumps(DRHPReport.model_json_schema(), indent=2)
    system_prompt = (
        "You are a precision Indian SEBI IPO filing parser. Extract strictly factual data "
        "from the provided DRHP/RHP page excerpts into valid JSON matching the target schema. "
        "Never guess or invent numbers—use null when a metric is not disclosed. "
        "Convert all monetary values into INR Crores (note: 10 million = 1 Crore; 1,000 lakhs = 10 Crores). "
        "Cite exact integer PDF page numbers from the [PAGE N] markers."
    )

    user_prompt = f"""Extract the IPO filing report for slug `{slug}` (filing_type: `{filing_type}`, board: `{board}`).

Extraction Rules:
1. `company_name`: Full legal company name from the cover page{f' (hint: {company_name})' if company_name else ''}.
2. `issue_structure`:
   - `fresh_issue_cr` and `ofs_cr` in INR Crores (convert from ₹ million by dividing by 10).
   - `ofs_shares`: Integer number of OFS shares if disclosed.
   - `ofs_percentage`: Percentage of total offer that is OFS (`round(ofs_cr / (fresh_issue_cr + ofs_cr) * 100, 1)` when both are known).
   - `objects_summary`: 3-6 concise bullet points of Fresh Issue objects.
3. `financials`: Restated consolidated financials for each fiscal year disclosed (e.g., FY23, FY24, FY25, 9MFY26) with `revenue_cr`, `pat_cr`, `total_debt_cr`, and `source_page`.
4. `litigation`: Total cases involving Company, Promoters, Subsidiaries, and `total_amount_involved_cr` in INR Crores.
5. `valuation`: Extract strictly from the "Basis for Issue Price" / "Basis for Offer Price" section:
   - `issue_pe_upper`: P/E ratio at the upper price band (null if loss-making or not yet priced).
   - `peer_avg_pe`, `peer_min_pe`, `peer_max_pe`: Listed industry peer P/E multiples from the peer comparison table.
   - `ronw_pct`: Return on Net Worth (%) for the latest full fiscal year.
   - `nav_per_share`: Net Asset Value per share (₹) for the latest fiscal year.
   - `source_page`: PDF page number where the valuation table appears.
6. `top_risk_factors`: Extract 6 to 10 material business/operational/regulatory risks from the Risk Factors chapter (skip generic cover-page disclaimers). Keep each `detail` strictly under 400 characters.

Target JSON Schema:
{schema_json}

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
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                },
                timeout=120,
            )
            if resp.status_code != 200:
                print(f"HTTP {resp.status_code} on {model}: {resp.text[:250]}")
                continue

            data = resp.json()
            raw_content = data["choices"][0]["message"]["content"]
            parsed = json.loads(_strip_json_fences(raw_content))

            parsed["slug"] = slug
            parsed["filing_type"] = filing_type
            parsed["board"] = board
            parsed["extracted_at"] = datetime.now(timezone.utc).isoformat()

            report = DRHPReport.model_validate(parsed)
            print(f"Success with {model}! Passed Pydantic validation.")
            return report

        except ValidationError as ve:
            last_error = ve
            print(f"Pydantic validation failed on {model}:\n{ve}\nFalling back...")
        except Exception as exc:
            last_error = exc
            print(f"Extraction error on {model}: {exc}\nFalling back...")

    raise RuntimeError(f"All OpenRouter models failed for {slug}. Last error: {last_error}")