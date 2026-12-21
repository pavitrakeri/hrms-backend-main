from datetime import date
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, Query, UploadFile

from app.datamodels.ticket_models import (
    TicketAssignRequest,
    TicketAttachmentResponse,
    TicketCommentCreateRequest,
    TicketCommentResponse,
    TicketCreateRequest,
    TicketDetailResponse,
    TicketListResponse,
    TicketPriorityUpdateRequest,
    TicketReopenRequest,
    TicketResolveRequest,
    TicketStatusUpdateRequest,
    TicketSummaryResponse,
)
from app.db import get_db_pool
from app.features import tickets as tickets_service
from app.features.auth import get_current_user

router = APIRouter(prefix="/tickets", tags=["Tickets"])


# ==============================================================================
# Employee & Shared Endpoints (static paths declared before /{ticket_id})
# ==============================================================================

@router.post("", response_model=TicketDetailResponse, status_code=201)
async def create_ticket(
    req: TicketCreateRequest,
    bg: BackgroundTasks,
    user=Depends(get_current_user),
):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await tickets_service.create_ticket(conn, user, req, bg)


@router.get("/my", response_model=TicketListResponse)
async def list_my_tickets(
    status: Optional[str] = Query(None),
    ticket_type: Optional[str] = Query(None),
    category: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    user=Depends(get_current_user),
):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await tickets_service.list_tickets(
            conn,
            user,
            only_mine=True,
            status=status,
            ticket_type=ticket_type,
            category=category,
            limit=limit,
            offset=offset,
        )


@router.get("/summary", response_model=TicketSummaryResponse)
async def tickets_summary(user=Depends(get_current_user)):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await tickets_service.get_ticket_summary(conn, user)


@router.get("", response_model=TicketListResponse)
async def list_all_tickets(
    status: Optional[str] = Query(None),
    ticket_type: Optional[str] = Query(None),
    category: Optional[str] = Query(None),
    priority: Optional[str] = Query(None),
    assigned_to: Optional[str] = Query(None),
    department_id: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    from_date: Optional[date] = Query(None),
    to_date: Optional[date] = Query(None),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    user=Depends(get_current_user),
):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await tickets_service.list_tickets(
            conn,
            user,
            only_mine=False,
            status=status,
            ticket_type=ticket_type,
            category=category,
            priority=priority,
            assigned_to=assigned_to,
            department_id=department_id,
            search=search,
            from_date=from_date,
            to_date=to_date,
            limit=limit,
            offset=offset,
        )


@router.get("/{ticket_id}", response_model=TicketDetailResponse)
async def get_ticket(ticket_id: str, user=Depends(get_current_user)):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await tickets_service.get_ticket_detail(conn, user, ticket_id)


@router.post("/{ticket_id}/comments", response_model=TicketCommentResponse, status_code=201)
async def add_ticket_comment(
    ticket_id: str,
    req: TicketCommentCreateRequest,
    bg: BackgroundTasks,
    user=Depends(get_current_user),
):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await tickets_service.add_comment(conn, user, ticket_id, req, bg)


@router.post("/{ticket_id}/attachments", response_model=TicketAttachmentResponse, status_code=201)
async def upload_ticket_attachment(
    ticket_id: str,
    file: UploadFile = File(...),
    comment_id: Optional[str] = Form(None),
    user=Depends(get_current_user),
):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await tickets_service.upload_ticket_attachment(conn, user, ticket_id, file, comment_id)


@router.post("/{ticket_id}/close", response_model=TicketDetailResponse)
async def close_ticket(ticket_id: str, user=Depends(get_current_user)):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await tickets_service.close_ticket(conn, user, ticket_id)


@router.post("/{ticket_id}/reopen", response_model=TicketDetailResponse)
async def reopen_ticket(
    ticket_id: str,
    req: TicketReopenRequest,
    bg: BackgroundTasks,
    user=Depends(get_current_user),
):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await tickets_service.reopen_ticket(conn, user, ticket_id, req, bg)


# ==============================================================================
# HR / Admin Management Endpoints
# ==============================================================================

@router.patch("/{ticket_id}/assign", response_model=TicketDetailResponse)
async def assign_ticket(
    ticket_id: str,
    req: TicketAssignRequest,
    bg: BackgroundTasks,
    user=Depends(get_current_user),
):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await tickets_service.assign_ticket(conn, user, ticket_id, req.assigned_to, bg)


@router.patch("/{ticket_id}/priority", response_model=TicketDetailResponse)
async def update_ticket_priority(
    ticket_id: str,
    req: TicketPriorityUpdateRequest,
    user=Depends(get_current_user),
):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await tickets_service.update_ticket_priority(conn, user, ticket_id, req)


@router.patch("/{ticket_id}/status", response_model=TicketDetailResponse)
async def update_ticket_status(
    ticket_id: str,
    req: TicketStatusUpdateRequest,
    bg: BackgroundTasks,
    user=Depends(get_current_user),
):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await tickets_service.update_ticket_status(conn, user, ticket_id, req, bg)


@router.post("/{ticket_id}/resolve", response_model=TicketDetailResponse)
async def resolve_ticket(
    ticket_id: str,
    req: TicketResolveRequest,
    bg: BackgroundTasks,
    user=Depends(get_current_user),
):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await tickets_service.resolve_ticket(conn, user, ticket_id, req, bg)
