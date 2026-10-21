# 上游响应引用（upstream response reference）设计规格 v1

> 2026-10-21。用户主诉：接口 A 每次随机生成，B 的数据/判断依赖 A，但 B 拿不到
> “用户实际调用到的那一条 A 响应”，`$if` 无法判断。本规格新增一条
> **A 响应快照 → B 引用** 的通道。

## 1. 目标与非目标

**目标**

- A 的**真实响应**（渲染成功的那一份）按项目 + 会话留存 30 分钟，B 可在模板表达式、
  `$if`/`$switch` 条件、前置步骤 SQL 里按 **api_id / example_id** 直接引用。
- 不引入“别名”概念；引用写 id。
- B 可以不依赖 A（缺失上游时是 Undefined，`default()`/`$else` 可兜底）。
- 调用日志能看到“B 这次用了哪条 A 快照”。

**非目标**

- 不做跨项目引用；不做持久化归档（TTL 30 分钟）；不记录二进制/资源响应体。
- 不做动态 id（`upstream.api[some_var]` 不保证可用；按字面量 id 扫描加载）。
- 不做“A 被 B 引用”的反向依赖图。

## 2. 引用语法

模板（`${...}` 表达式、`$if`/`$switch` 条件、`$set`）：

```
${upstream.api[12].body.order_id}        # API 12 最近一次成功响应的 body 字段
${upstream.api.12.body.order_id}         # 点号形态同样支持
${upstream.api[12].status}               # HTTP 状态码
${upstream.example[9].body.order_id}     # 模板（example）9 最近一次成功响应
${upstream.api[12].example_id}           # 该快照来自哪个 example
${upstream.api[12].snapshot_id}          # 快照 id（排障用）
```

- `body` 是响应体解析后的对象（JSON 可解析时）；不可解析时是截断后的文本。
- 缺失（该 id 在 TTL 内没有成功响应）→ **chainable Undefined**：
  - `default(upstream.api[12].body.x, 'fallback')` / `| default('fallback')` 可兜底
  - `upstream.api[12] is defined` → `False`
  - 直接渲染未兜底的未定义值仍会**大声报错**（沿用现有 `undefined_variable` 文案）
- 模板里出现 `upstream.` 引用但整条链路没加载到数据时，行为同上（Undefined），
  不 500。

前置步骤 SQL（`:upstream.` 绑定）：

```sql
SELECT * FROM orders WHERE id = :upstream.api.12.body.order_id
SELECT * FROM orders WHERE status = :upstream.api.12.status
SELECT * FROM t WHERE x = :upstream.example.9.body.some_field
```

- 缺失或非标量 → **该步失败并点名占位符**。表现分两条链路：
  - Mock 真实调用：对外是既有的 **500 + `pre_steps_failed`**（脱敏，与其它前置
    步骤失败同一条出口），完整占位符与原因记在调用日志的 `steps_detail`；
  - 数据银行「试运行」：**400 直出**点名（试运行没有上游上下文）。
  步骤可设 `"required": false` + `"fallback"` 兜底。
- 数据银行「试运行」没有上游上下文：含 `:upstream.` 的 SQL 在试运行时明确 400，
  文案说明“仅 Mock 真实调用可绑定”，不把占位符丢给驱动换语法错误。

## 3. 会话（session）

- 请求头 `X-Mock-Session`（大小写不敏感），合法值：`[A-Za-z0-9._:-]{1,64}`。
- 传了：A 的快照按该 session 隔离；B 只读本 session。
- 没传（或值非法，非法值按没传处理并打 warning）：快照记 `session_key=''`；
  B 没传 session 时取**项目内最近一次**（可跨会话），用于“先估计最近一次 A”。
- 会话 key **不是鉴权**：它只做关联；响应头不回显；调用日志的
  `request_headers` 里该头在落库前被掩码成 `***`（项目成员可见日志，
  原值会变成"可伪造他人会话快照"的投毒入口）。
- **值区分大小写**：`session_key` 列用 `utf8mb4_bin`（库默认
  `utf8mb4_unicode_ci` 会把 `ABC`/`abc` 合成同一会话，审计 G-1 实测）。
- A、B 并行调用时 B 可能看不到 A —— 这是调用顺序问题，文档写明。

## 4. 存储

