from __future__ import annotations

import uuid
from typing import Any, Dict, List, Optional

from fastapi import BackgroundTasks, HTTPException

from app.datamodels.kudos_models import KudosCreateRequest
from app.features.notifications import create_db_notification, send_email_background

_ROLE_ALIASES: Dict[str, str] = {
    "admin": "admin",
    "super_admin": "admin",
    "system_admin": "admin",
    "hr": "hr",
    "hr_admin": "hr",
    "hr_manager": "hr",
    "human_resources": "hr",
}

_KUDOS_SELECT_SQL = """
    SELECT
        k.id,
        k.sender_id,
        k.recipient_id,
        k.message,
        k.value_tag,
        k.created_at,
        u_s.full_name AS sender_name,
        u_s.email AS sender_email,
        r_s.name AS sender_role,
        u_s.designation AS sender_designation,
        d_s.name AS sender_department_name,
        u_r.full_name AS recipient_name,
        u_r.email AS recipient_email,
        r_r.name AS recipient_role,
        u_r.designation AS recipient_designation,
        d_r.name AS recipient_department_name
    FROM kudos k
    JOIN users u_s ON u_s.id = k.sender_id
    LEFT JOIN roles r_s ON r_s.id = u_s.role_id
    LEFT JOIN departments d_s ON d_s.id = u_s.department_id
    JOIN users u_r ON u_r.id = k.recipient_id
    LEFT JOIN roles r_r ON r_r.id = u_r.role_id
    LEFT JOIN departments d_r ON d_r.id = u_r.department_id
"""


def _row_get(row: Any, key: str, default: Any = None) -> Any:
    if row is None:
        return default
    if isinstance(row, dict):
        return row.get(key, default)
    try:
        return row[key]
    except (KeyError, IndexError):
        return default


def _validate_uuid(value: str, field_name: str = "id") -> str:
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(status_code=400, detail=f"Invalid UUID for {field_name}")


def _is_moderator(user: dict) -> bool:
    raw = str(user.get("role") or "").strip().lower()
    return _ROLE_ALIASES.get(raw, raw) in {"admin", "hr"}


def _serialize_kudos(row: Any) -> Dict[str, Any]:
    return {
        "id": str(_row_get(row, "id")),
        "sender": {
            "id": str(_row_get(row, "sender_id")),
            "full_name": _row_get(row, "sender_name"),
            "email": _row_get(row, "sender_email"),
            "role": _row_get(row, "sender_role"),
            "designation": _row_get(row, "sender_designation"),
            "department_name": _row_get(row, "sender_department_name"),
        },
        "recipient": {
            "id": str(_row_get(row, "recipient_id")),
            "full_name": _row_get(row, "recipient_name"),
            "email": _row_get(row, "recipient_email"),
            "role": _row_get(row, "recipient_role"),
            "designation": _row_get(row, "recipient_designation"),
            "department_name": _row_get(row, "recipient_department_name"),
        },
        "message": _row_get(row, "message"),
        "value_tag": _row_get(row, "value_tag") or "Appreciation",
        "created_at": _row_get(row, "created_at"),
    }


async def list_kudos(
    conn,
    user: dict,
    *,
    scope: str = "all",
    value_tag: Optional[str] = None,
    search: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
) -> Dict[str, Any]:
    limit = max(1, min(int(limit), 100))
    offset = max(0, int(offset))
    scope_key = (scope or "all").strip().lower()

    conditions: List[str] = []
    params: List[Any] = []

    def add_cond(sql: str, val: Any):
        params.append(val)
        conditions.append(sql.format(idx=len(params)))

    if scope_key == "received":
        add_cond("k.recipient_id = ${idx}::uuid", str(user["id"]))
    elif scope_key == "given":
        add_cond("k.sender_id = ${idx}::uuid", str(user["id"]))
    elif scope_key != "all":
        raise HTTPException(status_code=400, detail="scope must be 'all', 'received', or 'given'")

    if value_tag and value_tag.strip():
        add_cond("LOWER(k.value_tag) = LOWER(${idx})", value_tag.strip())

    if search and search.strip():
        term = f"%{search.strip()}%"
        params.append(term)
        idx = len(params)
        conditions.append(
            f"(k.message ILIKE ${idx} OR k.value_tag ILIKE ${idx} OR u_s.full_name ILIKE ${idx} OR u_r.full_name ILIKE ${idx})"
        )

    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    total = await conn.fetchval(
        f"""
        SELECT COUNT(*)::int
        FROM kudos k
        JOIN users u_s ON u_s.id = k.sender_id
        JOIN users u_r ON u_r.id = k.recipient_id
        {where_clause}
        """,
        *params,
    )

    page_params = [*params, limit, offset]
    rows = await conn.fetch(
        f"""
        {_KUDOS_SELECT_SQL}
        {where_clause}
        ORDER BY k.created_at DESC
        LIMIT ${len(params) + 1} OFFSET ${len(params) + 2}
        """,
        *page_params,
    )

    return {
        "items": [_serialize_kudos(r) for r in rows],
        "total": int(total or 0),
        "limit": limit,
        "offset": offset,
    }


