from datetime import datetime
from enum import Enum
from typing import Dict, List, Literal, Optional
from pydantic import BaseModel, Field, field_validator


class TicketType(str, Enum):
    suggestion = "suggestion"
    complaint = "complaint"


class TicketCategory(str, Enum):
    workplace = "workplace"
    policy = "policy"
    payroll = "payroll"
    attendance = "attendance"
    manager_conduct = "manager_conduct"
    it_facilities = "it_facilities"
    safety_harassment = "safety_harassment"
    process_improvement = "process_improvement"
    other = "other"


class TicketPriority(str, Enum):
    low = "low"
    medium = "medium"
    high = "high"
    urgent = "urgent"


class TicketStatus(str, Enum):
    open = "open"
    in_progress = "in_progress"
    awaiting_info = "awaiting_info"
    resolved = "resolved"
    rejected = "rejected"
    closed = "closed"


def _strip_non_empty(value: str, field_name: str) -> str:
    cleaned = (value or "").strip()
    if not cleaned:
        raise ValueError(f"{field_name} cannot be blank")
    return cleaned


class TicketCreateRequest(BaseModel):
    ticket_type: TicketType
    category: TicketCategory
    priority: TicketPriority = TicketPriority.medium
    subject: str = Field(..., min_length=3, max_length=200)
    description: str = Field(..., min_length=5, max_length=5000)
    is_anonymous: bool = False

    @field_validator("subject")
    @classmethod
    def validate_subject(cls, v: str) -> str:
        cleaned = _strip_non_empty(v, "subject")
        if len(cleaned) < 3:
            raise ValueError("subject must be at least 3 characters")
        return cleaned

    @field_validator("description")
    @classmethod
    def validate_description(cls, v: str) -> str:
        cleaned = _strip_non_empty(v, "description")
        if len(cleaned) < 5:
            raise ValueError("description must be at least 5 characters")
        return cleaned


class TicketCommentCreateRequest(BaseModel):
    body: str = Field(..., min_length=1, max_length=4000)
    is_internal: bool = False

    @field_validator("body")
    @classmethod
    def validate_body(cls, v: str) -> str:
        return _strip_non_empty(v, "body")


class TicketAssignRequest(BaseModel):
    assigned_to: Optional[str] = None


class TicketPriorityUpdateRequest(BaseModel):
    priority: TicketPriority
    note: Optional[str] = Field(None, max_length=1000)


class TicketStatusUpdateRequest(BaseModel):
    status: Literal["in_progress", "awaiting_info"]
    note: Optional[str] = Field(None, max_length=1000)


class TicketResolveRequest(BaseModel):
    resolution_summary: str = Field(..., min_length=3, max_length=4000)
    status: Literal["resolved", "rejected"] = "resolved"

    @field_validator("resolution_summary")
    @classmethod
    def validate_resolution_summary(cls, v: str) -> str:
        cleaned = _strip_non_empty(v, "resolution_summary")
        if len(cleaned) < 3:
            raise ValueError("resolution_summary must be at least 3 characters")
        return cleaned


class TicketReopenRequest(BaseModel):
    reason: str = Field(..., min_length=3, max_length=2000)

    @field_validator("reason")
    @classmethod
    def validate_reason(cls, v: str) -> str:
        cleaned = _strip_non_empty(v, "reason")
        if len(cleaned) < 3:
            raise ValueError("reason must be at least 3 characters")
        return cleaned


class TicketUserRef(BaseModel):
    id: str
    full_name: Optional[str] = None
    email: Optional[str] = None
    role: Optional[str] = None


class TicketCommentResponse(BaseModel):
    id: str
    ticket_id: str
    author: Optional[TicketUserRef] = None
    author_label: str
    body: str
    is_internal: bool
    created_at: Optional[datetime] = None


class TicketAttachmentResponse(BaseModel):
    id: str
    ticket_id: str
    comment_id: Optional[str] = None
    file_name: str
    file_url: str
    mime_type: Optional[str] = None
    file_size_bytes: int = 0
    created_at: Optional[datetime] = None


class TicketHistoryResponse(BaseModel):
    id: str
    ticket_id: str
    action: str
    from_value: Optional[str] = None
    to_value: Optional[str] = None
    note: Optional[str] = None
    changed_by_label: Optional[str] = None
    created_at: Optional[datetime] = None


class TicketListItemResponse(BaseModel):
    id: str
    ticket_number: str
    ticket_type: str
    category: str
    priority: str
    subject: str
    description: str
    is_anonymous: bool
    status: str
    department_id: Optional[str] = None
    department_name: Optional[str] = None
    reporter: Optional[TicketUserRef] = None
    assigned_to: Optional[TicketUserRef] = None
    resolution_summary: Optional[str] = None
    resolved_by: Optional[TicketUserRef] = None
    resolved_at: Optional[datetime] = None
    closed_at: Optional[datetime] = None
    reopened_count: int = 0
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class TicketDetailResponse(TicketListItemResponse):
    comments: List[TicketCommentResponse] = Field(default_factory=list)
    attachments: List[TicketAttachmentResponse] = Field(default_factory=list)
    history: List[TicketHistoryResponse] = Field(default_factory=list)


class TicketListResponse(BaseModel):
    items: List[TicketListItemResponse]
    total: int
    limit: int
    offset: int


class TicketSummaryResponse(BaseModel):
    total: int
    unassigned: int
    avg_resolution_hours: Optional[float] = None
    by_status: Dict[str, int]
    by_type: Dict[str, int]
    by_priority: Dict[str, int]
    by_category: Dict[str, int]
