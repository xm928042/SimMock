/**
 * 「试一试」变量解析的纯函数层。
 *
 * 为什么单独成文件：`TryRunner.vue` 里的克隆 / 快速路径 / 分批 / 头值校验
 * 全是无 UI 依赖的纯逻辑，放进 SFC 只能靠源码形状守卫（会跟着实现一起烂）。
 * 这里用真实函数行为被测（`scripts/try-resolve-vars.test.mts`）。
 *
 * 单一真源：
 * 占位符扫描复用 `varTokens.scanVarSpans`，绝不写第二份词法器；
 * 头值字符集与后端 `http_header_policy.py` 同口径（C0 除 TAB + DEL）。
 */
import type { RequestCtx, ResolveVarsItem } from '@/api/template'
import { hasVarReferences } from './varTokens.ts'

export { hasVarReferences }

/** 与后端 `HEADER_VALUE_POLICY` 同口径；两侧改动必须同改。 */
export const HEADER_VALUE_POLICY = {
  tabAllowed: true,
  maxC0: 0x1f,
  delCode: 0x7f,
} as const

/** C0（TAB 除外）与 DEL 不允许出现在出站头值里。 */
export function isForbiddenHeaderValueChar(code: number): boolean {
  return (code <= HEADER_VALUE_POLICY.maxC0 && code !== 0x09)
    || code === HEADER_VALUE_POLICY.delCode
}

/**
 * 出站头值校验：返回**错误字段键**（`headers.<k>`），供 `varErrors` 直接使用。
 * 空值放行；非字符串按 String() 判（与发送时 `headers.set` 的 coercion 一致）。
 */
export function validateOutboundHeaderValues(headers: Record<string, unknown>): string[] {
  const bad: string[] = []
  for (const [k, v] of Object.entries(headers || {})) {
    const text = v == null ? '' : String(v)
    for (const ch of text) {
      if (isForbiddenHeaderValueChar(ch.codePointAt(0) ?? 0)) {
        bad.push(`headers.${k}`)
        break
      }
    }
  }
  return bad
}

/**
 * 上下文克隆的**唯一**口径（初始化 / 打开 / 父级替换 / 发送副本共用）。
 *
 * 修复：旧 `cloneCtx` 只复制七个字段，`body_format` /
 * `body_rows` / `body_raw_type` 被丢掉 —— urlencoded 行里的变量解析后写回
 * 副本时没有行可写，form-data 直接丢正文，发出去的是 `%24%7B…%7D`。
 * 现在发送字段与 UI 字段一起克隆，且 `body_rows` 逐行浅拷贝（改副本不污染输入）。
 */
export function cloneRequestCtx(src: RequestCtx | undefined, fallbackPath?: string): RequestCtx {
  const defPath = fallbackPath && fallbackPath !== '/' ? fallbackPath : '/'
  if (!src) {
    return {
      method: 'GET', path: defPath, headers: {}, query: {},
      path_params: {}, body: '', client_ip: '', body_rows: [],
    }
  }
  const path = (src.path === '/' || !src.path) && fallbackPath && fallbackPath !== '/'
    ? fallbackPath : src.path
  return {
    method: src.method ?? 'GET',
    path: path || '/',
    headers: { ...(src.headers || {}) },
    query: { ...(src.query || {}) },
    path_params: { ...(src.path_params || {}) },
    body: src.body ?? '',
    client_ip: src.client_ip ?? '',
    body_format: src.body_format,
    body_raw_type: src.body_raw_type,
    body_rows: (src.body_rows ?? []).map((r) => ({ ...r })),
  }
}

/* ------------------------------------------------------------------ */
/* 分批：与后端 /template/resolve-vars 的形状闸同值（改一处必须同改）  */
/* ------------------------------------------------------------------ */

export const RESOLVE_MAX_ITEMS = 128
export const RESOLVE_MAX_KEY = 128
export const RESOLVE_MAX_TEXT = 65_536
export const RESOLVE_MAX_TOTAL_CHARS = 262_144

export interface ResolveBatchPlan {
  /** 只需解析的字段（含引用的），按后端上限切好的批次。 */
  batches: ResolveVarsItem[][]
  /** 单字段物理超界：整条失败（绝不切片 —— 切片会改变渲染语义）。 */
  error: { key: string; limit: number } | null
}

/**
 * 按后端形状闸分批。三个关键语义：
 * 1. **只收集含引用的字段**：零引用字段不发请求（快速路径的前提）；
 * 2. 单字段 key/text 超过后端 Field 上限 → 整条失败并点名字段（不静默截断）；
 * 3. 批次按「条数 ≤128 且 sum(key+text) ≤262144」切，绝不拆单字段文本。
 */
export function splitResolveBatches(items: ResolveVarsItem[]): ResolveBatchPlan {
  const relevant: ResolveVarsItem[] = []
  // 上限按 **Unicode 码点** 计（`[...s].length`），不是 UTF-16 码元：
  // 后端 Pydantic `max_length` 用 Python len（码点）。emoji / 扩展区汉字
  // 在 JS `.length` 里算 2，会提前把合法字段判成超界。
  const cpLen = (s: string) => [...s].length
  for (const item of items) {
    if (!hasVarReferences(item.text)) continue
    if (cpLen(item.key) > RESOLVE_MAX_KEY) return { batches: [], error: { key: item.key, limit: RESOLVE_MAX_KEY } }
    if (cpLen(item.text) > RESOLVE_MAX_TEXT) return { batches: [], error: { key: item.key, limit: RESOLVE_MAX_TEXT } }
    relevant.push(item)
  }
  const batches: ResolveVarsItem[][] = []
  let current: ResolveVarsItem[] = []
  let chars = 0
  for (const item of relevant) {
    const cost = cpLen(item.key) + cpLen(item.text)
    if (current.length >= RESOLVE_MAX_ITEMS
      || (current.length > 0 && chars + cost > RESOLVE_MAX_TOTAL_CHARS)) {
      batches.push(current)
      current = []
      chars = 0
    }
    current.push(item)
    chars += cost
  }
  if (current.length) batches.push(current)
  return { batches, error: null }
}
