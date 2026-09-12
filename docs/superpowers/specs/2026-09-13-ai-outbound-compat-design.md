# AI 出站兼容重做设计（V3 瘦身版 + 源码对照修正）

- 日期：2026-09-13
- 状态：已评审（产品/架构/UI 三方审计：有条件通过），待实现
- 背景：zen 免费通道 400（`free tier can only be used in OpenCode` /
  `MissingSessionID`）。根因：数据银行服务端裸调，无客户端指纹。
- 对标：farion1231/cc-switch 源码（`src-tauri/src/proxy/`，
  取证日期 2026-09-13，文件：forwarder.rs 5525 行 / provider.rs 1657 行 /
  providers/gemini.rs 446 行 / opencode_config.rs 468 行 / session.rs 459 行 /
  provider_router.rs 637 行 / providers/adapter.rs）。

## 0. 目标与非目标

目标：用户填 `base_url + key + model` 三件套即可用上常用 AI 平台；
协议、输出格式、特殊请求头自动搞定。无预设表、无市场、无模板，
兼容知识进代码。

P0 协议：`openai_chat` / `anthropic` / `openai_responses` /
`openai_compat_generic` / `gemini`。

非目标（P1）：预设市场与导入导出、独立健康表、调用级临时切换、
新协议、费用显示、数据源搬家、跨供应商自动故障转移、熔断器。

## 1. 通用连接：三件套 + 自动探测

`mockplat_ai_configs` 加列（不建新表，expand-contract，见 §6）：

- `api_format`：`auto`（默认）| `openai_chat` | `anthropic` |
  `openai_responses` | `gemini`。`auto` 按
  responses → chat → anthropic → gemini 顺序探测，首个通过者锁定并回写。
- `extra_headers` JSON：手工兜底。黑名单制：拒绝 `authorization` /
  `x-api-key` 等鉴权头改写，其余放行（抄 cc-switch `flatten` 思想，
  见 `provider.rs:962 OpenCodeProviderOptions`）。
- `endpoint_style`：`prefix`（默认）| `full_url`，贴完整地址也能认。
- `probe_result` JSON：探测结论缓存（协议/端点/特殊头），下次直用。
- `key_version`：预留密钥轮换（架构审计 P1，原样保留字段，P0 只写 1）。

域名兼容表（代码常量 `COMPAT_RULES`，对标 cc-switch 本地库全量）：

| 域名 | 协议 | 特殊处理 | 指纹状态 |
|---|---|---|---|
| `opencode.ai/zen` | openai_responses/openai_chat | 见 §1.1 实验门 | 待验证 |
| `api.deepseek.com` | anthropic（/anthropic 后缀）/ openai_chat | 后缀识别 | 已实测 |
| `ark.cn-beijing.volces.com` | anthropic/openai_chat | 多接入点原样透传 | 已实测 |
| `openrouter.ai/api` | anthropic | 无 | 已实测 |
| `tokeasy.ai/v1` | openai_chat 透传 | 无 | 已实测 |
| `apihub.agnes-ai.com/v1` | openai_chat | 无 | 已实测 |
| `generativelanguage.googleapis.com` | gemini | 双头+URL 去重（抄 gemini.rs） | 待测 |

### 1.1 zen 实验门（P0 第一个动作，源码对照修正）

cc-switch 源码 5 文件 grep `x-opencode-session` 零命中；其免费通道
走通靠的是透传官方客户端原始请求（`forwarder.rs:2025` 有序原位替换
auth 头，保持客户端原始顺序），而非补静态头。因此 V3 原方案
`headers: {x-opencode-session: config_uuid}` 是否有效未经证实。

开工前跑三组对照（同 key）：无头 / 静态 UUID 头 / 官方指纹透传
（`x-goog-api-client` 类思路）。按结果定实现：
有效则 `required_headers` 落 COMPAT_RULES；无效则 zen 标记为
"需官方客户端透传，服务端直调不支持"，probe_report 明示，
不再投入。若有效，头值来源 `per_config_uuid`（首次生成存库复用，
满足上游 stable 要求）。