新表 `mockplat_upstream_snapshots`：

| 列 | 类型 | 说明 |
|---|---|---|
| id | BIGINT PK AI | 快照 id |
| project_id | INT NOT NULL | 项目隔离 |
| session_key | VARCHAR(64) NOT NULL DEFAULT '' | 空串 = 未带 session |
| api_id | INT NOT NULL | 来源 API |
| example_id | INT NOT NULL | 来源模板 |
| status_code | INT NOT NULL | 真实响应状态 |
| body | MEDIUMTEXT NULL | 响应体，UTF-8 截断 32KB |
| updated_at | DATETIME(6) NOT NULL | 微秒精度（秒精度下同秒多行"最近一次"不确定）；upsert 时刷新 |

- 唯一键 `uq_upstream_snapshots_scope (project_id, session_key, api_id, example_id)`
- 查询索引：带会话 `(project_id, session_key, api_id, updated_at)`；
  无会话回落 `(project_id, api_id, updated_at)` / `(project_id, example_id, updated_at)`；
  清理 `(project_id, updated_at)`
- 每个项目最多 5000 行（超限按 `updated_at` 淘汰最旧），防免认证端点被
  调用方控制的 session 值刷爆库
- 单次请求最多加载 64 个不同引用（防"引用 1000 个 api"的模板让每次请求
  加载 32MB 进渲染子进程）；超出部分按缺失处理（Undefined，可 default 兜底）
- TTL：读取时 `updated_at >= now-30min`；写入时按项目 60s 节流清理过期行。
- 只记录：**渲染成功且前置/后置均成功**、非资源（asset）响应。
- 写入是 best-effort：失败只 warning，绝不影响 mock 响应。

## 5. 运行时数据形态（跨进程可传）

`binds["upstream"]` / `_ctx_payload["upstream"]` 均为普通 dict：

```python
{
  "api":     {12: {"status": 200, "body": {...} | "text", "api_id": 12,
                   "example_id": 9, "snapshot_id": 5, "at": "2026-10-21T07:30:00+00:00"}},
  "example": {9:  {...同上...}},
}
```

`template/context.py::build_default_context(..., upstream=None)` 负责包成
`_UpstreamMap`（缺失 id 返回 chainable Undefined），渲染子进程重建 ctx 时同样生效。

## 6. 可观测性

- 成功响应新增头 `X-Mock-Upstream: api:12#5,example:9#5`（仅当本次实际加载到快照）。
- `request_logs` 新增 JSON 列 `upstream_refs`：
  `[{"kind": "api", "id": 12, "snapshot_id": 5, "at": "..."}]`
  （不含 session_key）。`GET /logs/{id}` 详情返回该字段；前端日志详情展示。
- 试一试抽屉展示 `X-Mock-Upstream`（解析响应头即可）。

## 7. 代码落点

| 文件 | 改动 |
|---|---|
| `models/upstream_snapshot.py` | 新模型 |
| `models/request_log.py` | `upstream_refs` JSON 列 |
| `models/__init__.py` | 导出 |
| `alembic/versions/0053_upstream_snapshots.py` | 建表 + 加列（可逆） |
| `mockapi_schema.sql` | 同步 DDL |
| `services/upstream_snapshots.py` | session 归一、引用扫描、加载、写入、清理、header/meta 格式化 |
| `template/context.py` | `upstream` 命名空间 + chainable Undefined |
| `routers/mock.py` | 读取 session、扫描模板/SQL 引用、加载、注入 binds/ctx、记录、响应头、日志字段 |
| `services/log_writer.py` | `upstream_refs` 参数 |
| `schemas/log.py` | `LogDetail.upstream_refs` 归一 |
| `services/step_runner.py` | `:upstream.*` 绑定与 400 文案 |
| `routers/bank.py` | 试运行占位检测包含 `:upstream.` |
| 前端 `TryRunner.vue` / `LogDetailDrawer.vue` | 展示 |
| `docs/user-manual.md` | 新章节（7.9b） |
| `services/ai_knowledge.py` / `template/manual.py` | 知识条目 |

## 8. 验收（DoD 三关）

- 单测：会话隔离/回落、TTL 失效、32KB 截断、跨项目隔离、非法 session、缺失兜底、
  api vs example、SQL 绑定、日志字段、资源响应不记录、best-effort 不打断响应。
