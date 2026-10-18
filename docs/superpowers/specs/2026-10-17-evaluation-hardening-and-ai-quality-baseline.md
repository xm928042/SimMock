# 求值层加固（2026-10-17）与 AI 质量线基线

> 状态：求值层加固**已完成并收口**；AI 生成质量线**未开始**（本文记录入口与已知存量）。
> 相关提交：`eab3240..` 之后 30+ 个 commit（详见 `git log`）。

## 1. 求值层加固：七版静态判据 → 进程隔离

### 1.1 问题

模板/正则/表达式都是**用户可控**的，而它们的成本可以全部落在**一次 C 调用**里
（`10**100000000` 302s、`"a"*1e9` 7.4s/1GB、`(a+)+$` 配 30 字符数十秒）。
这些调用**持有 GIL**，在事件循环线程里跑会冻住所有用户。

### 1.2 走过的弯路（必读）

静态判据连写七版，**每版都被下一轮审计用构造输入打穿**：

| 版本 | 判据 | 被什么打穿 |
|---|---|---|
| 1 | 分隔符启发式 | `(?:a+a)+`（分隔符落在变体字母表里） |
| 2 | 定长 body | `(?:(?=(?:a+)+$)a)+`（零宽断言藏炸弹） |
| 3 | 乘积预算 | `(?:a?){30}`（乘积 30，真实 2^30） |
| 4 | 变体数上界 | `(?:(?:a?){16}){2}`（内层代价不乘外层） |
| 5 | 结构 S | `a*a*a*b`（顺序重复重叠） |
| 6 | 序列 S2 | `a*aa*b`（必耗字符重置不查字母表） |
| 7 | （未及实施） | — |

**根因**：估算模型要对**输入空间**做论证，而它做不到。

### 1.3 最终架构

- `app/services/render_isolated.py`：模板渲染（body / 响应头批量 / lint / preview / try /
  validate）进 2 个常驻 spawn worker，硬超时 kill + 重建；**常驻 + ready 握手**。
- `app/services/regex_isolated.py`：用户正则求值（regex path / **template 生成的正则** /
  matches / capture search+finditer）进**独立** 2-worker 池；250ms 硬超时；**逐条回传**
  （一条病态不拖垮整批）；**运行时黑名单**（超时的 pattern TTL 300s 内直接拒，零 worker 占用）。
- **调用方必须离开事件循环**：`match_request` / `shadow_preview` / `split_captures` /
  `bank-jsonpath-test` 全部 `asyncio.to_thread` —— 子进程挡的是"无限卡死"，`conn.poll`
  是同步的，在 loop 里调仍会冻 250ms+。
- **静态判据只留在保存期**（快速反馈，可以误杀，不再承担安全职责）：
  `ensure_safe_regex` / `ensure_compilable_regex` / `_regex_trial_safe`；
  启动期 `audit_existing_regexes` 列出存量里被标记的规则。

### 1.4 收敛出的原则（比代码更重要）

1. **把"需要证明的性质"换成"不需要证明的机制"**：结构约束（长度/条数）一眼可验；
   子进程 kill 由内核保证；`to_thread` 一眼可验。凡需要"对输入空间论证"的修法都会漂。
2. **隔离"执行"之外还要隔离"等待"**：`conn.poll` 同步阻塞，必须离开 loop。
3. **派生可执行物**：漏的往往不是"用户写的正则"，而是"由用户输入**生成**的"——
   `match_type=template` 生成的正则就是第 25 轮才抓到的 P0。枚举所有"用户输入 → 编译/求值"的面。
4. **加约束要问两句**：① 新数据怎么进；② **存量怎么绕过它**（schema 只保护新数据）。
5. **拒绝要可观测**：保存期 400 + 改写方向；运行时拒绝打 **error** 级日志；启动期清单。

### 1.5 已知残留（诚实记录）

- `/template/preview` 的变量引用提取、`_walk_validate` 的 JSON 解析仍在父进程
  （有长度上限 1MB / 512KB，线性）。
