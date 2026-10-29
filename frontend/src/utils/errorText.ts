/**
 * 后端 422（pydantic 校验失败）→ 中文人话的映射。
 *
 * ============================ 改这个文件后必须重跑 ============================
 *   cd frontend && node --experimental-strip-types scripts/error-text.test.mts
 *   # 或整组一起跑（CI 的 `npm test` 跑的就是这条）：
 *   cd frontend && npm test
 * ===========================================================================
 *
 * ### 为什么要有这个文件（不是"把这句话特判一下"）
 * 事故原文：项目列表选「200条/页」，后端 page_size 上限是 100 →
 * 422 `{"type":"less_than_equal","loc":["query","page_size"],
 * "msg":"Input should be less than or equal to 100"}` → 弹窗里就是这句英文原文。
 *
 * 这类文案泄漏是个**类**问题，不是这一条的问题：任何带 `ge` / `le` / `min_length` /
 * 枚举的入参，传越界值都会走到同一句 `Input should be ...`。所以修法是按
 * `type` **查表**（pydantic 的 type 是稳定契约，见下表），而不是在拦截器里
 * 特判 `less_than_equal` 一句 —— 特判只能挡住这一次，下次谁加个 `ge=` 又漏出去。
 *
 * 两条不可让步的规矩：
 * 1. **查不到 type 就走通用兜底，绝不透传 `msg`。** 因为 `msg` 就是引擎原文本身
 *    （英文），兜底才是 vendor-neutral 的那一半。
 * 2. **`value_error` / `assertion_error` 例外**：那是**我们自己代码**抛的
 *    ValueError，msg 是人写的（中文），必须原样留 —— 去掉前缀即可。
 *    已知依赖它的既有链路：LoginView.vue、BankOpDialog.vue、ExampleEditor.vue。
 *
 * 映射表抄在 `scripts/error-text.test.mts` 的头部断言清单里，改表要同步改那份清单。
 */

import { i18n } from '../locales/index.ts'

/** 一条 422 明细。字段全标 unknown —— 脏数据不得把纯函数炸掉。 */
interface DetailItem {
  type?: unknown
  loc?: unknown
  msg?: unknown
  ctx?: unknown
}

/** 一次最多展开几条：更多只报条数，别把弹窗撑成一整页（AGENTS.md：无整页倾倒）。 */
const MAX_ITEMS = 3

/** loc 里的"容器段"，不是字段名本身。 */
const LOC_CONTAINERS = new Set(['body', 'query', 'path', 'header', 'cookie'])

/**
 * 引擎原文的指纹。真出了这些开头（一票否决）就说明某条消息没被翻译干净。
 * 同时钉住"value_error 那条不许把英文放出来"：万一哪天有人在后端
 * `raise ValueError("Input should be ...")`，这里兜住。
 */
const ENGINE_TEXT_RE =
  /^(input should|string should|value error|assertion failed|expected |invalid |error parsing|ensure this value)/i

/** 从 loc 里取字段名：取最后一段"既不是容器、又不是数组下标"的字符串。 */
export function fieldNameOf(loc: unknown): string {
  if (!Array.isArray(loc)) return ''
  for (let i = loc.length - 1; i >= 0; i--) {
    const seg = loc[i]
    // 数字段是数组下标（body.items.0.name），跳过继续往上找真字段名
    if (typeof seg !== 'string') continue
    const s = seg.trim()
    if (s && !LOC_CONTAINERS.has(s)) return s
  }
  return ''
}

function ctxNum(ctx: unknown, key: string): number | null {
  if (!ctx || typeof ctx !== 'object') return null
  const v = (ctx as Record<string, unknown>)[key]
  return typeof v === 'number' && Number.isFinite(v) ? v : null
}

/**
 * 有字段名就把字段名带进提示（用户要知道是哪个参数错了）；没有就不硬凑。
 *
 * 冒号与括号走目录（`errors.validation.withField` / `withBound`）而不是写死全角：
 * 英文界面必须是 `Value must not be greater than: page_size (100)`。
 */
function withField(field: string, head: string, tail = ''): string {
  const body = field ? i18n.global.t('errors.validation.withField', { head, field }) : head
  return tail ? i18n.global.t('errors.validation.withBound', { body, tail }) : body
}

/** `errors.validation.*` 的取值入口。键全部是本文件里写死的字面量，不来自后端。 */
const d = (key: string, named?: Record<string, unknown>): string =>
  i18n.global.t(key, named ?? {}) as string

