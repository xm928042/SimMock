# i18n allowlist —— 刻意不翻译 / 推迟的项

设计 §10 与 §13 要求：任何"看起来该翻译却没翻译"的地方，都要在这里登记**理由**，
而不是让守卫对它们视而不见。没有登记的，守卫发现即红。

守卫读这个文件的方式：**不读**。这里的条目同时抄进对应的 baseline JSON
（`backend/scripts/i18n/cjk_params_baseline.json` 等），本文档只解释**为什么**。

---

## 1. params 夹带中文（`tests/test_error_params_language.py` 的基线）

2026-10-29 对抗审计发现这一类缺陷。**这个类是穷举出来的，不是抽样**：
判据扫四层（表达式字面量 / 调用的函数返回值 / 变量回看赋值 / 手写 JSONResponse），
基线 `cjk_params_baseline.json` 记 3 条。

已修 6 处：

| 位置 | 原状 | 修法 |
|---|---|---|
| `routers/bank.py` `_reject_oversize_value` | `p1 = str(name or '未命名')` | 改用 `name_key = str(name or 'unnamed variable')`，中文 message 仍写「未命名」 |
| `routers/bank.py` `_store_refused_error` | `p2 = str(value_size_facts(value))`（中文整段） | 拆成 `p2 = 字符数`，英文模板改为 `{p2} characters` |
| `routers/bank.py` `bankVar.exists` ×3 | `p2 = str('接口级' if … else '项目级')` | 传 `str(scope)` 原值（`interface` / `project`） |
| `routers/port.py` `import.badExampleField` | 兜底 `'默认响应'` | `'untitled example'` |
| `routers/port.py` `openapi.badVersion` | 兜底 `'缺失'` | `'missing'` |
| `services/step_runner.py` `capture.notString` | `p2 = str(_type_zh(v))` | 新增 `_type_key()` 返回中性类型名，`_TYPE_ZH` 只服务中文 message |

剩余 3 处**登记为推迟**，理由与门禁如下：

### 1.1 `services/ai_assist.py` `errors.ai.endpointUnavailableWithBase`

`params["p1"] = str(reason)`，而 `reason` 来自 `_check_outbound_url()` 的返回值，
有 4 种中文取值，其中两种还带运行时值（域名 / 解析出的 IP）：

```
"仅支持 http/https"                    "URL 缺少主机名"
f"域名无法解析：{host}（请检查拼写…）"   f"{host} 解析到 {ip}（私网/环回地址…）"
```

**为什么推迟**：这不是换个兜底值能解决的 —— `reason` 是**运行时产生的诊断文本**，
要修就得把它改成机器可读的 code（如 `dns_failed` / `private_ip`），
前端模板按 code 分措辞。那会改动 AI 配置的错误契约（HTTP 状态码语义、
`retryable` 判定、以及依赖这些字符串的测试），按设计 §5.2「涉及 AI 错误契约
单独一轮做，不混进本次收口」。

**什么时候修**：AI 助手统一入口那一轮（`docs/superpowers/specs/2026-10-29-ai-assistant-unified-entry-design.md`）。

### 1.2 `services/ai_assist.py` `errors.ai.truncatedByMaxTokens`

`params["p1"] = str(_cur)`，`_cur` 是 `str(max_tokens)` 或 `"不限制（用模型自身上限）"`。
同上：这是"当前预算"的**人话描述**，两种形态（有数字 / 不限制）。
修法是把 `_cur` 拆成 `{p1: 数字或空}` + 模板分叉，同样属于 AI 错误契约改动。

### 1.3 `routers/port.py` `errors.import.badStub`

`params["p3"] = str(ex.name)`，而 `ex.name` 在导入文件缺 name 字段时就是中文
「默认响应」—— 来源是 `schemas/example.py:95` 的 Pydantic 字段默认值
`Field("默认响应", min_length=1)`。`models/example.py:59` 的 DB `server_default`
同值。

