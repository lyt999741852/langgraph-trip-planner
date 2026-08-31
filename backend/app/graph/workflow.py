"""LangGraph 旅行规划工作流。"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from typing import Any, AsyncIterator

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph

from ..models.schemas import (
    AuditReport,
    DataSource,
    POIInfo,
    TripPlan,
    TripRequest,
    WeatherInfo,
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
    "load_memory": (12, "正在加载偏好记忆"),
    "search_attractions": (20, "正在搜索景点候选"),
    "search_hotels": (20, "正在搜索酒店候选"),
    "query_weather": (20, "正在查询天气"),
    "retrieve_knowledge": (20, "正在检索授权旅行知识"),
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
        builder.add_node("search_attractions", self._instrument("search_attractions", self._search_attractions))
        builder.add_node("search_hotels", self._instrument("search_hotels", self._search_hotels))
        builder.add_node("query_weather", self._instrument("query_weather", self._query_weather))
        builder.add_node("retrieve_knowledge", self._instrument("retrieve_knowledge", self._retrieve_knowledge))
        builder.add_node("synthesize_research", self._instrument("synthesize_research", self._synthesize_research))
        builder.add_node("create_plan", self._instrument("create_plan", self._create_plan))
        builder.add_node("enrich_plan", self._instrument("enrich_plan", self._enrich_plan))
        builder.add_node("audit_plan", self._instrument("audit_plan", self._audit_plan))
        builder.add_node("revise_plan", self._instrument("revise_plan", self._revise_plan))
        builder.add_node("finalize_plan", self._instrument("finalize_plan", self._finalize_plan))
        builder.add_node("persist_plan", self._instrument("persist_plan", self._persist_plan))

        builder.add_edge(START, "validate_request")
        builder.add_edge("validate_request", "load_memory")
        # 三个外部数据节点在同一个 superstep 中并行执行。
        builder.add_edge("load_memory", "search_attractions")
        builder.add_edge("load_memory", "search_hotels")
        builder.add_edge("load_memory", "query_weather")
        builder.add_edge("load_memory", "retrieve_knowledge")
        builder.add_edge(
            ["search_attractions", "search_hotels", "query_weather", "retrieve_knowledge"],
            "synthesize_research",
        )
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
            "skill_context": travel_skill_registry.as_context(request),
        }

    async def _retrieve_knowledge(self, state: TripGraphState) -> dict[str, Any]:
        request = state["request"]
        query = " ".join([request.city, *request.preferences, request.free_text_input or ""]).strip()
        documents = await self.knowledge.search(query, city=request.city)
        safe_documents = safe_rag_documents(documents)
        result: dict[str, Any] = {"rag_documents": safe_documents}
        if len(safe_documents) != len(documents):
            result["warnings"] = ["已过滤疑似提示注入的知识库内容"]
        if safe_documents:
            result["sources"] = [DataSource(
                provider="elasticsearch", kind="authorized_knowledge", query=query,
                item_count=len(safe_documents),
            )]
        return result
    async def _search_attractions(self, state: TripGraphState) -> dict[str, Any]:
        request = state["request"]
        keywords = request.preferences or ["旅游景点"]

        async def search(keyword: str) -> list[POIInfo]:
            return await asyncio.to_thread(self.amap_service.search_poi, keyword, request.city)

        try:
            groups = await asyncio.gather(*(search(keyword) for keyword in keywords))
            unique: dict[str, POIInfo] = {}
            for item in (poi for group in groups for poi in group):
                unique[item.id or f"{item.name}:{item.address}"] = item
            candidates = list(unique.values())
            warnings = [] if candidates else ["高德地图没有返回景点候选，无法保证景点真实性"]
            return {
                "attraction_candidates": candidates,
                "sources": [DataSource(
                    provider="amap_mcp", kind="poi",
                    query=f"{request.city}:{','.join(keywords)}", item_count=len(candidates),
                )],
                "warnings": warnings,
            }
        except Exception as exc:
            return {
                "attraction_candidates": [],
                "sources": [DataSource(provider="amap_mcp", kind="poi", query=request.city)],
                "warnings": [f"景点查询失败：{exc}"],
            }

    async def _search_hotels(self, state: TripGraphState) -> dict[str, Any]:
        request = state["request"]
        keyword = f"{request.accommodation} 酒店"
        try:
            candidates = await asyncio.to_thread(
                self.amap_service.search_poi, keyword, request.city
            )
            return {
                "hotel_candidates": candidates,
                "sources": [DataSource(
                    provider="amap_mcp", kind="hotel",
                    query=f"{request.city}:{keyword}", item_count=len(candidates),
                )],
                "warnings": [] if candidates else ["高德地图没有返回酒店候选"],
            }
        except Exception as exc:
            return {
                "hotel_candidates": [],
                "sources": [DataSource(provider="amap_mcp", kind="hotel", query=request.city)],
                "warnings": [f"酒店查询失败：{exc}"],
            }

    async def _query_weather(self, state: TripGraphState) -> dict[str, Any]:
        request = state["request"]
        try:
            weather = await asyncio.to_thread(self.amap_service.get_weather, request.city)
            start, end = request.start_date, request.end_date
            relevant = [item for item in weather if start <= item.date <= end]
            warnings = []
            if not relevant:
                warnings.append("旅行日期超出天气预报范围或高德未返回天气数据")
            return {
                "weather_info": relevant,
                "sources": [DataSource(
                    provider="amap_mcp", kind="weather",
                    query=f"{request.city}:{start}~{end}", item_count=len(relevant),
                )],
                "warnings": warnings,
            }
        except Exception as exc:
            return {
                "weather_info": [],
                "sources": [DataSource(provider="amap_mcp", kind="weather", query=request.city)],
                "warnings": [f"天气查询失败：{exc}"],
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
                    self.amap_service.plan_route,
                    origin_evidence.address or origin_evidence.name,
                    destination_evidence.address or destination_evidence.name,
                    request.city,
                    request.city,
                    route_type,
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
        return {"draft_plan": plan, "warnings": warnings}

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
        return {
            "final_plan": plan,
            "status": "completed" if report.passed and not warnings else "degraded",
        }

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
                if isinstance(node_update, dict) and node_update.get("warnings"):
                    event["warnings"] = node_update["warnings"]
                if node_name == "persist_plan":
                    event["event"] = "completed"
                    event["data"] = node_update["final_plan"].model_dump(mode="json")
                    event["status"] = node_update["status"]
                    event["persisted"] = node_update.get("metadata", {}).get("persisted", False)
                yield event
