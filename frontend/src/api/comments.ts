/** 项目协作评论（WP10）。 */
import api from './client'

export interface ProjectComment {
  id: number
  project_id: number
  api_id: number | null
  example_id: number | null
  user_id: number | null
  username: string | null
  body: string
  created_at: string
  can_delete?: boolean
}

export function listComments(
  projectId: number,
  params: { api_id?: number; example_id?: number } = {},
) {
  return api.get<ProjectComment[]>(`/api/v1/projects/${projectId}/comments`, { params })
}

export function createComment(
  projectId: number,
  payload: { body: string; api_id?: number; example_id?: number },
) {
  return api.post<ProjectComment>(`/api/v1/projects/${projectId}/comments`, payload)
}

export function deleteComment(commentId: number) {
  return api.delete(`/api/v1/comments/${commentId}`)
}
