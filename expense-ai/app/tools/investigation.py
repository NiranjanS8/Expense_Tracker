"""Bounded monthly spending investigation using owner-scoped API reads."""

from calendar import monthrange
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from pydantic import Field

from app.core.errors import InvalidRequestError
from app.identity.user_context import UserContext
from app.integrations.expense_tracker_client import ExpenseTrackerClient
from app.tools.common import CategorySpending, Month, ToolArguments, UpstreamModel, parse_upstream_list
from app.tools.expenses import ExpenseSearchArguments, ExpenseSearchResult, ExpenseSortField, search_expenses


class InvestigationArguments(ToolArguments):
    month: Month = Field(description="Month to investigate, YYYY-MM. Ask the user if unclear.")


class SpendingInvestigation(UpstreamModel):
    current_start: date
    current_end: date
    previous_start: date
    previous_end: date
    current_total: Decimal
    previous_total: Decimal
    change: Decimal
    category_changes: list[dict[str, str | int]]
    examples: list[ExpenseSearchResult]
    limitations: str


async def investigate_spending_change(
    client: ExpenseTrackerClient, context: UserContext, arguments: InvestigationArguments
) -> SpendingInvestigation:
    start = date.fromisoformat(arguments.month + "-01")
    today = datetime.now(UTC).date()
    if start > today:
        raise InvalidRequestError("Choose a current or completed month.")
    previous = (start - timedelta(days=1)).replace(day=1)
    days = monthrange(start.year, start.month)[1]
    previous_days = monthrange(previous.year, previous.month)[1]
    if start.year == today.year and start.month == today.month:
        days = previous_days = min(today.day, previous_days)
    end = start + timedelta(days=days - 1)
    previous_end = previous + timedelta(days=previous_days - 1)
    periods = ((start, end), (previous, previous_end))
    rows: list[list[CategorySpending]] = []
    for lower, upper in periods:
        payload = await client.get_json(
            "/dashboard/categories",
            token=context.token,
            correlation_id=context.correlation_id,
            params={"startDate": lower.isoformat(), "endDate": upper.isoformat()},
        )
        categories = parse_upstream_list(payload, CategorySpending, tool="investigate_spending_change")
        if len(categories) > 200 or any(c.category_id is None for c in categories):
            raise InvalidRequestError("The category breakdown cannot be investigated safely.")
        rows.append(categories)
    current = {c.category_id: c for c in rows[0]}
    baseline = {c.category_id: c for c in rows[1]}
    changes: list[dict[str, str | int]] = []
    for category_id in current.keys() | baseline.keys():
        assert category_id is not None
        now = current[category_id].total_amount if category_id in current else Decimal(0)
        before = baseline[category_id].total_amount if category_id in baseline else Decimal(0)
        category = current.get(category_id) or baseline[category_id]
        changes.append(
            {
                "category_id": category_id,
                "category": category.category_name,
                "current": str(now),
                "previous": str(before),
                "change": str(now - before),
            }
        )
    changes.sort(key=lambda c: (-abs(Decimal(str(c["change"]))), int(c["category_id"])))
    examples = []
    for driver in [c for c in changes if Decimal(str(c["change"])) != 0][:2]:
        for lower, upper in periods:
            examples.append(
                await search_expenses(
                    client,
                    context,
                    ExpenseSearchArguments(
                        start_date=lower,
                        end_date=upper,
                        category_id=int(driver["category_id"]),
                        size=3,
                        sort_by=ExpenseSortField.AMOUNT,
                    ),
                )
            )
    totals = [sum((c.total_amount for c in group), Decimal(0)) for group in rows]
    return SpendingInvestigation(
        current_start=start,
        current_end=end,
        previous_start=previous,
        previous_end=previous_end,
        current_total=totals[0],
        previous_total=totals[1],
        change=totals[0] - totals[1],
        category_changes=changes,
        examples=examples,
        limitations="Dates use UTC. Current months compare matching day counts, capped to the shorter month. "
        "Completed months compare full months, which may have different lengths. "
        "Examples are the three largest transactions per period in each of the two most changed categories, "
        "not exhaustive or proof of personal causes. Recurring status is not inferred. "
        "Amounts use the application's currency; no currency conversion is performed.",
    )
