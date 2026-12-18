from decimal import Decimal

import httpx
import pytest

from app.core.errors import InvalidRequestError
from app.tools.investigation import InvestigationArguments, investigate_spending_change
from app.tools.registry import build_tool_registry
from tests.conftest import StubbedUpstream


async def test_comparison_drills_into_both_periods_as_the_caller(upstream: StubbedUpstream) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.headers["authorization"] == "Bearer token-1"
        if request.url.path.endswith("categories"):
            amount = "20.25" if request.url.params["startDate"] == "2025-02-01" else "10.10"
            return httpx.Response(
                200, json=[{"categoryId": 1, "categoryName": "Food", "totalAmount": amount}]
            )
        return httpx.Response(
            200, json={"content": [], "page": 0, "size": 3, "totalElements": 0, "totalPages": 0, "last": True}
        )

    upstream.respond_from(respond)
    result = await investigate_spending_change(
        upstream.client, upstream.context, InvestigationArguments(month="2025-02")
    )
    assert result.change == Decimal("10.15")
    assert result.previous_end.isoformat() == "2025-01-31"
    assert result.current_end.isoformat() == "2025-02-28"
    assert len(upstream.requests) == 4
    assert upstream.requests[2].url.params["categoryId"] == "1"
    assert upstream.requests[3].url.params["startDate"] == "2025-01-01"


async def test_empty_periods_do_not_trigger_drilldowns(upstream: StubbedUpstream) -> None:
    upstream.respond_with(200, [])
    result = await investigate_spending_change(
        upstream.client, upstream.context, InvestigationArguments(month="2025-02")
    )
    assert result.change == 0
    assert result.examples == []
    assert len(upstream.requests) == 2


async def test_identity_injection_is_rejected(upstream: StubbedUpstream) -> None:
    with pytest.raises(InvalidRequestError):
        await build_tool_registry().execute(
            "investigate_spending_change",
            client=upstream.client,
            context=upstream.context,
            arguments={"month": "2025-02", "userId": 2},
        )
    assert not upstream.requests