- 超大文档的 capture 有界返回 `[]`（`finditer` 被 250ms 超时截断）。
- `regex_isolated` 的 `shutdown()` 未接 lifespan（仅测试调用）。
- **候选匹配仍是 N 次 IPC**：200 个候选 = 200 次 `regex_eval`（第 26 轮 P2-5，
  实测每轮 ~0.2ms，最坏 40ms，可接受；合并成一次批处理留待需要时做）。
- **`to_thread` 用的是默认执行器**：大小是 `min(32, cpu+4)`（本机 8 核 → **12**，
  不是 32）。12 个并发保存（32 条 capture 试跑）即可占满 ~8s，`/mock` 的
  `to_thread(_match_all)` 会排队 → 匿名端延迟尖峰。不冻 loop，只是排队；
  需要时再换专用有界池（第 26 轮 P2-4 / 第 27 轮 P2-3 修正数字）。
- **clone / restore 写入不过试跑**（第 27 轮 P3-9）：`apis.py::clone_api`、
  `examples.py::clone_example`、`recycle.py` 与 `audit.py` 的快照还原都直接
  复制已存数据。输入不是新用户输入，但会传播加固前落库的存量炸弹；
  运行时仍由子进程硬超时兜底。
- **孤儿自查在 Linux subreaper 场景会漏**（第 27 轮）：`getppid()==1` 在
  systemd/docker 里父进程可能被 subreaper 收养而不是 pid 1；此时靠管道 EOF
  兜底（正常关闭路径成立）。

### 1.6 第 26 轮审计修复（2026-10-17，本轮）

| 编号 | 问题（实测） | 修法 |
|---|---|---|
| P0-1 | `select_example` 同步调用，5 条存量 matches 炸弹一次请求冻 **6.51s** | `asyncio.to_thread` |
| P1-1 | bank 的 `capture_values`/`split_captures` 在 loop 里等子进程；`a*aa*b` 可直接存 | 全部 `to_thread`；create/update 补**试跑**（`validate_capture_regexes`） |
| P1-2 | 保存期试跑同步阻塞（~0.4s/条）；导入可带成百上千条 | 试跑 `to_thread`；导入设 60 条总量预算，超出退化为静态检查并写 `warnings` |
| P2-1 | 候选查询无 `ORDER BY`，截断哪 200 条不确定 | `order_by(Api.id.asc())`（早建优先，与 rank 口径一致） |
| P2-6 | 深嵌套 XML → `RecursionError` 裸 500 | 捕获后按文本处理 + warning |
| P3-1 | `[^/]` 在 3.13 解析成 `NOT_LITERAL`，试跑输入派生失效 | 补 `NOT_LITERAL` 分支 |
| P3-4 | 启动体检不看 template 相邻参数 | `validate_template_path` 纳入体检 |
| P3-5 | 覆盖预览**先截断再过滤**，第 201 条起永不告警 | 先过滤后截断 + 2s 扫描预算 + warning |
| P3-6 | 试跑 `p.start()` 的 `OSError` 裸 500 | 转中文 `ValueError` |
| P3-7 | 候选截断 warning 每请求一行（未认证热路径） | 同 (project, method) 60s 限流 |
| P3-8 | 子进程孤儿（父被 SIGKILL 后 `recv` 永久阻塞） | `poll(5s)` 超时自查 `getppid()==1` 退出 |
| P3-9 | `_release` 在锁外 put，池可能静默少一个 | 重读 `_free` 与 put 同一临界区（健康路径同改） |

回归：`test_operation_save_trials_capture_regex` / `test_operation_update_trials_capture_regex` /
`test_shadow_preview_scans_past_first_200` / `test_startup_audit_lists_adjacent_template_params`。
前两条做了变异验证（去掉保存期试跑 → 红）；后两条同样（改回先截断 → 红；去掉 template 分支 → 红）。

### 1.7 第 27 轮审计修复（2026-10-17，本轮）

