/**
 * 数据银行 API（数据源 / 操作资产 / 变量 / AI 助手）。
 *
 * 数据银行 = Postman 变量管理器的增强版：
 * - 数据源：数据库连接配置（密码只写不读）
 * - 操作：db_query（只读 SELECT）/ http_request，可配 JSONPath 捕获规则
 * - 变量：全局手动变量，模板用 ${vars.global.xxx} 引用；
 *   操作捕获写回的变量同样进入 ${vars.global.xxx}
 */
import type { BodyFormRowWire } from '@/utils/httpBodyFormat'
import api from './client'

export type DbType = 'mysql' | 'postgres' | 'sqlite' | 'redis'

export interface DataSource {
  id: number
  name: string
  db_type: DbType
  host: string
  port: number | null
  database_name: string
  username: string
  description?: string | null
  has_password: boolean
  preset_id?: number | null
  follow_preset?: boolean
  is_enabled?: boolean
}

export interface DataSourcePayload {
  name: string
  db_type?: DbType
  host: string
  port?: number | null
  database_name: string
  username: string
  password?: string
  password_cipher?: string
  key_id?: string
  description?: string | null
  preset_id?: number | null
  follow_preset?: boolean | null
  is_enabled?: boolean
}

export interface CaptureRule {
  var: string
  /**
   * JSONPath，如 `$.data.token`。
   *
   * 2026-09-30 起**可空**（规格 §2.1）：与 `regex` 至少填一个。
   * 两种填法：只填 path（存量，行为不变）/ 只填 regex（新增，正则跑在整段
   * 零缩进规范文本 `T` 上，多命中 → 列表）/ 两者都填（先 path 再 regex）。
   * 存量规则全都带 path，**不需要数据迁移**。
   */
  path?: string | null
  /** interface=接口级（本接口持久值 + 本次请求期捕获）；global=项目级（写回数据银行，
   *  `${vars.global.*}` 引用）。前端表单里由「全局」复选框承载，回显见 opCaptureRules。 */
  scope?: 'interface' | 'global'
  /**
   * 2026-09-29 可选子串捕获：只填 path 时对 path 取到的**字符串**再跑一次正则，
   * 取第 1 个捕获组（无捕获组取整个匹配，**只出一个结果**）；不填 path 时则是
   * 跑在整段规范文本 `T` 上并**取全部命中**。不填 = 纯 JSONPath。
   */
  regex?: string | null
}

export interface BankOperation {
  id: number
  name: string
  op_type: 'db_query' | 'http_request'
  datasource_id?: number | null
  sql_text?: string | null
  http_method?: string | null
  http_url?: string | null
  http_headers?: Record<string, string> | null
  http_body?: string | null
  /** 正文格式（0047）。NULL = raw（改造前的唯一形态，存量行都是这个） */
  http_body_format?: 'none' | 'urlencoded' | 'raw' | 'form_data' | 'binary' | null
  /** raw 的子类型；NULL = json */
  http_raw_type?: 'json' | 'text' | 'xml' | null
  /** x-www-form-urlencoded 的有序行 */
  http_urlencoded?: BodyFormRowWire[] | null
  /** form-data 的有序行（type=file 的行按 asset_id 从资产库取字节） */
  http_form_data?: BodyFormRowWire[] | null
  /** binary 正文取自哪个资产 */
  http_body_asset_id?: number | null
  capture_rules?: CaptureRule[] | null
  timeout_ms: number
  max_rows: number
  /** 写入开关；开后仅允许自建源单条 DML，试运行走红框确认 */
  is_write: boolean
  description?: string | null
}

export interface OperationRunResult {
  op_type: string
  result: unknown
  capture: Record<string, unknown>
  /**
   * 本次写入 bank_variables 的变量名 → 值。**仅当调用 runOperation 时传了
   * `writeProjectVars: true` 才可能有值**；否则恒为空对象。
   */
  written_vars?: Record<string, unknown>
  /** 因值超限等原因**未**写入的变量：[{name, reason}]，同上受该开关约束。 */
  skipped_vars?: { name: string; reason: string }[]
}

export interface BankVariable {
  id: number
  name: string
  value?: string | null
  scope: 'global' | 'interface'
  /**
   * 接口级变量挂在哪个接口；global 行为 null（2026-10-14 一期返工补上，spec §6.2）。
   * `scope`/`api_id` 是接口级变量的**身份**（两元组，两个命名空间允许同名），
   * 少任何一个都分不出"这个值属于哪个命名空间"。
   */
  api_id?: number | null
  /** 接口名（后端 join 带出，列表展示用）；global 行为 null。 */
  api_name?: string | null
  description?: string | null
  /** 来源（只读；后端暂未返回时按“手动”展示） */
  source?: string | null
  updated_at?: string | null
}