- 迁移：临时库 upgrade/downgrade 试跑；`mockapi_schema.sql` 与模型逐字段一致。
- 前端 `vue-tsc --noEmit` 干净。
- 手册与 AI 知识条目同步。
- 对抗审计：安全（免认证写入放大、跨项目/跨会话泄露、header 注入、SQL 注入面）、
  语义（缺失语义、并发覆盖）、兼容（存量请求零变化）。

## 9. 对抗审计与边界测试修复记录（2026-10-21）

首版实现经独立 challenger 审计 + 测试工程师 59 条边界用例，发现并修复：

| 编号 | 问题 | 修复 |
|---|---|---|
| B-1（阻塞） | `_ChainUndefined` 只继承 `StrictUndefined`，容器内（`[x]|string`）把 `Undefined` 静默写进响应体，绕过既有 `_LoudUndefined` 防线 | 补 `__repr__` 抛错；回归用例断言容器内也抛 |
| S-1（严重） | `X-Mock-Session` 原样落进 `request_logs.request_headers`，与"日志不回显"声明矛盾，且可被用于伪造他人会话快照 | `log_writer` 落库前掩码成 `***`（模板渲染仍用原值） |
| S-2（严重） | 免认证端点写放大无上限；清理 DELETE 全表扫描；无 session 回落路径索引前缀断裂 → 全项目扫描 + filesort | 每项目 5000 行上限、新增 3 条索引（无 session 两条 + 清理一条）、清理走 `(project_id, updated_at)` |
| S-3（严重） | `updated_at` 秒精度，同秒多行时"最近一次"取到最旧 | `DATETIME(6)` + `ORDER BY updated_at DESC, id DESC` |
| B2/B3（阻塞） | 并发首写撞唯一键 → `rollback()` 把请求 session 已加载对象 expire → `MissingGreenlet` → 500 | MySQL 原子 `INSERT ... ON DUPLICATE KEY UPDATE`；快照记录移到响应构造完成后（此后无 ORM 读取） |
| G1 | NULL body 渲染成字面量 `None` | `_parse_body(None)` 归一空串 |
| G2 | 11 位点号 id 被截成前 10 位，可能借用别人的快照 | 扫描正则加 `(?![0-9])` 右边界 |
| G3 | 项目级同名响应头可冒充 `X-Mock-Upstream` | 响应构造前按大小写不敏感剥离 |
| G1'（CORS） | `X-Mock-Upstream` 未加入 `expose_headers`，跨域部署时抽屉不显示 | 加入 CORS 暴露头 |
| G-4 | 规格写"缺失 → 400"，mock 端点实际是 500 脱敏 | 规格/手册改为双链路口径；测试改为无条件断言 500 |
| G-5 | 缺迁移可逆 / 资源不记录 / best-effort 回归 | 新增 `test_0053_..._reversible_mysql` 与三条端到端回归 |

复跑证据：功能测试 26 passed；SQL 绑定 16 passed；测试工程师 59 条边界用例 59 passed；
干净工作树全量回归 632 passed（唯一失败 `test_write_mysql_real_table` 是硬编码库名的
环境依赖，非本次改动）；迁移临时库 upgrade→downgrade→upgrade 通过；`vue-tsc` 干净。

### 9.1 第二轮（第 10 轮审计 + R2 边界测试）修复

