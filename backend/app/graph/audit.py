"""确定性行程审计与预算计算。"""

from __future__ import annotations

from ..models.schemas import AuditIssue, AuditReport, Budget, POIInfo, TripPlan, TripRequest


def recalculate_budget(plan: TripPlan) -> Budget:
    attractions = sum(item.ticket_price for day in plan.days for item in day.attractions)
    hotels = sum(day.hotel.estimated_cost for day in plan.days if day.hotel)
    meals = sum(meal.estimated_cost for day in plan.days for meal in day.meals)
    transportation = plan.budget.total_transportation if plan.budget else 0
    return Budget(
        total_attractions=attractions,
        total_hotels=hotels,
        total_meals=meals,
        total_transportation=transportation,
        total=attractions + hotels + meals + transportation,
    )


def audit_plan(
    plan: TripPlan,
    request: TripRequest,
    attraction_candidates: list[POIInfo],
) -> AuditReport:
    issues: list[AuditIssue] = []
    candidate_names = {item.name for item in attraction_candidates}

    if plan.city.strip() != request.city.strip():
        issues.append(AuditIssue(
            type="city_mismatch", severity="high",
            message=f"计划城市 {plan.city} 与请求城市 {request.city} 不一致",
            suggestion="只使用请求城市内的候选地点",
        ))

    if plan.start_date != request.start_date or plan.end_date != request.end_date:
        issues.append(AuditIssue(
            type="date_mismatch", severity="high",
            message="计划日期与请求日期不一致",
            suggestion="按请求起止日期重新生成每日行程",
        ))

    for day in plan.days:
        if not day.attractions:
            issues.append(AuditIssue(
                type="empty_day", severity="high", day_index=day.day_index,
                message="当天没有景点", suggestion="从候选池安排至少一个真实景点",
            ))
        if len(day.attractions) > 4:
            issues.append(AuditIssue(
                type="overloaded_day", severity="medium", day_index=day.day_index,
                message="当天景点超过 4 个，行程可能过于紧凑",
                suggestion="减少景点或移动到其他日期",
            ))
        meal_types = {meal.type for meal in day.meals}
        missing_meals = {"breakfast", "lunch", "dinner"} - meal_types
        if missing_meals:
            issues.append(AuditIssue(
                type="missing_meals", severity="medium", day_index=day.day_index,
                message=f"缺少餐饮安排：{', '.join(sorted(missing_meals))}",
                suggestion="补充合理用餐安排",
            ))
        for attraction in day.attractions:
            if candidate_names and attraction.name not in candidate_names:
                issues.append(AuditIssue(
                    type="unverified_attraction", severity="high", day_index=day.day_index,
                    message=f"景点“{attraction.name}”不在高德候选证据中",
                    suggestion="替换为候选池中的景点并复用其地址和坐标",
                ))

    expected_budget = recalculate_budget(plan)
    if plan.budget and plan.budget.total != expected_budget.total:
        issues.append(AuditIssue(
            type="budget_mismatch", severity="medium",
            message="模型预算合计与程序计算结果不一致",
            suggestion="使用程序重新计算的预算",
        ))

    severity_penalty = {"high": 25, "medium": 10, "low": 3}
    score = max(0, 100 - sum(severity_penalty[item.severity] for item in issues))
    passed = not any(item.severity == "high" for item in issues)
    return AuditReport(passed=passed, score=score, issues=issues)
