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
  owner_id: number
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

/** 拉取项目列表（按 query.scope 过滤：mine / joined / public / all） */
export function listProjects(params?: { scope?: string }) {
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
