from __future__ import annotations

import uuid
from datetime import date, timedelta
from typing import List, Optional

from fastapi import HTTPException

from app.utils.permissions import MANAGE_EMPLOYEES, has_permission

# Exact 5-category, 12-task Arrakis default onboarding checklist
DEFAULT_ONBOARDING_TASKS = [
    # Documents
    ("documents", "Sign employment contract and offer letter", "New joiner", -5, 1),
    ("documents", "Submit PAN, Aadhaar and address proof copies", "New joiner", -2, 2),
    # Equipment and accounts
    ("equipment", "Provision laptop and access badge", "IT", 0, 3),
    ("equipment", "Set up email, chat and VPN access", "IT", 1, 4),
    # Meet the team
    ("team", "Meet your onboarding buddy", "New joiner", 1, 5),
    ("team", "Welcome lunch with the team", "Manager", 2, 6),
    ("team", "30-day check-in with manager", "Manager", 30, 7),
    # Policies
    ("policies", "Enrol in group health insurance", "HR", 4, 8),
    ("policies", "Code of conduct and data privacy training", "New joiner", 7, 9),
    ("policies", "Register bank account and PF (UAN) details for salary transfer", "HR", 10, 10),
    # Training
    ("training", "Complete venture portfolio walkthrough", "New joiner", 5, 11),
    ("training", "Agree role-specific 30-60-90 day plan", "Manager", 12, 12),
]


def _validate_uuid(val: str, label: str = "id") -> str:
    try:
        return str(uuid.UUID(str(val)))
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Invalid {label}")


def _compute_stage(completed: int, total: int) -> int:
    if total <= 0 or completed <= 0:
        return 0
    if completed >= total:
        return 3
    pct = (completed / total) * 100
    if pct >= 70:
        return 2
    if pct >= 25:
        return 1
    return 0


def _format_due_date(joining_date: Optional[date], offset_days: int) -> Optional[str]:
    if not joining_date:
        return None
    if isinstance(joining_date, str):
        try:
            joining_date = date.fromisoformat(joining_date[:10])
        except ValueError:
            return None
    return (joining_date + timedelta(days=int(offset_days))).isoformat()


async def _get_caller_role(conn, user_id: str) -> str:
    role = await conn.fetchval(
        """
        SELECT r.name FROM roles r
        JOIN users u ON u.role_id = r.id
        WHERE u.id = $1::uuid
        """,
        user_id,
    )
    return (role or "").lower().strip()


async def _can_manage_employee_onboarding(conn, user: dict, employee_id: str) -> bool:
    if str(user["id"]) == str(employee_id):
        return True
    if has_permission(user, MANAGE_EMPLOYEES):
        return True
    role = await _get_caller_role(conn, str(user["id"]))
    if role in ("admin", "hr"):
        return True
    if role in ("line_manager", "manager"):
        is_report = await conn.fetchval(
            "SELECT 1 FROM users WHERE id = $1::uuid AND manager_id = $2::uuid",
            employee_id,
            user["id"],
        )
        return is_report is not None
    return False


async def _ensure_default_tasks(conn, employee_id: str) -> None:
    count = await conn.fetchval(
        "SELECT COUNT(*)::int FROM onboarding_tasks WHERE employee_id = $1::uuid",
        employee_id,
    )
    if count and int(count) > 0:
        return

    for category, title, owner_label, offset_days, sort_order in DEFAULT_ONBOARDING_TASKS:
        await conn.execute(
            """
            INSERT INTO onboarding_tasks (
                employee_id, category, title, owner_label, due_offset_days, sort_order
            )
            VALUES ($1::uuid, $2, $3, $4, $5, $6)
            ON CONFLICT (employee_id, category, title) DO NOTHING
            """,
            employee_id,
            category,
            title,
            owner_label,
            offset_days,
            sort_order,
        )


def _format_summary(row) -> dict:
    total = int(row.get("total_tasks") or 0)
    completed = int(row.get("completed_tasks") or 0)
    pct = round((completed / total) * 100) if total > 0 else 0
    jd = row.get("joining_date")
    return {
        "employee_id": str(row["id"]),
        "full_name": row.get("full_name") or row["email"],
        "email": row["email"],
        "role": row.get("role"),
        "designation": row.get("designation"),
        "department": row.get("department"),
        "joining_date": jd.isoformat() if isinstance(jd, date) else (str(jd)[:10] if jd else None),
        "buddy_name": row.get("buddy_name"),
        "total_tasks": total,
        "completed_tasks": completed,
        "percent": pct,
        "stage": _compute_stage(completed, total),
    }


def _format_task(row, joining_date: Optional[date]) -> dict:
    completed_at = row.get("completed_at")
    return {
        "id": str(row["id"]),
        "employee_id": str(row["employee_id"]),
        "category": row["category"],
        "title": row["title"],
        "owner_label": row["owner_label"],
        "due_offset_days": int(row.get("due_offset_days") or 0),
        "due_date": _format_due_date(joining_date, int(row.get("due_offset_days") or 0)),
        "sort_order": int(row.get("sort_order") or 0),
        "is_done": bool(row.get("is_done")),
        "completed_at": completed_at.isoformat() if hasattr(completed_at, "isoformat") else completed_at,
    }


