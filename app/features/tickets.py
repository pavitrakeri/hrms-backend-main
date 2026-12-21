from __future__ import annotations

import os
import re
import uuid
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import BackgroundTasks, HTTPException, UploadFile

from app.config import SUPABASE_BUCKET, supabase
from app.datamodels.ticket_models import (
    TicketCommentCreateRequest,
    TicketCreateRequest,
    TicketPriorityUpdateRequest,
    TicketReopenRequest,
    TicketResolveRequest,
    TicketStatusUpdateRequest,
)
from app.features.notifications import create_db_notification, send_email_background
from app.utils.permissions import MANAGE_TICKETS, has_permission

_ROLE_ALIASES: Dict[str, str] = {
    "admin": "admin",
    "super_admin": "admin",
    "system_admin": "admin",
    "hr": "hr",
    "hr_admin": "hr",
    "hr_manager": "hr",
    "human_resources": "hr",
}

ALLOWED_STATUS_TRANSITIONS: Dict[str, frozenset[str]] = {
    "open": frozenset({"in_progress", "awaiting_info", "resolved", "rejected"}),
    "in_progress": frozenset({"awaiting_info", "resolved", "rejected"}),
    "awaiting_info": frozenset({"in_progress", "resolved", "rejected"}),
    "resolved": frozenset({"closed", "open"}),
    "rejected": frozenset({"closed", "open"}),
    "closed": frozenset(),
}

ALLOWED_ATTACHMENT_MIME_TYPES: frozenset[str] = frozenset({
    "image/png",
    "image/jpeg",
    "image/webp",
    "application/pdf",
    "text/plain",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
})
MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024  # 10 MB
MAX_ATTACHMENTS_PER_TICKET = 5

_TICKET_SELECT_SQL = """
    SELECT
        t.id,
        t.ticket_number,
        t.created_by,
        t.department_id,
        d.name AS department_name,
        t.ticket_type,
        t.category,
        t.priority,
        t.subject,
        t.description,
        t.is_anonymous,
        t.status,
        t.assigned_to,
        t.resolution_summary,
        t.resolved_by,
        t.resolved_at,
        t.closed_at,
        t.reopened_count,
        t.created_at,
        t.updated_at,
        u_rep.full_name AS reporter_name,
        u_rep.email AS reporter_email,
        r_rep.name AS reporter_role,
        u_asg.full_name AS assigned_to_name,
        u_asg.email AS assigned_to_email,
        r_asg.name AS assigned_to_role,
        u_res.full_name AS resolved_by_name,
        u_res.email AS resolved_by_email,
        r_res.name AS resolved_by_role
    FROM tickets t
    LEFT JOIN departments d ON d.id = t.department_id
    LEFT JOIN users u_rep ON u_rep.id = t.created_by
    LEFT JOIN roles r_rep ON r_rep.id = u_rep.role_id
    LEFT JOIN users u_asg ON u_asg.id = t.assigned_to
    LEFT JOIN roles r_asg ON r_asg.id = u_asg.role_id
    LEFT JOIN users u_res ON u_res.id = t.resolved_by
    LEFT JOIN roles r_res ON r_res.id = u_res.role_id
"""


def _normalize_role(user: dict) -> str:
    raw = str(user.get("role") or "").strip().lower()
    return _ROLE_ALIASES.get(raw, raw)


def is_ticket_manager(user: dict) -> bool:
    return _normalize_role(user) in {"hr", "admin"} or has_permission(user, MANAGE_TICKETS)


def require_ticket_manager(user: dict) -> None:
    if not is_ticket_manager(user):
        raise HTTPException(
            status_code=403,
            detail="Not authorized. Only HR, Admin, or users with 'manage_tickets' permission can perform this action.",
        )


def _validate_uuid(value: str, field_name: str = "id") -> str:
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(status_code=400, detail=f"Invalid UUID for {field_name}")


def _row_get(row: Any, key: str, default: Any = None) -> Any:
    if row is None:
        return default
    if isinstance(row, dict):
        return row.get(key, default)
    try:
        return row[key]
    except (KeyError, IndexError):
        return default


def _build_user_ref(uid: Any, name: Any, email: Any, role: Any) -> Optional[Dict[str, Any]]:
    if not uid:
        return None
    return {
        "id": str(uid),
        "full_name": name,
        "email": email,
        "role": role,
    }