// ---- 数据源 ----
export function listDataSources(projectId: number) {
  return api.get<DataSource[]>(`/api/v1/projects/${projectId}/datasources`)
}
export function createDataSource(projectId: number, payload: DataSourcePayload) {
  return api.post<DataSource>(`/api/v1/projects/${projectId}/datasources`, payload)
}
export function updateDataSource(projectId: number, id: number, payload: Partial<DataSourcePayload>) {
  return api.put<DataSource>(`/api/v1/projects/${projectId}/datasources/${id}`, payload)
}
export function deleteDataSource(projectId: number, id: number) {
  return api.delete(`/api/v1/projects/${projectId}/datasources/${id}`)
}
export function testDataSource(projectId: number, id: number) {
  return api.post<{ ok: boolean; detail: unknown }>(
    `/api/v1/projects/${projectId}/datasources/${id}/test`,
  )
}

// ---- 操作资产 ----
/**
 * 操作列表的**分页信封**（2026-10-12）。与后端 `schemas/bank.py::OperationPage`
 * 同形，与 `BankVariableList` / `assets.ts::AssetList` 口径一致。
 *
 * ⚠️ **响应从 `BankOperation[]` 变成 `{items,total}`**（破坏性变更）。
 * 两个消费者（`DataBankDrawer.vue` / `ExampleEditor.vue`）都必须读 `.data.items`，
 * 直接把 `.data` 当数组用的话，运行时是一个对象，`rows.value = data` 之后表格
 * 整个空掉 —— 而且**不报错**，是最难查的那种坏。
 *
 * `total` 是**筛选后的总数**（服务端分页），不是当页条数；拿它驱动分页器，
 * 别用 `items.length`。
 */
export interface OperationList {
  items: BankOperation[]
  total: number
}

/**
 * 操作列表查询条件。与 `VariableListQuery` 同款对象形：位置参数再加两个就会变成
 * `listOperations(pid, 2, false, 3, 'x')` 这种「两个布尔挨着两个数字」的调用，
 * 传错顺序编译不报错、运行时安静地查错页。
 */
export interface OperationListQuery {
  /** 从 1 起。越界（0 / 负数 / 超 MAX_PAGE）是 422，不是「静默回第一页」。 */
  page?: number
  /** 每页条数，后端上限 200。不传用后端默认 20。 */
  pageSize?: number
  /** 按名称/SQL/URL/备注模糊搜索（后端四字段 OR，`%` / `_` 按字面匹配）。 */
  keyword?: string
  /** 按类型精确筛选；不传 = 全部。 */
  opType?: 'db_query' | 'http_request'
}

/**
 * 操作列表。`keyword` 空串一律不发（`|| undefined`）：后端 `if keyword:` 判的是
 * 「有值」，发空串与不发等价，但排障时请求 URL 里那个 `keyword=` 会让人以为筛了
 * 个空串。`opType` 同理。
 *
 * ⚠️ **筛选在服务端**，不要在前端对 `items` 再过滤一遍：前端只有当前这一页，
 * 过滤它等于「只在第 1 页里搜」，而分页器上的 total 还是未筛前的数。
 */
export function listOperations(projectId: number, query: OperationListQuery = {}) {
  const { page = 1, pageSize = PAGE_SIZE, keyword, opType } = query
  return api.get<OperationList>(`/api/v1/projects/${projectId}/bank-operations`, {
    params: {
      page,
      page_size: pageSize,
      keyword: keyword || undefined,
      op_type: opType || undefined,
    },
  })
}
export function createOperation(projectId: number, payload: Partial<BankOperation>) {
  return api.post<BankOperation>(`/api/v1/projects/${projectId}/bank-operations`, payload)
}
export function updateOperation(projectId: number, id: number, payload: Partial<BankOperation>) {
  return api.put<BankOperation>(`/api/v1/projects/${projectId}/bank-operations/${id}`, payload)
}
/**
 * 单个操作的**未脱敏**读取，**只供编辑器回填**。
 *
 * 列表（listOperations）把 http_headers 的每个值掩码成 "***"（公开项目里任何
 * 登录用户都能读），拿列表行回填编辑器再保存 = 把用户所有密钥头静默写成
 * "***"。所以编辑必须走这个口（后端挂在写权限上，没有写权限 403）。
 * 失败时调用方应回退到列表行，别把弹窗卡住。
 */
