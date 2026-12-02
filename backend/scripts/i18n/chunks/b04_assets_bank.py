"""P3 错误键批次 4：资源库 / 数据银行操作与变量。"""

ENTRIES = [
    # ---- 资源库：上传与命名 ----
    ("{} 与 {} 归一化后得到同一个资源名「{}」，请一次只上传其中一个，或用 name 字段指定不同名字",
     "errors.asset.duplicateNameInUpload",
     "“{p1}” and “{p2}” normalize to the same asset name “{p3}”; upload only one at a time, "
     "or give them different names via the name field"),
    ("资源名已存在，请换一个名字", "errors.asset.nameTaken",
     "That asset name already exists — choose another"),

    # ---- 资源库：网址校验 ----
    ("网址不能为空", "errors.asset.urlEmpty", "The URL cannot be empty"),
    ("网址不能含中文或特殊字符，请用浏览器地址栏复制已转义的完整网址（如 %E4%BD%A0%E5%A5%BD）",
     "errors.asset.urlNonAscii",
     "The URL cannot contain Chinese characters or special characters — copy the fully escaped "
     "URL from the browser address bar (e.g. %E4%BD%A0%E5%A5%BD)"),
    ("网址不能含控制字符或空格，请检查是否粘贴完整", "errors.asset.urlControlChar",
     "The URL cannot contain control characters or spaces — check that the paste is complete"),
    ("网址过长，请粘贴一个不超过 2048 个字符的完整网址", "errors.asset.urlTooLong",
     "The URL is too long — paste a complete URL of at most 2048 characters"),
    ("网址需以 http:// 或 https:// 开头，且不能含空格或换行（不接受 file/javascript/data 等协议）",
     "errors.asset.urlScheme",
     "The URL must start with http:// or https:// and contain no spaces or line breaks (file, "
     "javascript, data and similar schemes are not accepted)"),

    # ---- 资源库：类型与展示 ----
    ("展示方式只能是「直接显示」或「下载」", "errors.asset.badDisplayMode",
     "The display mode must be “inline” or “download”"),
    ("该响应不是图片格式", "errors.asset.responseNotImage",
     "That response is not an image"),
    ("非图片资源（{}）只能用下载方式展示", "errors.asset.nonImageDownloadOnly",
     "Non-image assets ({p1}) can only be shown as a download"),
    ("只有外部链接类型的资源可以修改网址（上传的资源请先转为链接类型）",
     "errors.asset.urlEditNeedsUrlKind",
     "Only external-link assets can have their URL edited (convert an uploaded asset to a link "
     "first)"),
    ("该资源已经是链接类型，无需转换", "errors.asset.alreadyLink",
     "This asset is already an external link; no conversion is needed"),
    ("该资源类型无法转换，请重新上传后再试", "errors.asset.unconvertible",
     "This asset type cannot be converted — re-upload it and try again"),

    # ---- 资源库：引用与删除 ----
    ("该资源正被响应引用：{}。请先改掉这些响应里的 asset:{}，或改成别的文本，再删本资源。",
     "errors.asset.inUseByResponses",
     "This asset is still referenced by responses: {p1}. Change the asset:{p2} references in "
     "those responses (or replace them with other text) before deleting this asset."),
    ("该资源正被接口请求操作用作请求体：{}。请先到数据银行把这些操作的正文改成别的格式或别的资源，再删本资源。",
     "errors.asset.inUseByRequestBody",
     "This asset is used as the request body by interface request operations: {p1}. In the data "
     "bank, change those operations' bodies to another format or asset before deleting this "
     "asset."),
    ("该资源正被接口请求操作用作请求体：{}。转成外部链接后会清空文件内容、请求体跟着变空，请先改掉这些操作。",
     "errors.asset.inUseByRequestBodyConvert",
     "This asset is used as the request body by interface request operations: {p1}. Converting "
     "it to an external link clears the file content, which would leave those request bodies "
     "empty — change those operations first."),
    ("引用的资源 #{} 不存在或已被删除", "errors.asset.refMissing",
     "Referenced asset #{p1} does not exist or has been deleted"),

    # ---- 资源库：读取失败 ----
    ("响应不存在", "errors.asset.responseNotFound", "The response does not exist"),
    ("资源不存在", "errors.asset.notFound", "The asset does not exist"),
    ("资源元数据已损坏，无法预览，请重新上传", "errors.asset.metaCorrupt",
     "The asset metadata is corrupt and cannot be previewed — re-upload it"),
    ("资源内容已损坏，无法预览，请重新上传", "errors.asset.contentCorrupt",
     "The asset content is corrupt and cannot be previewed — re-upload it"),
    ("资源数据已损坏，无法预览，请重新上传", "errors.asset.dataCorrupt",
     "The asset data is corrupt and cannot be previewed — re-upload it"),
    ("资源地址已损坏，无法预览，请重新创建该资源", "errors.asset.urlCorrupt",
     "The asset address is corrupt and cannot be previewed — recreate this asset"),

    # ---- 数据银行：操作校验 ----
    ("db_query 操作必须提供 SQL", "errors.bankOp.dbQueryNeedsSql",
     "A db_query operation must provide SQL"),
    ("db_query 操作必须选择数据源", "errors.bankOp.dbQueryNeedsDatasource",
     "A db_query operation must select a datasource"),
    ("db_query 操作必须选择数据银行中的数据源", "errors.bankOp.dbQueryNeedsBankDatasource",
     "A db_query operation must select a datasource from the data bank"),
    ("http_request 操作必须提供 http_url", "errors.bankOp.httpNeedsUrl",
     "An http_request operation must provide http_url"),
    ("SQL 含绑定占位（{}），需在 request_ctx 中提供请求上下文",
     "errors.bankOp.sqlBindingNeedsCtx",
     "The SQL contains bind placeholders ({p1}); provide the request context in request_ctx"),
    # 2026-10-29 审计 P0：下面两条原先拼成一句中文无键抛出，英文界面稳定显示中文。
    # 混合形态单独一个键 —— 它要说清两条出路（上游占位只能 Mock 真跑、其它占位要
    # request_ctx），并成一句会让用户以为补了 request_ctx 就能跑。
    ("SQL 含上游响应占位（{}），上游响应只能在 Mock 真实调用时绑定；数据银行试运行没有上游上下文",
     "errors.bankOp.sqlUpstreamOnly",
     "The SQL contains upstream response placeholders ({p1}). Upstream responses can only be "
     "bound during a real Mock call; a data bank trial run has no upstream context"),
    ("SQL 含上游响应占位（{}），上游响应只能在 Mock 真实调用时绑定；数据银行试运行没有上游上下文；"
     "另有绑定占位（{}）需在 request_ctx 中提供请求上下文",
     "errors.bankOp.sqlUpstreamAndBinding",
     "The SQL contains upstream response placeholders ({p1}). Upstream responses can only be "
     "bound during a real Mock call; a data bank trial run has no upstream context. It also "
     "contains bind placeholders ({p2}), which need the request context in request_ctx"),
    ("仅数据库查询操作支持行数预览", "errors.bankOp.previewOnlyDbQuery",
     "Only database-query operations support row preview"),
    ("未知操作类型 {}", "errors.bankOp.unknownType", "Unknown operation type {p1}"),
    ("样例不是合法 JSON", "errors.bankOp.sampleNotJson", "The sample is not valid JSON"),
    ("非法 JSONPath：{}", "errors.bankOp.badJsonPath", "Invalid JSONPath: {p1}"),
    ("求值失败：{}", "errors.bankOp.evalFailed", "Evaluation failed: {p1}"),
    ("确认失败：{}", "errors.bankOp.confirmFailed", "Confirmation failed: {p1}"),
    ("请先填写 SQL", "errors.bankOp.sqlEmpty", "Please fill in the SQL first"),
    ("请先填写 URL", "errors.bankOp.urlEmpty", "Please fill in the URL first"),
    ("请先选择数据源", "errors.bankOp.datasourceEmpty", "Please select a datasource first"),

    # ---- 数据银行：变量命名与作用域 ----
    ("变量名不能为空", "errors.bankVar.nameRequired", "The variable name cannot be empty"),
    ("变量名已存在，请换一个名称", "errors.bankVar.nameTaken",
     "That variable name already exists — choose another"),
    ("变量 {} 不存在", "errors.bankVar.notFound", "Variable {p1} does not exist"),
    ("变量 {} 已存在（{}），请直接编辑", "errors.bankVar.exists",
     "Variable {p1} already exists ({p2}) — edit it instead"),
    ("变量「{}」的值没能存进数据库：值{}，单值上限 {} 字节", "errors.bankVar.valueTooLarge",
     "The value of variable “{p1}” could not be stored: the value is {p2}, over the {p3}-byte "
     "per-value limit"),
    # 2026-10-29 审计 P0：`_reject_oversize_value` 原先无键（相邻的 valueTooLarge 有），
    # 英文界面稳定显示中文。孤立代理单独一个键：它的 tail 是「请改成正常文本」而没有
    # "超过上限 N 字节"，句子结构与下面那条不同，塞进同一个模板会渲染出自相矛盾的半句。
    # ⚠️ 两条都传**数值**（字符数/字节数/上限），不传 `value_size_facts()` 的中文整段 ——
    #    上面的 valueTooLarge 就是整段传的，英文渲染出「the value is 有 70000 个字符…」，
    #    中文嵌在英文句子里。整段传看着一个参数覆盖两分支，代价是英文不可读。
    ("变量「{}」的值超长：值有 {} 个字符、{} 字节，超过单值上限 {} 字节",
     "errors.bankVar.valueTooLong",
     "The value of variable “{p1}” is too long: {p2} characters, {p3} bytes — over the "
     "{p4}-byte per-value limit"),
    ("变量「{}」的值超长：值有 {} 个字符，其中含存不进数据库的字符"
     "（U+D800 一类的孤立代理），请改成正常文本",
     "errors.bankVar.valueTooLongUnencodable",
     "The value of variable “{p1}” is too long: {p2} characters, including characters that "
     "cannot be stored in the database (lone surrogates such as U+D800). Replace it with "
     "normal text"),
    ("作用域筛选只支持 global / interface，收到 {}", "errors.bankVar.badScopeFilter",
     "The scope filter only supports global / interface; got {p1}"),
    ("来源筛选只支持 {}，收到 {}", "errors.bankVar.badOriginFilter",
     "The origin filter only supports {p1}; got {p2}"),
    ("写入开关只接受 true 或 false", "errors.bankVar.writeToDbNotBool",
     "The write switch only accepts true or false"),
    ("写入操作仅允许自建源", "errors.bankVar.writeOnlySelfBuilt",
     "Writes are only allowed to self-built datasources"),
    ("api_id={} 只在 scope=interface 时可用；查项目级变量不要传 api_id",
     "errors.bankVar.apiIdOnlyForInterface",
     "api_id={p1} is only allowed with scope=interface; omit api_id when querying project-level "
     "variables"),
    ("接口级变量必须指定 api_id（缺了它会落进项目级的唯一槽位，既撞已有的同名项目级变量、又会被项目变量页当成项目级变量列出来）",
     "errors.bankVar.interfaceNeedsApiId",
     "Interface-level variables must specify api_id (without it the variable lands in the "
     "project-level unique slot, colliding with an existing project-level variable of the same "
     "name and showing up on the project variables page as a project-level variable)"),
    ("查询接口级变量必须显式传 api_id（scope=interface 不带 api_id 无处可查）",
     "errors.bankVar.interfaceQueryNeedsApiId",
     "Querying interface-level variables requires an explicit api_id (scope=interface without "
     "api_id has nothing to query)"),
    ("项目级变量不接受 api_id（收到 {}）；要建接口级变量请传 scope='interface'",
     "errors.bankVar.projectScopeRejectsApiId",
     "Project-level variables do not accept api_id (got {p1}); pass scope='interface' to create "
     "an interface-level variable"),
    ("项目级变量不接受 api_id（收到 {}）；要挂到接口下请传 scope='interface'",
     "errors.bankVar.projectScopeRejectsApiIdAttach",
     "Project-level variables do not accept api_id (got {p1}); pass scope='interface' to attach "
     "it to an interface"),
    ("接口 {} 不存在或不属于本项目，无法挂接口级变量", "errors.bankVar.apiForeign",
     "API {p1} does not exist or does not belong to this project, so interface-level variables "
     "cannot be attached"),

    # ---- 数据银行：数据源与预设 ----
    ("数据源保存失败：名称重复或字段不满足数据库约束", "errors.datasource.saveFailed",
     "Saving the datasource failed: duplicate name or a field violates a database constraint"),
    ("系统数据源只读：连接参数由系统预设托管，请联系管理员",
     "errors.bankVar.systemFollowReadOnly",
     "System data sources are read-only: their connection settings are hosted by the system "
     "preset — contact an administrator"),
    ("数据源「{}」已停用，请先启用", "errors.datasource.disabled",
     "Data source “{p1}” is disabled — enable it first"),
    ("系统数据源由预设授权托管，不能在项目内删除；如需移除请联系管理员撤销授权",
     "errors.datasource.systemManaged",
     "System data sources are managed by a preset grant and cannot be deleted here; contact an "
     "administrator to revoke the grant"),
    ("不能同时清除密码与设置新密码", "errors.datasourcePreset.passwordConflict",
     "Cannot clear and set a new password at the same time"),
    ("系统数据源预设「{}」未配置密码，请联系管理员",
     "errors.datasourcePreset.passwordRequired",
     "System preset “{p1}” has no password configured — contact an administrator"),
    ("预设「{}」未授权或已禁用，请联系管理员", "errors.datasource.presetUnauthorized",
     "Preset “{p1}” has not been granted or is disabled — please contact an administrator"),

    # ---- 变量引用 ----
    ("变量引用无法解析：{}", "errors.varRefs.undefined",
     "Variable reference could not be resolved: {p1}"),
    ("请求里引用了接口级变量 {}，但本次调用没有接口上下文；"
     "请从接口编辑器打开本操作，或改用 vars.global.* 项目级变量",
     "errors.varRefs.interfaceNeedsApi",
     "The request references interface-level variable {p1}, but this call has no "
     "interface context — open the operation from the API editor, or switch "
     "to project-level vars.global.* references"),
    ("变量引用 {} 不能写在字符串字面量或注释里，请把它移到 SQL 代码位置",
     "errors.varRefs.inLiteral",
     "The variable reference {p1} is inside a string literal or comment — "
     "move it into SQL code position"),
    ("变量 {} 的值是对象/数组，无法绑定进 SQL，请引用标量字段",
     "errors.varRefs.nonScalar",
     "The value of variable {p1} is an object/array and cannot be bound into "
     "SQL — reference a scalar field instead"),
]