def _serialize_ticket(row: Any, viewer_id: str, viewer_is_manager: bool) -> Dict[str, Any]:
    created_by = str(_row_get(row, "created_by"))
    is_anon = bool(_row_get(row, "is_anonymous", False))
    is_owner = created_by == str(viewer_id)

    if is_anon and not is_owner:
        reporter = None
    else:
        reporter = _build_user_ref(
            created_by,
            _row_get(row, "reporter_name"),
            _row_get(row, "reporter_email"),
            _row_get(row, "reporter_role"),
        )

    return {
        "id": str(_row_get(row, "id")),
        "ticket_number": _row_get(row, "ticket_number"),
        "ticket_type": _row_get(row, "ticket_type"),
        "category": _row_get(row, "category"),
        "priority": _row_get(row, "priority"),
        "subject": _row_get(row, "subject"),
        "description": _row_get(row, "description"),
        "is_anonymous": is_anon,
        "status": _row_get(row, "status"),
        "department_id": str(_row_get(row, "department_id")) if _row_get(row, "department_id") else None,
        "department_name": _row_get(row, "department_name"),
        "reporter": reporter,
        "assigned_to": _build_user_ref(
            _row_get(row, "assigned_to"),
            _row_get(row, "assigned_to_name"),
            _row_get(row, "assigned_to_email"),
            _row_get(row, "assigned_to_role"),
        ),
        "resolution_summary": _row_get(row, "resolution_summary"),
        "resolved_by": _build_user_ref(
            _row_get(row, "resolved_by"),
            _row_get(row, "resolved_by_name"),
            _row_get(row, "resolved_by_email"),
            _row_get(row, "resolved_by_role"),
        ),
        "resolved_at": _row_get(row, "resolved_at"),
        "closed_at": _row_get(row, "closed_at"),
        "reopened_count": int(_row_get(row, "reopened_count", 0) or 0),
        "created_at": _row_get(row, "created_at"),
        "updated_at": _row_get(row, "updated_at"),
    }


def _serialize_comment(row: Any, ticket_created_by: str, ticket_is_anon: bool, viewer_id: str) -> Dict[str, Any]:
    author_id = str(_row_get(row, "author_id"))
    mask_author = ticket_is_anon and author_id == ticket_created_by and str(viewer_id) != ticket_created_by
    if mask_author:
        author = None
        author_label = "Anonymous"
    else:
        author_name = _row_get(row, "author_name")
        author_email = _row_get(row, "author_email")
        author_role = _row_get(row, "author_role")
        author = _build_user_ref(author_id, author_name, author_email, author_role)
        author_label = author_name or author_email or "User"

    return {
        "id": str(_row_get(row, "id")),
        "ticket_id": str(_row_get(row, "ticket_id")),
        "author": author,
        "author_label": author_label,
        "body": _row_get(row, "body"),
        "is_internal": bool(_row_get(row, "is_internal", False)),
        "created_at": _row_get(row, "created_at"),
    }


def _serialize_attachment(row: Any) -> Dict[str, Any]:
    return {
        "id": str(_row_get(row, "id")),
        "ticket_id": str(_row_get(row, "ticket_id")),
        "comment_id": str(_row_get(row, "comment_id")) if _row_get(row, "comment_id") else None,
        "file_name": _row_get(row, "file_name"),
        "file_url": _row_get(row, "file_url"),
        "mime_type": _row_get(row, "mime_type"),
        "file_size_bytes": int(_row_get(row, "file_size_bytes", 0) or 0),
        "created_at": _row_get(row, "created_at"),
    }


def _serialize_history(row: Any, ticket_created_by: str, ticket_is_anon: bool, viewer_id: str) -> Dict[str, Any]:
    changed_by = _row_get(row, "changed_by")
    changed_by_str = str(changed_by) if changed_by else None
    mask = ticket_is_anon and changed_by_str == ticket_created_by and str(viewer_id) != ticket_created_by
    if mask:
        label = "Anonymous"
    else:
        label = _row_get(row, "changed_by_name") or _row_get(row, "changed_by_email") or None
    return {
        "id": str(_row_get(row, "id")),
        "ticket_id": str(_row_get(row, "ticket_id")),
        "action": _row_get(row, "action"),
        "from_value": _row_get(row, "from_value"),
        "to_value": _row_get(row, "to_value"),
        "note": _row_get(row, "note"),
        "changed_by_label": label,
        "created_at": _row_get(row, "created_at"),
    }


def _sanitize_filename(filename: str) -> str:
    base = os.path.basename(filename or "attachment")
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", base)
    return cleaned[:120] or "attachment"


async def _fetch_ticket_row(conn, ticket_id: str):
    row = await conn.fetchrow(f"{_TICKET_SELECT_SQL} WHERE t.id = $1::uuid", ticket_id)
    if not row:
        raise HTTPException(status_code=404, detail="Ticket not found")
    return row


def _check_ticket_access(user: dict, ticket_row: Any) -> bool:
    manager = is_ticket_manager(user)
    if manager or str(_row_get(ticket_row, "created_by")) == str(user["id"]):
        return manager
    raise HTTPException(status_code=403, detail="Not authorized to access this ticket")


async def _record_history(
    conn,
    ticket_id: str,
    changed_by: str,
    action: str,
    from_value: Optional[str] = None,
    to_value: Optional[str] = None,
    note: Optional[str] = None,
) -> None:
    await conn.execute(
        """
        INSERT INTO ticket_status_history (ticket_id, changed_by, action, from_value, to_value, note)
        VALUES ($1::uuid, $2::uuid, $3, $4, $5, $6)
        """,
        ticket_id,
        changed_by,
        action,
        from_value,
        to_value,
        note,
    )


