/**
 * 「试一试」请求卡的纯函数（无 Vue 依赖，可单测）。
 *
 * 为什么单拆一个文件：仓库没有 jsdom / SFC 编译链，混在 .vue 里的逻辑等于没有
 * 测试（与 utils/httpBodyFormat.ts 同一条理由）。这里放三条判据：
 *
 *   ① path_params 只读回显的推导 —— 口径必须与后端 `_template_to_regex`
 *      （backend/app/services/mock_router.py:82）逐字一致：`{name}` → 命名组、
 *      组体 `[^/]+`、贪婪匹配、整串锚定。前端推错了比不推更糟：用户会按错的
 *      值去配 match_path_params，然后在真实请求里对不上。
 *   ② Headers 页签的 JSON 文本解析（与 BankOpDialog 的 httpHeadersText 同一种
 *      存法，但这里要给中文错误原因）
 *
 * 查询参数表 ↔ 字典的换算（queryRowsFromCtx / queryDictFromRows）放在
 * httpBodyFormat.ts —— 它与 applyQueryRows / mergeQueryRows 同属「Params 页签」
 * 一族，且那个文件同样零依赖、能被 node 测试直接 import。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/try-request-card.test.mts
 */

/** 与后端 _TEMPLATE_PARAM_RE 同名同式：\{([a-zA-Z_][a-zA-Z0-9_]*)\} */
import { i18n } from '../locales/index.ts'
import {
  jsonErrorInlineText, normalizeJsonEdgeWhitespace, parseJsonError,
} from './jsonErrorText.ts'

/** 取译文。**调用时**取：模块级常量在 import 时求值，会把语言冻住。 */
const tr = (key: string, named?: Record<string, unknown>): string =>
  i18n.global.t(key, named ?? {}) as string

const TEMPLATE_PARAM_RE = /\{([a-zA-Z_][a-zA-Z0-9_]*)\}/g

/** 与前端 Api.match_type 的取值域一致（api/apis.ts 的 MatchType，此处不引入以免拖进 axios） */
export type TryMatchType = 'exact' | 'template' | 'contains' | 'regex'

/**
 * 正则字面量转义。字符集与 Python re.escape **不完全相同**（3.7+ 还转义 - & ~ #
 * 与空白），但对 URL path 的字面量功能等价：少转的这几个在字符类外本就是字面量。
 */
