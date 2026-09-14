<!--
  项目设置 · AI 与数据 Tab（三级设置体系 Phase 4）：
  - AI 队列：从系统预设实例化（引用非复制，Key 落库加密）/ 排序（priority）/ 开关（is_enabled）
  - 数据源：从数据银行平移（URL 不变，仅挂载位置换）
  - 生效优先级：调用覆盖 > 项目队列 > 系统默认 > 环境变量
-->
<template>
  <div class="ai-data-tab" :class="{ 'hide-nav': hideNav }">
    <el-tabs v-model="innerTab">
      <el-tab-pane label="AI 队列" name="ai">
        <div class="member-toolbar">
          <el-button v-if="!readonly" type="primary" size="small" @click="openAiDialog()">
            <el-icon><plus /></el-icon>新建 AI 配置
          </el-button>
          <span class="form-tip">调用覆盖 &gt; 项目队列（坏 Key 自动顺延）&gt; 系统默认 &gt; 环境变量；Key 加密存储、永不回显。</span>
        </div>
        <el-table :data="aiConfigs" stripe empty-text="暂无配置" style="max-width: 1100px">
        <el-table-column prop="name" label="名称" min-width="130">
          <template #default="{ row }">
            <span>{{ row.name }}</span>
            <el-tag v-if="row.provider_id" size="small" type="warning" style="margin-left: 6px">系统</el-tag>
            <el-tag v-if="row.id === defaultAiBindingId" size="small" type="success" style="margin-left: 6px">默认</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="model" label="模型" min-width="120" show-overflow-tooltip />
        <el-table-column label="API 地址" min-width="170" show-overflow-tooltip>
          <template #default="{ row }">{{ row.base_url }}</template>
        </el-table-column>
        <el-table-column label="协议" width="110">
          <template #default="{ row }">
            <span>{{ protoLabel(row.api_format) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="优先级" width="90">
          <template #default="{ row }">{{ row.priority ?? 0 }}</template>
        </el-table-column>
        <el-table-column label="状态" width="90">
          <template #default="{ row }">
            <el-tag v-if="row.is_enabled" size="small" type="success">启用</el-tag>
            <el-tag v-else size="small" type="info">禁用</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="思考" width="90">
          <template #default="{ row }">
            <el-switch
              v-if="row.thinking_meta?.supported"
              size="small"
              :model-value="(row.thinking_meta?.preferred || 'on') !== 'off'"
              active-text="思考"
              inline-prompt
              @change="(v: boolean) => onToggleThinking(row, !v)"
            />
            <span v-else-if="row.thinking_meta && !row.thinking_meta.supported" class="ai-no-think">不支持</span>
            <span v-else class="ai-no-think">自动探测</span>
          </template>
        </el-table-column>
        <el-table-column label="跟随" width="90">
          <template #default="{ row }">
            <el-tooltip v-if="row.provider_id" content="跟随预设更新：地址/模型/协议等实时取预设值，Key 仍用本行" placement="top" :show-after="300">
              <el-switch
                size="small"
                :model-value="!!row.follow_preset"
                :disabled="readonly"
                @change="(v: boolean) => onToggleFollow(row, v)"
              />
            </el-tooltip>
            <span v-else class="ai-no-think">—</span>
          </template>
        </el-table-column>
          <el-table-column label="操作" width="260" align="right">
            <template #default="{ row }">
              <el-button link type="primary" size="small" :loading="testingAiId === row.id" @click="onTestAi(row)">测试连通</el-button>
              <el-button v-if="!readonly" link type="primary" size="small" @click="openAiDialog(row)">编辑</el-button>
              <el-button v-if="!readonly" link type="primary" size="small" @click="onCloneAi(row)">复制</el-button>
              <el-button
                v-if="!readonly && row.id !== defaultAiBindingId"
                link type="success" size="small" @click="onSetDefaultAi(row)"
              >设为默认</el-button>
              <el-button v-if="!readonly" link type="danger" size="small" @click="onDeleteAi(row)">删除</el-button>
            </template>
          </el-table-column>
        </el-table>
      </el-tab-pane>

      <el-tab-pane label="数据源" name="datasources">
        <div class="member-toolbar">
          <el-button v-if="!readonly" type="primary" size="small" @click="openDsDialog()">
            <el-icon><plus /></el-icon>新建数据源
          </el-button>
          <span class="form-tip">数据库连接配置；密码加密存储、永不回显。</span>
        </div>
        <el-table :data="datasources" stripe empty-text="暂无数据源" style="max-width: 1100px">
        <el-table-column prop="name" label="名称" min-width="130">
          <template #default="{ row }">
            <span>{{ row.name }}</span>
            <el-tag v-if="row.preset_id" size="small" type="warning" style="margin-left: 6px">系统</el-tag>
            <el-tag v-if="row.id === defaultDatasourceId" size="small" type="success" style="margin-left: 6px">默认</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="地址" min-width="160">
          <template #default="{ row }">{{ row.host }}:{{ row.port }}</template>
        </el-table-column>
        <el-table-column prop="database_name" label="数据库" min-width="110" />
        <el-table-column prop="username" label="用户" min-width="90" />
        <el-table-column prop="description" label="备注" min-width="120" show-overflow-tooltip />
        <el-table-column label="跟随" width="90">
          <template #default="{ row }">
            <el-tooltip v-if="row.preset_id" content="跟随预设更新：连接参数实时取预设值，密码仍用本行" placement="top" :show-after="300">
              <el-switch
                size="small"
                :model-value="!!row.follow_preset"
                :disabled="readonly"
                @change="(v: boolean) => onToggleDsFollow(row, v)"
              />
            </el-tooltip>
            <span v-else class="ai-no-think">—</span>
          </template>
        </el-table-column>
        <el-table-column label="启用" width="90">
          <template #default="{ row }">
            <el-switch
              size="small"
              :model-value="row.is_enabled ?? true"
              :disabled="readonly"
              @change="(v: boolean) => onToggleDsEnabled(row, v)"
            />
          </template>
        </el-table-column>
          <el-table-column label="操作" width="260" align="right">
            <template #default="{ row }">
              <el-button link type="primary" size="small" :loading="testingId === row.id" @click="onTestDs(row)">测试连接</el-button>
              <el-button v-if="!readonly" link type="primary" size="small" @click="openDsDialog(row)">编辑</el-button>
              <el-button v-if="!readonly" link type="primary" size="small" @click="onCloneDs(row)">复制</el-button>
              <el-button
                v-if="!readonly && row.id !== defaultDatasourceId"
                link type="success" size="small" @click="onSetDefaultDs(row)"
              >设为默认</el-button>
              <el-button v-if="!readonly" link type="danger" size="small" @click="onDeleteDs(row)">删除</el-button>
            </template>
          </el-table-column>
        </el-table>
      </el-tab-pane>
    </el-tabs>

    <!-- AI 队列编辑对话框（Key 写一次：仅新建/复制时填写，编辑态无 Key 框） -->
    <el-dialog v-model="aiDialogVisible" :title="aiForm.id ? '编辑 AI 配置' : aiForm.isClone ? '复制 AI 配置' : '新建 AI 配置'" width="560px" append-to-body :close-on-click-modal="false">
      <el-form :model="aiForm" label-width="90px" size="small">
        <el-form-item label="名称" required>
          <el-input v-model="aiForm.name" maxlength="100" placeholder="如：DeepSeek 主力 / 通义千问" />
        </el-form-item>
        <el-form-item v-if="!aiForm.id" label="供应商预设">
          <el-select v-model="aiForm.provider_id" placeholder="选择预设自动填地址/模型（可选）" clearable style="width: 100%" @change="onPickProvider">
            <el-option v-for="p in providers" :key="p.id" :value="p.id" :label="`${p.name}（${p.model}）`" />
          </el-select>
          <span class="db-hint">预设由管理员在「系统设置 → AI 供应商预设」维护；不选则独立填写</span>
        </el-form-item>
        <el-form-item label="API 地址" required>
          <el-input v-model="aiForm.base_url" placeholder="https://api.example.com/v1（与供应商文档中的 API Base URL 一致）" />
        </el-form-item>
        <el-form-item v-if="!aiForm.id || aiForm.isClone" label="API Key" required>
          <el-input v-model="aiForm.api_key" type="password" show-password
            placeholder="必填；落库加密、永不回显" />
          <span v-if="aiForm.isClone" class="db-hint">复制不带旧 Key，必须重新填写</span>
        </el-form-item>
        <el-form-item label="模型" required>
          <el-input v-model="aiForm.model" placeholder="供应商文档中的模型名" />
        </el-form-item>
        <el-form-item label="协议类型" required>
          <el-select v-model="aiForm.api_format" style="width: 100%">
            <el-option label="OpenAI 对话（/chat/completions，默认）" value="openai_chat" />
            <el-option label="Anthropic 原生（/messages，Claude 直连）" value="anthropic" />
            <el-option label="OpenAI Responses（/responses）" value="openai_responses" />
          </el-select>
          <span class="db-hint">协议决定请求路径与鉴权头：选错会连通失败（如填 …/anthropic 地址必须选 Anthropic）</span>
        </el-form-item>
        <el-form-item v-if="aiForm.api_format === 'openai_chat' || !aiForm.api_format" label="连通测试">
          <el-select v-model="aiForm.probe_mode" style="width: 100%">
            <el-option label="自动（先免费 /models，不行再对话探测）" value="auto" />
            <el-option label="仅模型列表（只 GET /models，不消耗 token）" value="models" />
            <el-option label="仅对话探测（跳过 /models，消耗约 1 token）" value="chat" />
          </el-select>
          <span class="db-hint">只测上方填写的地址本身，不会额外拼接其它版本地址</span>
        </el-form-item>
        <el-form-item label="出口代理">
          <el-input v-model="aiForm.proxy_url" placeholder="http://127.0.0.1:7890（选填，需翻墙或走网关时填写）" />
          <span class="db-hint">留空则用系统设置的全局默认代理（管理员配置）</span>
        </el-form-item>
        <el-form-item label="超时(秒)">
          <el-input-number v-model="aiForm.timeout_s" :min="5" :max="300" :step="5" />
        </el-form-item>
        <el-form-item label="优先级">
          <el-input-number v-model="aiForm.priority" :min="0" :max="999" />
          <span class="db-hint" style="margin-left:8px">越小越优先；故障时自动顺延下一个启用的配置</span>
        </el-form-item>
        <el-form-item label="启用">
          <el-switch v-model="aiForm.is_enabled" />
        </el-form-item>
        <el-form-item label="备注">
          <el-input v-model="aiForm.remark" type="textarea" :rows="2" maxlength="500" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button size="small" @click="aiDialogVisible = false">取消</el-button>
        <el-button size="small" type="primary" :loading="saving" @click="onSaveAi">保存</el-button>
      </template>
    </el-dialog>

    <!-- 数据源编辑对话框（密码写一次：仅新建/复制时填写，编辑态无密码框） -->
    <el-dialog v-model="dsDialogVisible" :title="dsForm.id ? '编辑数据源' : dsForm.isClone ? '复制数据源' : '新建数据源'" width="520px" append-to-body :close-on-click-modal="false">
      <el-form :model="dsForm" label-width="90px" size="small">
        <el-form-item label="名称" required>
          <el-input v-model="dsForm.name" maxlength="100" />
        </el-form-item>
        <el-form-item v-if="!dsForm.id" label="数据源预设">
          <el-select v-model="dsPresetId" placeholder="选择预设自动填连接信息（可选）" clearable style="width: 100%" @change="onPickDsPreset">
            <el-option v-for="p in dsPresets" :key="p.id" :value="p.id" :label="`${p.name}（${p.db_type}）`" />
          </el-select>
          <span class="db-hint">预设由管理员在「系统设置 → 数据源预设」维护；密码仍需填写</span>
        </el-form-item>
        <el-form-item label="类型">
          <el-select v-model="dsForm.db_type" @change="onDsTypeChange">
            <el-option label="MySQL" value="mysql" />
            <el-option label="PostgreSQL" value="postgres" />
            <el-option label="SQLite（本地文件）" value="sqlite" />
            <el-option label="Redis（只读命令）" value="redis" />
          </el-select>
        </el-form-item>
        <el-form-item label="主机" required>
          <el-input v-model="dsForm.host" placeholder="127.0.0.1" />
        </el-form-item>
        <el-form-item v-if="dsForm.db_type !== 'sqlite'" label="端口" required>
          <el-input-number v-model="dsForm.port" :min="1" :max="65535" />
        </el-form-item>
        <el-form-item :label="dsForm.db_type === 'redis' ? '库编号' : '数据库'" required>
          <el-input v-model="dsForm.database_name"
            :placeholder="dsForm.db_type === 'redis' ? '0（db index）' : dsForm.db_type === 'sqlite' ? '/data/app.db 或 :memory:' : ''" />
        </el-form-item>
        <el-form-item v-if="dsForm.db_type !== 'sqlite'" label="用户名" :required="dsForm.db_type !== 'redis'">
          <el-input v-model="dsForm.username" :placeholder="dsForm.db_type === 'redis' ? '无密码可留空' : ''" />
        </el-form-item>
        <el-form-item v-if="(!dsForm.id || dsForm.isClone) && dsForm.db_type !== 'sqlite'" label="密码" :required="!dsForm.id && dsForm.db_type !== 'redis'">
          <el-input v-model="dsForm.password" type="password" show-password
            :placeholder="dsForm.db_type === 'redis' ? '无密码留空' : '必填；落库加密、永不回显'" />
          <span v-if="dsForm.isClone" class="db-hint">复制不带旧密码，必须重新填写</span>
        </el-form-item>
        <el-form-item label="备注">
          <el-input v-model="dsForm.description" type="textarea" :rows="2" maxlength="500" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button size="small" @click="dsDialogVisible = false">取消</el-button>
        <el-button size="small" type="primary" :loading="saving" @click="onSaveDs">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { encryptField, withFreshPubkey } from '@/api/crypto'
import { confirmAction } from '@/utils/confirm'
import { Plus } from '@element-plus/icons-vue'
import {
  createDataSource,
  deleteDataSource,
  listDataSources,
  testDataSource,
  updateDataSource,
  type AIConfig as AIConfigItem,
  type DataSource,
  type DataSourcePayload,
} from '@/api/bank'
import {
  createAIBinding,
  deleteAIBinding,
  listAIBindings,
  listGrantedAIProviders,
  listGrantedDSPresets,
  testAIBinding,
  updateAIBinding,
  type AIBindingPayload,
  type AIProvider,
  type DSPreset,
} from '@/api/aiProviders'
import { getProject, updateProject } from '@/api/projects'

const props = defineProps<{
  projectId: number
  /** 只读（公开项目访客）：隐藏新建/编辑/删除，测试连接照常用 */
  readonly?: boolean
  /** 初始内页签：父级把 AI 队列 / 数据源拆成顶层菜单时用 */
  initialTab?: 'ai' | 'datasources'
  /** 隐藏内部二级导航（父级已拆成顶层菜单时） */
  hideNav?: boolean
}>()

const emit = defineEmits<{
  /** 任何资产变更后通知父级 */
  (e: 'changed'): void
}>()

const innerTab = ref<'ai' | 'datasources'>(props.initialTab ?? 'ai')
const aiConfigs = ref<AIConfigItem[]>([])
const datasources = ref<DataSource[]>([])
const providers = ref<AIProvider[]>([])
const saving = ref(false)
const testingId = ref<number | null>(null)
const testingAiId = ref<number | null>(null)

function protoLabel(fmt?: string) {
  if (fmt === 'anthropic') return 'Anthropic'
  if (fmt === 'openai_responses') return 'Responses'
  return 'OpenAI 对话'
}

const dsPresets = ref<DSPreset[]>([])
/** 项目默认源（设为默认按钮状态用） */
const defaultAiBindingId = ref<number | null>(null)
const defaultDatasourceId = ref<number | null>(null)

async function reload() {
  // Q1 显式授权：预设下拉只显示被授预设（全量列表兜底失败时为空）
  const [ais, ds, provs, dsps, proj] = await Promise.all([
    listAIBindings(props.projectId),
    listDataSources(props.projectId),
    listGrantedAIProviders(props.projectId).catch(() => ({ data: [] as AIProvider[] })),
    listGrantedDSPresets(props.projectId).catch(() => ({ data: [] as DSPreset[] })),
    getProject(props.projectId).catch(() => null),
  ])
  aiConfigs.value = ais.data
  datasources.value = ds.data
  providers.value = (provs as { data: AIProvider[] }).data ?? []
  dsPresets.value = (dsps as { data: DSPreset[] }).data ?? []
  defaultAiBindingId.value = proj?.data?.default_ai_binding_id ?? null
  defaultDatasourceId.value = proj?.data?.default_datasource_id ?? null
}

// ---- AI 队列 ----
const aiDialogVisible = ref(false)
const aiForm = ref<Partial<AIBindingPayload> & {
  id?: number; isClone?: boolean; api_format?: string; probe_mode?: string; timeout_s?: number; remark?: string | null
}>({})

function openAiDialog(row?: AIConfigItem) {
  aiForm.value = row
    ? {
        id: row.id,
        name: row.name,
        base_url: row.base_url,
        model: row.model,
        timeout_s: row.timeout_s,
        api_format: (row as unknown as { api_format: string }).api_format || 'openai_chat',
        probe_mode: (row as unknown as { probe_mode: string }).probe_mode || 'auto',
        proxy_url: row.proxy_url || '',
        priority: (row as unknown as { priority: number }).priority ?? 0,
        is_enabled: (row as unknown as { is_enabled: boolean }).is_enabled ?? true,
        remark: row.remark,
      }
    : { timeout_s: 60, api_format: 'openai_chat', probe_mode: 'auto', proxy_url: '', api_key: '', priority: 0, is_enabled: true, provider_id: null }
  aiDialogVisible.value = true
}

/** 复制为模板：克隆非秘密字段，Key 必填重填（旧 Key 永不复制），脱离跟随 */
function onCloneAi(row: AIConfigItem) {
  aiForm.value = {
    isClone: true,
    name: `${row.name}（副本）`,
    base_url: row.base_url,
    api_key: '',
    model: row.model,
    timeout_s: row.timeout_s,
    api_format: (row as unknown as { api_format: string }).api_format || 'openai_chat',
    probe_mode: (row as unknown as { probe_mode: string }).probe_mode || 'auto',
    proxy_url: row.proxy_url || '',
    priority: 0,
    is_enabled: true,
    provider_id: null,
    remark: row.remark,
  }
  aiDialogVisible.value = true
}

/** 跟随开关：切 False 脱离跟随转快照 */
async function onToggleFollow(row: AIConfigItem, v: boolean) {
  if (props.readonly) return
  await updateAIBinding(props.projectId, row.id, { follow_preset: v } as Partial<AIBindingPayload>)
  ElMessage.success(v ? '已开启跟随预设更新' : '已转为独立快照')
  await reload()
  emit('changed')
}

/** 设为默认 AI 源（仅 owner 有效，后端 require_owner 校验） */
async function onSetDefaultAi(row: AIConfigItem) {
  if (props.readonly) return
  await updateProject(props.projectId, { default_ai_binding_id: row.id })
  ElMessage.success(`已设「${row.name}」为默认 AI 源`)
  await reload()
  emit('changed')
}

function onPickProvider() {
  const p = providers.value.find((x) => x.id === aiForm.value.provider_id)
  if (!p) return
  if (!aiForm.value.base_url) aiForm.value.base_url = p.base_url
  if (!aiForm.value.model) aiForm.value.model = p.model
  if (!aiForm.value.timeout_s || aiForm.value.timeout_s === 60) aiForm.value.timeout_s = p.default_timeout_s
  if (!aiForm.value.proxy_url) aiForm.value.proxy_url = p.default_proxy_url || ''
  if (!aiForm.value.api_format || aiForm.value.api_format === 'openai_chat') aiForm.value.api_format = p.api_format
}

async function onToggleThinking(row: AIConfigItem, disable: boolean) {
  const meta = { ...(row.thinking_meta || {}), preferred: disable ? 'off' : 'on' }
  await updateAIBinding(props.projectId, row.id, { thinking_meta: meta } as Partial<AIBindingPayload>)
  row.thinking_meta = meta
  ElMessage.success(disable ? '已关闭思考模式（提速）' : '已开启思考模式')
}

async function onSaveAi() {
  if (props.readonly) return
  saving.value = true
  try {
    const f = aiForm.value
    const payload: Record<string, unknown> = {
      name: f.name,
      base_url: (f.base_url || '').trim(),
      model: f.model,
      proxy_url: (f.proxy_url || '').trim() || null,
      timeout_s: f.timeout_s,
      remark: f.remark,
      priority: f.priority ?? 0,
      is_enabled: f.is_enabled ?? true,
      api_format: f.api_format || 'openai_chat',
      probe_mode: f.probe_mode || 'auto',
    }
    if (!f.id && f.provider_id) payload.provider_id = f.provider_id
    // 复制模式：显式快照（provider 置空已在 onCloneAi 处理，此处兜底）
    if (f.isClone) payload.follow_preset = false
    await withFreshPubkey(async () => {
      const aiEnc = await encryptField(f.api_key)
      if (aiEnc) {
        payload.api_key_cipher = aiEnc.cipher
        payload.key_id = aiEnc.key_id
      } else if (!f.id && f.api_key) {
        payload.api_key = f.api_key
      }
      if (f.id && !f.isClone) {
        await updateAIBinding(props.projectId, f.id, payload)
      } else {
        await createAIBinding(props.projectId, payload as unknown as AIBindingPayload)
      }
    })
    ElMessage.success('AI 配置已保存')
    aiDialogVisible.value = false
    await reload()
    emit('changed')
  } finally {
    saving.value = false
  }
}

async function onTestAi(row: AIConfigItem) {
  testingAiId.value = row.id
  try {
    const { data } = await testAIBinding(props.projectId, row.id)
    if (data.ok) {
      const models = data.models.length ? `，可用模型（前 ${data.models.length} 个）：${data.models.join('、')}` : ''
      ElMessage.success(`连通成功（${data.url}）${models}`)
    } else {
      const esc = (s: string) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      const item = row as unknown as { api_format: string; probe_mode: string }
      const protoText = protoLabel(item.api_format)
      const modeText = item.probe_mode === 'models' ? '仅模型列表' : item.probe_mode === 'chat' ? '仅对话探测' : '自动'
      const tried = (data.tried || []).filter(Boolean)
      const html = [
        `<div>${esc(data.detail || '连通失败').replace(/\n/g, '<br>')}</div>`,
        `<div style="margin-top:8px" class="db-hint">协议：${protoText}；探测方式：${modeText}（可在编辑配置里切换）</div>`,
        data.url ? `<div style="margin-top:8px">测试地址：<code>${esc(data.url)}</code></div>` : '',
        tried.length
          ? `<div style="margin-top:8px">已尝试：<br>${tried.map((t) => `• <code>${esc(t)}</code>`).join('<br>')}</div>`
          : '',
      ].join('')
      ElMessageBox.alert(html, `「${row.name}」连通失败`, {
        type: 'error',
        dangerouslyUseHTMLString: true,
        customStyle: { width: '560px', maxWidth: '90vw' },
      })
    }
  } finally {
    testingAiId.value = null
  }
}

async function onDeleteAi(row: AIConfigItem) {
  if (props.readonly) return
  if (!(await confirmAction(`删除 AI 配置「${row.name}」？队列将顺延到下一个启用的配置。`, '删除确认'))) return
  await deleteAIBinding(props.projectId, row.id)
  ElMessage.success('已删除')
  await reload()
  emit('changed')
}

// ---- 数据源（从数据银行平移，URL 不变） ----
const dsDialogVisible = ref(false)
const dsForm = ref<Partial<DataSourcePayload> & { id?: number; isClone?: boolean; password?: string }>({})

const dsPresetId = ref<number | null>(null)

function onPickDsPreset() {
  const p = dsPresets.value.find((x) => x.id === dsPresetId.value)
  if (!p) return
  dsForm.value.db_type = p.db_type as DataSource['db_type']
  dsForm.value.host = p.host
  if (p.port) dsForm.value.port = p.port
  if (p.database_name) dsForm.value.database_name = p.database_name
  if (p.username) dsForm.value.username = p.username
  // Q2：从预设实例化默认跟随
  dsForm.value.preset_id = p.id
  dsForm.value.follow_preset = true
  onDsTypeChange()
}

function openDsDialog(row?: DataSource) {
  dsPresetId.value = null
  dsForm.value = row
    ? { id: row.id, name: row.name, db_type: row.db_type, host: row.host, port: row.port,
        database_name: row.database_name, username: row.username, description: row.description }
    : { db_type: 'mysql', port: 3306, password: '' }
  dsDialogVisible.value = true
}

/** 复制为模板：克隆连接参数，密码必填重填（旧密码永不复制），脱离跟随 */
function onCloneDs(row: DataSource) {
  dsPresetId.value = null
  dsForm.value = {
    isClone: true,
    name: `${row.name}（副本）`,
    db_type: row.db_type, host: row.host, port: row.port,
    database_name: row.database_name, username: row.username,
    password: '', description: row.description,
    preset_id: null, follow_preset: false,
  }
  dsDialogVisible.value = true
}

/** 跟随/启用开关 */
async function onToggleDsFollow(row: DataSource, v: boolean) {
  if (props.readonly) return
  await updateDataSource(props.projectId, row.id, { follow_preset: v })
  ElMessage.success(v ? '已开启跟随预设更新' : '已转为独立快照')
  await reload()
  emit('changed')
}
async function onToggleDsEnabled(row: DataSource, v: boolean) {
  if (props.readonly) return
  await updateDataSource(props.projectId, row.id, { is_enabled: v })
  ElMessage.success(v ? '数据源已启用' : '数据源已禁用（助手切换器将跳过）')
  await reload()
  emit('changed')
}

/** 设为默认数据源 */
async function onSetDefaultDs(row: DataSource) {
  if (props.readonly) return
  await updateProject(props.projectId, { default_datasource_id: row.id })
  ElMessage.success(`已设「${row.name}」为默认数据源`)
  await reload()
  emit('changed')
}

const DS_DEFAULT_PORTS: Record<string, number | null> = { mysql: 3306, postgres: 5432, redis: 6379, sqlite: null }
function onDsTypeChange() {
  const t = dsForm.value.db_type || 'mysql'
  dsForm.value.port = DS_DEFAULT_PORTS[t] ?? undefined as unknown as number
  if (t === 'sqlite') {
    dsForm.value.host = dsForm.value.host || 'localhost'
    dsForm.value.username = dsForm.value.username || '-'
    dsForm.value.password = '-'
  } else if (t === 'redis' && !dsForm.value.id) {
    dsForm.value.username = dsForm.value.username || ''
  }
}

async function onSaveDs() {
  if (props.readonly) return
  saving.value = true
  try {
    const f = dsForm.value
    // 写一次：编辑态（非复制）不再提交密码字段（后端 forbid 兜底 422）
    const isNew = !f.id || f.isClone
    const { password: _pw, id: _id, isClone: _clone, ...rest } = f as Record<string, unknown>
    const basePayload = { ...rest } as Record<string, unknown>
    // 复制模式：脱离跟随（preset 置空已在 onCloneDs 处理）
    if (f.isClone) {
      basePayload.preset_id = null
      basePayload.follow_preset = false
    }
    await withFreshPubkey(async () => {
      const pwEnc = await encryptField(f.password)
      if (!isNew) {
        await updateDataSource(props.projectId, f.id!, basePayload)
      } else if (pwEnc) {
        const payload = { ...basePayload } as Record<string, unknown>
        payload.password_cipher = pwEnc.cipher
        payload.key_id = pwEnc.key_id
        await createDataSource(props.projectId, payload as Required<DataSourcePayload>)
      } else {
        await createDataSource(props.projectId, f as Required<DataSourcePayload>)
      }
    })
    ElMessage.success('数据源已保存')
    dsDialogVisible.value = false
    await reload()
    emit('changed')
  } finally {
    saving.value = false
  }
}

async function onDeleteDs(row: DataSource) {
  if (props.readonly) return
  if (!(await confirmAction(`删除数据源「${row.name}」？引用它的操作将缺少数据源（执行时会失败），可重新编辑绑定。`, '删除确认'))) return
  await deleteDataSource(props.projectId, row.id)
  ElMessage.success('已删除')
  await reload()
  emit('changed')
}

async function onTestDs(row: DataSource) {
  testingId.value = row.id
  try {
    const { data } = await testDataSource(props.projectId, row.id)
    if (data.ok) ElMessage.success('连接成功')
    else ElMessage.error(`连接失败：${JSON.stringify(data.detail)}`)
  } finally {
    testingId.value = null
  }
}

onMounted(reload)
defineExpose({ reload })
</script>

<style scoped>
.ai-data-tab {
  max-width: 1100px;
}
.member-toolbar {
  margin-bottom: 16px;
  display: flex;
  align-items: center;
  gap: 8px;
}
/* 父级已拆成顶层菜单时：隐藏内部二级导航，去掉多余间距 */
.hide-nav :deep(.el-tabs__header) {
  display: none;
}
.ai-no-think {
  color: var(--el-text-color-placeholder);
  font-size: 12px;
}
/* 工具条提示：对齐系统次级文本（form-tip 只在父页 scoped，子组件需自带一份） */
.form-tip {
  font-size: 12px;
  color: var(--mp-color-text-secondary);
  line-height: 1.5;
}
/* 表单内辅助说明：同系统次级文本 */
.db-hint {
  font-size: 12px;
  color: var(--mp-color-text-secondary);
  line-height: 1.5;
}
</style>