async def _get_ticket_manager_users(conn, exclude_user_id: Optional[str] = None) -> List[Any]:
    rows = await conn.fetch(
        """
        SELECT u.id, u.email, r.name AS role, r.permissions
        FROM users u
        LEFT JOIN roles r ON r.id = u.role_id
        WHERE u.is_active = true
        """
    )
    import json

    managers = []
    for r in rows:
        uid = str(_row_get(r, "id"))
        if exclude_user_id and uid == str(exclude_user_id):
            continue
        perms = _row_get(r, "permissions") or []
        if isinstance(perms, str):
            try:
                perms = json.loads(perms)
            except Exception:
                perms = []
        candidate = {"id": uid, "email": _row_get(r, "email"), "role": _row_get(r, "role"), "permissions": perms}
        if is_ticket_manager(candidate):
            managers.append(candidate)
    return managers


async def _notify_managers(
    conn,
    bg: Optional[BackgroundTasks],
    ntype: str,
    payload: Dict[str, Any],
    email_subject: str,
    email_body: str,
    exclude_user_id: Optional[str] = None,
) -> None:
    try:
        managers = await _get_ticket_manager_users(conn, exclude_user_id=exclude_user_id)
        for m in managers:
            await create_db_notification(conn, m["id"], ntype, payload)
            if m.get("email"):
                send_email_background(bg, m["email"], email_subject, email_body)
    except Exception:
        # Notifications must never break primary ticket workflows
        pass


async def _notify_user(
    conn,
    bg: Optional[BackgroundTasks],
    user_id: str,
    user_email: Optional[str],
    ntype: str,
    payload: Dict[str, Any],
    email_subject: str,
    email_body: str,
) -> None:
    try:
        await create_db_notification(conn, str(user_id), ntype, payload)
        if user_email:
            send_email_background(bg, user_email, email_subject, email_body)
    except Exception:
        pass


async def _generate_ticket_number(conn) -> str:
    year = datetime.now(timezone.utc).year
    seq = await conn.fetchval("SELECT nextval('ticket_number_seq')")
    return f"TKT-{year}-{int(seq):05d}"


async def create_ticket(conn, user: dict, req: TicketCreateRequest, bg: Optional[BackgroundTasks] = None) -> Dict[str, Any]:
    user_id = str(user["id"])
    user_row = await conn.fetchrow("SELECT department_id FROM users WHERE id = $1::uuid", user_id)
    department_id = str(_row_get(user_row, "department_id")) if _row_get(user_row, "department_id") else None

    async with conn.transaction():
        ticket_number = await _generate_ticket_number(conn)
        created = await conn.fetchrow(
            """
            INSERT INTO tickets (
                ticket_number, created_by, department_id, ticket_type,
                category, priority, subject, description, is_anonymous, status
            )
            VALUES ($1, $2::uuid, $3::uuid, $4, $5, $6, $7, $8, $9, 'open')
            RETURNING id
            """,
            ticket_number,
            user_id,
            department_id,
            req.ticket_type.value,
            req.category.value,
            req.priority.value,
            req.subject,
            req.description,
            req.is_anonymous,
        )
        ticket_id = str(_row_get(created, "id"))
        await _record_history(conn, ticket_id, user_id, "created", None, "open", f"Created as {req.ticket_type.value}")

    row = await _fetch_ticket_row(conn, ticket_id)
    reporter_label = "Anonymous" if req.is_anonymous else (user.get("email") or "Employee")
    payload = {
        "ticket_id": ticket_id,
        "ticket_number": ticket_number,
        "ticket_type": req.ticket_type.value,
        "category": req.category.value,
        "priority": req.priority.value,
        "subject": req.subject,
        "is_anonymous": req.is_anonymous,
    }
    if not req.is_anonymous:
        payload["reporter_email"] = user.get("email")

    await _notify_managers(
        conn,
        bg,
        "ticket_created",
        payload,
        f"[{ticket_number}] New {req.ticket_type.value}: {req.subject}",
        (
            f"A new {req.ticket_type.value} ticket ({ticket_number}) has been submitted.\n"
            f"From: {reporter_label}\n"
            f"Category: {req.category.value}\n"
            f"Priority: {req.priority.value}\n"
            f"Subject: {req.subject}\n"
        ),
        exclude_user_id=user_id,
    )

    return await get_ticket_detail(conn, user, ticket_id)


