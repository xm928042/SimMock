/**
 * 错误与诊断：前端兜底文案。
 *
 * 先收「后端没起来 / 超时 / 空响应」这三类最常见、原先写死在 client.ts 的话；
 * 再把 422 明细映射（utils/errorText.ts）收进 `detail`。
 * 后端带来的 `message_key` 由 P3 补齐（设计 §6）。
 */
export default {
  // ---- BEGIN GENERATED
  ai: {
    emptyKey: "API Key 不能为空（或全空白）",
    endpointUnavailable: "AI 服务地址不可用：{p1}",
  },
  api: {
    notFound: "API {p1} 不存在",
    notInProject: "未找到属于当前项目的 API",
  },
  asset: {
    bodyRefMissing: "请求体引用的资源不存在或不属于本项目",
    fileFieldEmpty: "该请求的文件字段还没有选择资源",
    noBytes: "资源 {p1} 没有可发送的文件内容",
    undecodable: "资源 {p1} 的内容无法解码：{p2}",
    urlKindHasNoBytes: "资源 {p1} 是外部链接，不保存文件内容，不能作为请求体",
  },
  audit: {
    actionNotRestorable: "action={p1} 不支持还原",
    adminOnlyProjectRestore: "仅管理员可还原已删除的项目",
    apiGoneForUpdate: "API {p1} 已不存在，无法还原 update",
    createNotRestorable: "create 操作不支持还原，请直接删除资源",
    directoryGone: "目录 {p1} 已不存在",
    noSnapshot: "该日志无变更前快照，无法还原",
    notFound: "审计日志 {p1} 不存在",
    snapshotTruncated: "这条审计的改前快照里 {p1} 过大已被截断，无法完整还原。如需还原，请直接改当前内容或重新保存一次（会记一条完整的新审计）",
    stubGone: "响应模板 {p1} 已不存在",
    typeNotRestorable: "resource_type={p1} 不支持还原（仅支持 {p2}）",
    unreachable: "unreachable",
  },
  auth: {
    accountDisabled: "账号已被禁用，请联系管理员",
    accountDisabledShort: "账号已被禁用",
    adminRequired: "需要管理员权限",
    badCredentials: "用户名或密码错误",
    badScheme: "Authorization 格式应为 'Bearer <token>'",
    invalidApiToken: "API Token 无效、已吊销或已过期",
    invalidToken: "token 无效或已过期",
    missingHeader: "缺少 Authorization 请求头",
    sessionExpired: "登录态已失效，请重新登录",
    userGone: "用户已不存在",
  },
  body: {
    badField: "第 {p1} 个字段的配置不合法，请到编辑弹窗里修正后重试",
    unsupportedFormat: "不支持的正文格式：{p1}",
  },
  comment: {
    apiForeignProject: "api_id 不属于当前项目",
    deleteOthers: "只能删除自己的评论",
    emptyBody: "评论正文不能为空",
    exampleForeignApi: "example_id 不属于 api_id",
    exampleForeignProject: "example_id 不属于当前项目",
    missingTarget: "评论必须挂在 api_id 或 example_id 上",
    notFound: "评论不存在",
  },
  directory: {
    foreign: "目录不属于当前项目",
    moveIntoDescendant: "不能把目录移动到自身的后代下",
    nameTaken: "同级目录已存在同名 '{p1}'",
    notFound: "目录 {p1} 不存在",
    parentForeignProject: "父目录与当前目录不属于同一项目",
    parentMissing: "父目录 {p1} 不存在",
    selfParent: "不能把目录设置为自身的父目录",
  },
  example: {
    apiGone: "接口已被删除，请刷新后重试",
    versionMissing: "版本 {p1} 不存在",
  },
  log: {
    apiMissing: "日志关联的接口不存在",
    cleanupRunning: "已有日志清理任务在运行，请稍后重试",
    emptyBody: "该日志没有响应体，无法录制",
    fallbackNotRecordable: "该日志是未命中任何 Stub 的兜底响应，录制会变成永久错误默认值；请先补全匹配条件",
    maskedBody: "该日志的响应体已脱敏，无法还原为 Stub；请重新发起一次调用后再录制",
    noApiForRecord: "该日志未命中接口，请先创建接口再录制",
    notFound: "日志 {p1} 不存在",
    retentionUnset: "未设置日志保留期，请先在项目设置中配置",
  },
  member: {
    alreadyMember: "用户 {p1} 已经是项目成员",
    alreadyOwner: "该用户已经是负责人",
    batchTooLarge: "单次最多添加 50 个成员",
    changeOwnerRole: "不能修改 owner 的角色",
    notMember: "该用户不是项目成员",
    ownerAlreadyMember: "owner 不可重复添加为成员",
    removeOwner: "不能移除 owner",
    userMissing: "目标用户不存在",
  },
  mock: {
    postStepFailed: "后置步骤执行异常：{p1}",
    preStepFailed: "前置步骤执行异常：{p1}",
  },
  project: {
    codeExists: "项目编码 {p1} 已存在",
    defaultAiSourceDisabled: "默认 AI 源「{p1}」已禁用，请先启用",
    defaultAiSourceMissing: "默认 AI 源不存在",
    defaultAiSourceMissingOrForeign: "默认 AI 源不存在（或不属于本项目）",
    defaultAiSourceNoKey: "默认 AI 源「{p1}」暂无可用 Key，不可设为默认",
    defaultAiSourceNotGranted: "默认 AI 源未被授权给本项目，请联系管理员授权",
    defaultDatasourceDisabled: "默认数据源「{p1}」已禁用，请先启用",
    defaultDatasourceMissing: "默认数据源不存在（或不属于本项目）",
    membersOnlyForLogs: "仅项目成员可查看调用日志",
    notFound: "项目 {p1} 不存在",
    notMember: "你不是该项目成员",
    ownerOnly: "仅项目 owner 可执行该操作",
    ownerOrAdmin: "仅项目 owner 或管理员可执行此操作",
    publicReadOnly: "公开项目仅项目成员可编辑",
    unsupportedFakerLocale: "不支持的假数据语言 {p1}；可用值见 GET /api/v1/template/faker/locales（共 {p2} 个）",
  },
  rateLimit: {
    badConfig: "模板限流配置无效：{p1}",
    login: "登录尝试过于频繁，请稍后再试",
    template: "模板操作过于频繁，请稍后再试",
  },
  recycle: {
    apiGone: "原 API {p1} 已不存在，请先还原对应 API",
  },
  setting: {
    unknownKey: "未知的配置项：{p1}",
  },
  stats: {
    badBucket: "bucket 只支持 hour/day",
    rangeTooLong: "统计范围最长 {p1} 天",
    startAfterEnd: "起始时间不能晚于截止时间",
  },
  token: {
    notFound: "Token {p1} 不存在",
  },
  user: {
    cannotDeleteSelf: "不能删除当前登录用户",
    cannotDisableSelf: "不能禁用当前登录用户",
    cannotRevokeOwnAdmin: "不能取消自己的管理员权限",
    deleteAdminFirst: "不能直接删除管理员，请先将其设为普通用户",
    disableAdminFirst: "不能直接禁用管理员，请先将其设为普通用户",
    exists: "用户 {p1} 已存在",
    notFound: "用户 {p1} 不存在",
    oldPasswordWrong: "旧密码错误",
  },
  // ---- END GENERATED ----
  network: {
    timeout: '请求超时，服务长时间没有响应，请稍后重试',
    unreachable: '无法连接服务器，请检查后端服务是否已启动',
  },
  request: {
    failed: '请求失败，请稍后再试',
  },
  /**
   * 后端 422（pydantic）明细 → 人话（utils/errorText.ts）。
   *
   * `withField` / `withBound` / `itemSep` / `moreItems` 是**拼接标点**，不是文案：
   * 英文要用半角冒号与空格（`Value must not be greater than: page_size (100)`），
   * 写死在代码里就会让英文界面出现全角「：」「（）」。
   */
  detail: {
    withField: '{head}：{field}',
    withBound: '{body}（{tail}）',
    itemSep: '；',
    moreItems: '（共 {n} 项）',

    outOfRange: '参数超出允许范围',
    le: '参数不能大于',
    ge: '参数不能小于',
    gt: '参数必须大于',
    lt: '参数必须小于',
    missing: '缺少必填参数',
    number: '参数需要填数字',
    integer: '参数需要填整数',
    text: '参数需要填文本',
    boolean: '参数只能填「true」或「false」',
    pattern: '参数格式不对',
    uuid: '参数不是合法的编号',
    url: '参数不是合法的链接',
    urlScheme: '链接协议不被允许',
    json: '请求内容不是合法的 JSON',
    datetime: '参数不是合法的时间',
    date: '参数不是合法的日期',
    tooShort: '参数太短',
    tooLong: '参数太长',
    atLeast: '参数至少要',
    atMost: '参数最多要',
    chars: '{n} 个字符',
    enumValue: '参数取值不在允许范围内',
    extra: '不支持的参数',
    extraBare: '请求里有多余的参数',
    invalid: '参数不合法',
    invalidAll: '请求参数不合法',
  },
}
