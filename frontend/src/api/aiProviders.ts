// AI 配置 API
import api from "./client";
import type { AIProbeMode, AIProtocol } from "./bank";

export type { AIProbeMode, AIProtocol };

export interface AIProvider {
  id: number;
  name: string;
  api_format: AIProtocol;
  base_url: string;
  model: string;
  default_timeout_s: number;
  /** token 预算；null = 不限制 */
  default_max_tokens?: number | null;
  /** 模型上下文窗口（tokens）；null = 默认 128,000 */
  default_context_window?: number | null;
  default_proxy_url?: string | null;
  is_enabled: boolean;
  is_default: boolean;
  default_all: boolean;
  /* 该模型是否支持图片输入 */
  supports_vision?: boolean;
  user_grant_count: number;
  remark?: string | null;
  has_hosted_key?: boolean;
  input_price_per_1m?: number | null;
  output_price_per_1m?: number | null;
}

export interface AIProviderPayload {
  name: string;
  api_format?: AIProtocol;
  base_url: string;
  model: string;
  api_key?: string;
  default_timeout_s?: number;
  default_max_tokens?: number | null;
  default_context_window?: number | null;
  default_proxy_url?: string | null;
  is_enabled?: boolean;
  default_all?: boolean;
  supports_vision?: boolean;
  remark?: string | null;
  input_price_per_1m?: number | null;
  output_price_per_1m?: number | null;
}

export function listAIProviders() {
  return api.get<AIProvider[]>("/api/v1/ai-providers");
}

export function createAIProvider(payload: AIProviderPayload) {
  return api.post<AIProvider>("/api/v1/ai-providers", payload);
}

export function updateAIProvider(
  id: number,
  payload: Partial<AIProviderPayload>,
) {
  return api.put<AIProvider>(`/api/v1/ai-providers/${id}`, payload);
}

export function deleteAIProvider(id: number) {
  return api.delete<{
    deleted: boolean;
    revoked_users: number;
    was_default: boolean;
  }>(`/api/v1/ai-providers/${id}`);
}

export function setDefaultAIProvider(id: number) {
  return api.put<AIProvider>(`/api/v1/ai-providers/${id}/default`);
}

export function testAIProvider(id: number, api_key?: string, model?: string) {
  return api.post<{
    ok: boolean;
    detail: string;
    url: string;
    models: string[];
    tried: string[];
  }>(`/api/v1/ai-providers/${id}/test`, {
    ...(api_key ? { api_key } : {}),
    ...(model ? { model } : {}),
  });
}

export interface AIUserGrant {
  id: number;
  provider_id: number;
  user_id: number;
  username: string;
  display_name?: string | null;
  granted_by?: number | null;
  granted_by_name?: string | null;
  granted_at?: string | null;
}

export interface AIGrantCandidate {
  user_id: number;
  username: string;
  display_name?: string | null;
  granted: boolean;
  grant_id?: number | null;
  granted_at?: string | null;
  granted_by?: number | null;
  granted_by_name?: string | null;
  project_names: string[];
}

export interface AIGrantCandidatePage {
  items: AIGrantCandidate[];
  total: number;
  page: number;
  page_size: number;
}

export function listAIGrantCandidates(
  providerId: number,
  params: {
    q?: string;
    project_id?: number | null;
    granted?: boolean | null;
    page?: number;
    page_size?: number;
  },
) {
  return api.get<AIGrantCandidatePage>(
    `/api/v1/ai-providers/${providerId}/grant-candidates`,
    {
      params: {
        ...(params.q ? { q: params.q } : {}),
        ...(params.project_id ? { project_id: params.project_id } : {}),
        ...(params.granted == null ? {} : { granted: params.granted }),
        page: params.page ?? 1,
        page_size: params.page_size ?? 20,
      },
    },
  );
}

export function grantAIUsers(providerId: number, userIds: number[]) {
  return api.post<AIUserGrant[]>(
    `/api/v1/ai-providers/${providerId}/user-grants`,
    {
      user_ids: userIds,
    },
  );
}

export function revokeAIUsers(providerId: number, userIds: number[]) {
  return api.delete<{ revoked: number }>(
    `/api/v1/ai-providers/${providerId}/user-grants`,
    {
      data: { user_ids: userIds },
    },
  );
}

// ---- 个人配置（本人可见；Key 永不回显） ----
export interface PersonalAIConfig {
  id: number;
  name: string;
  base_url: string;
  model: string;
  timeout_s: number;
  max_tokens?: number | null;
  context_window?: number | null;
  api_format: AIProtocol;
  probe_mode: AIProbeMode;
  proxy_url?: string | null;
  is_enabled: boolean;
  is_default: boolean;
  has_key: boolean;
  supports_vision?: boolean;
  remark?: string | null;
  input_price_per_1m?: number | null;
  output_price_per_1m?: number | null;
}

export interface PersonalAIConfigPayload {
  name: string;
  base_url: string;
  model: string;
  /** 新建必填；编辑不传=不改，空串=清除 */
  api_key?: string;
  timeout_s?: number;
  max_tokens?: number | null;
  context_window?: number | null;
  proxy_url?: string | null;
  api_format?: AIProtocol;
  probe_mode?: AIProbeMode;
  remark?: string | null;
  input_price_per_1m?: number | null;
  output_price_per_1m?: number | null;
  is_enabled?: boolean;
  supports_vision?: boolean;
}

export interface AvailableAIConfig {
  id: number;
  name: string;
  model: string;
  scope: "personal" | "system";
  is_effective_default: boolean;
}

