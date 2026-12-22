from typing import List, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, Query

from app.datamodels.kudos_models import (
    KudosCreateRequest,
    KudosItemResponse,
    KudosListResponse,
    KudosRecipientOption,
)
from app.db import get_db_pool
from app.features import kudos as kudos_service
from app.features.auth import get_current_user

router = APIRouter(prefix="/kudos", tags=["Kudos"])


@router.get("/latest", response_model=List[KudosItemResponse])
async def get_latest_kudos(
    limit: int = Query(2, ge=1, le=20),
    user=Depends(get_current_user),
):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await kudos_service.list_latest_kudos(conn, limit=limit)


@router.get("/recipients", response_model=List[KudosRecipientOption])
async def get_kudos_recipients(user=Depends(get_current_user)):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await kudos_service.list_recipients(conn, user)


@router.get("", response_model=KudosListResponse)
async def list_kudos(
    scope: str = Query("all"),
    value_tag: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    user=Depends(get_current_user),
):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await kudos_service.list_kudos(
            conn,
            user,
            scope=scope,
            value_tag=value_tag,
            search=search,
            limit=limit,
            offset=offset,
        )


@router.post("", response_model=KudosItemResponse, status_code=201)
async def create_kudos(
    req: KudosCreateRequest,
    bg: BackgroundTasks,
    user=Depends(get_current_user),
):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await kudos_service.create_kudos(conn, user, req, bg)


@router.delete("/{kudos_id}")
async def delete_kudos(kudos_id: str, user=Depends(get_current_user)):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await kudos_service.delete_kudos(conn, user, kudos_id)
