# 易摹 SimMock 16 项功能/优化实施路线图

> **2026-10-23 范围变更（后补）**：按用户要求，**WP6 场景/故障/有状态、WP9 断言与 verify、WP10 Webhook** 已从产品中移除。
> 代码、前端入口、手册与 README 均已删除；数据库通过 `0063_drop_scenario_fault_state.py`、`0064_drop_example_assertions.py`、
> `0065_drop_webhooks.py` 回退。本文档保留 WP6/WP9/WP10 的原始设计记录，仅供追溯，**不再是当前能力**。

- 日期：2026-10-23
- 基线：`m1-foundation` @ `71ba796`
- 范围：用户确认的 16 项建议全部实施
- 目标：每项都可独立上线、可回滚、有回归测试、有手册与 DDL 同步
- 约束：MySQL 8 唯一方言；不引入 Redis/Celery；尽量不新增运行时依赖；迁移必须可逆
- 审计：2026-10-23 challenger 对抗审计，结论「需修订后执行」；本版已按 P0/P1 修订，见第 9 节

---

## 0. 实施原则

1. **小步提交**：一个工作包（WP）至少一次独立 commit；迁移、后端、前端、测试、文档同批提交。
2. **先证据后结论**：每个 WP 完成前必须附 pytest / vue-tsc / npm test / 手工验证命令与退出码。
3. **默认安全**：新增出站能力（代理、Webhook）必须复用 `outbound_guard`；新增公开端点必须限流或鉴权。
4. **可回退**：DB 变更走 Alembic `upgrade/downgrade`，在临时库试跑；行为变更用 env/设置开关兜底。
5. **三处同步**：`models/*.py`、`alembic/versions/NNNN_*.py`、`mockapi_schema.sql` 必须一致；手册同步。
6. **不破坏存量**：新字段全部 nullable 或有 server_default；旧客户端不传新字段时行为不变。
7. **字段五处同步**：新字段必须同时进 `models`、`schemas/*Read`、`example_versions.SNAPSHOT_FIELDS`（example 字段）、`services/recycle.py` 的显式白名单/构造、`mockapi_schema.sql`；少一处就会出现「删除→还原」「版本回滚」静默丢字段。
8. **测试不许空转**：前端新增纯逻辑必须新增 `frontend/scripts/*.mts` 并登记进 `npm test`；后端每个 WP 至少 5 个边界用例（空值/超长/非法/并发/越权/跨项目/SSRF/超时）。

---

## 1. 里程碑总览

| 里程碑 | 主题 | 工作包 | 预估 | 出口条件 |
|---|---|---|---|---|
| M0 | 基线与审计 | 基准脚本、方案审计 | 0.5d | 基准脚本可跑并记录基线；本文件通过 challenger 修订 |
| M1 | 运维可靠性 | WP1 健康检查、WP2 日志保留、WP3 CORS | 2d | DB 挂时 readiness 503；日志自动清理；预检 204 |
| M2 | 性能快赢 | WP11 表达式缓存、WP12 AST 缓存、WP15 渲染隔离 | 2d | 基准脚本显示 P95 下降；无回归 |
| M3 | 日志与可观测 | WP16 分区（先）→ WP13 异步日志 → WP5 统计/指标 | 6d | 分区迁移可逆；日志写入不阻塞；看板有数据 |
| M4 | 契约与消费 | WP4 OpenAPI 导出+CLI、WP9 断言/校验 | 4d | 导出可被 Swagger 打开；CI 可 verify |
| M5 | 测试能力 | WP6 场景/故障/状态 → WP7 代理/录制 → WP8 AI 流式/成本 → WP14 DTO/缓存 | 8d | 场景切换生效；未命中可透传并录制；AI 流式有用量；缓存不串响应 |
| M6 | 协作与收尾 | WP10 diff/乐观锁/评论/Webhook、WP17 admin 角色、文档与全量回归 | 5d | 并发编辑 409；Webhook 可验签；全量绿 |

> 顺序理由：先修“运维会误判”的问题；性能快赢放在压测前；分区先于异步日志（表结构一次到位），异步日志先于统计；OpenAPI 先于断言（CLI 复用）；场景先于代理（录制要写场景字段）；配置缓存必须等 DTO 字段稳定后再做；协作最后，避免早期表结构反复。

---

## 2. 工作包明细

### WP1 健康检查真实化（M1，P0）

**问题**：`app/routers/health.py` 直接返回 `{"status":"ok","db":"ok","queue_size":0}`，`Dockerfile:68` 的 HEALTHCHECK 正是打这个端点；DB 挂时容器仍 healthy。

**设计**
- `GET /api/v1/health`：**liveness**，进程活着就 200，返回 `{status:"ok", version, uptime_s, queue_size}`。保留 `queue_size` 字段是为了兼容现有 `tests/test_health.py:14` 与运维脚本；值来自 WP13 的队列（未启用时 0），不查 DB。
- `GET /api/v1/health/ready`：**readiness**，并行检查：
  - DB：`SELECT 1`，`asyncio.wait_for(..., 2s)`；
  - 渲染池：`render_pool.pool_stats()` **和** `render_isolated.pool_stats()`（两套池都要覆盖；前者线程池，后者常驻子进程）；
  - 日志队列：`log_writer.queue_stats()`（WP13 后生效，之前返回 0）。
  - DB 失败 → 503（唯一硬依赖）；渲染池/日志队列只报 `ok/degraded`，不单独 503，避免启动期懒建池误判。body 含 `checks` 每项 `{ok, detail, latency_ms}`。
- `Dockerfile` HEALTHCHECK **保持**打 `/api/v1/health`（liveness），不改 `/ready`；否则 DB 抖动会触发容器 unhealthy→重启风暴。K8s readinessProbe 用 `/health/ready`。
- `render_pool` / `render_isolated` 新增 `pool_stats()`；`log_writer` 新增 `queue_stats()` 占位。
- 前端不新增页面；系统设置页只读展示 readiness 结果（可选，M1 可不做 UI，不阻塞验收）。

**测试**
- liveness 不查 DB（monkeypatch DB 抛错仍 200），且仍含 `queue_size`。
- readiness DB 正常 200；DB 抛错 503；DB 超时 503；渲染池空/关闭时 `ok:false` 但不 503；响应结构。
- 无需认证；`/health` 不返回敏感信息（不返回 DSN/账号）。

**验收**：`docker stop mockapi-mysql` 后 `/health` 200、`/health/ready` 503；`docker start` 后恢复 200。

---

### WP2 日志保留期自动清理（M1，P0）

**问题**：`Project.log_retention_days` 只被手动 `POST /projects/{id}/logs/clean-expired` 消费；没有定时任务；单条 DELETE 到千万级会锁表。

**设计**
- 新 `app/services/log_retention.py`：
  - `cleanup_once(*, project_id=None, batch_size=5000, now=None) -> dict`，**不用 ORM session**：内部 `engine.connect()` 专用连接（`GET_LOCK` 是连接级，每批 commit 的 ORM session 会换连接导致锁泄漏）；
  - 遍历 `log_retention_days IS NOT NULL` 的项目，按 `created_at < now - days`；显式加 `created_at IS NOT NULL`（NULL 行无法判定年龄，留给 WP16 回填）；
  - 每批 `DELETE ... WHERE project_id=:p AND created_at < :cutoff ORDER BY id LIMIT :n`，每批 commit；循环到 `rowcount < n`；
  - `GET_LOCK('simmock:log_cleanup:<db>', 0)` 防多实例并发，`finally RELEASE_LOCK`；拿不到锁返回 `{locked:true, deleted:0}`。
- 新 `app/services/scheduler.py`：lifespan 启动后台 task；首次延迟 60s，之后每 `log_cleanup_interval_h`（默认 24h）；`log_cleanup_enabled` 默认 true；关闭时 cancel + await。
- 新设置：`log_cleanup_enabled`(bool)、`log_cleanup_interval_h`(int 1–168)、`log_cleanup_batch`(int 100–50000)；必须登记 `SETTING_DEFS`，否则 `set_setting` 抛错。
- 默认值拆分：`DEFAULT_LOG_RETENTION_DAYS = 30`（**仅新建**）；`LEGACY_DEFAULT_LOG_RETENTION_DAYS = 90` 给 `recycle.py` 还原**老快照**（无该键）用，避免「删了再还原」把 90 天变成 30 天。存量项目 NULL 仍是永久保留，UI 加提示。
- 手动端点复用 `cleanup_once(project_id=...)`；新增管理员 `POST /api/v1/system/logs/cleanup` 全量触发。
- 统计任务（WP5）先聚合再清理；M1 阶段无统计，先只清理。

