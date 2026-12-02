/**
 * 项目相关接口封装
 */
import api from './client'
import { currentLocaleTag } from '@/locales'
import { uiLangFor } from '@/utils/uiLang'

export interface Project {
  id: number
  code: string
  name: string
  description?: string | null
  is_public: boolean
  is_disabled?: boolean
  owner_id: number
  global_headers?: Record<string, string> | null
  /** 项目级 CORS 来源（仅 /mock/*；后端拒绝 *） */
  cors_origins?: string[] | null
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

export interface MyRole {
  role: 'owner' | 'member' | 'viewer' | 'guest'
  is_admin: boolean
}

/* 当前用户在本项目中的唯一角色口径。silent：切项目失败不弹 toast。 */
export function getMyRole(id: number) {
  return api.get<MyRole>(`/api/v1/projects/${id}/my-role`, { silent: true })
}

/**
 * 新建项目的默认假数据语言（D22）：跟随**界面语言**，不是浏览器语言。
 *
 * ⚠️ 英文给 `en` 而不是 `en_US`：`faker_locales.py` 已裁定 `${faker_en}`
 * 取中性的 `en`，落到 en_US 会让用户在不知情时拿到美国格式的地址/电话。
 */
export function defaultFakerLocale(): string {
  return uiLangFor(currentLocaleTag()) === 'en' ? 'en' : 'zh_CN'
}

/** 创建项目 */
export function createProject(payload: Partial<Project>) {
  // 兜底放在 spread **之后**：对象 spread 会把显式 `undefined` / `null` 一起
  // 覆盖进来，放在前面等于没兜底。
  // 用 `||` 而不是 `??`：合法的 locale 一定是非空字符串，
  // 空串只可能来自表单占位值 —— 用 `??` 会把它原样发给后端换来 422，
  // 而用户的本意是「没选，用默认」。
  // `.trim()` 兜纯空白：`||` 只认 falsy，' ' 是 truthy。
  // `String(...)` 兜运行时非字符串：`42.trim()` 会抛
  // TypeError，转成 '42' 交给后端（路由级校验回 400，不是 422 —— '42'
  // 满足 schema 的 min_length=2，第六轮更正）。
  // 后端 ProjectCreate 已接收该字段；缺省（老客户端）落 zh_CN。
  return api.post<Project>('/api/v1/projects', {
    ...payload,
    faker_locale: String(payload.faker_locale ?? '').trim() || defaultFakerLocale(),
  })
}

/** 更新项目 */
export function updateProject(id: number, payload: Partial<Project>) {
  return api.put<Project>(`/api/v1/projects/${id}`, payload)
}

/** 删除项目 */
export function deleteProject(id: number) {
  return api.delete(`/api/v1/projects/${id}`)
}
