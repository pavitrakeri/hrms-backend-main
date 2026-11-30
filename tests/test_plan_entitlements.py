"""
Automated Unit and Integration Tests for Subscription Plan Entitlements (TSK-04, TSK-05, TSK-06).

Covers:
  1. Pro Paywall Enforcement on /api/v2/payroll/* and /reimbursements/* (HTTP 403 vs HTTP 200)
  2. Active Project Quota Enforcement for Growth Plan (max 10 projects)
  3. AI Assistant Query Quota & Graceful Fallback (30 queries/user/month)
  4. Administrative Plan Toggle via /settings/company (Growth <-> Pro)
"""

import pytest
import uuid
from datetime import datetime, timezone
from fastapi.testclient import TestClient
from app.main import app
from app.features.auth import get_current_user
from app.utils.entitlements import (
    TenantPlanContext,
    get_tenant_plan_context,
    set_company_plan_tier,
    check_active_project_quota,
    check_and_increment_ai_quota,
)


class MockConnection:
    """In-memory mock database connection for entitlement unit tests."""
    def __init__(self, plan_tier="growth"):
        self.plan_tier = plan_tier
        self.active_projects_count = 0
        self.user_ai_usage = {}

    async def fetchrow(self, query, *args):
        q = query.lower()
        if "from company_settings" in q:
            return {
                "plan_tier": self.plan_tier,
                "subscription_status": "active",
                "billing_cycle": "monthly",
                "max_active_projects": 10,
                "ai_monthly_query_quota": 30,
                "doc_storage_quota_mb": 50,
                "subscription_renews_at": None,
                "upgraded_at": datetime.now(timezone.utc) if self.plan_tier == "pro" else None,
            }
        if "insert into user_monthly_ai_usage" in q:
            user_id = str(args[0])
            count = self.user_ai_usage.get(user_id, 0) + 1
            self.user_ai_usage[user_id] = count
            return {"query_count": count}
        return None

    async def fetchval(self, query, *args):
        q = query.lower()
        if "count(*)::int from projects" in q:
            return self.active_projects_count
        if "select query_count from user_monthly_ai_usage" in q:
            user_id = str(args[0])
            return self.user_ai_usage.get(user_id, 0)
        return None

    async def execute(self, query, *args):
        q = query.lower()
        if "update company_settings" in q:
            self.plan_tier = args[0]
        return "OK"


class MockPool:
    """Mock connection pool yielding MockConnection."""
    def __init__(self, plan_tier="growth"):
        self.conn = MockConnection(plan_tier=plan_tier)

    def acquire(self):
        conn = self.conn
        class Context:
            async def __aenter__(self):
                return conn
            async def __aexit__(self, exc_type, exc_val, exc_tb):
                pass
        return Context()


# ------------------------------------------------------------------------------
# 1. Paywall API Tests (/api/v2/payroll and /reimbursements)
# ------------------------------------------------------------------------------
def test_payroll_and_reimbursement_locked_on_growth(monkeypatch):
    """When tenant is on Growth (₹100), /api/v2/payroll and /reimbursements must return HTTP 403."""
    mock_pool = MockPool(plan_tier="growth")
    monkeypatch.setattr("app.db.get_db_pool", lambda: mock_pool)

    # Actor is an HR admin
    user_payload = {"id": str(uuid.uuid4()), "email": "hr@aimploy.in", "role": "hr", "permissions": ["manage_payroll"]}
    app.dependency_overrides[get_current_user] = lambda: user_payload

    try:
        with TestClient(app) as client:
            # 1. Payroll attempt
            res_payroll = client.get("/api/v2/payroll/company-statutory")
            assert res_payroll.status_code == 403
            data = res_payroll.json()
            assert data["detail"]["error_code"] == "PLAN_UPGRADE_REQUIRED"
            assert data["detail"]["current_plan"] == "growth"
            assert data["detail"]["required_plan"] == "pro"

            # 2. Reimbursements attempt
            res_reimb = client.get("/reimbursements/my")
            assert res_reimb.status_code == 403
            reimb_data = res_reimb.json()
            assert reimb_data["detail"]["error_code"] == "PLAN_UPGRADE_REQUIRED"
    finally:
        app.dependency_overrides.clear()


def test_payroll_and_reimbursement_unlocked_on_pro(monkeypatch):
    """When tenant is on Pro (₹200), /api/v2/payroll and /reimbursements proceed normally."""
    mock_pool = MockPool(plan_tier="pro")
    monkeypatch.setattr("app.db.get_db_pool", lambda: mock_pool)

    # Mock master_service.get_company_statutory_details so endpoint executes cleanly
    async def mock_statutory(conn):
        now_iso = datetime.now(timezone.utc).isoformat()
        return {
            "id": str(uuid.uuid4()),
            "company_name": "Aimploy Tech Pvt Ltd",
            "legal_name": "Aimploy Tech Pvt Ltd",
            "pan_number": "ABCDE1234F",
            "tan_number": "BLRA12345C",
            "epf_establishment_code": "KNBLR0012345000",
            "epfo_establishment_code": "KNBLR0012345000",
            "esic_establishment_code": None,
            "registered_address": "Bangalore",
            "created_at": now_iso,
            "updated_at": now_iso,
        }

    monkeypatch.setattr("app.features.payroll_v2.master_service.get_company_statutory_details", mock_statutory)

    user_payload = {"id": str(uuid.uuid4()), "email": "hr@aimploy.in", "role": "hr", "permissions": ["manage_payroll"]}
    app.dependency_overrides[get_current_user] = lambda: user_payload

    try:
        with TestClient(app) as client:
            res_payroll = client.get("/api/v2/payroll/company-statutory")
            assert res_payroll.status_code == 200
            assert res_payroll.json()["company_name"] == "Aimploy Tech Pvt Ltd"
    finally:
        app.dependency_overrides.clear()


