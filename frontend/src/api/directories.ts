/**
 * 目录相关接口。
 *
 * Directory 是项目下接口的"文件夹"。后端用 parent_id 维护层级，
 * 0 表示根目录。前端拿到列表后自己组织成树。
 */
import api from './client'

export interface Directory {
  id: number
  project_id: number
  parent_id: number
  name: string
  sort_order: number
  created_at?: string
  updated_at?: string
}

/** 拉取项目下所有目录（扁平列表，前端自己组装）。*/
export function listDirectories(projectId: number) {
  return api.get<Directory[]>(`/api/v1/projects/${projectId}/directories`)
}

/** 新建目录。parent_id=0 表示挂到根。*/
export function createDirectory(
  projectId: number,
  payload: { name: string; parent_id?: number; sort_order?: number },
) {
  return api.post<Directory>(
    `/api/v1/projects/${projectId}/directories`,
    payload,
  )
}

/**
 * 重命名或移动目录（修改 parent_id 即"移动"）。
 *
 * options.silent=true 时，axios 拦截器不再自动弹 ElMessage，业务方自己处理。
 */
export function updateDirectory(
  directoryId: number,
  payload: Partial<Pick<Directory, 'name' | 'parent_id' | 'sort_order'>>,
  options?: { silent?: boolean },
) {
  return api.put<Directory>(
    `/api/v1/directories/${directoryId}`,
    payload,
    { silent: options?.silent },
  )
}

/** 级联删除目录及其下所有接口。*/
export function deleteDirectory(directoryId: number) {
  return api.delete(`/api/v1/directories/${directoryId}`)
}
