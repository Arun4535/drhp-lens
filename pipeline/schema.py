from datetime import datetime, timezone
from typing import Optional

from pydantic import BaseModel, Field, field_validator


def _collapse_ws(text: str) -> str:
    return " ".join(text.split())


def _coerce_page(val, default: int = 1) -> int:
    if val is None or val == "":
        return default
    try:
        pg = int(float(str(val).strip()))
        return pg if pg >= 1 else default
    except (ValueError, TypeError):
        return default


class IssueStructure(BaseModel):
    fresh_issue_cr: Optional[float] = Field(
        None, description="Fresh issue size in INR Crores (convert from millions by dividing by 10)"
    )
    ofs_cr: Optional[float] = Field(
        None, description="Offer for Sale (OFS) size in INR Crores if disclosed"
    )
    ofs_shares: Optional[int] = Field(
        None, description="Number of equity shares offered under OFS"
    )
    ofs_percentage: Optional[float] = Field(
        None, description="OFS share of total issue size as a percentage (0-100)"
    )
    objects_summary: list[str] = Field(
        default_factory=list,
        description="Concise bullet points summarizing Objects of the Fresh Issue",
    )
    source_page: int = Field(1, description="1-indexed PDF page number for issue structure")

    @field_validator("source_page", mode="before")
    @classmethod
    def validate_page(cls, v):
        return _coerce_page(v, 1)

    @field_validator("objects_summary", mode="before")
    @classmethod
    def coerce_objects(cls, v):
        if v is None:
            return []
        if isinstance(v, str):
            return [v]
        return [str(item) for item in v if item]


class FinancialRecord(BaseModel):
    fiscal_year: str = Field(..., description="Fiscal year label e.g. FY23, FY24, FY25, 9MFY26")
    revenue_cr: Optional[float] = Field(
        None, description="Total income or revenue from operations in INR Crores"
    )
    pat_cr: Optional[float] = Field(
        None, description="Restated Profit After Tax (PAT) in INR Crores (negative if loss)"
    )
    non_current_borrowings_cr: Optional[float] = Field(
        None, description="Non-current borrowings from Restated Balance Sheet in INR Crores"
    )
    current_borrowings_cr: Optional[float] = Field(
        None, description="Current borrowings from Restated Balance Sheet in INR Crores"
    )
    total_debt_cr: Optional[float] = Field(
        None, description="Total borrowings (non-current + current borrowings) in INR Crores"
    )
    source_page: int = Field(1, description="1-indexed PDF page number for restated financials")
    balance_sheet_page: Optional[int] = Field(
        None, description="1-indexed PDF page number for Restated Balance Sheet borrowings"
    )

    @field_validator("source_page", mode="before")
    @classmethod
    def validate_page(cls, v):
        return _coerce_page(v, 1)

    @field_validator("balance_sheet_page", mode="before")
    @classmethod
    def validate_bs_page(cls, v):
        if v is None or v == "":
            return None
        return _coerce_page(v, 1)


class LitigationSummary(BaseModel):
    parties_covered: list[str] = Field(
        default_factory=list,
        description="Explicit list of parties covered by the litigation summary table",
    )
    coverage_note: Optional[str] = Field(
        None,
        description="Concise factual note stating which parties the litigation totals cover",
    )
    company_cases_count: Optional[int] = Field(
        None, description="Total outstanding litigation cases involving the Company"
    )
    promoter_cases_count: Optional[int] = Field(
        None, description="Total outstanding litigation cases involving Promoters"
    )
    directors_cases_count: Optional[int] = Field(
        None, description="Total outstanding litigation cases involving Directors"
    )
    subsidiary_cases_count: Optional[int] = Field(
        None, description="Total outstanding litigation cases involving Subsidiaries"
    )
    group_companies_cases_count: Optional[int] = Field(
        None, description="Total outstanding litigation cases involving Group Companies"
    )
    company_amount_cr: Optional[float] = Field(
        None, description="Quantifiable amount involved for Company proceedings in INR Crores"
    )
    promoter_amount_cr: Optional[float] = Field(
        None, description="Quantifiable amount involved for Promoter proceedings in INR Crores"
    )
    directors_amount_cr: Optional[float] = Field(
        None, description="Quantifiable amount involved for Director proceedings in INR Crores"
    )
    subsidiary_amount_cr: Optional[float] = Field(
        None, description="Quantifiable amount involved for Subsidiary proceedings in INR Crores"
    )
    group_companies_amount_cr: Optional[float] = Field(
        None, description="Quantifiable amount involved for Group Companies proceedings in INR Crores"
    )
    total_amount_involved_cr: Optional[float] = Field(
        None, description="Aggregate quantifiable amount involved across proceedings in INR Crores"
    )
    source_page: int = Field(1, description="1-indexed PDF page number for litigation summary")

    @field_validator("source_page", mode="before")
    @classmethod
    def validate_page(cls, v):
        return _coerce_page(v, 1)

    @field_validator("parties_covered", mode="before")
    @classmethod
    def coerce_parties(cls, v):
        if v is None:
            return []
        if isinstance(v, str):
            return [part.strip() for part in v.replace(";", ",").split(",") if part.strip()]
        return [str(item).strip() for item in v if str(item).strip()]


class ValuationMetrics(BaseModel):
    issue_pe_upper: Optional[float] = Field(
        None,
        description="P/E ratio at the upper price band based on latest basic/diluted EPS",
    )
    peer_avg_pe: Optional[float] = Field(
        None,
        description="Industry / listed peer composite average P/E disclosed in Basis for Issue Price",
    )
    peer_min_pe: Optional[float] = Field(None, description="Lowest listed peer P/E")
    peer_max_pe: Optional[float] = Field(None, description="Highest listed peer P/E")
    ronw_pct: Optional[float] = Field(
        None,
        description="Return on Net Worth (%) for the latest full fiscal year",
    )
    nav_per_share: Optional[float] = Field(
        None,
        description="Net Asset Value per equity share (INR) for the latest fiscal year",
    )
    source_page: Optional[int] = Field(
        None,
        description="1-indexed PDF page number in Basis for Issue Price section",
    )


class RiskFactor(BaseModel):
    category: str = Field(
        ...,
        description="Short category label e.g. Customer Concentration, Regulatory, Litigation, Debt, Operations",
    )
    headline: str = Field(..., description="Concise factual headline of the disclosed risk")
    detail: str = Field(
        ...,
        max_length=450,
        description="Factual summary of the risk factor in under 420 characters",
    )
    source_page: int = Field(1, description="1-indexed PDF page number where this risk appears")

    @field_validator("source_page", mode="before")
    @classmethod
    def validate_page(cls, v):
        return _coerce_page(v, 1)

    @field_validator("detail", mode="before")
    @classmethod
    def clamp_detail_length(cls, v):
        text = _collapse_ws(str(v or ""))
        if len(text) <= 450:
            return text
        trimmed = text[:447].rsplit(" ", 1)[0]
        return f"{trimmed}..."


class DRHPReport(BaseModel):
    company_name: str
    slug: str
    filing_type: str = "DRHP"
    board: str = "Mainboard"
    extracted_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    issue_structure: IssueStructure
    financials: list[FinancialRecord] = Field(default_factory=list)
    litigation: LitigationSummary
    valuation: Optional[ValuationMetrics] = None
    top_risk_factors: list[RiskFactor] = Field(default_factory=list)
    disclaimer: str = (
        "Automated factual extraction from public SEBI filings for informational purposes only. "
        "Not SEBI-registered investment advice."
    )