| 编号 | 问题（实测） | 修法 |
|---|---|---|
| P1-1 | `match-test` 整块计算在 loop 里：5 条炸弹条件 → 事件循环停顿 **2339ms** | 整块 `to_thread`；examples 加 200 条上限 + 显式 `ORDER BY id` |
| P1-2 | 导入预算耗尽后 `trial=False` 静默降级：60 条平凡 + 5 条炸弹可全部落库，之后一次 match-test 冻 2.8s；examples 条数无上限 | 预算用尽**直接 400**（拆分导入）；`/mock` 与 match-test 的 example 求值也设 200 条上限 |
| P1-3 | `port.py` 的 regex path 试跑仍在 loop：4 个 regex 接口 → 停顿 508ms；2000 个外推 ~9 分钟 | `await asyncio.to_thread(validate_regex_path, ...)` |
| P2-1 | 覆盖预览截断只写服务端日志，前端把 `length` 当总数 | 响应头 `X-Shadow-Truncated`；前端读取并在确认框里明说"仅已扫描部分" |
| P2-2 | `_release` 把 shutdown 后旧一代的死 worker 塞回新池（`qsize=4 / _all_workers=2`，`shutdown()` 漏杀） | 归还前 `worker.alive()` 判据（崩溃 worker 仍走自愈分支） |
| P3-1 | `_CAPTURE_TRIAL_MAX=32` 硬上限：已有 33 条规则的操作连改名都存不了 | 超上限**降级静态 + warning**，不拒绝 |
| P3-2 | `trial=False` 时仍执行 10 条 matches 拒绝（导入无法拆分） | 随硬拒绝一起移除 `trial` 参数 |
| P3-3 | `validate_capture_regexes` 传 dict 静默全跳过 | 兼容 dict |
| P3-4 | 试跑 `p.start()` 只捕 `OSError`，spawn 的 `RuntimeError` 裸逃 500 | `except Exception` → 中文 `ValueError` |
| P3-5 | 限流表 `clear()` 会把刚写入的 key 清掉 | 淘汰最旧一条 |
| P3-6/7 | ORDER BY / XML 递归 / `NOT_LITERAL` 无守卫 | 三条测试（ORDER BY 那条钉的是"早建优先参与截断"语义） |
| P3-8 | `_ensure_pool` 不重置 `_shutting_down` → shutdown 后自愈永久禁用 | 重建时复位 |
| P3-10 | `_pattern_alphabet` 递归进取反类的排除集，稀释代表字符 | 取反分支选完字符后不再递归 |


### 1.8 第 28 轮审计修复（2026-10-17，本轮）

| 编号 | 问题（实测） | 修法 |
|---|---|---|
| B1/B2/B3 | examples 按 **id 升序**截前 200 且在选择之前：第 201 位的 default → `/mock` **406**；唯一命中模板被丢 → 选错；match-test 对目标给"对方更精确"的误导结论 | 新增 `load_match_examples`：`default 优先 + coalesce(sort_order,0) + created_at + id`，**SQL LIMIT**；match-test 强制把 target 纳入评估并返回 `candidates_truncated` |
| B4 | 上限只省 CPU：`.all()` 后切片，5000 条 examples → **21.3MB / 379ms**（匿名 `/mock`） | examples 与候选 API 都下推 `.limit(N+1)`（多取一条精确判截断） |
| B5 | examples 截断 warning 每请求一行 | 复用 `_warn_throttled`（60s/键） |
| B6 | `_MAX_MATCH_EXAMPLES` 两处各写一份；match-test 无截断标志 | 常量收敛到 `mock_router`，两处共用；响应加 `candidates_truncated` |
| G2 | `[^ab0/ _]` 六个候选全被排除 → 字母表 `[]` → 退回固定电池，`(?:(?:[^ab0/ _]?){16}){2}$` **通过试跑**（真实输入 >15s） | 候选全排除时扫可打印 ASCII，再退非 ASCII 代表字符 |
| D1 | 外部 SIGKILL/OOM 杀掉在途 worker（`broken=False`）→ 池永久缩到 0，之后每次求值等 4s 返回 `regex_busy`（静默降级） | 死亡也走自愈分支（`_shutting_down` 为真时不补建） |
| D3 | shutdown 前借出、重建后归还的**仍存活**旧代 worker 被塞进新池 | worker 带 `gen`；`shutdown()`/建池都 +1，代号不符即销毁 |
| C4 | regex path 试跑无总量预算：2000 个 regex 接口 ≈ 8-13 分钟（前端 60s 超时） | `_REGEX_PATH_TRIAL_BUDGET=60`，超限 400 拆分导入 |
| C2 | 导入时"请拆成多次保存或导入"文案自相矛盾（导入同一上限） | 改为"请拆成多个响应模板（再导入一次也过不了同一上限）" |
| E2 | CORS `expose_headers` 未含 `X-Shadow-Truncated`（跨域部署读不到 → 截断恒 false） | 加入 |
| E4 | 前端文案 `**` 按字面显示；两种截断原因都写成"时间上限" | 去掉 Markdown、统一说"已达扫描上限" |
| I1 | `validate_capture_regexes` 的 dict 分支没有静态检查，日志却称"其余只做静态检查" | dict 路径补 `ensure_compilable_regex` + `ensure_safe_regex` |
| A2 | 心跳测试假绿面：pattern 已在黑名单 / 池启动失败时，删掉 `to_thread` 也通过 | 用例开头 `_clear_poison()`，并断言总耗时 ≥1s（求值确实发生） |