async def list_tickets(
    conn,
    user: dict,
    *,
    only_mine: bool = False,
    status: Optional[str] = None,
    ticket_type: Optional[str] = None,
    category: Optional[str] = None,
    priority: Optional[str] = None,
    assigned_to: Optional[str] = None,
    department_id: Optional[str] = None,
    search: Optional[str] = None,
    from_date: Optional[date] = None,
    to_date: Optional[date] = None,
    limit: int = 50,
    offset: int = 0,
) -> Dict[str, Any]:
    if not only_mine:
        require_ticket_manager(user)

    limit = max(1, min(int(limit), 200))
    offset = max(0, int(offset))

    conditions: List[str] = []
    params: List[Any] = []

    def add_cond(sql_template: str, value: Any):
        params.append(value)
        conditions.append(sql_template.format(idx=len(params)))

    if only_mine:
        add_cond("t.created_by = ${idx}::uuid", str(user["id"]))
    if status:
        add_cond("t.status = ${idx}", status.strip().lower())
    if ticket_type:
        add_cond("t.ticket_type = ${idx}", ticket_type.strip().lower())
    if category:
        add_cond("t.category = ${idx}", category.strip().lower())
    if priority:
        add_cond("t.priority = ${idx}", priority.strip().lower())
    if assigned_to:
        add_cond("t.assigned_to = ${idx}::uuid", _validate_uuid(assigned_to, "assigned_to"))
    if department_id:
        add_cond("t.department_id = ${idx}::uuid", _validate_uuid(department_id, "department_id"))
    if search:
        term = f"%{search.strip()}%"
        params.append(term)
        idx = len(params)
        conditions.append(f"(t.subject ILIKE ${idx} OR t.description ILIKE ${idx} OR t.ticket_number ILIKE ${idx})")
    if from_date:
        add_cond("t.created_at::date >= ${idx}::date", from_date)
    if to_date:
        add_cond("t.created_at::date <= ${idx}::date", to_date)

    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""

    total = await conn.fetchval(f"SELECT COUNT(*)::int FROM tickets t {where_clause}", *params)

    page_params = [*params, limit, offset]
    limit_idx = len(params) + 1
    offset_idx = len(params) + 2

    rows = await conn.fetch(
        f"""
        {_TICKET_SELECT_SQL}
        {where_clause}
        ORDER BY t.created_at DESC
        LIMIT ${limit_idx} OFFSET ${offset_idx}
        """,
        *page_params,
    )

    viewer_id = str(user["id"])
    viewer_is_manager = is_ticket_manager(user)
    items = [_serialize_ticket(r, viewer_id, viewer_is_manager) for r in rows]

    return {
        "items": items,
        "total": int(total or 0),
        "limit": limit,
        "offset": offset,
    }


async def get_ticket_detail(conn, user: dict, ticket_id: str) -> Dict[str, Any]:
    tid = _validate_uuid(ticket_id, "ticket_id")
    ticket_row = await _fetch_ticket_row(conn, tid)
    viewer_is_manager = _check_ticket_access(user, ticket_row)
    viewer_id = str(user["id"])
    ticket_created_by = str(_row_get(ticket_row, "created_by"))
    ticket_is_anon = bool(_row_get(ticket_row, "is_anonymous", False))

    data = _serialize_ticket(ticket_row, viewer_id, viewer_is_manager)

    internal_filter = "" if viewer_is_manager else "AND c.is_internal = false"
    comment_rows = await conn.fetch(
        f"""
        SELECT
            c.id, c.ticket_id, c.author_id, c.body, c.is_internal, c.created_at,
            u.full_name AS author_name, u.email AS author_email, r.name AS author_role
        FROM ticket_comments c
        LEFT JOIN users u ON u.id = c.author_id
        LEFT JOIN roles r ON r.id = u.role_id
        WHERE c.ticket_id = $1::uuid {internal_filter}
        ORDER BY c.created_at ASC
        """,
        tid,
    )

    attachment_rows = await conn.fetch(
        """
        SELECT id, ticket_id, comment_id, file_name, file_url, mime_type, file_size_bytes, created_at
        FROM ticket_attachments
        WHERE ticket_id = $1::uuid
        ORDER BY created_at ASC
        """,
        tid,
    )

    history_rows = await conn.fetch(
        """
        SELECT
            h.id, h.ticket_id, h.changed_by, h.action, h.from_value, h.to_value, h.note, h.created_at,
            u.full_name AS changed_by_name, u.email AS changed_by_email
        FROM ticket_status_history h
        LEFT JOIN users u ON u.id = h.changed_by
        WHERE h.ticket_id = $1::uuid
        ORDER BY h.created_at ASC
        """,
        tid,
    )

    data["comments"] = [
        _serialize_comment(r, ticket_created_by, ticket_is_anon, viewer_id)
        for r in comment_rows
    ]
    data["attachments"] = [_serialize_attachment(r) for r in attachment_rows]
    data["history"] = [
        _serialize_history(r, ticket_created_by, ticket_is_anon, viewer_id)
        for r in history_rows
    ]
    return data


