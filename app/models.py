from typing import Optional, Literal
from pydantic import BaseModel, Field

EmailCategory = Literal[
    "PRODUCT_COMPLAINT",
    "TECHNICAL_ISSUE",
    "SERVICE_REQUEST",
    "GENERAL_QUERY",
    "SALES_QUERY",
    "BILLING_QUERY",
    "SPAM / OTHER",
]

class EmailInput(BaseModel):
    message_id: str
    thread_id: Optional[str] = None
    sender_email: str
    sender_name: Optional[str] = None
    subject: str = ""
    body: str
    received_at: Optional[str] = None
    attachment_metadata: list[dict] = Field(default_factory=list)

class AIAnalysis(BaseModel):
    category: EmailCategory
    is_ticket: bool
    customer_email: Optional[str] = None
    customer_name: Optional[str] = None
    company_name: Optional[str] = None
    product_name: Optional[str] = None
    model: Optional[str] = None
    site: Optional[str] = None
    issue_summary: Optional[str] = None
    issue_description: Optional[str] = None
    issue_category: Optional[str] = None
    priority: Optional[str] = None
    confidence_score: float = Field(ge=0, le=1)

class ProcessingResult(BaseModel):
    message_id: str
    action: str
    ai: AIAnalysis
    customer_match: dict
    product_match: dict
    duplicate_check: dict
    ticket: Optional[dict] = None
    review_reason: Optional[str] = None
