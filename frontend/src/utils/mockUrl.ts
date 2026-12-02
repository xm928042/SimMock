/**
 * Mock URL 拼接工具。
 *
 * **所有 mock 请求都由 `/mock/{project_code}/{api_path}` 命中**，项目 code
 * 就是 URL 命名空间；项目没有其它前缀字段。
 * 保证「接口详情复制的 URL / 试一试默认地址 / cURL 命令」三处一致。
 */

export interface MockUrlProject {
  code: string
}

/** 保证路径以 "/" 开头，且末尾不带多余 "/"。 */
function normalizePath(p: string | null | undefined): string {
  if (!p) return ''
  const withSlash = p.startsWith('/') ? p : `/${p}`
  return withSlash.replace(/\/+$/, '')
}

/** 获取当前站点 origin，SSR / 测试环境下退化为空串。 */
function currentOrigin(): string {
  if (typeof window !== 'undefined' && window.location?.origin) {
    return window.location.origin
  }
  return ''
}

/**
 * 拼出可访问的 mock URL：`origin + /mock/{code} + api_path`。
 *
 * 用于「接口详情顶部展示的 mock URL」「复制到剪贴板」「cURL 命令」。
 */
export function buildMockUrl(
  project: MockUrlProject | null | undefined,
  apiPath: string | null | undefined,
): string {
  if (!project) return ''
  const origin = currentOrigin()
  const codePart = `/mock/${project.code}`
  const path = normalizePath(apiPath)
  return `${origin}${codePart}${path}`
}

/**
 * 试一试基础 URL：`origin + /mock/{code}`（不含 api path）。
 *
 * 试一试里 path 由用户自由填，这里只给前缀。
 */
export function buildMockBaseUrl(
  project: MockUrlProject | null | undefined,
): string {
  if (!project) return ''
  const origin = currentOrigin()
  return `${origin}/mock/${project.code}`
}
