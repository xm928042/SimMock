"""P3 错误键批次 1：认证 / 用户 / 项目 / 目录 / 接口 / 成员 / 评论 / 令牌 / 系统设置。

每条 = (中文模板（与源码逐字一致，插值写作 {}）, message_key, 英文模板（插值 {p1}..{pN}）)。
中文模板不会写进前端目录的「原文」位置 —— 生成器直接用它，保证中文渲染逐字不变。
"""

ENTRIES = [
    # ---- auth ----
    ("用户名或密码错误", "errors.auth.badCredentials", "Incorrect username or password"),
    ("账号已被禁用，请联系管理员", "errors.auth.accountDisabled",
     "This account is disabled — please contact an administrator"),

    # ---- user ----
    ("用户 {} 不存在", "errors.user.notFound", "User {p1} does not exist"),
    ("用户 {} 已存在", "errors.user.exists", "User {p1} already exists"),
    ("不能删除当前登录用户", "errors.user.cannotDeleteSelf", "You cannot delete the signed-in user"),
    ("不能禁用当前登录用户", "errors.user.cannotDisableSelf",
     "You cannot disable the signed-in user"),
    ("不能取消自己的管理员权限", "errors.user.cannotRevokeOwnAdmin",
     "You cannot revoke your own administrator rights"),
    ("不能直接删除管理员，请先将其设为普通用户", "errors.user.deleteAdminFirst",
     "Demote the administrator to a regular user before deleting the account"),
    ("不能直接禁用管理员，请先将其设为普通用户", "errors.user.disableAdminFirst",
     "Demote the administrator to a regular user before disabling the account"),
    ("旧密码错误", "errors.user.oldPasswordWrong", "The current password is incorrect"),

    # ---- project ----
    ("API {} 不存在", "errors.api.notFound", "API {p1} does not exist"),
    ("项目编码 {} 已存在", "errors.project.codeExists", "Project code {p1} already exists"),
    ("不支持的假数据语言 {}；可用值见 GET /api/v1/template/faker/locales（共 {} 个）",
     "errors.project.unsupportedFakerLocale",
     "Unsupported fake-data locale {p1}; see GET /api/v1/template/faker/locales for the "
     "{p2} supported values"),
    ("默认 AI 源「{}」已禁用，请先启用", "errors.project.defaultAiSourceDisabled",
     "The default AI source “{p1}” is disabled — enable it first"),
    ("默认 AI 源「{}」暂无可用 Key，不可设为默认", "errors.project.defaultAiSourceNoKey",
     "The default AI source “{p1}” has no usable key, so it cannot be the default"),
    ("默认 AI 源不存在", "errors.project.defaultAiSourceMissing",
     "The default AI source does not exist"),
    ("默认 AI 源不存在（或不属于本项目）", "errors.project.defaultAiSourceMissingOrForeign",
     "The default AI source does not exist (or does not belong to this project)"),
    ("默认 AI 源未被授权给本项目，请联系管理员授权", "errors.project.defaultAiSourceNotGranted",
     "The default AI source is not granted to this project — ask an administrator to grant it"),
    ("默认数据源「{}」已禁用，请先启用", "errors.project.defaultDatasourceDisabled",
     "The default datasource “{p1}” is disabled — enable it first"),
    ("默认数据源不存在（或不属于本项目）", "errors.project.defaultDatasourceMissing",
     "The default datasource does not exist (or does not belong to this project)"),

    # ---- directory ----
    ("目录 {} 不存在", "errors.directory.notFound", "Directory {p1} does not exist"),
    ("目录不属于当前项目", "errors.directory.foreign",
     "The directory does not belong to this project"),
    ("未找到属于当前项目的 API", "errors.api.notInProject",
     "No API belonging to this project was found"),
    ("只能删除自己的评论", "errors.comment.deleteOthers",
     "You can only delete your own comments"),
    ("评论不存在", "errors.comment.notFound", "The comment does not exist"),
    ("评论正文不能为空", "errors.comment.emptyBody", "The comment body cannot be empty"),
    ("评论必须挂在 api_id 或 example_id 上", "errors.comment.missingTarget",
     "A comment must belong to an api_id or an example_id"),
    ("example_id 不属于当前项目", "errors.comment.exampleForeignProject",
     "example_id does not belong to this project"),
    ("example_id 不属于 api_id", "errors.comment.exampleForeignApi",
     "example_id does not belong to that api_id"),
    ("api_id 不属于当前项目", "errors.comment.apiForeignProject",
     "api_id does not belong to this project"),
    ("不能把目录移动到自身的后代下", "errors.directory.moveIntoDescendant",
     "A directory cannot be moved into its own descendant"),
    ("不能把目录设置为自身的父目录", "errors.directory.selfParent",
     "A directory cannot be its own parent"),
    ("同级目录已存在同名 '{}'", "errors.directory.nameTaken",
     "A sibling directory named '{p1}' already exists"),
    ("父目录 {} 不存在", "errors.directory.parentMissing", "Parent directory {p1} does not exist"),
    ("父目录与当前目录不属于同一项目", "errors.directory.parentForeignProject",
     "The parent directory belongs to a different project"),

    # ---- member ----
    ("owner 不可重复添加为成员", "errors.member.ownerAlreadyMember",
     "The owner is already a member and cannot be added again"),
    ("不能修改 owner 的角色", "errors.member.changeOwnerRole",
     "The owner's role cannot be changed"),
    ("不能移除 owner", "errors.member.removeOwner", "The owner cannot be removed"),
    ("单次最多添加 50 个成员", "errors.member.batchTooLarge",
     "At most 50 members can be added at a time"),
    ("用户 {} 已经是项目成员", "errors.member.alreadyMember",
     "User {p1} is already a member of this project"),
    ("目标用户不存在", "errors.member.userMissing", "The target user does not exist"),
    ("该用户不是项目成员", "errors.member.notMember", "That user is not a member of this project"),
    ("该用户已经是负责人", "errors.member.alreadyOwner", "That user is already the owner"),

    # ---- token / settings ----
    ("Token {} 不存在", "errors.token.notFound", "Token {p1} does not exist"),
    ("未知的配置项：{}", "errors.setting.unknownKey", "Unknown setting: {p1}"),
    # ---- setting：保存期校验（system_settings 的解析器，2026-10-30 起带键）----
    # 这些原来都是裸 ValueError，路由层 `str(e)` 转 400 —— 键丢失，英文界面出中文。
    ("非法的布尔值：{}（应为 true/false）", "errors.setting.boolInvalid",
     "Invalid boolean: {p1} (expected true/false)"),
    ("「{}」应为整数，当前值：{}", "errors.setting.notInteger",
     "“{p1}” must be an integer; current value: {p2}"),
    ("「{}」应在 {}~{} 之间，当前值：{}", "errors.setting.outOfRange",
     "“{p1}” must be between {p2} and {p3}; current value: {p4}"),
    ("「登录限流」格式应为 次数/单位，如 10/minute，当前值：{}", "errors.setting.rateFormat",
     "“Login rate limit” must be written as count/unit, e.g. 10/minute; current value: {p1}"),
    ("「登录限流」次数应为整数，当前值：{}", "errors.setting.rateCount",
     "The “Login rate limit” count must be an integer; current value: {p1}"),
    ("「登录限流」格式应为 次数/second|minute|hour（次数>=1），当前值：{}",
     "errors.setting.rateUnit",
     "“Login rate limit” must be a count followed by one of second/minute/hour (count >= 1); current value: {p1}"),
    ("「{}」须以 http:// 或 https:// 开头，当前值：{}", "errors.setting.proxyScheme",
     "“{p1}” must start with http:// or https://; current value: {p2}"),
    ("「{}」过长（最多 500 字符）", "errors.setting.proxyTooLong",
     "“{p1}” is too long (500 characters max)"),
    ("白名单条目不能为空", "errors.setting.allowlistEmpty",
     "An allowlist entry cannot be empty"),
    ("白名单条目过长（最多 253 字符）：{}", "errors.setting.allowlistTooLong",
     "The allowlist entry is too long (253 characters max): {p1}"),
    ("非法的网段：{}（如 192.168.1.0/24）", "errors.setting.allowlistBadCidr",
     "Invalid network: {p1} (e.g. 192.168.1.0/24)"),
    ("非法的 IP 地址：{}", "errors.setting.allowlistBadIp", "Invalid IP address: {p1}"),
    ("非法的白名单条目：{}（应为 IP/域名/CIDR，不含端口）",
     "errors.setting.allowlistBadEntry",
     "Invalid allowlist entry: {p1} (expected IP / domain / CIDR, without a port)"),
    ("系统设置表不可用（缺少建表权限？请先执行 alembic upgrade head）",
     "errors.setting.tableUnavailable",
     "The system settings table is unavailable — run `alembic upgrade head` "
     "(and check the database user’s DDL permission)"),

    # ---- internal（500 兜底，见 app/errors.py 的 _catch_unhandled）----
    # 这条**不在** AppError 调用点里，`iter_sites()` 扫不到它，所以必须手写。
    # 漏了它，英文界面最后一道错误（服务器内部错误）就是中文 —— 与设计 §6.2
    # 「英文下不出现中文错误」正面冲突，且 error-key-coverage 只读本目录生成的
    # errors_map.json，结构上看不见手写键，必须有守卫盯着（test_error_keys.py）。
    ("服务器内部错误，请稍后再试", "errors.internal.unexpected",
     "Internal server error — please try again later"),

    # ---- path guard（app/middleware/path_guard.py，同样是手写 JSONResponse）----
    ("请求路径包含非法控制字符", "errors.path.controlChars",
     "The request path contains illegal control characters"),
]
