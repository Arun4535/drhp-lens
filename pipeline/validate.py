import json
import re
from pathlib import Path
from typing import Optional

try:
    import pymupdf as fitz
except ImportError:
    import fitz

_NUM_TOKEN_RE = re.compile(
    r"(?<!\w)\(?[+-]?(?:\d{1,3}(?:,\d{2,3})+|\d+)(?:\.\d+)?\)?(?!\w)"
)

_LITIGATION_PARTIES = (
    ("company", "Company", ("company", "issuer")),
    ("promoter", "Promoters", ("promoter",)),
    ("directors", "Directors", ("director",)),
    ("subsidiary", "Subsidiaries", ("subsidiar",)),
    ("group_companies", "Group Companies", ("group compan", "group entit")),
)


def _parse_number_token(token: str) -> Optional[float]:
    s = token.strip()
    negative = s.startswith("(") and s.endswith(")")
    if negative:
        s = s[1:-1].strip()
    s = s.replace(",", "")
    try:
        val = float(s)
        return -val if negative else val
    except ValueError:
        return None


def _extract_numbers(text: str) -> list[float]:
    nums: list[float] = []
    for match in _NUM_TOKEN_RE.findall(text):
        parsed = _parse_number_token(match)
        if parsed is not None:
            nums.append(parsed)
    return nums


def _detect_unit_multipliers(page_text: str) -> list[float]:
    """Return Cr -> page-unit multipliers inferred from unit headers on the cited page."""
    lower = page_text.lower()
    mults: list[float] = []
    if re.search(r"\bcrores?\b|\bcr\.?\b", lower):
        mults.append(1.0)
    if re.search(r"\bmillions?\b|\bmn\.?\b", lower):
        mults.append(10.0)
    if re.search(r"\blakhs?\b|\blacs?\b", lower):
        mults.append(100.0)
    return mults if mults else [1.0, 10.0, 100.0]


def _matches_amount(
    expected_cr: float,
    candidates: list[float],
    multipliers: list[float],
    raw_window_text: str = "",
) -> bool:
    if expected_cr == 0.0:
        if any(abs(c) < 1e-6 for c in candidates):
            return True
        return bool(re.search(r"(?:^|\s)(?:-|—|nil)(?:\s|$)", raw_window_text, re.IGNORECASE))

    for mult in multipliers:
        target = expected_cr * mult
        tol = max(0.05, abs(target) * 0.005)
        for cand in candidates:
            if abs(cand - target) <= tol:
                return True
    return False


def _normalize_fy_to_end_year(fy_label: str) -> Optional[int]:
    s = str(fy_label or "").strip()
    m_range = re.search(r"(20\d{2})\s*[-/]\s*(\d{2,4})", s)
    if m_range:
        end_part = m_range.group(2)
        return int(end_part) if len(end_part) == 4 else 2000 + int(end_part)
    m_four = re.search(r"(20\d{2})", s)
    if m_four:
        return int(m_four.group(1))
    m_two = re.search(r"(?:fy|9m|h1|h2|q[1-4])\s*['\-]?\s*(\d{2})\b", s, re.IGNORECASE)
    if m_two:
        return 2000 + int(m_two.group(1))
    return None


def _page_mentions_year(page_text: str, end_year: int) -> bool:
    yy = str(end_year)[2:]
    prev_yy = str(end_year - 1)[2:]
    patterns = [
        rf"\b{end_year}\b",
        rf"\bfy\s*['\-]?\s*{yy}\b",
        rf"\b20{prev_yy}\s*[-/]\s*(?:20)?{yy}\b",
    ]
    return any(re.search(p, page_text, re.IGNORECASE) for p in patterns)