### 1.9 第 29 轮审计修复（2026-10-17，本轮）

| 编号 | 问题（实测） | 修法 |
|---|---|---|
| #1 | `candidates_truncated` 后端有、前端零消费：真正的赢家落在截断外时 match-test 仍说"会命中"且无提示 | 前端类型 + `TryRunner` 映射 + 告警行（"只比较了前 200 条"） |
| #2 | 406 诊断路径仍 `.all()` 全量加载 examples（未认证热路径，与 B4 同类） | `.order_by(id).limit(200)` |
| #3 | `[^\w]` 的排除集是 **CATEGORY** 不是 LITERAL/RANGE → 派生出字母，`(?:(?:[^\w]?){16}){2}$` 通过试跑（真实输入 >1s） | 排除集识别 CATEGORY（`\w/\d/\s` 及取反类） |
| #4 | regex path 预算的**递减**无测试：删掉 `-= 1` 仍绿 | 新测试：预算 2 + 3 个 regex 接口 → 只试跑 2 个后 400 |
| #5 | `_release` 无锁读 `_generation`（旧代死 worker 可进新池）；并发自愈会超建到 3 | 锁内重读代号；追加前重算 `len(_all_workers) < REGEX_WORKERS` |
| #6 | LIMIT 后拿不到真实总数，告警却写"候选接口 201" | 文案改为"超过上限 N，只匹配前 N 条（实际条数未统计）" |
| #8 | `_warn_throttled` / 200-201 边界 / dict 静态检查无守卫 | 三条测试（均做变异验证） |
| #9 | `load_match_examples` docstring 说"保守估计"，实际是精确判定 | 改文案 |


### 1.10 第 30 轮审计修复（2026-10-17，本轮）

| 编号 | 问题（实测） | 修法 |
|---|---|---|
| C-1（高） | `[^\S]` 的排除集把 NOT_DIGIT/NOT_SPACE 合并（还含空格）→ 派生出 `/`，`(?:(?:[^\S]?){16}){2}$` **通过保存期试跑**（真实输入 >5s） | 排除集改为「该类匹配不到的字符」的集合运算；NOT_SPACE 不再排除空格 |
| C-2 | `[\W]` 与类外 `\W` 都走默认 `"a"`（`a` 根本不在 `\W` 里） | CATEGORY 正向代表字符表补取反类 |
| B-2 | 406 诊断 `limit(200)` 仍选整行（含 `response_body`）：20×1MB → 单次未认证请求 +19.7MB | `load_only(match_headers, match_query)` |
| B-1 | 第 201 条的键被静默漏掉，响应无提示 | `limit(N+1)` + `diagnostics_truncated: true` |
| H | 未认证 404 建议路径全量加载项目 Api 且无 ORDER BY | `order_by(id).limit(_MAX_SUGGEST_CANDIDATES)` |
| H | `render_isolated._drop_worker` 有同款超建竞态 | 追加前重算 `len(_all_workers) >= RENDER_WORKERS` |
| D-3 | 补建失败时 `fresh.close()`（kill+join 最多 2s）在锁内 | 移到锁外 |
| E-4 | `_free is None` 时补建的 worker 挂在 `_all_workers` 里但不入队 | 视为 drop 并关闭 |
| A-3/4/5 | `.dry-truncated` 对比度 2.0:1；类型可选；文案硬编码 200 | 改 `#8a5a00`、必填、`MATCH_CANDIDATE_LIMIT` 常量 |
| M4/M6/M7 | 第 29 轮两处并发修复与 dict 静态检查**零判别力** | 补三条守卫（`_try_pool_locked` 代号准入、补建跨重建容量、试跑恒通过下的静态检查），均做变异验证 |