async def add_comment(
    conn,
    user: dict,
    ticket_id: str,
    req: TicketCommentCreateRequest,
    bg: Optional[BackgroundTasks] = None,
) -> Dict[str, Any]:
    tid = _validate_uuid(ticket_id, "ticket_id")
    ticket_row = await _fetch_ticket_row(conn, tid)
    viewer_is_manager = _check_ticket_access(user, ticket_row)

    if req.is_internal and not viewer_is_manager:
        raise HTTPException(status_code=403, detail="Only HR or Admin can add internal notes")

    user_id = str(user["id"])
    ticket_created_by = str(_row_get(ticket_row, "created_by"))
    ticket_is_anon = bool(_row_get(ticket_row, "is_anonymous", False))
    current_status = _row_get(ticket_row, "status")

    async with conn.transaction():
        inserted = await conn.fetchrow(
            """
            INSERT INTO ticket_comments (ticket_id, author_id, body, is_internal)
            VALUES ($1::uuid, $2::uuid, $3, $4)
            RETURNING id, ticket_id, author_id, body, is_internal, created_at
            """,
            tid,
            user_id,
            req.body,
            req.is_internal,
        )

        # Auto-resume ticket when reporter replies to an awaiting_info request
        if not req.is_internal and user_id == ticket_created_by and current_status == "awaiting_info":
            await conn.execute(
                "UPDATE tickets SET status = 'in_progress', updated_at = now() WHERE id = $1::uuid",
                tid,
            )
            await _record_history(
                conn,
                tid,
                user_id,
                "status_changed",
                "awaiting_info",
                "in_progress",
                "Reporter replied to information request",
            )
        else:
            await conn.execute("UPDATE tickets SET updated_at = now() WHERE id = $1::uuid", tid)

    # Never notify employees about internal HR notes
    if not req.is_internal:
        ticket_number = _row_get(ticket_row, "ticket_number")
        subject = _row_get(ticket_row, "subject")
        payload = {
            "ticket_id": tid,
            "ticket_number": ticket_number,
            "subject": subject,
            "is_anonymous": ticket_is_anon,
        }
        if viewer_is_manager and user_id != ticket_created_by:
            await _notify_user(
                conn,
                bg,
                ticket_created_by,
                _row_get(ticket_row, "reporter_email"),
                "ticket_comment",
                payload,
                f"[{ticket_number}] New reply on your ticket: {subject}",
                f"HR/Admin replied to your ticket {ticket_number} ({subject}):\n\n{req.body}",
            )
        else:
            assigned_to = _row_get(ticket_row, "assigned_to")
            author_label = "Anonymous" if ticket_is_anon else (user.get("email") or "Employee")
            if assigned_to and str(assigned_to) != user_id:
                await _notify_user(
                    conn,
                    bg,
                    str(assigned_to),
                    _row_get(ticket_row, "assigned_to_email"),
                    "ticket_comment",
                    payload,
                    f"[{ticket_number}] New employee reply: {subject}",
                    f"{author_label} replied to ticket {ticket_number} ({subject}):\n\n{req.body}",
                )
            else:
                await _notify_managers(
                    conn,
                    bg,
                    "ticket_comment",
                    payload,
                    f"[{ticket_number}] New employee reply: {subject}",
                    f"{author_label} replied to ticket {ticket_number} ({subject}):\n\n{req.body}",
                    exclude_user_id=user_id,
                )

    # Returned directly to the caller who just posted the comment
    author_ref = _build_user_ref(user_id, user.get("full_name"), user.get("email"), user.get("role"))
    return {
        "id": str(_row_get(inserted, "id")),
        "ticket_id": tid,
        "author": author_ref,
        "author_label": user.get("full_name") or user.get("email") or "User",
        "body": _row_get(inserted, "body"),
        "is_internal": bool(_row_get(inserted, "is_internal", False)),
        "created_at": _row_get(inserted, "created_at"),
    }