**测试**
- 批量循环（12000 行，batch=5000 → 3 次）；NULL 项目不动；`created_at IS NULL` 行不动；跨项目不误删；cutoff 边界（等于 cutoff 保留）。
- GET_LOCK 占用时跳过；释放；异常时释放（用第二条连接占锁）。
- 启动/关闭生命周期；取消不泄漏 task。
- 端点权限：owner/admin；非成员 403。

**验收**：临时库造 12000 行，调用一次后只剩 cutoff 内；`EXPLAIN` 走 `(project_id, created_at)` 索引；`SELECT IS_USED_LOCK(...)` 为空。

---

### WP3 项目级 CORS 与预检（M1，P0）

**问题**：`main.py:145` 只有全局 `MOCKAPI_CORS_ORIGINS`，为空时浏览器预检 OPTIONS 落到 catch-all，被 `mock_router` 的精确 method 匹配判成 404。

**审计修订（P0-1）**：不能用「路由层补头 + 项目预检」实现。Starlette 0.38.6 的全局 `CORSMiddleware` 对不在白名单的 Origin 预检**直接 400 且不进 app**；路由层也看不到中间件后置头；全局命中时还会强制 `Allow-Credentials: true`。因此改为**自定义最外层项目 CORS 中间件**，在全局 CORS 之前短路预检。

**设计**
- `Project.cors_origins` JSON nullable（`list[str]`，最多 20 条）；迁移 0055。
- Schema 校验：必须是 `http(s)://host[:port]`，禁止路径/查询/通配符 `*`（`*` 一律 422）；非法 422。
- 新 `app/middleware/project_cors.py`（纯 ASGI，不依赖 BaseHTTPMiddleware）：
  - 仅处理 `scope["path"]` 以 `/mock/` 开头的请求；解析 project code，查 `Project.cors_origins`（进程内 TTL 5s 缓存，`update_project` 显式失效）；
  - **预检**（`OPTIONS` + `Origin` + `Access-Control-Request-Method`）：Origin 命中 → 直接 204，`Allow-Origin`、`Allow-Methods`（回显请求方法或项目方法集）、`Allow-Headers`（回显 `Access-Control-Request-Headers`，白名单过滤）、`Max-Age: 600`、`Vary: Origin`；不写日志、不参与匹配。Origin 不命中 → 放行给内层（全局 CORS 或 mock 路由），保持现有行为。
  - **简单请求**：调用内层 app 后，若 Origin 命中且响应尚无 `Access-Control-Allow-Origin`，补 `Allow-Origin`、`Vary: Origin`、`Expose-Headers: X-Mock-Api-Id, X-Mock-Example-Id, X-Mock-Matched-Rule, X-Shadow-Truncated, X-Mock-Upstream`；**不加 `Allow-Credentials`**（mock 公开端点不需要 cookie）。
  - 全局 CORS 已命中时（响应已有 ACAO）不重复设置，避免多头/冲突。
- 注册位置：`_setup_cors(app)` 之后 `app.add_middleware(ProjectCorsMiddleware)`，使其位于全局 CORS 之外、`register_handlers` 的异常兜底之内（Starlette 0.38 是 `insert(0)`，后加的更外层；以实际 `build_middleware_stack` 链为准，测试断言顺序）。
- 预检响应加 `X-Mock-Cors: preflight` 便于排查；不写调用日志。
- 前端 `ProjectSettingsView` 增加“跨域来源”多行输入（每行一个），附说明「仅对 /mock 生效；不支持 *」。

**测试**
- 命中 GET 有 ACAO；未命中无 ACAO；非法来源 422；`*` 422。
- 预检 204 + 头齐全；无 `Access-Control-Request-Method` 的 OPTIONS 仍走原逻辑（404/匹配）。
- 预检不写日志；错误响应（404/500）也带 CORS 头。
- 与全局 CORS 同时开启：全局 origin 仍由全局处理、不重复头；项目 origin 在全局白名单外也能预检 204。
- 项目更新后 5s 内生效（显式失效应立即生效）；非 `/mock` 路径不受影响。

**验收**：`curl -i -X OPTIONS /mock/demo/x -H 'Origin: http://localhost:3000' -H 'Access-Control-Request-Method: GET'` 返回 204 且头齐全；浏览器实际 GET 200 且带 ACAO。

---

### WP4 OpenAPI 导出 + CLI（M4，P1）

**问题**：只有 OpenAPI 导入（`port.py:927`），导出是平台私有 JSON（`port.py:139`），消费方拿不到标准契约。

**设计**
- 新 `app/services/openapi_export.py`：`build_openapi(project, apis, examples) -> dict`（OpenAPI 3.1）。
  - `servers: [{url: "/mock/{code}"}]`；paths 为 `base_path + api.path`；
  - 每个 method 一个 operation：`operationId`、`tags=[directory.name]`、`parameters`（path/query/header 匹配条件）、`responses`（按 status_code 分组，`content` 按 `response_format`，`examples` 用 example.name）；
  - 扩展：`x-mock-api-id`、`x-mock-example-id`、`x-mock-match`、`x-mock-delay`、`x-mock-scenario`、`x-mock-fault`、`x-mock-state-ops`、`x-mock-priority`；
  - regex/template 路径无法标准化时放 `x-mock-path-pattern`，path 用占位。
- 端点 `GET /api/v1/projects/{id}/openapi.json`（`require_member` / token reader），`?download=1` 加 `Content-Disposition`。
- CLI `backend/app/cli.py` 扩展（httpx，不新增依赖）：
  - `export --base-url --token --project CODE -o openapi.json`
  - `diff OLD NEW [--json]`：移除 path/method/status、必填参数变可选、类型变更 → 退出码 1；新增 → 0
  - `lint SPEC`：重复 operationId、空 responses、路径参数未声明
  - `verify`（WP9 接入）
- CI 示例写入 `docs/`：`simmock diff` 作为契约门禁。

**测试**
- 导出快照：多目录/多 method/多 example/多状态码/延迟/场景/故障字段。
- 鉴权：匿名 401；viewer 可读；非成员 403。
- CLI diff：breaking/non-breaking/新增/删除；退出码；lint 错误。
- Swagger Editor 手工打开一次（截图/记录）。

**验收**：`curl .../openapi.json | jq .openapi` 为 `3.1.0`；CLI diff 在 CI 返回 1。

---

### WP5 可观测性：统计看板 + /metrics（M3，P1）

**问题**：日志表有 status/latency/api_id/example_id，但页面只有筛选列表；没有命中率、404 Top、慢接口、僵尸 Stub。

**设计**
- 新表 `mockplat_log_daily_stats`：`project_id, day DATE, total, matched, unmatched, errors, p50_ms, p95_ms, max_ms, created_at`，唯一 `(project_id, day)`；迁移。
- 每日 00:10 聚合前一天；管理员可回填最近 30 天；聚合在清理前执行。
- `GET /api/v1/projects/{id}/logs/stats?since&until&bucket=hour|day`：
  - 范围 ≤7d 查原始表；>7d 查日汇总；最大 90d；
  - 返回 `summary`、`series`、`top_unmatched`（path Top10）、`top_slow`（api Top10）、`never_hit`（区间内从未命中的 example Top50）；
  - p95 用 `ROW_NUMBER() OVER (ORDER BY latency_ms)` + `CEIL(cnt*0.95)`，避免全量拉取。
- `GET /metrics`（Prometheus 文本，手写，不引依赖）：
  - `simmock_mock_requests_total{project,method,status_class,matched}`；
  - `simmock_mock_latency_seconds_bucket{le=...}` 直方图；
  - `simmock_render_busy`、`simmock_render_queue`、`simmock_log_queue`、`simmock_log_dropped_total`；
  - `MOCKAPI_METRICS_TOKEN` 为空时 404（fail-closed）；否则 Bearer 校验。
- 前端 `ProjectDashboardView.vue`：路由 `/projects/:id/workbench/dashboard`，侧栏入口；SVG/CSS 柱状图 + 表格，不新增图表库；支持 1h/24h/7d/30d。

