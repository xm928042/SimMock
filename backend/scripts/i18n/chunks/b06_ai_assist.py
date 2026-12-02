"""P3 错误键批次 6：AI 助手的配置校验与上游响应解析。"""

ENTRIES = [
    # ---- 网络（与步骤执行器共用）----
    ("{} 解析到 {}（内网/环回地址，SSRF 防护）", "errors.ssrf.privateAddress",
     "{p1} resolves to {p2} (internal/loopback address, SSRF protection)"),

    # ---- 未启用 ----
    ("AI 助手未启用：请在「个人 AI 配置」新增并启用配置；数据源查询也可使用管理员授权的系统配置",
     "errors.ai.assistDisabledBank",
     "The AI assistant is not enabled: add and enable a personal AI configuration; data source "
     "queries may also use a system configuration granted by an administrator"),
    ("AI 助手未启用：请在「个人 AI 配置」新增并启用配置，或让系统管理员为你授权系统配置",
     "errors.ai.assistDisabledProject",
     "The AI assistant is not enabled: add and enable a personal AI configuration, or ask an "
     "administrator to grant you access to a system configuration"),

    # ---- 入参校验 ----
    ("{}不能为空（或全空白）", "errors.ai.fieldRequired",
     "{p1_en} cannot be empty (or all whitespace)"),
    ("{}必须是 http(s) URL", "errors.ai.fieldNotHttpUrl", "{p1_en} must be an http(s) URL"),
    ("{}端口不合法（应为 1-65535 的整数）", "errors.ai.fieldBadPort",
     "{p1_en} port is invalid (must be an integer between 1 and 65535)"),
    ("{}不能包含账号密码", "errors.ai.fieldHasCredentials",
     "{p1_en} cannot contain a username or password"),
    ("intent 不能为空", "errors.ai.intentRequired", "intent cannot be empty"),
    ("出口代理地址无效（须以 http:// 或 https:// 开头）：{}。请检查 AI 配置的出口代理、系统设置全局代理或 SIMMOCK_AI_PROXY_URL 环境变量",
     "errors.ai.badProxyUrl",
     "The egress proxy address is invalid (it must start with http:// or https://): {p1}. Check "
     "the AI configuration's egress proxy, the global proxy in system settings, or the "
     "SIMMOCK_AI_PROXY_URL environment variable"),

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
    ("当前上下文估算约 {} tokens，超出所选 AI 配置的上下文窗口（{} tokens）。请在 AI 配置中调大上下文窗口、切换更大窗口的模型，或在编辑器中仅选中需要修改的局部片段",
     "errors.ai.contextWindowExceeded",
     "Estimated context size (~{p1} tokens) exceeds the selected AI configuration's context window "
     "({p2} tokens). Increase the context window in AI settings, switch to a model with a larger "
     "window, or select only the snippet to edit"),
    ("AI 输出陷入重复（同一段内容反复生成），已中止。这通常是需求描述有歧义或触发了模型的退化生成 —— 请把需求写得更具体，或分步生成",
     "errors.ai.outputRepetition",
     "The AI output fell into a repetition loop (the same passage generated over and over), so it "
     "was stopped. This usually means the requirement is ambiguous or triggered degenerate "
     "generation — describe the requirement more concretely, or generate in steps"),

    # ---- 客户端构造 / 上游错误尾巴 ----
    ("创建 HTTP 客户端失败：{}: {}", "errors.ai.clientCreateFailed",
     "Failed to create the HTTP client: {p1}: {p2}"),
    ("{}；该错误重试不会好转，请先在「个人 AI 配置」或「系统设置 → AI 配置」修正",
     "errors.ai.upstreamNotRetryableProject",
     "{p1}; retrying will not help — fix it under Personal AI settings or Settings → AI configuration"),
    ("{}；该错误重试不会好转，请先检查「个人 AI 配置」或「系统设置 → AI 配置」",
     "errors.ai.upstreamNotRetryableBank",
     "{p1}; retrying will not help — check Personal AI settings or Settings → AI configuration"),
    ("{}不能包含控制字符（换行、制表符等）", "errors.ai.fieldHasControlChars",
     "{p1_en} cannot contain control characters (newlines, tabs, etc.)"),
    ("{}格式不合法：{}", "errors.ai.fieldMalformedUrl",
     "Invalid format for {p1_en}: {p2}"),

    # ---- AI 图片（Task 11）----
    ("AI 图片功能已关闭，请联系管理员开启", "errors.ai.imageDisabled",
     "AI image uploads are disabled; ask an administrator to enable them"),
    ("图片格式不支持或像素超限：仅接受 PNG / JPEG / WebP 静态图，且不超过 40MP",
     "errors.ai.imageUnsupported",
     "Unsupported image: only static PNG, JPEG and WebP are accepted, and the image must not "
     "exceed 40 megapixels"),
    ("{} 为 {}MB，超过单张图片上限 {}MB", "errors.ai.imageTooLarge",
     "{p1} is {p2}MB, over the {p3}MB per-image limit"),
    ("一次最多上传 {} 张图片（本次 {} 张）", "errors.ai.imageCountExceeded",
     "At most {p1} images per upload (got {p2})"),
    ("图片存储已用 {}MB，本次上传后将超过个人配额 {}MB", "errors.ai.imageQuotaExceeded",
     "Image storage uses {p1}MB; this upload would exceed your {p2}MB quota"),
    ("图片暂时无法读取，请稍后重试", "errors.ai.imageUnavailable",
     "The image is temporarily unavailable; try again later"),
    # ---- AI 图片消息绑定（Task 12）----
    ("图片不存在或不可用", "errors.ai.imageInvalid",
     "The image does not exist or is unavailable"),
    ("图片已过期，请重新上传", "errors.ai.imageExpired",
     "The image has expired; upload it again"),
    ("当前模型不支持图片输入，请换用支持视觉的模型或移除图片",
     "errors.ai.visionUnsupported",
     "The current model does not support image input; switch to a "
     "vision-capable model or remove the images"),
]