async def upload_ticket_attachment(
    conn,
    user: dict,
    ticket_id: str,
    file: UploadFile,
    comment_id: Optional[str] = None,
) -> Dict[str, Any]:
    tid = _validate_uuid(ticket_id, "ticket_id")
    cid = _validate_uuid(comment_id, "comment_id") if comment_id else None
    ticket_row = await _fetch_ticket_row(conn, tid)
    _check_ticket_access(user, ticket_row)

    existing_count = await conn.fetchval(
        "SELECT COUNT(*)::int FROM ticket_attachments WHERE ticket_id = $1::uuid",
        tid,
    ) or 0
    if existing_count >= MAX_ATTACHMENTS_PER_TICKET:
        raise HTTPException(
            status_code=400,
            detail=f"Maximum {MAX_ATTACHMENTS_PER_TICKET} attachments allowed per ticket",
        )

    mime_type = (file.content_type or "").split(";")[0].strip().lower()
    if mime_type not in ALLOWED_ATTACHMENT_MIME_TYPES:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file type '{mime_type or 'unknown'}'. Allowed: PNG, JPEG, WEBP, PDF, TXT, DOCX, XLSX.",
        )

    file_bytes = await file.read()
    size_bytes = len(file_bytes)
    if size_bytes == 0:
        raise HTTPException(status_code=400, detail="Uploaded file is empty")
    if size_bytes > MAX_ATTACHMENT_BYTES:
        raise HTTPException(status_code=400, detail="File exceeds maximum allowed size of 10 MB")

    if supabase is None:
        raise HTTPException(status_code=503, detail="File storage is not configured")

    safe_name = _sanitize_filename(file.filename or "attachment")
    storage_path = f"tickets/{tid}/{uuid.uuid4()}_{safe_name}"

    try:
        upload_res = supabase.storage.from_(SUPABASE_BUCKET).upload(
            storage_path,
            file_bytes,
            {"content-type": mime_type},
        )
        if hasattr(upload_res, "error") and upload_res.error:
            raise HTTPException(status_code=500, detail=f"Upload failed: {upload_res.error.message}")
        public_url = supabase.storage.from_(SUPABASE_BUCKET).get_public_url(storage_path)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Upload failed: {str(exc)}")

    user_id = str(user["id"])
    async with conn.transaction():
        row = await conn.fetchrow(
            """
            INSERT INTO ticket_attachments (
                ticket_id, comment_id, uploaded_by, file_name,
                file_url, storage_path, mime_type, file_size_bytes
            )
            VALUES ($1::uuid, $2::uuid, $3::uuid, $4, $5, $6, $7, $8)
            RETURNING id, ticket_id, comment_id, file_name, file_url, mime_type, file_size_bytes, created_at
            """,
            tid,
            cid,
            user_id,
            safe_name,
            public_url,
            storage_path,
            mime_type,
            size_bytes,
        )
        await _record_history(conn, tid, user_id, "attachment_added", None, safe_name, None)
        await conn.execute("UPDATE tickets SET updated_at = now() WHERE id = $1::uuid", tid)

    return _serialize_attachment(row)


async def assign_ticket(
    conn,
    user: dict,
    ticket_id: str,
    assigned_to: Optional[str],
    bg: Optional[BackgroundTasks] = None,
) -> Dict[str, Any]:
    require_ticket_manager(user)
    tid = _validate_uuid(ticket_id, "ticket_id")
    ticket_row = await _fetch_ticket_row(conn, tid)

    assignee_id = None
    assignee_email = None
    if assigned_to:
        assignee_id = _validate_uuid(assigned_to, "assigned_to")
        assignee_row = await conn.fetchrow(
            """
            SELECT u.id, u.email, r.name AS role, r.permissions
            FROM users u
            LEFT JOIN roles r ON r.id = u.role_id
            WHERE u.id = $1::uuid AND u.is_active = true
            """,
            assignee_id,
        )
        if not assignee_row:
            raise HTTPException(status_code=404, detail="Assignee user not found")

        import json
        perms = _row_get(assignee_row, "permissions") or []
        if isinstance(perms, str):
            try:
                perms = json.loads(perms)
            except Exception:
                perms = []
        candidate = {
            "id": assignee_id,
            "email": _row_get(assignee_row, "email"),
            "role": _row_get(assignee_row, "role"),
            "permissions": perms,
        }
        if not is_ticket_manager(candidate):
            raise HTTPException(status_code=400, detail="Tickets can only be assigned to HR, Admin, or users with 'manage_tickets'")
        assignee_email = candidate["email"]

    old_assignee = str(_row_get(ticket_row, "assigned_to")) if _row_get(ticket_row, "assigned_to") else None
    current_status = _row_get(ticket_row, "status")

    async with conn.transaction():
        new_status = "in_progress" if (assignee_id and current_status == "open") else current_status
        await conn.execute(
            """
            UPDATE tickets
            SET assigned_to = $1::uuid, status = $2, updated_at = now()
            WHERE id = $3::uuid
            """,
            assignee_id,
            new_status,
            tid,
        )
        await _record_history(conn, tid, str(user["id"]), "assigned", old_assignee, assignee_id, None)
        if new_status != current_status:
            await _record_history(
                conn, tid, str(user["id"]), "status_changed", current_status, new_status, "Auto-moved on assignment"
            )

    if assignee_id and assignee_id != str(user["id"]):
        ticket_number = _row_get(ticket_row, "ticket_number")
        subject = _row_get(ticket_row, "subject")
        await _notify_user(
            conn,
            bg,
            assignee_id,
            assignee_email,
            "ticket_assigned",
            {
                "ticket_id": tid,
                "ticket_number": ticket_number,
                "subject": subject,
                "is_anonymous": bool(_row_get(ticket_row, "is_anonymous", False)),
            },
            f"[{ticket_number}] Ticket assigned to you: {subject}",
            f"Ticket {ticket_number} ({subject}) has been assigned to you for review and resolution.",
        )

    return await get_ticket_detail(conn, user, tid)


async def update_ticket_priority(
    conn,
    user: dict,
    ticket_id: str,
    req: TicketPriorityUpdateRequest,
) -> Dict[str, Any]:
    require_ticket_manager(user)
    tid = _validate_uuid(ticket_id, "ticket_id")
    ticket_row = await _fetch_ticket_row(conn, tid)

    old_priority = _row_get(ticket_row, "priority")
    new_priority = req.priority.value
    if old_priority == new_priority:
        return await get_ticket_detail(conn, user, tid)

    async with conn.transaction():
        await conn.execute(
            "UPDATE tickets SET priority = $1, updated_at = now() WHERE id = $2::uuid",
            new_priority,
            tid,
        )
        await _record_history(conn, tid, str(user["id"]), "priority_changed", old_priority, new_priority, req.note)

    return await get_ticket_detail(conn, user, tid)