export function getOperation(projectId: number, id: number) {
  return api.get<BankOperation>(`/api/v1/projects/${projectId}/bank-operations/${id}`)
}
export function deleteOperation(projectId: number, id: number) {
  return api.delete(`/api/v1/projects/${projectId}/bank-operations/${id}`)
}
/**
 * 试运行：真实执行并返回结果 + JSONPath 捕获。
 * requestCtx 可选，缺省时**不发 body**（与 2026-09-27 之前逐字一致）。
 * 形态见后端 OpRunRequest：query / headers / body / path / method，可选 response。
 *
 * `writeProjectVars`（2026-10-12）：把 scope=project 的捕获写回全局变量。
 * **默认不发，必须显式传 true** —— /run 另有 DataBankDrawer 的「运行」与
 * ExampleEditor 的「测试这一步」两个调用方，它们都只想看结果，不该顺手改掉
 * 项目级共享变量。只有 BankOpDialog 的「试运行并写入全局变量」传 true。
 * 传 true 时一定会发 body（哪怕没有 requestCtx），否则后端读不到这个开关。
 */
export function runOperation(
  projectId: number, id: number,
  requestCtx?: Record<string, unknown> | null,
  writeProjectVars?: boolean,
) {
  const body: Record<string, unknown> = {}
  if (requestCtx) body.request_ctx = requestCtx
  if (writeProjectVars) body.write_project_vars = true
  return api.post<OperationRunResult>(
    `/api/v1/projects/${projectId}/bank-operations/${id}/run`,
    Object.keys(body).length ? body : undefined,
  )
}

/** 行数预览：返回操作将读/写多少行，不真实改库（写操作走 COUNT 派生）。 */
export function countBankOperation(
  projectId: number, opId: number,
  requestCtx?: Record<string, unknown> | null,
) {
  return api.post<{ count: number }>(
    `/api/v1/projects/${projectId}/bank-op-count`,
    { op_id: opId, ...(requestCtx ? { request_ctx: requestCtx } : {}) },
  )
}

/** REQ-050：JSONPath 即时求值。`regex` 可选：对取到的字符串再抠一段。 */
export function testJsonPath(
  projectId: number, sample: string, path: string, regex?: string,
) {
  return api.post<{ values: unknown[] }>(
    `/api/v1/projects/${projectId}/bank-jsonpath-test`,
    // 空串 = 不传：后端 `if body.regex` 判的是「有值」，传空串与不传等价，
    // 但 body 里多个空字段会让排障时看到的请求体与界面上的"没填正则"对不上。
    { sample, path, ...(regex ? { regex } : {}) },
  )
}

/**
 * 草稿试运行（2026-09-29）：跑**未保存**的操作，不落库。
 *
 * 写操作两段式（`is_write=true`）：第一次只 `derive_count_sql` 计数、
 * **绝不执行**，回 `need_confirm:true` + `confirm_token`；用户确认后重发同一
 * 请求并带 `confirm_write:true, confirm_token` 才真执行（票据一次性，
 * 重放 409）。所以 `confirm_token` 与 `confirm_write` 只在**第二次**那一发里给。
 */
export interface OperationPreviewPayload {
  op_type: 'db_query' | 'http_request'
  datasource_id?: number | null
  sql_text?: string | null
  http_method?: string | null
  http_url?: string | null
  http_headers?: Record<string, string> | null
  http_body?: string | null
  /** 正文格式五列（0047）：草稿试运行必须带上，否则配好的 form-data 会按 raw 发 */
  http_body_format?: 'none' | 'urlencoded' | 'raw' | 'form_data' | 'binary' | null
  http_raw_type?: 'json' | 'text' | 'xml' | null
  http_urlencoded?: BodyFormRowWire[] | null
  http_form_data?: BodyFormRowWire[] | null
  http_body_asset_id?: number | null
  capture_rules?: CaptureRule[] | null
  timeout_ms: number
  max_rows: number
  is_write: boolean
  confirm_write?: boolean
  confirm_token?: string | null
  request_ctx?: Record<string, unknown> | null
  /**
   * 草稿可无名（null → 后端落成「草稿操作」）。只影响**日志**：进 HTTP 失败
   * 路径的 logger 与 request_logs 的 steps_detail[].op_name。
   * **不在红框文案里** —— 红框只讲表名与影响行数。
   */
  op_name?: string | null
  /**
   * 正在编辑的已存操作 id（编辑既有操作时才有）。
   *
   * 草稿试运行本身**不落库**（既有契约），但当这份草稿是在改一条已保存的
   * 操作时，「试一试」捕获到的结构值得记进「上次快照」，好让响应模板的
   * 实时预览立刻能用上、不必另跑一次真实 mock 调用。
   *
   * 新建（还没有 id）时不传 —— 快照按 (project_id, operation_id) 定位，
   * 一个还不存在的操作没有行可写，凭空造一行只会让「上次调用值」指向一条
   * 用户自己都不承认的操作。
   */
  op_id?: number | null
}

