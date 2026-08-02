# LangGraph 智能旅行规划助手

一个基于 HelloAgents、LangGraph、高德地图 MCP、FastAPI 和 Vue 3 的可审计旅行规划系统。

当前版本已经完成第一、第二阶段重构：外部数据结构化、业务校验、真实 LangGraph 编排、并行研究、规划审计闭环和 SSE 真实进度。系统不再在上游失败时返回伪造景点；缺少可信 POI 时会明确停止生成。

## 核心架构

```mermaid
flowchart TD
    START --> validate_request
    validate_request --> search_attractions
    validate_request --> search_hotels
    validate_request --> query_weather
    search_attractions --> synthesize_research
    search_hotels --> synthesize_research
    query_weather --> synthesize_research
    synthesize_research --> create_plan
    create_plan --> enrich_plan
    enrich_plan --> audit_plan
    audit_plan -->|通过或达到修订上限| finalize_plan
    audit_plan -->|存在高危问题| revise_plan
    revise_plan --> enrich_plan
    finalize_plan --> END
```

角色划分：

- Research Agent：仅依据高德候选数据形成研究摘要；
- Planner Agent：生成满足日期、偏好和候选证据约束的结构化计划；
- Auditor Agent：与确定性规则共同检查节奏、天气适配、餐饮和用户要求；
- Tool Nodes：景点、酒店、天气、路线和预算等确定性能力，不滥用 Agent。

## 已实现能力

- 真实 `StateGraph`、节点、边、并行 fan-out/fan-in 和条件修订循环；
- LangGraph `InMemorySaver` 线程级 Checkpoint；
- 景点、酒店、天气三个外部数据节点并行运行；
- 高德 MCP 文本响应的 JSON 提取和 Pydantic 结构化解析；
- POI、天气、地理编码、路线查询适配器；
- 日期跨度、经纬度、行程连续性和数据类型校验；
- 预算由后端重新计算，不信任 LLM 合计；
- 景点必须来自高德候选池，阻止 Planner 新增未验证地点；
- 确定性审计 + Auditor Agent，最多自动修订两次；
- 数据来源、查询时间、条目数量和降级警告；
- SSE 返回 LangGraph 真实节点进度；
- 前端展示降级警告和数据来源；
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
```

## 启动

后端：

```bash
cd backend
python -m venv .venv
# Windows: .venv\Scripts\activate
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
- `GET /api/map/poi`：结构化 POI 查询；
- `GET /api/map/weather`：结构化天气查询；
- `POST /api/map/route`：结构化路线规划；
- `GET /docs`：OpenAPI 文档。

## 测试与构建

```bash
cd backend
pip install -r requirements-dev.txt
python -m pytest -q

cd ../frontend
npm run build
```

测试覆盖请求约束、MCP 解析、POI/天气/路线模型、并行研究、预算重算、审计修订和 SSE 事件。

## 数据质量策略

- 没有已验证景点时直接失败，不生成“某城市景点 1”之类的假数据；
- 天气、酒店或路线缺失时允许部分降级，但会写入 `warnings`；
- 所有外部结果写入 `sources`；
- Planner 只能选择候选池中的地点；
- 价格未知时使用 0，并提示用户核实，不编造实时价格。

## 后续阶段

第三阶段计划引入：

- MongoDB：用户画像、历史计划、反馈和长期记忆；
- Elasticsearch：旅行攻略的关键词/向量混合检索与来源过滤；
- Redis：任务状态、SSE 事件、缓存、限流和分布式队列；
- RAG：官方文旅资料、用户导入攻略和合规授权内容；
- Skills：亲子游、老年游、无障碍、预算旅行等按需策略包；
- 全链路评测：Schema 通过率、路线可行率、引用覆盖率和 P95 延迟。
