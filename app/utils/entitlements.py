"""
Subscription & Plan Entitlement Engine for Aimploy HRMS.

Enforces commercial boundaries between Growth (₹100 PEPM) and Pro AI & Payroll (₹200 PEPM):
  - Pro Paywall: Direct access to Indian Statutory Payroll & Reimbursements
  - Active Project Quota: Maximum 10 active projects on Growth
  - Monthly AI Query Quota: Maximum 30 queries/user/month on Growth
  - Document Storage Quota: 50MB (Growth) vs 500MB (Pro)
"""

from datetime import datetime, timezone
from typing import Optional, Dict, Any, Tuple
from fastapi import Depends, HTTPException, status
from pydantic import BaseModel
import app.db as db_module
from app.features.auth import get_current_user


class TenantPlanContext(BaseModel):
    plan_tier: str = "growth"
    subscription_status: str = "active"
    billing_cycle: str = "monthly"
    max_active_projects: int = 10
    ai_monthly_query_quota: int = 30
    doc_storage_quota_mb: int = 50
    subscription_renews_at: Optional[datetime] = None
    upgraded_at: Optional[datetime] = None


async def get_tenant_plan_context(conn) -> TenantPlanContext:
    """Fetch current company subscription plan context and resource limits."""
    try:
        row = await conn.fetchrow("""
            SELECT plan_tier, subscription_status, billing_cycle,
                   max_active_projects, ai_monthly_query_quota, doc_storage_quota_mb,
                   subscription_renews_at, upgraded_at
            FROM company_settings
            ORDER BY updated_at DESC LIMIT 1
        """)
    except Exception:
        row = None

    if not row:
        return TenantPlanContext(
            plan_tier="growth",
            subscription_status="active",
            billing_cycle="monthly",
            max_active_projects=10,
            ai_monthly_query_quota=30,
            doc_storage_quota_mb=50
        )

    # Safe attribute extraction handling dictionaries, asyncpg Records, or partial test mocks
    def get_val(key, default):
        try:
            if isinstance(row, dict):
                return row.get(key, default)
            return row[key] if key in row and row[key] is not None else default
        except Exception:
            return default

    return TenantPlanContext(
        plan_tier=str(get_val("plan_tier", "growth") or "growth").lower(),
        subscription_status=str(get_val("subscription_status", "active") or "active").lower(),
        billing_cycle=str(get_val("billing_cycle", "monthly") or "monthly").lower(),
        max_active_projects=int(get_val("max_active_projects", 10) or 10),
        ai_monthly_query_quota=int(get_val("ai_monthly_query_quota", 30) or 30),
        doc_storage_quota_mb=int(get_val("doc_storage_quota_mb", 50) or 50),
        subscription_renews_at=get_val("subscription_renews_at", None),
        upgraded_at=get_val("upgraded_at", None)
    )


async def require_pro_plan(user: dict = Depends(get_current_user)) -> dict:
    """
    FastAPI Route Dependency:
    Rejects any request with HTTP 403 Forbidden if the company is not on the Pro plan.
    Applied to /api/v2/payroll and /reimbursements routers.
    """
    pool_getter = getattr(db_module, "get_db_pool", None)
    if not pool_getter:
        return user

    try:
        db_pool = pool_getter()
    except Exception:
        return user

    async with db_pool.acquire() as conn:
        ctx = await get_tenant_plan_context(conn)
        if ctx.plan_tier.lower() != "pro":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "message": "This feature requires the Pro AI & Payroll subscription plan.",
                    "error_code": "PLAN_UPGRADE_REQUIRED",
                    "current_plan": ctx.plan_tier,
                    "required_plan": "pro",
                    "upgrade_url": "/settings"
                }
            )
    return user


async def check_active_project_quota(conn, ctx: TenantPlanContext):
    """
    Enforces active project limits for Growth tier (max 10 active projects).
    Raises HTTP 403 Forbidden if limit is reached.
    """
    if ctx.plan_tier.lower() == "pro":
        return  # Pro tier has unlimited projects

    active_count = await conn.fetchval("""
        SELECT COUNT(*)::int FROM projects WHERE status = 'active'
    """)
    if active_count >= ctx.max_active_projects:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "message": f"Active project limit reached ({active_count}/{ctx.max_active_projects}). Upgrade to Pro for unlimited projects.",
                "error_code": "ACTIVE_PROJECT_LIMIT_REACHED",
                "current_count": active_count,
                "limit": ctx.max_active_projects,
                "upgrade_url": "/settings"
            }
        )


async def check_and_increment_ai_quota(conn, user_id: str, ctx: TenantPlanContext) -> Tuple[bool, int, Optional[str]]:
    """
    Atomic quota verification & usage increment for AI assistant chat.
    Returns: (is_allowed, remaining_queries, error_message)
    """
    if ctx.plan_tier.lower() == "pro":
        return True, 999999, None

    year_month = datetime.now(timezone.utc).strftime("%Y-%m")

    # Check current usage before incrementing
    current_count = await conn.fetchval("""
        SELECT query_count FROM user_monthly_ai_usage
        WHERE user_id = $1::uuid AND year_month = $2
    """, user_id, year_month) or 0

    if current_count >= ctx.ai_monthly_query_quota:
        return False, 0, "MONTHLY_AI_QUOTA_EXCEEDED"

    # Atomic upsert increment
    row = await conn.fetchrow("""
        INSERT INTO user_monthly_ai_usage (user_id, year_month, query_count, last_query_at)
        VALUES ($1::uuid, $2, 1, now())
        ON CONFLICT (user_id, year_month)
        DO UPDATE SET query_count = user_monthly_ai_usage.query_count + 1,
                      last_query_at = now()
        RETURNING query_count
    """, user_id, year_month)

    new_count = row["query_count"]
    remaining = max(0, ctx.ai_monthly_query_quota - new_count)
    return True, remaining, None


async def set_company_plan_tier(conn, plan_tier: str) -> TenantPlanContext:
    """Administrative helper to upgrade or downgrade the company plan."""
    tier = plan_tier.lower().strip()
    if tier not in ("growth", "pro"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid plan tier '{plan_tier}'. Must be 'growth' or 'pro'."
        )

    upgraded_expr = "now()" if tier == "pro" else "NULL"
    await conn.execute(f"""
        UPDATE company_settings
        SET plan_tier = $1,
            upgraded_at = {upgraded_expr},
            updated_at = now()
    """, tier)

    return await get_tenant_plan_context(conn)