async def _fetch_summary_row(conn, employee_id: str) -> dict:
    row = await conn.fetchrow(
        """
        SELECT
            u.id, u.full_name, u.email, u.designation, u.joining_date,
            r.name AS role,
            d.name AS department,
            COALESCE(h.full_name, m.full_name) AS buddy_name,
            (SELECT COUNT(*)::int FROM onboarding_tasks ot WHERE ot.employee_id = u.id) AS total_tasks,
            (SELECT COUNT(*)::int FROM onboarding_tasks ot WHERE ot.employee_id = u.id AND ot.is_done = true) AS completed_tasks
        FROM users u
        LEFT JOIN roles r ON r.id = u.role_id
        LEFT JOIN departments d ON d.id = u.department_id
        LEFT JOIN users m ON m.id = u.manager_id
        LEFT JOIN users h ON h.id = d.hr_id
        WHERE u.id = $1::uuid
        """,
        employee_id,
    )
    if not row:
        raise HTTPException(status_code=404, detail="Employee not found")
    return dict(row)


async def list_onboarding(conn, user: dict) -> dict:
    caller_role = await _get_caller_role(conn, str(user["id"]))
    is_admin_hr = caller_role in ("admin", "hr") or has_permission(user, MANAGE_EMPLOYEES)

    if is_admin_hr:
        user_rows = await conn.fetch(
            """
            SELECT u.id
            FROM users u
            WHERE u.is_active = true
            ORDER BY u.joining_date DESC NULLS LAST, u.created_at DESC
            LIMIT 25
            """
        )
    elif caller_role in ("line_manager", "manager"):
        user_rows = await conn.fetch(
            """
            SELECT u.id
            FROM users u
            WHERE u.is_active = true AND (u.id = $1::uuid OR u.manager_id = $1::uuid)
            ORDER BY u.joining_date DESC NULLS LAST, u.created_at DESC
            LIMIT 25
            """,
            user["id"],
        )
    else:
        user_rows = [{"id": user["id"]}]

    items: List[dict] = []
    for ur in user_rows:
        emp_id = str(ur["id"])
        await _ensure_default_tasks(conn, emp_id)
        summary_row = await _fetch_summary_row(conn, emp_id)
        items.append(_format_summary(summary_row))

    return {"items": items}


async def get_onboarding_detail(conn, user: dict, employee_id: str) -> dict:
    emp_id = _validate_uuid(employee_id, "employee_id")
    if not await _can_manage_employee_onboarding(conn, user, emp_id):
        raise HTTPException(status_code=403, detail="Not authorized to view this onboarding checklist")

    await _ensure_default_tasks(conn, emp_id)
    summary_row = await _fetch_summary_row(conn, emp_id)
    task_rows = await conn.fetch(
        """
        SELECT id, employee_id, category, title, owner_label,
               due_offset_days, sort_order, is_done, completed_at
        FROM onboarding_tasks
        WHERE employee_id = $1::uuid
        ORDER BY sort_order ASC, created_at ASC
        """,
        emp_id,
    )
    jd = summary_row.get("joining_date")
    return {
        "employee": _format_summary(summary_row),
        "tasks": [_format_task(r, jd) for r in task_rows],
    }


async def toggle_onboarding_task(conn, user: dict, task_id: str, is_done: bool) -> dict:
    tid = _validate_uuid(task_id, "task_id")
    existing = await conn.fetchrow(
        "SELECT id, employee_id FROM onboarding_tasks WHERE id = $1::uuid",
        tid,
    )
    if not existing:
        raise HTTPException(status_code=404, detail="Onboarding task not found")

    emp_id = str(existing["employee_id"])
    if not await _can_manage_employee_onboarding(conn, user, emp_id):
        raise HTTPException(status_code=403, detail="Not authorized to update this checklist")

    if is_done:
        updated = await conn.fetchrow(
            """
            UPDATE onboarding_tasks
            SET is_done = true, completed_at = now(), completed_by = $2::uuid
            WHERE id = $1::uuid
            RETURNING id, employee_id, category, title, owner_label,
                      due_offset_days, sort_order, is_done, completed_at
            """,
            tid,
            user["id"],
        )
    else:
        updated = await conn.fetchrow(
            """
            UPDATE onboarding_tasks
            SET is_done = false, completed_at = NULL, completed_by = NULL
            WHERE id = $1::uuid
            RETURNING id, employee_id, category, title, owner_label,
                      due_offset_days, sort_order, is_done, completed_at
            """,
            tid,
        )

    summary_row = await _fetch_summary_row(conn, emp_id)
    return {
        "task": _format_task(updated, summary_row.get("joining_date")),
        "employee": _format_summary(summary_row),
    }
