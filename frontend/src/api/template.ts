/**
 * 模板调试相关接口。
 *
 * 这些接口给"模板编辑器 + 函数库 + 用户手册"几个面板用，
 * 不直接对接 Mock 引擎本身——Mock 引擎的渲染发生在 mock 入口路由。
 */
import type { AxiosRequestConfig } from 'axios'
import api from './client'

export interface RequestCtx {
  method?: string
  path?: string
  headers?: Record<string, any>
  query?: Record<string, any>
  body?: string | null
  path_params?: Record<string, any>
  client_ip?: string | null
  /**
   * 第 50 轮：请求正文的**格式分类**（与「数据银行 → 新建 → 接口请求」的 Body
   * 四分类一致）。缺省按 raw 处理，老数据/老调用点行为不变。
   * `body` 仍保存序列化后的字符串（urlencoded 形如 `a=1&b=2`；form_data 为空），
   * `body_rows` 只在 urlencoded / form_data 下有意义。
   */
  body_format?: 'none' | 'raw' | 'urlencoded' | 'form_data'
  /** raw 的子类型（决定默认 Content-Type）。 */
  body_raw_type?: 'json' | 'text' | 'xml'
  /** urlencoded / form_data 的键值行（有序、可停用）。 */
  body_rows?: { key: string; value: string; enabled?: boolean; type?: string }[]
}

export interface PreviewResult {
  ok: boolean
  mode: 'json' | 'text' | string
  output?: string | null
  error?: { code: string; message: string; message_en?: string | null; path?: string | null } | null
}

export interface ValidateIssue {
  level: 'error' | 'warning'
  code: string
  message: string
  /** 英文同义文案；缺省/空串时前端回落中文 `message`（见 utils/errorText.ts）。 */
  message_en?: string | null
  path?: string | null
  // 1-based 行 / 列 / 区间，给编辑器 setMarkers 用
  line?: number | null
  column?: number | null
  end_line?: number | null
  end_column?: number | null
}

export interface ValidateResult {
  ok: boolean
  mode: string
  issues: ValidateIssue[]
}

export interface TryResult {
  ok: boolean
  value?: any
  type?: string | null
  error?: { code: string; message: string; message_en?: string | null; path?: string | null } | null
}

export interface FunctionMeta {
  name: string
  category: string
  signature: string
  /** 中文说明。**永远有**（AI 知识库按中文关键词匹配，也是英文缺失时的回落）。 */
  description: string
  /**
   * 英文说明。**可能没有这个键，也可能是空串** —— 两种都当「没有英文」，回落到
   * `description`。取用一律走 `utils/fnText.ts` 的 `fnDescriptionOf()`，别在这里
   * 自己判 locale：四处消费点各写一遍必然漂移（2026-10-30 起）。
   */
  description_en?: string
  /**
   * 名称 / 签名的英文半（2026-10-30）。只有**含中文**的条目才需要（指令类的
   * 占位符 `变量名` / `<字段>`）；与 `description_en` 同一条约定，取用走
   * `fnText.ts` 的 `fnNameOf()` / `fnSignatureOf()`。
   */
  name_en?: string
  signature_en?: string
  example: string
  returns: string
  /**
   * 面板行为开关：
   * - `expr`（缺省）：合法表达式，给「试运行」「插入」两个按钮
   * - `snippet`：JSON 结构级片段（`$if` / `$switch` / `${repeat(...)}` 等），**不给按钮** ——
   *   插到光标处插进去就是语法错；「试运行」也只会**假成功**
   *   （`/template/try` 走 eval_expression，把它当 dict 字面量求值后原样回显）
   *
   * ⚠️ **可选**：后端 407 条里只有 22 条带这个键；另外 385 条没有 ——
   * 346 条由 faker_doc 批量生成，39 条手写在 manual.py 里（random / time /
   * encode / http / id / utils），**不只是 faker 分类**。
   * 读侧必须按缺省（expr）处理，不能假设它一定存在。
   */
  kind?: 'expr' | 'snippet'
}

export interface FunctionsResp {
  categories: {
    key: string
    label: string
    /** 英文名；缺省时前端回落 `label`（与函数说明同一条规则）。 */
    label_en?: string
  }[]
  functions: FunctionMeta[]
}

