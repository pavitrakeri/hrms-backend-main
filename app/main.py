from fastapi import FastAPI, HTTPException, Depends, BackgroundTasks, Form, UploadFile, File, Request
from fastapi.responses import JSONResponse
from fastapi.encoders import jsonable_encoder
import uvicorn
import logging
from fastapi.exceptions import RequestValidationError
# Added new endpoints: GET /departments/list, GET /roles/list
from .db import init_db, close_db, get_db_pool
from .features.auth import LoginRequest, TokenResponse, verify_password, create_access_token, get_current_user
from app.datamodels.user_models import ResetPasswordRequest, ResetPasswordResponse
from app.features.auth import reset_password

from .datamodels.attendance import (
    ClockInRequest,
    ClockOutRequest,
    AttendanceListResponse,
    RegularisationApplyRequest,
    RegularisationActionRequest,
    AttendanceReportResponse,
    UpdateAttendanceRequest,
    UpdateAttendanceResponse,
)
from .features.attendance import (
    get_latest_attendance,
    get_attendance_report,
    update_attendance_record,
    apply_attendance_regularisation,
    get_my_regularisations,
    get_all_regularisations,
    action_attendance_regularisation,
)
from app.datamodels.leave_models import (LeaveApplyRequest, ApproveRejectRequest, LeaveApplyResponse,
                                          LeaveStatusResponse, MyApprovalRow, MyLeaveRow, LeaveCalendarResponse, CancelLeaveResponse,
                                          AddHolidayRequest, AssignLeaveRequest, AssignLeaveResponse)
from app.features.leaves import (apply_leave_with_upload, approve_leave, reject_leave, get_my_approvals, get_my_leaves, 
                                 get_leave_calendar, cancel_leave, add_holiday, delete_holiday, list_all_holidays, assign_leave_by_admin)
from app.features.uploads import upload_medical_document

from app.datamodels.resignation_models import (ResignationApplyRequest, ApproveRejectRequest, CancelResignationResponse,
                                                MyResignationRow, MyResignationApprovalRow)
from app.features.resignations import (apply_resignation, approve_resignation, reject_resignation, cancel_resignation,
                                        get_my_resignations, get_my_resignation_approvals)

from app.datamodels.employee_models import AddEmployeeRequest, AddEmployeeResponse, EmployeeListResponse, UpdateEmployeeRequest
from app.features.employees import add_employee, list_employees, get_employee_details, update_employee, get_org_chart

from app.datamodels.policy_models import PolicyListResponse, PolicyAcknowledgeResponse, PolicyUploadResponse
from app.features.policies import get_my_policies, acknowledge_policy, upload_policy

from app.datamodels.recruitment_models import RecruitmentRequest, RecruitmentResponse, MyRecruitmentRow
from app.features.recruitments import raise_recruitment, approve_recruitment, reject_recruitment, get_my_recruitments, get_my_recruitment_approvals

from app.features.leave_accrual import accrue_annual_leave, carry_forward_annual_leave
from app.features.auth import get_current_user

from app.features.leaves_balance import get_leave_balance
from app.datamodels.leave_balance_models import LeaveBalanceResponse

from app.features.leaves_summary import get_leave_summary
from app.datamodels.leave_summary_models import LeaveSummaryResponse

from app.datamodels.department_models import DepartmentCreateRequest, DepartmentCreateResponse, DepartmentUpdateRequest, DepartmentUpdateResponse
from app.features.departments import create_department, update_department, delete_department
from app.features.departments_list import list_departments

from app.datamodels.role_models import RoleCreateRequest, RoleCreateResponse, RoleUpdateRequest, RoleUpdateResponse
from app.features.roles import create_role, update_role, delete_role
from app.features.roles_list import list_roles

from app.datamodels.settings import UpdateProfileRequest, ChangePasswordRequest, CompanySettingsRequest, CompanySettingsResponse
from app.features.settings import get_my_profile, update_my_profile, change_my_password, get_company_settings, update_company_settings
from app.datamodels.dashboard import DashboardSummaryResponse
from app.features.dashboard import get_dashboard_summary

from pydantic import BaseModel
from datetime import datetime, timezone, date
from fastapi.middleware.cors import CORSMiddleware
from typing import List, Optional

from app.utils.geocode import reverse_geocode

