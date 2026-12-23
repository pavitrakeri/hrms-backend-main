"""
Automated API Tests for Task Assignment RBAC & Personal Task Support.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List

import pytest
from fastapi.testclient import TestClient

from app.features.auth import get_current_user
from app.main import app


class InMemoryTasksDB:
    def __init__(self):
        self.users: Dict[str, Dict[str, Any]] = {}
        self.projects: Dict[str, Dict[str, Any]] = {}
        self.tasks: List[Dict[str, Any]] = []
        self.notifications: List[Dict[str, Any]] = []

    def add_user(self, email: str, full_name: str, role: str) -> Dict[str, Any]:
        u = {
            "id": str(uuid.uuid4()),
            "email": email,
            "full_name": full_name,
            "role": role,
            "designation": role.replace("_", " ").title(),
            "permissions": [],
            "is_active": True,
        }
        self.users[u["id"]] = u
        return u

    def _hydrate(self, t: Dict[str, Any]) -> Dict[str, Any]:
        cu = self.users[t["created_by"]]
        au = self.users.get(t["assignee_id"]) if t.get("assignee_id") else None
        p = self.projects.get(t["project_id"]) if t.get("project_id") else None
        return {
            **t,
            "project_name": p["name"] if p else None,
            "creator_email": cu["email"],
            "creator_name": cu["full_name"],
            "assignee_email": au["email"] if au else None,
            "assignee_name": au["full_name"] if au else None,
        }


class MockTasksConn:
    def __init__(self, db: InMemoryTasksDB):
        self.db = db

    async def fetchval(self, query: str, *args):
        q = " ".join(query.lower().split())
        if "select r.name from roles r" in q:
            u = self.db.users.get(str(args[0]))
            return u["role"] if u else ""
        if "select status from projects where id = $1" in q:
            p = self.db.projects.get(str(args[0]))
            return p["status"] if p else None
        return None

    async def fetchrow(self, query: str, *args):
        q = " ".join(query.lower().split())
        if q.startswith("select id from users where id = $1"):
            u = self.db.users.get(str(args[0]))
            return u if u and u.get("is_active") else None
        if q.startswith("insert into tasks"):
            t = {
                "id": str(uuid.uuid4()),
                "project_id": str(args[0]) if args[0] else None,
                "title": args[1],
                "description": args[2],
                "assignee_id": str(args[3]) if args[3] else None,
                "created_by": str(args[4]),
                "start_date": args[5],
                "due_date": args[6],
                "status": args[7],
                "timer_started_at": None,
                "time_spent_seconds": 0,
                "created_at": datetime.now(timezone.utc),
                "updated_at": datetime.now(timezone.utc),
            }
            self.db.tasks.append(t)
            return {"id": t["id"]}
        if "from tasks t" in q and "where t.id = $1" in q:
            t = next((x for x in self.db.tasks if x["id"] == str(args[0])), None)
            return self.db._hydrate(t) if t else None
        return None

    async def fetch(self, query: str, *args):
        q = " ".join(query.lower().split())
        if "from users u" in q and "left join roles r" in q:
            if "where u.id = $1" in q:
                u = self.db.users.get(str(args[0]))
                return [u] if u and u.get("is_active") else []
            return [u for u in self.db.users.values() if u.get("is_active")]
        if "from tasks t" in q:
            caller = str(args[0])
            if "t.created_by = $1 and t.assignee_id is distinct from $1" in q:
                rows = [t for t in self.db.tasks if t["created_by"] == caller and t["assignee_id"] != caller]
            else:
                rows = [t for t in self.db.tasks if t["assignee_id"] == caller]
            return [self.db._hydrate(r) for r in rows]
        return []

    async def execute(self, query: str, *args):
        q = " ".join(query.lower().split())
        if q.startswith("insert into notifications"):
            self.db.notifications.append({
                "user_id": str(args[0]),
                "type": args[1],
                "payload": json.loads(args[2]) if isinstance(args[2], str) else args[2],
            })
        elif q.startswith("update tasks set"):
            tid = str(args[-1])
            t = next((x for x in self.db.tasks if x["id"] == tid), None)
            if t:
                set_part = query.split("SET", 1)[1].split("WHERE", 1)[0]
                for i, part in enumerate(set_part.split(",")):
                    col = part.split("=")[0].strip()
                    if col in ("title", "description", "assignee_id", "start_date", "due_date", "status"):
                        t[col] = str(args[i]) if col == "assignee_id" and args[i] else args[i]
        return "OK"


class MockPool:
    def __init__(self, db: InMemoryTasksDB):
        self.db = db

    def acquire(self):
        conn = MockTasksConn(self.db)

        class Ctx:
            async def __aenter__(self):
                return conn

            async def __aexit__(self, exc_type, exc_val, exc_tb):
                return False

        return Ctx()


@pytest.fixture
def tasks_env(monkeypatch):
    db = InMemoryTasksDB()
    emp = db.add_user("emp@aimploy.in", "Emp One", "employee")
    peer = db.add_user("peer@aimploy.in", "Peer Two", "employee")
    mgr = db.add_user("mgr@aimploy.in", "Mgr Three", "manager")
    lmgr = db.add_user("lmgr@aimploy.in", "Line Mgr", "line_manager")
    hr = db.add_user("hr@aimploy.in", "HR Four", "hr")
    admin = db.add_user("admin@aimploy.in", "Admin Five", "admin")

    async def _noop():
        return None

    pool = MockPool(db)
    monkeypatch.setattr("app.main.init_db", _noop)
    monkeypatch.setattr("app.main.close_db", _noop)
    monkeypatch.setattr("app.api.projects_routes.get_db_pool", lambda: pool)

    active = {"u": emp}
    app.dependency_overrides[get_current_user] = lambda: active["u"]

    with TestClient(app) as client:
        yield {
            "client": client,
            "db": db,
            "as_user": lambda u: active.update(u=u),
            "emp": emp,
            "peer": peer,
            "mgr": mgr,
            "lmgr": lmgr,
            "hr": hr,
            "admin": admin,
        }

    app.dependency_overrides.clear()


def test_task_assignment_rbac_and_personal_tasks(tasks_env):
    c, db, as_user = tasks_env["client"], tasks_env["db"], tasks_env["as_user"]
    emp, peer = tasks_env["emp"], tasks_env["peer"]
    mgr, lmgr, hr, admin = tasks_env["mgr"], tasks_env["lmgr"], tasks_env["hr"], tasks_env["admin"]

    # Regular employee: assignees only returns self
    as_user(emp)
    info = c.get("/tasks/assignees").json()
    assert info["can_assign_others"] is False
    assert [a["id"] for a in info["assignees"]] == [emp["id"]]

    # Regular employee CAN add their own personal task (no project_id)
    own = c.post("/tasks", json={"title": "Prepare weekly notes"})
    assert own.status_code == 200
    own_task_id = own.json()["task_id"]
    my_tasks = c.get("/tasks/my").json()["tasks"]
    assert any(t["id"] == own_task_id and t["project_id"] is None for t in my_tasks)

    # Regular employee CANNOT assign a task to another employee on create or update
    assert c.post("/tasks", json={"title": "Do this for me", "assignee_id": peer["id"]}).status_code == 403
    assert c.put(f"/tasks/{own_task_id}", json={"assignee_id": peer["id"]}).status_code == 403

    # Admin, HR, Manager, and Line Manager CAN assign tasks to other employees
    for assigner in (mgr, lmgr, hr, admin):
        as_user(assigner)
        ainfo = c.get("/tasks/assignees").json()
        assert ainfo["can_assign_others"] is True
        assert peer["id"] in {a["id"] for a in ainfo["assignees"]}

        res = c.post("/tasks", json={"title": f"Task from {assigner['role']}", "assignee_id": peer["id"]})
        assert res.status_code == 200
        delegated = c.get("/tasks/my?scope=delegated").json()["tasks"]
        assert any(t["id"] == res.json()["task_id"] for t in delegated)

    assert len([n for n in db.notifications if n["user_id"] == peer["id"] and n["type"] == "task_assigned"]) == 4
