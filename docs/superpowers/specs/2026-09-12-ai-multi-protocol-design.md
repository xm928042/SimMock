# AI 配置多协议 + 出口代理设计（2026-09-12）

## 1. 背景

平台 AI 能力（模板生成、联通测试、思考探测）只会 OpenAI 兼容协议
（`/models` + `/chat/completions`）。用户从 cc-switch 照搬"地址/Key/模型"
三件套仍连不上：cc-switch 供应商口径有 `anthropic` / `openai_chat` /
`openai_responses` 三种，协议不对则 404（已实测确认，如 DeepSeek 给
Claude 用的 `…/anthropic` 端点）。另有翻墙/公司网关场景需要出口代理，
当前无任何代理支持（httpx 0.27，调用处未传 proxy）。

参考对象：本机 `~/.cc-switch/cc-switch.db`
（`providers.meta.apiFormat`、`provider_endpoints`、`proxy_config`、
`settings_config.env`）——只借鉴字段思想，不做导入。

## 2. 目标与非目标

目标：
- AI 配置新增协议类型，支持 `openai_chat`（现状）+ `anthropic` + `openai_responses`。
- 两级出口代理：配置级 `proxy_url` + 系统设置全局默认（仅管理员）。
- 联通测试按协议分支探测，失败文案 vendor-neutral（不出现供应商名）。

非目标（明确不做）：cc-switch 一键导入；单供应商多 endpoint 自动优选；
熔断/重试/计费；思考探测在新协议上的适配（phase 1 直接标记不支持）。

## 3. 协议设计（`api_format`）

AI 配置新增 `api_format` 字段，`openai_chat | anthropic | openai_responses`，
默认 `openai_chat`（存量零迁移成本）。非法/脏数据读时回退 `openai_chat`；
写入口用 Literal 建模层拦截。

### 3.1 地址规则（三种协议统一）

前缀归一化（复用既有 `_probe_prefix`，扩展剥离后缀）：
`…/chat/completions`、`…/messages`、`…/responses`、`…/models`
结尾一律还原为前缀；再按协议拼真实端点。完整地址直测天然成立，
不新增 `is_full_url` 字段。

### 3.2 各协议请求/解析/错误映射

- `openai_chat`：保持现状。`GET {p}/models` → `POST {p}/chat/completions`
 （Bearer，`response_format=json_object`，400 命中特征自动降级纯提示词重试）。
  `probe_mode`（auto/models/chat）仅在此协议下生效，UI 仅此时展示。
- `anthropic`：`POST {p}/messages`，头 `x-api-key` + `anthropic-version:
  2023-06-01`；体 `{model, max_tokens, messages}`（max_tokens 复用生成侧
  4000 基准；探测用 1）。解析取 `content[]` 中 `type=text` 块拼接。
  无 `response_format`，JSON 约束走纯提示词（即现有 400 降级后的路径，
  anthropic 直接用该路径发起）。401=Key 无效；400=模型名/参数被拒并附
  上游摘要；404=地址路径问题。无 `/models`，联通测试单发 POST，
  `probe_mode` 在此协议下隐藏。
- `openai_responses`：`POST {p}/responses`（Bearer）；体 `{model, input,
  max_output_tokens}`，其中 system 消息折入 `instructions`，其余
  user/assistant 按 `{role, content}` 直传。解析取 `output[] → type=message
  → content[] type=output_text → text` 拼接，兼容易 `output_text` 聚合字段。
  错误映射同 anthropic（401/400/404）。无 `/models` 探测，单发 POST，
  `probe_mode` 隐藏。

### 3.3 代码形态

`ai_assist.py` 内新增协议适配函数（顺从本模块函数式风格，不引入类）：

- `_protocol_spec(api_format) -> dict`：`{path, headers(api_key), build_body,
  parse_text}`，未知协议回退 openai_chat。
- `_call_llm`：候选 URL 改由 spec 拼（非 openai 协议单 URL，不做版本盲猜）；
  `response_format` 仅 openai_chat 携带；截断判定按协议切换
 （chat 用既有 `_is_truncated`，anthropic 看 `stop_reason=="max_tokens"`，
  responses 看 `status=="incomplete"`）。
