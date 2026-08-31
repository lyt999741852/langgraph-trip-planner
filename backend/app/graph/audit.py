"""确定性行程审计与预算计算。"""

from __future__ import annotations

from ..models.schemas import AuditIssue, AuditReport, Budget, Location, POIInfo, TripPlan, TripRequest


def recalculate_budget(plan: TripPlan) -> Budget:
    attractions = sum(item.ticket_price for day in plan.days for item in day.attractions)
    hotels = sum(day.hotel.estimated_cost for day in plan.days if day.hotel)
    meals = sum(meal.estimated_cost for day in plan.days for meal in day.meals)
    # Route APIs do not currently provide a verified fare. Never retain a
    # model-generated transportation total as if it were an external fact.
    transportation = 0
    return Budget(
        total_attractions=attractions,
        total_hotels=hotels,
        total_meals=meals,
        total_transportation=transportation,
        total=attractions + hotels + meals + transportation,
        price_basis="estimated",
        notes=["餐饮与住宿为规则估算；门票和交通实时价格未知时按 0 计入。"],
    )


def _same_location(left: Location | None, right: Location | None) -> bool:
    if left is None or right is None:
        return left is right
    return (
        abs(left.longitude - right.longitude) <= 0.00001
        and abs(left.latitude - right.latitude) <= 0.00001
    )


def audit_plan(
    plan: TripPlan,
    request: TripRequest,
    attraction_candidates: list[POIInfo],
    hotel_candidates: list[POIInfo] | None = None,
) -> AuditReport:
    issues: list[AuditIssue] = []
    attraction_by_id = {item.id: item for item in attraction_candidates if item.id}
    hotel_by_id = {item.id: item for item in (hotel_candidates or []) if item.id}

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
        pace_limits = {"relaxed": 2, "balanced": 3, "intensive": 4}
        if len(day.attractions) > pace_limits[request.pace]:
            issues.append(AuditIssue(
                type="overloaded_day", severity="medium", day_index=day.day_index,
                message=f"当天景点数量超过 {request.pace} 节奏上限",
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
            candidate = attraction_by_id.get(attraction.poi_id or "")
            if candidate is None:
                issues.append(AuditIssue(
                    type="unverified_attraction", severity="high", day_index=day.day_index,
                    message=f"景点“{attraction.name}”缺少有效的高德 POI 证据",
                    suggestion="替换为候选池中的 poi_id",
                ))
                continue
            if (
                attraction.name != candidate.name
                or attraction.address != candidate.address
                or not _same_location(attraction.location, candidate.location)
            ):
                issues.append(AuditIssue(
                    type="attraction_fact_mismatch", severity="high", day_index=day.day_index,
                    message=f"景点“{attraction.name}”的名称、地址或坐标与 POI 证据不一致",
                    suggestion="按 poi_id 原样复用候选事实字段",
                ))

        if day.hotel:
            candidate = hotel_by_id.get(day.hotel.poi_id)
            if candidate is None:
                issues.append(AuditIssue(
                    type="unverified_hotel", severity="high", day_index=day.day_index,
                    message=f"酒店“{day.hotel.name}”缺少有效的高德 POI 证据",
                    suggestion="使用酒店候选池中的 poi_id",
                ))
            elif (
                day.hotel.name != candidate.name
                or day.hotel.address != candidate.address
                or not _same_location(day.hotel.location, candidate.location)
            ):
                issues.append(AuditIssue(
                    type="hotel_fact_mismatch", severity="high", day_index=day.day_index,
                    message=f"酒店“{day.hotel.name}”的名称、地址或坐标与 POI 证据不一致",
                    suggestion="按 poi_id 原样复用酒店候选事实字段",
                ))

    expected_budget = recalculate_budget(plan)
    if plan.budget and plan.budget.total != expected_budget.total:
        issues.append(AuditIssue(
            type="budget_mismatch", severity="medium",
            message="模型预算合计与程序计算结果不一致",
            suggestion="使用程序重新计算的预算",
        ))
    if request.budget_total is not None and expected_budget.total > request.budget_total:
        issues.append(AuditIssue(
            type="budget_exceeded", severity="high",
            message=f"规则估算费用 {expected_budget.total} 元超过预算上限 {request.budget_total} 元",
            suggestion="降低住宿或餐饮档次，并减少付费项目",
        ))

    severity_penalty = {"high": 25, "medium": 10, "low": 3}
    score = max(0, 100 - sum(severity_penalty[item.severity] for item in issues))
    passed = not any(item.severity == "high" for item in issues)
    return AuditReport(passed=passed, score=score, issues=issues)