export interface OperationPreviewResult {
  op_type: string
  /** 写操作确认前是 null（只回计数，不回结果） */
  result: unknown
  capture: Record<string, unknown>
  need_confirm: boolean
  /** 写操作预估影响行数；count_unavailable 时为 null */
  affected_rows: number | null
  /** true = 该语句计不出行数（INSERT 等），红框走「未知」文案 */
  count_unavailable: boolean
  confirm_token: string | null
}

export function previewOperation(projectId: number, payload: OperationPreviewPayload) {
  return api.post<OperationPreviewResult>(
    `/api/v1/projects/${projectId}/bank-operations/preview`,
    payload,
    // 错误不弹 toast：规格 §4.1 要求留在 Code 卡里红条展示，
    // toast 会在红条出现的同时把它盖掉（或直接消失）。
    { silent: true },
  )
}

/**
 * 这条操作的上次捕获快照（0042）。给操作编辑弹窗显示新鲜度标注用。
 *
 * `stale=true` = 配置指纹对不上，即响应模板的实时预览里那些变量来自
 * **改之前**的那条配置 —— 弹窗里必须把这件事说出来，否则用户会在
 * "编辑器里预览正常" 的绿光下相信一条没测过当前配置的规则。
 *
 * `vars` 是 B 方案的 `{var, type, sample}`：**没有真值**，敏感变量名的
 * sample 是掩码（后端落库前就掩了，见 capture_cache 模块 docstring）。
 */
export interface CaptureSnapshotResult {
  found: boolean
  captured_at: number | null
  stale: boolean
  vars: { var: string; type: string; sample: string }[]
}

export function getCaptureSnapshot(projectId: number, opId: number) {
  return api.get<CaptureSnapshotResult>(
    `/api/v1/projects/${projectId}/bank-operations/${opId}/capture-snapshot`,
    { silent: true },
  )
}

/** REQ-049：操作被哪些模板引用 + 变量被引用次数。 */
export interface BankUsage {
  operations: { op_id: number; used_by: { api_id: number; example_id: number; name: string }[] }[]
  variables: { name: string; used_by_count: number }[]
}
export function getBankUsage(projectId: number) {
  return api.get<BankUsage>(`/api/v1/projects/${projectId}/bank-usage`)
}

// ---- 变量 ----
/**
 * 变量列表的**分页信封**（2026-10-10）。与后端 `schemas/bank.py::VariablePage`
 * 同形，与 `assets.ts::AssetList` 口径一致。
 *
 * ⚠️ **响应从 `BankVariable[]` 变成 `{items,total}`**（破坏性变更）。两个前端
 * 消费者（`ProjectVarsView.vue` / `DataBankDrawer.vue`）都必须读 `.data.items`，
 * 直接把 `.data` 当数组用的话，运行时是一个对象，`rows.value = data` 之后表格
 * 整个空掉 —— 而且**不报错**，是最难查的那种坏。
 *
 * `total` 是**筛选后的总数**（服务端分页，见规格 §3.1），不是当页条数；
 * 但它不等于前端能自己数出来的条数，所以拿它驱动分页器，别用 `items.length`。
 */
export interface BankVariableList {
  items: BankVariable[]
  total: number
}

/** 与后端列表默认页长一致。改这里要同步改后端默认值，否则每页条数会错位。 */
export const PAGE_SIZE = 20

/** 后端 `app/utils/pagination.py` 的 `MAX_PAGE`：page 上界。前端做钳制，避免打 422。 */
export const MAX_PAGE = 1_000_000

/** 后端 `page_size` 上界。拉明文时按这个值一把拉满（见 ProjectVarsView 的 ensurePlaintext）。 */
export const MAX_PAGE_SIZE = 200

/**
 * 变量列表查询条件。
 *
 * 与 `assets.ts::AssetListQuery` 同理改成对象：位置参数再加两个就会变成
 * `listVariables(pid, false, true, 3, 'x')` 这种「两个布尔挨着两个数字」的调用，
 * 传错顺序编译不报错、运行时安静地查错页。
 */
