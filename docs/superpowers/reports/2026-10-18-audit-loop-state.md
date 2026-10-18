# 独立审计任务：闭环状态

> 本文件只服务**这一个独立任务**，与右侧会话的轮次编号无关。
> 轮次从这个任务自己的第 1 轮起算（第 1/2 轮已完成，见下方轮次账）。

**停止条件（用户设定）**：连续两轮 P0 / P1 都为 0，且新发现全部是 P3，就停。
**节奏**：每轮结束后约 30 分钟再开下一轮。

---

## 当前状态

- **轮次**：3（已完成）
- **完成时间**：2026-10-18 08:22 CST
- **本轮实锤 P0**：0
- **本轮实锤 P1**：3（P1-1 前端零守卫 / P1-2 陈旧红线 / P1-3 试运行晚发先至）
- **本轮实锤 P2**：0
- **本轮实锤 P3**：0
- **连续零 P0/P1 轮数**：**0**（本轮有实锤，计数清零）
- **下一轮**：4，预计 +30min
- **是否已停止**：否

---

---

---

## 轮次账（本任务自己的）

| 轮 | 完成时间 | P0 | P1 | P2 | P3 | 连续零 P0/P1 | 对应提交 |
|---|---|---|---|---|---|---|---|
| 1 | 2026-10-18 05:16 | 1 | 2 | 1 | 0 | 0 | `956cfc6` + `56090d3` |
| 2 | 2026-10-18 06:15 | 0 | 0 | 0 | 1 | 1 | `9773fcd` |
| 3 | 2026-10-18 08:22 | 0 | 3 | 0 | 0 | 0 | `8c031a6` |

### 第 1 轮明细

被审计对象：`956cfc6`（模板工具接口并发加固：DB 连接释放 / 按用户限流 / body 上限）。

**实锤并已修**（`56090d3`）：
- **P0-1** `test_body_limit.py` 六条测试全在测自己 new 的 wrapper 实例，不是 `create_app()` 装的中间件。复现三个变异全绿：删掉 `_setup_body_limit(app)`、路径前缀写成 `/api/v9/template/`、config 默认 8 改成 0。生产中 `/template/preview` 完全无防护而测试说没问题。→ 补两条直接打生产 app 的用例。
- **P1-5** `_parse('0/minute')` → `max(1,0)` = 1/minute：运维想关限流，结果全站每分钟只放 1 个请求。同类静默：`'abc'`/`''` → 10，`'1e3/minute'` → 10（配 1000 生效 10）。→ 新增 `_parse_template_limit`，`0` = 关闭、非法显式 ValueError。
- **P1-6** `main.py` 中间件顺序注释因果说反。独立复现 `build_middleware_stack()`：BodyLimit(3) 在 SecurityHeaders(2) **内侧**，413 的安全头是靠它更内层拿到的，不是"后加的更外层"。→ 改为实测链 + 正确因果。
- **P2-8** FunctionLibrary 试运行无 catch，429 时 `result.value` 留着上一次旧值——用户以为新表达式算出来了。→ 补 catch 清成错误态。

**复现后改判不成立**（不改代码，只把结论写进注释）：
- **P1-3** 审计估"速敲 1200 请求/min > 600 阈值"。实际 debounce 是合并的，速率上限由周期决定：(60/0.4) × 2 = **300/min**，与击键速度无关（10 键/s 与 2.5 键/s 都是 300）。我一度采信并把默认提到 2400，随后自证那是错的，改回 600。真正的问题是堆积（10 个在途并发即 render_busy）→ 改用前端 AbortController 解决。
- **P0-2** 审计称 chunked 预读把未认证内存"从 0 净增到 8MB"。实测删掉中间件后 4MB chunked 仍返回 422（Pydantic 已读完），`request.body()` 在 `solve_dependencies` 之前（源码索引 1562 < 3613）→ 鉴权前缓冲完整 body 是 FastAPI 既有行为，中间件加的是上限不是放大。

### 第 1 轮验证

- 219 passed（模板工具 / body_limit / security / system_settings / render_isolated / validate_isolated / preview_vars / vars_readends）
- 前端 build 通过（两处 .vue）
- 新守卫的变异验证：删接线 / 路径写错 / 默认改 0 → `test_production_app_rejects_oversized_body` 红；`0/minute` 退回 `max(1,)` → `test_template_rate_limit_zero_means_unlimited` 红；非法值静默回落 → `test_..._invalid_spec...` 红

---

### 第 2 轮明细

⚠️ **本轮没有独立的 subagent 审计报告**：连派两次都因 API 侧故障中断
（第一次 opus 模型冷却，第二次换 sonnet 也被拒）。以下是**我自己的自查**，
不满足"独立复现"的要求，第 3 轮必须补上真正的独立审计。

自查修了 1 个 P3：
- **P3 413 文案小上限显示 0MB**：`f"{limit/1024/1024:.0f}MB"` 在 limit < 1MB
  时格式化成 0。`template_max_body_mb` 可配置，运维设成 0.5MB 时用户看到
  "请求体超过上限 0MB"，比不报错更难查。改为 >=1MB 用 MB、否则用 KB。

自查**复核不成立**的两条（原打算列为 P1，实测排除）：
- **ASGI receive 重放串话**：原担心"下一个请求拿到别人的 body"。实测 8 个
  请求在同一 AsyncClient（连接复用）下连续发送，app 读到的字节数精确等于
  各请求自身 `[100,500,1000,2000,3000,4096,100]`；4096 放行、4097 被 413、
  其后小请求正常。原因：预读阶段已 `break` 于 `not more_body`，重放时
  `buffered` 已含全部消息。另测 app 只读首个 chunk 就返回 401 的场景，3 个
  请求各读到自己那 11B —— 也无串话。