# ------------------------------------------------------------------------------
# 2. Active Projects Limit Guard Tests
# ------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_active_project_limit_enforced_on_growth():
    """Active project quota raises 403 when active count reaches 10 on Growth."""
    conn = MockConnection(plan_tier="growth")
    ctx = TenantPlanContext(plan_tier="growth", max_active_projects=10)

    # 9 active projects: Allowed
    conn.active_projects_count = 9
    await check_active_project_quota(conn, ctx)

    # 10 active projects: Forbidden
    conn.active_projects_count = 10
    with pytest.raises(Exception) as exc_info:
        await check_active_project_quota(conn, ctx)
    assert "ACTIVE_PROJECT_LIMIT_REACHED" in str(exc_info.value)


@pytest.mark.asyncio
async def test_active_project_unlimited_on_pro():
    """Active project quota is bypassed on Pro tier even at 50 active projects."""
    conn = MockConnection(plan_tier="pro")
    ctx = TenantPlanContext(plan_tier="pro", max_active_projects=10)

    conn.active_projects_count = 50
    # Should not raise exception
    await check_active_project_quota(conn, ctx)


# ------------------------------------------------------------------------------
# 3. Monthly AI Query Quota Tests
# ------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_ai_query_quota_throttling_on_growth():
    """Growth users are allowed up to 30 queries, and throttled on query 31."""
    conn = MockConnection(plan_tier="growth")
    ctx = TenantPlanContext(plan_tier="growth", ai_monthly_query_quota=30)
    user_id = str(uuid.uuid4())

    # Simulate 29 queries
    conn.user_ai_usage[user_id] = 29
    allowed, remaining, err = await check_and_increment_ai_quota(conn, user_id, ctx)
    assert allowed is True
    assert remaining == 0  # 30th query just used

    # 31st query attempt
    conn.user_ai_usage[user_id] = 30
    allowed, remaining, err = await check_and_increment_ai_quota(conn, user_id, ctx)
    assert allowed is False
    assert err == "MONTHLY_AI_QUOTA_EXCEEDED"


@pytest.mark.asyncio
async def test_ai_query_unlimited_on_pro():
    """Pro users have fair-use unlimited queries and never get throttled."""
    conn = MockConnection(plan_tier="pro")
    ctx = TenantPlanContext(plan_tier="pro", ai_monthly_query_quota=30)
    user_id = str(uuid.uuid4())

    conn.user_ai_usage[user_id] = 250
    allowed, remaining, err = await check_and_increment_ai_quota(conn, user_id, ctx)
    assert allowed is True
    assert err is None


# ------------------------------------------------------------------------------
# 4. Plan Upgrade / Downgrade Helper Tests
# ------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_set_company_plan_tier():
    """Admins can toggle the plan tier between growth and pro."""
    conn = MockConnection(plan_tier="growth")

    # Upgrade to pro
    updated = await set_company_plan_tier(conn, "pro")
    assert updated.plan_tier == "pro"
    assert conn.plan_tier == "pro"

    # Downgrade back to growth
    updated_back = await set_company_plan_tier(conn, "growth")
    assert updated_back.plan_tier == "growth"
    assert conn.plan_tier == "growth"


# ------------------------------------------------------------------------------
# 5. Policy Search RAG by Plan Tier
# ------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_policy_search_rag_by_plan(monkeypatch):
    """Pro plan evaluates vector RAG embeddings; Growth plan uses SQL ILIKE search."""
    from app.ai.rag import search_policies

    class MockPolicyConn:
        def __init__(self):
            self.vector_searched = False
            self.ilike_searched = False

        async def fetch(self, query, *args):
            q = query.lower()
            if "from policy_embeddings" in q:
                self.vector_searched = True
                return []
            if "from policies" in q and "ilike" in q:
                self.ilike_searched = True
                return [{"title": "Leave Policy", "description": "30 days annual leave", "file_url": None}]
            return []

    async def mock_get_embedding(text):
        return [0.1, 0.2, 0.3]

    monkeypatch.setattr("app.ai.rag.get_embedding", mock_get_embedding)

    # Pro plan with vector search enabled
    pro_conn = MockPolicyConn()
    await search_policies(pro_conn, "leave rules", plan_tier="pro")
    assert pro_conn.vector_searched is True

    # Growth plan falls straight to keyword fallback without vector embeddings
    growth_conn = MockPolicyConn()
    results_growth = await search_policies(growth_conn, "leave rules", plan_tier="growth")
    assert growth_conn.vector_searched is False
    assert growth_conn.ilike_searched is True
    assert len(results_growth) == 1


# ------------------------------------------------------------------------------
# 6. AI Usage Endpoint (/ai/usage)
# ------------------------------------------------------------------------------
def test_ai_usage_endpoint(monkeypatch):
    """GET /ai/usage returns proper plan quota and remaining counts."""
    mock_pool = MockPool(plan_tier="growth")
    monkeypatch.setattr("app.db.get_db_pool", lambda: mock_pool)
    monkeypatch.setattr("app.ai.routes.get_db_pool", lambda: mock_pool)

    user_payload = {"id": str(uuid.uuid4()), "email": "emp@aimploy.in", "role": "employee", "permissions": []}
    app.dependency_overrides[get_current_user] = lambda: user_payload

    try:
        with TestClient(app) as client:
            res = client.get("/ai/usage")
            assert res.status_code == 200
            data = res.json()
            assert data["plan_tier"] == "growth"
            assert data["quota"] == 30
            assert data["is_unlimited"] is False
    finally:
        app.dependency_overrides.clear()