**方法学记录**：第 29 轮提交信息写"四条均做变异验证"，实际有两条未被抓住 ——
"改了代码 + 跑绿测试"不等于"变异验证过"。本轮把这两条补齐。


### 1.11 第 31–33 轮审计修复（2026-10-18，本轮收口）

**停止条件（用户定）**：连续两轮 P0/P1 为 0 且新发现全是 P3 就停。
第 31 轮 P1×1（计数 0）→ 第 32 轮 P0/P1=0（计数 1）→ 第 33 轮 P0/P1=0（计数 2，达标）。

| 轮 | P0 | P1 | P2 | P3 | 关键发现 |
|---|---|---|---|---|---|
| 31 | 0 | 1 | 2 | 10 | 批量匹配的整批 deadline 截断炸弹后的正常项（匿名 /mock 404） |
| 32 | 0 | 0 | 5 | — | 重试预算非墙钟上界（并发 4s）；正向重试烧在炸弹上；黑名单分支无预算；template 分隔符判据；`0.002*N` 不封顶 |
| 33 | 0 | 0 | 2 | 2 | G1 封顶零测试保护（6.6 倍收益无守卫）；两预算常量共用可跨路径叠加 |

**第 31–33 轮落地**：
- 三件已知取舍：`off_loop.py` 热路径池(8) + 长任务池(2)；候选匹配合并成一次
  `regex_eval`（200 候选 200 次 IPC → 1 次）；`copy_guard` 给 clone/还原补静态体检。
- `regex_eval` 拆分 `_eval_batch` + 重试包装：整批超时后**反向逐条重试**，
  剩余预算传进 `pool.get(timeout=...)`；黑名单分支也有墙钟预算；
  `_POISONED_BRANCH_BUDGET_S` 与 `_RETRY_BUDGET_S` 拆开各 1s（跨路径可叠加）。
- batch deadline `min(0.002*N, 1.0)` 封顶（N=2000 实测 4.4s → 1.41s）。
- `validate_template_path` 要求参数之间含 `/`（结构判据；实测 8 参数 61 字符 +
  尾部 `/` 3279ms，n 更大 >60s；`/` 分隔 5280 例最坏 0.08ms）。文案给替代写法。

**残留（诚实记录，本轮之后不再逐轮审计）**：
- 池耗尽时**首轮** `_eval_batch` 仍等满 4s（未认证路径单请求上界 4s）；需要给
  首轮也设预算，但要先确认哪些调用方应该 fail-fast。
- `off_loop` 的两池都不传播 contextvars（当前全仓无 ContextVar，零影响）。
- `off_loop.shutdown()` 是单向门（当前无生产调用）。
- 保存期试跑（`_regex_trial_safe`）仍在默认执行器（单条 0.7–20s，塞进热池更糟）。
- ~~capture 的单条成本随结果大小放大~~（第 44 轮已修）：`capture_values` 入口
  加**结果大小上限 2MB**（有界遍历，超限立即 400）。实测修复前 200 条
  regex-only × 20 步 × 10MB = **73.4s**（预算只计正则求值，canonical_text /
  `expr.find` 不在预算内）。注意 spec 早先写的"HTTP 1MB 截断"只对非 JSON
  字符串体成立，`application/json` 返回完整对象。
- **上限是"每操作"不是"每请求"**（第 44 轮已把"每桶 200"改成"每操作 200"；
  但 20 步 × 200 条仍是 4000 次解析）：
  10 前置 + 10 后置 × 200 条 = 4000 次解析，实测 8.5s（schema 合规数据即可
  构造，未认证）。仍是有界常数，只是常数比直觉大。
- **pydantic 的 422 文案是英文框架话术**（第 43 轮 P3-8）：超过 200 条时
  `detail` 回显整段输入，与规格 §8 冲突；与既有字段上限行为一致。