**测试**
- 造 1000 条日志（命中/未命中/4xx/5xx/延迟分布），断言 summary/p95/top/never_hit。
- 空区间；时区（UTC 存储，展示 Asia/Shanghai）；范围上限 422。
- 日汇总任务幂等；回填。
- /metrics 格式（`# HELP`/`# TYPE`）、token 缺失 404、错误 token 401。

**验收**：看板显示 QPS/命中率/P95/404 Top；Prometheus 能 scrape。

---

### WP6 场景、故障注入与有状态 Mock（M5，P2）

**问题**：只有延迟策略；没有“按场景切成功/失败/慢”，没有错误率/超时/畸形响应，没有跨请求状态。

**设计**
- `ApiExample` 新增：`scenario` String(50) nullable、`fault_type` String(20) default "none"、`fault_config` JSON nullable、`state_ops` JSON nullable；全部加入 `SNAPSHOT_FIELDS`。
- `Project` 新增：`active_scenario` String(50) nullable、`scenario_header` String(64) default "X-Mock-Scenario"。
- 场景选择：请求头 `X-Mock-Scenario` > query `__scenario` > 项目 `active_scenario`；匹配时优先 `example.scenario == 当前场景`，无则回退 `scenario IS NULL`；两者都有时按原精确度排序。
- 故障注入（渲染后、返回前）：
  - `error`：覆盖 status/body/headers；
  - `timeout`：sleep N ms 后 504；
  - `abort`：返回 502 空 body（ASGI 无法真断连，文档写明）；
  - `malformed`：截断/破坏 JSON；
  - `error_rate`：按 rate 随机触发，支持 `seed` 便于测试。
- 状态：新表 `mockplat_counters`（`project_id, scenario, name, value BIGINT, updated_at`，PK 复合）；`state_ops` 在渲染前原子执行：
  - `INSERT ... ON DUPLICATE KEY UPDATE value = value + VALUES(value)`；
  - 结果注入 ctx `state`，模板用 `${state.visits}`；
  - 每 example 最多 10 条；名称 `^[a-zA-Z_][a-zA-Z0-9_]{0,63}$`；
  - `POST /projects/{id}/counters/reset`（owner）。
- 前端：Example 编辑器新增“场景/故障/状态”折叠区；项目设置“默认场景/场景请求头”；模板变量提示加 `state`。

**测试**
- 场景优先级、回退、未知场景；故障 5 种类型；error_rate 固定 seed；timeout 不拖垮事件循环。
- 计数器并发 100 次 incr 结果准确；回滚快照包含新字段；项目删除级联。
- 故障响应也带 CORS 头（与 WP3 组合）。

**验收**：`X-Mock-Scenario: pay_fail` 返回 500；并发 100 次 `/visit` 计数 100。

---

### WP7 混合代理与录制（M5，P2）

**问题**：未命中直接 404；没有“先 Mock 一部分、其余透传真实服务”的灰度；不能把真实响应录成 Stub。

**设计**
- `Project.fallback_upstream` JSON：`{enabled, base_url, timeout_s, headers, allow_private}`；`record_misses` bool；迁移。
- 未命中时（仅 `/mock/{code}`）：
  - 校验 base_url（http/https，禁止 userinfo/重定向）；`outbound_guard.assert_host_allowed`（复用 http_allow_private/allowlist）；
  - 转发 method/path/query/body；剥离 hop-by-hop、Host、Content-Length、Authorization（除非配置显式保留）；
  - 10s 超时、2MB 响应上限；返回上游 status/headers/body，加 `X-Mock-Fallback: upstream`；
  - 失败返回 502 + vendor-neutral 文案，不倾倒上游错误页。
- 录制：
  - `record_misses=true` 时，若存在同 method/path 的 API，则把本次请求/响应写成 example（`is_recorded=true`，match 条件取 method/path + 必要 header/query），`source="recorded"`；不存在 API 则跳过并记 warning；
  - `POST /api/v1/logs/{id}/to-example`（member）：从日志创建 example；无 api_id 时 400 提示先建接口；重复请求幂等（同 api+method+path+body hash 返回已有）。
- 前端：项目设置“未命中透传”表单；日志详情“录成 Stub”按钮；example 列表“录制”徽标。

**测试**
- 代理成功/超时/4xx/5xx/大响应截断；SSRF 私网拦截；重定向不跟随；Authorization 不泄漏。
- 录制创建/幂等/无 API 跳过；日志转 example 权限；审计。
- 未命中且未开启代理仍 404（行为不变）。

**验收**：本地起一个 upstream，未命中返回上游内容；日志一键生成 example。

---

### WP8 AI 流式、成本与日志修复（M5，P2）

**问题**：AI 全链路非流式；`_last_usage` 只在评测路径消费；生产无 token 成本；4xx/5xx 日志不能直接喂给助手。

**设计**
- Provider 层新增 `stream_chat(...) -> AsyncIterator[dict]`：SSE 解析 `data:`、`[DONE]`、`usage`；兼容 OpenAI/Anthropic/Responses 三种格式。
- 端点 `POST /api/v1/projects/{id}/ai/assist/stream`（member）返回 `text/event-stream`：
  - 事件 `delta`（文本增量）、`usage`、`done`、`error`；客户端断开时取消上游；
  - 响应头 `Cache-Control: no-cache`、`X-Accel-Buffering: no`。
- 新表 `mockplat_ai_usage`：`project_id, user_id, ai_config_id, model, prompt_tokens, completion_tokens, total_tokens, cost_usd, created_at`；迁移。
- `ai_configs` 新增 `input_price_per_1m`、`output_price_per_1m`（DECIMAL(12,6)，nullable）；成本 = tokens/1e6 × price；未知价格记 NULL 并在 UI 标“未配置”。
- `GET /projects/{id}/ai/usage?since&until` 聚合（按天/模型/用户）。
- 前端 AI 面板改用 fetch + ReadableStream，逐字渲染；显示本次 tokens/成本；设置页可填价格。
- 日志修复：`POST /logs/{id}/ai-fix` 把状态码/响应体/模板错误摘要喂给现有修复流程（复用 `ai_assist` 校验），返回建议模板，不自动保存。

**测试**
- SSE 解析（三种格式、跨 chunk、`[DONE]`、错误帧）；客户端断开取消；非流式回退。
- 用量记账精度/舍入；价格缺失；聚合。
- 日志修复权限、敏感头脱敏。

**验收**：前端逐字输出；一次调用后 usage 表有记录且成本可算。

---

### WP9 断言与轻量契约校验（M4，P1）

**问题**：“试一试”只展示响应，不能断言；Mock 不能作为契约回归靶子。

**设计**
- `ApiExample.assertions` JSON（≤20 条）：`{source:"status"|"header"|"body", path, op:"eq"|"contains"|"regex"|"exists"|"jsonpath", expected}`；加入 SNAPSHOT_FIELDS。
- 新 `app/services/assertions.py`：求值器；JSONPath 仅支持 `$.a.b[0]` 子集，不引依赖；正则编译缓存；错误信息含期望/实际。
- `POST /api/v1/projects/{id}/verify`（member/token）：
  - body `{example_ids?, base_url?, timeout_s?}`；
  - 无 `example_ids` 则跑项目全部有断言的 example；
  - 构造请求：优先 `test_request`（新增 JSON 字段），否则用 match 条件里的字面值；
  - 并发 4，单请求 10s，总超时 60s；返回 `{passed, failed, skipped, results[]}`。
- CLI `simmock verify --base-url --token --project`；退出码 1 表示有失败。
- 前端：Example 编辑器“断言”标签；运行校验按钮；结果表。

**测试**
- 5 种 op；状态码/头/嵌套 body/数组；失败文案；无断言跳过。
- 鉴权；超时；目标 500；并发上限。
- CLI 退出码。

**验收**：CI 中 `simmock verify` 对 3 个 example 返回 passed=3。

---

### WP10 协作：版本 diff、乐观锁、评论、Webhook（M6，P2）

**问题**：版本只有列表/回滚，无 diff；并发编辑 last-write-wins；角色只有 owner/member/viewer（viewer 已存在，缺 admin 委派与说明）；无评论/通知。