/**
 * 按 `type` 映射成人话。返回 '' 表示"这一条映射不了"（调用方据此走兜底）。
 *
 * 分三档：
 * - 数字区间类（带 ctx 里的界）：把界写进提示，用户不用猜
 * - 格式/缺失类：点名参数 + 说清要什么
 * - 兜底：`参数 X 不合法`
 */
function mapItem(item: DetailItem): string {
  const field = fieldNameOf(item.loc)
  const ctx = item.ctx
  switch (item.type) {
    // ---- 区间：把界写出来（ctx 缺了就只说方向，不编数字）----
    case 'less_than_equal': {
      const le = ctxNum(ctx, 'le')
      return le === null
        ? withField(field, d('errors.validation.outOfRange'))
        : withField(field, d('errors.validation.le'), String(le))
    }
    case 'greater_than_equal': {
      const ge = ctxNum(ctx, 'ge')
      return ge === null
        ? withField(field, d('errors.validation.outOfRange'))
        : withField(field, d('errors.validation.ge'), String(ge))
    }
    case 'greater_than': {
      const gt = ctxNum(ctx, 'gt')
      return gt === null
        ? withField(field, d('errors.validation.outOfRange'))
        : withField(field, d('errors.validation.gt'), String(gt))
    }
    case 'less_than': {
      const lt = ctxNum(ctx, 'lt')
      return lt === null
        ? withField(field, d('errors.validation.outOfRange'))
        : withField(field, d('errors.validation.lt'), String(lt))
    }
    // ---- 缺失 / 类型 ----
    case 'missing':
      return withField(field, d('errors.validation.missing'))
    case 'int_parsing':
    case 'float_parsing':
    case 'decimal_parsing':
      return withField(field, d('errors.validation.number'))
    case 'bool_parsing':
      return withField(field, d('errors.validation.boolean'))
    case 'int_type':
      return withField(field, d('errors.validation.integer'))
    case 'float_type':
    case 'decimal_type':
      return withField(field, d('errors.validation.number'))
    case 'string_type':
      return withField(field, d('errors.validation.text'))
    case 'string_pattern_mismatch':
    case 'string_pattern':
      return withField(field, d('errors.validation.pattern'))
    case 'uuid_type':
    case 'uuid_parsing':
      return withField(field, d('errors.validation.uuid'))
    case 'url_parsing':
      return withField(field, d('errors.validation.url'))
    case 'url_scheme':
      return withField(field, d('errors.validation.urlScheme'))
    case 'json_invalid':
      return d('errors.validation.json')
    case 'datetime_parsing':
    case 'datetime_type':
    case 'datetime_from_date_parsing':
      return withField(field, d('errors.validation.datetime'))
    case 'date_parsing':
    case 'date_type':
      return withField(field, d('errors.validation.date'))
    // ---- 长度 ----
    case 'too_short':
    case 'string_too_short': {
      const min = ctxNum(ctx, 'min_length')
      return min === null
        ? withField(field, d('errors.validation.tooShort'))
        : withField(field, d('errors.validation.atLeast'), d('errors.validation.chars', { n: min }))
    }
    case 'too_long':
    case 'string_too_long': {
      const max = ctxNum(ctx, 'max_length')
      return max === null
        ? withField(field, d('errors.validation.tooLong'))
        : withField(field, d('errors.validation.atMost'), d('errors.validation.chars', { n: max }))
    }
    // ---- 取值域 ----
    case 'enum':
    case 'literal_error':
      return withField(field, d('errors.validation.enumValue'))
    case 'extra_forbidden':
      return field ? withField(field, d('errors.validation.extra')) : d('errors.validation.extraBare')
    // ---- 我们自己抛的：msg 是人写的，去掉框架前缀原样留 ----
    case 'value_error':
    case 'assertion_error':
      return ownMessage(item.msg)
    default:
      return '' // 未知 type → 调用方兜底，绝不把 msg 放出来
  }
}

/** 去掉 `Value error, ` 前缀；剩下的是英文引擎原文就当没这句（返回 ''）。 */
function ownMessage(msg: unknown): string {
  if (typeof msg !== 'string') return ''
  const text = msg.replace(/^Value error, /, '').trim()
  return !text || ENGINE_TEXT_RE.test(text) ? '' : text
}