| 编号 | 问题 | 修复 |
|---|---|---|
| B-1（阻塞） | 每项目 5000 行上限**从未生效**：① ORM DELETE 默认 `synchronize_session=auto`，把 identity map 里 naive 的 `updated_at` 与 aware cutoff 比较 → TypeError；② `Delete` 不支持 `order_by/limit` → AttributeError。两处都被 `_maybe_cleanup` 吞成 warning | 新增 `UTCDateTime6`（只替换 `load_dialect_impl`，保留 aware 绑定/结果处理）；DELETE 显式 `synchronize_session=False`；淘汰改为"先查最旧 id 再按 id 删" |
| S-1（严重） | `load_snapshots` 失败 → `rollback()` expire ORM 对象 → 后续访问 MissingGreenlet → 500 且调用日志丢失 | 改用 `session.begin_nested()` SAVEPOINT 只回滚失败语句；日志参数提前取局部标量 |
| S-2（严重） | CORS 只补了 expose，`allow_headers` 缺 `X-Mock-Session` → 跨域预检 400，会话头发不出去 | `allow_headers` 加 `X-Mock-Session`，补 OPTIONS 预检回归 |
| D3（严重） | 响应头模板 `${upstream...}` 不渲染、静默发原文 | `_HEADER_KNOWN_NS` 加 `upstream`，函数识别正则支持 `[` 形态 |
| G-1 | 会话值大小写不敏感（库默认 `utf8mb4_unicode_ci`），ABC/abc 合并 | `session_key` 列改 `utf8mb4_bin`（模型/迁移/schema.sql 三处同步） |
| G-2 | 字面量文本里的 `upstream.api[1]` 误加载/误发头/误记日志 | 新增 `refs_from_template`（只扫 `${...}` 与 `$` 指令值）与占位符感知的 `refs_from_any` |
| G-3 | 单请求引用数无上限（1000 引用 → 32MB payload） | `MAX_REFS_PER_REQUEST=64` |
| G-6 | 16MB 病态模板扫描 277ms，阻塞事件循环 | `MAX_SCAN_CHARS=1MB` + 60s 节流 warning |
| G-4 | `$if`/过滤器里的未定义文案指向 `upper`/`paid` 等错误目标 | `friendly_undefined_error` 识别 upstream 引用并点名 + 给 default() 出路 |
| N-3 | `upstream.api[0]` / `[012]` 被扫描成无意义 id | 扫描 id 收紧为正整数（无前导零） |
| N-5 | 模型无 `server_default`，与迁移/schema DDL 漂移 | 模型补 `server_default CURRENT_TIMESTAMP(6)` |
| N-2 | 前端丢弃 `snapshot_id:null` 条目，与后端归一不一致 | 前端保留该条并显示「快照 —」 |

### 9.2 第三轮（第 11 轮审计）修复

| 编号 | 问题 | 修复 |
|---|---|---|
| B-1（阻塞） | 扫描工作量随模板长度线性放大：`max_work=64*len`，100KB 病态模板 505ms、1MB 4446ms，冻结事件循环 | `MAX_SCAN_WORK=1_000_000` 固定上限（超出 truncated + warning） |
| B-2（阻塞） | `load_snapshots` 用 `IN (...)+ORDER BY` 拉回同一 api 的全部 session 行（5000 行/165MB/1s） | 改为每个 id `LIMIT 1`（N≤64，走 `(project_id[, session_key], api_id, updated_at)` 索引）；兼容 MySQL 5.7（不用窗口函数） |
| S-1（严重） | JSON 转义双引号的下标形态 `{"v":"${upstream[\"api\"][1]...}"}` 扫不到 → 漏加载 → 500 | 改为在 `json.loads` 后的 **JSON 树**上扫描（转义由解析器还原） |
| G-1 | `$then/$else/$raw` 的普通字符串被整段当表达式扫 → 误加载/误发头 | JSON 树扫描：只有 `$if`/`$set` 的值按裸表达式扫；其它字符串只扫 `${...}` |
| G-2 | `upstream['api'][012]` / `[0]` 仍被扫成 id | 第三形态也收紧为正整数 |
| G-3 | >1MB 模板截断后 `json.loads` 失败 → 前 1MB 的 `$if` 裸引用也丢 | 手册写明"超限后 `$` 指令裸引用不加载"（占位符仍扫前 1MB） |
| G-4 | `friendly_undefined_error` 把含 upstream 的所有未定义都归因"快照缺失" | 文案改为"快照缺失**或字段名写错**"，token 带完整字段路径 |
| G-5 | 后端 `_HEADER_FN_CALL_RE` 支持 `[` 后，前端 `varTokens` 对 `request['method']` 判 unknown | 前端对全部已知命名空间支持 `[` 形态 |
| O-2 | AI 知识条目缺 64/1MB/5000 上限 | 补一句 |

### 9.3 第四轮（第 11 轮审计续）修复

