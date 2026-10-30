// frontend/src/api/systemSettings.ts
import api from './client'

export interface SystemSettingItem {
  key: string
  type: 'bool' | 'int' | 'str'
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
