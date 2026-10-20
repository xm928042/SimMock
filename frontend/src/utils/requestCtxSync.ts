/**
 * 模拟请求上下文（RequestCtx）的规范化与同步纯函数（无 Vue 依赖，可单测）。
 *
 * 背景（2026-09-27 修复「试一试」请求体丢失）：
 * 上下文会被父级多处整对象替换——打开抽屉时 cloneCtx、智能预填、补缺/覆盖
 * 重填、粘贴导入、历史回填、日志复现。试一试的请求表单（早期叫 RequestContextForm，
 * 2026-10-12 起是 TryRequestCard）早期只做「子→父」
 * 单向镜像（local reactive + deep watch 整体 emit），父级替换后表单显示的是
 * 旧值，而「测试发送」用的是父级新值；用户改任意一个字段，deep watch 会把整份
 * 旧值（含 body）回灌父级，请求体就这样被静默丢掉——浏览器发出
 * `content-length: 0`，调用日志里请求体为空，用户以为「body 没回显」。
 *
 * 这里把「规范化 / 内容比较 / 就地灌入」抽成纯函数，双向绑定与单测共用一份口径。
 */

import type { RequestCtx } from '@/api/template'

/** 键序无关的规范化 JSON：对象键排序后序列化，避免键序差异造成「假变更」 */
function canonical(v: unknown): unknown {
  if (Array.isArray(v)) return v.map(canonical)
  if (v && typeof v === 'object') {
    const src = v as Record<string, unknown>
    const out: Record<string, unknown> = {}
    for (const k of Object.keys(src).sort()) out[k] = canonical(src[k])
    return out
  }
  return v
}

/**
 * 补齐 7 个字段的缺省值（与后端 build_default_context 的取值口径一致）。
 * 容器字段一律换新引用，顺带断开与调用方的对象别名。
 */
export function normalizeCtx(src?: RequestCtx | null): RequestCtx {
  const out: RequestCtx = {
    method: src?.method || 'GET',
    path: src?.path || '/',
    headers: { ...(src?.headers || {}) },
    query: { ...(src?.query || {}) },
    path_params: { ...(src?.path_params || {}) },
    body: src?.body ?? '',
    client_ip: src?.client_ip ?? '',
  }
  // 第 50 轮：Body 格式三件套是**可选**的，只在出现时带过去 ——
  // 老调用点/老数据没有它们，行为与之前逐字一致。
  if (src?.body_format) out.body_format = src.body_format
  if (src?.body_raw_type) out.body_raw_type = src.body_raw_type
  if (src?.body_rows) out.body_rows = src.body_rows.map((r) => ({ ...r }))
  return out
}

/** 规范化快照：用于「内容是否变化」比较（键序无关、缺省值对齐） */
export function ctxSnapshot(src?: RequestCtx | null): string {
  return JSON.stringify(canonical(normalizeCtx(src)))
}

/** 内容相等（忽略键序与缺省字段的书写差异） */
export function ctxEquals(a?: RequestCtx | null, b?: RequestCtx | null): boolean {
  return ctxSnapshot(a) === ctxSnapshot(b)
}

/**
 * 就地把 next 灌进 target（reactive 对象），逐字段覆盖。
 * 容器字段换新对象，避免 target 与 next 共享引用后再被单边改动。
 */
export function applyCtx(target: RequestCtx, next?: RequestCtx | null): void {
  const n = normalizeCtx(next)
  target.method = n.method
  target.path = n.path
  target.headers = { ...n.headers }
  target.query = { ...n.query }
  target.path_params = { ...n.path_params }
  target.body = n.body
  target.client_ip = n.client_ip
  // 可选字段：不存在时清掉，避免父级整对象替换后残留上一次的格式
  target.body_format = n.body_format
  target.body_raw_type = n.body_raw_type
  target.body_rows = n.body_rows ? n.body_rows.map((r) => ({ ...r })) : undefined
}
