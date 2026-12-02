"""P3 错误键批次 5：步骤执行器（SQL / HTTP / Redis / 捕获规则 / SSRF）。"""

ENTRIES = [
    # ---- 网络与 SSRF ----
    ("域名无法解析：{}", "errors.ssrf.unresolvedHost", "Cannot resolve the domain: {p1}"),

    # ---- 上游响应与绑定占位 ----
    ("上游响应 :upstream.{} 不存在（{}），{}，或在步骤上设 required:false + fallback 兜底",
     "errors.step.upstreamBindMissing",
     "Upstream response :upstream.{p1} does not exist ({p2}); {p3}, or set required:false + "
     "fallback on the step to provide a default"),
    ("不支持的绑定占位 :upstream.{}（{}）", "errors.step.badUpstreamBind",
     "Unsupported binding placeholder :upstream.{p1} ({p2})"),
    ("绑定参数 :request.{} 缺失或非标量，无法注入 SQL", "errors.step.requestBindInvalid",
     "Binding parameter :request.{p1} is missing or not a scalar, so it cannot be injected into "
     "the SQL"),
    ("绑定参数 :response.{} 缺失或非标量，无法注入 SQL", "errors.step.responseBindInvalid",
     "Binding parameter :response.{p1} is missing or not a scalar, so it cannot be injected into "
     "the SQL"),
    ("不支持的绑定占位 :request.{}（仅支持 query/headers/body/path/method）",
     "errors.step.badRequestBind",
     "Unsupported binding placeholder :request.{p1} (only query/headers/body/path/method are "
     "supported)"),
    ("不支持的绑定占位 :response.{}（仅支持 status/body）", "errors.step.badResponseBind",
     "Unsupported binding placeholder :response.{p1} (only status/body are supported)"),
    ("上游响应 :upstream.{} 为 null，无法注入 SQL；请检查上游响应内容，或在步骤上设 required:false + fallback 兜底",
     "errors.step.upstreamNull",
     "Upstream response :upstream.{p1} is null and cannot be injected into the SQL; check the "
     "upstream response, or set required:false + fallback on the step to provide a default"),
    ("上游响应 :upstream.{} 是对象/数组，无法注入 SQL；请指定到具体字段（如 :upstream.api.12.body.order_id）",
     "errors.step.upstreamNotScalar",
     "Upstream response :upstream.{p1} is an object/array and cannot be injected into the SQL; "
     "point at a specific field (e.g. :upstream.api.12.body.order_id)"),

    # ---- 数据源与预设 ----
    ("数据源连接失败（详情见服务端日志）", "errors.step.datasourceConnectFailed",
     "Failed to connect to the datasource (see the server log for details)"),
    ("不支持的数据源类型 {}，可用类型：{}", "errors.step.unsupportedDatasourceType",
     "Unsupported datasource type {p1}; available types: {p2}"),
    ("操作 {} 引用的数据源不存在", "errors.step.operationDatasourceMissing",
     "The datasource referenced by operation {p1} does not exist"),
    ("引用的数据源预设不存在或已删除", "errors.step.presetMissing",
     "The referenced datasource preset does not exist or has been deleted"),
    ("预设「{}」需要个人授权，请联系管理员为你开通", "errors.step.presetNeedsGrant",
     "Preset “{p1}” requires a personal grant — ask an administrator to grant it"),
    ("连接数据源超时（{}s）", "errors.step.connectTimeout",
     "Timed out connecting to the datasource ({p1}s)"),
    ("postgres 数据源需要 asyncpg 驱动（pyproject 已声明，请安装依赖）",
     "errors.step.missingAsyncpgDriver",
     "postgres datasources need the asyncpg driver (declared in pyproject; please install the "
     "dependencies)"),
    ("redis 数据源需要 redis 驱动（pyproject 已声明，请安装依赖）",
     "errors.step.missingRedisDriver",
     "redis datasources need the redis driver (declared in pyproject; please install the "
     "dependencies)"),

    # ---- SQL ----
    ("SQL 不能为空", "errors.step.sqlEmpty", "The SQL cannot be empty"),
    ("SQL 无法解析", "errors.step.sqlUnparsable", "The SQL cannot be parsed"),
    ("UPDATE 语句无法解析表名", "errors.step.updateTableUnparsable",
     "The UPDATE statement's table name cannot be parsed"),
    ("DELETE 语句无法解析表名", "errors.step.deleteTableUnparsable",
     "The DELETE statement's table name cannot be parsed"),
    ("多表更新不支持行数预览", "errors.step.multiTablePreviewUnsupported",
     "Row-count preview is not supported for multi-table updates"),
    ("仅 UPDATE/DELETE 支持行数预览（INSERT 无条件可数）", "errors.step.previewOnlyUpdateDelete",
     "Row-count preview is only supported for UPDATE/DELETE (INSERT has no condition to count)"),
    ("查询超时（{}s）", "errors.step.queryTimeout", "Query timed out ({p1}s)"),
    ("查询超时（{}s），请优化 SQL 或调大 timeout_ms", "errors.step.queryTimeoutHint",
     "Query timed out ({p1}s) — optimize the SQL or increase timeout_ms"),
    ("查询执行失败（详情见服务端日志）", "errors.step.queryFailed",
     "Query execution failed (see the server log for details)"),
    ("写入超时（{}s），请调大 timeout_ms", "errors.step.writeTimeoutHint",
     "Write timed out ({p1}s) — increase timeout_ms"),
    ("写入执行失败（详情见服务端日志）", "errors.step.writeFailed",
     "Write execution failed (see the server log for details)"),

    # ---- Redis ----
    ("redis 仅允许只读命令，写入操作已拒绝", "errors.step.redisReadOnly",
     "redis only allows read-only commands; write operations are rejected"),
    ("redis 仅允许只读命令（{} 已拒绝）；可用：GET/HGETALL/LRANGE/SMEMBERS/ZRANGE/TTL 等",
     "errors.step.redisCommandDenied",
     "redis only allows read-only commands ({p1} was rejected); allowed: GET/HGETALL/LRANGE/"
     "SMEMBERS/ZRANGE/TTL and similar"),
    ("redis 命令不能为空（如 GET user:1）", "errors.step.redisCommandEmpty",
     "The redis command cannot be empty (e.g. GET user:1)"),
    ("redis 命令解析失败（引号不配对）", "errors.step.redisParseFailed",
     "Failed to parse the redis command (unbalanced quotes)"),

    # ---- HTTP 请求 ----
    ("http_headers 必须是对象（{\"头名\": \"值\"}）", "errors.step.httpHeadersNotObject",
     'http_headers must be an object ({"name": "value"})'),
    ("请求头 {} 的值含换行或控制字符（变量渲染后不合法）", "errors.step.httpHeaderInjection",
     "The value of request header {p1} contains a newline or control character "
     "(invalid after variable rendering)"),
    ("http_url 不合法或指向内网地址（复用 mock 引擎 SSRF 防护）", "errors.step.httpUrlInvalid",
     "http_url is invalid or points to an internal address (reusing the mock engine's SSRF "
     "protection)"),
    ("http_url 不合法或指向内网地址{}（复用 mock 引擎 SSRF 防护）", "errors.step.httpUrlInvalidReason",
     "http_url is invalid or points to an internal address{p1} (reusing the mock engine's SSRF "
     "protection)"),
    ("http_url 指向内网地址 {}（SSRF 防护）", "errors.step.httpUrlPrivateAddress",
     "http_url points to an internal address {p1} (SSRF protection)"),
    ("接口请求失败（错误码：{}），请检查目标地址与网络后重试", "errors.step.httpRequestFailed",
     "Interface request failed (code: {p1}); check the target URL and network and try again"),
    ("接口请求执行异常（错误码：{}），请检查目标地址与网络后重试", "errors.step.httpRequestError",
     "Interface request raised an exception (code: {p1}); check the target URL and network and try again"),

    # ---- 捕获规则：整体校验 ----
    ("capture_rules 必须是数组", "errors.capture.notArray", "capture_rules must be an array"),
    ("capture_rules 元素必须是对象", "errors.capture.itemNotObject",
     "Each capture_rules element must be an object"),
    ("capture_rules 超过上限 {} 条（实际 {} 条），请拆分到多个操作", "errors.capture.tooMany",
     "capture_rules has over {p1} entries (actually {p2}) — split them across several operations"),
    ("capture_rules[{}] 的路径和正则至少要填一个", "errors.capture.emptyRule",
     "capture_rules[{p1}] must fill in at least one of path and regex"),
    ("capture_rules 的 var 必须是合法变量名（字母/数字/下划线，且不超过 {} 个字符），收到 {}",
     "errors.capture.badVar",
     "The var of capture_rules must be a valid variable name (letters/digits/underscore, at "
     "most {p1} characters); got {p2}"),

    # ---- 捕获规则：JSONPath ----
    ("capture_rules[{}] 的 JSONPath 过长（{} 字符，上限 2000）", "errors.capture.jsonPathTooLong",
     "capture_rules[{p1}]'s JSONPath is too long ({p2} characters, limit 2000)"),
    ("capture_rules[{}] 的 JSONPath 非法：{}（请检查括号、引号、点号与下标写法）",
     "errors.capture.badJsonPath",
     "capture_rules[{p1}]'s JSONPath is invalid: {p2} (check brackets, quotes, dots and "
     "subscripts)"),
    ("capture_rules[{}] 的 JSONPath 嵌套过深，无法解析，请简化", "errors.capture.jsonPathTooNested",
     "capture_rules[{p1}]'s JSONPath is nested too deeply to parse — simplify it"),
    ("capture_rules[{}] 的 JSONPath 求值嵌套过深，请简化", "errors.capture.jsonPathEvalTooNested",
     "capture_rules[{p1}]'s JSONPath is nested too deeply to evaluate — simplify it"),

    # ---- 捕获规则：正则 ----
    ("{} 的正则非法：{}", "errors.capture.regexInvalid", "Invalid regex for {p1}: {p2}"),
    ("{} 的正则非法：{}（请检查括号、方括号、量词与分组名是否写对）",
     "errors.capture.regexInvalidHint",
     "Invalid regex for {p1}: {p2} (check brackets, character classes, quantifiers and group "
     "names)"),
    ("{} 的正则长度 {} 超过 {} 字符上限", "errors.capture.regexTooLong",
     "{p1}'s regex is {p2} characters, over the {p3}-character limit"),
    ("{} 的正则嵌套层数过深，无法编译，请简化后重试", "errors.capture.regexTooNested",
     "{p1}'s regex is nested too deeply to compile — simplify it and try again"),
    ("capture_rules[{}] 的正则非法：请检查括号、方括号与量词", "errors.capture.ruleRegexInvalid",
     "capture_rules[{p1}]'s regex is invalid — check brackets, character classes and quantifiers"),
    ("capture_rules[{}] 的正则嵌套层数过深，请简化", "errors.capture.ruleRegexTooNested",
     "capture_rules[{p1}]'s regex is nested too deeply — simplify it"),

    # ---- 捕获规则：类型与结果 ----
    ("{} 取到的是{}，正则只能作用于字符串", "errors.capture.notString",
     "{p1} resolves to {p2}; a regex can only be applied to a string"),
    ("{} 的值超过 {} 字符，不支持正则捕获", "errors.capture.valueTooLong",
     "{p1}'s value is over {p2} characters, so regex capture is not supported"),
    ("capture_rules[{}] 的结果嵌套过深，无法规范化，请简化", "errors.capture.resultTooNested",
     "capture_rules[{p1}]'s result is nested too deeply to normalize — simplify it"),
    ("capture_rules[{}] 无法在结果里匹配：{}", "errors.capture.noMatch",
     "capture_rules[{p1}] could not match in the result: {p2}"),
    ("捕获结果过大（超过 {}MB），本次请求失败；请缩小查询结果（加 LIMIT / 只选需要的列）",
     "errors.capture.resultTooLarge",
     "The captured result is too large (over {p1}MB), so this request failed; narrow the query "
     "result (add LIMIT / select only the columns you need)"),

    # ---- 步骤级错误 ----
    ("{}步骤#{}「{}」失败：{}", "errors.step.stepFailed",
     "{p1} step #{p2} “{p3}” failed: {p4}"),

    # ---- Mock 写步骤双重门 ----
    ("Mock 步骤执行数据库写入需要写权限项目 API Token 或项目写成员凭据（X-Mock-Token 或 Authorization: Bearer）",
     "errors.step.mockWriteAuthRequired",
     "Executing database write steps on a mock endpoint requires a project API Token with write "
     "scope or a project writer credential (via X-Mock-Token or Authorization: Bearer)"),
    ("系统未开启「允许 Mock 步骤执行数据库写入」开关，请联系管理员在系统设置中开启",
     "errors.step.mockWriteDisabled",
     "Database write execution in mock steps is disabled; ask an administrator to enable "
     "“Allow mock steps to execute database writes” in system settings"),
]
