/**
 * 项目相关接口封装
 */
import api from './client'

export interface Project {
  id: number
  code: string
  name: string
  description?: string | null
  base_path: string
  is_public: boolean
  is_disabled?: boolean
  owner_id: number
  global_headers?: Record<string, string> | null
  /** 项目级 CORS 来源（仅 /mock/*；后端拒绝 *） */
  cors_origins?: string[] | null
  /** 项目默认场景；null/空 = 不启用场景 */
  active_scenario?: string | null
  /** 场景请求头名（默认 X-Mock-Scenario） */
  scenario_header?: string
  fallback_upstream?: {
    enabled: boolean
    base_url: string
    timeout_s: number
    headers: Record<string, string>
    allow_private: boolean
  } | null
  record_misses?: boolean
  log_retention_days?: number | null
  /**
   * 假数据语言（Faker locale，如 `zh_CN`）。决定模板里 faker 生成的
   * 姓名/地址用什么语言。后端缺省为简体中文。
   *
   * 可选值**不要在前端硬编码** —— 用 `listFakerLocales()` 取，
   * 列表来自 Faker 当前版本的可用 locale 集合。
   */
  faker_locale?: string
  default_ai_binding_id?: number | null
  default_datasource_id?: number | null
  created_at?: string
  updated_at?: string
}

/**
 * 后端项目列表的分页响应壳。
 *
 * 后端用统一的 PaginatedResponse 包装，前端务必通过 .items 取数组。
 * 早期接口返回过纯数组，所以这里加注释提醒后续维护：不要再误把
 * res.data 直接当数组用。
 */
export interface ProjectListResponse {
  items: Project[]
  total: number
  page: number
  page_size: number
}

/**
 * 拉取项目列表
 *
 * 参数 view 对齐后端 query 名（之前前端误传 scope=...，后端永远走默认 all
 * 视图，导致"公共"tab 也能看到私有项目）：
 *   - mine    我作为 owner 的项目
 *   - joined  我作为成员加入的项目
 *   - public  is_public=True 的项目
 *   - all     三者并集（默认）
 */
export type ProjectListView = 'mine' | 'joined' | 'public' | 'all'

export function listProjects(params?: { view?: ProjectListView; search?: string; page?: number; page_size?: number }) {
  return api.get<ProjectListResponse>('/api/v1/projects', { params })
}

/** 获取项目详情 */
export function getProject(id: number) {
  return api.get<Project>(`/api/v1/projects/${id}`)
}

/** 创建项目 */
export function createProject(payload: Partial<Project>) {
  return api.post<Project>('/api/v1/projects', payload)
}

/** 更新项目 */
export function updateProject(id: number, payload: Partial<Project>) {
  return api.put<Project>(`/api/v1/projects/${id}`, payload)
}

/** 删除项目 */
export function deleteProject(id: number) {
  return api.delete(`/api/v1/projects/${id}`)
}
