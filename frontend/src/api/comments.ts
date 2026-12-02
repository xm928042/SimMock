/* 项目协作评论。 */
import api from './client'

export interface ProjectComment {
  id: number
  project_id: number
  api_id: number | null
  example_id: number | null
  user_id: number | null
  username: string | null
  /** 作者当前昵称；为空（没设/已注销）时回退 username 显示 */
  display_name: string | null
  /** 作者头像 URL；为空时前端首字母兜底 */
  avatar_url: string | null
  body: string
  created_at: string
  can_delete?: boolean
  /** 评论图片 id；读取走受成员校验的 commentImagePath()。 */
  image_ids?: number[]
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

/** 带图片评论：图片与正文同一次 multipart 请求创建（无未绑定图片）。 */
export function createCommentWithImages(
  projectId: number,
  payload: { body: string; api_id?: number; example_id?: number },
  files: Blob[],
) {
  const form = new FormData()
  form.append('body', payload.body)
  if (payload.api_id != null) form.append('api_id', String(payload.api_id))
  if (payload.example_id != null) form.append('example_id', String(payload.example_id))
  files.forEach((blob, index) => {
    form.append('files', blob, `comment-${index + 1}.webp`)
  })
  return api.post<ProjectComment>(
    `/api/v1/projects/${projectId}/comments/with-images`, form,
  )
}

/** 评论图片读取地址（需要 Bearer；展示层用 axios 拉 Blob 转 objectURL）。 */
export function commentImagePath(
  projectId: number, imageId: number, thumb = false,
): string {
  return `/api/v1/projects/${projectId}/comment-images/${imageId}${thumb ? '?thumb=true' : ''}`
}

export function deleteComment(commentId: number) {
  return api.delete(`/api/v1/comments/${commentId}`)
}
