"""P3 错误键批次 6：AI 助手的配置校验与上游响应解析。"""

ENTRIES = [
    # ---- 网络（与步骤执行器共用）----
    ("{} 解析到 {}（私网/环回地址，SSRF 防护）", "errors.ssrf.privateAddress",
     "{p1} resolves to {p2} (private/loopback address, SSRF protection)"),

    # ---- 未启用 ----
    ("AI 助手未启用：请在「数据银行 → AI 配置」添加并激活 AI 供应商配置（或在部署环境配置 MOCKAPI_AI_* 环境变量）",
     "errors.ai.assistDisabledBank",
     "The AI assistant is not enabled: add and activate an AI provider configuration under Data "
     "bank → AI configuration (or set the MOCKAPI_AI_* environment variables in the deployment "
     "environment)"),
    ("AI 助手未启用：请在「项目设置 → AI 与数据」添加 AI 供应商配置（或在部署环境配置 MOCKAPI_AI_* 环境变量）",
     "errors.ai.assistDisabledProject",
     "The AI assistant is not enabled: add an AI provider configuration under Project settings → "
     "AI and data (or set the MOCKAPI_AI_* environment variables in the deployment environment)"),

    # ---- 入参校验 ----
    ("{}不能为空（或全空白）", "errors.ai.fieldRequired",
     "{p1} cannot be empty (or all whitespace)"),
    ("{}必须是 http(s) URL", "errors.ai.fieldNotHttpUrl", "{p1} must be an http(s) URL"),
    ("{}不能包含账号密码", "errors.ai.fieldHasCredentials",
     "{p1} cannot contain a username or password"),
    ("intent 不能为空", "errors.ai.intentRequired", "intent cannot be empty"),
    ("出口代理地址无效（须以 http:// 或 https:// 开头）：{}。请检查 AI 配置的出口代理、系统设置全局代理或 MOCKAPI_AI_PROXY_URL 环境变量",
     "errors.ai.badProxyUrl",
     "The egress proxy address is invalid (it must start with http:// or https://): {p1}. Check "
     "the AI configuration's egress proxy, the global proxy in system settings, or the "
     "MOCKAPI_AI_PROXY_URL environment variable"),

    # ---- 上游地址 ----
    ("AI 服务地址不可用：{}（base_url={}）", "errors.ai.endpointUnavailableWithBase",
     "The AI service endpoint is unavailable: {p1} (base_url={p2})"),

    # ---- 上游响应解析 ----
    ("AI 服务响应格式异常：{}", "errors.ai.badResponse",
     "Unexpected AI service response format: {p1}"),
    ("AI 服务响应格式异常：响应体不是 JSON 对象", "errors.ai.badResponseNotObject",
     "Unexpected AI service response format: the body is not a JSON object"),
    ("AI 服务响应格式异常：缺少 content 数组", "errors.ai.badResponseNoContentArray",
     "Unexpected AI service response format: the content array is missing"),
    ("AI 服务响应缺少文本内容（content 中无 text 块）", "errors.ai.emptyTextAnthropic",
     "The AI service response has no text content (no text block in content)"),
    ("AI 服务响应缺少文本内容（output 中无文本块）", "errors.ai.emptyTextResponses",
     "The AI service response has no text content (no text block in output)"),
    ("AI 服务响应缺少文本内容（choices[0].message.content 为空或非文本）",
     "errors.ai.emptyTextChat",
     "The AI service response has no text content (choices[0].message.content is empty or not "
     "text)"),

    # ---- 生成质量 ----
    ("AI 回复因 max_tokens 上限被截断（finish_reason=length），无法构成完整 JSON——当前预算：{}。可在 AI 配置里调大该配置的 token 预算，或简化需求/分步生成",
     "errors.ai.truncatedByMaxTokens",
     "The AI reply was truncated by the max_tokens limit (finish_reason=length) and cannot form "
     "complete JSON — current budget: {p1}. Raise this configuration's token budget, or simplify "
     "the requirement / generate in steps"),
    ("AI 输出陷入重复（同一段内容反复生成），已中止。这通常是需求描述有歧义或触发了模型的退化生成 —— 请把需求写得更具体，或分步生成",
     "errors.ai.outputRepetition",
     "The AI output fell into a repetition loop (the same passage generated over and over), so it "
     "was stopped. This usually means the requirement is ambiguous or triggered degenerate "
     "generation — describe the requirement more concretely, or generate in steps"),

    # ---- 客户端构造 / 上游错误尾巴 ----
    ("创建 HTTP 客户端失败：{}: {}", "errors.ai.clientCreateFailed",
     "Failed to create the HTTP client: {p1}: {p2}"),
    ("{}；该错误重试不会好转，请先在「项目设置 → AI 与数据」修正",
     "errors.ai.upstreamNotRetryableProject",
     "{p1}; retrying will not help — fix it under Project Settings → AI & Data"),
    ("{}；该错误重试不会好转，请先在「数据银行 → AI 配置」修正",
     "errors.ai.upstreamNotRetryableBank",
     "{p1}; retrying will not help — fix it under Data Bank → AI configuration"),
    ("{}不能包含控制字符（换行、制表符等）", "errors.ai.fieldHasControlChars",
     "{p1} cannot contain control characters (newlines, tabs, etc.)"),
    ("{}格式不合法：{}", "errors.ai.fieldMalformedUrl",
     "Invalid format for {p1}: {p2}"),
]