from app.api import reimbursement_routes
from app.api import projects_routes
from app.api import payroll_v2_routes
from app.api import tickets_routes
from app.api import kudos_routes
from app.api import suggestions_routes
from app.api import onboarding_routes
from app.ai import routes as ai_routes


app = FastAPI(title="HRMS API")

# CORS configuration - allow any origin to connect to the backend
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex="https?://.*",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["*"],
)


def _clean_pydantic_errors(errors):
    clean = []
    for e in errors:
        item = dict(e)
        if "ctx" in item and isinstance(item["ctx"], dict):
            item["ctx"] = {
                k: (str(v) if isinstance(v, Exception) else v)
                for k, v in item["ctx"].items()
            }
        clean.append(item)
    return jsonable_encoder(clean)


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    status_code = 500
    detail = "Internal server error"
    message = str(exc)
    if isinstance(exc, HTTPException):
        status_code = exc.status_code
        detail = exc.detail
        message = None
    elif "invalid input for query argument" in str(exc).lower() or "invalid uuid" in str(exc).lower():
        status_code = 400
        detail = "Invalid input or UUID format"
        message = str(exc)
    else:
        logging.exception("Unhandled error on %s %s", request.method, request.url.path)
        
    headers = {
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Credentials": "true",
        "Access-Control-Allow-Methods": "*",
        "Access-Control-Allow-Headers": "*",
    }
    content = {"detail": detail}
    if message:
        content["message"] = message
    return JSONResponse(status_code=status_code, content=content, headers=headers)

@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    headers = {
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Credentials": "true",
        "Access-Control-Allow-Methods": "*",
        "Access-Control-Allow-Headers": "*",
    }
    return JSONResponse(
        status_code=422,
        content={"detail": _clean_pydantic_errors(exc.errors())},
        headers=headers
    )


@app.on_event("startup")
async def startup():
    await init_db()

@app.on_event("shutdown")
async def shutdown():
    await close_db()


app.include_router(reimbursement_routes.router)
app.include_router(projects_routes.router)
app.include_router(payroll_v2_routes.router)
app.include_router(tickets_routes.router)
app.include_router(kudos_routes.router)
app.include_router(suggestions_routes.router)
app.include_router(onboarding_routes.router)
app.include_router(ai_routes.router)

@app.get("/health", tags=["Health"])
async def health_check():
    return {"status": "ok", "version": "1.0.2", "service": "hrms-backend"}

@app.post("/login", response_model=TokenResponse, tags=["Auth"])
async def login(req: LoginRequest):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow("""
            SELECT u.id, u.email, u.password_hash, r.name as role, u.password_reset_required, r.permissions
            FROM users u
            LEFT JOIN roles r ON u.role_id = r.id
            WHERE u.email=$1 AND u.is_active=true
        """, req.email)

    if not row:
        raise HTTPException(status_code=401, detail="User not found")
    if not verify_password(req.password, row["password_hash"]):
        raise HTTPException(status_code=401, detail="Invalid credentials")

    import json
    permissions = []
    if row["permissions"]:
        if isinstance(row["permissions"], str):
            try:
                permissions = json.loads(row["permissions"])
            except:
                pass
        else:
            permissions = row["permissions"]

    reset_req = bool(row["password_reset_required"]) if row["password_reset_required"] is not None else False
    token, expiry = create_access_token(str(row["id"]), row["role"], row["email"], reset_req, permissions)
    return {
        "access_token": token,
        "expires_at": expiry,
        "role": row["role"],
        "password_reset_required": reset_req,
        "permissions": permissions
    }


@app.post("/attendance/clockin", tags=["Attendance"])
async def clockin(req: ClockInRequest, user=Depends(get_current_user)):
    try:
        user_id_str = str(user["id"])
        db_pool = get_db_pool()
        async with db_pool.acquire() as conn:
            # Check if there's any open session globally for this user
            latest = await conn.fetchrow("""
                SELECT id, clock_out_at FROM attendance
                WHERE user_id = $1::uuid
                ORDER BY clock_in_at DESC LIMIT 1
            """, user_id_str)
            if latest and latest["clock_out_at"] is None:
                raise HTTPException(status_code=400, detail="You already have an open active session. Please clock out first.")

            # Reverse geocode lat/lon to address
            location = await reverse_geocode(req.lat, req.lon)
            if not location:
                location = f"Lat: {req.lat:.4f}, Lon: {req.lon:.4f}"

            now_utc = datetime.now(timezone.utc)

            # Insert attendance with timezone-aware timestamp and location data
            await conn.execute("""
                INSERT INTO attendance (id, user_id, clock_in_at, lat, lon, location, is_regularised)
                VALUES (gen_random_uuid(), $1::uuid, $2, $3, $4, $5, false)
            """, user_id_str, now_utc, req.lat, req.lon, location)

            return {
                "status": "success",
                "message": "Clock-in recorded successfully",
                "user": user["email"],
                "clock_in_at": now_utc.isoformat(),
                "location": location,
            }
    except HTTPException as he:
        raise he
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Clock-in failed: {str(e)}")