- `/mock` 的 `select_example` 仍在热池（200 examples × 存量炸弹最坏 ~78s；登录侧
  已分池，匿名侧未分——需要产品决策）。

**设计取舍**（记录，不修）：`is_default DESC` 让 default 无条件占一个名额。
应用层保证每 API 至多 1 个 default，正常数据最多挤掉 1 条；若有人直写 DB 造出
200 个 default，精确的非 default 会被整批挤掉（`/mock` 选兜底）—— 数据本身已违规。

**接受的取舍**（记录，不修）：`to_thread` 解决的是"冻 loop"，不是"慢"——
5 条炸弹的 match-test 单请求仍需 6.27s（250ms 超时 + worker 重建），
`/mock` 200 候选 + 5 炸弹 examples 为 7.7-9.4s。事件循环停顿已降到 11-23ms。
这属于"单请求慢 vs 全站冻死"的正确取舍。

回归与变异验证：`test_match_test_does_not_block_event_loop`（去掉 `to_thread` → 1.54s 红）、
`test_import_rejects_matches_beyond_trial_budget`、`test_release_drops_dead_worker_instead_of_pooling_it`
（删掉 alive 判据 → 红）、`test_pool_rebuild_after_shutdown_reenables_self_heal`（删掉复位 → 红）、
`test_capture_trial_accepts_dicts_and_degrades_beyond_cap`（去掉 dict 分支 → 红）。

### 1.6 验证命令

```bash
cd backend
# 纯逻辑（无 DB）
.venv/bin/python -m pytest tests benchmark/tests -q --noconftest
# DB 层：用**独立库**避免并行会话撞库
docker exec mockapi-mysql mysql -uroot -proot -e "CREATE DATABASE IF NOT EXISTS mockapi_test_x;"
MOCKAPI_TEST_DB_URL='mysql+aiomysql://root:root@127.0.0.1:13306/mockapi_test_x' \
  .venv/bin/python -m pytest tests/test_apis.py tests/test_mock_template.py ...
```

## 2. AI 生成质量线：入口与基线（未开始）

### 2.1 入口

| 位置 | 作用 |
|---|---|
| `app/services/ai_assist.py::build_system_prompt` / `build_sql_system_prompt` | 提示词 |
| `app/services/ai_assist.py::lint_template` | 静态检查（已进子进程） |
| `app/services/ai_knowledge.py::knowledge_for_error` | 错误回喂（含 `origin` 分派） |
| `app/services/ai_assist.py::validate_template` | 本地试运行（已进子进程） |
| `benchmark/`（31 条参考用例 + `golden_prompts.json`） | 质量基准 |

设计文档：`docs/superpowers/specs/2026-10-15-ai-assist-quality-loop-design.md`（614 行，未变）。

### 2.2 已知存量（需要产品决策，不是 bug）

| 项 | 现状 | 修法二选一 | **验收标准** |
|---|---|---|---|
| 31 条参考模板在默认 ctx 下 **8 条失败** | 前端预览不发 `headers` / `path_params` | 前端补字段 / 预览造默认值 | 改完后 `validate_template` 在默认 ctx 下 **≥29/31 通过**，且**不引入**新的预览/真跑分歧 |
| `${path.month\|length}` 预览/真跑分歧 | 真跑 `expression_error`、预览 `undefined_variable` | 同上 | 两侧**错误码一致**（都 `undefined_variable` 或都 `expression_error`） |
| `faker_locale` 预览 vs 真跑 | 已修过一轮 | — | 回归守卫在 `test_preview_vs_real_divergence.py` |

> **没有验收标准的存量，修起来会变成"改到看起来对为止"** —— 这正是七版判据的教训。

### 2.3 验证状态

- 提示词快照与当前提示词一致：**已验证**（2026-10-17 20:38，`8ca916b` 上
  `pytest benchmark/tests/test_variants.py` → **19 passed**）。
- 31 条用例的**实际生成质量**：**阻塞 —— 环境不可用**（需要 Deepseek/GLM + MySQL；
  本会话 MySQL 全程 `Connection refused`）。**不是"跑一下就能验"的待办。**