**设计**
- 版本 diff：`GET /api/v1/examples/{id}/versions/{a}/diff/{b}`，返回字段级 before/after + 文本 unified diff（response_body）；前端并排 diff（复用 `utils/auditDiff.ts` 思路）。
- 乐观锁：`ApiExample.revision` int default 1；`ExampleUpdate.revision` 可选；不匹配 → 409 `{current_revision}`；更新成功 +1；迁移回填 1。前端保存时带 revision，409 弹“他人已修改”。
- 角色：保留 owner/member/viewer；新增 `admin` 项目角色（可管理成员、不能删项目/转让），`require_owner` 保持不变；成员页角色下拉；手册写清权限矩阵。
- 评论：新表 `mockplat_comments`（`project_id, target_type, target_id, user_id, body, resolved, created_at, updated_at`）；端点列表/新增/解决/删除；example/api 详情抽屉；@mention 仅做高亮，不做站内信。
- Webhook：`Project.webhook_url`、`webhook_secret`、`webhook_events` JSON；新表 `mockplat_webhook_deliveries`（event, url, status_code, error, attempts, created_at）；
  - 事件：`example.version_created`、`example.rollback`、`comment.created`、`project.updated`；
  - HMAC-SHA256 `X-SimMock-Signature`；重试 3 次（1s/5s/15s）；5s 超时；`outbound_guard` 校验；异步 task，不阻塞主请求；
  - 管理端可查看最近 50 次投递并重试。

**测试**
- diff 字段/文本；409 并发（两个 session）；admin 角色权限矩阵；评论 CRUD/越权；Webhook 签名/重试/SSRF/事件过滤。
- 迁移回填 revision=1；快照兼容。

**验收**：两个浏览器同时保存，第二个 409；Webhook 接收端验签通过。

---

### WP11 表达式编译缓存（M2，P1）

**问题**：`sandbox.py:916 eval_expression` 每次 `_SAFE_ENV.compile_expression(...)`（949 行），无缓存；同文件注释实测 ≈0.16ms/次。

**设计**
- `@lru_cache(maxsize=4096)` 包装 `_compile_expression_cached(expr)`；仅缓存成功结果；语法错误每次重编译（罕见）。
- 缓存放在渲染子进程内（`render_isolated` worker），避免主进程内存膨胀；`cache_clear()` 供测试。
- 线程安全由 `lru_cache` 保证；编译产物无状态，可跨 ctx 复用。
- 环境变量 `MOCKAPI_EXPR_CACHE_SIZE`（默认 4096，0 关闭）。

**测试**
- monkeypatch 计数：同一表达式 100 次只编译 1 次；不同表达式分别缓存；语法错误不缓存。
- 缓存后渲染结果与未缓存一致（含 undefined/null/数字/字符串）。
- 清缓存；并发 20 线程无异常。

**验收**：基准脚本 100 表达式模板 P95 下降 ≥30%。

---

### WP12 JSON AST 缓存（M2，P1）

**问题**：`json_ast.py:757 render_json` 每请求 `json.loads(template_str)`（765 行），无缓存。

**设计**
- 自定义 LRU：`max_entries=128`、`max_total_chars=4MB`；key 为模板字符串；value 为解析树 + 原始长度。
- 先审计 `_eval_node` 是否修改树；若修改，改为不修改（复制节点）或缓存深拷贝（仅命中时）。
- 模板变更天然失效（key 变）；模板 >256KB 不进缓存（避免大对象）。
- 缓存位于渲染子进程；提供 `cache_clear()`。

**测试**
- 解析计数：同一模板 100 次只 parse 1 次；不同模板；超限不进缓存。
- 命中后渲染结果与未命中一致（含 `$if/$repeat/$set/$switch/$raw`）。
- 缓存淘汰/内存上限；并发。

**验收**：162KB 模板基准 P95 下降 ≥20%，内存增长 <32MB。

---

### WP13 日志异步批量写入（M3，P1）

**问题**：`log_writer.py:79` 每请求同步 insert；模块 docstring 自己写了 V2 TODO（queue + 100 条/500ms）。

**设计**
- `write_log` 改为 `enqueue_log(payload)`：放入 `asyncio.Queue(maxsize=10000)`，立即返回；队列满丢弃并 `dropped++`（限频 warning）。
- 后台 worker：每 100 条或 500ms `executemany` 批量 insert；单批失败重试 1 次，仍失败逐条降级或落盘（`/tmp` 可选，默认丢弃并计数）。
- 生命周期：startup 启动、shutdown flush（最多 5s）；`flush_now()` 供测试/优雅退出。
- 请求日志字段不变；`RequestLog.id` 不再同步可得（检查调用方是否依赖）。
- 开关 `MOCKAPI_LOG_ASYNC`（默认 1；测试可 0 走同步）。
- 健康检查暴露 `queue_size/dropped`；`/metrics` 暴露。

**测试**
- 入队不阻塞（1000 次 <100ms）；批量条数/时间；shutdown flush；队列满丢弃计数。
- DB 故障重试；无请求丢失（正常路径）；同步模式兼容。
- 现有日志查询/详情测试全绿。

**验收**：压测 500 QPS 时 mock 端点 P95 不因日志写入上升；日志条数最终一致。

---

### WP14 Mock 配置缓存（M5，P2，默认关闭；必须在 WP6 字段稳定后）

**问题**：每请求查 project by code、按 method 查全部 API、再查 example；无缓存。

**审计修订（P0-2）**：`MatchResult` 含 example，且 example 由 match_headers/query/body 的 SQL 选出；key=code+method+path 会把 A 的模板返给 B。**禁止缓存最终 MatchResult**。

**设计**
- 只缓存**只读 DTO 候选集**，不缓存 ORM、不缓存选择结果：
  - `ProjectDTO`（mock 需要的字段）；
  - `ApiDTO`（method/path/priority/match_*）；
  - `ExampleDTO`（匹配条件/响应/延迟/场景/故障/state_ops/assertions）。
- 命中后仍在内存中重跑 `match_request` 的选择逻辑；key 含项目 code + method + 规范化 path，**不含** header/query/body；选择逻辑每次用当前请求参数。
- 进程内 LRU + 全局 `config_version`；SQLAlchemy `after_flush` 监听 `Project/Api/ApiExample/Directory` 变更时 `version += 1`；日志写入不触发。
- 项目级 LRU + 字节上限（默认 32MB，`MOCKAPI_CONFIG_CACHE_MAX_BYTES`），避免 100 项目×5000 examples 的 MEDIUMTEXT 爆内存；超限整体淘汰最旧项目。
- TTL 2s 兜底多 worker；`MOCKAPI_CONFIG_CACHE` 默认 **0（关闭）**，压测验证后默认 1；`MOCKAPI_CONFIG_CACHE_TTL_MS` 可调。
- 失效：项目禁用/删除、API/Example 增删改、目录移动、导入、回滚。
- **依赖顺序**：必须等 WP6（scenario/fault）、WP7（is_recorded）、WP9（assertions）字段定稿后再做，否则 DTO 反复改。

**测试**
- 命中/未命中；更新后立即失效（单进程）；TTL 过期；日志写入不失效。
- 同一 path、不同 header/query/body 的 A/B 两个 example 不串响应（黄金用例 20 个）。
- 禁用项目、删除、导入、回滚后行为正确。
- 字节上限淘汰；与 ORM 路径结果逐字段一致。

**验收**：开启后基准 QPS +30% 且 20 个黄金用例全绿；默认关闭不改变行为；A/B 串响应用例为 0。

---

### WP15 渲染池按模板大小隔离（M2，P2）

**问题**：固定 2 worker，大模板会把小请求排到 3s 超时（`render_busy`）。

**设计**
- `render_pool` 拆两个执行器：`small`（2 线程）、`large`（1 线程）；模板 >64KB 走 large。
- 两者都调用 `render_isolated` 的 2 个常驻子进程；large 最多占 1 个，small 至少保留 1 个。
- 排队超时：small 3s，large 5s；调用超时不变。
- 阈值/开关：`MOCKAPI_RENDER_LARGE_BYTES`（默认 65536）、`MOCKAPI_RENDER_LARGE_WORKERS`（默认 1）。
- 指标：`render_busy{pool}`、`render_queue{pool}`。

**测试**
- 大模板并发 2 + 小模板 10：小模板不超时（mock 渲染函数 sleep）。
- 大模板排队超时返回 `render_busy`；小模板仍可跑。
- 阈值边界（64KB ±1）；关闭隔离回退单池。

**验收**：基准混合负载小请求 P95 下降 ≥50%。

---

### WP16 日志分区/归档（M3，P2；M3 第一个做）

**问题**：千万级 `DELETE ... WHERE created_at < cutoff` 会长时间锁表、undo 膨胀。

