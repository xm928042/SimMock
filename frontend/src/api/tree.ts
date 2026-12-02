/**
 * 项目树。
 *
 * 后端 GET /projects/{id}/tree 直接返回嵌套结构：
 *
 *   {
 *     directories: [
 *       { id, name, parent_id, children: [...], apis: [...] }
 *     ],
 *     root_apis: [ ... ]
 *   }
 */
import api from './client'

import type { ApiItem } from './apis'

export interface TreeDirectory {
  id: number
  name: string
  parent_id: number
  children: TreeDirectory[]
  apis: ApiItem[]
}

export interface ProjectTree {
  directories: TreeDirectory[]
  root_apis: ApiItem[]
}

export function getProjectTree(projectId: number, config?: { signal?: AbortSignal }) {
  return api.get<ProjectTree>(`/api/v1/projects/${projectId}/tree`, config)
}
