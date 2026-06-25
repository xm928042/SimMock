/**
 * 项目导入导出（M13）：Mock API Platform 原生 JSON 格式。
 *
 * 后端约定见 backend/app/routers/port.py：
 * - export 返回 schema_version=1 的整项目快照
 * - import 接 {data, conflict_strategy='rename'}，返回汇总数字
 */
import api from './client'

export interface PortExport {
  schema_version: number
  project: Record<string, unknown>
  directories: string[]
  apis: unknown[]
}

export interface PortImportSummary {
  directories_created: number
  apis_created: number
  apis_renamed: number
  examples_created: number
}

export function exportProject(projectId: number) {
  return api.post<PortExport>(`/api/v1/projects/${projectId}/export`)
}

export function importProject(
  projectId: number,
  data: PortExport,
  conflictStrategy: 'rename' = 'rename',
) {
  return api.post<PortImportSummary>(
    `/api/v1/projects/${projectId}/import`,
    { data, conflict_strategy: conflictStrategy },
  )
}