## 2. 协议适配层（`backend/app/ai_providers/`，照抄 adapter.rs）

```text
base.py（接口照抄 ProviderAdapter：name / extract_base_url /
  extract_auth / build_url / get_auth_headers /
  needs_transform（默认 False）/ transform_request / transform_response；
  另加数据银行特有：probe / supports_thinking / supports_json_mode /
  output_limit_field / required_headers）
openai_chat.py / anthropic.py / openai_responses.py（现状搬入）
openai_compat_generic.py（新增，tokeasy/火山/智谱类）
gemini.py（新增，抄 gemini.rs：x-goog-api-key + x-goog-api-client 双头；
  build_url 做 /v1beta 去重而非盲猜；:generateContent 后缀）
registry.py（protocol 名 → Adapter；auto 探测顺序可配）
```

规则：headers = 协议默认头 + COMPAT_RULES 特殊头 + 实例
extra_headers，三层合并（全局<预设<实例<调用），快照锁定；
secret 与非 secret 分级，secret 永不落库落日志落报错摘要。
`supports_json_mode=false` 的平台直接不发 response_format
（替代 400 正则降级）。存量参数名别名映射 + Deprecation 警告一版。
thinking 注入、temperature 等由 Adapter 声明能力，
probe 矩阵按协议过滤。

## 3. 出站健壮性最小集（第 3 节已瘦身）

1. 重试：仅瞬时错（status==0 / 429 / 502 / 503 / 504），最多 1 次；
   400 永不重试，按政策分类报错（分类词库：可转移/不可转移，
   本阶段不可转移直接给"换配置"指引，不做自动转移）。
2. 并发修正：去掉 `_last_usage/_last_raw_output` 模块全局变量，
   改请求级上下文（并发正确性 bug，非功能）。
3. SSRF 修正：有代理时跳过目标 IP 拦截、转而强校验 `proxy_url`
   自身；DNS 换 `getaddrinfo`；顺手做，不单独立项。
4. 日志底线：`ai_request_logs` 建表，默认仅元数据（状态码/延迟/
   token/费用/错误摘要截断）+ 脱敏 + TTL 30 天；原文默认不存。
5. 健康显示：只读聚合（成功率/最后错误/连续失败数），
   不做自动熔断动作，不建独立健康表。

砍掉：内存熔断器、转移队列、priority 排序、opt-in 开关、
采样开关与分区归档、项目页拖拽排序（项目页只剩表格 CRUD +
开关 + 测试按钮）。

## 4. 连通测试

`probe_mode` 保留 auto/models/chat，探什么用什么协议
（responses 不再拼 `/models`）。`probe_report` 四项：
端点/协议/头完整性/政策风险，文案面向小白
（如"检测到 OpenCode 平台，已自动补上会话头"）。
生产 key 探测明示计费风险 + 沙箱 dry-run 选项。
指纹脚本 `backend/benchmark/provider_fingerprint.py` 定位为
开发调试工具：新平台上线前跑一次，报告贴 COMPAT_RULES 注释。

## 5. 配置归属三级

- 系统级：全局默认（默认模型/代理/超时/SSRF，沿用 SETTING_DEFS；
  旧 ai_* 键冻结只读并注明下线版本）+ COMPAT_RULES 版本说明。
  不做实例池（无预设故无池）。
- 项目级：AI 队列退化为"配置列表 + 激活一条"（单激活语义保留，
  失败时给"换哪条"指引）；允许覆盖模型名。P0 只做 AI，数据源不动。
- 调用级：抽屉内只读展示 + 本次微调（benchmark 全局变量 hack
  转正为正规参数对象）；临时切换延 P1。
