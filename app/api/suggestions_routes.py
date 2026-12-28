"""Single-tenant employee Suggestion Box routes (anonymous posting, upvotes, HR/Admin review)."""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.db import get_db_pool
from app.features.auth import get_current_user

router = APIRouter(prefix="/suggestions", tags=["Suggestions"])

ALLOWED_CATEGORIES = {"workplace", "culture", "benefits", "tooling", "process", "other"}
ALLOWED_STATUSES = {"open", "under_review", "planned", "implemented", "declined"}


class CreateSuggestionRequest(BaseModel):
    title: str = Field(..., min_length=3, max_length=200)
    description: str = Field(..., min_length=5, max_length=2000)
    category: str = Field("workplace", max_length=40)
    is_anonymous: bool = True


class UpdateSuggestionStatusRequest(BaseModel):
    status: str = Field(..., max_length=30)
    admin_note: Optional[str] = Field(None, max_length=1000)


def _is_reviewer(user: dict) -> bool:
    role = (user.get("role") or "").strip().lower()
    perms = user.get("permissions") or []
    return role in {"admin", "hr", "super_admin"} or "*" in perms or "manage_employees" in perms


def _serialize_suggestion(row: dict, current_user_id: str) -> dict:
    is_anon = bool(row["is_anonymous"])
    return {
        "id": str(row["id"]),
        "title": row["title"],
        "description": row["description"],
        "category": row["category"],
        "is_anonymous": is_anon,
        "author_name": "Anonymous" if is_anon else (row.get("author_name") or "Team member"),
        "is_mine": str(row["author_id"]) == current_user_id if row.get("author_id") else False,
        "status": row["status"],
        "admin_note": row.get("admin_note"),
        "upvote_count": int(row.get("upvote_count") or 0),
        "has_upvoted": bool(row.get("has_upvoted")),
        "created_at": row["created_at"].isoformat() if row.get("created_at") else None,
        "updated_at": row["updated_at"].isoformat() if row.get("updated_at") else None,
    }


@router.get("")
async def list_suggestions(
    status: Optional[str] = Query(default=None),
    category: Optional[str] = Query(default=None),
    user: dict = Depends(get_current_user),
):
    """List suggestions: HR/Admin see all; other employees only see their own."""
    clauses = ["1=1"]
    params: list = [user["id"]]

    if not _is_reviewer(user):
        clauses.append("s.author_id = $1::uuid")

    if status and status.strip().lower() in ALLOWED_STATUSES:
        params.append(status.strip().lower())
        clauses.append(f"s.status = ${len(params)}")
    if category and category.strip().lower() in ALLOWED_CATEGORIES:
        params.append(category.strip().lower())
        clauses.append(f"s.category = ${len(params)}")

    where_sql = " AND ".join(clauses)
    pool = get_db_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            f"""
            SELECT s.*,
                   u.full_name AS author_name,
                   EXISTS(
                       SELECT 1 FROM suggestion_upvotes su
                       WHERE su.suggestion_id = s.id AND su.user_id = $1::uuid
                   ) AS has_upvoted
            FROM suggestions s
            LEFT JOIN users u ON u.id = s.author_id
            WHERE {where_sql}
            ORDER BY s.created_at DESC
            """,
            *params,
        )

    return [_serialize_suggestion(dict(r), str(user["id"])) for r in rows]


