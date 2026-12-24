from pydantic import BaseModel
from typing import List, Optional


class OnboardingTaskItem(BaseModel):
    id: str
    employee_id: str
    category: str
    title: str
    owner_label: str
    due_offset_days: int
    due_date: Optional[str] = None
    sort_order: int = 0
    is_done: bool = False
    completed_at: Optional[str] = None


class OnboardingSummaryRow(BaseModel):
    employee_id: str
    full_name: str
    email: str
    role: Optional[str] = None
    designation: Optional[str] = None
    department: Optional[str] = None
    joining_date: Optional[str] = None
    buddy_name: Optional[str] = None
    total_tasks: int = 0
    completed_tasks: int = 0
    percent: int = 0
    stage: int = 0


class OnboardingListResponse(BaseModel):
    items: List[OnboardingSummaryRow]


class OnboardingDetailResponse(BaseModel):
    employee: OnboardingSummaryRow
    tasks: List[OnboardingTaskItem]


class OnboardingTaskToggleRequest(BaseModel):
    is_done: bool


class OnboardingTaskToggleResponse(BaseModel):
    task: OnboardingTaskItem
    employee: OnboardingSummaryRow
