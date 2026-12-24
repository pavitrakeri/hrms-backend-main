from fastapi import APIRouter, Depends

from app.datamodels.onboarding_models import (
    OnboardingDetailResponse,
    OnboardingListResponse,
    OnboardingTaskToggleRequest,
    OnboardingTaskToggleResponse,
)
from app.db import get_db_pool
from app.features import onboarding as onboarding_service
from app.features.auth import get_current_user

router = APIRouter(prefix="/onboarding", tags=["Onboarding"])


@router.get("", response_model=OnboardingListResponse)
async def list_onboarding_api(user=Depends(get_current_user)):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await onboarding_service.list_onboarding(conn, user)


@router.patch("/tasks/{task_id}", response_model=OnboardingTaskToggleResponse)
async def toggle_onboarding_task_api(
    task_id: str,
    req: OnboardingTaskToggleRequest,
    user=Depends(get_current_user),
):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await onboarding_service.toggle_onboarding_task(
            conn, user, task_id, req.is_done
        )


@router.get("/{employee_id}", response_model=OnboardingDetailResponse)
async def get_onboarding_detail_api(employee_id: str, user=Depends(get_current_user)):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await onboarding_service.get_onboarding_detail(conn, user, employee_id)