@app.get("/attendance/my-location", tags=["Attendance"])
async def get_my_location(user=Depends(get_current_user)):
    user_id_str = str(user["id"])
    db_pool = get_db_pool()
    try:
        async with db_pool.acquire() as conn:
            row = await conn.fetchrow("""
                SELECT lat, lon, location, clock_in_at
                FROM attendance
                WHERE user_id = $1::uuid
                  AND clock_in_at::date = CURRENT_DATE
                ORDER BY clock_in_at DESC
                LIMIT 1
            """, user_id_str)

            if not row:
                raise HTTPException(status_code=404, detail="You have not clocked in today")

            return {
                "lat": row["lat"],
                "lon": row["lon"],
                "location": row["location"],
                "clock_in_at": row["clock_in_at"].isoformat() if row["clock_in_at"] else None,
            }

    except HTTPException as he:
        raise he
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to fetch location: {str(e)}")


@app.post("/attendance/clockout", tags=["Attendance"])
async def clockout(req: ClockOutRequest, user=Depends(get_current_user)):
    try:
        user_id_str = str(user["id"])
        db_pool = get_db_pool()
        async with db_pool.acquire() as conn:
            # Find the latest open clock-in
            record = await conn.fetchrow("""
                SELECT id, clock_in_at, clock_out_at
                FROM attendance
                WHERE user_id = $1::uuid
                ORDER BY clock_in_at DESC
                LIMIT 1
            """, user_id_str)

            if not record:
                raise HTTPException(status_code=400, detail="No clock-in record found. Please clock in first.")

            if record["clock_out_at"] is not None:
                raise HTTPException(status_code=400, detail="Latest session is already clocked out.")

            # Calculate total time with timezone safety
            clock_in_time = record["clock_in_at"]
            if clock_in_time is None:
                clock_in_time = datetime.now(timezone.utc)
            elif clock_in_time.tzinfo is None:
                clock_in_time = clock_in_time.replace(tzinfo=timezone.utc)

            clock_out_time = datetime.now(timezone.utc)
            total_seconds = max(0, int((clock_out_time - clock_in_time).total_seconds()))

            # Update record
            await conn.execute("""
                UPDATE attendance
                SET clock_out_at = $1, total_seconds = $2
                WHERE id = $3
            """, clock_out_time, total_seconds, record["id"])

        return {
            "status": "success",
            "message": "Clock-out recorded successfully",
            "user": user["email"],
            "clock_in": clock_in_time.isoformat(),
            "clock_out": clock_out_time.isoformat(),
            "total_seconds": total_seconds,
        }

    except HTTPException as he:
        raise he
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Clock-out failed: {str(e)}")


@app.get("/attendance/latest", response_model=AttendanceListResponse, tags=["Attendance"])
async def attendance_latest(
    limit: int = 200,
    employee_id: str = None,
    scope: str = None,
    user=Depends(get_current_user),
):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        records = await get_latest_attendance(conn, user, limit, employee_id, scope)
        return {"records": records}


@app.get("/attendance/report", response_model=AttendanceReportResponse, tags=["Attendance"])
async def attendance_report_endpoint(
    from_date: date = None,
    to_date: date = None,
    employee_id: str = None,
    department_id: str = None,
    status: str = None,
    search: str = None,
    limit: int = 200,
    offset: int = 0,
    user=Depends(get_current_user),
):
    """
    Detailed attendance report with multi-criteria filters for Admin and HR.
    """
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await get_attendance_report(
            conn,
            user,
            from_date=from_date,
            to_date=to_date,
            employee_id=employee_id,
            department_id=department_id,
            status=status,
            search=search,
            limit=limit,
            offset=offset,
        )