async def list_latest_kudos(conn, limit: int = 2) -> List[Dict[str, Any]]:
    capped = max(1, min(int(limit), 20))
    rows = await conn.fetch(
        f"""
        {_KUDOS_SELECT_SQL}
        ORDER BY k.created_at DESC
        LIMIT $1
        """,
        capped,
    )
    return [_serialize_kudos(r) for r in rows]


async def list_recipients(conn, user: dict) -> List[Dict[str, Any]]:
    rows = await conn.fetch(
        """
        SELECT
            u.id,
            u.full_name,
            u.email,
            u.designation,
            d.name AS department_name
        FROM users u
        LEFT JOIN departments d ON d.id = u.department_id
        WHERE u.is_active = true AND u.id <> $1::uuid
        ORDER BY u.full_name ASC NULLS LAST, u.email ASC
        """,
        str(user["id"]),
    )
    return [
        {
            "id": str(_row_get(r, "id")),
            "full_name": _row_get(r, "full_name"),
            "email": _row_get(r, "email"),
            "designation": _row_get(r, "designation"),
            "department_name": _row_get(r, "department_name"),
        }
        for r in rows
    ]


async def create_kudos(
    conn,
    user: dict,
    req: KudosCreateRequest,
    bg: Optional[BackgroundTasks] = None,
) -> Dict[str, Any]:
    sender_id = str(user["id"])
    recipient_id = _validate_uuid(req.recipient_id, "recipient_id")

    if sender_id == recipient_id:
        raise HTTPException(status_code=400, detail="You cannot give kudos to yourself")

    recipient = await conn.fetchrow(
        "SELECT id, full_name, email FROM users WHERE id = $1::uuid AND is_active = true",
        recipient_id,
    )
    if not recipient:
        raise HTTPException(status_code=404, detail="Recipient not found")

    sender_row = await conn.fetchrow("SELECT full_name FROM users WHERE id = $1::uuid", sender_id)
    sender_name = _row_get(sender_row, "full_name") or user.get("email") or "A teammate"

    inserted = await conn.fetchrow(
        """
        INSERT INTO kudos (sender_id, recipient_id, message, value_tag)
        VALUES ($1::uuid, $2::uuid, $3, $4)
        RETURNING id
        """,
        sender_id,
        recipient_id,
        req.message,
        req.value_tag,
    )
    kudos_id = str(_row_get(inserted, "id"))

    row = await conn.fetchrow(f"{_KUDOS_SELECT_SQL} WHERE k.id = $1::uuid", kudos_id)

    try:
        payload = {
            "kudos_id": kudos_id,
            "sender_name": sender_name,
            "value_tag": req.value_tag,
            "message": req.message[:140],
        }
        await create_db_notification(conn, recipient_id, "kudos_received", payload)
        recipient_email = _row_get(recipient, "email")
        if recipient_email:
            send_email_background(
                bg,
                recipient_email,
                f"You received kudos from {sender_name}",
                f"{sender_name} recognised you for {req.value_tag}:\n\n\"{req.message}\"",
            )
    except Exception:
        pass

    return _serialize_kudos(row)


async def delete_kudos(conn, user: dict, kudos_id: str) -> Dict[str, Any]:
    kid = _validate_uuid(kudos_id, "kudos_id")
    existing = await conn.fetchrow("SELECT id, sender_id FROM kudos WHERE id = $1::uuid", kid)
    if not existing:
        raise HTTPException(status_code=404, detail="Kudos not found")

    if str(_row_get(existing, "sender_id")) != str(user["id"]) and not _is_moderator(user):
        raise HTTPException(status_code=403, detail="Only the sender, HR, or Admin can delete this kudos")

    await conn.execute("DELETE FROM kudos WHERE id = $1::uuid", kid)
    return {"status": "success", "id": kid}
