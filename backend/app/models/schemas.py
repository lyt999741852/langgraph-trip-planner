"""API 与工作流共享的数据模型。"""

from datetime import datetime, timedelta
from typing import Literal, Optional, Union

from pydantic import BaseModel, Field, field_validator, model_validator


class TripRequest(BaseModel):
    """旅行规划请求。"""

    city: str = Field(..., description="目的地城市", examples=["北京"])
    start_date: str = Field(..., description="开始日期 YYYY-MM-DD", examples=["2026-06-01"])
    end_date: str = Field(..., description="结束日期 YYYY-MM-DD", examples=["2026-06-03"])
    travel_days: int = Field(..., description="旅行天数", ge=1, le=30, examples=[3])
    transportation: str = Field(..., description="交通方式", examples=["公共交通"])
    accommodation: str = Field(..., description="住宿偏好", examples=["经济型酒店"])
    preferences: list[str] = Field(default_factory=list, description="旅行偏好标签")
    free_text_input: Optional[str] = Field(default="", description="额外要求")
    traveler_count: int = Field(default=1, ge=1, le=20, description="出行人数")
    budget_total: Optional[int] = Field(default=None, ge=0, le=1_000_000, description="总预算上限（元）")
    pace: Literal["relaxed", "balanced", "intensive"] = Field(
        default="balanced", description="行程节奏：宽松、均衡或紧凑"
    )
    user_id: Optional[str] = Field(
        default=None, min_length=1, max_length=128,
        description="前端匿名设备标识；用于持久偏好，不包含手机号或身份信息",
    )
    conversation_id: Optional[str] = Field(
        default=None, min_length=1, max_length=128,
        description="可恢复的匿名多轮会话标识",
    )

    @field_validator("city", "transportation", "accommodation")
    @classmethod
    def strip_required_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("字段不能为空")
        return value

    @field_validator("preferences")
    @classmethod
    def normalize_preferences(cls, values: list[str]) -> list[str]:
        return list(dict.fromkeys(value.strip() for value in values if value.strip()))

    @model_validator(mode="after")
    def validate_dates_and_days(self):
        try:
            start = datetime.strptime(self.start_date, "%Y-%m-%d").date()
            end = datetime.strptime(self.end_date, "%Y-%m-%d").date()
        except ValueError as exc:
            raise ValueError("日期必须使用 YYYY-MM-DD 格式") from exc
        if end < start:
            raise ValueError("结束日期不能早于开始日期")
        expected_days = (end - start).days + 1
        if self.travel_days != expected_days:
            raise ValueError(f"旅行天数应为 {expected_days}，当前为 {self.travel_days}")
        return self


class POISearchRequest(BaseModel):
    keywords: str
    city: str
    citylimit: bool = True


class RouteRequest(BaseModel):
    origin_address: str
    destination_address: str
    origin_city: Optional[str] = None
    destination_city: Optional[str] = None
    route_type: Literal["walking", "driving", "transit"] = "walking"


class Location(BaseModel):
    longitude: float = Field(..., ge=-180, le=180)
    latitude: float = Field(..., ge=-90, le=90)


class DataSource(BaseModel):
    """计划中一组外部事实的来源。"""

    provider: str
    kind: str
    query: str = ""
    retrieved_at: str = Field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    item_count: int = Field(default=0, ge=0)


class AuditIssue(BaseModel):
    type: str
    severity: Literal["low", "medium", "high"] = "medium"
    message: str
    day_index: Optional[int] = None
    suggestion: str = ""


class AuditReport(BaseModel):
    passed: bool
    score: int = Field(default=100, ge=0, le=100)
    issues: list[AuditIssue] = Field(default_factory=list)
    revision_count: int = 0


class SupervisorDecision(BaseModel):
    """Supervisor Agent 对研究任务范围的结构化决策。"""

    reasoning: str = Field(default="", max_length=500)
    attraction_queries: list[str] = Field(default_factory=list, max_length=4)
    include_hotels: bool = True
    include_weather: bool = True
    include_knowledge: bool = True


