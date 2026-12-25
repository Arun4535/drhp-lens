from datetime import datetime
from typing import List, Optional
from pydantic import BaseModel, Field, field_validator


BANNED_ADVISORY_TERMS = (
    "should apply",
    "must apply",
    "avoid this ipo",
    "subscribe for listing gains",
    "buy rating",
    "target price",
    "grey market",
    "gmp",
)


class FinancialYear(BaseModel):
    fiscal_year: str = Field(..., description="e.g., 'FY24', 'FY25', 'FY26'")
    revenue_cr: Optional[float] = Field(
    None,
    description="Revenue from operations (or Total Income for banks, NBFCs, and insurers) in INR Crores",
)
    pat_cr: Optional[float] = Field(None, description="Profit After Tax in INR Crores (negative if loss)")
    total_debt_cr: Optional[float] = Field(None, description="Total borrowings in INR Crores")
    source_page: int = Field(..., ge=1, description="Exact PDF page number of the restated financial table")

class CitedRiskFactor(BaseModel):
    category: str = Field(..., description="e.g., 'Litigation', 'Customer Concentration', 'Losses', 'Debt'")
    headline: str = Field(..., max_length=160, description="Short factual summary of the disclosed risk")
    detail: str = Field(..., max_length=450, description="Verbatim or strictly factual summary from the DRHP")
    source_page: int = Field(..., ge=1, description="Exact PDF page number where this risk is disclosed")

    @field_validator("headline", "detail")
    @classmethod
    def block_advisory_language(cls, value: str) -> str:
        lowered = value.lower()
        for term in BANNED_ADVISORY_TERMS:
            if term in lowered:
                raise ValueError(f"Compliance gate triggered: banned advisory term '{term}' found.")
        return value

class IssueStructure(BaseModel):
    fresh_issue_cr: Optional[float] = Field(None, ge=0)
    ofs_cr: Optional[float] = Field(None, ge=0)
    ofs_shares: Optional[int] = Field(None, ge=0, description="OFS equity share count when price band is TBA")
    ofs_percentage: Optional[float] = Field(None, ge=0, le=100)
    objects_summary: List[str] = Field(..., min_length=1)
    source_page: int = Field(..., ge=1)

class LitigationSummary(BaseModel):
    company_cases_count: Optional[int] = Field(None, ge=0)
    promoter_cases_count: Optional[int] = Field(None, ge=0)
    subsidiary_cases_count: Optional[int] = Field(None, ge=0)
    total_amount_involved_cr: Optional[float] = Field(None, ge=0, description="Combined company + subsidiary + promoter amount in INR Crores")
    source_page: int = Field(..., ge=1)

class DRHPReport(BaseModel):
    company_name: str
    slug: str = Field(..., pattern=r"^[a-z0-9-]+$", description="URL-safe identifier, e.g., 'acko-tech'")
    filing_type: str = Field(..., description="'DRHP', 'UDRHP', or 'RHP'")
    extracted_at: str = Field(default_factory=lambda: datetime.utcnow().isoformat() + "Z")
    issue_structure: IssueStructure
    financials: List[FinancialYear] = Field(..., min_length=1)
    litigation: LitigationSummary
    board: str = Field(default="Mainboard", description="'Mainboard' or 'SME'")
    top_risk_factors: List[CitedRiskFactor] = Field(..., min_length=3, max_length=10)
    disclaimer: str = Field(
        default="Automated factual extraction from public SEBI filings for informational purposes only. Not SEBI-registered investment advice."
    )