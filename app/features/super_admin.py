import logging
from typing import Optional, Dict, Any, List
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from app.db import get_db_pool
from app.features.auth import get_current_user

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/super-admin", tags=["Super Admin Platform"])

def require_super_admin(user: dict = Depends(get_current_user)):
    role = (user.get("role") or "").lower().strip()
    if role not in ("super_admin", "admin"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden. Super-Admin platform operator privileges required.",
        )
    return user


class OnboardCompanyRequest(BaseModel):
    company_name: str = Field(..., min_length=2, max_length=255)
    slug: str = Field(..., min_length=2, max_length=100)
    plan_tier: str = Field("growth", description="'growth' or 'pro'")
    subscription_status: str = Field("active", description="'active', 'trialing', or 'suspended'")
    billing_cycle: str = Field("monthly", description="'monthly' or 'annual'")
    contact_email: Optional[str] = None
    contact_phone: Optional[str] = None
    admin_name: Optional[str] = None
    employee_count: int = Field(1, ge=1)


class UpdateCompanyRequest(BaseModel):
    company_name: Optional[str] = None
    plan_tier: Optional[str] = None
    subscription_status: Optional[str] = None
    billing_cycle: Optional[str] = None
    contact_email: Optional[str] = None
    contact_phone: Optional[str] = None
    admin_name: Optional[str] = None
    employee_count: Optional[int] = None
    max_active_projects: Optional[int] = None
    ai_monthly_query_quota: Optional[int] = None


@router.get("/overview")
async def get_super_admin_overview(user: dict = Depends(require_super_admin)):
    """Fetch high-level platform SaaS metrics across all onboarded client tenants."""
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        rows = await conn.fetch("SELECT * FROM onboarded_companies ORDER BY created_at ASC")

    total_companies = len(rows)
    growth_count = sum(1 for r in rows if (r["plan_tier"] or "").lower() == "growth")
    pro_count = sum(1 for r in rows if (r["plan_tier"] or "").lower() == "pro")
    active_count = sum(1 for r in rows if (r["subscription_status"] or "").lower() == "active")
    trialing_count = sum(1 for r in rows if (r["subscription_status"] or "").lower() == "trialing")
    suspended_count = sum(1 for r in rows if (r["subscription_status"] or "").lower() == "suspended")
    total_employees = sum(r["employee_count"] or 0 for r in rows)

    # Calculated Monthly Recurring Revenue (₹100 PEPM for Growth, ₹200 PEPM for Pro)
    estimated_mrr = sum(
        (r["employee_count"] or 0) * (200 if (r["plan_tier"] or "").lower() == "pro" else 100)
        for r in rows
        if (r["subscription_status"] or "").lower() in ("active", "trialing")
    )

    return {
        "total_companies": total_companies,
        "growth_companies": growth_count,
        "pro_companies": pro_count,
        "active_companies": active_count,
        "trialing_companies": trialing_count,
        "suspended_companies": suspended_count,
        "total_managed_employees": total_employees,
        "estimated_mrr": estimated_mrr,
    }


