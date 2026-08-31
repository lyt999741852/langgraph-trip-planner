"""LangGraph 旅行规划工作流。"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from typing import Any, AsyncIterator

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from ..config import settings
from ..models.schemas import (
    AuditReport,
    DataSource,
    POIInfo,
    ResearchPlan,
    ResearchTask,
    SupervisorDecision,
    ToolExecutionResult,
    TripPlan,
    TripRequest,
    WeatherInfo,
    WorkflowExecutionSummary,
)
from ..services.amap_service import AmapService, AmapServiceError, get_amap_service
from ..services.llm_service import get_llm
from ..services.persistence_service import PersistenceService, get_persistence_service
from ..services.knowledge_service import KnowledgeService, get_knowledge_service
from ..skills.travel_skills import travel_skill_registry
from ..services.safety_service import safe_rag_documents
from .audit import audit_plan, recalculate_budget
from .parsing import StructuredOutputError, parse_model
from .state import TripGraphState


class PlanningWorkflowError(RuntimeError):
    """工作流无法生成可信计划。"""


RESEARCH_PROMPT = """你是旅行研究员。你只能依据输入中的高德候选数据形成研究摘要，禁止新增景点、酒店、地址或坐标。
请分析候选地点与用户偏好的匹配度、适合的区域组合和天气注意事项。输出简洁的中文研究摘要，不输出 JSON。
"""

SUPERVISOR_PROMPT = """你是旅行研究 Supervisor。请根据用户需求决定检索策略，而不是直接生成行程。
输出 SupervisorDecision JSON：
1. attraction_queries 给出 1-4 个简短检索词，覆盖用户偏好，禁止写具体虚构地点；
2. 住宿、天气通常需要查询，只有需求明确不需要时才能关闭；
3. knowledge 仅表示是否需要授权知识库辅助，不代表知识一定存在；
4. 只输出 JSON，不要 Markdown。
"""

PLANNER_PROMPT = """你是约束驱动的旅行规划专家。请严格依据用户需求、研究摘要和结构化候选数据生成行程。
必须遵守：
1. 只能选择候选数据中存在的景点和酒店，名称、地址、坐标和 poi_id 必须原样复用；
2. 每天安排 1-3 个景点，按地理位置和游览时长合理组合；
3. 每天包含早餐、午餐和晚餐；
4. 日期和 day_index 必须连续；
5. 用户人数、预算上限和行程节奏属于硬约束；
6. 费用字段由程序统一估算，模型不得编造实时价格；
7. 只输出一个符合给定 Schema 的 JSON 对象，不要 Markdown。
"""

AUDITOR_PROMPT = """你是旅行计划审计员。根据用户硬约束和已验证候选数据审查行程。
重点检查节奏、天气适配、用户额外要求和餐饮合理性。不得把缺少实时价格本身判为高危。
只输出 AuditReport Schema 对应的 JSON，不要 Markdown。
"""

REVISION_PROMPT = """你是旅行规划修订专家。根据审计问题修改现有计划。
只能使用给出的高德候选地点；禁止新增地点或修改候选地点的地址、坐标、poi_id。
只输出完整 TripPlan JSON，不要解释。
"""

NODE_PROGRESS = {
    "validate_request": (5, "正在校验旅行需求"),
    "load_memory": (10, "正在加载短期与长期记忆"),
    "supervise_research": (15, "Supervisor 正在制定研究任务"),
    "execute_research_task": (25, "研究 Worker 正在调用工具"),
    "aggregate_research": (35, "正在聚合标准化工具结果"),
    "synthesize_research": (40, "正在汇总旅行研究资料"),
    "create_plan": (60, "正在生成初步行程"),
    "enrich_plan": (75, "正在计算预算和真实路线"),
    "audit_plan": (85, "正在审计行程可行性"),
    "revise_plan": (90, "正在根据审计意见修订"),
    "finalize_plan": (96, "正在整理可审计行程"),
    "persist_plan": (100, "行程与偏好记忆已保存"),
}


class TripPlanningWorkflow:
    """包含并行研究、规划、审计和条件修订的 LangGraph。"""

    def __init__(
        self, amap_service: AmapService | None = None, llm: Any | None = None,
        persistence: PersistenceService | None = None, knowledge: KnowledgeService | None = None,
    ):
        self.amap_service = amap_service or get_amap_service()
        self.llm = llm or get_llm()
        self.persistence = persistence or get_persistence_service()
        self.knowledge = knowledge or get_knowledge_service()
        self.checkpointer = InMemorySaver()
        self.graph = self._build_graph()

    def _instrument(self, node_name: str, handler):
        async def wrapped(state: TripGraphState) -> dict[str, Any]:
            started = time.perf_counter()
            try:
                update = await handler(state)
                event = {"node": node_name, "duration_ms": round((time.perf_counter() - started) * 1000, 2), "success": True}
                task = state.get("research_task")
                if task is not None:
                    event.update({
                        "task_id": task.task_id,
                        "task_kind": task.kind,
                        "tool_name": task.tool_name,
                    })
                results = update.get("tool_results", [])
                if results:
                    event["tool_status"] = results[0].status
                    event["item_count"] = results[0].item_count
                return {**update, "trace_events": [event]}
            except Exception as exc:
                event = {"node": node_name, "duration_ms": round((time.perf_counter() - started) * 1000, 2), "success": False, "error_type": type(exc).__name__}
                try:
                    setattr(exc, "workflow_trace_event", event)
                except Exception:
                    pass
                raise
        return wrapped

    def _build_graph(self):
        builder = StateGraph(TripGraphState)
        builder.add_node("validate_request", self._instrument("validate_request", self._validate_request))
        builder.add_node("load_memory", self._instrument("load_memory", self._load_memory))
        builder.add_node("supervise_research", self._instrument("supervise_research", self._supervise_research))
        builder.add_node("execute_research_task", self._instrument("execute_research_task", self._execute_research_task))
        builder.add_node("aggregate_research", self._instrument("aggregate_research", self._aggregate_research))
        builder.add_node("synthesize_research", self._instrument("synthesize_research", self._synthesize_research))
        builder.add_node("create_plan", self._instrument("create_plan", self._create_plan))
        builder.add_node("enrich_plan", self._instrument("enrich_plan", self._enrich_plan))
        builder.add_node("audit_plan", self._instrument("audit_plan", self._audit_plan))
        builder.add_node("revise_plan", self._instrument("revise_plan", self._revise_plan))
        builder.add_node("finalize_plan", self._instrument("finalize_plan", self._finalize_plan))
        builder.add_node("persist_plan", self._instrument("persist_plan", self._persist_plan))

        builder.add_edge(START, "validate_request")
        builder.add_edge("validate_request", "load_memory")
        builder.add_edge("load_memory", "supervise_research")
        builder.add_conditional_edges(
            "supervise_research",
            self._dispatch_research_tasks,
            ["execute_research_task"],
        )
        builder.add_edge("execute_research_task", "aggregate_research")
        builder.add_edge("aggregate_research", "synthesize_research")
        builder.add_edge("synthesize_research", "create_plan")
        builder.add_edge("create_plan", "enrich_plan")
        builder.add_edge("enrich_plan", "audit_plan")
        builder.add_conditional_edges(
            "audit_plan",
            self._route_after_audit,
            {"finalize": "finalize_plan", "revise": "revise_plan"},
        )
        builder.add_edge("revise_plan", "enrich_plan")
        builder.add_edge("finalize_plan", "persist_plan")
        builder.add_edge("persist_plan", END)
        return builder.compile(checkpointer=self.checkpointer)

    async def _validate_request(self, state: TripGraphState) -> dict[str, Any]:
        request = state["request"]
        # 重新验证，防止图被 API 之外的调用方注入未校验对象。
        validated = TripRequest.model_validate(request)
        return {"request": validated, "revision_count": 0, "status": "running"}

    async def _load_memory(self, state: TripGraphState) -> dict[str, Any]:
        request = state["request"]
        profile, conversation_context = await asyncio.gather(
            self.persistence.get_profile(request.user_id),
            self.persistence.get_conversation_context(request.conversation_id, request.user_id),
        )
        return {
            "user_profile": profile,
            "conversation_context": conversation_context,
            "memory_snapshot": {
                "profile_used": bool(profile),
                "conversation_turns": len(conversation_context),
                "conversation_id": request.conversation_id or "",
            },
            "skill_context": travel_skill_registry.as_context(request),
        }

    @staticmethod
    def _compile_research_plan(
        request: TripRequest,
        decision: SupervisorDecision,
    ) -> ResearchPlan:
        queries = list(dict.fromkeys(
            query.strip() for query in decision.attraction_queries if query.strip()
        ))[:4]
        if not queries:
            queries = request.preferences[:4] or ["旅游景点"]

        tasks = [
            ResearchTask(
                task_id=f"attraction-{index + 1}",
                kind="attraction",
                agent_name="AttractionResearchAgent",
                provider="amap_mcp",
                tool_name="maps_text_search",
                arguments={"keywords": query, "city": request.city},
                required=True,
            )
            for index, query in enumerate(queries)
        ]
        if decision.include_hotels or request.travel_days > 1:
            tasks.append(ResearchTask(
                task_id="hotel-1",
                kind="hotel",
                agent_name="HotelResearchAgent",
                provider="amap_mcp",
                tool_name="maps_text_search",
                arguments={
                    "keywords": f"{request.accommodation} 酒店",
                    "city": request.city,
                },
            ))
        # Weather is a safety input and remains mandatory even if the model
        # attempts to skip it.
        tasks.append(ResearchTask(
            task_id="weather-1",
            kind="weather",
            agent_name="WeatherResearchAgent",
            provider="amap_mcp",
            tool_name="maps_weather",
            arguments={"city": request.city},
        ))
        if decision.include_knowledge and settings.rag_enabled:
            query = " ".join([
                request.city,
                *request.preferences,
                request.free_text_input or "",
            ]).strip()
            tasks.append(ResearchTask(
                task_id="knowledge-1",
                kind="knowledge",
                agent_name="KnowledgeResearchAgent",
                provider="elasticsearch",
                tool_name="authorized_knowledge_search",
                arguments={"query": query, "city": request.city},
            ))
        return ResearchPlan(reasoning=decision.reasoning, tasks=tasks)

    async def _supervise_research(self, state: TripGraphState) -> dict[str, Any]:
        request = state["request"]
        payload = {
            "request": request.model_dump(mode="json"),
            "memory": state.get("memory_snapshot", {}),
            "skills": state.get("skill_context", {}),
            "output_schema": SupervisorDecision.model_json_schema(),
        }
        discovery, response = await asyncio.gather(
            asyncio.to_thread(self.amap_service.available_tool_names),
            self.llm.complete(
                SUPERVISOR_PROMPT,
                json.dumps(payload, ensure_ascii=False),
                json_mode=True,
            ),
            return_exceptions=True,
        )
        warnings: list[str] = []
        if isinstance(discovery, BaseException):
            warnings.append(f"MCP 工具发现降级：{discovery}")
        if isinstance(response, BaseException):
            decision = SupervisorDecision(
                reasoning="Supervisor Agent 不可用，使用确定性研究策略",
                attraction_queries=request.preferences or ["旅游景点"],
            )
            warnings.append(f"Supervisor Agent 降级：{response}")
        else:
            try:
                decision = parse_model(response, SupervisorDecision)
            except StructuredOutputError as exc:
                decision = SupervisorDecision(
                    reasoning="Supervisor 输出校验失败，使用确定性研究策略",
                    attraction_queries=request.preferences or ["旅游景点"],
                )
                warnings.append(f"Supervisor Agent 输出已回退：{exc}")
        plan = self._compile_research_plan(request, decision)
        return {"research_plan": plan, "warnings": warnings}

    @staticmethod
    def _dispatch_research_tasks(state: TripGraphState) -> list[Send]:
        return [
            Send(
                "execute_research_task",
                {"request": state["request"], "research_task": task},
            )
            for task in state["research_plan"].tasks
        ]

    async def _execute_research_task(
        self, state: TripGraphState
    ) -> dict[str, Any]:
        task = state["research_task"]
        arguments = task.arguments
        started = time.perf_counter()
        data: list[dict[str, object]] = []
        error = ""
        try:
            if task.kind in {"attraction", "hotel"}:
                items = await asyncio.to_thread(
                    self.amap_service.search_poi,
                    str(arguments.get("keywords", "")),
                    str(arguments.get("city", "")),
                )
                data = [item.model_dump(mode="json") for item in items]
            elif task.kind == "weather":
                items = await asyncio.to_thread(
                    self.amap_service.get_weather,
                    str(arguments.get("city", "")),
                )
                data = [item.model_dump(mode="json") for item in items]
            else:
                documents = await self.knowledge.search(
                    str(arguments.get("query", "")),
                    city=str(arguments.get("city", "")),
                )
                safe_documents = safe_rag_documents(documents)
                data = [dict(item) for item in safe_documents]
                if len(safe_documents) != len(documents):
                    error = f"过滤了 {len(documents) - len(safe_documents)} 条疑似提示注入内容"
            status = "success" if data else "empty"
        except Exception as exc:
            status = "error"
            error = str(exc)
        result = ToolExecutionResult(
            task_id=task.task_id,
            kind=task.kind,
            agent_name=task.agent_name,
            provider=task.provider,
            tool_name=task.tool_name,
            status=status,
            item_count=len(data),
            duration_ms=round((time.perf_counter() - started) * 1000, 2),
            data=data,
            error=error,
        )
        return {"tool_results": [result]}

    async def _aggregate_research(
        self, state: TripGraphState
    ) -> dict[str, Any]:
        request = state["request"]
        task_by_id = {task.task_id: task for task in state["research_plan"].tasks}
        attraction_by_id: dict[str, POIInfo] = {}
        hotel_by_id: dict[str, POIInfo] = {}
        weather_by_date: dict[str, WeatherInfo] = {}
        documents: list[dict[str, Any]] = []
        sources: list[DataSource] = []
        warnings: list[str] = []

        for raw_result in state.get("tool_results", []):
            result = ToolExecutionResult.model_validate(raw_result)
            task = task_by_id[result.task_id]
            query = str(task.arguments.get("keywords", task.arguments.get("query", request.city)))
            source_kind = {
                "attraction": "poi",
                "hotel": "hotel",
                "weather": "weather",
                "knowledge": "authorized_knowledge",
            }[result.kind]
            sources.append(DataSource(
                provider=result.provider,
                kind=source_kind,
                query=query,
                item_count=result.item_count,
            ))
            if result.status == "error":
                warnings.append(f"{result.agent_name} 调用 {result.tool_name} 失败：{result.error}")
                continue
            if result.status == "empty":
                warnings.append(f"{result.agent_name} 未返回可用数据")
            elif result.error:
                warnings.append(result.error)
            if result.kind == "attraction":
                for item in result.data:
                    poi = POIInfo.model_validate(item)
                    attraction_by_id[poi.id or f"{poi.name}:{poi.address}"] = poi
            elif result.kind == "hotel":
                for item in result.data:
                    poi = POIInfo.model_validate(item)
                    hotel_by_id[poi.id or f"{poi.name}:{poi.address}"] = poi
            elif result.kind == "weather":
                for item in result.data:
                    weather = WeatherInfo.model_validate(item)
                    if request.start_date <= weather.date <= request.end_date:
                        weather_by_date[weather.date] = weather
            else:
                documents.extend(dict(item) for item in result.data)

        if not weather_by_date:
            warnings.append("旅行日期超出天气预报范围或高德未返回天气数据")
        return {
            "attraction_candidates": list(attraction_by_id.values()),
            "hotel_candidates": list(hotel_by_id.values()),
            "weather_info": list(weather_by_date.values()),
            "rag_documents": documents,
            "sources": sources,
            "warnings": warnings,
        }

    async def _synthesize_research(self, state: TripGraphState) -> dict[str, Any]:
        attractions = state.get("attraction_candidates", [])
        if not attractions:
            raise PlanningWorkflowError(
                "没有获得任何已验证景点，已停止生成，避免返回模型编造的行程"
            )
        request = state["request"]
        payload = {
            "request": request.model_dump(),
            "attractions": [item.model_dump() for item in attractions],
            "hotels": [item.model_dump() for item in state.get("hotel_candidates", [])],
            "weather": [item.model_dump() for item in state.get("weather_info", [])],
            "user_profile": state.get("user_profile", {}),
            "conversation_context": state.get("conversation_context", []),
            "skill_context": state.get("skill_context", {}),
            "authorized_knowledge": state.get("rag_documents", []),
        }
        try:
            brief = await self.llm.complete(
                RESEARCH_PROMPT, json.dumps(payload, ensure_ascii=False)
            )
            return {"research_brief": brief}
        except Exception as exc:
            brief = (
                f"已验证 {len(attractions)} 个景点和 "
                f"{len(state.get('hotel_candidates', []))} 个酒店候选，请按地址邻近性规划。"
            )
            return {"research_brief": brief, "warnings": [f"研究 Agent 降级：{exc}"]}

    def _planner_payload(self, state: TripGraphState) -> str:
        payload = {
            "request": state["request"].model_dump(),
            "research_brief": state.get("research_brief", ""),
            "attraction_candidates": [
                item.model_dump() for item in state.get("attraction_candidates", [])
            ],
            "hotel_candidates": [
                item.model_dump() for item in state.get("hotel_candidates", [])
            ],
            "weather": [item.model_dump() for item in state.get("weather_info", [])],
            "user_profile": state.get("user_profile", {}),
            "conversation_context": state.get("conversation_context", []),
            "skill_context": state.get("skill_context", {}),
            "authorized_knowledge": state.get("rag_documents", []),
            "output_schema": TripPlan.model_json_schema(),
        }
        return json.dumps(payload, ensure_ascii=False)

    async def _run_plan_agent(self, prompt: str, system_prompt: str) -> TripPlan:
        last_error: Exception | None = None
        current_prompt = prompt
        for _ in range(2):
            response = await self.llm.complete(
                system_prompt, current_prompt, json_mode=True
            )
            try:
                return parse_model(response, TripPlan)
            except StructuredOutputError as exc:
                last_error = exc
                current_prompt = (
                    f"{prompt}\n\n上一次输出未通过 Schema 校验：{exc}。"
                    "请修复后重新输出完整 JSON。"
                )
        raise PlanningWorkflowError(f"Planner 输出无法解析：{last_error}")

    async def _create_plan(self, state: TripGraphState) -> dict[str, Any]:
        plan = await self._run_plan_agent(self._planner_payload(state), PLANNER_PROMPT)
        plan.weather_info = state.get("weather_info", [])
        return {"draft_plan": plan}

    @staticmethod
    def _route_type(transportation: str) -> str:
        if "自驾" in transportation:
            return "driving"
        if "公交" in transportation or "公共" in transportation or "地铁" in transportation:
            return "transit"
        return "walking"

    async def _enrich_plan(self, state: TripGraphState) -> dict[str, Any]:
        plan = state["draft_plan"].model_copy(deep=True)
        request = state["request"]
        route_type = self._route_type(request.transportation)
        warnings: list[str] = []
        verified_attractions = {
            item.id: item for item in state.get("attraction_candidates", []) if item.id
        }

        # Replace model-generated prices with transparent deterministic estimates.
        meal_estimates = {"breakfast": 20, "lunch": 50, "dinner": 80, "snack": 20}
        hotel_estimates = {"经济型酒店": 300, "舒适型酒店": 500, "豪华酒店": 1000, "民宿": 400}
        nights = max(len(plan.days) - 1, 0)
        for day_position, day in enumerate(plan.days):
            for attraction in day.attractions:
                attraction.ticket_price = 0
            for meal in day.meals:
                meal.estimated_cost = meal_estimates.get(meal.type, 0) * request.traveler_count
            if day.hotel:
                day.hotel.estimated_cost = (
                    hotel_estimates.get(request.accommodation, 0)
                    if day_position < nights else 0
                )

        async def fetch_leg(origin, destination):
            origin_evidence = verified_attractions.get(origin.poi_id or "")
            destination_evidence = verified_attractions.get(destination.poi_id or "")
            if origin_evidence is None or destination_evidence is None:
                warnings.append(f"路线 {origin.name} → {destination.name} 缺少已验证 POI，已跳过")
                return None
            try:
                return await asyncio.to_thread(
                    self.amap_service.plan_route_by_coordinates,
                    origin_evidence.location,
                    destination_evidence.location,
                    request.city,
                    request.city,
                    route_type,
                    origin_evidence.name,
                    destination_evidence.name,
                )
            except (AmapServiceError, Exception) as exc:
                warnings.append(f"路线 {origin.name} → {destination.name} 查询失败：{exc}")
                return None

        for day in plan.days:
            tasks = [
                fetch_leg(day.attractions[index], day.attractions[index + 1])
                for index in range(len(day.attractions) - 1)
            ]
            if tasks:
                legs = await asyncio.gather(*tasks)
                day.route_legs = [leg for leg in legs if leg is not None]

        plan.budget = recalculate_budget(plan)
        route_legs = [leg for day in plan.days for leg in day.route_legs]
        route_sources = [
            DataSource(
                provider=provider,
                kind="route",
                query=f"{request.city}:{route_type}",
                item_count=sum(leg.provider == provider for leg in route_legs),
            )
            for provider in dict.fromkeys(leg.provider for leg in route_legs)
        ]
        return {
            "draft_plan": plan,
            "warnings": warnings,
            "sources": route_sources,
        }

    async def _audit_plan(self, state: TripGraphState) -> dict[str, Any]:
        deterministic = audit_plan(
            state["draft_plan"], state["request"],
            state.get("attraction_candidates", []), state.get("hotel_candidates", [])
        )
        payload = {
            "request": state["request"].model_dump(),
            "plan": state["draft_plan"].model_dump(),
            "verified_attraction_names": [
                item.name for item in state.get("attraction_candidates", [])
            ],
            "output_schema": AuditReport.model_json_schema(),
        }
        warnings: list[str] = []
        try:
            response = await self.llm.complete(
                AUDITOR_PROMPT,
                json.dumps(payload, ensure_ascii=False),
                json_mode=True,
            )
            semantic = parse_model(response, AuditReport)
            existing = {(item.type, item.day_index, item.message) for item in deterministic.issues}
            deterministic.issues.extend(
                item for item in semantic.issues
                if (item.type, item.day_index, item.message) not in existing
            )
        except Exception as exc:
            warnings.append(f"审计 Agent 降级为确定性规则：{exc}")

        penalty = {"high": 25, "medium": 10, "low": 3}
        deterministic.score = max(
            0, 100 - sum(penalty[item.severity] for item in deterministic.issues)
        )
        deterministic.passed = not any(
            item.severity == "high" for item in deterministic.issues
        )
        deterministic.revision_count = state.get("revision_count", 0)
        return {"audit_report": deterministic, "warnings": warnings}

    @staticmethod
    def _route_after_audit(state: TripGraphState) -> str:
        report = state["audit_report"]
        if report.passed or state.get("revision_count", 0) >= 2:
            return "finalize"
        return "revise"

    async def _revise_plan(self, state: TripGraphState) -> dict[str, Any]:
        payload = {
            "request": state["request"].model_dump(),
            "current_plan": state["draft_plan"].model_dump(),
            "audit_report": state["audit_report"].model_dump(),
            "attraction_candidates": [
                item.model_dump() for item in state.get("attraction_candidates", [])
            ],
            "hotel_candidates": [
                item.model_dump() for item in state.get("hotel_candidates", [])
            ],
            "output_schema": TripPlan.model_json_schema(),
        }
        plan = await self._run_plan_agent(
            json.dumps(payload, ensure_ascii=False), REVISION_PROMPT
        )
        plan.weather_info = state.get("weather_info", [])
        return {
            "draft_plan": plan,
            "revision_count": state.get("revision_count", 0) + 1,
        }

    async def _finalize_plan(self, state: TripGraphState) -> dict[str, Any]:
        plan = state["draft_plan"].model_copy(deep=True)
        warnings = list(dict.fromkeys(state.get("warnings", [])))
        report = state["audit_report"]
        if not report.passed:
            warnings.append(
                f"行程经过 {state.get('revision_count', 0)} 次修订后仍有审计问题，请人工确认"
            )
        plan.sources = state.get("sources", [])
        plan.audit_report = report
        plan.warnings = list(dict.fromkeys(warnings))
        memory = state.get("memory_snapshot", {})
        research_plan = state.get("research_plan")
        plan.execution_summary = WorkflowExecutionSummary(
            supervisor_reasoning=(
                research_plan.reasoning
                if research_plan is not None
                else "工作流未记录 Supervisor 计划"
            ),
            parallel_task_count=len(state.get("tool_results", [])),
            memory_profile_used=bool(memory.get("profile_used")),
            memory_turns_used=int(memory.get("conversation_turns", 0)),
            tasks=[
                ToolExecutionResult.model_validate(item).model_copy(
                    update={"data": []}
                )
                for item in state.get("tool_results", [])
            ],
        )
        return {
            "final_plan": plan,
            "status": "completed" if report.passed and not warnings else "degraded",
        }

    @staticmethod
    def _memory_summary(state: TripGraphState, plan: TripPlan) -> str:
        request = state["request"]
        preferences = "、".join(request.preferences) or "未指定"
        latest = (
            f"最近规划：{plan.city} {plan.start_date}至{plan.end_date}，"
            f"{request.traveler_count}人，{request.pace}节奏，偏好{preferences}；"
            f"审计{plan.audit_report.score if plan.audit_report else 0}分；"
            f"建议：{plan.overall_suggestions}"
        )
        previous = next((
            str(item.get("content", "")).removeprefix("历史会话摘要：")
            for item in state.get("conversation_context", [])
            if item.get("memory_type") == "rolling_summary"
        ), "")
        return f"{previous[-600:]} | {latest}".strip(" |")

    async def _persist_plan(self, state: TripGraphState) -> dict[str, Any]:
        metadata = state.get("metadata", {})
        trip_id = str(metadata.get("trip_id", ""))
        plan = state["final_plan"].model_copy(deep=True)
        status = state.get("status", "completed")
        saved = False
        if trip_id:
            saved = await self.persistence.save_trip(
                trip_id=trip_id,
                user_id=state["request"].user_id,
                request=state["request"].model_dump(mode="json"),
                plan=plan.model_dump(mode="json"),
                status=status,
            )
        if saved:
            await self.persistence.save_workflow_trace(
                trip_id, state["request"].user_id, state.get("trace_events", []), state.get("status", "completed")
            )
            await self.persistence.append_conversation_message(
                state["request"].conversation_id,
                state["request"].user_id,
                "assistant",
                f"已生成 {plan.city} 行程：{plan.overall_suggestions}",
                {"trip_id": trip_id, "status": state.get("status", "completed")},
            )
            await self.persistence.update_conversation_summary(
                state["request"].conversation_id,
                state["request"].user_id,
                self._memory_summary(state, plan),
                trip_id,
            )
        warnings: list[str] = []
        if not saved:
            warning = "持久化基础设施不可用，本次行程仅保留在当前会话。"
            warnings.append(warning)
            plan.warnings = list(dict.fromkeys([*plan.warnings, warning]))
            status = "degraded"
        return {
            "final_plan": plan,
            "status": status,
            "warnings": warnings,
            "metadata": {**metadata, "persisted": saved},
        }

    @staticmethod
    def initial_state(request: TripRequest, trip_id: str = "") -> TripGraphState:
        return {
            "request": request,
            "sources": [],
            "warnings": [],
            "errors": [],
            "trace_events": [],
            "revision_count": 0,
            "status": "pending",
            "metadata": {"trip_id": trip_id},
        }

    async def run(self, request: TripRequest, trip_id: str | None = None) -> TripGraphState:
        thread_id = trip_id or str(uuid.uuid4())
        config = {"configurable": {"thread_id": thread_id}}
        return await self.graph.ainvoke(self.initial_state(request, thread_id), config=config)

    async def stream(
        self, request: TripRequest, trip_id: str | None = None
    ) -> AsyncIterator[dict[str, Any]]:
        thread_id = trip_id or str(uuid.uuid4())
        config = {"configurable": {"thread_id": thread_id}}
        yield {"event": "started", "trip_id": thread_id, "progress": 0, "message": "规划任务已创建"}
        async for update in self.graph.astream(
            self.initial_state(request, thread_id), config=config, stream_mode="updates"
        ):
            for node_name, node_update in update.items():
                progress, message = NODE_PROGRESS.get(node_name, (0, node_name))
                event: dict[str, Any] = {
                    "event": "progress",
                    "trip_id": thread_id,
                    "node": node_name,
                    "progress": progress,
                    "message": message,
                }
                if node_name == "execute_research_task" and isinstance(node_update, dict):
                    results = node_update.get("tool_results", [])
                    if results:
                        result = ToolExecutionResult.model_validate(results[0])
                        event.update({
                            "node": f"worker:{result.kind}",
                            "message": f"{result.agent_name} 已完成 {result.tool_name}",
                            "tool": result.tool_name,
                            "tool_status": result.status,
                            "item_count": result.item_count,
                        })
                if isinstance(node_update, dict) and node_update.get("warnings"):
                    event["warnings"] = node_update["warnings"]
                if node_name == "persist_plan":
                    event["event"] = "completed"
                    event["data"] = node_update["final_plan"].model_dump(mode="json")
                    event["status"] = node_update["status"]
                    event["persisted"] = node_update.get("metadata", {}).get("persisted", False)
                yield event
