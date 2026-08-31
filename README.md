# LangGraph 智能旅行规划助手

一个基于 LangGraph、高德地图 MCP、FastAPI 和 Vue 3 的可审计旅行规划系统。

系统采用真实 LangGraph 编排、并行研究、规划审计闭环和 SSE 节点进度，并使用 MongoDB 保存偏好与行程版本、Redis 管理任务状态、Elasticsearch 检索授权旅行知识。系统不会在上游失败时伪造景点；缺少可信 POI 时会明确停止生成。

## 核心架构

```mermaid
flowchart TD
    START --> validate_request
    validate_request --> load_memory
    load_memory --> supervise_research
    supervise_research -->|LangGraph Send| attraction_worker
    supervise_research -->|LangGraph Send| hotel_worker
    supervise_research -->|LangGraph Send| weather_worker
    supervise_research -->|按配置启用| knowledge_worker
    attraction_worker --> aggregate_research
    hotel_worker --> aggregate_research
    weather_worker --> aggregate_research
    knowledge_worker --> aggregate_research
    aggregate_research --> synthesize_research
    synthesize_research --> create_plan
    create_plan --> enrich_plan
    enrich_plan --> audit_plan
    audit_plan -->|通过或达到修订上限| finalize_plan
    audit_plan -->|存在高危问题| revise_plan
    revise_plan --> enrich_plan
    finalize_plan --> persist_plan
    persist_plan --> END
```

角色划分：

- Supervisor Agent：分析需求并输出结构化研究决策，由策略层编译为安全任务计划；
- Attraction / Hotel / Weather / Knowledge Worker：并行执行单一职责的工具任务；
- Research Agent：仅依据高德候选数据形成研究摘要；
- Planner Agent：生成满足日期、偏好和候选证据约束的结构化计划；
- Auditor Agent：与确定性规则共同检查节奏、天气适配、餐饮和用户要求；
- Aggregator / Tool Nodes：聚合标准 ToolResult，并完成路线、预算等确定性计算。

## 已实现能力

- 真实 `StateGraph`、Supervisor 动态任务规划、`Send` 并行 map-reduce 和条件修订循环；
- LangGraph `InMemorySaver` 提供进程内线程级 Checkpoint；MongoDB 持久化用户偏好、行程、版本和可审计运行台账；
- 景点、酒店、天气与授权知识检索按任务计划动态 fan-out/fan-in；
- 基于官方 MCP Python SDK 的有界长连接池、工具发现、结构化调用和兼容性解析；
- 统一 ToolResult 记录 Agent、Provider、工具名、状态、耗时、条目数与错误信息；
- POI、天气、地理编码、路线查询适配器；
- 日期跨度、经纬度、行程连续性和数据类型校验；
- 预算由后端重新计算，不信任 LLM 合计；
- 景点必须来自高德候选池，阻止 Planner 新增未验证地点；
- 确定性审计 + Auditor Agent，最多自动修订两次；
- 数据来源、查询时间、条目数量和降级警告；
- SSE 返回 LangGraph 真实节点进度；
- MongoDB 记录运行节点、进度和失败原因；服务重启后可按原始校验请求安全重放失败任务；
- Redis 保存 SSE 规划任务状态（24 小时 TTL），前端匿名 ID 关联偏好记忆；
- Elasticsearch 提供仅限授权内容的文档写入、检索与来源治理能力；
- Skill Registry 将无障碍、亲子、过敏/忌口与预算偏好转换为规划约束和审计提示；
- 前端展示多智能体执行链路、降级警告和数据来源，并能将编辑后的行程写为可追溯版本；
- 原同步响应接口继续兼容。

## 项目结构

```text
backend/app/
├── agents/trip_planner_agent.py   # 工作流兼容门面
├── graph/
│   ├── state.py                    # TripGraphState
│   ├── workflow.py                 # LangGraph 构建与节点
│   ├── audit.py                    # 确定性审计、预算重算
│   └── parsing.py                  # LLM JSON 解析
├── services/amap_service.py        # 高德 MCP 结构化适配
├── services/mcp_client.py          # 官方 MCP SDK stdio 客户端
├── services/llm_service.py         # OpenAI 兼容异步模型客户端
├── services/persistence_service.py # MongoDB 与 Redis 持久化
├── services/knowledge_service.py   # Elasticsearch 授权知识检索
├── models/schemas.py               # API 与工作流模型
└── api/routes/trip.py              # 普通接口与 SSE 接口
```