- **URL 编码绕过**：`_limit_for('/api/v1/%74emplate/preview')` 直接调时返回
  None，看着像洞；但 ASGI 的 `scope["path"]` 已解码，实测两写法在中间件眼里
  同为 `/api/v1/template/preview`，编码那个同样 413。不加 unquote（重复解码
  会引入新分叉）。结论写进 `_limit_for` docstring + 一条守卫测试。

第 2 轮验证：190 passed；新守卫 M13（`_limit_text` 退回单一 MB 格式化）→
`test_limit_text_readable_below_one_mb` 红。本轮未改 .vue。

---

### 第 3 轮明细

✅ **本轮拿到了真正的独立 subagent 审计**（第 2 轮两次 API 故障没跑成，本轮 opus
恢复后跑通）。7 项发现：P0×1、P1×3、P2×3。逐条独立复现后：修 3、改判 1。

**实锤并已修**（`8c031a6`）：
- **P1-1 前端两处 .vue 改动零守卫**：三个变异（删 `previewAbort?.abort()`、
  删两处 `signal`、删 FunctionLibrary 的 catch）下 `npm test` 全绿退出码 0。
  与 `956cfc6` 自己指控的"6 条测试全在测自造 wrapper"同型，换到了前端。
  → 新增 `scripts/preview-abort-wiring.test.mts`（19 条）并挂进 npm test 链。
- **P1-2 abort 分支沿用旧 preview.value**：最小模型复刻实测，用户删掉出错行后
  红线仍在（`issues.value` 是整体替换所以 validate marker 不残留，残留的是
  无行号那条 preview 红线）。→ abort 分支改为 `error: null` 中性态。
- **P1-3 试运行晚发先至**：`result.value = data` 无条件写入，正常 200 也复现；
  `tryExpression` 没有 config 参数所以无法 abort，只能加序号。
  → `mySeq = ++resultSeq` 守住写入与运行态解锁；按钮加 `:disabled="running"`。

**复现后改判定级**（审计报 P0，我定为 P1，未改代码）：
- **P0-1 `/mock` 不限流打爆渲染池**：机制成立（免认证、不在限流桶内、共用同一个
  2-worker 池），但**幅度对不上**。审计用的 `/mock/demo-01/users` 根本不命中
  （406 not_matched），量到的是最便宜的匹配阶段排队，不是渲染池占用。
  换真命中路径（`/mock/grant-demo/users`，hit=111）：短模板 p50 8ms→24ms（×3）、
  重模板 ×1.2；30 匿名并发 + 4 重模板 preview 2034ms→3103ms（×1.5）。
  要打到"不可用"得让 /mock 渲染重模板 stub（真实可能，非当前数据集形态）。
  给免认证端点加限流是独立功能决策，不塞进本次加固 → 记为遗留项。

**本轮两个自我修正**（写进了注释）：
- 第一版守卫用"源码里存在 `resultSeq` 这个词"做断言 → M21 变异下**全绿**。
  改成钉住具体写入形态后才红。存在性断言没有判别力。
- 三处正则 `(` 忘转义恒 false；一处切片终点选错。修了两轮。

第 3 轮验证：后端 102 passed；前端 `npm test` 退出码 0（新守卫 19 条在链中）、
`npm run build` 通过。七个变异全部有对应守卫红（M21/M23 第一版假绿已修）。

---

## 第 4 轮必须遵守

1. **攻击语料外部刷新** —— 不许复用前 3 轮用过的输入。
2. 审计范围 = 最新 commit（当前 `8c031a6`）diff + 触及路径。
3. 派 subagent 独立审计；brief 写明前 3 轮已排除的结论（尤其 P0-1 的定级理由
   与那两个自我修正），让它别重复也别推翻已实测的东西。
4. **不采信报告**，逐条独立复现；复现不成立记"改判不成立"并附实验。
5. TDD 修；守卫必须做变异验证，逐条列"变异→哪个测试红"。
6. 回归 + build，独立 commit，回本文件更新。
7. stopping rule：**连续零 P0/P1 现在是 0**（第 3 轮有 3 个 P1）。
   需再连续两轮零 P0/P1 且新发现全是 P3 才停。

## 遗留项（未修，留待后续轮次或单独任务）

- **`/mock` 免认证端点无频率闸门**：与模板工具共用 2-worker 渲染池。机制与
  幅度见上。修法：按 IP 限流（需先定免认证端点的限流键与阈值语义，
  属功能决策）。
- **`/mock` 渲染期间占着 DB 连接**：结构上无法像 preview 那样提前释放 ——
  渲染后 `:1480` 后置步骤、`:1592` write_log、`:1649` asset 查询都要用 session。
- **`ai_assist.template_assist` 在整条 LLM 调用期间持有 session**，且不在限流
  桶内（需登录 + 项目写权限，未实测到池耗尽）。
- **`_check_template_limit` 的 IP 回落分支是死防御**：`get_current_user` 对
  `scalar_one_or_none()` 为 None 直接抛 UNAUTHORIZED，已登录用户 id 不可能为
  None。M16 变异（删该分支）80 passed 全绿。
- **`tryExpression` 没有 config 参数**，永远无法被 abort。
- **`tplCompletionProvider.ts:35` 是未使用的死 import**（`tryExpression`）。