async def update_ticket_status(
    conn,
    user: dict,
    ticket_id: str,
    req: TicketStatusUpdateRequest,
    bg: Optional[BackgroundTasks] = None,
) -> Dict[str, Any]:
    require_ticket_manager(user)
    tid = _validate_uuid(ticket_id, "ticket_id")
    ticket_row = await _fetch_ticket_row(conn, tid)

    current_status = _row_get(ticket_row, "status")
    target_status = req.status
    if current_status == target_status:
        return await get_ticket_detail(conn, user, tid)

    if target_status not in ALLOWED_STATUS_TRANSITIONS.get(current_status, frozenset()):
        raise HTTPException(
            status_code=400,
            detail=f"Invalid status transition from '{current_status}' to '{target_status}'",
        )

    async with conn.transaction():
        await conn.execute(
            "UPDATE tickets SET status = $1, updated_at = now() WHERE id = $2::uuid",
            target_status,
            tid,
        )
        await _record_history(conn, tid, str(user["id"]), "status_changed", current_status, target_status, req.note)

    if target_status == "awaiting_info":
        ticket_number = _row_get(ticket_row, "ticket_number")
        subject = _row_get(ticket_row, "subject")
        await _notify_user(
            conn,
            bg,
            str(_row_get(ticket_row, "created_by")),
            _row_get(ticket_row, "reporter_email"),
            "ticket_status_updated",
            {"ticket_id": tid, "ticket_number": ticket_number, "status": target_status, "note": req.note},
            f"[{ticket_number}] More information requested: {subject}",
            f"HR/Admin requested additional details on your ticket {ticket_number} ({subject}).\n{req.note or ''}".strip(),
        )

    return await get_ticket_detail(conn, user, tid)


async def resolve_ticket(
    conn,
    user: dict,
    ticket_id: str,
    req: TicketResolveRequest,
    bg: Optional[BackgroundTasks] = None,
) -> Dict[str, Any]:
    require_ticket_manager(user)
    tid = _validate_uuid(ticket_id, "ticket_id")
    ticket_row = await _fetch_ticket_row(conn, tid)

    user_id = str(user["id"])
    created_by = str(_row_get(ticket_row, "created_by"))
    current_status = _row_get(ticket_row, "status")
    target_status = req.status  # 'resolved' or 'rejected'

    if target_status not in ALLOWED_STATUS_TRANSITIONS.get(current_status, frozenset()):
        raise HTTPException(
            status_code=400,
            detail=f"Cannot {target_status} a ticket currently in '{current_status}' status",
        )

    # Self-resolution guardrail: prevent HR/Admin from resolving their own ticket when other handlers exist
    if created_by == user_id:
        other_managers = await _get_ticket_manager_users(conn, exclude_user_id=user_id)
        if other_managers:
            raise HTTPException(
                status_code=403,
                detail="You cannot resolve or reject a ticket that you submitted yourself. Please have another HR or Admin handle it.",
            )

    now_utc = datetime.now(timezone.utc)
    async with conn.transaction():
        await conn.execute(
            """
            UPDATE tickets
            SET status = $1,
                resolution_summary = $2,
                resolved_by = $3::uuid,
                resolved_at = $4,
                updated_at = $4
            WHERE id = $5::uuid
            """,
            target_status,
            req.resolution_summary,
            user_id,
            now_utc,
            tid,
        )
        await _record_history(
            conn,
            tid,
            user_id,
            "status_changed",
            current_status,
            target_status,
            req.resolution_summary,
        )

    ticket_number = _row_get(ticket_row, "ticket_number")
    subject = _row_get(ticket_row, "subject")
    ntype = "ticket_resolved" if target_status == "resolved" else "ticket_rejected"
    await _notify_user(
        conn,
        bg,
        created_by,
        _row_get(ticket_row, "reporter_email"),
        ntype,
        {
            "ticket_id": tid,
            "ticket_number": ticket_number,
            "status": target_status,
            "resolution_summary": req.resolution_summary,
        },
        f"[{ticket_number}] Ticket {target_status}: {subject}",
        f"Your ticket {ticket_number} ({subject}) has been {target_status}.\n\nResolution:\n{req.resolution_summary}",
    )

    return await get_ticket_detail(conn, user, tid)