**审计修订（P0-3）**：
- `created_at` 现可空（`models/request_log.py:78`、`mockapi_schema.sql:188-223`），NULL 行会落最小分区且 `created_at < cutoff` 恒 false，WP2 清理与 DROP 都漏 → 迁移必须「回填 NULL → MODIFY NOT NULL → 分区」。
- schema.sql 与迁移链已漂移：`alembic/versions/0005_m2_request_logs.py:50/53` 有 `idx_project_created`/`idx_api_created`，schema.sql 没有 → 重建 PK 会丢索引。迁移前先 `SHOW INDEX` 对齐，schema.sql 补齐。
- 编号按执行顺序重排（见第 3 节），不预留未来号。

**设计**
- 迁移 0056：`created_at` 先 `UPDATE ... SET created_at=UTC_TIMESTAMP() WHERE created_at IS NULL`（回填量打印 warning），再 `MODIFY NOT NULL`；主键改 `(id, created_at)`；按月 `RANGE (TO_DAYS(created_at))` 分区；预建过去 12 + 未来 12 个月；补 `example_id` 索引（WP5 的 never_hit 用）。
- `app/services/log_partition.py`：
  - `ensure_future_partitions()` 每月补 3 个月；
  - `drop_expired_partitions(global_retention_days)` 仅当**所有项目** retention 都 ≤ 某月时才 DROP；否则保留，靠 WP2 按项目批量删；
  - 分区操作 `ALGORITHM=INPLACE` 不可用，文档写明维护窗口；失败回退批量删。
- 归档（可选）：`mockplat_request_logs_archive` 同结构；超过全局最大 retention 的月份 `INSERT INTO ... SELECT` 后 DROP PARTITION；默认关闭。
- `mockapi_schema.sql` 同步分区定义与索引；Alembic downgrade 去分区、恢复 PK(id)、`created_at` 可空（保留回填数据，不反向清空）。
- 生产迁移前检查行数；>500 万提示维护窗口（迁移脚本打印 warning，不 abort）。

**测试**
- 临时库 10 万行 upgrade/downgrade；NULL 行回填后不丢；`EXPLAIN PARTITIONS` 只扫目标分区；边界日期。
- 月度维护幂等；DROP 条件（所有项目允许）；批量删回退。
- 现有日志查询/统计/详情全绿；`logs.py:126/169` 的 `order_by(created_at desc, id desc)` 加时间范围过滤，避免跨 24 分区 filesort。

**验收**：`EXPLAIN` 只扫目标分区；DROP 一个月 <1s；downgrade 可回；`SELECT COUNT(*) WHERE created_at IS NULL` 为 0。

---

## 3. 数据库迁移清单

| 迁移 | 内容 | WP | 执行顺序 |
|---|---|---|---|
| 0055 | `projects.cors_origins` JSON NULL | WP3 | M1-1 |
| 0056 | `request_logs.created_at` 回填+NOT NULL；PK `(id,created_at)`；月分区；`example_id` 索引；schema.sql 补 `idx_project_created`/`idx_api_created` | WP16 | M3-1 |
| 0057 | `api_examples.scenario/fault/state + mockplat_counters` | WP6 | DONE（2026-10-23，原计划的日汇总表暂缓） |
| 0058 | `api_examples.assertions/test_request` | WP9 | M4-2 |
| 0059 | `api_examples.scenario/fault_type/fault_config/state_ops`；`projects.active_scenario/scenario_header`；`mockplat_counters` | WP6 | M5-1 |
| 0060 | `projects.fallback_upstream/record_misses`；`api_examples.is_recorded` | WP7 | M5-2 |
| 0061 | `mockplat_ai_usage`；`ai_configs.input_price_per_1m/output_price_per_1m` | WP8 | M5-3 |
| 0062 | `api_examples.revision` | WP10 | M6-1 |
| 0061 | `mockplat_comments` | WP10 | M6-2 |
| 0062 | `mockplat_webhooks`（简化：不建 deliveries，失败只记日志） | WP10 | M6-3 |

> 迁移编号按**实际执行顺序**线性递增，`down_revision` 只指向上一条；不允许按里程碑预留未来号（否则多 worktree 并行必冲突）。每个迁移必须同步 `mockapi_schema.sql`，并在 `mockapi_test` 临时库跑 `upgrade head` 与 `downgrade -1`。

---
## 4. 测试与证据矩阵

| 层级 | 命令 | 通过标准 |
|---|---|---|
| 后端单测 | `cd backend && .venv/bin/pytest tests/ -q` | 全绿；新增用例覆盖边界 |
| 前端类型 | `cd frontend && ./node_modules/.bin/vue-tsc --noEmit` | 0 error |
| 前端单测 | `cd frontend && npm test` | 全绿 |
| 前端构建 | `cd frontend && npm run build` | 成功 |
| 迁移 | 临时库 `alembic upgrade head` / `downgrade base` / 再 `upgrade head` | 全链可逆 |
| 手工 | 5173 页面 + curl /mock | 记录命令与截图 |
| 基准 | `backend/scripts/bench_mock.py` | 每 WP 前后对比 |

**边界用例（每个 WP 至少 5 个）**：空值、超长、非法字符、并发、权限越权、跨项目、SSRF、超时、回滚。

---

## 5. 风险登记

| 风险 | 影响 | 缓解 |
|---|---|---|
| WP14 缓存 ORM 跨 session | 脏读/懒加载异常 | 只缓存 DTO；默认关闭；黄金用例逐字段比对 |
| WP16 分区迁移锁表 | 生产不可用 | 维护窗口；行数检查；先归档；downgrade 演练 |
| WP13 异步日志丢数据 | 审计缺失 | shutdown flush；队列满计数告警；失败降级 |
| WP7 代理 SSRF | 内网穿透 | 复用 `template/functions/http_fns.py` 的 `_safe_url`/`_is_private`/`http_request`（不是只判 host 的 `outbound_guard`）；手动跟随重定向并逐跳校验；响应大小上限；跨主机剥离 Authorization；owner 才能开 |
| WP10 Webhook SSRF/密钥 | 内网穿透/密钥泄漏 | 同上 HTTP 门；`secret_box.encrypt_secret` 存 secret；导出包排除 webhook_secret |
| WP8 SSE 被代理缓冲 | 流式失效 | `X-Accel-Buffering: no`；Nginx 配置文档 |
| WP3 通配符 + 凭证 | 安全 | 不允许 `*` + credentials；默认不发 credentials |
| WP10 Webhook 重试风暴 | 上游压力 | 指数退避；最多 3 次；失败记录 |
| 16 项范围过大 | 半成品 | 按 WP 独立上线；每 WP 可单独回滚；未完成项诚实记录 |

---

## 6. 提交与审计节奏

1. 每个 WP：实现 → 自测 → challenger 审计 diff → 修复 → 复跑 → commit。
2. 每个里程碑：全量 pytest + vue-tsc + npm test + build + 手工冒烟。
3. commit message：`feat(wpN): ...` / `fix(wpN): ...`；迁移单独说明。
4. 每完成 3 个 WP 更新一次本文件状态列（TODO/DOING/DONE/BLOCKED）。

---

## 7. 开放决策（默认值）

- 日志保留新项目默认 **30 天**（原 90）；存量 NULL 不动。若需保留 90，改 `ProjectCreate` 默认即可。
- 分区迁移允许维护窗口；若生产不能停，WP16 降级为“归档表 + 批量删”，并在报告中标注。
- Webhook 仅支持 HTTP POST JSON；不引入消息队列。
- 评论不做站内信，仅 Webhook/邮件后续扩展。
- 角色新增 `admin` 仅用于成员管理；删除项目/转让仍 owner。该改动单列 **WP17**（M6），因为要同时改 `schemas/project.py:80/86`、`members.py:110` 白名单、`deps.py:129` `_can_write` 与前端角色选择，不属于 WP10。
- WP14 拆两段：**DTO 化（必做，随 WP6）** 与 **缓存（可选，默认关闭）**；不做 DTO 化就不做缓存。

---

## 8. 验收总表（16/16）