def _extract_year_columns(lines: list[str]) -> list[int]:
    """Detect ordered fiscal year column headers if a table header line lists >= 2 years."""
    best_cols: list[int] = []
    for line in lines[:35]:
        tokens = re.findall(
            r"(?:fy\s*['\-]?\s*\d{2,4}|20\d{2}\s*[-/]\s*\d{2,4}|20\d{2})",
            line,
            flags=re.IGNORECASE,
        )
        years = [y for t in tokens if (y := _normalize_fy_to_end_year(t)) is not None]
        if len(years) >= 2 and len(years) > len(best_cols):
            best_cols = years
    return best_cols


def _verify_row_amount(
    page_text: str,
    amount_cr: float,
    row_keywords: tuple[str, ...],
    fiscal_year: Optional[str] = None,
) -> tuple[bool, str]:
    lines = [ln.strip() for ln in page_text.splitlines() if ln.strip()]
    multipliers = _detect_unit_multipliers(page_text)
    target_year = _normalize_fy_to_end_year(fiscal_year) if fiscal_year else None

    if target_year is not None and not _page_mentions_year(page_text, target_year):
        return False, f"cited page does not mention fiscal year {fiscal_year}"

    year_cols = _extract_year_columns(lines) if target_year is not None else []
    matched_row_indices: list[int] = []

    for idx, line in enumerate(lines):
        combined = f"{line} {lines[idx + 1]}" if idx + 1 < len(lines) else line
        combined_lower = combined.lower()
        if any(kw in combined_lower for kw in row_keywords):
            matched_row_indices.append(idx)

    if not matched_row_indices:
        return False, f"row label {row_keywords[0]!r} not found on cited page"

    for idx in matched_row_indices:
        line_nums = _extract_numbers(lines[idx])
        if (
            target_year is not None
            and year_cols
            and target_year in year_cols
            and len(line_nums) == len(year_cols)
        ):
            col_val = line_nums[year_cols.index(target_year)]
            if _matches_amount(amount_cr, [col_val], multipliers, lines[idx]):
                return True, ""
            continue

        if line_nums:
            if _matches_amount(amount_cr, line_nums, multipliers, lines[idx]):
                return True, ""
            continue

        win_end = min(len(lines), idx + 4)
        window_text = " ".join(lines[idx:win_end])
        window_nums = _extract_numbers(window_text)
        if _matches_amount(amount_cr, window_nums, multipliers, window_text):
            return True, ""

    yr_note = f" for {fiscal_year}" if fiscal_year else ""
    return False, f"value {amount_cr} Cr not verified in row {row_keywords[0]!r}{yr_note}"


def _verify_integer_near_keywords(
    page_text: str,
    expected_int: int,
    keywords: tuple[str, ...],
) -> bool:
    lines = [ln.strip() for ln in page_text.splitlines() if ln.strip()]
    for idx, line in enumerate(lines):
        if any(kw in line.lower() for kw in keywords):
            window_text = " ".join(lines[idx : min(len(lines), idx + 4)])
            if expected_int == 0 and re.search(r"(?:^|\s)(?:-|—|nil)(?:\s|$)", window_text, re.IGNORECASE):
                return True
            for num in _extract_numbers(window_text):
                if abs(num - expected_int) < 1e-6:
                    return True
    return False


