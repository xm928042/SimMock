// frontend/src/api/systemSettings.ts
import api from './client'

export interface SystemSettingItem {
  key: string
  /** backend = 枚举型存储后端（db/local/s3），渲染为下拉而非文本框 */
  type: 'bool' | 'int' | 'str' | 'backend'
  /** 中文文案（后端 SETTING_DEFS 的源值，AI 知识库/日志也读它） */
  label: string
  description: string
  group: string
  /** 英文文案；后端未提供时等于中文（见 get_effective_settings 的 or 兜底） */
  label_en?: string
  description_en?: string
  group_en?: string
  placeholder_en?: string
  min?: number | null
  max?: number | null
  placeholder?: string
  /** 库里存的值（未配置过则为默认值） */
  value: string
  /** 当前实际生效值（bool/int/str 按 type 而定） */
  effective: boolean | number | string
  /** 生效来源：db=本页配置 | env=环境变量强制 | default=默认 */
  source: 'db' | 'env' | 'default'
}

export function fetchSystemSettings() {
  return api.get<{ settings: SystemSettingItem[] }>('/api/v1/system-settings')
}

export function updateSystemSetting(key: string, value: string | boolean | number) {
  return api.put<SystemSettingItem>(`/api/v1/system-settings/${key}`, { value })
}

/** S3 凭据状态：只回「是否已配置」，密文永不出接口。 */
export interface StorageCredentialsState {
  has_credentials: boolean
}

export function fetchStorageCredentials() {
  return api.get<StorageCredentialsState>('/api/v1/admin/storage-credentials')
}

/** 写入/清空 S3 凭据。两项必须同时非空或同时为空（空 = 清除）。 */
export function updateStorageCredentials(access_key: string, secret_key: string) {
  return api.put<StorageCredentialsState>('/api/v1/admin/storage-credentials', {
    access_key,
    secret_key,
  })
}
