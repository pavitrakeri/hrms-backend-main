"""
Automated Unit & API Integration Tests for the Kudos Peer Recognition Module.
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


class InMemoryKudosDB:
    def __init__(self):
        self.users: Dict[str, Dict[str, Any]] = {}
        self.kudos: List[Dict[str, Any]] = []
        self.notifications: List[Dict[str, Any]] = []

    def add_user(self, email: str, full_name: str, role: str, dept: str = "Engineering") -> Dict[str, Any]:
        u = {
            "id": str(uuid.uuid4()),
            "email": email,
            "full_name": full_name,
            "role": role,
            "designation": role.title(),
            "department_name": dept,
            "permissions": [],
            "is_active": True,
        }
        self.users[u["id"]] = u
        return u

    def _hydrate(self, k: Dict[str, Any]) -> Dict[str, Any]:
        s = self.users[k["sender_id"]]
        r = self.users[k["recipient_id"]]
        return {
            **k,
            "sender_name": s["full_name"],
            "sender_email": s["email"],
            "sender_role": s["role"],
            "sender_designation": s["designation"],
            "sender_department_name": s["department_name"],
            "recipient_name": r["full_name"],
            "recipient_email": r["email"],
            "recipient_role": r["role"],
            "recipient_designation": r["designation"],
            "recipient_department_name": r["department_name"],
        }


class MockKudosConn:
    def __init__(self, db: InMemoryKudosDB):
        self.db = db

    async def fetchval(self, query: str, *args):
        q = " ".join(query.lower().split())
        if "select count(*)::int from kudos" in q:
            rows = list(self.db.kudos)
            if "k.recipient_id = $1::uuid" in q:
                rows = [r for r in rows if r["recipient_id"] == str(args[0])]
            elif "k.sender_id = $1::uuid" in q:
                rows = [r for r in rows if r["sender_id"] == str(args[0])]
            return len(rows)
        return None

    async def fetchrow(self, query: str, *args):
        q = " ".join(query.lower().split())
        if q.startswith("select id, full_name, email from users where id = $1::uuid"):
            u = self.db.users.get(str(args[0]))
            return u if u and u.get("is_active", True) else None
        if q.startswith("select full_name from users where id = $1::uuid"):
            u = self.db.users.get(str(args[0]))
            return {"full_name": u["full_name"]} if u else None
        if q.startswith("insert into kudos"):
            rec = {
                "id": str(uuid.uuid4()),
                "sender_id": str(args[0]),
                "recipient_id": str(args[1]),
                "message": args[2],
                "value_tag": args[3],
                "created_at": datetime.now(timezone.utc),
            }
            self.db.kudos.append(rec)
            return {"id": rec["id"]}
        if "from kudos k" in q and "where k.id = $1::uuid" in q:
            k = next((x for x in self.db.kudos if x["id"] == str(args[0])), None)
            return self.db._hydrate(k) if k else None
        if q.startswith("select id, sender_id from kudos where id = $1::uuid"):
            return next((x for x in self.db.kudos if x["id"] == str(args[0])), None)
        return None

    async def fetch(self, query: str, *args):
        q = " ".join(query.lower().split())
        if "from users u" in q and "u.id <> $1::uuid" in q:
            return [u for u in self.db.users.values() if u["id"] != str(args[0]) and u.get("is_active", True)]
        if "from kudos k" in q:
            rows = list(self.db.kudos)
            if "k.recipient_id = $1::uuid" in q:
                rows = [r for r in rows if r["recipient_id"] == str(args[0])]
            elif "k.sender_id = $1::uuid" in q:
                rows = [r for r in rows if r["sender_id"] == str(args[0])]
            rows.sort(key=lambda x: x["created_at"], reverse=True)
            if "limit $1" in q:
                rows = rows[: int(args[0])]
            else:
                limit = int(args[-2])
                offset = int(args[-1])
                rows = rows[offset : offset + limit]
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
        elif q.startswith("delete from kudos where id = $1::uuid"):
            self.db.kudos = [k for k in self.db.kudos if k["id"] != str(args[0])]
        return "OK"


class MockPool:
    def __init__(self, db: InMemoryKudosDB):
        self.db = db

    def acquire(self):
        conn = MockKudosConn(self.db)

        class Ctx:
            async def __aenter__(self):
                return conn

            async def __aexit__(self, exc_type, exc_val, exc_tb):
                return False

        return Ctx()


@pytest.fixture
def kudos_env(monkeypatch):
    db = InMemoryKudosDB()
    alice = db.add_user("alice@aimploy.in", "Alice Rao", "employee")
    bob = db.add_user("bob@aimploy.in", "Bob Nair", "employee")
    admin = db.add_user("admin@aimploy.in", "Admin User", "admin")

    async def _noop():
        return None

    pool = MockPool(db)
    monkeypatch.setattr("app.main.init_db", _noop)
    monkeypatch.setattr("app.main.close_db", _noop)
    monkeypatch.setattr("app.api.kudos_routes.get_db_pool", lambda: pool)
    monkeypatch.setattr("app.features.kudos.send_email_background", lambda *a, **kw: None)

    active = {"u": alice}
    app.dependency_overrides[get_current_user] = lambda: active["u"]

    with TestClient(app) as client:
        yield {
            "client": client,
            "db": db,
            "as_user": lambda u: active.update(u=u),
            "alice": alice,
            "bob": bob,
            "admin": admin,
        }

    app.dependency_overrides.clear()


def test_kudos_lifecycle_and_permissions(kudos_env):
    c, db, as_user = kudos_env["client"], kudos_env["db"], kudos_env["as_user"]
    alice, bob, admin = kudos_env["alice"], kudos_env["bob"], kudos_env["admin"]

    # Regular employee can list recipients (excluding self)
    as_user(alice)
    recs = c.get("/kudos/recipients").json()
    assert alice["id"] not in {r["id"] for r in recs}
    assert bob["id"] in {r["id"] for r in recs}

    # Self-kudos blocked
    assert c.post("/kudos", json={"recipient_id": alice["id"], "message": "Great job me"}).status_code == 400

    # Non-existent recipient -> 404
    assert c.post("/kudos", json={"recipient_id": str(uuid.uuid4()), "message": "Nice work"}).status_code == 404

    # Invalid UUID -> 400
    assert c.post("/kudos", json={"recipient_id": "bad-id", "message": "Nice work"}).status_code == 400

    # Valid kudos created + notification dispatched
    res = c.post("/kudos", json={"recipient_id": bob["id"], "message": "Thank you for fixing the deployment pipeline!", "value_tag": "Ownership"})
    assert res.status_code == 201
    kid = res.json()["id"]
    assert res.json()["sender"]["id"] == alice["id"]
    assert res.json()["recipient"]["id"] == bob["id"]
    assert any(n["user_id"] == bob["id"] and n["type"] == "kudos_received" for n in db.notifications)

    # Latest widget returns it
    latest = c.get("/kudos/latest?limit=2").json()
    assert len(latest) == 1
    assert latest[0]["id"] == kid

    # Filtering by scope
    assert c.get("/kudos?scope=given").json()["total"] == 1
    assert c.get("/kudos?scope=received").json()["total"] == 0
    as_user(bob)
    assert c.get("/kudos?scope=received").json()["total"] == 1

    # Bob (recipient, not sender) cannot delete Alice's kudos
    assert c.delete(f"/kudos/{kid}").status_code == 403

    # Admin can delete
    as_user(admin)
    assert c.delete(f"/kudos/{kid}").status_code == 200
    assert c.get("/kudos").json()["total"] == 0