def _verify_balance_sheet_borrowing(
    page_text: str,
    amount_cr: float,
    kind: str,
    fiscal_year: Optional[str],
) -> tuple[bool, str]:
    """Verify non-current or current borrowings on an Ind AS Restated Balance Sheet page."""
    lines = [ln.strip() for ln in page_text.splitlines() if ln.strip()]
    multipliers = _detect_unit_multipliers(page_text)
    target_year = _normalize_fy_to_end_year(fiscal_year) if fiscal_year else None

    if target_year is not None and not _page_mentions_year(page_text, target_year):
        return False, f"cited balance sheet page does not mention fiscal year {fiscal_year}"

    year_cols = _extract_year_columns(lines) if target_year is not None else []
    active_section: Optional[str] = None
    candidate_indices: list[int] = []

    for idx, line in enumerate(lines):
        lower = line.lower()
        if "non-current liabilities" in lower or "non current liabilities" in lower:
            active_section = "non_current"
        elif "current liabilities" in lower and "non-current" not in lower and "non current" not in lower:
            active_section = "current"
        elif re.match(r"^(?:i+\.\s*)?assets\b", lower):
            active_section = None

        if kind == "non_current":
            is_explicit = any(
                kw in lower
                for kw in (
                    "non-current borrowings",
                    "non current borrowings",
                    "long-term borrowings",
                    "long term borrowings",
                )
            )
            is_scoped = (
                active_section == "non_current"
                and "borrowings" in lower
                and "total" not in lower
            )
        else:
            is_explicit = (
                any(
                    kw in lower
                    for kw in (
                        "current borrowings",
                        "short-term borrowings",
                        "short term borrowings",
                    )
                )
                and "non-current" not in lower
                and "non current" not in lower
            )
            is_scoped = (
                active_section == "current"
                and "borrowings" in lower
                and "total" not in lower
            )

        if is_explicit or is_scoped:
            candidate_indices.append(idx)

    if not candidate_indices:
        return False, f"{kind} borrowings row not found on cited balance sheet page"

    for idx in candidate_indices:
        line_nums = _extract_numbers(lines[idx])
        if (
            target_year is not None
            and year_cols
            and target_year in year_cols
            and len(line_nums) == len(year_cols)
        ):
            col_val = line_nums[year_cols.index(target_year)]
            if _matches_amount(amount_cr, [col_val], multipliers, lines[idx]):
                return True, ""
            continue

        if line_nums:
            if _matches_amount(amount_cr, line_nums, multipliers, lines[idx]):
                return True, ""
            continue

        window_text = " ".join(lines[idx : min(len(lines), idx + 4)])
        if _matches_amount(amount_cr, _extract_numbers(window_text), multipliers, window_text):
            return True, ""

    yr_note = f" for {fiscal_year}" if fiscal_year else ""
    return False, f"{kind} borrowings {amount_cr} Cr not verified on balance sheet{yr_note}"


def _party_stems_for_label(label: str) -> tuple[str, ...]:
    low = label.strip().lower()
    for _key, _canonical, stems in _LITIGATION_PARTIES:
        if any(st in low for st in stems):
            return stems
    return (low,)


def _litigation_has_extracted_figures(lit: dict) -> bool:
    if lit.get("total_amount_involved_cr") is not None:
        return True
    for key, _canonical, _stems in _LITIGATION_PARTIES:
        if lit.get(f"{key}_cases_count") is not None or lit.get(f"{key}_amount_cr") is not None:
            return True
    return False


