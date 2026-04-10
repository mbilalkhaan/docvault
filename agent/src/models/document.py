from pydantic import BaseModel, Field, field_validator
from typing import Optional
from datetime import date, datetime


class DocumentMetadata(BaseModel):
    """Structured metadata extracted from a document by the vision model."""
    category: str = Field(description="Top-level category, e.g. Medical")
    subcategory: Optional[str] = Field(default=None, description="Subcategory, e.g. Vision & Eye Care")
    document_date: Optional[date] = Field(default=None)
    vendor: Optional[str] = Field(default=None)
    total_amount: Optional[float] = Field(default=None)
    expiration_date: Optional[date] = Field(default=None)
    summary: str = Field(default="", description="One-sentence description")
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    suggested_filename: str = Field(default="", description="e.g. 2024-03-15_Lenscrafters_Vision-Exam_245.pdf")
    suggested_path: str = Field(default="", description="e.g. Medical/Vision & Eye Care/2024/")
    model_used: Optional[str] = Field(default=None, description="Which model classified this document")

    @field_validator("expiration_date", "document_date", mode="before")
    @classmethod
    def parse_date_flexible(cls, v):
        if v in ("null", "None", "none", "", None):
            return None
        if isinstance(v, date):
            return v
        s = str(v).strip()
        # Try common date formats the LLM might return
        for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%d/%m/%Y", "%Y/%m/%d", "%m-%d-%Y", "%B %d, %Y", "%b %d, %Y"):
            try:
                return datetime.strptime(s, fmt).date()
            except ValueError:
                continue
        return None

    @field_validator("subcategory", "vendor", mode="before")
    @classmethod
    def parse_null_str_fields(cls, v):
        if v in ("null", "None", "none"):
            return None
        return v

    @field_validator("total_amount", mode="before")
    @classmethod
    def parse_null_amount(cls, v):
        if v in ("null", "None", "none", "", None):
            return None
        if isinstance(v, (int, float)):
            return v
        s = str(v).strip().replace(",", "")
        # Strip currency symbols
        for sym in ("$", "€", "£", "¥", "CHF", "USD", "CAD", "GBP"):
            s = s.replace(sym, "")
        s = s.strip()
        if not s:
            return None
        try:
            return float(s)
        except ValueError:
            return None