| 编号 | 问题 | 修复 |
|---|---|---|
| B-3（阻塞） | 响应头扫描按头逐个给 1M 工作预算、无条数/长度/总预算：1000×1KB 病态头 17.5s | `refs_from_any` 限制前 64 条、单值 ≤64KB、全部头共享一个 `MAX_SCAN_WORK` 工作量预算；`_header_render_plan` 单条扫描改固定 1M（原 `64*len`） |
| B-4（阻塞） | JSON 正文逐字符串各 1M 预算：900×1KB 病态 JSON 16s | `refs_from_placeholders` 接受共享 `budget`；`refs_from_template` / `_refs_from_json_node` 整次请求共用一个 `MAX_SCAN_WORK` 预算，耗尽即停 + 节流 warning |
| G-6 | 共享预算被"含 upstream 但没有 `${}`"的纯文本吃掉，后面的真引用静默漏加载 | `refs_from_placeholders` 先判 `"${" not in text` 直接返回（不消耗预算） |
| G-7 | 完整 `json.loads` 不设长度闸：15MB/3M 节点 JSON 实测 1035ms | `refs_from_template` 对 `len > MAX_SCAN_CHARS` 的模板**不解析**，只扫前 1MB 占位符；≤1MB 的 JSON 加 `MAX_JSON_NODES=2M` 遍历预算 |

### 9.4 第 12 轮（收敛轮 1）修复

| 编号 | 问题 | 修复 |
|---|---|---|
| P2-1 | 分批清理把 5000 行硬上限降级为软上限：持续流入 >2000 行/分钟时表无界增长（45s 实测 10634 行） | `cleanup_expired` 改为**时间预算内循环批删**（`CLEANUP_TIME_BUDGET_S=0.12`，每批 2000）：120ms 预算约删 8k 行/次（2 万行需 2-3 次）；预算用尽才留到下一分钟 |
| P3-1 | 文档未同步分批机制 | 手册/规格同步"120ms 预算内循环、剩余下一分钟" |
| P3-2 | 删项目不级联清快照 → 永久孤儿行 | `cascade_delete_projects` 显式删除该项目的快照 |
| P3-3 | `format_refs_header` 可能发 `api:12#None` | snapshot_id 为 None 时跳过该条 |
| P3-4 | 清理失败后 60s 内不重试 | 失败时清掉节流时间戳，下一个请求立即重试 |
| P3-5 | 测试只断言"分批"，未断言"收敛到 cap" | 新增 `test_cleanup_converges_to_cap_in_one_call`（300 行/cap=10/一次调用压回） |

### 9.5 第 13 轮（收敛轮 1 后续）修复

| 编号 | 问题 | 修复 |
|---|---|---|
| P3-1 | 清理 SELECT→DELETE 竞态：两步之间被 upsert 刷新的行会被当过期/最旧删掉 | 过期 DELETE 加 `updated_at < cutoff`；cap DELETE 加选中行的 `updated_at <= max_ts` 上界 |
| P3-2 | 手册"随后压回"在超过清理能力时过承诺 | 改为"持续写入超过清理能力（约 130 req/s）时暂时高于上限，降速后压回" |
| P3-3 | 文档称 2 万行一次压回，实测需 2 次 | 改为"120ms 预算约删 8k 行/次" |
| P3-4 | AI 知识条目未同步清理机制 | 补一句 |

### 9.6 第 14 轮（扫描架构改造，0054）

**根因**：0053 首版在每个 mock 请求里扫描模板正文/响应头/步骤 SQL，扫描是免认证
热路径上的 CPU 放大源；第 13 轮审计连续报 P2（0.8MB 模板 23ms、20×256KB SQL
531ms、64×64KB 头 300ms+），且时间预算会"截断引用 → 快照存在却 500"。

**改造**：
- `mockplat_api_examples.upstream_refs` / `mockplat_bank_operations.upstream_refs`
  JSON 列（迁移 0054，可逆；存量行 best-effort 回填）。
- ORM `before_insert/before_update` 事件在**保存时**扫描并写入列；空集写 `[]`，
  NULL 仅表示"0054 之前的存量行"。
- 运行时 `mock.py` / `collect_step_refs` 只读列；NULL 行回退扫描一次并回写。
- 运行时不再有模板/响应头/SQL 扫描预算与时限，从根上消除"截断导致 500"。
- 保留的扫描工具（`refs_from_template` 等）只服务于保存/回填，不在请求路径。