def validate_report_consistency(report: dict) -> list[str]:
    """Validate internal arithmetic and structural invariants without needing the source PDF."""
    errors: list[str] = []
    if not report.get("slug") or not report.get("company_name"):
        errors.append("missing required slug or company_name")

    for fin in report.get("financials") or []:
        fy = fin.get("fiscal_year")
        nc_debt = fin.get("non_current_borrowings_cr")
        cur_debt = fin.get("current_borrowings_cr")
        tot_debt = fin.get("total_debt_cr")

        if any(v is not None for v in (nc_debt, cur_debt, tot_debt)):
            if nc_debt is None or cur_debt is None or tot_debt is None:
                errors.append(
                    f"financials[{fy}].total_debt_cr: requires non_current_borrowings_cr, "
                    "current_borrowings_cr, and total_debt_cr from restated balance sheet"
                )
            else:
                expected_total = round(float(nc_debt) + float(cur_debt), 2)
                if abs(float(tot_debt) - expected_total) > 0.02:
                    errors.append(
                        f"financials[{fy}].total_debt_cr: {tot_debt} != "
                        f"non_current ({nc_debt}) + current ({cur_debt}) = {expected_total}"
                    )

    lit = report.get("litigation") or {}
    if _litigation_has_extracted_figures(lit):
        parties_covered = [str(p).strip() for p in (lit.get("parties_covered") or []) if str(p).strip()]
        if not parties_covered:
            errors.append(
                "litigation.parties_covered: must specify which parties the litigation totals cover"
            )
        else:
            covered_lower = " ".join(p.lower() for p in parties_covered)
            for key, canonical, stems in _LITIGATION_PARTIES:
                cnt = lit.get(f"{key}_cases_count")
                amt = lit.get(f"{key}_amount_cr")
                if (cnt is not None and cnt > 0) or (amt is not None and amt > 0):
                    if not any(st in covered_lower for st in stems):
                        errors.append(
                            f"litigation.parties_covered: missing '{canonical}' despite extracted figures"
                        )

        party_amounts = [
            float(lit[f"{key}_amount_cr"])
            for key, _canonical, _stems in _LITIGATION_PARTIES
            if lit.get(f"{key}_amount_cr") is not None
        ]
        if len(party_amounts) >= 2 and lit.get("total_amount_involved_cr") is not None:
            expected_lit_total = round(sum(party_amounts), 2)
            actual_lit_total = float(lit["total_amount_involved_cr"])
            if abs(actual_lit_total - expected_lit_total) > 0.05:
                errors.append(
                    f"litigation.total_amount_involved_cr: {actual_lit_total} != "
                    f"sum of party amounts ({expected_lit_total})"
                )

    return errors


