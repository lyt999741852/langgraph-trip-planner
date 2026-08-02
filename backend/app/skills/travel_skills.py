"""A small policy-driven skill layer used by the planner and auditor."""

from __future__ import annotations

from dataclasses import dataclass

from ..models.schemas import TripRequest


@dataclass(frozen=True)
class SkillResult:
    name: str
    constraints: list[str]
    audit_hints: list[str]


class TravelSkillRegistry:
    """Maps explicit user constraints to reusable planning and audit guidance."""

    def resolve(self, request: TripRequest) -> list[SkillResult]:
        text = " ".join([*request.preferences, request.free_text_input or ""]).lower()
        results: list[SkillResult] = []
        if any(token in text for token in ("无障碍", "轮椅", "老人", "婴儿车")):
            results.append(SkillResult("accessibility", ["优先确认无障碍通行、步行距离和休息点；未知时明确标注待确认。"], ["避免把无障碍设施未经验证地写成事实。"]))
        if any(token in text for token in ("亲子", "儿童", "带娃")):
            results.append(SkillResult("family", ["每天保留弹性时段，单个景点游览不宜过长。"], ["检查行程强度和连续长距离移动。 "]))
        if any(token in text for token in ("过敏", "海鲜", "素食", "忌口")):
            results.append(SkillResult("food_safety", ["餐饮建议仅表达偏好，过敏原与营业信息必须提示到店确认。"], ["不得将餐饮过敏原信息伪装成已核验事实。 "]))
        if any(token in text for token in ("省钱", "预算", "穷游")):
            results.append(SkillResult("budget", ["优先安排低票价或免费候选点；实时价格未知时保持为 0 并提示核验。"], ["检查是否编造实时价格。 "]))
        return results

    def as_context(self, request: TripRequest) -> dict[str, object]:
        skills = self.resolve(request)
        return {
            "enabled_skills": [item.name for item in skills],
            "planning_constraints": [text for item in skills for text in item.constraints],
            "audit_hints": [text for item in skills for text in item.audit_hints],
        }


travel_skill_registry = TravelSkillRegistry()
