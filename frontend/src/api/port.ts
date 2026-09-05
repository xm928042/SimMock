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
  apis_skipped: number
  apis_overwritten: number
  examples_created: number
  warnings: string[]
}

/** 导入冲突策略：改名 / 跳过 / 覆盖 */
export type PortConflictStrategy = 'rename' | 'skip' | 'overwrite'

export interface PortPreviewConflict {
  method: string
  path: string
  existing_api_id: number
  existing_name?: string | null
  incoming_name?: string | null
  incoming_examples: number
  existing_examples: number
}

export interface PortPreviewNew {
  method: string
  path: string
  name?: string | null
  incoming_examples: number
}

export interface PortImportPreview {
  new_apis: PortPreviewNew[]
  conflicts: PortPreviewConflict[]
}

export function exportProject(projectId: number) {
  return api.post<PortExport>(`/api/v1/projects/${projectId}/export`)
}

export function previewImport(projectId: number, data: PortExport) {
  return api.post<PortImportPreview>(
    `/api/v1/projects/${projectId}/import-preview`,
    { data },
  )
}

export function importProject(
  projectId: number,
  data: PortExport,
  conflictStrategy: PortConflictStrategy = 'rename',
) {
  return api.post<PortImportSummary>(
    `/api/v1/projects/${projectId}/import`,
    { data, conflict_strategy: conflictStrategy },
  )
}

/** REQ-043：OpenAPI 3 导入（后端转原生后走同一内核）。 */
export function importOpenApi(
  projectId: number,
  spec: Record<string, unknown>,
  conflictStrategy: PortConflictStrategy = 'rename',
) {
  return api.post<PortImportSummary>(
    `/api/v1/projects/${projectId}/import-openapi`,
    { spec, conflict_strategy: conflictStrategy },
  )
}
