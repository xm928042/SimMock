# Claude → DSH 会话交接单

> 生成：2026-10-19 09:36（+08） · 交接会话：DSH `dd897266`
> 源会话：Claude Code `c119c2cd-457a-4ba4-bc55-8ca62a825fe8`（slug `curried-growing-sloth`）
> 工作区：`/Users/zhouxiongwang/Documents/Ww-MockPlatfrom` · 分支 `m1-foundation` · 交接时 HEAD `ea19ed3`
> 本文件是**唯一交接真源**；机器可读状态见同目录 [`loop-state.json`](loop-state.json)。

## 0. 一句话状态

第 47 轮审计已闭环（`ea19ed3`，P1×1/P2×1/P3×6），工作区无在途代码改动；
第 48 轮由 Claude 排在 **09:37**。DSH 会在第 48 轮报告落盘、转录静默 60s 后
**自动停止 Claude 会话**（连带其已排的第 49 轮定时器），随后接管第 49 轮。
停止条件 = 连续两轮 **P0/P1/P2 全为 0 且新发现全为 P3**；当前 `clean_streak = 0`
（第 33–47 轮每轮都有 P1 或 P2）。

## 0.1 状态更新（2026-10-19 10:36 实测，以此为准）

**Claude 会话已退出，但第 48 轮没有闭环。** 实测证据：

| 事实 | 证据 |
|---|---|
| 会话进程已消失 | `pid 31312` `kill -0` → GONE；`~/.claude/sessions/31312.json` 已删；`claude agents` 不再列出 `c119c2cd` |
| 第 48 轮审计失败 | subagent `a702b7951ccaf8324` 两次 API 错误：`01:59:52Z ECONNREFUSED`、`02:08:39Z Invalid upstream function delta`；转录里只有基线/变异树准备，**无任何 P0–P3 结论** |
| 会话为何退出 | Claude Code 于 `02:07:49Z` 自动升级 `2.1.301 → 2.1.303`，daemon supervisor 重启（`2990 → 14425`），交互会话未恢复 |
| 仓库状态 | HEAD 仍为 `ea19ed3`，**无第 48 轮提交**，工作区无在途代码改动 |
| 定时器 | 随进程消失（内存态）；DSH 门控转录冻结在 `02:09:16Z`，**永远不会 ready**，其调度已删除 |

**因此 DSH 的接管轮次需要重新决定**：第 48 轮从未产出审计结论，若要维持闭环语义，
应由 DSH 从 `ea19ed3` 重跑第 48 轮（交接单第 3 节即其重点），再进入第 49 轮；
若只求继续推进，也可直接从第 49 轮开始。待用户确认。

## 1. 任务定义（不可漂移）

- **闭环**：修 → 独立 subagent 对抗审计 → 再修 → 再审计，直到某轮零 P0/P1/P2。
- **每轮**：独立 commit + 复跑验证；不批量提交未验证改动；不信任自我报告，声称“已修复”必须附实测证据。
- **中途不确认**：用户已授权自循环（源会话原话：“你继续自循环的去审计测试和修复”）。
  唯一需要找人的情况：跨进程协调（如停 Claude 的定时器）。
- **停止**：连续两轮全清后停止，并汇报累计计数；不要自行降低严重度来凑“全清”。

## 2. 最近三轮的关键上下文（DSH 自循环回填）

> 第 48–59 轮共 12 轮，完整逐轮记录见 `loop-state.json` 的 `round_48`…`round_59`；
> 本节只保留最后三轮，避免与状态机重复。

### 第 59 轮（`55823ad`）— 终审前最后一轮

| 级别 | 问题 | 修法 |
|---|---|---|
| P2 | 布尔被 `str()` 成 `"True"/"False"` 写进变量：模板渲染成字符串、裸插入产出非法 JSON → 500 | `serialize_write_value` 按 JSON 字面量 `true/false` 序列化 |
| P3 | 非 dict 写入项导致**整批静默回滚却返回成功** | 守卫与 `_apply` 统一判据，try 之外 loud `ValueError` |
| P3 | `None` 未在 upsert 内统一滤、值未变也翻 source | 记录（当前行为正确，只是口径分散） |

作用域隔离 / loud 守卫 / `source` 语义 / 65535 边界经实测均无缺口。验证 676 passed + 2 新增。

### 第 58 轮（`c1eaf8b`）

- P2：预算耗尽短路会把**同 scope 同名规则已捕获的值覆盖成 None** → 改为只在变量不存在时补 None；
- P3：path + 纯空白 regex 被当真正则执行 → 改用 `has_regex` 判定；
- 验证 676 passed。