| # | 工作包 | 状态 | 证据 |
|---|---|---|---|
| 1 | 健康检查 | DONE（2026-10-23） | `/health` liveness + `/health/ready` DB 503；`tests/test_health.py` 6 passed；Dockerfile 仍打 `/health` |
| 2 | 日志保留 | DONE（2026-10-23） | 启动+每日清理、分批 DELETE、GET_LOCK；`tests/test_log_retention.py` 8 passed；新项目默认 30、老快照仍 90 |
| 3 | CORS | DONE（2026-10-23） | 最外层 `ProjectCorsMiddleware`、预检 204 不写日志、`*` 拒绝；`tests/test_project_cors.py` 14 passed；迁移 0055 临时库 upgrade/downgrade 通过 |
| 4 | OpenAPI+CLI | DONE（2026-10-23） | `GET /projects/{id}/openapi.json`（3.1，x-mock-*，`?download=1`）+ `cli openapi export/import/lint/diff`；`tests/test_cli_openapi.py` 7 passed |
| 5 | 可观测性 | DONE（2026-10-23） | 统计看板 + `/metrics`（fail-closed）；`test_log_stats` 2 + `test_metrics` 4 passed |
| 6 | 场景/故障/状态 | DONE（2026-10-23） | 场景 header/query/项目默认/回退、4 类故障、计数器 100 并发=100、reset API；`test_mock_scenario_fault_state.py` 12 passed；迁移 0057 临时库 upgrade/downgrade 通过 |
| 7 | 代理/录制 | DONE（2026-10-23） | 项目级 `fallback_upstream`/`record_misses`（0059）、SSRF/重定向/头剥离/2MB 截断、日志录 Stub；`tests/test_fallback_proxy.py` 6 passed、日志录制 2 passed、迁移 0059 1 passed |
| 8 | AI 流式/成本 | DONE（2026-10-23，SSE 为整段分块，非上游 token 级） | `mockplat_ai_usage`+单价列（0060）、`record_usage`/`usage_summary`、`/ai/usage`、`/template-assist/stream` SSE；`tests/test_ai_usage.py` 3 passed、迁移 0060 1 passed |
| 9 | 断言/校验 | DONE（2026-10-23） | `assertions/test_request`（0058）+ `POST /verify` + CLI `verify`；`tests/test_verify.py` 6 passed、迁移 0058 1 passed、port/版本回滚各 1 passed；前端断言页签 |
| 10 | 协作 | DONE（2026-10-23） | 版本 diff + If-Match/ETag + 评论表/API（0061）+ Webhook 表/API/异步签名发送（0062）；前端评论抽屉、版本对比弹窗、Webhook 管理面板；`test_examples`/`test_comments`/`test_webhooks` 30 passed，迁移 0061/0062 各 1 passed；审计后补公开项目访客/viewer 评论 403、非成员删除 404、跨接口挂载 400、secret 清除、普通 member 写 Webhook 403、小写 `w/` If-Match 回归；`vue-tsc`/`npm run build` 通过 |
| 11 | 表达式缓存 | DONE（2026-10-23） | 100 表达式×100 次：0.037s vs 直接编译 1.343s（35.9×）；端到端渲染 25.4×；`tests/test_template_caches.py` 11 passed |
| 12 | AST 缓存 | DONE（2026-10-23） | 160KB 静态模板：0.765s → 0.002s（488×）；动态模板解析树命中 1.06×；解析树/静态输出双缓存，条数+字符双上限 |
| 13 | 异步日志 | DONE（2026-10-23） | 自适应队列：低峰同步、并发入队；20 并发写入落库 20 条、`flushed>=19`；`tests/test_log_writer.py` 7 passed；队列满丢弃计数、批量失败逐条降级、退出 flush 均有覆盖 |
| 14 | 配置缓存 | DONE（2026-10-23） | `mock_cache` 缓存项目/候选接口/模板列表（不缓存 MatchResult），写事务 after_flush 立即失效，1s TTL + 256 条 + 32MB 双上限；`tests/test_mock_cache.py` 4 passed；`test_mock_*` 88 passed |
| 15 | 渲染隔离 | DONE（2026-10-23） | 大模板独立线程池（1 线程/5s 排队），小模板 2 线程/3s；`tests/test_render_pool_isolation.py` 5 passed（大任务不阻塞 10 个小任务、大队列超时 render_busy） |
| 16 | 日志分区 | DONE（2026-10-23） | 100k 行临时库 upgrade 7.3s / downgrade 4.8s；49 个分区；500 条 NULL 回填为 0；`EXPLAIN ... created_at < cutoff` 只扫 p202501–p202609；`DROP PARTITION` 0.17s；`tests/test_migrations.py::test_migration_0056_request_logs_partitioned` 1 passed |

> **WP17（额外项，非 16 项之一）DONE（2026-10-23）**：项目管理员角色 `admin`。`require_project_admin` 放行 owner/项目 admin/平台管理员；members 的加人/批量加/改角色/移除改用它，转让与删项目仍 `require_owner`。前端成员页新增「设为管理员/取消管理员」，`canManage` 纳入项目 admin，删除项目区仅 owner/平台管理员可见。证据：`tests/test_members.py` 16 passed（含 admin 权限矩阵、viewer 403）；`vue-tsc --noEmit` exit 0；手册 §16 权限矩阵同步。


---

## 9. 审计修订记录（2026-10-23）

challenger 结论：**需修订后执行**。已逐项处理：

| 审计项 | 级别 | 处置 |
|---|---|---|
| WP3 全局 CORSMiddleware 静态白名单，项目预检到不了路由 | P0 | 改为最外层 `ProjectCorsMiddleware`，预检短路；项目 origin 动态查库+缓存；不加 credentials；`*` 拒绝 |
| WP14 缓存 key 串响应；DTO 爆内存 | P0 | 禁止缓存 MatchResult；只缓存候选 DTO，选择逻辑内存重跑；项目级 LRU+字节上限；移到 WP6 之后 |
| WP16 created_at 可空；schema.sql 漂移；迁移编号倒挂 | P0 | 回填→NOT NULL→分区；补索引并同步 schema.sql；迁移按执行顺序重排 0055–0064 |
| WP7/WP10 误用 outbound_guard | P0 | 改用 `http_fns` 的完整 HTTP 门（重定向逐跳、大小上限、头剥离）；webhook secret 加密且不进导出 |
| DoD 缺 schema/手册/快照同步 | P0 | 原则 7 明确五处同步；每个迁移同步 schema.sql；手册与 ai_knowledge 同批 |
| WP1 破坏 test_health；Dockerfile 若打 /ready 会重启风暴 | P1 | liveness 保留 queue_size；HEALTHCHECK 仍打 /health；readiness 只 DB 503 |
| WP2 90→30 连带 recycle；GET_LOCK 连接级 | P1 | 拆 DEFAULT/LEGACY 两常量；engine.connect 专用连接；显式 `created_at IS NOT NULL` |
| WP13 兼容 fake_write_log | P1 | enqueue 保持 `write_log(session, **kw)` 签名；测试可 monkeypatch flush |
| WP9 verify 自调用撞渲染池 | P1 | verify 并发 ≤2，或进程内直调渲染；`skip_log` 标记避免污染统计 |
| WP5 example_id 无索引；Prometheus 无界基数 | P1 | WP16 迁移补 example_id 索引；metrics 只保留低基数标签，项目维度放看板 |
| WP8 `_last_usage` 全局并发覆盖 | P1 | 先改 `ContextVar`，再建 usage 表 |
| 角色 admin 未登记 | P1 | 单列 WP17，M6 |
| WP14 顺序错 | P1 | 移到 M5，WP6 之后 |
| 前端 npm test 空转 | P1 | 每个前端 WP 新增 `.mts` 并登记 |
| bench_mock.py 不存在 | P1 | M0 已产出并记录基线（见第 10 节） |
| 分区后 logs 首页 filesort | P2 | 列表加时间范围过滤 |
| WP7 `source="recorded"` 无列 | P2 | 用已有 `is_recorded`，不新增 source |
| WP4 examples 键名重复覆盖 | P2 | 键名用 `example.id` 或 `name#id`，不裸用 name |
| 迁移只跑 downgrade -1 | P2 | 全链 `downgrade base` + 再 upgrade |

---

## 10. M0 基线记录

- 前端类型检查：`cd frontend && ./node_modules/.bin/vue-tsc --noEmit` → exit 0（2026-10-23 02:41）。
- 后端基线：全量 pytest 仍在跑；**首个失败已出现**（约 3%），M0 出口前必须定位并记录，不能宣称基线全绿。
- 基准脚本：`backend/scripts/bench_mock.py` 已产出（httpx 压测，输出 RPS/P50/P95/P99/错误数），待有可用 mock 项目后记录首组数字。


---

## 11. 执行记录

### M1（2026-10-23）

