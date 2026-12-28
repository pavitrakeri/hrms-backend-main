import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
import uuid

from fastapi import HTTPException

from app.datamodels.attendance import UpdateAttendanceRequest
from app.features.attendance import update_attendance_record


class FakeConn:
    def __init__(self, row=None):
        self.row = dict(row) if row else None
        self.executed = []
        self.notifications = []

    async def fetchrow(self, query, *args):
        if self.row is None:
            return None
        if "JOIN users u" in query:
            return {
                **self.row,
                "employee_name": "Pavitra Keri",
                "employee_email": "pavitra@example.com",
                "department_id": uuid.UUID("11111111-1111-1111-1111-111111111111"),
                "department_name": "Engineering",
            }
        return dict(self.row)

    async def execute(self, query, *args):
        self.executed.append((query, args))
        if "UPDATE attendance" in query and self.row is not None:
            cin, cout, total_seconds, location, is_regularised, _att_id = args
            self.row["clock_in_at"] = cin
            self.row["clock_out_at"] = cout
            self.row["total_seconds"] = total_seconds
            self.row["location"] = location
            self.row["is_regularised"] = is_regularised
        elif "INSERT INTO notifications" in query:
            self.notifications.append(args)


def _sample_row(att_id, user_id):
    return {
        "id": uuid.UUID(att_id),
        "user_id": uuid.UUID(user_id),
        "clock_in_at": datetime(2026, 12, 20, 4, 0, tzinfo=timezone.utc),
        "clock_out_at": datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc),
        "total_seconds": 28800,
        "location": "Bengaluru Office",
        "is_regularised": False,
        "created_at": datetime(2026, 12, 20, 4, 0, tzinfo=timezone.utc),
    }


def _expect_http_error(coro, expected_status):
    try:
        asyncio.run(coro)
    except HTTPException as exc:
        assert exc.status_code == expected_status, f"Expected {expected_status}, got {exc.status_code}: {exc.detail}"
        return
    raise AssertionError(f"Expected HTTPException({expected_status}) but call succeeded")


def test_rbac_denies_employee_and_manager():
    att_id = str(uuid.uuid4())
    user_id = str(uuid.uuid4())
    conn = FakeConn(_sample_row(att_id, user_id))
    req = UpdateAttendanceRequest(location="Remote")

    _expect_http_error(
        update_attendance_record(conn, {"id": user_id, "role": "employee", "permissions": []}, att_id, req),
        403,
    )
    _expect_http_error(
        update_attendance_record(conn, {"id": user_id, "role": "line_manager", "permissions": []}, att_id, req),
        403,
    )


def test_admin_updates_times_and_location():
    att_id = str(uuid.uuid4())
    emp_id = str(uuid.uuid4())
    admin_id = str(uuid.uuid4())
    conn = FakeConn(_sample_row(att_id, emp_id))

    req = UpdateAttendanceRequest(
        clock_in_at=datetime(2026, 12, 20, 3, 30, tzinfo=timezone.utc),
        clock_out_at=datetime(2026, 12, 20, 13, 0, tzinfo=timezone.utc),
        location="Remote - Home",
    )
    res = asyncio.run(
        update_attendance_record(conn, {"id": admin_id, "role": "admin", "email": "admin@example.com"}, att_id, req)
    )
    rec = res["record"]
    assert res["status"] == "success"
    assert rec["total_seconds"] == 34200
    assert rec["location"] == "Remote - Home"
    assert rec["is_regularised"] is True
    assert rec["status"] == "completed"


def test_hr_location_only_keeps_times_and_regularised():
    att_id = str(uuid.uuid4())
    emp_id = str(uuid.uuid4())
    hr_id = str(uuid.uuid4())
    conn = FakeConn(_sample_row(att_id, emp_id))

    req = UpdateAttendanceRequest(location="Mumbai HQ")
    res = asyncio.run(
        update_attendance_record(conn, {"id": hr_id, "role": "hr", "email": "hr@example.com"}, att_id, req)
    )
    rec = res["record"]
    assert rec["location"] == "Mumbai HQ"
    assert rec["total_seconds"] == 28800
    assert rec["is_regularised"] is False


def test_manage_attendance_permission_allowed():
    att_id = str(uuid.uuid4())
    emp_id = str(uuid.uuid4())
    mgr_id = str(uuid.uuid4())
    conn = FakeConn(_sample_row(att_id, emp_id))

    req = UpdateAttendanceRequest(location="Client Site")
    res = asyncio.run(
        update_attendance_record(
            conn,
            {"id": mgr_id, "role": "line_manager", "permissions": ["manage_attendance"]},
            att_id,
            req,
        )
    )
    assert res["record"]["location"] == "Client Site"


def test_clear_clock_out_sets_in_progress():
    att_id = str(uuid.uuid4())
    emp_id = str(uuid.uuid4())
    admin_id = str(uuid.uuid4())
    conn = FakeConn(_sample_row(att_id, emp_id))

    req = UpdateAttendanceRequest(clear_clock_out=True)
    res = asyncio.run(
        update_attendance_record(conn, {"id": admin_id, "role": "admin"}, att_id, req)
    )
    rec = res["record"]
    assert rec["clock_out_at"] is None
    assert rec["total_seconds"] is None
    assert rec["status"] == "in_progress"
    assert rec["is_regularised"] is True


def test_validation_errors():
    att_id = str(uuid.uuid4())
    emp_id = str(uuid.uuid4())
    admin = {"id": str(uuid.uuid4()), "role": "admin"}

    conn = FakeConn(_sample_row(att_id, emp_id))
    _expect_http_error(update_attendance_record(conn, admin, "not-a-uuid", UpdateAttendanceRequest(location="X")), 400)
    _expect_http_error(update_attendance_record(conn, admin, att_id, UpdateAttendanceRequest()), 400)
    _expect_http_error(
        update_attendance_record(
            conn,
            admin,
            att_id,
            UpdateAttendanceRequest(
                clock_in_at=datetime(2026, 12, 20, 14, 0, tzinfo=timezone.utc),
                clock_out_at=datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc),
            ),
        ),
        400,
    )
    missing_conn = FakeConn(None)
    _expect_http_error(update_attendance_record(missing_conn, admin, att_id, UpdateAttendanceRequest(location="X")), 404)


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"PASS: {name}")
    print("ALL ATTENDANCE EDIT TESTS PASSED")