export interface VariableListQuery {
  /** 从 1 起。越界（0 / 负数 / 超 MAX_PAGE）是 422，不是「静默回第一页」。 */
  page?: number
  /** 每页条数，后端上限 200。不传用后端默认 20。 */
  pageSize?: number
  /** 按**变量名**模糊搜索（后端转义后 LIKE，`%` / `_` 按字面匹配）。 */
  keyword?: string
  /** 按**来源**精确筛选（后端等值匹配）。不传 = 全部。 */
  source?: string
  /**
   * 按**作用域**筛选（2026-10-14 一期返工，spec §6.2）。不传 = `'global'`
   * —— 这是后端写死的硬契约，三个既有调用方（ProjectVarsView 两张表、
   * AiAssistDrawer 预填、DataBankDrawer 全局 Tab）要的都是项目级。
   * `'interface'` 必须同时给 `apiId`，否则后端 **400**（接口级变量的身份是
   * (api, name) 两元组，没给 api 就没有"这批是不是该接口的"可言）。
   */
  scope?: 'global' | 'interface'
  /**
   * 接口 id。**只在 `scope === 'interface'` 时发送**（见下方 `listVariables`）：
   * 后端对「非 interface 却带 api_id」也是 400，宁可直接不发。
   */
  apiId?: number
  /**
   * true 时后端把 `value` **原位改写**为掩码（前3+***，短值全掩码），不另加字段。
   * false / 不传 = 拉明文（要成员权限，403）。
   */
  masked?: boolean
  /** true 时跳过全局错误 toast，调用方自己提示（如「查看」明文 403）。 */
  silent?: boolean
}

/**
 * 变量列表。masked / silent 的语义见 `VariableListQuery`。
 *
 * ⚠️ `keyword` 空串一律不发（`|| undefined`）：后端 `if keyword:` 判的是「有值」，
 * 发空串与不发等价，但排障时请求 URL 里那个 `keyword=` 会让人以为筛了个空串。
 */
export function listVariables(projectId: number, query: VariableListQuery = {}) {
  const {
    page = 1, pageSize = PAGE_SIZE, keyword, source,
    scope, apiId, masked = false, silent = false,
  } = query
  return api.get<BankVariableList>(`/api/v1/projects/${projectId}/bank-variables`, {
    params: {
      page,
      page_size: pageSize,
      keyword: keyword || undefined,
      // ⚠️ 空串不能发：后端对空串是 `source = ''`，一条都不返回，
      //   而用户看到的是「筛选条件没生效」。undefined 才表示「不限」。
      source: source || undefined,
      // scope 缺省不发 = 后端按 global 处理（等价，但少一个会被人误读的键）。
      scope: scope || undefined,
      // ⚠️ api_id **只在 interface 时发**：后端对「global + api_id」直接 400
      //   （静默忽略一个筛选条件会让用户以为筛过了）。发它就要带上 scope。
      api_id: scope === 'interface' ? (apiId ?? undefined) : undefined,
      masked: masked ? true : undefined,
    },
    silent,
  })
}

/** 补全用的变量名册：只要名字与说明，**不带 value**。
 *
 *  与 listVariables 的两点差别都是为补全服务的：不返回 value（掩码口径，
 *  变量常存 token），且不分页（list_variables 的 page_size 上限 200，会被墙）。
 *  后端见 routers/bank.py::list_variable_names。
 */
export function listBankVarNames(projectId: number) {
  return api.get<{ items: { name: string; description: string | null; source: string; updated_at: string | null }[] }>(
    `/api/v1/projects/${projectId}/bank-variables/names`,
  )
}

/**
 * 取变量来源的**固定枚举**（手动 / 自动写入）。
 *
 * 2026-10-12 翻转：这个函数原先取的是「本项目实际出现过的 source」（distinct），
 * 前端注释还写着「不能硬编码」。那条理由的前提是 source 不是固定枚举 —— 而来源
 * 已收窄成受控枚举（后端 `app/models/bank_variable.py` 顶部有完整理由），前提
 * 就没了：动态取在项目没有接口写回的变量时，下拉只剩「手动」一项，筛选等于失效。
 *
 * 仍然由后端给而不是前端写死两项：枚举的唯一真相在模型层 `VARIABLE_SOURCES`，
 * 前端再抄一份就是第二个会漂的副本。空库也返回两项，顺序即下拉顺序。
 */
export function listVariableSources(projectId: number) {
  return api.get<{ items: string[] }>(
    `/api/v1/projects/${projectId}/bank-variables/sources`,
  )
}