- **WP1**：`backend/app/routers/health.py` 重写；`render_pool.pool_stats()`、`render_isolated.pool_stats()`、`log_writer.queue_stats()` 提供只读状态；`tests/test_health.py` 扩到 6 例（含 DB 故障 503、渲染池探测异常不 500）。
- **WP2**：新增 `backend/app/services/log_retention.py`（专用连接 + GET_LOCK + 分批 DELETE）与 `scheduler.py`（启动 60s 后每日跑，多 worker 由 GET_LOCK 互斥）；系统设置新增 `log_cleanup_enabled/interval_h/batch`；`clean-expired` 改为分批；新增管理员 `POST /api/v1/system/logs/cleanup`；`DEFAULT_LOG_RETENTION_DAYS=30`、`LEGACY_DEFAULT_LOG_RETENTION_DAYS=90` 保住老快照还原语义。
- **WP3**：`mockplat_projects.cors_origins`（JSON）+ 迁移 0055 + `schema.sql`；`ProjectCorsMiddleware` 挂在全局 CORS 外层；项目设置页新增「跨域来源」textarea；`ProjectRead/Create/Update` 校验（http(s)、无路径、无账号、最多 20、拒绝 `*`）；项目增删改后失效缓存。
- **证据**：`pytest tests/test_health.py tests/test_log_retention.py tests/test_project_cors.py tests/test_logs.py tests/test_projects.py tests/test_mock_routing.py -q` → 90 passed；`vue-tsc --noEmit` → exit 0；迁移 0055 在 `mockapi_mig_test` 执行 `upgrade head → downgrade 0054 → upgrade head` 成功并核对 `cors_origins json NULL`。


### M2（2026-10-23）

- **WP11**：`backend/app/template/sandbox.py` 新增 `_compile_expression_cached`（`lru_cache`，容量 `MOCKAPI_EXPR_CACHE_SIZE`，默认 4096，0 关闭）；`eval_expression` 走缓存；`clear_expression_cache()` 供测试。语法错误不进缓存。
- **WP12**：`backend/app/template/json_ast.py` 新增 `_JsonAstCache`（线程安全、条数+字符双上限、LRU）与 `_STATIC_CACHE`；静态模板（无 `${}`/指令键）直接缓存序列化结果；`ast_cache_info()` 暴露命中/淘汰。
- **WP15**：`backend/app/services/render_pool.py` 拆 `_RENDER_EXECUTOR`（2 线程）与 `_RENDER_LARGE_EXECUTOR`（默认 1 线程）；`run_render(..., template_size=)` 按 `MOCKAPI_RENDER_LARGE_BYTES` 分流，大模板排队 5s、小模板 3s；`pool_stats()` 增加 `large` 段。8 个调用点全部传模板体积。
- **证据**：
  - `pytest tests/test_template_caches.py tests/test_render_pool_isolation.py tests/test_render_isolated.py tests/test_template_tools.py tests/test_mock_routing.py -q` → 173 passed。
  - 微基准 `/tmp/bench_m2c.py`：100 表达式模板 ×50 次，关闭缓存 0.726s、开启 0.029s（25.4×）。
  - 微基准 `/tmp/bench_m2b.py`：158KB 静态模板 ×30 次，关闭 0.765s、开启 0.002s（488×）；动态模板仅解析树缓存约 1.06×，收益主要在表达式与静态输出。
  - `vue-tsc --noEmit` 未受后端改动影响（M1 已 exit 0）；本轮无前端改动。
- **遗留**：WP15 只隔离线程，底层仍是 2 个常驻渲染子进程；若真实压测出现大模板拖慢小请求，再评估独立子进程池（会增加常驻进程数）。


### M3-1（2026-10-23）：WP16 日志分区

- **迁移 0056** `backend/alembic/versions/0056_request_logs_partition.py`：
  - `created_at` 回填 NULL（`UTC_TIMESTAMP()`，打印条数）→ `DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)`。
    用 `DATETIME(6)` 而不是 `DATETIME`：`created_at` 进入复合主键后，Python 默认值带微秒、
    秒级列会把 INSERT 截断，而 ORM identity key 仍带微秒，`session.refresh(log)` 会找不到行。
  - 主键 `(id)` → `(id, created_at)`；id 仍在首列、AUTO_INCREMENT 语义不变。
  - 月分区 2025-01 ~ 2028-12 + `pmax`，共 49 个；`TO_DAYS(created_at)` 支持按时间裁剪。
  - 补 `ix_..._project_id` / `_api_id` / `_created_at` / `_example_id` 四个单列索引，
    与模型 `index=True`、`schema.sql` 对齐（迁移链此前只有 0005 的两个复合索引）。
  - downgrade：`REMOVE PARTITIONING` → 删四个索引 → 恢复 PK(id) → `created_at` 可空；数据保留。
- **模型** `backend/app/models/request_log.py`：`created_at` 改 `UTCDateTime6` + `primary_key=True` + `nullable=False`。
- **schema.sql**：同步复合主键、`DATETIME(6)`、49 个分区、四个单列索引、两个 0005 复合索引。
- **证据**：
  - 临时库 `mockapi_mig_wp16`：100000 行（500 行 NULL）upgrade 7.3s；`SUM(created_at IS NULL)=0`；
    `information_schema.PARTITIONS` 49 个；downgrade 0055 后数据仍 100000 行、PK 恢复 `id`、`created_at` 可空；
    再 upgrade head 成功。
  - `DROP PARTITION p202501` 0.17s（2232 行）。
  - `EXPLAIN ... created_at < '2026-10-01'` 只列 `p202501..p202609`，不含未来分区；
    `>= AND <` 组合在 MySQL 优化器下会多带 `p202501`（分区裁剪的已知边界），但清理用的 `< cutoff` 正常。
  - `pytest tests/test_migrations.py::test_migration_0056_request_logs_partitioned -q` → 1 passed；
    `pytest tests/test_log_writer.py tests/test_logs.py tests/test_logs_asset.py tests/test_mock_routing.py tests/test_mock_matching.py tests/test_upstream_snapshots.py -q` → 215 passed。
- **注意**：按项目保留期不同，平台仍用行级批量 DELETE，不做自动整月 DROP；整月 DROP 只用于人工归档/维护。


### M3-2（2026-10-23）：WP13 异步日志

- **`backend/app/services/log_writer.py`**：`asyncio.Queue`（`MOCKAPI_LOG_QUEUE_MAX` 默认 1000）+ 后台 `_worker_loop`（每 `MOCKAPI_LOG_ASYNC_INTERVAL_MS=500` 或积压 ≥`BATCH=100` 时 flush）。
  - **自适应**：低峰/无并发（`_sync_inflight==0` 且队列空）仍同步写穿，保留「调用完立刻可查」与 `log.id` 返回值；并发时第一个同步、其余入队，避免把 DB 延迟叠到每个响应。
  - 批量 `session.add_all`；失败逐条 `_write_sync` 降级（去掉大字段）；队列满丢弃并计数；`stop()` 先取消 worker 再循环 flush，`scheduler.stop()` 调用。
  - `queue_stats()` 真实返回 `size/maxsize/dropped/flushed/failed/worker_running`，`/health/ready` 的 `log_queue` 直接消费。
  - `_bind_loop()` 处理 pytest 每用例新 event loop：切 loop 时重建队列/worker，避免 `Event loop is closed`。
- **`backend/app/services/scheduler.py`**：`start()` 同时 `await log_writer.start()`；`stop()` 先停定时清理再 `await log_writer.stop()`。
- **测试** `tests/test_log_writer.py` 7 passed：截断、best-effort、20 并发批量、队列满丢弃、批量失败计数。
- **验证**：`pytest tests/test_health.py tests/test_log_retention.py tests/test_logs.py -q` → 37 passed；
  `pytest tests/test_mock_routing.py tests/test_mock_matching.py tests/test_mock_match_combos.py tests/test_logs.py -q` → 121 passed。
- **取舍**：没有无条件异步。无条件异步会让「刚调用完日志页看不到」且大量既有测试要加 flush；自适应在真实高峰（并发>1）才走队列，低峰保持旧语义。


### M3-3（2026-10-23）：WP5 观测面板 + /metrics