### 第 57 轮（无提交）— 首次全清

- P0/P1/P2 = 0、P3×3（`extra=` 字段绕过但仓库零用法、`\x00` 不影响伪造行、`bool()` 折叠但 60s 自愈、无 single-flight）；
- 两名审计 subagent 首次失败 → 记 no-progress tick #1，重试成功后本轮全清（streak=1）。

## 3. 第 48 轮 Claude 的执行重点（只读知会，不要重复做）

Claude 的 CronCreate 已排 09:37，重点：

1. `git log --oneline -1` + `git merge-base --is-ancestor ea19ed3 HEAD` 确认血缘；
2. 跑基线（必须带 conftest，含 `test_post_steps` / `test_bank` / `test_bank_run_write_*`）；
3. 派独立 subagent 审计 `ea19ed3`，重点：
   - P1 取舍副作用：预算耗尽时非法规则返回 None 而非 400，保存期（`OperationCreate/Update/Preview` + `validate_capture_regexes` 试跑）是否仍能拦住；预算充足/耗尽时 400/200 摇摆是否可接受、文档是否说明；
   - `/run` capture 合并：interface+global 同名覆盖顺序（旧行为后写覆盖）、空桶/None、与 `written_vars` 一致性、前端两个消费方渲染；
   - 记账完整性：`_result_size_exceeds` / `apply_capture_regex` 的 Python 侧仍未记账（上轮 P3）——确认有界、无新的无界项；
   - 新守卫判别力（逐条变异：预算耗尽仍解析、capture 只取 interface 桶）；
   - 继续查“零测试保护的关键修复”与未开预算的 `regex_eval` 调用点；
   - 回归对比（含 `test_logs` / `test_auth_login` / `test_port` / `test_bank_preview` / `test_post_steps` / `test_bank` / `test_bank_run_write_*`）。
4. 逐条复现后修与提交（提交信息写「变异 → 哪个测试红」）；
5. 汇报本轮与累计计数。若全清 → 计数 1，排 10 分钟后第 49 轮。

## 4. 第 49 轮 DSH 执行卡

**0）机械门控（先做，零 token）**

```bash
python3 scripts/dsh/round_gate.py --round 48
# 退出码 10 = 第 48 轮未闭环：本轮只回复“等待”，不做任何修改。
# 退出码 0 = 就绪：继续。脚本同时输出 HEAD / 第 48 轮提交 / 转录完成信号。
```

**0.5）停止 Claude（避免双开）**

```bash
python3 scripts/dsh/stop_claude_after_round.py --round 48 --once
# 0 = 已停止（或本就不存在）；10 = 报告已出但转录未静默 60s，下一 tick 重试；
# 1 = 停止失败：不要继续跑第 49 轮，先人工处理。
```

**1）重取血缘，不要假定 HEAD**

```bash
git log --oneline -3
git merge-base --is-ancestor ea19ed3 HEAD && echo "ancestor ok"
git status --porcelain   # 并行会话可能也在改；只 add 自己的文件
```

**2）基线（18 文件，第 47 轮为 651 passed）**

```bash
cd backend && .venv/bin/python -m pytest \
  tests/test_regex_isolated.py tests/test_off_loop.py tests/test_apis.py \
  tests/test_mock_matching.py tests/test_mock_match_combos.py tests/test_mock_routing.py \
  tests/test_examples.py tests/test_copy_guard.py tests/test_mock_template.py \
  tests/test_bank_capture_regex.py tests/test_bank_preview_ep.py tests/test_bank.py \
  tests/test_bank_run_write_project_vars.py tests/test_bank_run_write_interface_vars.py \
  tests/test_logs.py tests/test_auth_login.py tests/test_port.py tests/test_post_steps.py \
  -q 2>&1 | tail -3
```

**3）审计**：派独立 subagent（只读、pin 第 48 轮 HEAD），审计范围以第 48 轮的结论为准；
若无新发现，转入“残留 P3 + 零测试保护修复 + 未开预算调用点”的收尾核查。

**4）修复**：逐条复现 → 修 → 变异验证（改坏源码→守卫必须红→sha256 还原）→ 独立 commit。

**5）收尾**：更新 `loop-state.json`（`round` / `clean_streak` / `head` / `verdict`）；
未达标则排 10 分钟后第 50 轮；达标则停止并汇报。

## 5. 审计协议（47 轮沉淀）

- **严重度**（按实际用法归纳）：
  - P0：数据损坏、安全、不可用；
  - P1：可观测/可约束缺口、契约破坏、静默错值；
  - P2：行为回归、预算/记账失真、错误文案问题；
  - P3：卫生、死代码、注释、文档。
