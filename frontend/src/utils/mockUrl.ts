/**
 * Mock URL 拼接工具（方案 B）。
 *
 * 方案 B：所有 mock 请求统一走 `/mock/{project_code}/...`（或 base_path 已含前缀），
 * 用一份 helper 保证「接口详情复制的 URL / 试一试默认地址 / cURL 命令」三处一致。
 *
 * 规则：
 * - 生产环境（同源部署）：使用当前 window.location.origin
 * - 项目 base_path 有值（如 "/demo" 或 "/mock/demo"）→ 直接用
 * - 项目 base_path 为空或仅 "/" → 拼 `/mock/{code}`
 * - 处理路径去尾斜杠、api path 加头斜杠，避免出现 "//" 或缺 "/"
 */

export interface MockUrlProject {
  code: string
  base_path?: string | null
}

/** 保证路径以 "/" 开头，且末尾不带多余 "/"。 */
function normalizePath(p: string | null | undefined): string {
  if (!p) return ''
  const withSlash = p.startsWith('/') ? p : `/${p}`
  return withSlash.replace(/\/+$/, '')
}

/** 若 base_path 已经是完整的 `/mock/xxx` 前缀，直接使用；否则加 `/mock` 前缀。 */
function resolveBase(project: MockUrlProject): string {
  const base = normalizePath(project.base_path || '')
  if (base && base !== '/') {
    // 用户在项目设置里配了 base_path，就当他知道自己要什么，不再叠加 /mock
    return base
  }
  return `/mock/${project.code}`
}

/** 获取当前站点 origin，SSR / 测试环境下退化为空串。 */
function currentOrigin(): string {
  if (typeof window !== 'undefined' && window.location?.origin) {
    return window.location.origin
  }
  return ''
}

/**
 * 拼出可访问的 mock URL：origin + base + apiPath。
 *
 * 用于「接口详情顶部展示的 mock URL」「复制到剪贴板」「cURL 命令」。
 */
export function buildMockUrl(project: MockUrlProject | null | undefined, apiPath: string | null | undefined): string {
  if (!project) return ''
  const origin = currentOrigin()
  const base = resolveBase(project)
  const path = apiPath ? (apiPath.startsWith('/') ? apiPath : `/${apiPath}`) : ''
  return `${origin}${base}${path}`
}

/**
 * 试一试基础 URL：origin + base（不含 api path）。
 *
 * 试一试里 path 由用户自由填，这里只给前缀。
 */
export function buildMockBaseUrl(project: MockUrlProject | null | undefined): string {
  if (!project) return ''
  const origin = currentOrigin()
  const base = resolveBase(project)
  return `${origin}${base}`
}