**为什么推迟**：这是**数据层默认名**，不是调用点能绕过的。`app/i18n.py` 已有
`default_example_name(locale)` 机制（"按创建时的语言写入，之后是用户数据，不再改"），
但它在本次改动前**零消费点**。真正修好要三处同改：Pydantic 默认值、
DB server_default、以及导入路径按语言选默认名 —— 那会影响导入产物的内容，
需要单独一轮 + 存量数据评估。

**注意**：这三条的**中文 message 都是完整可读的**，英文界面会显示中文 message
而不是残句。所以严重度低于已修的 6 处（那些渲染出中英混杂的病句）。

### 1.4 判据的已知局限：`services/step_runner.py` `errors.step.httpUrlInvalidReason`

```python
try:
    resolved = f"（后端解析到 {_socket.gethostbyname(_h)}）"
except Exception:
    resolved = ""            # ← 最近一次赋值是空串
raise AppError(..., params={"p1": str(resolved)})
```

这处**仍是缺陷**：`resolved` 可能是中文（`（后端解析到 1.2.3.4）`），
英文模板 `http_url is invalid or points to a private address{p1} …` 会渲染出
`...private address（后端解析到 1.2.3.4） (reusing ...)`。

**为什么守卫看不见**：变量回看只认"调用点之前**最近一次**赋值"，
而这里是 `try/except` 两个分支，except 里那次是空串。取"最近一次"是为了
不误报（见 `_cjk_via_variable` 的注释：追历史赋值会打到同名变量的别的分支），
代价就是漏掉这种"一个分支有中文"的形态。

**登记为已知局限，不是已修**。修它要两条路二选一：
(a) 判据升级成真正的分支敏感数据流（成本高，收益待评估）；
(b) 把这处的 param 改成布尔 + IP 两个字段，模板自己组织措辞 —— 属于 step 错误契约。

在有精力做 (a) 或 (b) 之前，本条靠**人工**记住：改这段代码时不要 reintroduce。

---

## 2. 无键 AppError（`tests/test_error_key_ratchet.py` 的基线）

设计 §6.2：动态文案（`str(e)` / 变量 / f-string 求值结果）**不建键**，
英文界面回退中文 `message`。基线 `keyless_baseline.json` 记 32 条。

其中 `errors.py::str(e)#1` / `#2` 是 **2026-10-30 补记**：
`app_error_from_value_error()` 工厂自身的两条构造（`err = AppError(code, str(e))`
与兜底 `return AppError(code, str(e))`）。它们**结构上无法带键** —— 键要从被转的
异常上取：`I18nValueError` 走上面那支（已经带 `key=`/`params=`），普通
`ValueError` 本来就没有 i18n 元数据。也就是说这两条代表「所有未挂键的
`ValueError` 漏斗」，不是漏挂：服务层要英文就得抛 `I18nValueError`。
AST 棘轮看不到这层语义，所以在基线里显式记账，而不是把它当成可消除的存量。

已逐个实测核实（不是推断）：这些点的 message 全部来自我们自己写的中文
（`validate_regex_path` / `check_batch_size` / `sanitize_asset_name` /
`parse_proxy_url` 等），没有一条会把供应商英文原文透传给用户。

---

## 3. 上游 AI 错误的英文原文（已知限制，未修）

`services/ai_assist.py` 的 `AIUpstreamError` 把 `_upstream_detail()` 的返回值
拼进 message，而上游 OpenAI 兼容错误体的 `error.message` 是**供应商英文原文**。
英文界面会看到「中文前缀 + 上游英文」混合文案。

**为什么没修**：(a) `AIUpstreamError` 是 `AppError` 的**子类**，
`iter_sites()` 只扫 `AppError(...)` 直接调用，整个子类在提取器视野外；
(b) 它的 `__init__` 只收 `(upstream_status, message)`，**没有 params 通道**，
加 params 要改签名与全部调用点。属于 AI 错误契约，同 §1 一起做。

**附带事实**：`errors_map.json` 里整个 `upstream` 域不存在，原因就是 (a)。