class ResearchTask(BaseModel):
    """经策略层校验后可交给 worker 执行的任务。"""

    task_id: str = Field(..., min_length=1, max_length=80)
    kind: Literal["attraction", "hotel", "weather", "knowledge"]
    agent_name: str
    provider: Literal["amap_mcp", "elasticsearch"]
    tool_name: str
    arguments: dict[str, object] = Field(default_factory=dict)
    required: bool = False


class ResearchPlan(BaseModel):
    strategy: Literal["supervisor_map_reduce"] = "supervisor_map_reduce"
    reasoning: str = ""
    tasks: list[ResearchTask] = Field(default_factory=list, min_length=1, max_length=8)


class ToolExecutionResult(BaseModel):
    """所有 MCP、检索 worker 共享的标准结果信封。"""

    task_id: str
    kind: Literal["attraction", "hotel", "weather", "knowledge"]
    agent_name: str
    provider: Literal["amap_mcp", "elasticsearch"]
    tool_name: str
    status: Literal["success", "empty", "error"]
    item_count: int = Field(default=0, ge=0)
    duration_ms: float = Field(default=0, ge=0)
    data: list[dict[str, object]] = Field(default_factory=list)
    error: str = ""


class WorkflowExecutionSummary(BaseModel):
    strategy: str = "supervisor_map_reduce"
    supervisor_reasoning: str = ""
    parallel_task_count: int = Field(default=0, ge=0)
    memory_profile_used: bool = False
    memory_turns_used: int = Field(default=0, ge=0)
    tasks: list[ToolExecutionResult] = Field(default_factory=list)


class RouteInfo(BaseModel):
    distance: float = Field(..., ge=0, description="距离（米）")
    duration: int = Field(..., ge=0, description="时间（秒）")
    route_type: str
    description: str
    origin_name: str = ""
    destination_name: str = ""
    provider: Literal["amap_mcp", "amap_web_api"] = "amap_mcp"
    fallback_used: bool = False


class Attraction(BaseModel):
    name: str
    address: str
    location: Location
    visit_duration: int = Field(..., ge=15, le=1440)
    description: str
    category: Optional[str] = "景点"
    rating: Optional[float] = Field(default=None, ge=0, le=5)
    photos: list[str] = Field(default_factory=list)
    poi_id: Optional[str] = ""
    image_url: Optional[str] = None
    ticket_price: int = Field(default=0, ge=0)


class Meal(BaseModel):
    type: Literal["breakfast", "lunch", "dinner", "snack"]
    name: str
    address: Optional[str] = None
    location: Optional[Location] = None
    description: Optional[str] = None
    estimated_cost: int = Field(default=0, ge=0)


class Hotel(BaseModel):
    name: str
    address: str = ""
    location: Optional[Location] = None
    price_range: str = ""
    rating: str = ""
    distance: str = ""
    type: str = ""
    estimated_cost: int = Field(default=0, ge=0)
    poi_id: str = ""


class DayPlan(BaseModel):
    date: str
    day_index: int = Field(..., ge=0)
    description: str
    transportation: str
    accommodation: str
    hotel: Optional[Hotel] = None
    attractions: list[Attraction] = Field(default_factory=list)
    meals: list[Meal] = Field(default_factory=list)
    route_legs: list[RouteInfo] = Field(default_factory=list)


class WeatherInfo(BaseModel):
    date: str
    day_weather: str = ""
    night_weather: str = ""
    day_temp: Union[int, str] = 0
    night_temp: Union[int, str] = 0
    wind_direction: str = ""
    wind_power: str = ""

    @field_validator("day_temp", "night_temp", mode="before")
    @classmethod
    def parse_temperature(cls, value):
        if isinstance(value, str):
            cleaned = value.replace("°C", "").replace("℃", "").replace("°", "").strip()
            try:
                return int(float(cleaned))
            except ValueError:
                return 0
        return value


class Budget(BaseModel):
    total_attractions: int = Field(default=0, ge=0)
    total_hotels: int = Field(default=0, ge=0)
    total_meals: int = Field(default=0, ge=0)
    total_transportation: int = Field(default=0, ge=0)
    total: int = Field(default=0, ge=0)
    price_basis: Literal["verified", "estimated", "partial", "unknown"] = "estimated"
    notes: list[str] = Field(default_factory=list)