@router.get("/companies")
async def list_onboarded_companies(user: dict = Depends(require_super_admin)):
    """List all onboarded client companies and their subscription states."""
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT id, company_name, slug, plan_tier, subscription_status, billing_cycle,
                   max_active_projects, ai_monthly_query_quota, doc_storage_quota_mb,
                   contact_email, contact_phone, admin_name, employee_count, is_active,
                   created_at, updated_at
            FROM onboarded_companies
            ORDER BY created_at DESC
        """)

    return [
        {
            "id": str(r["id"]),
            "company_name": r["company_name"],
            "slug": r["slug"],
            "plan_tier": r["plan_tier"] or "growth",
            "subscription_status": r["subscription_status"] or "active",
            "billing_cycle": r["billing_cycle"] or "monthly",
            "max_active_projects": r["max_active_projects"],
            "ai_monthly_query_quota": r["ai_monthly_query_quota"],
            "doc_storage_quota_mb": r["doc_storage_quota_mb"],
            "contact_email": r["contact_email"],
            "contact_phone": r["contact_phone"],
            "admin_name": r["admin_name"],
            "employee_count": r["employee_count"],
            "is_active": r["is_active"],
            "created_at": r["created_at"].isoformat() if r["created_at"] else None,
            "updated_at": r["updated_at"].isoformat() if r["updated_at"] else None,
        }
        for r in rows
    ]


@router.post("/companies")
async def onboard_company(req: OnboardCompanyRequest, user: dict = Depends(require_super_admin)):
    """Onboard a new client company into Aimploy HRMS."""
    slug_clean = req.slug.lower().strip().replace(" ", "-")
    plan_tier_clean = req.plan_tier.lower().strip()
    if plan_tier_clean not in ("growth", "pro"):
        raise HTTPException(status_code=400, detail="Invalid plan_tier. Must be 'growth' or 'pro'.")

    sub_status_clean = req.subscription_status.lower().strip()
    if sub_status_clean not in ("active", "trialing", "suspended"):
        raise HTTPException(status_code=400, detail="Invalid subscription_status.")

    max_projects = 999999 if plan_tier_clean == "pro" else 10
    ai_quota = 999999 if plan_tier_clean == "pro" else 30
    doc_quota = 500 if plan_tier_clean == "pro" else 50

    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        existing = await conn.fetchval(
            "SELECT 1 FROM onboarded_companies WHERE slug = $1", slug_clean
        )
        if existing:
            raise HTTPException(
                status_code=409, detail=f"Company with slug '{slug_clean}' already exists."
            )

        row = await conn.fetchrow("""
            INSERT INTO onboarded_companies (
                company_name, slug, plan_tier, subscription_status, billing_cycle,
                max_active_projects, ai_monthly_query_quota, doc_storage_quota_mb,
                contact_email, contact_phone, admin_name, employee_count
            )
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)
            RETURNING *
        """, req.company_name, slug_clean, plan_tier_clean, sub_status_clean, req.billing_cycle,
           max_projects, ai_quota, doc_quota, req.contact_email, req.contact_phone, req.admin_name, req.employee_count)

    return {
        "status": "success",
        "message": f"Company '{req.company_name}' successfully onboarded.",
        "company": {
            "id": str(row["id"]),
            "company_name": row["company_name"],
            "slug": row["slug"],
            "plan_tier": row["plan_tier"],
            "subscription_status": row["subscription_status"],
            "employee_count": row["employee_count"],
        },
    }


@router.patch("/companies/{company_id}")
async def update_company(
    company_id: str,
    req: UpdateCompanyRequest,
    user: dict = Depends(require_super_admin),
):
    """Update client company settings, change plan tier (Growth <-> Pro), or toggle status."""
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        existing = await conn.fetchrow(
            "SELECT * FROM onboarded_companies WHERE id = $1::uuid", company_id
        )
        if not existing:
            raise HTTPException(status_code=404, detail="Company not found.")

        target_plan = (req.plan_tier or existing["plan_tier"]).lower().strip()
        target_status = (req.subscription_status or existing["subscription_status"]).lower().strip()
        target_cycle = (req.billing_cycle or existing["billing_cycle"]).lower().strip()
        target_name = req.company_name or existing["company_name"]
        target_email = req.contact_email if req.contact_email is not None else existing["contact_email"]
        target_phone = req.contact_phone if req.contact_phone is not None else existing["contact_phone"]
        target_admin = req.admin_name if req.admin_name is not None else existing["admin_name"]
        target_emp_count = req.employee_count if req.employee_count is not None else existing["employee_count"]

        max_projects = 999999 if target_plan == "pro" else 10
        ai_quota = 999999 if target_plan == "pro" else 30
        doc_quota = 500 if target_plan == "pro" else 50

        await conn.execute("""
            UPDATE onboarded_companies
            SET company_name = $1,
                plan_tier = $2,
                subscription_status = $3,
                billing_cycle = $4,
                contact_email = $5,
                contact_phone = $6,
                admin_name = $7,
                employee_count = $8,
                max_active_projects = $9,
                ai_monthly_query_quota = $10,
                doc_storage_quota_mb = $11,
                updated_at = now()
            WHERE id = $12::uuid
        """, target_name, target_plan, target_status, target_cycle, target_email,
           target_phone, target_admin, target_emp_count, max_projects, ai_quota, doc_quota, company_id)

        # If updating the primary Aimploy tenant, synchronize company_settings
        if existing["slug"] == "aimploy":
            upgraded_expr = "now()" if target_plan == "pro" else "NULL"
            await conn.execute(f"""
                UPDATE company_settings
                SET plan_tier = $1,
                    subscription_status = $2,
                    billing_cycle = $3,
                    max_active_projects = $4,
                    ai_monthly_query_quota = $5,
                    doc_storage_quota_mb = $6,
                    upgraded_at = {upgraded_expr},
                    updated_at = now()
            """, target_plan, target_status, target_cycle, max_projects, ai_quota, doc_quota)

    return {
        "status": "success",
        "message": f"Company '{target_name}' updated successfully.",
        "plan_tier": target_plan,
        "subscription_status": target_status,
    }


@router.delete("/companies/{company_id}")
async def delete_company(company_id: str, user: dict = Depends(require_super_admin)):
    """Deactivate or remove a company tenant."""
    db_pool = get_db_pool()
    async with db_pool.acquire() as conn:
        existing = await conn.fetchrow(
            "SELECT slug FROM onboarded_companies WHERE id = $1::uuid", company_id
        )
        if not existing:
            raise HTTPException(status_code=404, detail="Company not found.")
        if existing["slug"] == "aimploy":
            raise HTTPException(status_code=400, detail="Cannot delete root provider company 'aimploy'.")

        await conn.execute("DELETE FROM onboarded_companies WHERE id = $1::uuid", company_id)

    return {"status": "success", "message": "Company removed successfully."}
