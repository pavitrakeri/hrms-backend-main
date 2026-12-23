"""Tests for single-tenant Suggestion Box endpoints."""

from contextlib import asynccontextmanager
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient

from app.features.auth import create_access_token
from app.main import app


def _make_token(role: str, user_id: str = "11111111-1111-1111-1111-111111111111") -> str:
    token, _ = create_access_token(
        user_id=user_id,
        role=role,
        email=f"{role}@arrakis.com",
        password_reset_required=False,
        permissions=[] if role == "employee" else ["manage_employees"],
    )
    return token


def _fake_pool(conn):
    @asynccontextmanager
    async def _acquire():
        yield conn

    pool = MagicMock()
    pool.acquire = _acquire
    return pool


def _auth_pool(role: str = "employee", user_id: str = "11111111-1111-1111-1111-111111111111"):
    conn = MagicMock()
    conn.fetchrow = AsyncMock(
        return_value={
            "id": user_id,
            "email": f"{role}@arrakis.com",
            "role": role,
            "permissions": [] if role == "employee" else ["manage_employees"],
        }
    )
    return _fake_pool(conn)


def test_create_anonymous_suggestion_masks_author():
    emp_token = _make_token("employee")
    now = datetime.now(timezone.utc)
    mock_conn = MagicMock()
    mock_conn.fetchrow = AsyncMock(
        return_value={
            "id": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
            "author_id": "11111111-1111-1111-1111-111111111111",
            "title": "Quiet focus mornings",
            "description": "Keep Wednesday mornings meeting-free.",
            "category": "culture",
            "is_anonymous": True,
            "status": "open",
            "admin_note": None,
            "upvote_count": 0,
            "has_upvoted": False,
            "created_at": now,
            "updated_at": now,
        }
    )
    mock_conn.fetchval = AsyncMock(return_value="Real Name")

    with (
        patch("app.features.auth.get_db_pool", return_value=_auth_pool("employee")),
        patch("app.api.suggestions_routes.get_db_pool", return_value=_fake_pool(mock_conn)),
    ):
        client = TestClient(app)
        resp = client.post(
            "/suggestions",
            headers={"Authorization": f"Bearer {emp_token}"},
            json={
                "title": "Quiet focus mornings",
                "description": "Keep Wednesday mornings meeting-free.",
                "category": "culture",
                "is_anonymous": True,
            },
        )
        assert resp.status_code == 201
        body = resp.json()
        assert body["author_name"] == "Anonymous"
        assert body["is_anonymous"] is True
        assert body["is_mine"] is True


def test_status_update_requires_hr_or_admin():
    emp_token = _make_token("employee")
    with patch("app.features.auth.get_db_pool", return_value=_auth_pool("employee")):
        client = TestClient(app)
        resp = client.patch(
            "/suggestions/aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa/status",
            headers={"Authorization": f"Bearer {emp_token}"},
            json={"status": "implemented"},
        )
        assert resp.status_code == 403


def test_employee_list_filters_to_own_suggestions_only():
    emp_token = _make_token("employee")
    hr_token = _make_token("hr")

    emp_conn = MagicMock()
    emp_conn.fetch = AsyncMock(return_value=[])
    hr_conn = MagicMock()
    hr_conn.fetch = AsyncMock(return_value=[])

    with (
        patch("app.features.auth.get_db_pool", return_value=_auth_pool("employee")),
        patch("app.api.suggestions_routes.get_db_pool", return_value=_fake_pool(emp_conn)),
    ):
        client = TestClient(app)
        resp = client.get("/suggestions", headers={"Authorization": f"Bearer {emp_token}"})
        assert resp.status_code == 200
        sql_emp = emp_conn.fetch.call_args[0][0]
        assert "s.author_id = $1::uuid" in sql_emp

    with (
        patch("app.features.auth.get_db_pool", return_value=_auth_pool("hr")),
        patch("app.api.suggestions_routes.get_db_pool", return_value=_fake_pool(hr_conn)),
    ):
        client = TestClient(app)
        resp = client.get("/suggestions", headers={"Authorization": f"Bearer {hr_token}"})
        assert resp.status_code == 200
        sql_hr = hr_conn.fetch.call_args[0][0]
        assert "s.author_id = $1::uuid" not in sql_hr