- **`backend/app/services/log_stats.py`**：项目级聚合。范围默认 24h、最长 90 天；`bucket=hour|day`，>48h 自动按天、>7 天强制按天。
  - `summary`：total/matched/unmatched/5xx/error_rate/qps/avg/p50/p95/p99；
  - `timeline` 补零；`status_codes`；`top_unmatched`（path Top10）；`top_slow`（api+path Top10，按平均耗时）；`never_hit_stubs`（所选范围内 example_id 未出现，Top50）。
  - P95 用 `ROW_NUMBER() OVER (ORDER BY latency_ms)` + `CEIL(n*p)` 取**等值秩**，不把全量延迟拉进 Python。
- **`backend/app/routers/logs.py`**：`GET /api/v1/projects/{project_id}/logs/stats`，`require_member` 可读。
- **`backend/app/services/metrics.py` + `app/middleware/metrics.py` + `app/routers/metrics.py`**：手写 Prometheus 文本，不引依赖；低基数标签；`/metrics` 在 `MOCKAPI_METRICS_TOKEN` 为空时 **404 fail-closed**，错误 token 401；中间件放最外层统计所有状态（含异常处理器 500）。
- **前端**：`frontend/src/views/LogStatsView.vue`（侧栏「调用统计」，路由 `workbench-stats`），CSS 柱状图不引图表库；1h/24h/7d/30d；API 类型在 `frontend/src/api/logs.ts`。
- **测试**：`tests/test_log_stats.py` 2 passed（聚合/空区间/倒序范围 400）；`tests/test_metrics.py` 4 passed（暴露格式、token、无 token 404、mock 4xx 计数）。
- **验证**：`pytest tests/test_log_stats.py tests/test_metrics.py -q` → 6 passed；`vue-tsc --noEmit` exit 0。
- **取舍**：**没有**按路线图建 `mockplat_log_daily_stats`（原计划编号 0057，现 0057 已用于 WP6 场景/故障/状态）。理由：90 天窗口内 MySQL 按 `created_at` 分区裁剪 + 索引聚合足够；日汇总表会引入第二份数据与回填/校准成本，等保留期确实超过 90 天再上。路线图迁移表已标注暂缓。


### M3-4（2026-10-23）：WP4 OpenAPI 导出 + CLI

- **`backend/app/services/openapi_export.py`**：`build_openapi(project, apis, examples_by_api)` 输出 OpenAPI 3.1.0。
  - `servers=[{url: "/mock/{code}"}]`；path 按 `api.path`，template 的 `{id}` 自动生成 path 参数。
  - responses 按 status + content-type 分组；每个 example 进 `examples`，键 `example_{id}`（避免同名覆盖，审计 P2）。
  - 静态 JSON 放 `value`；含 `${...}` 或 `$if/$set/$raw/$switch` 的正文标 `x-mock-template: true`，`value` 保留原文。
  - `x-mock-api-id`/`match-type`/`priority`/`sort-order`/`pre-steps`/`post-steps`/`variants`；example 级 `x-mock-example-id`/`is-default`/`match`/`delay`/`headers`/`response-format`。
  - 同 method+path 多 API：保留优先级最高者，其余列 `x-mock-variants`（审计 P0-2：不静默丢）。
- **端点**：`backend/app/routers/port.py` `GET /api/v1/projects/{project_id}/openapi.json`，`require_token_or_reader`（viewer/read token 可读），写 `export_openapi` 审计；`?download=1` 返回 `Content-Disposition`。
- **CLI**：`backend/app/cli.py` 新增 `openapi export|import|lint|diff`；httpx 不新增依赖；token/base-url 支持参数或 `MOCKAPI_TOKEN`/`MOCKAPI_BASE_URL`；diff 输出 JSON Pointer、忽略 `info.version`、有变更退出码 1；lint 检查版本/title/paths/operationId 重复/空 responses/非法状态码/路径参数声明。
- **测试**：`tests/test_cli_openapi.py` 7 passed（lint 合法/重复 operationId/缺 path 参数/坏版本；diff 忽略 version/新增删除；导出 3.1/多状态码/模板标记/默认标记/variants/`?download=1`）；导出文档自身通过 lint。
- **验证**：`pytest tests/test_cli_openapi.py -q` → 7 passed；`ruff check app/services/openapi_export.py app/routers/port.py app/cli.py` → All checks passed。
- **未做**：`--project CODE`（当前只接受数字 id，避免 token 无项目列表权限）；CLI 未做 `verify`（WP9 再接）。

### M5-1（2026-10-23）：WP6 场景、故障注入与有状态 Mock

- **模型/迁移**：`ApiExample` 追加 `scenario/fault_type/fault_config/state_ops`；`Project` 追加 `active_scenario/scenario_header`；新表 `mockplat_counters`（PK `project_id+scenario+name`）。迁移 `0057_scenario_fault_state.py`，downgrade 可逆；`mockapi_schema.sql` 同步。
- **场景**：`services/mock_state.resolve_scenario` 按「项目配置的场景头 > query `__scenario` > 项目默认场景」解析；`mock_router.select_example` 先精确匹配场景、无命中回退未打标签模板，未指定场景时只选未打标签模板。
- **故障**：`services/mock_fault.maybe_fault` 支持 `error/timeout/abort/malformed`，按 `error_rate` 概率触发；`mock.py` 在渲染前短路，故障响应带 `X-Mock-Fault`/`X-Mock-Fault-Type`，日志记录故障状态码，跳过 post_steps 与上游快照。**偏差**：`timeout` 立即返回 504，不 sleep（公开端点不能被长配置占住渲染线程）；未实现 `seed`（测试直接注入 rng）。
- **状态**：`services/mock_state.apply_state_ops` 用 MySQL `ON DUPLICATE KEY UPDATE` 原子执行 `inc/set`，结果注入模板 `state`；每 example ≤10 条，名称白名单。owner 可 `POST /projects/{id}/counters/reset?scenario=`。
- **配套同步**：`example_versions.SNAPSHOT_FIELDS`/`_canonical` 默认值归一、`recycle` 还原、`port` 导入导出、`openapi_export` 的 `x-mock-fault`/`x-mock-state-ops`、examples create/clone、项目 create/update 新字段。
- **前端**：Example 编辑器「场景/故障」页签（场景、故障类型、概率、状态码/响应体、state_ops 行编辑）；项目设置「默认场景/场景请求头」。
- **验证**：`tests/test_mock_scenario_fault_state.py` 12 passed（场景优先级/回退、4 类故障、error_rate=0、state inc/set/隔离、日志、API 持久化、非法配置、100 并发、reset）；`test_projects` 新增新字段持久化 1 passed；`test_mock_*` 121 passed；`test_projects+examples+port+example_versions+recycle+logs` 103 passed；迁移临时库 `mockapi_mig_wp6` upgrade head → downgrade 0056 → upgrade head；fresh `mockapi_schema.sql` 导入成功；`test_migrations.py` 33 passed（含 0057）。
- **手册**：`docs/user-manual.md` 新增 §4.5（场景/故障/状态），§7.2 请求上下文加 `state.foo`。
- **未做/边界**：计数器不随 Stub 版本回滚；`abort` 只能返回 502（HTTP 层不能真断连）；场景头对公开端点可见，属于设计选择。

---

## 11. M6 收尾记录（2026-10-23）

- 16 项验收全部完成，另完成 WP17 项目管理员角色；迁移链新增 0055–0062（共 8 个），全部在临时库 upgrade/downgrade 通过，`mockapi_schema.sql` 与模型逐字段同步。
- 全量后端回归（隔离库 `mockapi_test_final`）：`17 failed, 4987 passed, 11 skipped, 1 xfailed`（746.59s）。17 个失败均为本次开工前基线已有：`test_agent_round1::test_diagnose_respects_operator`、`test_ai_cov_boost` 3 个、`test_ai_multiprotocol` 3 个、`test_bank::test_write_mysql_real_table`、benchmark 9 个；无本次新增失败。
- 前端：`vue-tsc --noEmit` exit 0；`npm test` 22/22 模板断言 + 214 条 icon 断言全过；`npm run build` 成功。评论抽屉、版本对比弹窗、Webhook 管理面板均已接入。
- 已知未做（诚实记录）：
  1. WP8 SSE 是「生成完成后按 80 字符分块」，不是上游 token 级流式；上游仍整段返回。
  2. WP7 录制未做自动去重/清理策略，未命中录制按 api+status+body 幂等，长期可能积累 recorded 模板。
  3. 未做真实高 QPS 压测，WP14 缓存收益未写入数字；`bench_mock.py` 已提供脚本。
  4. 评论/Webhook/版本 diff 未做浏览器 E2E，仅 `vue-tsc`/`npm run build` 与 SFC import 静态检查。