- **变异验证**：改坏源码 → 守卫必须红 → `sha256` 还原；先 `grep` 确认变异已应用；
  区分“断言失败”与“收集错误/超时”，后者不算守卫生效。
- **成本类三连问**：成本面是否全在预算内？短路是否在昂贵操作之前？派生可执行物（模板生成的正则）是否也枚举？
- **并行会话卫生**：禁止 `git stash` / `git checkout <rev> -- <path>`；需要旧版本用 `git archive` 到 `/tmp`；
  只提交自己的文件；共享 MySQL 测试库，全量 suite 会因并发 DDL 报整文件 ERROR，验证以**单文件 + 变异**为准。
- **收敛原则**：① 把“需要证明的性质”换成“不需要证明的机制”；② 隔离“执行”之外还要隔离“等待”；③ 派生可执行物也要枚举；④ 加约束先问“存量怎么绕过”；⑤ 拒绝要可观测。

## 6. 约束继承（AGENTS.md × CLAUDE.md）

| 约束 | 出处 | DSH 落实 |
|---|---|---|
| DoD 三关（质疑者审计 / 实际验证 / 测试工程师） | `AGENTS.md` | 每轮 subagent 审计 + 单文件 pytest + ≥5 边界用例 |
| 测试库唯一方言 MySQL、临时库试跑迁移 | `AGENTS.md` | 用 `mockapi_test`；本轮不涉 DDL |
| 表结构三处同步 / 用户手册同步 | `AGENTS.md` | 若改行为，查 `mockapi_schema.sql` 与 `docs/user-manual.md` |
| 始终简体中文 | `CLAUDE.md`（根目录，镜像全局） | 所有回复与提交说明 |
| 节省 token：机械工作用脚本、切片读取、不重复注入 | `CLAUDE.md` | 门控脚本零 token；大文件只读尾段/切片 |
| 不信任自我报告，必须实测 | `CLAUDE.md` + `AGENTS.md` | 命令 + 退出码 + 输出，缺一不算完成 |
| 每轮独立 commit、不批量提交未验证改动 | `CLAUDE.md` | 一轮一提交，提交信息写“变异→哪个测试红” |
| 未完成项诚实记录（defer + 原因） | `CLAUDE.md` | 在轮次汇报末尾列 defer |
| >500 行写文件用 heredoc | `CLAUDE.md` | 大文件用 Python/heredoc 脚本写，避免整文件往返 |

> DSH 原生会加载工作区根目录的 `AGENTS.md` 与 `CLAUDE.md`（候选名两者都支持）。
> 源会话依赖的 `~/.claude/CLAUDE.md` 是全局文件，DSH 不读；因此本仓库根目录新增
> `CLAUDE.md` 作为**最小镜像**，工程约束仍以 `AGENTS.md` 为唯一真源。

## 7. 已知风险

1. **双开**（已自动化处理）：Claude 第 48 轮结束后会自动排第 49 轮。DSH 用
   `scripts/dsh/stop_claude_after_round.py` 后台看守（每 30s 轮询）：本轮报告落盘且
   转录静默 60s 后，依次尝试 `claude stop` → SIGTERM → SIGKILL，并复核会话已从
   `claude agents` 消失；日志见 `docs/handoffs/claude-stop.log`。调度门控的第二步
   也会再跑一次 `--once` 兜底。若停止失败，门控**不会**跑第 49 轮，只报告失败原因。
2. **HEAD 漂移**：第 48 轮可能已提交新 commit；第 49 轮必须重取 HEAD，不能假定 `ea19ed3`。
3. **取舍误判**：预算耗尽时非法规则返回 None 是第 47 轮的明确取舍，别当回归重开。
4. **测试库并发**：并行会话跑迁移/DDL 会让整文件 ERROR，不要用“全量 suite 绿”作证据。
5. **转录体积**：源转录 45MB，只作证据源；本交接单已提炼，禁止整文件注入上下文。

## 8. 回滚

- 代码：`git revert <本轮commit>`（不改共享分支历史）；禁止 `reset --hard`。
- 调度：`schedule_list` 找到本门控任务 → `schedule_delete`。
- 看守：`job_list` 找到 `bash-35ea4545346f493b`（round 48 自动停止）→ `job_kill`；已停止的 Claude 会话可用 `claude --resume c119c2cd-457a-4ba4-bc55-8ca62a825fe8` 恢复。
- 文件：本交接单、`loop-state.json`、`scripts/dsh/`、根目录 `CLAUDE.md` 均为新增，可直接删除，不影响运行时代码。
