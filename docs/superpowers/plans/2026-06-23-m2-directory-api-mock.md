# Mock API Platform M2 — Directory + API + Mock Routing Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:executing-plans / subagent-driven-development。沿用 M1 的 TDD 节奏：先写测试 → 实现 → 跑通 → commit。

**Goal:** 在 M1 (用户 + 项目) 基础上，新增目录树、API、Example 数据模型与 CRUD，加上 Mock 引擎的"路径匹配 + Example 选择 + 静态响应返回"链路。模板渲染留到 M3，但接口已经能根据 method+path 精确/模板/正则匹配，返回 example 配置的 status/headers/body。

**Reference Spec：** `docs/superpowers/specs/2026-06-23-mockapi-v1-design.md` §2、§3、§5.4-5.7、§5.8（日志）

---

## File Structure（M2 新增）

```
backend/app/
  models/
    directory.py          # Directory ORM
    api.py                # Api ORM
    example.py            # ApiExample ORM
    request_log.py        # RequestLog ORM
  schemas/
    directory.py
    api.py
    example.py
    log.py
  routers/
    directories.py        # 目录 CRUD
    apis.py               # API CRUD + batch-move
    examples.py           # Example CRUD
    tree.py               # GET /projects/{id}/tree
    logs.py               # 调用日志查询/清理
    mock.py               # Mock 引擎入口（最低优先级捕获 /{project_code}/...）
  services/
    mock_router.py        # 路径匹配 + Example 选择
    log_writer.py         # 请求日志异步写入器
backend/alembic/versions/
  0002_m2_directory_api_example_log.py
backend/tests/
  test_models_directory.py
  test_models_api.py
  test_models_example.py
  test_directories.py
  test_apis.py
  test_examples.py
  test_tree.py
  test_mock_matching.py
  test_mock_routing.py
  test_logs.py
```

前端 M2 暂不动；M2 后再补 H 组（目录树/接口编辑器）。

---

## Task Group A — Directory ORM + CRUD

| Task | Endpoint / 内容 |
|------|-----------------|
| A1 | Directory ORM 模型 + migration 0002 (directories 表) |
| A2 | GET /api/v1/projects/{id}/directories（成员可读）|
| A3 | POST /api/v1/projects/{id}/directories |
| A4 | PUT /api/v1/directories/{id}（改名 / 改 parent_id） |
| A5 | DELETE /api/v1/directories/{id}（级联删除子目录与下属 API/Example）|

约束：
- `parent_id=0` 表示根目录；级联删时遍历整棵子树
- 同一 parent 下 name 不能重复（业务校验，返回 409）
- 移动 parent 时校验目标 parent 仍在同一 project 内

---

## Task Group B — API ORM + CRUD

| Task | Endpoint / 内容 |
|------|-----------------|
| B1 | Api ORM 模型（method/path/match_type/priority/directory_id）|
| B2 | POST /api/v1/projects/{id}/apis（成员）|
| B3 | GET /api/v1/projects/{id}/apis（分页 + 搜索）|
| B4 | GET /api/v1/apis/{id}（含 example 列表概要）|
| B5 | PUT /api/v1/apis/{id}（含改 directory_id）|
| B6 | DELETE /api/v1/apis/{id} |
| B7 | POST /api/v1/projects/{id}/apis/batch-move |

校验：
- `method` 必须是 GET/POST/PUT/DELETE/PATCH/HEAD/OPTIONS 之一
- `path` 以 `/` 开头
- `match_type ∈ {exact, template, regex}`，`regex` 必须能成功编译
- 同 project 下 (method, path, match_type) 组合允许重复（用户用 priority 解决冲突）

---

## Task Group C — Example ORM + CRUD

| Task | Endpoint / 内容 |
|------|-----------------|
| C1 | ApiExample ORM 模型 |
| C2 | GET /api/v1/apis/{id}/examples |
| C3 | POST /api/v1/apis/{id}/examples |
| C4 | PUT /api/v1/examples/{id} |
| C5 | DELETE /api/v1/examples/{id} |

约束：
- 单个 API 下最多 1 个 `is_default=true` 的 example（设置新 default 时其它自动取消）
- `match_headers` / `match_query` 都是 JSON 字典（key 大小写不敏感由匹配引擎统一处理）
- `status_code ∈ [100, 599]`

---

## Task Group D — Project Tree 接口

| Task | Endpoint / 内容 |
|------|-----------------|
| D1 | GET /api/v1/projects/{id}/tree → 树状结构（directories 树嵌套 + 每个目录的 API 列表）|

一次查 directories + apis，内存里拼成 tree。

---

## Task Group E — Mock 路径匹配引擎（services/mock_router.py）

| Task | 内容 |
|------|------|
| E1 | exact 匹配实现 + 单元测试 |
| E2 | template 匹配（`/orders/{id}`）+ path 参数提取 |
| E3 | regex 匹配 + 命名组提取 |
| E4 | 候选排序：match_type 优先级 → priority → 参数多少 → created_at |
| E5 | Example 选择：headers/query 匹配 → 默认 example → 404 |

核心 API：

```python
@dataclass
class MatchResult:
    api: Api
    example: ApiExample
    path_params: dict[str, str]
    matched_rule: str  # exact / template / regex


async def match_request(
    session,
    project_code: str,
    method: str,
    sub_path: str,
    headers: dict[str, str],
    query: dict[str, str],
) -> MatchResult | None: ...
```

---

## Task Group F — Mock 路由 + Request Log

| Task | 内容 |
|------|------|
| F1 | RequestLog ORM + migration |
| F2 | services/log_writer.py：基于 asyncio.Queue，后台协程批量 flush |
| F3 | routers/mock.py：在 FastAPI 上注册 `@app.api_route("/{project_code}/{sub_path:path}")`，最先注册，优先级低于 /api/v1 |
| F4 | mock 路由内执行：匹配 → 返回 example.status/headers/body 静态内容 → 入队日志 |
| F5 | 模板渲染留 placeholder（M3 实现），目前直接返回 body 字段原样字符串 |
| F6 | response_delay > 0 时 asyncio.sleep |
| F7 | render_failed/404 等异常路径也记录日志 |

---

## Task Group G — 调用日志接口

| Task | Endpoint |
|------|----------|
| G1 | GET /api/v1/projects/{id}/logs（method/path/status/时间区间 多条件筛选 + 分页）|
| G2 | GET /api/v1/logs/{id} |
| G3 | GET /api/v1/projects/{id}/logs/stats（条数 / 最早时间 / 占用大小估计）|
| G4 | DELETE /api/v1/projects/{id}/logs（按时间区间手动清理；owner 才能调） |

---

## Task Group H — 前端（M2 后续单独排）

暂不在本计划内执行；M2 后端落地后另开 H 组：
- 目录树 + 拖拽
- API 列表 / 编辑（method/path/匹配规则/优先级）
- Example tab + Monaco JSON 编辑器
- 调用日志页（筛选 + 查看详情 + 清理）

---

## 实施顺序

1. A: directories（最底层依赖）
2. B: apis
3. C: examples
4. D: tree（依赖 A/B/C，端到端验证）
5. E: matcher（纯函数，单测好做）
6. F: mock 路由 + 日志写入器
7. G: 日志查询接口

每完成一个 Task Group 立即 commit，遵循 M1 的 commit message 风格 `feat(M2-X): ...`。
