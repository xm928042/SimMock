"""P3 错误键批次 3：AI 配置与会话 / 授权 / 响应模板 / 导入导出。"""

ENTRIES = [
    # ---- AI 会话 ----
    ("AI 会话不存在", "errors.ai.conversationNotFound", "The AI conversation does not exist"),
    ("该 AI 配置未开放个人使用，请联系管理员", "errors.ai.configNotPersonal",
     "This AI configuration is not available for personal use; contact your administrator"),
    ("AI 会话 {} 不存在（或类型不匹配：模板/SQL 会话不通用）", "errors.ai.conversationMissingOrWrongKind",
     "AI conversation {p1} does not exist (or has the wrong kind: template and SQL "
     "conversations are not interchangeable)"),

    # ---- AI 配置 ----
    ("AI 配置不存在", "errors.ai.configNotFound", "The AI configuration does not exist"),
    ("AI 配置 {} 不存在", "errors.ai.configMissing", "AI configuration {p1} does not exist"),
    ("项目 AI 配置 {} 不存在", "errors.ai.projectConfigMissing",
     "Project AI configuration {p1} does not exist"),
    ("AI 系统配置 {} 不存在", "errors.ai.systemConfigMissing",
     "System AI configuration {p1} does not exist"),
    ("AI 配置「{}」密文无效（加密密钥已变更？），请复制新建并填写 Key", "errors.ai.configCipherInvalid",
     "The stored secret of AI configuration “{p1}” cannot be decrypted (has the encryption key "
     "changed?); copy it into a new configuration and enter the key again"),
    ("AI 配置「{}」无可用 Key，请复制新建并填写 Key", "errors.ai.configNoKey",
     "AI configuration “{p1}” has no usable key — copy it into a new configuration and enter the key"),
    ("API Key 不能为空（新建本项目配置必填）", "errors.ai.keyRequiredOnCreate",
     "The API key is required when creating a project configuration"),
    ("API Key 不支持直接修改，轮换请复制新建（旧 Key 永不复制）", "errors.ai.keyImmutable",
     "The API key cannot be edited in place; to rotate it, copy the configuration into a new one "
     "(the old key is never copied)"),
    ("API Key 密文无效，请重新保存", "errors.ai.keyCipherInvalid",
     "The stored API key cannot be decrypted — save it again"),
    ("模型名不能为空", "errors.ai.modelRequired", "The model name cannot be empty"),
    ("出口代理不可用：{}", "errors.ai.proxyUnavailable", "The egress proxy is unavailable: {p1}"),
    ("没有探测该 AI 配置的权限", "errors.ai.probeForbidden",
     "You do not have permission to probe this AI configuration"),
    ("系统授权行只读，请联系管理员", "errors.ai.systemGrantReadOnly",
     "System grant rows are read-only — please contact an administrator"),
    ("配置「{}」的 Key 由系统托管，项目侧不支持单独连通测试", "errors.ai.systemKeyNoProbe",
     "The key of configuration “{p1}” is managed by the system; connectivity cannot be tested "
     "from the project side"),
    ("该系统配置托管 Key 密文无效，请重新保存托管 Key 后再测", "errors.ai.managedKeyCipherInvalid",
     "The managed key of this system configuration cannot be decrypted — save the managed key "
     "again before testing"),
    ("该系统配置未保存托管 Key：请在本次测试中提供 Key，或先保存托管 Key",
     "errors.ai.managedKeyMissing",
     "This system configuration has no managed key yet: provide a key for this test, or save a "
     "managed key first"),

    # ---- 授权 ----
    ("该授权不存在", "errors.grant.notFound", "The grant does not exist"),
    ("该用户授权不存在", "errors.grant.userGrantMissing", "That user grant does not exist"),
    ("该个人授权不存在", "errors.grant.personalGrantMissing", "That personal grant does not exist"),
    ("授权写入冲突，请刷新后重试", "errors.grant.writeConflict",
     "The grant was modified concurrently — refresh and try again"),

    # ---- 数据源 ----
    ("数据源 {} 不存在", "errors.datasource.notFound", "Datasource {p1} does not exist"),
    ("数据源预设 {} 不存在", "errors.datasourcePreset.notFound",
     "Datasource preset {p1} does not exist"),
    ("预设「{}」尚未通过联通测试，通过后再授权个人", "errors.datasourcePreset.notTested",
     "Preset “{p1}” has not passed a connectivity test yet; grant it to individuals after it passes"),

    # ---- 操作 ----
    ("操作 {} 不存在", "errors.bankOp.notFound", "Operation {p1} does not exist"),

    # ---- 响应模板 ----
    ("响应模板 {} 不存在", "errors.example.notFound", "Response stub {p1} does not exist"),
    ("版本不存在", "errors.example.versionNotFound", "The version does not exist"),
    ("If-Match 不能为空", "errors.example.ifMatchRequired", "If-Match cannot be empty"),
    ("If-Match 版本号必须是数字", "errors.example.ifMatchNotNumeric",
     "The If-Match version must be a number"),
    ("source 仅支持 manual / ai_apply", "errors.example.badSource",
     "source only supports manual / ai_apply"),
    ("模板已被他人修改（当前版本 {}，提交版本 {}），请刷新后重试", "errors.example.versionConflict",
     "Someone else modified this stub (current version {p1}, submitted version {p2}) — refresh and "
     "try again"),
    ("{} 请求一般不带 body，Body 条件永不命中；请先清除 Body 条件，或把接口改为 POST/PUT/PATCH 后再配。",
     "errors.example.bodyCondOnMethod",
     "A {p1} request normally has no body, so a Body condition will never match; clear the Body "
     "condition, or change the API to POST/PUT/PATCH before configuring it"),
    ("响应体 {} 字符超过上限 {} 字符；存量模板未修改可原样保存，修改时请精简到上限以内",
     "errors.example.bodyTooLarge",
     "The response body is {p1} characters, over the {p2}-character limit; an existing stub can be "
     "saved unchanged, but trim it below the limit when editing"),
    ("响应头总大小 {} 字节超过上限 {} 字节（256KB）；存量模板未修改可原样保存，修改时请精简响应头",
     "errors.example.headersTooLarge",
     "The response headers total {p1} bytes, over the {p2}-byte (256KB) limit; an existing stub can "
     "be saved unchanged, but trim the headers when editing"),

    # ---- 导入 ----
    ("导入内容必须是 JSON 对象", "errors.import.notObject", "The import payload must be a JSON object"),
    ("导入包超过 10MB 上限，请拆分后导入", "errors.import.tooLarge",
     "The import bundle exceeds the 10MB limit — split it and import again"),
    ("不支持的 schema_version={}，支持 {}", "errors.import.badSchemaVersion",
     "Unsupported schema_version={p1}; supported: {p2}"),
    ("单次导入接口数超过 2000 上限，请拆分后导入", "errors.import.tooManyApis",
     "A single import exceeds the 2000-API limit — split it and import again"),
    ("导入包内 matches 正则过多（超过 {} 条），请拆分导入", "errors.import.tooManyMatches",
     "The bundle contains too many match regexes (over {p1}) — split the import"),
    ("导入包内 regex 接口过多（超过 {} 个），请拆分导入", "errors.import.tooManyRegexApis",
     "The bundle contains too many regex APIs (over {p1}) — split the import"),
    ("该 Token 为只读，不可导入", "errors.import.readOnlyToken",
     "This token is read-only and cannot import"),
    ("非法 API 条目：{}", "errors.import.badApiEntry", "Invalid API entry: {p1}"),
    ("apis 字段必须是数组", "errors.import.apisNotArray", "The apis field must be an array"),
    ("apis 元素必须是对象", "errors.import.apiNotObject", "Each apis element must be an object"),
    ("directories 字段必须是数组", "errors.import.dirsNotArray",
     "The directories field must be an array"),
    ("directories 元素必须是字符串", "errors.import.dirNotString",
     "Each directories element must be a string"),
    ("examples 元素必须是对象", "errors.import.exampleNotObject",
     "Each examples element must be an object"),
    ("example 「{}」字段不合法：{}", "errors.import.badExampleField",
     "Invalid field in example “{p1}”: {p2}"),
    ("字段 {} 必须是整数，收到 {}", "errors.import.fieldNotInt",
     "Field {p1} must be an integer, got {p2}"),
    ("接口 {} {} 的 match_type 非法：{}", "errors.import.badMatchType",
     "API {p1} {p2} has an invalid match_type: {p3}"),
    ("接口 {} {} 的 {} 第 {} 步 timeout_ms 非法（需为 100~30000 之间的整数毫秒）",
     "errors.import.badStepTimeout",
     "API {p1} {p2}: step {p3} #{p4} has an invalid timeout_ms (an integer between 100 and "
     "30000 milliseconds)"),
    ("接口 {} {} 的 {} 非法（须为元素含 op_id 的列表，上限 10）", "errors.import.badStepList",
     "API {p1} {p2}: {p3} is invalid (must be a list of items containing op_id, at most 10)"),
    ("接口 {} {} 的模板「{}」：{}", "errors.import.badStub",
     "API {p1} {p2}, stub “{p3}”: {p4}"),
    ("接口 {} {}：{}", "errors.import.badApi", "API {p1} {p2}: {p3}"),
    ("接口 {} 的 path 超过 255 字符（{}）", "errors.import.pathTooLong",
     "The path of API {p1} exceeds 255 characters ({p2})"),

    # ---- OpenAPI ----
    ("OpenAPI 内容必须是 JSON 对象", "errors.openapi.notObject",
     "The OpenAPI payload must be a JSON object"),
    ("OpenAPI 缺少 paths 或为空", "errors.openapi.noPaths", "The OpenAPI document has no paths"),
    ("OpenAPI 中没有可导入的接口", "errors.openapi.noOperations",
     "The OpenAPI document contains no importable operations"),
    ("仅支持 OpenAPI 3.x，收到 openapi={}", "errors.openapi.badVersion",
     "Only OpenAPI 3.x is supported; got openapi={p1}"),
]
