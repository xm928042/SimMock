/** 全局搜索（REQ-060）。 */
import api from './client'

export interface GlobalSearchResult {
  projects: { id: number; code: string; name: string }[]
  apis: { id: number; project_id: number; method: string; path: string; name: string | null }[]
  examples: { id: number; api_id: number; project_id: number | null; name: string }[]
  logs: { id: number; project_id: number | null; path: string; status: number }[]
}

export function globalSearch(q: string) {
  return api.get<GlobalSearchResult>('/api/v1/search', { params: { q } })
}