/**
 * 把 FastAPI 的 `detail` 变成一句可直接弹给人看的提示。
 *
 * 返回 '' 表示"这个 detail 变不出人话"，调用方继续走它自己的兜底
 * （`data.message` → `error.message` → 「请求失败，请稍后再试」）。
 */
export function detailToUserText(detail: unknown): string {
  // 字符串形态：{"detail": "..."}。只去掉框架前缀，原文照旧（那是后端写的人话）
  if (typeof detail === 'string') {
    return detail.replace(/^Value error, /, '').trim()
  }
  if (!Array.isArray(detail) || detail.length === 0) return ''
  const parts: string[] = []
  for (const raw of detail) {
    if (!raw || typeof raw !== 'object') continue
    const item = raw as DetailItem
    // ★未知 type 一律走兜底，**不碰 msg**。理由：msg 就是引擎原文本身，
    //   我们无法证明某个没见过的 type 的 msg 是自己写的中文（5.x 断言钉住这一条）。
    //   只有上面显式列出的 type 才允许读 msg。
    const text = mapItem(item) || withField(fieldNameOf(item.loc), d('errors.validation.invalid'))
    parts.push(text)
    if (parts.length >= MAX_ITEMS) break
  }
  // 非空数组却一条都译不出来（全是脏数据）：仍给一句兜底，比让调用方弹
  // 「请求失败，请稍后再试」更贴近真相（确实是请求内容不合法）。
  if (!parts.length) return d('errors.validation.invalidAll')
  const more = detail.length - parts.length
  return (
    parts.join(d('errors.validation.itemSep')) +
    (more > 0 ? d('errors.validation.moreItems', { n: detail.length }) : '')
  )
}

/* ---------------------------------------------------------------------------
 * 传输层错误 → 中文人话
 *
 * 事故原文（2026-10-10，全局 timeout 当时还是 30s）：后端卡住，弹窗里是
 * `timeout of 30000ms exceeded`。全局超时后来上调到 60s，但这句英文照样会
 * 以新的毫秒数出现 —— 映射只看 axios 的 code，不看 message 里那个数字。
 *
 * 为什么单开一节而不是塞进上面的 detail 映射：
 * - detail 映射处理的是**有响应**的情况（后端说了什么 → 怎么翻译）；
 *   这一节处理的是**压根没响应**的情况。此时 `error.response` 是 undefined，
 *   `data` 全空，拦截器一路兜到 `error.message` —— 而 axios 的 message 就是
 *   引擎原文（英文、带内部毫秒数）。AGENTS.md 明令 vendor-neutral。
 * - 两者的判据不同（有 response vs 无 response），混在一起会把「后端返回了
 *   但结构认不出」也误判成网络问题。
 *
 * 与本文件既有规矩一致：**查不到就返回 ''，让调用方走自己的兜底**，
 * 绝不把 `error.message` 原样放出来（它可能是任意英文原文）。
 * ------------------------------------------------------------------------ */

/**
 * `AppError` 的响应体 → 当前语言的一句提示（设计 §5.7 / §6.2）。
 *
 * 后端给三样东西：`message`（中文，逐字不变，API 消费者与日志依赖它）、
 * `message_key`（叠加层）、`params`（键上的插值）。本函数的次序：
 *
 *   1. 有 `message_key` 且当前语言**真的**有这个键 → 按键渲染（英文界面出英文）；
 *   2. 否则退回中文 `message` —— 那是后端已经写好的人话，比任何兜底都准；
 *   3. 都没有 → ''，由调用方继续走 `detail` / 传输层 / 通用兜底。
 *
 * ⚠️ `te()` 必须走**当前语言**：键只在中文目录里存在时，英文界面会正确地拿不到键，
 *   从而退回中文 `message`（而不是显示键名本身）。
 * ⚠️ `params` 只在键命中时用得上；`message` 分支不回填（中文 message 已含值）。
 * ⚠️ 绝不把 `key` 显示给用户 —— 那是调试信息，不是文案。
 */
function appErrorText(obj: Record<string, unknown> | null): string {
  const key = typeof obj?.message_key === 'string' ? obj.message_key : ''
  const params = obj?.params
  if (key && i18n.global.te(key as never)) {
    return i18n.global.t(key as never, (params && typeof params === 'object' ? params : {}) as never) as string
  }
  return typeof obj?.message === 'string' ? obj.message : ''
}