@app.put("/attendance/{attendance_id}", response_model=UpdateAttendanceResponse, tags=["Attendance"])
async def attendance_update_endpoint(
    attendance_id: str,
    req: UpdateAttendanceRequest,
    user=Depends(get_current_user),
):
    """
    Update an attendance record directly from the attendance report (Admin / HR).
    """
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await update_attendance_record(conn, user, attendance_id, req)


# =========================================================================
# ATTENDANCE REGULARISATION ROUTES
# =========================================================================

@app.post("/attendance/regularisation/apply", tags=["Attendance Regularisation"])
async def attendance_regularisation_apply(
    req: RegularisationApplyRequest,
    user=Depends(get_current_user),
):
    """
    Employee submits an attendance regularisation request to correct missing or incorrect logs.
    """
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await apply_attendance_regularisation(conn, user, req)


@app.get("/attendance/regularisation/my", tags=["Attendance Regularisation"])
async def attendance_regularisation_my(user=Depends(get_current_user)):
    """
    Get personal attendance regularisation requests.
    """
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        requests = await get_my_regularisations(conn, user)
        return {"requests": requests}


@app.get("/attendance/regularisation/all", tags=["Attendance Regularisation"])
async def attendance_regularisation_all(
    status: str = None,
    department_id: str = None,
    employee_id: str = None,
    user=Depends(get_current_user),
):
    """
    Get all attendance regularisation requests (Admin / HR / Line Manager).
    """
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        requests = await get_all_regularisations(conn, user, status, department_id, employee_id)
        return {"requests": requests}


@app.post("/attendance/regularisation/{reg_id}/action", tags=["Attendance Regularisation"])
async def attendance_regularisation_action(
    reg_id: str,
    req: RegularisationActionRequest,
    user=Depends(get_current_user),
):
    """
    Approve or reject an attendance regularisation request.
    """
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await action_attendance_regularisation(
            conn, user, reg_id, req.action, req.rejection_reason
        )

@app.post("/leaves/apply", response_model=LeaveApplyResponse, tags=["Leave"])
async def leaves_apply(
    bg: BackgroundTasks,
    user=Depends(get_current_user),
    leave_type_id: int = Form(...),
    start_date: date = Form(...),
    end_date: date = Form(...),
    half_day: bool = Form(False),
    half_day_slot: str | None = Form(None),
    reason: str | None = Form(None),
    file: UploadFile | None = File(None)
):
    """
    Apply for leave:
    - Handles all validations
    - Uploads medical document to Supabase for sick > 1 day
    - Inserts leave + approvals + notifications
    """
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        try:
            res = await apply_leave_with_upload(
                conn,
                user,
                bg,
                leave_type_id=leave_type_id,
                start_date=start_date,
                end_date=end_date,
                half_day=half_day,
                half_day_slot=half_day_slot,
                reason=reason,
                file=file
            )

            return {
                "status": res["status"],
                "message": res["message"],
                "leave_id": res["leave_id"],
                "medical_document_url": res.get("medical_document_url")
            }

        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Leave apply failed: {str(e)}")
        

@app.post("/leaves/{leave_id}/approve", tags=["Leave"])
async def leaves_approve(leave_id: str, req: ApproveRejectRequest, bg: BackgroundTasks, user=Depends(get_current_user)):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await approve_leave(conn, user, leave_id, req.comment, bg)

@app.post("/leaves/{leave_id}/reject", tags=["Leave"])
async def leaves_reject(leave_id: str, req: ApproveRejectRequest, bg: BackgroundTasks, user=Depends(get_current_user)):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await reject_leave(conn, user, leave_id, req.comment, bg)

@app.get("/leaves/{leave_id}/status", response_model=LeaveStatusResponse, tags=["Leave"])
async def leaves_status(leave_id: str, user=Depends(get_current_user)):
    try:
        db_pool = get_db_pool()
        async with db_pool.acquire() as conn:
            leave = await conn.fetchrow("SELECT id, status FROM leaves WHERE id=$1", leave_id)
            if not leave:
                raise HTTPException(status_code=404, detail="Leave not found")
            approvals = await conn.fetch("""
                SELECT approver_id, approver_role, decision, decided_at
                FROM leave_approvals WHERE leave_id=$1 ORDER BY decided_at NULLS FIRST
            """, leave_id)
            rows = []
            for a in approvals:
                rows.append({
                    "approver_id": str(a["approver_id"]),
                    "approver_role": a["approver_role"],
                    "decision": a["decision"],
                    "decided_at": a["decided_at"].isoformat() if a["decided_at"] else None
                })
            return {"leave_id": str(leave["id"]), "status": leave["status"], "approvals": rows}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Status failed: {str(e)}")
    