- `test_connectivity(..., probe_mode)`：按协议分支；anthropic/responses
  忽略 probe_mode（固定单 POST），detail 标注实际协议与测试地址。
- `thinking_probe.probe_thinking`：非 openai_chat 直接返回不支持
  （`thinking_meta.supported=false`），AI 辅助照常可用，只是不开思考开关。

## 4. 代理设计（两级）

- 配置级 `proxy_url`（String(500), nullable）：`http(s)://host:port`，
  含凭证写法提示用户改走全局/环境变量。调用侧用
  `httpx.AsyncHTTPTransport(proxy=proxy_url)`（httpx 0.27 无 `proxy=`
  直传参数，必须走 transport；联通测试与 `_call_llm` 共用一个
  `_client_for(proxy_url, timeout)` 构造器）。
- 全局默认：系统设置新增 `ai_default_proxy`（str，组 "AI 出站安全"，
  仅管理员页可见可改），语义与既有 `ai_timeout_s` 一致（页面值优先于环境变量）。
- 优先级：配置 `proxy_url` > 系统设置 `ai_default_proxy` > 环境变量
  `MOCKAPI_AI_PROXY_URL` > httpx 默认 `trust_env`（容器级 HTTP(S)_PROXY 继续有效）。
- SSRF 私网检查不受影响：代理只改变出口，不改变"目标地址是否私网"的判定；
  指向 cc-switch 本地网关（`127.0.0.1:15721` 类）仍需既有"允许 AI 访问私网地址"开关。
- 明文落库（与 `system_settings.value` 现状一致），spec 已知局限：后续如需加密另起需求。

## 5. 数据与接口变更

- alembic 0025：`mockplat_ai_configs` 加 `api_format`（String(20), 非空,
  server_default `openai_chat`）+ `proxy_url`（String(500), nullable）。
- `AIConfigPayload/Update/Read`：`api_format: Literal[...] = "openai_chat"` /
  Optional / str；`proxy_url: str | None = None`（超长/空白按既有 base_url
  校验惯例：全空白视为未填→None）。
- `resolve_ai_settings`：`AISettings` 新增 `api_format`、`proxy_url`
  属性；env 兜底新增 `MOCKAPI_AI_API_FORMAT`（默认 openai_chat），
  env 代理走第 4 节优先级链。
- `test-connectivity` 返回结构不变（`ok/url/models/tried/detail`），
  detail 首句标注协议（如 `〔Anthropic 协议〕连通失败：…`）。

## 6. 前端变更

- AI 配置对话框：新增"协议类型"下拉（openai_chat / anthropic /
  openai_responses，附一句话说明各自端点）；新增"出口代理"输入框
  （placeholder `http://127.0.0.1:7890（选填，需翻墙或走网关时填写）`）；
  "连通测试"下拉仅当协议为 openai_chat 时展示。
- 表格不新增列（已拥挤），失败弹窗追加一行"协议：xxx / 探测方式：xxx"。
- 系统设置页："AI 出站安全"组新增全局默认出口代理（复用既有 SETTING_DEFS
  渲染，无需定制组件）。

## 7. 测试计划

- 单测（mock httpx + `_check_outbound_url`）：3 协议 ×（成功 / 401 / 400 /
  404 / HTML 网页）：断言分支、detail 无 HTML 倾倒、无供应商名；
  proxy 透传：断言 transport 收到期望 proxy（配置覆盖全局、全覆盖环境变量）；
  脏数据 `api_format="xxx"` 回退 openai_chat；完整地址（`…/messages` 结尾）
  不双拼。
- 回归：`tests/test_ai_assist.py` 全过；`vue-tsc --noEmit` 干净。
- 手工：用真实 Key 任选两种协议各跑一次联通测试（token 消耗约 1~2 token/次）。

## 8. 风险与回滚

- 存量配置默认 openai_chat，行为零变化；回滚只需 alembic downgrade 0025。
- Responses 输出结构各家差异大，解析函数做三级回退（message 块 →
  output_text 聚合 → 全文截断 150 字），保证不抛 500。
- Anthropic 无 json 模式：生成提示词强制 JSON 的 burden 回到 prompt，
  本地试运行校验兜底（render_ok=false 照常回喂，最多 max_attempts 轮）。