- 优先级链：调用 > 项目 > 系统 > 环境变量 > 代码默认；
  `resolve_ai_settings` 按此重写并单测锁定；深合并语义
  （headers 合并、模型覆盖、调用层可清空标记）写入实现。
- 旧 URL 兼容代理保留一版；`_activate` 单互斥约束保留
  （不再改队列语义）；前端旧入口标 Deprecated。

## 6. 测试验收

- 三协议行为快照测试锁定（重构前后逐项比对）。
- 政策 400 分级 + 永不重试单测。
- 加列迁移 dry-run 行数校验 + 回滚演练（expand-contract，
  旧表只读保留一版）。
- zen 指纹实验报告进附录（§1.1 门控）。
- 预设回归：每协议至少一条 models 或最小对话探测
  （mock + 实网两档，实网需 key，CI 跳过）。
- `is_active` 并发双激活：DB 部分唯一索引。

## 7. 前端（MVP）

- 系统页：AI 独立子 tab（与 SETTING_DEFS 自动渲染物理隔离）；
  全局默认表单复用自动渲染；一行"内置兼容平台版本说明"。
  不做卡片墙。
- 项目页"AI" tab：配置表格 CRUD（三件套 + 协议 auto 下拉 +
  测试按钮 + 健康灯配文字 + 开关）+ 一行因果链生效预览
  （"用 X，因 Y 跳过 Z"）；窄屏折叠非关键列。
- 抽屉：1865 行不加码，只做状态显示 + 一键跳转；
  生效条显示供应商/模型/延迟（窄屏只留模型 + 状态点）；
  错误卡两类（政策 400 跳队列指定条目 / 网络错显示重试状态），
  每卡有且仅有一个主按钮；扩展头输入复用 KvEditor +
  下拉预设 + 脱敏 + 提交校验；健康灯/开关/拖拽色盲与键盘友好。

## 8. 助手兼容矩阵

| 能力 | 现状 | 目标 |
|---|---|---|
| 协议 | 三写死 | Adapter 注册表，generic/gemini 即插 |
| 请求头 | 固定两头 | 三层合并 + 会话策略 + secret 分级 |
| thinking | 仅 chat | Adapter 声明 supports_thinking |
| response_format | 400 正则降级 | supports_json_mode，不支持直接不发 |
| max_tokens 参数名 | 三分支手写 | output_limit_field 声明 |
| benchmark 覆盖 | 全局变量 | 调用级覆盖对象 |
| 错误 | 正则关键词 | 结构化（policy/auth/ratelimit/network/param） |

## 9. 审计追溯

- 产品审计（有条件通过）：session_policy 不可执行→收敛三档；
  400 重试与转移矛盾→分级且 P0 不转移；迁移无回滚→expand-contract；
  priority/weight 冗余→只留单激活；endpoint_style 重复→合并 url_style。
- 架构审计（有条件通过）：全局变量→请求级上下文；代理链 SSRF→§3.3；
  DB 熔断→砍；日志膨胀→§3.4；密钥无版本→key_version；
  头模板 DSL→黑名单制。
- UI 审计（有条件通过）：抽屉不加码；独立子 tab；墙表合一为表；
  KvEditor 复用；错误卡单主按钮；排序改按钮（已随转移队列一起砍）；
  健康总览三数字 + sparkline；因果链预览。
- 源码对照（cc-switch）：会话头零命中→§1.1 实验门；
  Adapter 接口照抄；gemini 双头 + URL 去重照抄；
  OpenCode options.headers/extra flatten→黑名单制；
  无预设表→支持砍预设；x-interaction-id/会话头先例→per_config_uuid；
  Codex OAuth 会话头与 zen 会话头非同一物（备注防混淆）。

## 附录 A：指纹实验记录（待 §1.1 执行后填写）

- 日期：
- key 前缀：
- 三组结果（无头/静态头/指纹透传）：
- 结论（COMPAT_RULES zen 行生效与否）：