export function previewTemplate(
  payload: {
    template: string
    mode?: 'auto' | 'json' | 'text'
    request?: RequestCtx
    /**
     * 项目 id。**只用来读该项目的项目级持久变量**（`api_id IS NULL` 的行），
     * 让预览能渲染出 `${vars.global.*}`。
     * 缺省 = 不读，`${vars.global.X}` 在预览里判未定义。
     */
    project_id?: number | null
    /**
     * 接口 id（2026-10-14 一期返工，spec §5.3）。**只用来读该接口的接口级持久值**，
     * 喂进 `${vars.interface.*}` —— 与 `project_id` 并列在顶层，故意**不放进
     * `RequestCtx`**：`RequestCtx` 是「模板里能引用的请求上下文」，而 api_id 是
     * 「读哪一批持久值」的维度（后端 `PreviewRequest.api_id` 有完整理由）。
     * 缺省 = 不读接口级，`${vars.interface.X}` 在预览里判未定义。
     */
    api_id?: number | null
    /**
     * 该示例**真实**走不走 JSON 渲染（后端 `PreviewRequest.is_json`）。
     * 真跑按 Content-Type 决定，预览原来按内容嗅探 —— 两者不同会让
     * 「JSON 示例 + body 不以 `{` 开头」出现「预览 ok、真跑 500」。
     * 传了后端就以它为准；缺省 = 沿用嗅探（向后兼容）。
     */
    is_json?: boolean | null
    /**
     * 示例的响应格式（json / xml / html / text / asset）。
     * **asset 必须单独处理**：真跑对 asset 完全不渲染、只用 `parse_redirect_body`
     * 严格解析 `asset:<数字>`，预览同语义才不会出现「预览绿、真跑 500」。
     */
    format?: string | null
    /**
     * 该示例的**响应头原始值**。后端用它按真跑同款规则推算 Content-Type → is_json
     * （第 89 轮审计 N7-5）：前端自算对不齐模板渲染/空串回落/禁用行等边界。
     */
    response_headers?: Record<string, unknown> | null
  },
  config?: AxiosRequestConfig,
) {
  return api.post<PreviewResult>('/api/v1/template/preview', payload, config)
}

export function validateTemplate(
  payload: { template: string; mode?: 'auto' | 'json' | 'text' },
  config?: AxiosRequestConfig,
) {
  return api.post<ValidateResult>('/api/v1/template/validate', payload, config)
}

export function tryExpression(payload: {
  expression: string
  request?: RequestCtx
  /**
   * 项目 id：传了才会读该项目的项目级持久变量喂 vars.global，
   * hover 回显 `${vars.global.X}` 才有值可言（2026-10-13 修：
   * 这条路以前不读变量，凡引用全局变量一律报未定义）。
   */
  projectId?: number | null
  /**
   * 接口 id：同 `previewTemplate` 的 `api_id`，取该接口的接口级持久值喂
   * `${vars.interface.X}`（hover 回显那条路）。
   */
  apiId?: number | null
}) {
  return api.post<TryResult>('/api/v1/template/try', {
    ...payload,
    project_id: payload.projectId ?? undefined,
    api_id: payload.apiId ?? undefined,
  })
}

/**
 * 一个可用的假数据语言。
 *
 * `label` 已是后端算好的显示文案（无地区后缀只写语言名、有后缀才加括号），
 * 前端**直接渲染 label**，不要再自己拼「语言（国家）」—— 那套规则依赖
 * 「语言名是否含国名」「是否与同组无后缀项撞名」等判断，抄一份必然分叉。
 */
export interface FakerLocale {
  /** 存进 DB 的值，如 `zh_CN` */
  code: string
  /** 中文名，如 `简体中文`、`德语（德国）` */
  label: string
  /** 该语言自称，如 `Deutsch` —— 搜索要能匹配它 */
  native: string
  /** 语言标记，`${faker_en}` 用它，如 `en` */
  short: string
  /** 非空表示该 locale 已被上游标记废弃，值是替代建议 */
  deprecated: string
}

export interface FakerLocalesResp {
  /** 后端默认语言（当前是 zh_CN） */
  default: string
  locales: FakerLocale[]
}

/**
 * 可用假数据语言清单（项目设置下拉的数据源）。
 *
 * 列表由**后端随 Faker 版本派生**，不是前端硬编码 —— 硬编码会在
 * Faker 升降级后与实际可用集合脱节。
 */
export function listFakerLocales() {
  return api.get<FakerLocalesResp>('/api/v1/template/faker/locales')
}

export function listFunctions(category?: string) {
  return api.get<FunctionsResp>('/api/v1/template/functions', {
    params: category ? { category } : undefined,
  })
}

export function getManual() {
  return api.get<{ format: string; content: string }>(
    '/api/v1/template/manual',
  )
}
