"""
Automated Unit & API Integration Tests for the Onboarding Module.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from typing import Any, Dict, List

import pytest
from fastapi.testclient import TestClient

from app.features.auth import get_current_user
from app.main import app


class InMemoryOnboardingDB:
    def __init__(self):
        self.users: Dict[str, Dict[str, Any]] = {}
        self.tasks: List[Dict[str, Any]] = []

    def add_user(
        self,
        email: str,
        full_name: str,
        role: str,
        manager_id: str | None = None,
        dept: str = "Technology",
        joining_date: date = date(2026, 12, 27),
    ) -> Dict[str, Any]:
        u = {
            "id": str(uuid.uuid4()),
            "email": email,
            "full_name": full_name,
            "role": role,
            "designation": role.replace("_", " ").title(),
            "department": dept,
            "manager_id": manager_id,
            "joining_date": joining_date,
            "buddy_name": "Sunita Naik",
            "permissions": [],
            "is_active": True,
        }
        self.users[u["id"]] = u
        return u


class MockOnboardingConn:
    def __init__(self, db: InMemoryOnboardingDB):
        self.db = db

    async def fetchval(self, query: str, *args):
        q = " ".join(query.lower().split())
        if "select r.name from roles r" in q:
            u = self.db.users.get(str(args[0]))
            return u["role"] if u else ""
        if "select 1 from users where id = $1::uuid and manager_id = $2::uuid" in q:
            u = self.db.users.get(str(args[0]))
            return 1 if u and u.get("manager_id") == str(args[1]) else None
        if "select count(*)::int from onboarding_tasks" in q:
            return len([t for t in self.db.tasks if t["employee_id"] == str(args[0])])
        return None

    async def fetchrow(self, query: str, *args):
        q = " ".join(query.lower().split())
        if "from onboarding_tasks" in q and q.startswith("select id, employee_id"):
            return next((t for t in self.db.tasks if t["id"] == str(args[0])), None)
        if q.startswith("update onboarding_tasks"):
            t = next((x for x in self.db.tasks if x["id"] == str(args[0])), None)
            if not t:
                return None
            if "set is_done = true" in q:
                t["is_done"] = True
                t["completed_at"] = datetime.now(timezone.utc)
                t["completed_by"] = str(args[1])
            else:
                t["is_done"] = False
                t["completed_at"] = None
                t["completed_by"] = None
            return t
        if "from users u" in q and "where u.id = $1::uuid" in q:
            u = self.db.users.get(str(args[0]))
            if not u:
                return None
            my_tasks = [t for t in self.db.tasks if t["employee_id"] == u["id"]]
            return {
                **u,
                "total_tasks": len(my_tasks),
                "completed_tasks": len([t for t in my_tasks if t["is_done"]]),
            }
        return None

    async def fetch(self, query: str, *args):
        q = " ".join(query.lower().split())
        if "select u.id from users u" in q:
            if "u.manager_id = $1::uuid" in q:
                return [
                    {"id": u["id"]}
                    for u in self.db.users.values()
                    if u["id"] == str(args[0]) or u.get("manager_id") == str(args[0])
                ]
            return [{"id": u["id"]} for u in self.db.users.values()]
        if "from onboarding_tasks" in q:
            rows = [t for t in self.db.tasks if t["employee_id"] == str(args[0])]
            rows.sort(key=lambda x: x["sort_order"])
            return rows
        return []

    async def execute(self, query: str, *args):
        q = " ".join(query.lower().split())
        if q.startswith("insert into onboarding_tasks"):
            emp_id, cat, title, owner, offset, order = args
            if not any(
                t["employee_id"] == str(emp_id) and t["category"] == cat and t["title"] == title
                for t in self.db.tasks
            ):
                self.db.tasks.append(
                    {
                        "id": str(uuid.uuid4()),
                        "employee_id": str(emp_id),
                        "category": cat,
                        "title": title,
                        "owner_label": owner,
                        "due_offset_days": int(offset),
                        "sort_order": int(order),
                        "is_done": False,
                        "completed_at": None,
                    }
                )
        return "OK"


class MockPool:
    def __init__(self, db: InMemoryOnboardingDB):
        self.db = db

    def acquire(self):
        conn = MockOnboardingConn(self.db)

        class Ctx:
            async def __aenter__(self):
                return conn

            async def __aexit__(self, exc_type, exc_val, exc_tb):
                return False

        return Ctx()


@pytest.fixture
def ob_env(monkeypatch):
    db = InMemoryOnboardingDB()
    hr = db.add_user("hr@aimploy.in", "Kavita Rao", "hr")
    mgr = db.add_user("mgr@aimploy.in", "Karthik Iyer", "line_manager")
    joiner = db.add_user("tashi@aimploy.in", "Tashi Bhutia", "employee", manager_id=mgr["id"])
    peer = db.add_user("peer@aimploy.in", "Other Peer", "employee")

    async def _noop():
        return None

    pool = MockPool(db)
    monkeypatch.setattr("app.main.init_db", _noop)
    monkeypatch.setattr("app.main.close_db", _noop)
    monkeypatch.setattr("app.api.onboarding_routes.get_db_pool", lambda: pool)

    active = {"u": joiner}
    app.dependency_overrides[get_current_user] = lambda: active["u"]

    with TestClient(app) as client:
        yield {
            "client": client,
            "db": db,
            "as_user": lambda u: active.update(u=u),
            "hr": hr,
            "mgr": mgr,
            "joiner": joiner,
            "peer": peer,
        }

    app.dependency_overrides.clear()


def test_onboarding_seeding_toggle_and_rbac(ob_env):
    c, as_user = ob_env["client"], ob_env["as_user"]
    hr, mgr, joiner, peer = ob_env["hr"], ob_env["mgr"], ob_env["joiner"], ob_env["peer"]

    # Joiner sees only their own seeded 12-task checklist
    as_user(joiner)
    lst = c.get("/onboarding").json()["items"]
    assert [x["employee_id"] for x in lst] == [joiner["id"]]
    assert lst[0]["total_tasks"] == 12
    assert lst[0]["completed_tasks"] == 0
    assert lst[0]["percent"] == 0

    detail = c.get(f"/onboarding/{joiner['id']}").json()
    assert len(detail["tasks"]) == 12
    first_task = detail["tasks"][0]
    assert first_task["due_date"] == "2026-12-22"  # 2026-12-27 - 5 days

    # Peer cannot view or toggle joiner's checklist
    as_user(peer)
    assert c.get(f"/onboarding/{joiner['id']}").status_code == 403
    assert c.patch(f"/onboarding/tasks/{first_task['id']}", json={"is_done": True}).status_code == 403

    # Joiner toggles task -> percent updates cleanly
    as_user(joiner)
    toggled = c.patch(f"/onboarding/tasks/{first_task['id']}", json={"is_done": True}).json()
    assert toggled["task"]["is_done"] is True
    assert toggled["employee"]["completed_tasks"] == 1
    assert toggled["employee"]["percent"] == 8

    # Line manager sees self + direct report
    as_user(mgr)
    mgr_ids = {x["employee_id"] for x in c.get("/onboarding").json()["items"]}
    assert joiner["id"] in mgr_ids and mgr["id"] in mgr_ids and peer["id"] not in mgr_ids

    # HR sees all active employees and can toggle tasks
    as_user(hr)
    hr_ids = {x["employee_id"] for x in c.get("/onboarding").json()["items"]}
    assert len(hr_ids) == 4
    assert c.patch(f"/onboarding/tasks/{first_task['id']}", json={"is_done": False}).json()["task"]["is_done"] is False