// ---- 接口级变量（本期仅页面骨架，底层由另一个 agent 落地）----
/**
 * 接口级变量：绑定到具体接口（api）的变量，作用域 `scope='interface'`。
 * 与全局变量（`scope='project'`）并列，是数据银行「变量」Tab 的第二个子列表。
 * 引用时不带 `global.` / `project.` 前缀（按产品负责人 2026-10-12 口径）。
 *
 * ⚠️ **本期 stub，恒返回空信封**：底层存储/执行由另一个 agent 维护（涉及给变量表
 * 加 api_id 维度 + 调唯一约束 + 引用/执行对接），尚未就绪。本函数先返回空信封占位，
 * 让数据银行页面结构一步到位；待后端接口就绪后，把函数体换成真实请求即可，
 * 页面（`DataBankDrawer` 的「接口变量」子面板）不用再改。
 *
 * 预期后端契约（二选一，待另一个 agent 定；定了改下方 TODO 的 URL/params）：
 *   A. `GET /projects/{id}/bank-variables?scope=interface[&keyword=&api_id=&page=]`
 *      —— 复用 bank-variables 列表、加 scope=interface 过滤（推荐，与全局同源）
 *   B. `GET /projects/{id}/apis/{apiId}/variables[&keyword=]`
 *      —— 按接口维度单独端点
 */
export interface InterfaceVariable {
  id: number
  /** 绑定的接口 id */
  api_id: number
  /** 接口名（后端 join 带出，便于列表展示；缺省时前端回退显示 api_id） */
  api_name?: string | null
  name: string
  value?: string | null
  scope: 'interface'
  description?: string | null
  updated_at?: string | null
}

/** 与 `BankVariableList` 同形的分页信封。 */
export interface InterfaceVariableList {
  items: InterfaceVariable[]
  total: number
}

export interface InterfaceVariableListQuery {
  page?: number
  pageSize?: number
  /** 按变量名模糊搜索 */
  keyword?: string
  /** 按接口过滤（契约 B 时为路径参数；契约 A 时为 api_id 查询参数） */
  apiId?: number
}

/**
 * 接口级变量列表。**当前 stub：恒返回空信封**（底层未就绪，见 `InterfaceVariable` 注释）。
 *
 * 返回类型刻意与 `api.get(...)` 一致（`Promise<{ data }>`）——这样对接时调用点
 * （`DataBankDrawer`）的 `const { data } = await listInterfaceVariables(...)` 不用改。
 */
export function listInterfaceVariables(
  projectId: number,
  query: InterfaceVariableListQuery = {},
): Promise<{ data: InterfaceVariableList }> {
  // TODO(另一个 agent 落地底层后对接)：把下面替换为真实请求，二选一——
  //   契约 A：
  //   return api.get<InterfaceVariableList>(
  //     `/api/v1/projects/${projectId}/bank-variables`,
  //     { params: { scope: 'interface', keyword: query.keyword || undefined,
  //                 api_id: query.apiId, page: query.page, page_size: query.pageSize } },
  //   )
  //   契约 B：
  //   return api.get<InterfaceVariableList>(
  //     `/api/v1/projects/${projectId}/apis/${query.apiId}/variables`,
  //     { params: { keyword: query.keyword || undefined, page: query.page, page_size: query.pageSize } },
  //   )
  void query
  return Promise.resolve({ data: { items: [], total: 0 } })
}

export function createVariable(projectId: number, payload: Partial<BankVariable>) {
  return api.post<BankVariable>(`/api/v1/projects/${projectId}/bank-variables`, payload)
}
export function updateVariable(projectId: number, id: number, payload: Partial<BankVariable>) {
  return api.put<BankVariable>(`/api/v1/projects/${projectId}/bank-variables/${id}`, payload)
}
export function deleteVariable(projectId: number, id: number) {
  return api.delete(`/api/v1/projects/${projectId}/bank-variables/${id}`)
}

/** 批量删除的逐条结果。变量的失败原因只可能是「不存在 / 已被删」。 */
export interface BankVariableBatchDeleteResult {
  deleted: number[]
  failed: { id: number; reason: string }[]
}

/** 批量删除变量（后端逐条删、逐条记账，不整批原子）。 */
export function batchDeleteVariables(projectId: number, ids: number[]) {
  return api.post<BankVariableBatchDeleteResult>(
    `/api/v1/projects/${projectId}/bank-variables/batch-delete`,
    { ids },
  )
}

// ---- AI 助手 ----
export interface AiAssistContext {
  method?: string
  path?: string
  query?: Record<string, string>
  headers?: Record<string, string>
  body?: unknown
  path_params?: Record<string, string>
}

export interface AiThinkingNode {
  round?: number
  stage?: string
  note?: string
  /** AI 该轮完整输出（content 全文） */
  output?: string
  /** 模型思考过程（reasoning_content，思考模型才有） */
  reasoning?: string
}