@router.post("", status_code=201)
async def create_suggestion(
    req: CreateSuggestionRequest,
    user: dict = Depends(get_current_user),
):
    """Submit a new suggestion (optionally anonymous)."""
    category = req.category.strip().lower()
    if category not in ALLOWED_CATEGORIES:
        raise HTTPException(status_code=400, detail="Invalid suggestion category.")

    pool = get_db_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO suggestions (author_id, title, description, category, is_anonymous)
            VALUES ($1::uuid, $2, $3, $4, $5)
            RETURNING *, FALSE AS has_upvoted
            """,
            user["id"],
            req.title.strip(),
            req.description.strip(),
            category,
            req.is_anonymous,
        )
        author_name = await conn.fetchval(
            "SELECT full_name FROM users WHERE id = $1::uuid", user["id"]
        )

    data = dict(row)
    data["author_name"] = author_name
    return _serialize_suggestion(data, str(user["id"]))


@router.post("/{suggestion_id}/upvote")
async def toggle_suggestion_upvote(
    suggestion_id: str,
    user: dict = Depends(get_current_user),
):
    """Toggle the current user's upvote on a suggestion."""
    pool = get_db_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT author_id FROM suggestions WHERE id = $1::uuid", suggestion_id
        )
        if not row:
            raise HTTPException(status_code=404, detail="Suggestion not found.")
        if not _is_reviewer(user) and str(row["author_id"] or "") != str(user["id"]):
            raise HTTPException(status_code=403, detail="Not permitted to upvote another user's private suggestion.")

        already = await conn.fetchval(
            "SELECT 1 FROM suggestion_upvotes WHERE suggestion_id = $1::uuid AND user_id = $2::uuid",
            suggestion_id,
            user["id"],
        )
        if already:
            await conn.execute(
                "DELETE FROM suggestion_upvotes WHERE suggestion_id = $1::uuid AND user_id = $2::uuid",
                suggestion_id,
                user["id"],
            )
            has_upvoted = False
        else:
            await conn.execute(
                """
                INSERT INTO suggestion_upvotes (suggestion_id, user_id)
                VALUES ($1::uuid, $2::uuid)
                ON CONFLICT DO NOTHING
                """,
                suggestion_id,
                user["id"],
            )
            has_upvoted = True

        new_count = await conn.fetchval(
            """
            UPDATE suggestions
            SET upvote_count = (
                SELECT COUNT(*)::int FROM suggestion_upvotes WHERE suggestion_id = $1::uuid
            ),
            updated_at = now()
            WHERE id = $1::uuid
            RETURNING upvote_count
            """,
            suggestion_id,
        )

    return {"id": suggestion_id, "upvote_count": int(new_count or 0), "has_upvoted": has_upvoted}


@router.patch("/{suggestion_id}/status")
async def update_suggestion_status(
    suggestion_id: str,
    req: UpdateSuggestionStatusRequest,
    user: dict = Depends(get_current_user),
):
    """Update suggestion review status and optional response note (Admin/HR only)."""
    if not _is_reviewer(user):
        raise HTTPException(status_code=403, detail="Only HR or Admin can update suggestion status.")

    next_status = req.status.strip().lower()
    if next_status not in ALLOWED_STATUSES:
        raise HTTPException(status_code=400, detail="Invalid suggestion status.")

    pool = get_db_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            UPDATE suggestions
            SET status = $2,
                admin_note = COALESCE($3, admin_note),
                updated_at = now()
            WHERE id = $1::uuid
            RETURNING *
            """,
            suggestion_id,
            next_status,
            req.admin_note.strip() if req.admin_note is not None else None,
        )
        if not row:
            raise HTTPException(status_code=404, detail="Suggestion not found.")

    return {"status": "success", "id": suggestion_id, "new_status": row["status"], "admin_note": row["admin_note"]}


@router.delete("/{suggestion_id}")
async def delete_suggestion(
    suggestion_id: str,
    user: dict = Depends(get_current_user),
):
    """Allow the author or Admin/HR to remove a suggestion."""
    pool = get_db_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT author_id FROM suggestions WHERE id = $1::uuid", suggestion_id
        )
        if not row:
            raise HTTPException(status_code=404, detail="Suggestion not found.")

        is_owner = row["author_id"] and str(row["author_id"]) == str(user["id"])
        if not is_owner and not _is_reviewer(user):
            raise HTTPException(status_code=403, detail="Not permitted to delete this suggestion.")

        await conn.execute("DELETE FROM suggestions WHERE id = $1::uuid", suggestion_id)

    return {"status": "success", "message": "Suggestion removed."}
