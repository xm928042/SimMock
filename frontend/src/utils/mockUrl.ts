/**
 * Mock URL 拼接工具（方案 B 最终版）。
 *
 * 方案 B 明确：**所有 mock 请求都由 `/mock/{project_code}/{api_path}` 命中**，
 * 后端的 mock 引擎只认这个前缀，不使用项目 `base_path` 做匹配。
 * 因此这里的拼接规则也强制 `/mock/{project_code}` 作为外层前缀，忽略 `base_path`：
 *   - `base_path` 仅作为「新建 API 时的路径提示」等 UI 用途，与真正命中的 URL 无关
 *   - 保证「接口详情复制的 URL / 试一试默认地址 / cURL 命令」三处一致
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
 * 明确不使用 `project.base_path`，避免和后端匹配路径产生歧义。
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