export interface AiAssistResult {
  conversation_id: number
  template: string | null
  explain: string
  syntax_notes?: string[]
  render_ok: boolean
  sample_output?: string | null
  error?: string | null
  attempts: number
  thinking_nodes?: AiThinkingNode[]
  warning?: string | null
}

export function aiStatus(projectId: number) {
  return api.get<CurrentAIConfig>(`/api/v1/projects/${projectId}/ai/status`)
}
export function aiSources(projectId: number) {
  return api.get<AISourceList>(`/api/v1/projects/${projectId}/ai/sources`)
}
const AI_TIMEOUT_MS = 5 * 60 * 1000 // LLM 多轮生成+本地校验远超默认 30s

export function aiTemplateAssist(
  projectId: number,
  payload: {
    intent: string
    mode?: 'json' | 'text'
    context?: AiAssistContext
    current_template?: string | null
    sample_vars?: Record<string, unknown> | null
    max_attempts?: number
    conversation_id?: number
    ui_lang?: 'zh' | 'en'
    source?: { kind: 'default' | 'binding' | 'env'; binding_id?: number | null } | null
  },
  options?: { signal?: AbortSignal },
) {
  return api.post<AiAssistResult>(
    `/api/v1/projects/${projectId}/ai/template-assist`,
    payload,
    { timeout: AI_TIMEOUT_MS, signal: options?.signal },
  )
}

// ---- 数据银行 · AI 供应商配置（拍平后：本项目配置 + 被授系统行统一列表） ----
export interface AIThinkingMeta {
  supported?: boolean
  format?: string
  preferred?: string
}

export type AIProbeMode = 'auto' | 'models' | 'chat'

export type AIProtocol = 'openai_chat' | 'anthropic' | 'openai_responses'


export interface AIConfig {
  id: number
  scope: 'public' | 'project' | 'system'
  project_id?: number | null
  /**
   * 统一列表的行来源：system=被授系统配置（只读：可调启用与默认，不可改/删/测），
   * project=本项目配置（全功能）。缺省时按旧影子行兼容判断。
   */
  origin?: 'system' | 'project'
  name: string
  base_url: string
  model: string
  probe_mode: AIProbeMode
  api_format: AIProtocol
  proxy_url?: string | null
  timeout_s: number
  /** token 预算**生效值**（后端回显：没配 → 4000）。非 null 即当前基准。 */
  max_tokens?: number
  remark?: string | null
  is_active: boolean
  has_key: boolean
  has_hosted_key?: boolean
  priority?: number | null
  is_enabled?: boolean
  thinking_meta?: AIThinkingMeta | null
}

export interface AIConfigPayload {
  name: string
  scope: 'public' | 'project'
  project_id?: number | null
  base_url: string
  api_key?: string
  model: string
  probe_mode?: AIProbeMode
  api_format?: AIProtocol
  proxy_url?: string | null
  timeout_s?: number
  remark?: string | null
  activate?: boolean
}

export interface CurrentAIConfig {
  enabled: boolean
  source: string
  name: string
  model: string
  base_url: string
  binding_id?: number | null
}

export interface AISourceItem {
  kind: 'binding' | 'env'
  binding_id?: number | null
  name: string
  model: string
  is_default: boolean
  enabled: boolean
  disabled_reason: string
}

export interface AISourceList {
  default_binding_id?: number | null
  sources: AISourceItem[]
}

export function listAIConfigs() {
  return api.get<AIConfig[]>('/api/v1/ai-configs')
}
// 以下旧 CRUD 已随三级体系删除（后端 404），保留签名仅防残留引用编译失败，勿调用：
// createAIConfig / updateAIConfig / deleteAIConfig / activateAIConfig / testAIConfigConnectivity
export function currentAIConfig(projectId: number) {
  return api.get<CurrentAIConfig>(
    `/api/v1/projects/${projectId}/ai/current-config`,
  )
}

// ---- AI 生成 SQL（数据银行 · db_query 操作） ----
export interface SqlAssistResult {
  conversation_id: number
  sql: string
  explain: string
  capture_suggestions: { var: string; path: string }[]
  run_ok: boolean
  sample_rows: Record<string, unknown>[]
  row_count: number
  error?: string | null
  attempts: number
}

export function aiSqlAssist(
  projectId: number,
  payload: {
    intent: string
    datasource_id: number
    max_attempts?: number
    conversation_id?: number
    /**
     * 关联的操作资产（2026-09-29）：**建会话时**落库，面板据此按操作查「上次记录」。
     * 续用已有会话（带 conversation_id）时后端不改 op_id —— 那种会话已经绑过了。
     * 跨项目 op_id 后端 404（归属校验在 LLM 调用之前，不浪费一次生成）。
     */
    op_id?: number
    source?: { kind: 'default' | 'binding' | 'env'; binding_id?: number | null } | null
  },
) {
  return api.post<SqlAssistResult>(
    `/api/v1/projects/${projectId}/ai/sql-assist`,
    payload,
    { timeout: AI_TIMEOUT_MS },
  )
}