## 环境配置

复制 `backend/.env.example` 为 `backend/.env`，至少配置：

```dotenv
LLM_MODEL_ID=deepseek-chat
LLM_API_KEY=...
LLM_BASE_URL=https://api.deepseek.com
AMAP_API_KEY=...
```

`AMAP_API_KEY` 必须是已开通相应能力的高德 Web 服务 API Key。仅 Key 校验成功并不代表 POI、天气等接口已授权；可通过 `/api/map/poi` 和 `/api/map/weather` 验证是否返回真实数据。

前端复制 `frontend/.env.example` 为 `frontend/.env`：

```dotenv
VITE_API_BASE_URL=http://localhost:8000
VITE_AMAP_WEB_JS_KEY=...
VITE_AMAP_SECURITY_JS_CODE=...
```

## 本地基础设施

```bash
docker compose -f docker-compose.infrastructure.yml up -d
```

- MongoDB：`localhost:27017`，用户偏好、行程、版本历史；
- Redis：`localhost:6379`，SSE 任务状态，默认 24 小时过期；
- Elasticsearch：`localhost:9200`，只接收已获授权或用户自行导入的攻略内容。

基础设施不可用时，计划生成仍可运行，但 API 会明确标记记忆、版本或检索功能未启用。

## 启动

后端：

```bash
cd backend
python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python run.py
```

前端：

```bash
cd frontend
npm install
npm run dev
```

## API

- `POST /api/trip/plan`：等待工作流完成后返回计划；
- `POST /api/trip/plan/stream`：SSE 流式返回节点进度和最终计划；
- `GET /api/trip/health`：返回图节点和 MCP 工具清单；
- `GET /api/trip/{trip_id}`、`GET/POST /api/trip/{trip_id}/versions`：读取行程及版本历史、保存编辑版本；
- `GET /api/trip/{trip_id}/run`、`POST /api/trip/{trip_id}/resume`：读取运行台账、在失败后安全重放原始请求；
- `GET /api/trip/tasks/{trip_id}`：读取 Redis 中的规划任务状态；
- `POST /api/knowledge/documents`、`GET /api/knowledge/search`：写入与检索授权旅行知识；
- `GET /api/map/poi`：结构化 POI 查询；
- `GET /api/map/weather`：结构化天气查询；
- `POST /api/map/route`：结构化路线规划；
- `GET /docs`：OpenAPI 文档。

## 测试与构建

```bash
cd backend
pip install -r requirements-dev.txt
python -m pytest -q
python -m evals.runner

cd ../frontend
npm run build
```

测试覆盖请求约束、MCP 连接池、POI/天气/路线模型、Supervisor 动态并行、ToolResult 降级、记忆闭环、预算重算、审计修订和 SSE 事件。`python -m evals.runner` 使用离线确定性适配器评测并行证据、审计修订和工具降级三条关键工作流契约，不消耗 LLM 或地图额度。

## 数据质量策略

- 没有已验证景点时直接失败，不生成“某城市景点 1”之类的假数据；
- 天气、酒店或路线缺失时允许部分降级，但会写入 `warnings`；
- 所有外部结果写入 `sources`；
- Planner 只能选择候选池中的地点；
- 价格未知时使用 0，并提示用户核实，不编造实时价格。


## 可靠性、记忆与可观测性

- 高德 MCP 适配层使用有界持久连接池，并用 `maps_search_detail` 补齐 POI 坐标；实际调用受 Redis 缓存、超时、指数重试和固定窗口限流保护。
- 公交路线在第三方 MCP 传输不兼容时使用同一 Web 服务 Key 调用高德官方结构化接口，并在路线和来源中记录实际 Provider。
- 匿名 `user_id + conversation_id` 支持多轮会话；MongoDB 保存滚动摘要、最近消息、累计偏好、行程、版本和反馈，后续规划只读取同一用户的记忆。`DELETE /api/memory/profiles/{user_id}` 可删除该用户的持久数据。
- 每个 LangGraph 节点记录耗时和结果；MongoDB 额外保存不含原始工具载荷的运行台账。`GET /api/observability/traces/{trip_id}` 查看单次 trace，`GET /api/observability/summary` 查看聚合 P95、节点次数和失败数。`resume` 是对失败请求的安全重放，不声称跨进程从任意 LangGraph 节点继续执行。
- 前端地图支持按天筛选、路线方向线和可配置的高德样式；需使用独立的 Web JS Key，不能复用 Web 服务 Key。