function escapeRe(s: string): string {
  return s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

/**
 * 从用户输入的路径里取出「真正属于路由路径」的那一段。
 *
 * `?` 之后是查询串（归 Params 表管），`#` 之后是 fragment —— 浏览器发请求时本来就会
 * 丢掉 fragment，所以它既不能参与 path_params 推导，也不能留在要发的 URL 里。少了
 * 这一步：回显和逐条预判会说 `wms=b#frag`，而服务端按 `wms=b` 提取，「仅匹配」与
 * 「测试发送」对同一条路径给出相反结论。
 */
export function pathForParamExtraction(path: string | undefined | null): string {
  const raw = path || ''
  const cuts = [raw.indexOf('?'), raw.indexOf('#')].filter((i) => i >= 0)
  const cut = cuts.length ? Math.min(...cuts) : raw.length
  return raw.slice(0, cut)
}

/**
 * template 路由 → path_params。口径同后端 `_template_to_regex` + `_match_template`。
 *
 * ⚠️ 贪婪是**特性不是疏忽**：`/ps/{fm}_{wms}` 配 `/ps/a_b_c` 得到
 * `{fm: 'a_b', wms: 'c'}`，与 Python `re` 的回溯结果逐字相同。改成惰性就会
 * 和后端不一致，而那正是「按错的值配条件」的成因。
 */
export function pathParamsFromTemplate(route: string, path: string): Record<string, string> | null {
  if (!route || !path) return null
  let src = ''
  let pos = 0
  for (const m of route.matchAll(TEMPLATE_PARAM_RE)) {
    const at = m.index ?? 0
    src += escapeRe(route.slice(pos, at)) + `(?<${m[1]}>[^/]+)`
    pos = at + m[0].length
  }
  src += escapeRe(route.slice(pos))
  let m: RegExpExecArray | null
  try {
    m = new RegExp(`^${src}$`).exec(path)
  } catch {
    // 重名占位符（/a/{x}/b/{x}）会生成重复命名组，JS 直接抛 SyntaxError。后端同样
    // 不拦（apis.py 只校验 regex 型，mock_router.py 也没 try），但这里抛出去是在
    // computed 里 —— 整张请求卡连路径框带发送按钮一起消失。宁可不回显。
    return null
  }
  // ⚠️ 匹配成功但一个占位符都没有时 groups 是 undefined，那是**空 dict**而不是
  // 「没匹配上」——后端返回 m.groupdict()，同样给 {}。把这两种情况混为一谈，会让
  // 一条完全对得上的路径显示成「提不出路径参数」。
  if (!m) return null
  return m.groups ? { ...m.groups } : {}
}

export type PathParamsEcho =
  /** 这个接口不提路径参数（exact / contains / regex / 没给路由） */
  | { kind: 'none' }
  /** template 路由，但当前路径对不上模板 */
  | { kind: 'miss' }
  | { kind: 'ok'; params: Record<string, string> }

/**
 * 路径参数回显的结论。
 *
 * 只有 template 敢在前端推：
 * - exact / contains：后端 `_match_exact` / `_match_contains` 明确不提参数
 *   （mock_router.py:127 的注释：「要抽参用 template / regex」）。
 * - regex：用户写的 Python 正则（`(?P<x>...)` / `(?i)` / 反向引用）不能安全地
 *   搬到 JS，编译不过或语义漂移都会给出**错的**值，宁可显示「不提」。
 */
export function pathParamsEcho(
  route: string | undefined | null,
  matchType: TryMatchType | undefined | null,
  path: string | undefined | null,
): PathParamsEcho {
  if (matchType !== 'template' || !route) return { kind: 'none' }
  // 只拿路由路径那一段：查询串与 fragment 都不参与推导
  const clean = pathForParamExtraction(path)
  if (!clean) return { kind: 'none' }
  const params = pathParamsFromTemplate(route, clean)
  return params ? { kind: 'ok', params } : { kind: 'miss' }
}

/**
 * 解析失败时的**结构化**提示（供字段下方的 InlineErrorHint 渲染）。
 *
 * `error` 是单行完整文案：aria-label / tooltip / 「发送」按钮的禁用原因都要它。
 * title/detail/location 拆开是为了让界面能分层次展示 —— 结论、行列、原因。
 * 三者与 error 必须描述同一件事；改文案时一起改（有守卫钉住）。
 */
export interface HeadersParseError {
  ok: false
  error: string
  title: string
  detail: string
  location: string
}

export type HeadersParse =
  | { ok: true; headers: Record<string, any> }
  | HeadersParseError

/**
 * Headers 页签的 JSON 文本 → 字典。
 *
 * 空文本算合法（等于没有头），不弹错；解析失败时**不返回半个字典** —— 调用方
 * 应当保留上一次的合法值，并把 error 显示出来。与 BankOpDialog 对
 * httpHeadersText 的口径一致：用户那段是文本，解析不过绝不能静默吞掉。
 *
 * ⚠️ 错误原因必须走 `jsonErrorText`：`JSON.parse` 抛的是 V8/Firefox 的英文
 * 实现文案，原样上屏既不是系统语言，也不指出位置。
 */
export function parseHeadersText(text: string): HeadersParse {
  const raw = text || ''
  const s = raw.trim()
  if (!s) return { ok: true, headers: {} }
  //（trim 会把带前导空行的第 4 行报成第 2 行）
  const src = normalizeJsonEdgeWhitespace(raw)
  let v: unknown
  try {
    v = JSON.parse(src)
  } catch (e) {
    const parts = parseJsonError(e, src)
    return {
      ok: false,
      title: tr('tryRequestCard.invalidJsonTitle'),
      detail: parts.detail,
      location: parts.location,
      error: tr('tryRequestCard.invalidJson', { msg: jsonErrorInlineText(e, src) }),
    }
  }
  if (typeof v !== 'object' || v === null || Array.isArray(v)) {
    return {
      ok: false,
      title: tr('tryRequestCard.notObjectTitle'),
      detail: tr('tryRequestCard.notObjectDetail'),
      location: '',
      error: tr('tryRequestCard.mustBeObject'),
    }
  }
  return { ok: true, headers: v as Record<string, any> }
}

/** 字典 → Headers 页签文本（父组件整对象替换时回填用）。空字典给空串，不给 "{}"。 */
export function serializeHeaders(headers?: Record<string, any> | null): string {
  if (!headers) return ''
  const keys = Object.keys(headers)
  if (!keys.length) return ''
  return JSON.stringify(headers, null, 2)
}