export interface GrantedAIConfig {
  id: number;
  name: string;
  model: string;
  scope: "system";
  /** 管理员层面的开关（本列表只返回启用行，恒为 true） */
  is_enabled: boolean;
  /** 本人的启停偏好：false = 我在个人中心把它关了 */
  user_enabled: boolean;
  has_key: boolean;
  is_default: boolean;
}

export function listMyAIConfigs() {
  return api.get<PersonalAIConfig[]>("/api/v1/users/me/ai-configs");
}

export function listMyGrantedAIConfigs() {
  return api.get<GrantedAIConfig[]>("/api/v1/users/me/granted-ai-configs");
}

/** 本人启用/停用一条系统授权配置（只影响自己，管理员开关不变）。 */
export function setMyGrantedAIConfigEnabled(configId: number, enabled: boolean) {
  return api.put<{ user_enabled: boolean }>(
    `/api/v1/users/me/granted-ai-configs/${configId}`,
    { user_enabled: enabled },
  );
}

export function createMyAIConfig(payload: PersonalAIConfigPayload) {
  return api.post<PersonalAIConfig>("/api/v1/users/me/ai-configs", payload);
}

export function updateMyAIConfig(
  id: number,
  payload: Partial<PersonalAIConfigPayload>,
) {
  return api.put<PersonalAIConfig>(
    `/api/v1/users/me/ai-configs/${id}`,
    payload,
  );
}

export function deleteMyAIConfig(id: number) {
  return api.delete(`/api/v1/users/me/ai-configs/${id}`);
}

export function setMyAIConfig(configId: number) {
  return api.put(`/api/v1/users/me/ai-config`, { config_id: configId });
}

export function testMyAIConfig(id: number, apiKey?: string) {
  return api.post<{
    ok: boolean;
    detail: string;
    url: string;
    models: string[];
    tried: string[];
  }>(
    `/api/v1/users/me/ai-configs/${id}/test`,
    apiKey ? { api_key: apiKey } : {},
  );
}

export function listMyAvailableAIConfigs() {
  return api.get<AvailableAIConfig[]>("/api/v1/users/me/available-ai-configs");
}

// ---- 数据源预设（系统级模板 + 项目跟随授权；与 AI 两级化无关，保留原有语义） ----
export interface DSPreset {
  id: number;
  name: string;
  db_type: "mysql" | "postgres" | "sqlite" | "redis";
  host: string;
  port?: number | null;
  database_name: string;
  username: string;
  is_enabled: boolean;
  sort_order: number;
  remark?: string | null;
  /** 密码由系统预设托管：接口只回状态，永不回显明文/密文 */
  has_password: boolean;
  last_test_ok: boolean;
  last_test_at?: string | null;
}

export interface DSPresetPayload {
  name: string;
  db_type?: DSPreset["db_type"];
  host?: string;
  port?: number | null;
  database_name?: string;
  username?: string;
  is_enabled?: boolean;
  sort_order?: number;
  remark?: string | null;
  /** 明文只在保存时出现，前端加密成 password_cipher/key_id 后提交 */
  password?: string;
  password_cipher?: string;
  key_id?: string;
  /** true=清除已存密码；与 password 同时传后端 400 */
  clear_password?: boolean;
}

export interface DSPresetTestPayload {
  password?: string;
  password_cipher?: string;
  key_id?: string;
}

/** 撤销项目授权：会删除该项目里的系统数据源并解绑操作引用 */
export interface DSGrantRevokeResult {
  revoked: boolean;
  removed_rows: number;
  cleared_operations: number;
  cleared_project_default: boolean;
  removed_user_grants: number;
}

/** 删除预设：跨项目清理系统数据源、操作引用、默认指针与授权 */
export interface DSPresetDeleteResult {
  removed_rows: number;
  cleared_operations: number;
  cleared_project_defaults: number;
  removed_grants: number;
  removed_user_grants: number;
}

export interface DSGrant {
  id: number;
  preset_id: number;
  project_id: number;
  project_name?: string;
  is_enabled: boolean;
}

export function listDSPresets() {
  return api.get<DSPreset[]>("/api/v1/datasource-presets");
}
export function createDSPreset(payload: DSPresetPayload) {
  return api.post<DSPreset>("/api/v1/datasource-presets", payload);
}
export function updateDSPreset(id: number, payload: Partial<DSPresetPayload>) {
  return api.put<DSPreset>(`/api/v1/datasource-presets/${id}`, payload);
}
export function deleteDSPreset(id: number) {
  return api.delete<DSPresetDeleteResult>(`/api/v1/datasource-presets/${id}`);
}
export function listDSGrants(presetId: number) {
  return api.get<DSGrant[]>(`/api/v1/datasource-presets/${presetId}/grants`);
}
export function grantDSPreset(presetId: number, projectIds: number[]) {
  return api.post<DSGrant[]>(`/api/v1/datasource-presets/${presetId}/grants`, {
    project_ids: projectIds,
  });
}
export function revokeDSGrant(presetId: number, projectId: number) {
  return api.delete<DSGrantRevokeResult>(
    `/api/v1/datasource-presets/${presetId}/grants/${projectId}`,
  );
}
/** 联通测试：临时密码只用于本次探测，绝不写回预设 */
export function testDSPreset(id: number, payload: DSPresetTestPayload = {}) {
  return api.post<{ ok: boolean; detail: unknown }>(
    `/api/v1/datasource-presets/${id}/test`,
    payload,
  );
}
