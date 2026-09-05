/** 项目级 API Token（REQ-058：CI 服务账号）。 */
import api from './client'

export interface ProjectToken {
  id: number
  project_id: number
  name: string
  scopes: string
  expires_at: string | null
  revoked: boolean
  created_at: string
}

export interface ProjectTokenCreated extends ProjectToken {
  /** 明文 token，仅创建时返回一次 */
  raw: string
}

export function listProjectTokens(projectId: number) {
  return api.get<ProjectToken[]>(`/api/v1/projects/${projectId}/tokens`)
}

export function createProjectToken(
  projectId: number,
  payload: { name: string; scopes: 'read' | 'write'; expires_days: number | null },
) {
  return api.post<ProjectTokenCreated>(`/api/v1/projects/${projectId}/tokens`, payload)
}

export function revokeProjectToken(projectId: number, tokenId: number) {
  return api.delete(`/api/v1/projects/${projectId}/tokens/${tokenId}`)
}