async def close_ticket(conn, user: dict, ticket_id: str) -> Dict[str, Any]:
    tid = _validate_uuid(ticket_id, "ticket_id")
    ticket_row = await _fetch_ticket_row(conn, tid)
    viewer_is_manager = _check_ticket_access(user, ticket_row)
    current_status = _row_get(ticket_row, "status")

    if current_status == "rejected" and not viewer_is_manager:
        raise HTTPException(status_code=403, detail="Only HR or Admin can close a rejected ticket")
    if "closed" not in ALLOWED_STATUS_TRANSITIONS.get(current_status, frozenset()):
        raise HTTPException(
            status_code=400,
            detail=f"Cannot close a ticket currently in '{current_status}' status",
        )

    now_utc = datetime.now(timezone.utc)
    async with conn.transaction():
        await conn.execute(
            "UPDATE tickets SET status = 'closed', closed_at = $1, updated_at = $1 WHERE id = $2::uuid",
            now_utc,
            tid,
        )
        await _record_history(conn, tid, str(user["id"]), "status_changed", current_status, "closed", None)

    return await get_ticket_detail(conn, user, tid)


async def reopen_ticket(
    conn,
    user: dict,
    ticket_id: str,
    req: TicketReopenRequest,
    bg: Optional[BackgroundTasks] = None,
) -> Dict[str, Any]:
    tid = _validate_uuid(ticket_id, "ticket_id")
    ticket_row = await _fetch_ticket_row(conn, tid)
    _check_ticket_access(user, ticket_row)
    current_status = _row_get(ticket_row, "status")

    if current_status not in {"resolved", "rejected"}:
        raise HTTPException(
            status_code=400,
            detail=f"Only resolved or rejected tickets can be reopened (current status: '{current_status}')",
        )

    user_id = str(user["id"])
    now_utc = datetime.now(timezone.utc)
    async with conn.transaction():
        await conn.execute(
            """
            UPDATE tickets
            SET status = 'open',
                resolved_by = NULL,
                resolved_at = NULL,
                closed_at = NULL,
                reopened_count = reopened_count + 1,
                updated_at = $1
            WHERE id = $2::uuid
            """,
            now_utc,
            tid,
        )
        await _record_history(conn, tid, user_id, "reopened", current_status, "open", req.reason)

    ticket_number = _row_get(ticket_row, "ticket_number")
    subject = _row_get(ticket_row, "subject")
    payload = {
        "ticket_id": tid,
        "ticket_number": ticket_number,
        "reason": req.reason,
        "is_anonymous": bool(_row_get(ticket_row, "is_anonymous", False)),
    }
    assigned_to = _row_get(ticket_row, "assigned_to")
    if assigned_to and str(assigned_to) != user_id:
        await _notify_user(
            conn,
            bg,
            str(assigned_to),
            _row_get(ticket_row, "assigned_to_email"),
            "ticket_reopened",
            payload,
            f"[{ticket_number}] Ticket reopened: {subject}",
            f"Ticket {ticket_number} ({subject}) has been reopened.\nReason: {req.reason}",
        )
    else:
        await _notify_managers(
            conn,
            bg,
            "ticket_reopened",
            payload,
            f"[{ticket_number}] Ticket reopened: {subject}",
            f"Ticket {ticket_number} ({subject}) has been reopened.\nReason: {req.reason}",
            exclude_user_id=user_id,
        )

    return await get_ticket_detail(conn, user, tid)


async def get_ticket_summary(conn, user: dict) -> Dict[str, Any]:
    require_ticket_manager(user)

    totals_row = await conn.fetchrow(
        """
        SELECT
            COUNT(*)::int AS total,
            COUNT(*) FILTER (WHERE assigned_to IS NULL AND status IN ('open', 'in_progress', 'awaiting_info'))::int AS unassigned,
            AVG(EXTRACT(EPOCH FROM (resolved_at - created_at)) / 3600.0)
                FILTER (WHERE resolved_at IS NOT NULL) AS avg_resolution_hours
        FROM tickets
        """
    )

    by_status_rows = await conn.fetch("SELECT status AS k, COUNT(*)::int AS v FROM tickets GROUP BY status")
    by_type_rows = await conn.fetch("SELECT ticket_type AS k, COUNT(*)::int AS v FROM tickets GROUP BY ticket_type")
    by_priority_rows = await conn.fetch("SELECT priority AS k, COUNT(*)::int AS v FROM tickets GROUP BY priority")
    by_category_rows = await conn.fetch("SELECT category AS k, COUNT(*)::int AS v FROM tickets GROUP BY category")

    avg_hours = _row_get(totals_row, "avg_resolution_hours")
    return {
        "total": int(_row_get(totals_row, "total", 0) or 0),
        "unassigned": int(_row_get(totals_row, "unassigned", 0) or 0),
        "avg_resolution_hours": round(float(avg_hours), 2) if avg_hours is not None else None,
        "by_status": {_row_get(r, "k"): int(_row_get(r, "v", 0)) for r in by_status_rows},
        "by_type": {_row_get(r, "k"): int(_row_get(r, "v", 0)) for r in by_type_rows},
        "by_priority": {_row_get(r, "k"): int(_row_get(r, "v", 0)) for r in by_priority_rows},
        "by_category": {_row_get(r, "k"): int(_row_get(r, "v", 0)) for r in by_category_rows},
    }