/**
 * 任意 axios 错误 → **给人看的一句中文**。响应拦截器用它弹 toast，页面内的
 * 错误态也用它 —— 同一条链路，弹窗与页面上显示的永远是同一句话。
 *
 * 顺序与拦截器一致（历史顺序，别调）：后端 `message_key` → 后端 `message` →
 * 后端 `detail` → 传输层（超时/连不上）→ 通用兜底。`error.message` **永不**参与：
 * 那是 axios 的英文引擎原文（"Request failed with status code 500"），AGENTS.md 明令 vendor-neutral。
 *
 * ⚠️ 任何页面要"把错误显示在界面上"都必须调这里，不要自己写
 *   `e?.response?.data?.message || e?.message` —— `e.message` 就是那句英文，
 *   2026-10-29 项目列表的错误态实测显示成了 "Request failed with status code 500"。
 */
export function userFacingErrorText(error: unknown): string {
  const data = (error as { response?: { data?: unknown } } | null | undefined)?.response?.data
  const obj = data && typeof data === 'object' ? (data as Record<string, unknown>) : null
  const backendText =
    appErrorText(obj) ||
    detailToUserText(obj?.detail) ||
    (typeof data === 'string' ? data : '')
  return backendText || transportErrorText(error) || i18n.global.t('errors.request.failed')
}

/**
 * 诊断类错误（既有 `code` 又有中文 `message`）→ 当前语言。
 *
 * `TemplateRenderError` / `ValidateIssue` 不走 `AppError` 的 `message_key`：
 * code 能**唯一确定文案**的，目录里有 `errors.template.<code>` /
 * `errors.validate.<code>`；文案里带本次数字、成员名的那类刻意不建键
 * （按键翻译会把细节丢掉），原样回退中文 `message`（设计 §6.2）。
 *
 * 判定在哪一边？后端 `scripts/i18n/diagnostics_codes.json` 由 AST 生成，
 * 前端守卫 `diagnostics-key-coverage.test.mts` 按它双向断（该有键的有、不该有的没有）。
 */
function diagnosticText(
  ns: 'template' | 'validate',
  item: { code?: string | null; message?: string | null } | null | undefined,
): string {
  if (!item) return ''
  const key = item.code ? `errors.${ns}.${item.code}` : ''
  // te() 查的是**当前语言**：键只在中文目录时英文界面回退中文原文。
  if (key && i18n.global.te(key as never)) return i18n.global.t(key as never)
  return typeof item.message === 'string' ? item.message : ''
}

/** 预览 / 渲染失败 → 当前语言（`errors.template.<code>`，无键回退中文）。 */
export function templateErrorText(
  item: { code?: string | null; message?: string | null } | null | undefined,
): string {
  return diagnosticText('template', item)
}

/** 静态校验问题时 → 当前语言（`errors.validate.<code>`，无键回退中文）。 */
export function validateIssueText(
  item: { code?: string | null; message?: string | null } | null | undefined,
): string {
  return diagnosticText('validate', item)
}

/** axios 传输层错误里会出现的 code（axios 1.x，见 AxiosError 常量）。 */
const TIMEOUT_CODES = new Set(['ECONNABORTED', 'ETIMEDOUT'])
const NETWORK_CODES = new Set(['ERR_NETWORK'])

/**
 * 把「没拿到响应」的 axios 错误翻成人话。返回 '' 表示"这不是传输层问题"，
 * 调用方应继续用后端文案或自己的兜底。
 *
 * 只认 `code`（axios 1.x 的稳定契约），不靠正则去猜 message —— 后者换个
 * axios 版本或换运行环境（Node / 代理）措辞就变了，匹配不到就又漏英文出去。
 */
export function transportErrorText(error: unknown): string {
  if (!error || typeof error !== 'object') return ''
  // 有响应就不是传输层问题：那是后端说了什么的问题，交给 detailToUserText。
  if ((error as { response?: unknown }).response != null) return ''
  const code = (error as { code?: unknown }).code
  if (typeof code !== 'string') return ''
  if (TIMEOUT_CODES.has(code)) {
    // 说清「超时」+「可以怎么办」：光说超时，用户只会反复点重试。
    return i18n.global.t('errors.network.timeout')
  }
  if (NETWORK_CODES.has(code)) {
    // 这条最常见于后端没起来 —— 直接告诉用户去查后端，而不是让用户对着前端排查。
    return i18n.global.t('errors.network.unreachable')
  }
  return ''
}