@app.get("/approvals/my", response_model=List[MyApprovalRow], tags=["Leave"])
async def approvals_my(user=Depends(get_current_user)):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await get_my_approvals(conn, user)
    

@app.get("/leaves/my", response_model=List[MyLeaveRow], tags=["Leave"])
async def my_leaves(user=Depends(get_current_user)):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await get_my_leaves(conn, user)
    

@app.get("/leave/calendar", response_model=LeaveCalendarResponse, tags=["Leave"])
async def leave_calendar(month: str = None, user=Depends(get_current_user)):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await get_leave_calendar(conn, month)
    

@app.post("/leaves/{leave_id}/cancel", response_model=CancelLeaveResponse, tags=["Leave"])
async def leaves_cancel(leave_id: str, bg: BackgroundTasks, user=Depends(get_current_user)):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await cancel_leave(conn, user, leave_id, bg)

@app.post("/leave/holidays", tags=["Leave"])
async def add_holiday_api(req: AddHolidayRequest, bg: BackgroundTasks, user=Depends(get_current_user)):
    """
    Add a new holiday to the calendar and broadcast notifications to all portal users (Admin/HR only).
    """
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await add_holiday(conn, user, req.name, req.date, req.notify_all, bg)

@app.get("/leave/holidays", tags=["Leave"])
async def list_holidays_api(year: Optional[int] = None, user=Depends(get_current_user)):
    """
    List all declared holidays.
    """
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await list_all_holidays(conn, year)

@app.delete("/leave/holidays/{holiday_id}", tags=["Leave"])
async def delete_holiday_api(holiday_id: str, user=Depends(get_current_user)):
    """
    Delete a holiday (Admin/HR only).
    """
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await delete_holiday(conn, user, holiday_id)

@app.post("/leaves/assign", response_model=AssignLeaveResponse, tags=["Leave"])
async def assign_leave_api(req: AssignLeaveRequest, bg: BackgroundTasks, user=Depends(get_current_user)):
    """
    Directly assign a leave to an employee (Admin/HR only).
    """
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await assign_leave_by_admin(conn, user, req, bg)