def validate_report(report: dict, pdf_path: str | Path) -> list[str]:
    """Verify every non-null extracted figure against its cited PDF page, row, and year."""
    errors: list[str] = validate_report_consistency(report)
    pdf_path = Path(pdf_path)
    if not pdf_path.exists():
        return [*errors, f"Source PDF missing: {pdf_path}"]

    with fitz.open(pdf_path) as doc:
        total_pages = len(doc)
        page_cache: dict[int, str] = {}

        def get_page_text(page_num: Optional[int], field_label: str) -> Optional[str]:
            if not isinstance(page_num, int) or page_num < 1 or page_num > total_pages:
                errors.append(f"{field_label}: invalid source_page {page_num} (1..{total_pages})")
                return None
            if page_num not in page_cache:
                page_cache[page_num] = doc[page_num - 1].get_text("text")
            return page_cache[page_num]

        issue = report.get("issue_structure") or {}
        issue_text = get_page_text(issue.get("source_page"), "issue_structure")
        if issue_text is not None:
            if issue.get("fresh_issue_cr") is not None:
                ok, reason = _verify_row_amount(
                    issue_text, float(issue["fresh_issue_cr"]), ("fresh issue", "fresh offer")
                )
                if not ok:
                    errors.append(f"issue_structure.fresh_issue_cr: {reason}")
            if issue.get("ofs_cr") is not None:
                ok, reason = _verify_row_amount(
                    issue_text, float(issue["ofs_cr"]), ("offer for sale", "ofs")
                )
                if not ok:
                    errors.append(f"issue_structure.ofs_cr: {reason}")
            if issue.get("ofs_shares") is not None:
                if not _verify_integer_near_keywords(
                    issue_text, int(issue["ofs_shares"]), ("offer for sale", "equity shares", "ofs")
                ):
                    errors.append(
                        f"issue_structure.ofs_shares: {issue['ofs_shares']} not found near OFS row"
                    )

        fin_checks = (
            ("revenue_cr", ("revenue from operations", "total income", "total revenue", "revenue")),
            (
                "pat_cr",
                (
                    "profit after tax",
                    "profit for the period",
                    "profit for the year",
                    "restated profit",
                    "loss for the period",
                    "loss for the year",
                    "net profit",
                    "pat",
                ),
            ),
        )
        for fin in report.get("financials") or []:
            fy = fin.get("fiscal_year")
            fin_text = get_page_text(fin.get("source_page"), f"financials[{fy}]")
            if fin_text is not None:
                for field_name, keywords in fin_checks:
                    val = fin.get(field_name)
                    if val is None:
                        continue
                    ok, reason = _verify_row_amount(fin_text, float(val), keywords, fiscal_year=fy)
                    if not ok:
                        errors.append(f"financials[{fy}].{field_name}: {reason}")

            nc_debt = fin.get("non_current_borrowings_cr")
            cur_debt = fin.get("current_borrowings_cr")
            tot_debt = fin.get("total_debt_cr")

            if nc_debt is not None and cur_debt is not None and tot_debt is not None:
                bs_page = fin.get("balance_sheet_page") or fin.get("source_page")
                bs_text = get_page_text(bs_page, f"financials[{fy}].balance_sheet")
                if bs_text is not None:
                    ok_nc, reason_nc = _verify_balance_sheet_borrowing(
                        bs_text, float(nc_debt), "non_current", fy
                    )
                    if not ok_nc:
                        errors.append(f"financials[{fy}].non_current_borrowings_cr: {reason_nc}")
                    ok_cur, reason_cur = _verify_balance_sheet_borrowing(
                        bs_text, float(cur_debt), "current", fy
                    )
                    if not ok_cur:
                        errors.append(f"financials[{fy}].current_borrowings_cr: {reason_cur}")

        lit = report.get("litigation") or {}
        if _litigation_has_extracted_figures(lit):
            lit_text = get_page_text(lit.get("source_page"), "litigation")
            if lit_text is not None:
                lit_lower = lit_text.lower()
                if not any(kw in lit_lower for kw in ("litigation", "proceedings", "disputes", "legal")):
                    errors.append("litigation.source_page: cited page does not contain litigation table")

                for party_label in lit.get("parties_covered") or []:
                    stems = _party_stems_for_label(str(party_label))
                    if not any(st in lit_lower for st in stems):
                        errors.append(
                            f"litigation.parties_covered: party '{party_label}' not found on cited page"
                        )

                for key, _canonical, stems in _LITIGATION_PARTIES:
                    cnt = lit.get(f"{key}_cases_count")
                    if cnt is not None:
                        if not _verify_integer_near_keywords(lit_text, int(cnt), stems):
                            errors.append(
                                f"litigation.{key}_cases_count: {cnt} not verified in {key} row"
                            )
                    amt = lit.get(f"{key}_amount_cr")
                    if amt is not None:
                        ok_amt, reason_amt = _verify_row_amount(lit_text, float(amt), stems)
                        if not ok_amt:
                            errors.append(f"litigation.{key}_amount_cr: {reason_amt}")

                if lit.get("total_amount_involved_cr") is not None:
                    ok, reason = _verify_row_amount(
                        lit_text,
                        float(lit["total_amount_involved_cr"]),
                        ("total", "aggregate", "total amount", "quantifiable amount", "grand total"),
                    )
                    if not ok:
                        errors.append(f"litigation.total_amount_involved_cr: {reason}")

    return list(dict.fromkeys(errors))


def save_or_reject_report(
    report: dict,
    pdf_path: str | Path,
    data_dir: Path = Path("data"),
) -> Path:
    """
    Write a verified report to data/<slug>.json (removing any prior rejected file), or
    quarantine failures in data/rejected/<slug>.json (removing any stale published file).
    """
    slug = report["slug"]
    out_path = data_dir / f"{slug}.json"
    rejected_dir = data_dir / "rejected"
    rejected_path = rejected_dir / f"{slug}.json"

    errors = validate_report(report, pdf_path)
    if errors:
        rejected_dir.mkdir(parents=True, exist_ok=True)
        rejected_payload = {**report, "validation_errors": errors}
        rejected_path.write_text(json.dumps(rejected_payload, indent=2), encoding="utf-8")
        out_path.unlink(missing_ok=True)
        return rejected_path

    data_dir.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    rejected_path.unlink(missing_ok=True)
    return out_path