/* 全局搜索。 */
import type { AxiosRequestConfig } from 'axios'
import api from './client'

export interface GlobalSearchResult {
  projects: { id: number; code: string; name: string }[]
  apis: { id: number; project_id: number; method: string; path: string; name: string | null }[]
  examples: { id: number; api_id: number; project_id: number | null; name: string }[]
  logs: { id: number; project_id: number | null; path: string; status: number }[]
  /** project_id → 项目名，后端随搜索结果一起返回。
   *  `projects` 只含**名字命中**的项目，靠接口/模板/日志命中的项目不在其中，
   *  所以接口行的项目名必须查这张表，不能查 `projects`。 */
  project_names: Record<string, string>
}

export function globalSearch(q: string, config?: AxiosRequestConfig) {
  return api.get<GlobalSearchResult>('/api/v1/search', { ...config, params: { q } })
}