// ---- AI 会话（历史记录 + 继续修复） ----
export interface AIConversationBrief {
  id: number
  kind: string
  title: string
  updated_at: string
  /**
   * 绑定的操作资产（2026-09-29，可为 null）。老会话建在 op_id 上线之前，一律 null ——
   * 面板按 op_id 过滤时它们不会出现在任何操作的「上次记录」里，这是有意的：
   * 宁可少显示，也不要把 A 操作的会话挂到 B 操作名下。
   */
  op_id?: number | null
}

export interface AIMessageItem {
  id: number
  role: 'user' | 'assistant'
  content: string
  meta?: {
    render_ok?: boolean | null
    error?: string | null
    sample_output?: string | null
    attempts?: number | null
  } | null
}

/**
 * 会话列表。`opId` 传了就只列**该操作**的会话（与 kind 是 AND 关系）。
 * 不传 = 存量行为（本项目该 kind 的全部会话，模板助手抽屉与 aiNotify 依赖它）。
 */
export function listAIConversations(projectId: number, kind: string, opId?: number | null) {
  return api.get<AIConversationBrief[]>(
    `/api/v1/projects/${projectId}/ai/conversations`,
    // 不给 0/undefined/NaN：后端 `if op_id is not None` 会把 0 当真值去查，
    // 查不到就返回空列表 —— 新建操作（还没有 id）会静默变成「这个操作没有历史」
    { params: opId && Number.isFinite(opId) && opId > 0 ? { kind, op_id: opId } : { kind } },
  )
}
export function getAIConversationMessages(projectId: number, conversationId: number) {
  return api.get<{
    id: number
    kind: string
    title: string
    messages: AIMessageItem[]
  }>(`/api/v1/projects/${projectId}/ai/conversations/${conversationId}/messages`)
}
/** 探测某 AI 配置的思考开关支持（结果落库 thinking_meta） */
export function probeAIThinking(cfgId: number) {
  return api.post<{ supported: boolean; format: string | null; probed: Record<string, Record<string, boolean>> }>(
    `/api/v1/ai-configs/${cfgId}/probe-thinking`,
  )
}

export function deleteAIConversation(projectId: number, conversationId: number) {
  return api.delete(
    `/api/v1/projects/${projectId}/ai/conversations/${conversationId}`,
  )
}

/**
 * 把会话绑到操作资产（2026-09-29）。
 *
 * **为什么新建操作要补这一步**：`sql-assist` 只在**建会话**那一发落 op_id，而新建
 * 操作那时还没有 id，发不出 op_id → 会话 op_id 为 NULL → 面板按 op_id 过滤时
 * 看不见它。保存后补写一次，它才会出现在这个操作的历史列里。
 *
 * 传 null = 不变更（后端 `if payload.op_id is not None`）。会话与操作任一不属于
 * 本项目一律 404（防把会话挂到别的项目）。
 */
export function bindConversationOp(
  projectId: number, conversationId: number, opId: number | null,
) {
  return api.patch<{ id: number; op_id: number | null }>(
    `/api/v1/projects/${projectId}/ai/conversations/${conversationId}`,
    { op_id: opId },
  )
}


// ---- 发送历史：每次发送一条记录（跨会话倒序） ----
export interface AiHistoryItem {
  id: number
  conversation_id: number
  created_at: string
  intent: string
  /** true=试运行通过 false=未通过 null=尚无回复（生成中） */
  render_ok: boolean | null
  attempts: number | null
  error: string | null
}

export function listAIHistory(projectId: number, limit = 50) {
  return api.get<AiHistoryItem[]>(`/api/v1/projects/${projectId}/ai/history`, {
    params: { limit },
  })
}

// ---- 生成进度（轮询渲染阶段进度条与卡顿判断） ----
export interface AiProgressNode {
  round?: number
  stage?: string
  note?: string
  preview?: string
}

export interface AiProgress {
  active: boolean
  stage?: 'generating' | 'validating' | 'repairing'
  round?: number
  max_rounds?: number
  started_at?: number
  updated_at?: number
  elapsed_s?: number
  nodes?: AiProgressNode[]
}

export function getGenerationProgress(projectId: number, conversationId: number) {
  return api.get<AiProgress>(`/api/v1/projects/${projectId}/ai/progress`, {
    params: { conversation_id: conversationId },
  })
}