@app.get("/notifications", tags=["Notifications"])
async def get_notifications_api(limit: int = 30, user=Depends(get_current_user)):
    """
    Get in-app notifications for the current user.
    """
    import json
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT id, type, payload, is_read, created_at
            FROM notifications
            WHERE user_id = $1
            ORDER BY created_at DESC
            LIMIT $2
        """, user["id"], limit)
        return [
            {
                "id": str(r["id"]),
                "type": r["type"],
                "payload": json.loads(r["payload"]) if isinstance(r["payload"], str) else (r["payload"] or {}),
                "is_read": r["is_read"],
                "created_at": r["created_at"].isoformat() if r["created_at"] else None
            }
            for r in rows
        ]

@app.post("/notifications/{notification_id}/read", tags=["Notifications"])
async def mark_notification_read_api(notification_id: str, user=Depends(get_current_user)):
    """
    Mark a notification as read.
    """
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        await conn.execute("UPDATE notifications SET is_read = true WHERE id = $1 AND user_id = $2", notification_id, user["id"])
        return {"status": "success"}

@app.post("/notifications/read-all", tags=["Notifications"])
async def mark_all_notifications_read_api(user=Depends(get_current_user)):
    """
    Mark all notifications as read for current user.
    """
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        await conn.execute("UPDATE notifications SET is_read = true WHERE user_id = $1", user["id"])
        return {"status": "success"}
    

@app.post("/resignations/apply", tags=["Resignation"])
async def resignation_apply(req: ResignationApplyRequest, bg: BackgroundTasks, user=Depends(get_current_user)):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await apply_resignation(conn, user, req, bg)

@app.post("/resignations/{resignation_id}/approve", tags=["Resignation"])
async def resignation_approve(resignation_id: str, bg: BackgroundTasks, user=Depends(get_current_user)):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await approve_resignation(conn, user, resignation_id, bg)

@app.post("/resignations/{resignation_id}/reject", tags=["Resignation"])
async def resignation_reject(resignation_id: str, req: ApproveRejectRequest, bg: BackgroundTasks, user=Depends(get_current_user)):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await reject_resignation(conn, user, resignation_id, req.comment, bg)

@app.post("/resignations/{resignation_id}/cancel", response_model=CancelResignationResponse, tags=["Resignation"])
async def resignation_cancel(resignation_id: str, bg: BackgroundTasks, user=Depends(get_current_user)):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await cancel_resignation(conn, user, resignation_id, bg)

@app.get("/resignations/my", response_model=List[MyResignationRow], tags=["Resignation"])
async def resignation_my(user=Depends(get_current_user)):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await get_my_resignations(conn, user)
    

@app.get("/approvals/resignations/my", response_model=List[MyResignationApprovalRow], tags=["Resignation"])
async def resignation_approvals_my(user=Depends(get_current_user)):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await get_my_resignation_approvals(conn, user)
    

@app.post("/employees/add", response_model=AddEmployeeResponse, tags=["Employee"])
async def employees_add(req: AddEmployeeRequest, bg: BackgroundTasks, user=Depends(get_current_user)):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await add_employee(conn, user, req, bg)
    
@app.get("/employees/list", response_model=EmployeeListResponse, tags=["Employee"])
async def employees_list(department: str = None, role: str = None, active: bool = None, user=Depends(get_current_user)):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        records = await list_employees(conn, user, department, role, active)
        return {"employees": records}

@app.get("/org-chart", tags=["Employee"])
async def org_chart_directory(user=Depends(get_current_user)):
    """Get non-sensitive company directory for the Org Chart (all authenticated users)."""
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        records = await get_org_chart(conn)
        return {"employees": records}

@app.get("/employees/{employee_id}", tags=["Employee"])
async def get_employee(employee_id: str, user=Depends(get_current_user)):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await get_employee_details(conn, user, employee_id)

@app.put("/employees/{employee_id}", tags=["Employee"])
async def update_employee_endpoint(employee_id: str, req: UpdateEmployeeRequest, user=Depends(get_current_user)):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await update_employee(conn, user, employee_id, req)
    
@app.get("/policies/my", response_model=PolicyListResponse, tags=["Policy"])
async def my_policies(user=Depends(get_current_user)):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        records = await get_my_policies(conn, user)
        return {"policies": records}

@app.post("/policies/{policy_id}/acknowledge", response_model=PolicyAcknowledgeResponse, tags=["Policy"])
async def policies_acknowledge(policy_id: str, user=Depends(get_current_user)):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await acknowledge_policy(conn, user, policy_id)
    

@app.post("/policies/upload", response_model=PolicyUploadResponse, tags=["Policy"])
async def policies_upload(
    title: str = Form(...),
    description: str = Form(""),
    roles: str = Form(None),          # e.g. "employee,hr"
    departments: str = Form(None),    # e.g. "Tech,Finance"
    file: UploadFile = File(...),
    user=Depends(get_current_user)
):
    roles_list = roles.split(",") if roles else []
    dept_list = departments.split(",") if departments else []
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await upload_policy(conn, user, title, description, file, roles_list, dept_list)
    
@app.post("/recruitments/request", response_model=RecruitmentResponse, tags=["Recruitment"])
async def recruitment_request(req: RecruitmentRequest, bg: BackgroundTasks, user=Depends(get_current_user)):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await raise_recruitment(conn, user, req, bg)

@app.post("/recruitments/{recruitment_id}/approve", tags=["Recruitment"])
async def recruitment_approve(recruitment_id: str, bg: BackgroundTasks, user=Depends(get_current_user)):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await approve_recruitment(conn, user, recruitment_id, bg)

@app.post("/recruitments/{recruitment_id}/reject", tags=["Recruitment"])
async def recruitment_reject(recruitment_id: str, bg: BackgroundTasks, user=Depends(get_current_user)):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await reject_recruitment(conn, user, recruitment_id, bg)

@app.get("/recruitments/my", response_model=List[MyRecruitmentRow], tags=["Recruitment"])
async def my_recruitments(user=Depends(get_current_user)):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await get_my_recruitments(conn, user)

@app.get("/approvals/recruitments/my", tags=["Recruitment"])
async def my_recruitment_approvals(user=Depends(get_current_user)):
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await get_my_recruitment_approvals(conn, user)
    

@app.post("/leaves/accrue-monthly", tags=["Admin"])
async def accrue_leaves_admin(user=Depends(get_current_user)):
    if user["role_name"] != "admin":
        raise HTTPException(status_code=403, detail="Admin only")
    await accrue_annual_leave()
    return {"message": "Monthly accrual completed"}


@app.post("/leaves/carry-forward", tags=["Admin"])
async def carry_forward_leaves_admin(user=Depends(get_current_user)):
    if user["role_name"] != "admin":
        raise HTTPException(status_code=403, detail="Admin only")
    await carry_forward_annual_leave()
    return {"message": "Year-end carry forward completed"}

@app.get("/leaves/balance", response_model=LeaveBalanceResponse, tags=["Leave"])
async def leaves_balance(employee_id: Optional[str] = None, user=Depends(get_current_user)):
    """
    Get leave balances (sick and annual).
    - Employees: their own balance
    - HR/Admin/Manager: can view others’ via ?employee_id=
    """
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await get_leave_balance(conn, user, employee_id)

@app.get("/leaves/summary", response_model=LeaveSummaryResponse, tags=["Leave"])
async def leaves_summary(employee_id: Optional[str] = None, user=Depends(get_current_user)):
    """
    Get summarized sick and annual leave stats:
    - total
    - used
    - remaining
    HR/Admin/Managers can query others via ?employee_id=
    """
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await get_leave_summary(conn, user, employee_id)
    
@app.post("/leaves/upload-medical-doc", tags=["Leave"])
async def upload_medical_doc(file: UploadFile = File(...), user=Depends(get_current_user)):
    """
    Upload medical document for sick leave.
    Returns a Supabase public URL.
    """
    return await upload_medical_document(user, file)

@app.post("/departments/create", response_model=DepartmentCreateResponse, tags=["Departments"])
async def departments_create(req: DepartmentCreateRequest, user=Depends(get_current_user)):
    """
    Create a new department.
    Only Admin or HR can access this.
    """
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await create_department(conn, user, req)

@app.get("/departments/list", tags=["Departments"])
async def departments_list(user=Depends(get_current_user)):
    """
    Get all departments.
    Accessible to Admin, HR, and managers.
    """
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return {"departments": await list_departments(conn, user)}

@app.put("/departments/update", response_model=DepartmentUpdateResponse, tags=["Departments"])
async def departments_update(req: DepartmentUpdateRequest, user=Depends(get_current_user)):
    """
    Update an existing department.
    Only Admin or HR can access this.
    """
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await update_department(conn, user, req)

@app.delete("/departments/{department_id}", tags=["Departments"])
async def departments_delete(department_id: str, user=Depends(get_current_user)):
    """
    Delete an existing department.
    Only Admin or HR can access this.
    """
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await delete_department(conn, user, department_id)
    

@app.post("/roles/create", response_model=RoleCreateResponse, tags=["Roles"])
async def roles_create(req: RoleCreateRequest, user=Depends(get_current_user)):
    """
    Create a new user role.
    Only Admin or HR can access this endpoint.
    """
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await create_role(conn, user, req)

@app.get("/roles/list", tags=["Roles"])
async def roles_list(user=Depends(get_current_user)):
    """
    Get all roles.
    Only Admin and HR can access this endpoint.
    """
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return {"roles": await list_roles(conn, user)}

@app.put("/roles/update", response_model=RoleUpdateResponse, tags=["Roles"])
async def roles_update(req: RoleUpdateRequest, user=Depends(get_current_user)):
    """
    Update an existing role.
    Only Admin or HR can access this endpoint.
    """
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await update_role(conn, user, req)

@app.delete("/roles/{role_id}", tags=["Roles"])
async def roles_delete(role_id: str, user=Depends(get_current_user)):
    """
    Delete an existing role.
    Only Admin or HR can access this endpoint.
    """
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await delete_role(conn, user, role_id)
    

@app.post("/auth/reset-password", response_model=ResetPasswordResponse, tags=["Auth"])
async def reset_password_api(req: ResetPasswordRequest):
    """
    Allow user to reset their password using email.
    """
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await reset_password(conn, req)

# --- Settings & Profile Endpoints ---

@app.get("/profile/me", tags=["Settings"])
async def get_my_profile_api(user=Depends(get_current_user)):
    """
    Get detailed profile of currently logged-in user.
    """
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await get_my_profile(conn, user)

@app.put("/profile/me", tags=["Settings"])
async def update_my_profile_api(req: UpdateProfileRequest, user=Depends(get_current_user)):
    """
    Update personal/contact information of currently logged-in user.
    """
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await update_my_profile(conn, user, req)

@app.post("/profile/change-password", tags=["Settings"])
async def change_my_password_api(req: ChangePasswordRequest, user=Depends(get_current_user)):
    """
    Change password of currently logged-in user.
    """
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await change_my_password(conn, user, req)

@app.get("/settings/company", response_model=CompanySettingsResponse, tags=["Settings"])
async def get_company_settings_api(user=Depends(get_current_user)):
    """
    Get global company settings.
    """
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await get_company_settings(conn)

@app.put("/settings/company", tags=["Settings"])
async def update_company_settings_api(req: CompanySettingsRequest, user=Depends(get_current_user)):
    """
    Update global company settings. (Admin/HR only)
    """
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await update_company_settings(conn, user, req)

class LeaveTypeCreateRequest(BaseModel):
    name: str
    default_days: int

@app.get("/settings/leave-types", tags=["Settings"])
async def get_leave_types_api(user=Depends(get_current_user)):
    """
    Get all leave types.
    """
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        rows = await conn.fetch("SELECT id, name, default_days FROM leave_types ORDER BY id")
        return [{"id": r["id"], "name": r["name"], "default_days": r["default_days"]} for r in rows]

@app.post("/settings/leave-types", tags=["Settings"])
async def create_leave_type_api(req: LeaveTypeCreateRequest, user=Depends(get_current_user)):
    """
    Create a new leave type. (Admin/HR only)
    """
    if user["role"] not in ("admin", "hr"):
        raise HTTPException(status_code=403, detail="Only HR or Admin can add leave types")
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        try:
            await conn.execute(
                "INSERT INTO leave_types (name, default_days) VALUES ($1, $2)",
                req.name.strip().lower(), req.default_days
            )
        except Exception as e:
            if "unique" in str(e).lower():
                raise HTTPException(status_code=400, detail="Leave type already exists")
            raise HTTPException(status_code=500, detail=str(e))
    return {"status": "success", "message": "Leave type created successfully"}

@app.delete("/settings/leave-types/{leave_type_id}", tags=["Settings"])
async def delete_leave_type_api(leave_type_id: int, user=Depends(get_current_user)):
    """
    Delete a leave type. (Admin/HR only)
    Rejects deletion if any leave requests already reference this leave type.
    """
    if user["role"] not in ("admin", "hr"):
        raise HTTPException(status_code=403, detail="Only HR or Admin can delete leave types")
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        exists = await conn.fetchval("SELECT 1 FROM leave_types WHERE id = $1", leave_type_id)
        if not exists:
            raise HTTPException(status_code=404, detail="Leave type not found")
        in_use = await conn.fetchval("SELECT COUNT(*) FROM leaves WHERE leave_type_id = $1", leave_type_id)
        if in_use and in_use > 0:
            raise HTTPException(
                status_code=409,
                detail="Cannot delete leave type because existing leave requests reference it",
            )
        async with conn.transaction():
            await conn.execute("DELETE FROM leave_balance WHERE leave_type_id = $1", leave_type_id)
            await conn.execute("DELETE FROM leave_types WHERE id = $1", leave_type_id)
    return {"status": "success", "message": "Leave type deleted successfully"}

# --- Dashboard Summary Endpoint ---

@app.get("/dashboard/summary", response_model=DashboardSummaryResponse, tags=["Dashboard"])
async def get_dashboard_summary_api(user=Depends(get_current_user)):
    """
    Get dynamic, role-appropriate dashboard metrics and actions.
    """
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        return await get_dashboard_summary(conn, user)

if __name__ == "__main__":
    import os
    port = int(os.environ.get("PORT", 10000))  # Render provides PORT env var
    uvicorn.run(app, host="0.0.0.0", port=port)