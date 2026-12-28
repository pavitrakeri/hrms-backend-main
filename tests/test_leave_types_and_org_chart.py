"""
Unit tests for DELETE /settings/leave-types/{id} and GET /org-chart.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from fastapi.testclient import TestClient

from app.features.auth import get_current_user
from app.main import app


class FakeConn:
    def __init__(self, leave_types, in_use_ids, org_rows):
        self.leave_types = leave_types
        self.in_use_ids = in_use_ids
        self.org_rows = org_rows
        self.deleted_balances = []
        self.deleted_types = []

    @asynccontextmanager
    async def transaction(self):
        yield self

    async def fetchval(self, query: str, *args):
        if "FROM leave_types WHERE id" in query:
            return 1 if args[0] in self.leave_types else None
        if "FROM leaves WHERE leave_type_id" in query:
            return 2 if args[0] in self.in_use_ids else 0
        return None

    async def execute(self, query: str, *args):
        if "DELETE FROM leave_balance" in query:
            self.deleted_balances.append(args[0])
        elif "DELETE FROM leave_types" in query:
            self.deleted_types.append(args[0])
            self.leave_types.pop(args[0], None)

    async def fetch(self, query: str, *args):
        if "FROM users u" in query:
            return self.org_rows
        return []


class FakePool:
    def __init__(self, conn: FakeConn):
        self._conn = conn

    @asynccontextmanager
    async def acquire(self):
        yield self._conn


def _make_client(role: str, conn: FakeConn) -> TestClient:
    app.dependency_overrides[get_current_user] = lambda: {
        "id": "00000000-0000-0000-0000-000000000001",
        "email": f"{role}@arrakis.com",
        "role": role,
        "permissions": [],
    }
    return TestClient(app)


def test_delete_leave_type_forbidden_for_employee(monkeypatch):
    conn = FakeConn({1: "sick"}, set(), [])
    monkeypatch.setattr("app.main.get_db_pool", lambda: FakePool(conn))
    client = _make_client("employee", conn)
    try:
        res = client.delete("/settings/leave-types/1")
        assert res.status_code == 403
    finally:
        app.dependency_overrides.clear()


def test_delete_leave_type_not_found(monkeypatch):
    conn = FakeConn({1: "sick"}, set(), [])
    monkeypatch.setattr("app.main.get_db_pool", lambda: FakePool(conn))
    client = _make_client("admin", conn)
    try:
        res = client.delete("/settings/leave-types/999")
        assert res.status_code == 404
    finally:
        app.dependency_overrides.clear()


def test_delete_leave_type_conflict_when_in_use(monkeypatch):
    conn = FakeConn({1: "sick"}, {1}, [])
    monkeypatch.setattr("app.main.get_db_pool", lambda: FakePool(conn))
    client = _make_client("admin", conn)
    try:
        res = client.delete("/settings/leave-types/1")
        assert res.status_code == 409
    finally:
        app.dependency_overrides.clear()


def test_delete_leave_type_success_for_admin(monkeypatch):
    conn = FakeConn({3: "test leave"}, set(), [])
    monkeypatch.setattr("app.main.get_db_pool", lambda: FakePool(conn))
    client = _make_client("admin", conn)
    try:
        res = client.delete("/settings/leave-types/3")
        assert res.status_code == 200
        assert conn.deleted_balances == [3]
        assert conn.deleted_types == [3]
    finally:
        app.dependency_overrides.clear()


def test_org_chart_accessible_to_employee(monkeypatch):
    org_rows = [
        {
            "id": "u1",
            "email": "admin@arrakis.com",
            "full_name": "Paul Atreides",
            "role": "admin",
            "department": "Executive",
            "manager_email": None,
            "designation": "Managing Director",
            "office_location": "Arrakeen",
            "is_active": True,
        }
    ]
    conn = FakeConn({}, set(), org_rows)
    monkeypatch.setattr("app.main.get_db_pool", lambda: FakePool(conn))
    client = _make_client("employee", conn)
    try:
        res = client.get("/org-chart")
        assert res.status_code == 200
        data = res.json()
        assert len(data["employees"]) == 1
        assert data["employees"][0]["email"] == "admin@arrakis.com"
    finally:
        app.dependency_overrides.clear()
