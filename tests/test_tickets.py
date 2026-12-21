"""
Automated Unit & API Integration Tests for the Suggestions & Complaints Tickets Module.

Uses an in-memory asyncpg-compatible mock pool matching tests/test_plan_entitlements.py.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import pytest
from fastapi.testclient import TestClient

from app.features.auth import get_current_user
from app.main import app


class FakeTransaction:
    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        return False


class InMemoryTicketDB:
    def __init__(self):
        self.seq = 0
        self.users: Dict[str, Dict[str, Any]] = {}
        self.departments: Dict[str, Dict[str, Any]] = {}
        self.tickets: Dict[str, Dict[str, Any]] = {}
        self.comments: List[Dict[str, Any]] = []
        self.attachments: List[Dict[str, Any]] = []
        self.history: List[Dict[str, Any]] = []
        self.notifications: List[Dict[str, Any]] = []

    def add_department(self, name: str) -> str:
        did = str(uuid.uuid4())
        self.departments[did] = {"id": did, "name": name}
        return did

    def add_user(
        self,
        email: str,
        full_name: str,
        role: str,
        permissions: Optional[List[str]] = None,
        department_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        uid = str(uuid.uuid4())
        user = {
            "id": uid,
            "email": email,
            "full_name": full_name,
            "role": role,
            "permissions": permissions or [],
            "department_id": department_id,
            "is_active": True,
        }
        self.users[uid] = user
        return user

    def _hydrate_ticket(self, t: Dict[str, Any]) -> Dict[str, Any]:
        rep = self.users.get(t["created_by"]) or {}
        asg = self.users.get(t["assigned_to"]) if t.get("assigned_to") else {}
        res = self.users.get(t["resolved_by"]) if t.get("resolved_by") else {}
        dept = self.departments.get(t["department_id"]) if t.get("department_id") else {}
        return {
            **t,
            "department_name": dept.get("name"),
            "reporter_name": rep.get("full_name"),
            "reporter_email": rep.get("email"),
            "reporter_role": rep.get("role"),
            "assigned_to_name": asg.get("full_name") if asg else None,
            "assigned_to_email": asg.get("email") if asg else None,
            "assigned_to_role": asg.get("role") if asg else None,
            "resolved_by_name": res.get("full_name") if res else None,
            "resolved_by_email": res.get("email") if res else None,
            "resolved_by_role": res.get("role") if res else None,
        }

    def _filter_tickets(self, query: str, args: tuple) -> List[Dict[str, Any]]:
        rows = list(self.tickets.values())
        q = query.lower()

        def arg_for_col(col_expr: str) -> Any:
            import re
            m = re.search(rf"{col_expr}\s*=\s*\$(\d+)", q)
            if m:
                return args[int(m.group(1)) - 1]
            return None

        created_by = arg_for_col(r"t\.created_by")
        status = arg_for_col(r"t\.status")
        ticket_type = arg_for_col(r"t\.ticket_type")
        category = arg_for_col(r"t\.category")
        priority = arg_for_col(r"t\.priority")
        assigned_to = arg_for_col(r"t\.assigned_to")
        department_id = arg_for_col(r"t\.department_id")

        if created_by is not None:
            rows = [r for r in rows if r["created_by"] == str(created_by)]
        if status is not None:
            rows = [r for r in rows if r["status"] == status]
        if ticket_type is not None:
            rows = [r for r in rows if r["ticket_type"] == ticket_type]
        if category is not None:
            rows = [r for r in rows if r["category"] == category]
        if priority is not None:
            rows = [r for r in rows if r["priority"] == priority]
        if assigned_to is not None:
            rows = [r for r in rows if r.get("assigned_to") == str(assigned_to)]
        if department_id is not None:
            rows = [r for r in rows if r.get("department_id") == str(department_id)]

        import re
        m_search = re.search(r"t\.subject ilike \$(\d+)", q)
        if m_search:
            term = str(args[int(m_search.group(1)) - 1]).strip("%").lower()
            rows = [
                r for r in rows
                if term in r["subject"].lower()
                or term in r["description"].lower()
                or term in r["ticket_number"].lower()
            ]

        rows.sort(key=lambda r: r["created_at"], reverse=True)
        return rows


class MockTicketConnection:
    def __init__(self, db: InMemoryTicketDB):
        self.db = db

    def transaction(self):
        return FakeTransaction()

    async def fetchval(self, query: str, *args):
        q = query.lower().strip()
        if "nextval('ticket_number_seq')" in q:
            self.db.seq += 1
            return self.db.seq
        if "select count(*)::int from tickets t" in q:
            return len(self.db._filter_tickets(query, args))
        if "select count(*)::int from ticket_attachments" in q:
            tid = str(args[0])
            return sum(1 for a in self.db.attachments if a["ticket_id"] == tid)
        return None

    async def fetchrow(self, query: str, *args):
        q = " ".join(query.lower().split())

        if q.startswith("select department_id from users"):
            u = self.db.users.get(str(args[0]))
            return {"department_id": u["department_id"]} if u else None

        if "from users u" in q and "where u.id = $1::uuid" in q:
            u = self.db.users.get(str(args[0]))
            if not u or not u.get("is_active", True):
                return None
            return {
                "id": u["id"],
                "email": u["email"],
                "role": u["role"],
                "permissions": u["permissions"],
            }

        if q.startswith("insert into tickets"):
            now = datetime.now(timezone.utc)
            tid = str(uuid.uuid4())
            t = {
                "id": tid,
                "ticket_number": args[0],
                "created_by": str(args[1]),
                "department_id": str(args[2]) if args[2] else None,
                "ticket_type": args[3],
                "category": args[4],
                "priority": args[5],
                "subject": args[6],
                "description": args[7],
                "is_anonymous": bool(args[8]),
                "status": "open",
                "assigned_to": None,
                "resolution_summary": None,
                "resolved_by": None,
                "resolved_at": None,
                "closed_at": None,
                "reopened_count": 0,
                "created_at": now,
                "updated_at": now,
            }
            self.db.tickets[tid] = t
            return {"id": tid}

        if "from tickets t" in q and "where t.id = $1::uuid" in q:
            t = self.db.tickets.get(str(args[0]))
            return self.db._hydrate_ticket(t) if t else None

        if q.startswith("insert into ticket_comments"):
            now = datetime.now(timezone.utc)
            c = {
                "id": str(uuid.uuid4()),
                "ticket_id": str(args[0]),
                "author_id": str(args[1]),
                "body": args[2],
                "is_internal": bool(args[3]),
                "created_at": now,
            }
            self.db.comments.append(c)
            return c

        if q.startswith("insert into ticket_attachments"):
            now = datetime.now(timezone.utc)
            a = {
                "id": str(uuid.uuid4()),
                "ticket_id": str(args[0]),
                "comment_id": str(args[1]) if args[1] else None,
                "uploaded_by": str(args[2]),
                "file_name": args[3],
                "file_url": args[4],
                "storage_path": args[5],
                "mime_type": args[6],
                "file_size_bytes": int(args[7]),
                "created_at": now,
            }
            self.db.attachments.append(a)
            return a

        if "count(*)::int as total" in q and "from tickets" in q:
            rows = list(self.db.tickets.values())
            unassigned = sum(
                1 for r in rows
                if r.get("assigned_to") is None and r["status"] in ("open", "in_progress", "awaiting_info")
            )
            durations = [
                (r["resolved_at"] - r["created_at"]).total_seconds() / 3600.0
                for r in rows
                if r.get("resolved_at") is not None
            ]
            avg = (sum(durations) / len(durations)) if durations else None
            return {
                "total": len(rows),
                "unassigned": unassigned,
                "avg_resolution_hours": avg,
            }

        return None

    async def fetch(self, query: str, *args):
        q = " ".join(query.lower().split())

        if "from users u" in q and "where u.is_active = true" in q:
            return [
                {
                    "id": u["id"],
                    "email": u["email"],
                    "role": u["role"],
                    "permissions": u["permissions"],
                }
                for u in self.db.users.values()
                if u.get("is_active", True)
            ]

        if "from tickets t" in q and "order by t.created_at desc" in q:
            rows = self.db._filter_tickets(query, args)
            limit = int(args[-2])
            offset = int(args[-1])
            page = rows[offset : offset + limit]
            return [self.db._hydrate_ticket(t) for t in page]

        if "from ticket_comments c" in q:
            tid = str(args[0])
            only_public = "c.is_internal = false" in q
            out = []
            for c in self.db.comments:
                if c["ticket_id"] != tid:
                    continue
                if only_public and c["is_internal"]:
                    continue
                u = self.db.users.get(c["author_id"]) or {}
                out.append({
                    **c,
                    "author_name": u.get("full_name"),
                    "author_email": u.get("email"),
                    "author_role": u.get("role"),
                })
            out.sort(key=lambda r: r["created_at"])
            return out

        if "from ticket_attachments" in q:
            tid = str(args[0])
            out = [a for a in self.db.attachments if a["ticket_id"] == tid]
            out.sort(key=lambda r: r["created_at"])
            return out

        if "from ticket_status_history h" in q:
            tid = str(args[0])
            out = []
            for h in self.db.history:
                if h["ticket_id"] != tid:
                    continue
                u = self.db.users.get(h["changed_by"]) or {}
                out.append({
                    **h,
                    "changed_by_name": u.get("full_name"),
                    "changed_by_email": u.get("email"),
                })
            out.sort(key=lambda r: r["created_at"])
            return out

        if "group by status" in q:
            return _group_count(self.db.tickets.values(), "status")
        if "group by ticket_type" in q:
            return _group_count(self.db.tickets.values(), "ticket_type")
        if "group by priority" in q:
            return _group_count(self.db.tickets.values(), "priority")
        if "group by category" in q:
            return _group_count(self.db.tickets.values(), "category")

        return []

    async def execute(self, query: str, *args):
        q = " ".join(query.lower().split())

        if q.startswith("insert into ticket_status_history"):
            self.db.history.append({
                "id": str(uuid.uuid4()),
                "ticket_id": str(args[0]),
                "changed_by": str(args[1]) if args[1] else None,
                "action": args[2],
                "from_value": args[3],
                "to_value": args[4],
                "note": args[5],
                "created_at": datetime.now(timezone.utc),
            })
            return "OK"

        if q.startswith("insert into notifications"):
            self.db.notifications.append({
                "user_id": str(args[0]),
                "type": args[1],
                "payload": json.loads(args[2]) if isinstance(args[2], str) else args[2],
            })
            return "OK"

        if q.startswith("update tickets set assigned_to = $1::uuid"):
            t = self.db.tickets[str(args[2])]
            t["assigned_to"] = str(args[0]) if args[0] else None
            t["status"] = args[1]
            t["updated_at"] = datetime.now(timezone.utc)
            return "OK"

        if q.startswith("update tickets set priority = $1"):
            t = self.db.tickets[str(args[1])]
            t["priority"] = args[0]
            t["updated_at"] = datetime.now(timezone.utc)
            return "OK"

        if q.startswith("update tickets set status = 'in_progress'"):
            t = self.db.tickets[str(args[0])]
            t["status"] = "in_progress"
            t["updated_at"] = datetime.now(timezone.utc)
            return "OK"

        if q.startswith("update tickets set status = 'closed'"):
            t = self.db.tickets[str(args[1])]
            t["status"] = "closed"
            t["closed_at"] = args[0]
            t["updated_at"] = args[0]
            return "OK"

        if q.startswith("update tickets set status = 'open'"):
            t = self.db.tickets[str(args[1])]
            t["status"] = "open"
            t["resolved_by"] = None
            t["resolved_at"] = None
            t["closed_at"] = None
            t["reopened_count"] += 1
            t["updated_at"] = args[0]
            return "OK"

        if q.startswith("update tickets set status = $1, resolution_summary = $2"):
            t = self.db.tickets[str(args[4])]
            t["status"] = args[0]
            t["resolution_summary"] = args[1]
            t["resolved_by"] = str(args[2])
            t["resolved_at"] = args[3]
            t["updated_at"] = args[3]
            return "OK"

        if q.startswith("update tickets set status = $1"):
            t = self.db.tickets[str(args[1])]
            t["status"] = args[0]
            t["updated_at"] = datetime.now(timezone.utc)
            return "OK"

        if q.startswith("update tickets set updated_at = now()"):
            t = self.db.tickets[str(args[0])]
            t["updated_at"] = datetime.now(timezone.utc)
            return "OK"

        return "OK"


def _group_count(rows, key: str) -> List[Dict[str, Any]]:
    counts: Dict[str, int] = {}
    for r in rows:
        val = r[key]
        counts[val] = counts.get(val, 0) + 1
    return [{"k": k, "v": v} for k, v in counts.items()]


class MockTicketPool:
    def __init__(self, db: InMemoryTicketDB):
        self.db = db

    def acquire(self):
        conn = MockTicketConnection(self.db)

        class Ctx:
            async def __aenter__(self):
                return conn

            async def __aexit__(self, exc_type, exc_val, exc_tb):
                return False

        return Ctx()


@pytest.fixture
def ticket_env(monkeypatch):
    db = InMemoryTicketDB()
    eng = db.add_department("Engineering")
    emp1 = db.add_user("alice@aimploy.in", "Alice", "employee", department_id=eng)
    emp2 = db.add_user("bob@aimploy.in", "Bob", "employee", department_id=eng)
    hr = db.add_user("hr@aimploy.in", "Helen HR", "hr")
    admin = db.add_user("admin@aimploy.in", "Adam Admin", "admin")
    delegate = db.add_user("ops@aimploy.in", "Olivia Ops", "employee", permissions=["manage_tickets"])

    async def _noop():
        return None

    pool = MockTicketPool(db)
    monkeypatch.setattr("app.main.init_db", _noop)
    monkeypatch.setattr("app.main.close_db", _noop)
    monkeypatch.setattr("app.api.tickets_routes.get_db_pool", lambda: pool)
    monkeypatch.setattr("app.features.tickets.send_email_background", lambda *a, **kw: None)

    active_user = {"current": emp1}
    app.dependency_overrides[get_current_user] = lambda: active_user["current"]

    def as_user(u):
        active_user["current"] = u

    with TestClient(app) as client:
        yield {
            "client": client,
            "db": db,
            "as_user": as_user,
            "emp1": emp1,
            "emp2": emp2,
            "hr": hr,
            "admin": admin,
            "delegate": delegate,
        }

    app.dependency_overrides.clear()


def test_full_ticket_lifecycle_and_notifications(ticket_env):
    c, db, as_user = ticket_env["client"], ticket_env["db"], ticket_env["as_user"]
    emp1, hr, admin = ticket_env["emp1"], ticket_env["hr"], ticket_env["admin"]

    # 1. Employee raises a suggestion ticket
    as_user(emp1)
    res = c.post("/tickets", json={
        "ticket_type": "suggestion",
        "category": "process_improvement",
        "priority": "medium",
        "subject": "Flexible Friday hours",
        "description": "Allow core hours 10am-3pm on Fridays for deep work.",
    })
    assert res.status_code == 201
    ticket = res.json()
    tid = ticket["id"]
    assert ticket["ticket_number"].endswith("-00001")
    assert ticket["status"] == "open"
    assert ticket["department_name"] == "Engineering"
    assert ticket["reporter"]["email"] == emp1["email"]
    assert len(ticket["history"]) == 1
    assert ticket["history"][0]["action"] == "created"

    # HR & Admin notified
    notified_ids = {n["user_id"] for n in db.notifications if n["type"] == "ticket_created"}
    assert hr["id"] in notified_ids
    assert admin["id"] in notified_ids

    # 2. HR assigns to self -> auto-moves open -> in_progress
    as_user(hr)
    res = c.patch(f"/tickets/{tid}/assign", json={"assigned_to": hr["id"]})
    assert res.status_code == 200
    assert res.json()["status"] == "in_progress"
    assert res.json()["assigned_to"]["id"] == hr["id"]

    # 3. HR updates priority to high
    res = c.patch(f"/tickets/{tid}/priority", json={"priority": "high", "note": "Good traction"})
    assert res.status_code == 200
    assert res.json()["priority"] == "high"

    # 4. HR adds internal note (must be hidden from employee & produce no notification)
    notif_count_before = len(db.notifications)
    res = c.post(f"/tickets/{tid}/comments", json={"body": "Checking with VP Eng", "is_internal": True})
    assert res.status_code == 201
    assert res.json()["is_internal"] is True
    assert len(db.notifications) == notif_count_before

    # 5. HR asks for more info
    res = c.patch(f"/tickets/{tid}/status", json={"status": "awaiting_info", "note": "Which teams?"})
    assert res.status_code == 200
    assert res.json()["status"] == "awaiting_info"

    # 6. Employee views ticket (internal note stripped!) and replies -> auto-resumes in_progress
    as_user(emp1)
    detail = c.get(f"/tickets/{tid}").json()
    assert detail["comments"] == []  # internal note hidden

    res = c.post(f"/tickets/{tid}/comments", json={"body": "Engineering and Design teams"})
    assert res.status_code == 201
    detail = c.get(f"/tickets/{tid}").json()
    assert detail["status"] == "in_progress"
    assert len(detail["comments"]) == 1

    # 7. HR resolves ticket with summary
    as_user(hr)
    res = c.post(f"/tickets/{tid}/resolve", json={
        "resolution_summary": "Pilot approved for Q1 for Engineering & Design.",
        "status": "resolved",
    })
    assert res.status_code == 200
    assert res.json()["status"] == "resolved"
    assert res.json()["resolution_summary"] == "Pilot approved for Q1 for Engineering & Design."
    assert res.json()["resolved_by"]["id"] == hr["id"]

    # 8. Employee confirms & closes ticket
    as_user(emp1)
    res = c.post(f"/tickets/{tid}/close")
    assert res.status_code == 200
    assert res.json()["status"] == "closed"
    assert res.json()["closed_at"] is not None

    # Closed ticket cannot be resolved again
    as_user(hr)
    res = c.post(f"/tickets/{tid}/resolve", json={"resolution_summary": "Trying again"})
    assert res.status_code == 400


def test_rbac_idor_and_internal_note_protection(ticket_env):
    c, as_user = ticket_env["client"], ticket_env["as_user"]
    emp1, emp2, delegate = ticket_env["emp1"], ticket_env["emp2"], ticket_env["delegate"]

    as_user(emp1)
    tid = c.post("/tickets", json={
        "ticket_type": "complaint",
        "category": "workplace",
        "subject": "Broken AC in Wing B",
        "description": "Wing B temperature is consistently above 28C.",
    }).json()["id"]

    # Employee cannot list all tickets or fetch summary
    assert c.get("/tickets").status_code == 403
    assert c.get("/tickets/summary").status_code == 403

    # Employee cannot post internal note, assign, or resolve
    assert c.post(f"/tickets/{tid}/comments", json={"body": "secret", "is_internal": True}).status_code == 403
    assert c.patch(f"/tickets/{tid}/assign", json={"assigned_to": emp1["id"]}).status_code == 403
    assert c.post(f"/tickets/{tid}/resolve", json={"resolution_summary": "Fixed it myself"}).status_code == 403

    # Another employee cannot view or comment on emp1's ticket
    as_user(emp2)
    assert c.get(f"/tickets/{tid}").status_code == 403
    assert c.post(f"/tickets/{tid}/comments", json={"body": "Snooping"}).status_code == 403
    assert c.get("/tickets/my").json()["total"] == 0

    # Custom role with manage_tickets permission CAN list and resolve
    as_user(delegate)
    assert c.get("/tickets").json()["total"] == 1
    assert c.post(f"/tickets/{tid}/resolve", json={"resolution_summary": "Facilities fixed the AC."}).status_code == 200


def test_anonymous_complaint_masking(ticket_env):
    c, db, as_user = ticket_env["client"], ticket_env["db"], ticket_env["as_user"]
    emp1, hr = ticket_env["emp1"], ticket_env["hr"]

    as_user(emp1)
    res = c.post("/tickets", json={
        "ticket_type": "complaint",
        "category": "manager_conduct",
        "priority": "urgent",
        "subject": "Unfair workload allocation",
        "description": "Consistent after-hours demands without notice.",
        "is_anonymous": True,
    })
    assert res.status_code == 201
    tid = res.json()["id"]
    # Creator sees their own ticket details
    assert res.json()["reporter"]["id"] == emp1["id"]
    c.post(f"/tickets/{tid}/comments", json={"body": "Adding one more detail."})

    # Notification payload must NOT leak reporter_email
    hr_notifs = [n for n in db.notifications if n["user_id"] == hr["id"] and n["type"] == "ticket_created"]
    assert len(hr_notifs) == 1
    assert "reporter_email" not in hr_notifs[0]["payload"]
    assert hr_notifs[0]["payload"]["is_anonymous"] is True

    # HR sees reporter masked across list, detail, comment, and history
    as_user(hr)
    lst = c.get("/tickets").json()
    assert lst["total"] == 1
    assert lst["items"][0]["reporter"] is None
    assert lst["items"][0]["is_anonymous"] is True

    detail = c.get(f"/tickets/{tid}").json()
    assert detail["reporter"] is None
    assert detail["comments"][0]["author"] is None
    assert detail["comments"][0]["author_label"] == "Anonymous"
    assert detail["history"][0]["changed_by_label"] == "Anonymous"

    # Creator still sees ticket in /tickets/my
    as_user(emp1)
    my = c.get("/tickets/my").json()
    assert my["total"] == 1
    assert my["items"][0]["reporter"]["id"] == emp1["id"]


def test_self_resolution_guardrail_and_reopen_and_summary(ticket_env):
    c, db, as_user = ticket_env["client"], ticket_env["db"], ticket_env["as_user"]
    emp1, hr, admin = ticket_env["emp1"], ticket_env["hr"], ticket_env["admin"]

    # HR submits their own ticket -> cannot resolve it themselves because Admin exists
    as_user(hr)
    hr_tid = c.post("/tickets", json={
        "ticket_type": "complaint",
        "category": "it_facilities",
        "subject": "Laptop battery issue",
        "description": "Battery drains in under 40 minutes.",
    }).json()["id"]
    res = c.post(f"/tickets/{hr_tid}/resolve", json={"resolution_summary": "Self approved"})
    assert res.status_code == 403

    # Admin resolves it
    as_user(admin)
    res = c.post(f"/tickets/{hr_tid}/resolve", json={"resolution_summary": "Replacement ordered."})
    assert res.status_code == 200

    # Validation: missing resolution summary -> 422
    as_user(emp1)
    t2 = c.post("/tickets", json={
        "ticket_type": "complaint",
        "category": "payroll",
        "subject": "Reimbursement delay",
        "description": "Expense from last month still pending.",
    }).json()["id"]
    as_user(hr)
    assert c.post(f"/tickets/{t2}/resolve", json={"resolution_summary": "  "}).status_code == 422

    # Invalid UUID -> 400
    assert c.get("/tickets/not-a-uuid").status_code == 400

    # Reject then verify employee cannot close rejected ticket, but CAN reopen
    assert c.post(f"/tickets/{t2}/resolve", json={"resolution_summary": "Missing receipt", "status": "rejected"}).status_code == 200
    as_user(emp1)
    assert c.post(f"/tickets/{t2}/close").status_code == 403

    reopened = c.post(f"/tickets/{t2}/reopen", json={"reason": "I have attached the receipt now."})
    assert reopened.status_code == 200
    assert reopened.json()["status"] == "open"
    assert reopened.json()["reopened_count"] == 1
    assert reopened.json()["resolved_at"] is None
    assert any(h["action"] == "reopened" for h in reopened.json()["history"])

    # Backdate resolved_at on hr_tid to test avg_resolution_hours
    db.tickets[hr_tid]["created_at"] = db.tickets[hr_tid]["resolved_at"] - timedelta(hours=6)

    # Summary endpoint
    as_user(hr)
    summary = c.get("/tickets/summary").json()
    assert summary["total"] == 2
    assert summary["unassigned"] == 1
    assert summary["by_status"]["resolved"] == 1
    assert summary["by_status"]["open"] == 1
    assert summary["by_type"]["complaint"] == 2
    assert summary["avg_resolution_hours"] == 6.0


def test_attachment_upload_and_validation(ticket_env, monkeypatch):
    c, as_user = ticket_env["client"], ticket_env["as_user"]
    emp1 = ticket_env["emp1"]

    class FakeBucket:
        def upload(self, path, data, opts=None):
            return {"Key": path}

        def get_public_url(self, path):
            return f"https://storage.example/{path}"

    class FakeStorage:
        def from_(self, name):
            return FakeBucket()

    class FakeSupabase:
        storage = FakeStorage()

    monkeypatch.setattr("app.features.tickets.supabase", FakeSupabase())

    as_user(emp1)
    tid = c.post("/tickets", json={
        "ticket_type": "complaint",
        "category": "safety_harassment",
        "subject": "Loose handrail on stairs",
        "description": "Stairwell between floor 2 and 3 is loose.",
    }).json()["id"]

    # Unsupported MIME type rejected
    bad = c.post(
        f"/tickets/{tid}/attachments",
        files={"file": ("script.exe", b"mz", "application/x-msdownload")},
    )
    assert bad.status_code == 400

    # Empty file rejected
    empty = c.post(
        f"/tickets/{tid}/attachments",
        files={"file": ("empty.pdf", b"", "application/pdf")},
    )
    assert empty.status_code == 400

    # Valid PDF uploaded and visible on ticket detail
    ok = c.post(
        f"/tickets/{tid}/attachments",
        files={"file": ("evidence.pdf", b"%PDF-1.4 sample", "application/pdf")},
    )
    assert ok.status_code == 201
    att = ok.json()
    assert att["file_name"] == "evidence.pdf"
    assert att["file_size_bytes"] == len(b"%PDF-1.4 sample")

    detail = c.get(f"/tickets/{tid}").json()
    assert len(detail["attachments"]) == 1