class TripPlan(BaseModel):
    city: str
    start_date: str
    end_date: str
    days: list[DayPlan]
    weather_info: list[WeatherInfo] = Field(default_factory=list)
    overall_suggestions: str
    budget: Optional[Budget] = None
    sources: list[DataSource] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    audit_report: Optional[AuditReport] = None
    execution_summary: Optional[WorkflowExecutionSummary] = None

    @model_validator(mode="after")
    def validate_calendar(self):
        try:
            start = datetime.strptime(self.start_date, "%Y-%m-%d")
            end = datetime.strptime(self.end_date, "%Y-%m-%d")
        except ValueError as exc:
            raise ValueError("行程日期必须使用 YYYY-MM-DD 格式") from exc
        expected_days = (end.date() - start.date()).days + 1
        if expected_days != len(self.days):
            raise ValueError(f"行程应包含 {expected_days} 天，实际包含 {len(self.days)} 天")
        for index, day in enumerate(self.days):
            expected_date = (start + timedelta(days=index)).strftime("%Y-%m-%d")
            if day.day_index != index or day.date != expected_date:
                raise ValueError(f"第 {index + 1} 天的日期或 day_index 不连续")
        return self


class TripPlanResponse(BaseModel):
    success: bool
    message: str = ""
    data: Optional[TripPlan] = None
    trip_id: Optional[str] = None
    status: Literal["completed", "degraded", "failed"] = "completed"
    warnings: list[str] = Field(default_factory=list)


class TripVersionCreateRequest(BaseModel):
    """用户编辑后的可追溯行程版本。"""

    plan: TripPlan
    note: str = Field(default="", max_length=500)


class WorkflowRunResumeRequest(BaseModel):
    """Anonymous owner marker required to replay a saved planning request."""

    user_id: Optional[str] = Field(default=None, min_length=1, max_length=128)


class TravelKnowledgeDocument(BaseModel):
    """仅接受拥有授权或自行撰写的旅行知识，避免未经授权的网站爬取。"""

    id: Optional[str] = Field(default=None, max_length=128)
    title: str = Field(..., min_length=1, max_length=200)
    content: str = Field(..., min_length=20, max_length=20_000)
    city: str = Field(default="", max_length=80)
    source_name: str = Field(default="user_upload", max_length=100)
    source_url: str = Field(default="", max_length=500)
    license_note: str = Field(default="", max_length=500)
    tags: list[str] = Field(default_factory=list, max_length=20)

class POIInfo(BaseModel):
    id: str
    name: str
    type: str = ""
    address: str = ""
    location: Location
    tel: Optional[str] = None
    rating: Optional[float] = None
    photos: list[str] = Field(default_factory=list)


class POISearchResponse(BaseModel):
    success: bool
    message: str = ""
    data: list[POIInfo] = Field(default_factory=list)


class RouteResponse(BaseModel):
    success: bool
    message: str = ""
    data: Optional[RouteInfo] = None


class WeatherResponse(BaseModel):
    success: bool
    message: str = ""
    data: list[WeatherInfo] = Field(default_factory=list)


class ErrorResponse(BaseModel):
    success: bool = False
    message: str
    error_code: Optional[str] = None
    warnings: list[str] = Field(default_factory=list)


class ConversationCreateRequest(BaseModel):
    user_id: str = Field(..., min_length=1, max_length=128)
    title: str = Field(default="旅行规划会话", max_length=120)


class ConversationMessageCreateRequest(BaseModel):
    user_id: str = Field(..., min_length=1, max_length=128)
    role: Literal["user", "assistant", "system"]
    content: str = Field(..., min_length=1, max_length=4000)
    metadata: dict[str, object] = Field(default_factory=dict)


class FeedbackCreateRequest(BaseModel):
    user_id: str = Field(..., min_length=1, max_length=128)
    trip_id: Optional[str] = Field(default=None, max_length=128)
    rating: int = Field(..., ge=1, le=5)
    comment: str = Field(default="", max_length=1000)
    liked_preferences: list[str] = Field(default_factory=list, max_length=20)
    disliked_preferences: list[str] = Field(default_factory=list, max_length=20)
