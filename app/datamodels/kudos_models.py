from datetime import datetime
from typing import List, Optional
from pydantic import BaseModel, Field, field_validator


class KudosCreateRequest(BaseModel):
    recipient_id: str = Field(..., min_length=1)
    message: str = Field(..., min_length=3, max_length=1000)
    value_tag: str = Field(default="Appreciation", min_length=1, max_length=50)

    @field_validator("message")
    @classmethod
    def validate_message(cls, v: str) -> str:
        cleaned = (v or "").strip()
        if len(cleaned) < 3:
            raise ValueError("message must be at least 3 characters")
        return cleaned

    @field_validator("value_tag")
    @classmethod
    def validate_value_tag(cls, v: str) -> str:
        cleaned = (v or "").strip()
        return cleaned or "Appreciation"


class KudosPersonRef(BaseModel):
    id: str
    full_name: Optional[str] = None
    email: Optional[str] = None
    role: Optional[str] = None
    designation: Optional[str] = None
    department_name: Optional[str] = None


class KudosItemResponse(BaseModel):
    id: str
    sender: KudosPersonRef
    recipient: KudosPersonRef
    message: str
    value_tag: str
    created_at: Optional[datetime] = None


class KudosListResponse(BaseModel):
    items: List[KudosItemResponse]
    total: int
    limit: int
    offset: int


class KudosRecipientOption(BaseModel):
    id: str
    full_name: Optional[str] = None
    email: Optional[str] = None
    designation: Optional[str] = None
    department_name: Optional[str] = None
