"""Read-only budget scenarios; no proposal here can execute a financial write."""

from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_DOWN, Decimal

from pydantic import Field

from app.core.errors import InvalidRequestError
from app.identity.user_context import UserContext
from app.integrations.expense_tracker_client import ExpenseTrackerClient
from app.tools.budgets import BudgetStatusArguments, BudgetStatusResult, get_budget_status
from app.tools.common import Month, ToolArguments, UpstreamModel
from app.tools.dashboard import CategoryBreakdownArguments, get_category_breakdown
from app.tools.goals import GoalProgressArguments, GoalProgressResult, get_goal_progress
from app.tools.recurring import RecurringExpenseArguments, RecurringExpenseResult, get_recurring_expenses


class BudgetPlanArguments(ToolArguments):
    month: Month
    spending_limit: Decimal | None = Field(
        default=None,
        gt=0,
        max_digits=14,
        decimal_places=2,
        description="Explicit user spending limit, excluding savings. Never invent it.",
    )


class Allocation(UpstreamModel):
    category_id: int
    category_name: str
    historical_monthly_average: Decimal
    suggested_amount: Decimal | None


class BudgetPlan(UpstreamModel):
    month: Month
    history_months: list[str]
    spending_limit: Decimal | None
    historical_monthly_average: Decimal
    allocations: list[Allocation]
    unallocated: Decimal | None
    existing_budget: BudgetStatusResult
    recurring: RecurringExpenseResult
    goals: GoalProgressResult
    questions: list[str]
    limitations: str


async def plan_monthly_budget(
    client: ExpenseTrackerClient, context: UserContext, arguments: BudgetPlanArguments
) -> BudgetPlan:
    target = date.fromisoformat(arguments.month + "-01")
    current = datetime.now(UTC).date().replace(day=1)
    if target < current:
        raise InvalidRequestError("Choose the current month or a future month for planning.")
    # Always use completed months; future target dates must not introduce empty future history.
    cursor = current
    months = []
    totals: dict[int, tuple[str, Decimal]] = {}
    for _ in range(3):
        cursor = (cursor - timedelta(days=1)).replace(day=1)
        month = cursor.strftime("%Y-%m")
        months.append(month)
        breakdown = await get_category_breakdown(client, context, CategoryBreakdownArguments(month=month))
        if len(breakdown.categories) > 200:
            raise InvalidRequestError("Too many categories to prepare a bounded plan.")
        for row in breakdown.categories:
            if row.category_id is None or row.total_amount < 0:
                raise InvalidRequestError("The category history is unsuitable for planning.")
            name, amount = totals.get(row.category_id, (row.category_name, Decimal(0)))
            totals[row.category_id] = (name, amount + row.total_amount)
    budget = await get_budget_status(client, context, BudgetStatusArguments(month=arguments.month))
    recurring = await get_recurring_expenses(client, context, RecurringExpenseArguments(active=True))
    goals = await get_goal_progress(client, context, GoalProgressArguments())
    total = sum((amount for _, amount in totals.values()), Decimal(0))
    limit = arguments.spending_limit
    allocations = []
    for category_id, (name, amount) in sorted(totals.items()):
        suggested = None
        if limit is not None and total > 0:
            suggested = (limit * amount / total).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
        allocations.append(
            Allocation(
                category_id=category_id,
                category_name=name,
                historical_monthly_average=(amount / 3).quantize(Decimal("0.01")),
                suggested_amount=suggested,
            )
        )
    allocated = sum((a.suggested_amount or Decimal(0) for a in allocations), Decimal(0))
    questions = ["Which categories or upcoming commitments must be protected before revising this scenario?"]
    if limit is None:
        questions.insert(0, "What spending limit should I use, excluding savings contributions?")
    if total == 0:
        questions.append(
            "No spending was recorded in these three months. What category amounts should I use?"
        )
    return BudgetPlan(
        month=arguments.month,
        history_months=months,
        spending_limit=limit,
        historical_monthly_average=(total / 3).quantize(Decimal("0.01")),
        allocations=allocations,
        unallocated=None if limit is None else limit - allocated,
        existing_budget=budget,
        recurring=recurring,
        goals=goals,
        questions=questions,
        limitations="Unsaved proportional spending scenario; affordability has not been assessed. "
        "Missing months count as zero recorded spending, not evidence of zero actual spending. "
        "Recurring rules and goals are review context only; amounts are not added to history or reserved. "
        "Check frequencies, upcoming commitments and protected categories with the user. "
        "Savings are separate from the spending limit. No income is known. "
        "Truncated goal or recurring lists are incomplete. Dates use UTC; amounts use application currency. "
        "Category allocations are not persisted and nothing has been saved.",
    )
