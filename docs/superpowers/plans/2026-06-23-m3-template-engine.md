# Mock API Platform M3 — 模板引擎实现计划

> 沿用 M1/M2 节奏：每个 Task Group 走 TDD（写测试 → 实现 → 跑通 → commit），全部用中文注释。

**目标：** 把 M2 中"字面量回写 response_body"升级成完整的智能模板引擎，匹配设计文档 §4 全部能力。

**参考规范：** `docs/superpowers/specs/2026-06-23-mockapi-v1-design.md` §4 / §5.9

---

## 总体设计

模块定位：

```
app/template/
  __init__.py
  engine.py        # 顶层入口：render(template_str, ctx, mode) -> str
  sandbox.py       # SandboxedEnvironment 配置 + 表达式求值
  json_ast.py      # JSON 模板 AST 遍历（$if/$set/$switch/$raw/${repeat}）
  context.py       # request / path / 内置函数注入 + 上下文构造
  functions/       # 内置函数库（按分类拆文件）
    __init__.py
    random_fns.py
    id_fns.py
    faker_fns.py
    time_fns.py
    encode_fns.py
    http_fns.py
    utils_fns.py
  errors.py        # TemplateRenderError 等
  manual.py        # 用户手册元数据（前端嵌入用）

app/services/
  mock_router.py   # 接入：render(example.response_body) 替换字面量回写

app/routers/
  template.py      # 模板预览 / 合规检查 / 试一试 / 函数清单接口
```

---

## Task Group A — 沙箱表达式求值（${expr} 基础）

| Task | 内容 |
|------|------|
| A1 | sandbox.py：Jinja2 SandboxedEnvironment + 黑名单（禁 import/exec/open/__系列）|
| A2 | engine.render 文本模式：识别 `${expr}`、`$${` 转义、类型保留规则 |
| A3 | TemplateRenderError + 渲染超时（signal 在异步不可用，改用 wall-clock 检测）|

测试覆盖：
- 基本表达式（数学/字符串拼接）
- 单 `${...}` 字符串保留类型（数字/布尔/对象）
- 字符串混合时强制 str
- `$${` 输出字面量
- 沙箱拒绝 `__class__`、`open()`

---

## Task Group B — 内置函数库

按模块拆分实现 + 单元测试：

| Task | 模块 | 函数 |
|------|------|------|
| B1 | random_fns | random_int / random_float / random_str / random_choice / random_sample / random_bool / random_weighted |
| B2 | id_fns | uuid / uuid_short / snowflake / incr |
| B3 | time_fns | now / now_ms / now_iso / date_format / date_parse / date_add |
| B4 | encode_fns | md5 / sha1 / sha256 / base64_* / url_* / hex_* / jwt_* |
| B5 | faker_fns | name / phone / email / address / id_card / bank_card / ipv4 / company / text 等 |
| B6 | http_fns | http_get / http_post / http_request（带超时 + SSRF 黑名单 + 配置白名单）|
| B7 | utils_fns | json_dumps / json_parse / len / range / sum / max / min / default |

---

## Task Group C — JSON 模式 AST 遍历

| Task | 内容 |
|------|------|
| C1 | json_ast.parse + render：把 example.response_body 当 JSON 解析后递归处理 |
| C2 | `${repeat(N)}` 固定次数 / `${repeat(arr, as='x')}` 遍历数组 / 表达式次数 |
| C3 | 循环上下文变量：index / index1 / total / first / last |
| C4 | `$if` 单条件 / `$then` / `$else` / `$switch` 多分支 |
| C5 | `$set` 局部变量（仅对当前对象及子节点可见）|
| C6 | `$raw` 原样输出（绕过模板解析）|
| C7 | 短路求值：`$if=false` 时不求值同对象其他字段 |
| C8 | engine.render 双模式自动选择（json vs text，根据 example.response_headers 的 Content-Type）|

---

## Task Group D — 接入 Mock 路由

| Task | 内容 |
|------|------|
| D1 | mock_router.py：用 render(...) 替换字面量回写 |
| D2 | 失败处理：模板异常 → 500 + 标准错误体 + 日志 matched_rule=render_failed |
| D3 | 渲染超时（默认 3s）→ 500 + render_timeout |

---

## Task Group E — 模板工具接口

| Task | Endpoint |
|------|----------|
| E1 | POST /api/v1/template/preview - 输入 template + ctx，返回渲染结果 |
| E2 | POST /api/v1/template/validate - 静态语法/指令合规性检查 |
| E3 | POST /api/v1/template/try - 单函数试用（用户手册"试一试"按钮）|
| E4 | GET  /api/v1/template/functions - 返回内置函数清单 + 描述 + 签名 |

---

## Task Group F — 内嵌中文用户手册

| Task | 内容 |
|------|------|
| F1 | manual.py：函数清单（id/name/category/desc/signature/example）|
| F2 | docs/user-manual.md：模板语法 + 完整示例 + 常见错误 |
| F3 | 暴露给前端：GET /api/v1/template/manual |
| F4 | 前端 M3+ 任务（暂不动）：把手册嵌入到模板编辑器侧栏 |

---

## 实施顺序

1. A：沙箱 + 文本模式（最小可用）
2. B1-B2-B3-B7：随机/ID/时间/工具函数（覆盖最基础用例）
3. B4-B5：编解码 + Faker
4. B6：HTTP（带 SSRF 防护，最复杂）
5. C：JSON AST（业务核心）
6. D：接入 mock 路由
7. E：模板工具接口
8. F：用户手册

每完成一组立刻 commit + 测试通过。
