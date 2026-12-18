from decimal import Decimal

import httpx
import pytest

from app.agent.policies import classify_intent
from app.core.errors import InvalidRequestError
from app.tools.planning import BudgetPlanArguments, plan_monthly_budget
from app.tools.registry import build_tool_registry
from tests.conftest import StubbedUpstream


@pytest.mark.parametrize("limit", [None, Decimal("100.00")])
async def test_plan_is_bounded_read_only_and_balances(
    upstream: StubbedUpstream, limit: Decimal | None
) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.headers["authorization"] == "Bearer token-1"
        if "/budgets/" in request.url.path:
            return httpx.Response(404)
        if request.url.path.endswith("categories"):
            return httpx.Response(
                200, json=[{"categoryId": n, "categoryName": str(n), "totalAmount": "1"} for n in range(1, 4)]
            )
        return httpx.Response(200, json=[])

    upstream.respond_from(respond)
    result = await plan_monthly_budget(
        upstream.client, upstream.context, BudgetPlanArguments(month="2099-01", spending_limit=limit)
    )
    assert len(upstream.requests) == 6
    assert len(set(result.history_months)) == 3
    assert result.historical_monthly_average == 3
    assert not result.existing_budget.has_budget
    if limit is None:
        assert result.unallocated is None
        assert all(a.suggested_amount is None for a in result.allocations)
        assert "spending limit" in result.questions[0]
    else:
        assert result.unallocated == Decimal("0.01")
        assert sum(a.suggested_amount or Decimal(0) for a in result.allocations) + result.unallocated == limit


async def test_planning_rejects_identity_arguments(upstream: StubbedUpstream) -> None:
    with pytest.raises(InvalidRequestError):
        await build_tool_registry().execute(
            "plan_monthly_budget",
            client=upstream.client,
            context=upstream.context,
            arguments={"month": "2099-01", "userId": 2},
        )
    assert upstream.requests == []


def test_budget_planning_does_not_enter_write_path() -> None:
    assert classify_intent("Create a budget plan for next month") == "data"
