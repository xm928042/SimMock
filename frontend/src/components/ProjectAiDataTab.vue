<!--
  项目设置 · AI 与数据 Tab（三级设置体系 Phase 4，AI 已拍平）：
  - 本项目配置：自建行全功能（新建/编辑/删除/测试/默认/优先级），Key 自行维护
  - 系统授权：被授系统配置自动列出，只读卡片 + 启用 + 设为默认（内容不可改、不可删、不可测）
  - 数据源：从数据银行平移（URL 不变，仅挂载位置换）
  - 生效优先级：手动指定 > 默认 > 本项目启用行（优先级排序）> 被授系统行 > 环境变量
-->
<template>
  <div class="ai-data-tab" :class="{ 'hide-nav': hideNav }">
    <el-tabs v-model="innerTab">
      <el-tab-pane :label="t('projects.ai.tab')" name="ai">
        <div class="member-toolbar">
          <el-button v-if="!readonly" type="primary" size="small" @click="openAiDialog()">
            <el-icon><plus /></el-icon>{{ t('projects.ai.newConfig') }}
          </el-button>
          <span class="form-tip">{{ t('projects.ai.intro') }}</span>
        </div>
        <div v-if="aiUsage && aiUsage.calls > 0" class="form-tip" style="margin-bottom: 10px">
          {{ t('projects.ai.usage', { days: aiUsage.days, calls: aiUsage.calls, tokens: aiUsage.total_tokens.toLocaleString(), cost: aiUsage.cost_usd.toFixed(4) }) }}
        </div>
        <div class="ai-section-title">{{ t('projects.ai.projectSection') }}</div>
        <div class="cfg-list">
          <div v-for="row in projectAiConfigs" :key="row.id" class="cfg-card">
            <div class="cfg-top">
              <span class="cfg-dot" :class="{ on: row.is_enabled ?? true }" aria-hidden="true"></span>
              <span class="cfg-name" :title="row.name">{{ row.name }}</span>
              <el-tag v-if="row.id === defaultAiBindingId" size="small" type="success">{{ t('common.state.default') }}</el-tag>
              <span class="cfg-spacer"></span>
              <label class="cfg-switch">
                <span>{{ t('common.state.enabled') }}</span>
                <el-switch
                  size="small"
                  :model-value="row.is_enabled ?? true"
                  :disabled="readonly"
                  @change="(v: boolean) => onToggleAiEnabled(row, v)"
                />
              </label>
              <span class="cfg-actions">
                <el-tooltip :content="t('projects.ai.test')" placement="top" :show-after="300">
                  <el-button link size="small" :icon="Connection" :loading="testingAiId === row.id" :aria-label="t('projects.ai.test')" @click="onTestAi(row)" />
                </el-tooltip>
                <el-tooltip v-if="!readonly" :content="t('common.action.edit')" placement="top" :show-after="300">
                  <el-button link type="primary" size="small" :icon="Edit" :aria-label="t('common.action.edit')" @click="openAiDialog(row)" />
                </el-tooltip>
                <el-tooltip v-if="!readonly" :content="t('projects.ai.clone')" placement="top" :show-after="300">
                  <el-button link type="primary" size="small" :icon="CopyDocument" :aria-label="t('common.action.copy')" @click="onCloneAi(row)" />
                </el-tooltip>
                <el-button
                  v-if="!readonly && row.id !== defaultAiBindingId"
                  link type="success" size="small" @click="onSetDefaultAi(row)"
                >{{ t('common.action.setDefault') }}</el-button>
                <el-tooltip v-if="!readonly" :content="t('common.action.delete')" placement="top" :show-after="300">
                  <el-button link type="danger" size="small" :icon="Delete" :aria-label="t('common.action.delete')" @click="onDeleteAi(row)" />
                </el-tooltip>
              </span>
            </div>
            <div
              class="cfg-meta"
              :title="t('projects.ai.configTitle', { model: row.model, url: row.base_url, protocol: protoLabel(row.api_format), priority: row.priority ?? 0 })"
            >
              <span class="cfg-meta-item cfg-meta-model">{{ row.model }}</span>
              <span class="cfg-meta-sep" aria-hidden="true">·</span>
              <span class="cfg-meta-item cfg-meta-url">{{ row.base_url }}</span>
              <span class="cfg-meta-sep" aria-hidden="true">·</span>
              <span class="cfg-meta-fixed">{{ protoLabel(row.api_format) }}</span>
              <span class="cfg-meta-sep" aria-hidden="true">·</span>
              <span class="cfg-meta-fixed">{{ t('projects.ai.priority', { n: row.priority ?? 0 }) }}</span>
              <span class="cfg-meta-sep" aria-hidden="true">·</span>
              <span class="cfg-think">
                <span>{{ t('projects.ai.thinking') }}</span>
                <el-switch
                  v-if="row.thinking_meta?.supported"
                  size="small"
                  :model-value="(row.thinking_meta?.preferred || 'on') !== 'off'"
                  :disabled="readonly"
                  @change="(v: boolean) => onToggleThinking(row, !v)"
                />
                <span v-else-if="row.thinking_meta && !row.thinking_meta.supported" class="ai-no-think">{{ t('projects.ai.thinkUnsupported') }}</span>
                <span v-else class="ai-no-think">{{ t('projects.ai.thinkAuto') }}</span>
              </span>
            </div>
          </div>
          <el-empty v-if="!projectAiConfigs.length" :description="t('projects.ai.emptyProject')" :image-size="72" />
        </div>
        <div class="ai-section-title">{{ t('projects.ai.systemSection') }}<span class="ai-section-sub">{{ t('projects.ai.systemSub') }}</span></div>
        <div class="cfg-list">
          <div v-for="row in systemAiConfigs" :key="row.id" class="cfg-card">
            <div class="cfg-top">
              <span class="cfg-dot" :class="{ on: row.is_enabled ?? true }" aria-hidden="true"></span>
              <span class="cfg-name" :title="row.name">{{ row.name }}</span>
              <el-tag size="small" type="warning">{{ t('projects.ai.systemTag') }}</el-tag>
              <el-tag v-if="row.id === defaultAiBindingId" size="small" type="success">{{ t('common.state.default') }}</el-tag>
              <span class="cfg-spacer"></span>
              <label class="cfg-switch" :title="t('projects.ai.systemEnableHint')">
                <span>{{ t('common.state.enabled') }}</span>
                <el-switch
                  size="small"
                  :model-value="row.is_enabled ?? true"
                  :disabled="readonly"
                  @change="(v: boolean) => onToggleSystemEnabled(row, v)"
                />
              </label>
              <span class="cfg-actions">
                <el-button
                  v-if="!readonly && row.id !== defaultAiBindingId"
                  link type="success" size="small" @click="onSetDefaultAi(row)"
                >{{ t('common.action.setDefault') }}</el-button>
              </span>
            </div>
            <div
              class="cfg-meta"
              :title="`${row.model} · ${row.base_url} · ${protoLabel(row.api_format)}`"
            >
              <span class="cfg-meta-item cfg-meta-model">{{ row.model }}</span>
              <span class="cfg-meta-sep" aria-hidden="true">·</span>
              <span class="cfg-meta-item cfg-meta-url">{{ row.base_url }}</span>
              <span class="cfg-meta-sep" aria-hidden="true">·</span>
              <span class="cfg-meta-fixed">{{ protoLabel(row.api_format) }}</span>
              <span class="cfg-meta-sep" aria-hidden="true">·</span>
              <span class="cfg-meta-fixed">{{ t('projects.ai.systemFixed') }}</span>
            </div>
          </div>
          <el-empty v-if="!systemAiConfigs.length" :description="t('projects.ai.emptySystem')" :image-size="72" />
        </div>
      </el-tab-pane>

      <el-tab-pane :label="t('projects.ds.tab')" name="datasources">
        <div class="member-toolbar">
          <el-button v-if="!readonly" type="primary" size="small" @click="openDsDialog()">
            <el-icon><plus /></el-icon>{{ t('projects.ds.new') }}
          </el-button>
          <span class="form-tip">{{ t('projects.ds.intro') }}</span>
        </div>
        <div class="cfg-list">
          <div v-for="row in datasources" :key="row.id" class="cfg-card">
            <div class="cfg-top">
              <span class="cfg-dot" :class="{ on: row.is_enabled ?? true }" aria-hidden="true"></span>
              <span class="cfg-name" :title="row.name">{{ row.name }}</span>
              <el-tag v-if="row.preset_id" size="small" type="warning">{{ t('projects.ds.systemTag') }}</el-tag>
              <el-tag v-if="row.id === defaultDatasourceId" size="small" type="success">{{ t('common.state.default') }}</el-tag>
              <span class="cfg-spacer"></span>
              <label v-if="row.preset_id" class="cfg-switch" :title="t('projects.ds.followTitle')">
                <span>{{ t('projects.ds.follow') }}</span>
                <el-switch
                  size="small"
                  :model-value="!!row.follow_preset"
                  :disabled="readonly || isFollowDs(row)"
                  @change="(v: boolean) => onToggleDsFollow(row, v)"
                />
              </label>
              <label class="cfg-switch">
                <span>{{ t('common.state.enabled') }}</span>
                <el-switch
                  size="small"
                  :model-value="row.is_enabled ?? true"
                  :disabled="readonly"
                  @change="(v: boolean) => onToggleDsEnabled(row, v)"
                />
              </label>
              <span class="cfg-actions">
                <el-tooltip :content="t('projects.ds.test')" placement="top" :show-after="300">
                  <el-button link size="small" :icon="Connection" :loading="testingId === row.id" :aria-label="t('projects.ds.test')" @click="onTestDs(row)" />
                </el-tooltip>
                <el-tooltip v-if="!readonly" :content="t('common.action.edit')" placement="top" :show-after="300">
                  <el-button link type="primary" size="small" :icon="Edit" :aria-label="isFollowDs(row) ? t('projects.ds.view') : t('common.action.edit')" @click="openDsDialog(row)" />
                </el-tooltip>
                <el-tooltip v-if="!readonly && !isFollowDs(row)" :content="t('projects.ds.clone')" placement="top" :show-after="300">
                  <el-button link type="primary" size="small" :icon="CopyDocument" :aria-label="t('common.action.copy')" @click="onCloneDs(row)" />
                </el-tooltip>
                <el-button
                  v-if="!readonly && row.id !== defaultDatasourceId"
                  link type="success" size="small" @click="onSetDefaultDs(row)"
                >{{ t('common.action.setDefault') }}</el-button>
                <el-tooltip v-if="!readonly && !isFollowDs(row)" :content="t('common.action.delete')" placement="top" :show-after="300">
                  <el-button link type="danger" size="small" :icon="Delete" :aria-label="t('common.action.delete')" @click="onDeleteDs(row)" />
                </el-tooltip>
              </span>
            </div>
            <div
              class="cfg-meta"
              :title="`${dbTypeLabel(row.db_type)} · ${row.host}:${row.port ?? '—'} · ${row.database_name} · ${row.username}${row.description ? ` · ${row.description}` : ''}`"
            >
              <span class="cfg-meta-fixed">{{ dbTypeLabel(row.db_type) }}</span>
              <span class="cfg-meta-sep" aria-hidden="true">·</span>
              <span class="cfg-meta-item cfg-meta-url">{{ row.host }}:{{ row.port ?? '—' }}</span>
              <span class="cfg-meta-sep" aria-hidden="true">·</span>
              <span class="cfg-meta-item cfg-meta-db">{{ row.database_name }}</span>
              <span class="cfg-meta-sep" aria-hidden="true">·</span>
              <span class="cfg-meta-fixed">{{ row.username }}</span>
              <template v-if="row.description">
                <span class="cfg-meta-sep" aria-hidden="true">·</span>
                <span class="cfg-meta-item cfg-meta-desc">{{ row.description }}</span>
              </template>
            </div>
          </div>
          <el-empty v-if="!datasources.length" :description="t('projects.ds.empty')" :image-size="72" />
        </div>
      </el-tab-pane>
    </el-tabs>

    <!-- AI 配置编辑对话框（本项目配置：Key 写一次，新建/复制时必填，编辑不改 Key） -->
    <el-dialog v-model="aiDialogVisible" :title="aiForm.isClone ? t('projects.ai.dialogClone') : aiForm.id ? t('projects.ai.dialogEdit') : t('projects.ai.dialogNew')" width="560px" append-to-body :close-on-click-modal="false">
      <el-form :model="aiForm" label-width="90px" size="small">
        <el-form-item :label="t('common.field.name')" required>
          <el-input v-model="aiForm.name" maxlength="100" :placeholder="t('projects.ai.namePlaceholder')" />
        </el-form-item>
        <el-form-item :label="t('projects.ai.fieldBaseUrl')" required>
          <el-input v-model="aiForm.base_url" :placeholder="t('projects.ai.baseUrlPlaceholder')" />
        </el-form-item>
        <el-form-item v-if="!aiForm.id || aiForm.isClone" label="API Key" required>
          <el-input v-model="aiForm.api_key" type="password" show-password
            :placeholder="t('projects.ai.keyPlaceholder')" />
          <span v-if="aiForm.isClone" class="db-hint">{{ t('projects.ai.cloneKeyHint') }}</span>
        </el-form-item>
        <el-form-item :label="t('projects.ai.fieldModel')" required>
          <el-input v-model="aiForm.model" :placeholder="t('projects.ai.modelPlaceholder')" />
        </el-form-item>
        <el-form-item :label="t('projects.ai.fieldProtocol')" required>
          <el-select v-model="aiForm.api_format" style="width: 100%">
            <el-option :label="t('projects.ai.protocolOpenaiOption')" value="openai_chat" />
            <el-option :label="t('projects.ai.protocolAnthropicOption')" value="anthropic" />
            <el-option :label="t('projects.ai.protocolResponsesOption')" value="openai_responses" />
          </el-select>
          <span class="db-hint">{{ t('projects.ai.protocolHint') }}</span>
        </el-form-item>
        <el-form-item v-if="aiForm.api_format === 'openai_chat' || !aiForm.api_format" :label="t('projects.ai.fieldProbe')">
          <el-select v-model="aiForm.probe_mode" style="width: 100%">
            <el-option :label="t('projects.ai.probeAutoOption')" value="auto" />
            <el-option :label="t('projects.ai.probeModelsOption')" value="models" />
            <el-option :label="t('projects.ai.probeChatOption')" value="chat" />
          </el-select>
          <span class="db-hint">{{ t('projects.ai.probeHint') }}</span>
        </el-form-item>
        <el-form-item :label="t('projects.ai.fieldProxy')">
          <el-input v-model="aiForm.proxy_url" :placeholder="t('projects.ai.proxyPlaceholder')" />
          <span class="db-hint">{{ t('projects.ai.proxyHint') }}</span>
        </el-form-item>
        <el-form-item :label="t('projects.ai.fieldTimeout')">
          <el-input-number v-model="aiForm.timeout_s" :min="5" :max="300" :step="5" />
        </el-form-item>
        <!-- token 预算（2026-10-13）：AI 生成回复的 max_tokens 基准。
             留空 = **不限制**（用模型自己的输出上限）。填了就把生成压到那个数。
             ⚠️ 上界 200000；思考模型的思考 token 也计入这个预算。 -->
        <el-form-item :label="t('projects.ai.fieldBudget')">
          <el-input-number v-model="aiForm.max_tokens" :min="256" :max="200000" :step="1000"
            controls-position="right" :placeholder="t('projects.ai.budgetPlaceholder')" />
          <span class="db-hint" style="margin-left:8px">{{ t('projects.ai.budgetHint') }}</span>
        </el-form-item>
        <el-form-item :label="t('projects.ai.fieldInputPrice')">
          <el-input-number v-model="aiForm.input_price_per_1m" :min="0" :max="1000000" :precision="4" :step="0.1"
            controls-position="right" :placeholder="t('projects.ai.pricePlaceholder')" />
          <span class="db-hint" style="margin-left:8px">{{ t('projects.ai.priceHint') }}</span>
        </el-form-item>
        <el-form-item :label="t('projects.ai.fieldOutputPrice')">
          <el-input-number v-model="aiForm.output_price_per_1m" :min="0" :max="1000000" :precision="4" :step="0.1"
            controls-position="right" :placeholder="t('projects.ai.pricePlaceholder')" />
        </el-form-item>
        <el-form-item :label="t('projects.ai.fieldPriority')">
          <el-input-number v-model="aiForm.priority" :min="0" :max="999" />
          <span class="db-hint" style="margin-left:8px">{{ t('projects.ai.priorityHint') }}</span>
        </el-form-item>
        <el-form-item :label="t('projects.ai.fieldEnabled')">
          <el-switch v-model="aiForm.is_enabled" />
        </el-form-item>
        <el-form-item :label="t('common.field.notes')">
          <el-input v-model="aiForm.remark" type="textarea" :rows="2" maxlength="500" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button size="small" @click="aiDialogVisible = false">{{ t('common.action.cancel') }}</el-button>
        <el-button size="small" type="primary" :loading="saving" @click="onSaveAi">{{ t('common.action.save') }}</el-button>
      </template>
    </el-dialog>

    <!-- 数据源编辑对话框（密码写一次：仅新建/复制时填写，编辑态无密码框；系统跟随行只读：查看模式全部禁用、隐藏保存） -->
    <el-dialog v-model="dsDialogVisible" :title="isViewingDsFollow ? t('projects.ds.dialogView') : dsForm.id ? t('projects.ds.dialogEdit') : dsForm.isClone ? t('projects.ds.dialogClone') : t('projects.ds.dialogNew')" width="520px" append-to-body :close-on-click-modal="false">
      <el-form :model="dsForm" label-width="90px" size="small">
        <el-form-item :label="t('common.field.name')" required>
          <el-input v-model="dsForm.name" :disabled="isViewingDsFollow" maxlength="100" />
        </el-form-item>
        <el-form-item v-if="!dsForm.id" :label="t('projects.ds.fieldPreset')">
          <el-select v-model="dsPresetId" :placeholder="t('projects.ds.presetPlaceholder')" clearable style="width: 100%" @change="onPickDsPreset">
            <el-option v-for="p in dsPresets" :key="p.id" :value="p.id" :label="t('projects.ds.presetOption', { name: p.name, type: p.db_type })" />
          </el-select>
          <span class="db-hint">{{ t('projects.ds.presetHint') }}</span>
        </el-form-item>
        <el-form-item :label="t('projects.ds.fieldType')">
          <el-select v-model="dsForm.db_type" :disabled="isViewingDsFollow" @change="onDsTypeChange">
            <el-option label="MySQL" value="mysql" />
            <el-option label="PostgreSQL" value="postgres" />
            <el-option :label="t('projects.ds.typeSqlite')" value="sqlite" />
            <el-option :label="t('projects.ds.typeRedis')" value="redis" />
          </el-select>
        </el-form-item>
        <el-form-item :label="t('projects.ds.fieldHost')" required>
          <el-input v-model="dsForm.host" :disabled="isViewingDsFollow" placeholder="127.0.0.1" />
        </el-form-item>
        <el-form-item v-if="dsForm.db_type !== 'sqlite'" :label="t('projects.ds.fieldPort')" required>
          <el-input-number v-model="dsForm.port" :disabled="isViewingDsFollow" :min="1" :max="65535" />
        </el-form-item>
        <el-form-item :label="dsForm.db_type === 'redis' ? t('projects.ds.fieldDbIndex') : t('projects.ds.fieldDatabase')" required>
          <el-input v-model="dsForm.database_name" :disabled="isViewingDsFollow"
            :placeholder="dsForm.db_type === 'redis' ? t('projects.ds.dbIndexPlaceholder') : dsForm.db_type === 'sqlite' ? t('projects.ds.sqlitePathPlaceholder') : ''" />
        </el-form-item>
        <el-form-item v-if="dsForm.db_type !== 'sqlite'" :label="t('projects.ds.fieldUsername')" :required="dsForm.db_type !== 'redis'">
          <el-input v-model="dsForm.username" :disabled="isViewingDsFollow" :placeholder="dsForm.db_type === 'redis' ? t('projects.ds.redisNoPassword') : ''" />
        </el-form-item>
        <el-form-item v-if="(!dsForm.id || dsForm.isClone) && dsForm.db_type !== 'sqlite'" :label="t('projects.ds.fieldPassword')" :required="!dsForm.id && dsForm.db_type !== 'redis'">
          <el-input v-model="dsForm.password" :disabled="isViewingDsFollow" type="password" show-password
            :placeholder="dsForm.db_type === 'redis' ? t('projects.ds.redisPasswordPlaceholder') : t('projects.ds.passwordPlaceholder')" />
          <span v-if="dsForm.isClone" class="db-hint">{{ t('projects.ds.clonePasswordHint') }}</span>
        </el-form-item>
        <el-form-item :label="t('common.field.notes')">
          <el-input v-model="dsForm.description" :disabled="isViewingDsFollow" type="textarea" :rows="2" maxlength="500" />
        </el-form-item>
        <el-alert v-if="isViewingDsFollow" type="info" :closable="false" show-icon
          :title="t('projects.ds.followHint')" />
      </el-form>
      <template #footer>
        <el-button size="small" @click="dsDialogVisible = false">{{ t('common.action.cancel') }}</el-button>
        <el-button v-if="!isViewingDsFollow" size="small" type="primary" :loading="saving" @click="onSaveDs">{{ t('common.action.save') }}</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useI18n } from 'vue-i18n'
import { encryptField, withFreshPubkey } from '@/api/crypto'
import { confirmAction } from '@/utils/confirm'
import { Connection, CopyDocument, Delete, Edit, Plus } from '@element-plus/icons-vue'
import {
  createDataSource,
  deleteDataSource,
  listDataSources,
  testDataSource,
  updateDataSource,
  type AIConfig as AIConfigItem,
  type AIProbeMode,
  type AIProtocol,
  type DataSource,
  type DataSourcePayload,
} from '@/api/bank'
import {
  createAIBinding,
  deleteAIBinding,
  getAIUsage,
  listAIBindings,
  listGrantedDSPresets,
  testAIBinding,
  updateAIBinding,
  type AIBindingPayload,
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

const { t } = useI18n()

const innerTab = ref<'ai' | 'datasources'>(props.initialTab ?? 'ai')
const aiConfigs = ref<AIConfigItem[]>([])
const datasources = ref<DataSource[]>([])
const saving = ref(false)
const testingId = ref<number | null>(null)
const testingAiId = ref<number | null>(null)

function protoLabel(fmt?: string) {
  if (fmt === 'anthropic') return 'Anthropic'
  if (fmt === 'openai_responses') return 'Responses'
  return t('projects.ai.protocolOpenai')
}

const dsPresets = ref<DSPreset[]>([])
/** 项目默认源（设为默认按钮状态用） */
const defaultAiBindingId = ref<number | null>(null)
const defaultDatasourceId = ref<number | null>(null)

async function reload() {
  // 拍平后统一列表：本项目配置 + 被授系统行（origin 区分），系统行被授即列出
  const [ais, ds, dsps, proj] = await Promise.all([
    listAIBindings(props.projectId),
    listDataSources(props.projectId),
    listGrantedDSPresets(props.projectId).catch(() => ({ data: [] as DSPreset[] })),
    getProject(props.projectId).catch(() => null),
  ])
  getAIUsage(props.projectId)
    .then((r) => { aiUsage.value = r.data })
    .catch(() => { aiUsage.value = null })
  aiConfigs.value = ais.data
  datasources.value = ds.data
  dsPresets.value = (dsps as { data: DSPreset[] }).data ?? []
  defaultAiBindingId.value = proj?.data?.default_ai_binding_id ?? null
  defaultDatasourceId.value = proj?.data?.default_datasource_id ?? null
}

/** 系统授权行：origin=system；缺省时兼容旧影子行（带 provider_id 视为系统行） */
function isSystemRow(row: AIConfigItem): boolean {
  if (row.origin === 'system') return true
  if (row.origin === 'project') return false
  return (row as unknown as { provider_id?: number | null }).provider_id != null
}
/** 本项目配置：自建行全功能 */
const projectAiConfigs = computed(() => aiConfigs.value.filter((r) => !isSystemRow(r)))
/** 系统授权：被授系统行自动列出，只读卡片 + 启用 + 设为默认 */
const systemAiConfigs = computed(() => aiConfigs.value.filter(isSystemRow))

// ---- AI 队列（拍平：本项目配置全功能，系统授权行只读） ----
const aiUsage = ref<import('@/api/aiProviders').AIUsageSummary | null>(null)
const aiDialogVisible = ref(false)
const aiForm = ref<Partial<AIBindingPayload> & {
  id?: number; isClone?: boolean; api_format?: AIProtocol; probe_mode?: AIProbeMode; timeout_s?: number; max_tokens?: number | null; remark?: string | null
  input_price_per_1m?: number | null; output_price_per_1m?: number | null
}>({})

function openAiDialog(row?: AIConfigItem) {
  if (row) {
    if (isSystemRow(row)) {
      ElMessage.warning(t('projects.ai.readonlySystemRow'))
      return
    }
    aiForm.value = {
      id: row.id,
      name: row.name,
      base_url: row.base_url,
      model: row.model,
      timeout_s: row.timeout_s,
      // 后端回显的是**生效值**（没配 → 4000），所以这里要能表达"留空"：
      // 4000 视为未配置（避免把默认值写进库，让人以为设过）。
      // 后端现在回显 null=不限制，直接透传即可（不再需要把 4000 当"未配置"滤掉）
      max_tokens: row.max_tokens ?? undefined,
      api_format: row.api_format || 'openai_chat',
      probe_mode: row.probe_mode || 'auto',
      proxy_url: row.proxy_url || '',
      priority: (row as unknown as { priority: number }).priority ?? 0,
      is_enabled: (row as unknown as { is_enabled: boolean }).is_enabled ?? true,
      remark: row.remark,
      input_price_per_1m: row.input_price_per_1m ?? undefined,
      output_price_per_1m: row.output_price_per_1m ?? undefined,
    }
  } else {
    aiForm.value = { timeout_s: 180, api_format: 'openai_chat', probe_mode: 'auto', proxy_url: '', api_key: '', priority: 0, is_enabled: true, max_tokens: undefined }
  }
  aiDialogVisible.value = true
}

/** 复制为新配置：克隆非秘密字段，Key 必填重填（旧 Key 永不复制） */
function onCloneAi(row: AIConfigItem) {
  if (isSystemRow(row)) {
    ElMessage.warning(t('projects.ai.readonlySystemRow'))
    return
  }
  aiForm.value = {
    isClone: true,
    name: t('projects.ai.clonedName', { name: row.name }),
    base_url: row.base_url,
    api_key: '',
    model: row.model,
    timeout_s: row.timeout_s,
    max_tokens: row.max_tokens ?? undefined,
    api_format: row.api_format || 'openai_chat',
    probe_mode: row.probe_mode || 'auto',
    proxy_url: row.proxy_url || '',
    priority: 0,
    is_enabled: true,
    remark: row.remark,
  }
  aiDialogVisible.value = true
}

/** 数据源系统行判定（数据源区不动：preset 非空且跟随为真即项目侧只读） */
function isFollowDs(row: DataSource): boolean {
  return row.preset_id != null && !!row.follow_preset
}

/** 设为默认 AI 源（仅 owner 有效，后端 require_owner 校验；可指本项目/系统任意行） */
async function onSetDefaultAi(row: AIConfigItem) {
  if (props.readonly) return
  await updateProject(props.projectId, { default_ai_binding_id: row.id })
  ElMessage.success(t('projects.ai.setDefault', { name: row.name }))
  await reload()
  emit('changed')
}

async function onToggleThinking(row: AIConfigItem, disable: boolean) {
  if (props.readonly) return
  if (isSystemRow(row)) {
    ElMessage.warning(t('projects.ai.readonlySystemRow'))
    return
  }
  const meta = { ...(row.thinking_meta || {}), preferred: disable ? 'off' : 'on' }
  await updateAIBinding(props.projectId, row.id, { thinking_meta: meta } as Partial<AIBindingPayload>)
  row.thinking_meta = meta
  ElMessage.success(disable ? t('projects.ai.thinkingOff') : t('projects.ai.thinkingOn'))
}

/** AI 行启用开关（卡片式布局用，与表格版状态列同语义） */
async function onToggleAiEnabled(row: AIConfigItem, v: boolean) {
  if (props.readonly) return
  await updateAIBinding(props.projectId, row.id, { is_enabled: v } as Partial<AIBindingPayload>)
  ElMessage.success(v ? t('projects.ai.enabledMsg') : t('projects.ai.disabledMsg'))
  await reload()
  emit('changed')
}

function dbTypeLabel(t?: string) {
  const map: Record<string, string> = {
    mysql: 'MySQL',
    postgres: 'PostgreSQL',
    sqlite: 'SQLite',
    redis: 'Redis',
  }
  return map[t || ''] || t || '—'
}

async function onSaveAi() {
  if (props.readonly) return
  const f = aiForm.value
  // 新建/复制本项目配置：Key 必填（写一次，落库加密、永不回显）；编辑不改 Key
  if ((!f.id || f.isClone) && !((f.api_key as string | undefined) || '').trim()) {
    ElMessage.warning(t('projects.ai.keyRequired'))
    return
  }
  saving.value = true
  try {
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
      input_price_per_1m: f.input_price_per_1m ?? null,
      output_price_per_1m: f.output_price_per_1m ?? null,
    }
    await withFreshPubkey(async () => {
      if (!f.id || f.isClone) {
        const aiEnc = await encryptField(f.api_key)
        if (aiEnc) {
          payload.api_key_cipher = aiEnc.cipher
          payload.key_id = aiEnc.key_id
        } else if (f.api_key) {
          payload.api_key = f.api_key
        }
      }
      if (f.id && !f.isClone) {
        await updateAIBinding(props.projectId, f.id, payload)
      } else {
        await createAIBinding(props.projectId, payload as unknown as AIBindingPayload)
      }
    })
    ElMessage.success(t('projects.ai.saved'))
    aiDialogVisible.value = false
    await reload()
    emit('changed')
  } finally {
    saving.value = false
  }
}

/** 系统授权行启用开关：内容只读，仅启用状态可在项目侧调整 */
async function onToggleSystemEnabled(row: AIConfigItem, v: boolean) {
  if (props.readonly) return
  try {
    await updateAIBinding(props.projectId, row.id, { is_enabled: v } as Partial<AIBindingPayload>)
    ElMessage.success(v ? t('projects.ai.systemEnabled') : t('projects.ai.systemDisabled'))
  } catch (e: unknown) {
    const msg = (e as { response?: { data?: { message?: string } } })?.response?.data?.message
    ElMessage.error(msg || t('projects.ai.systemToggleForbidden'))
  }
  await reload()
  emit('changed')
}

async function onTestAi(row: AIConfigItem) {
  if (isSystemRow(row)) {
    ElMessage.warning(t('projects.ai.cannotTestSystem'))
    return
  }
  testingAiId.value = row.id
  try {
    const { data } = await testAIBinding(props.projectId, row.id)
    if (data.ok) {
      const models = data.models.length
        ? t('projects.ai.testModels', { n: data.models.length, models: data.models.join(t('projects.ai.modelSep')) })
        : ''
      ElMessage.success(t('projects.ai.testSuccess', { url: data.url }) + models)
    } else {
      const esc = (s: string) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      const item = row as unknown as { api_format: string; probe_mode: string }
      const protoText = protoLabel(item.api_format)
      const modeText = item.probe_mode === 'models'
        ? t('projects.ai.probeModels')
        : item.probe_mode === 'chat' ? t('projects.ai.probeChat') : t('projects.ai.probeAuto')
      const tried = (data.tried || []).filter(Boolean)
      const html = [
        `<div>${esc(data.detail || t('projects.ai.testFailed')).replace(/\n/g, '<br>')}</div>`,
        `<div style="margin-top:8px" class="db-hint">${t('projects.ai.testDetailFooter', { protocol: protoText, mode: modeText })}</div>`,
        data.url ? `<div style="margin-top:8px">${t('projects.ai.testAddress', { url: '<code>' + esc(data.url) + '</code>' })}</div>` : '',
        tried.length
          ? `<div style="margin-top:8px">${t('projects.ai.testTried')}<br>${tried.map((x) => `• <code>${esc(x)}</code>`).join('<br>')}</div>`
          : '',
      ].join('')
      ElMessageBox.alert(html, t('projects.ai.testFailedTitle', { name: row.name }), {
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
  if (isSystemRow(row)) {
    ElMessage.warning(t('projects.ai.readonlySystemRow'))
    return
  }
  if (!(await confirmAction(t('projects.ai.deleteConfirm', { name: row.name }), t('projects.ai.deleteTitle')))) return
  await deleteAIBinding(props.projectId, row.id)
  ElMessage.success(t('projects.ai.deleted'))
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
        database_name: row.database_name, username: row.username, description: row.description,
        preset_id: row.preset_id ?? null, follow_preset: row.follow_preset ?? false,
        is_enabled: row.is_enabled ?? true }
    : { db_type: 'mysql', port: 3306, password: '' }
  dsDialogVisible.value = true
}
/** 数据源查看模式：preset 非空且跟随为真；项目侧只读 */
const isViewingDsFollow = computed(() =>
  !!dsForm.value.id && !dsForm.value.isClone
  && dsForm.value.preset_id != null && dsForm.value.follow_preset === true,
)

/** 复制为模板：克隆连接参数，密码必填重填（旧密码永不复制），脱离跟随 */
function onCloneDs(row: DataSource) {
  if (isFollowDs(row)) {
    ElMessage.warning(t('projects.ds.readonlyFollow'))
    return
  }
  dsPresetId.value = null
  dsForm.value = {
    isClone: true,
    name: t('projects.ds.clonedName', { name: row.name }),
    db_type: row.db_type, host: row.host, port: row.port,
    database_name: row.database_name, username: row.username,
    password: '', description: row.description,
    preset_id: null, follow_preset: false,
  }
  dsDialogVisible.value = true
}

/** 跟随/启用开关：系统跟随行锁定不可断开（只读，请联系管理员） */
async function onToggleDsFollow(row: DataSource, v: boolean) {
  if (props.readonly) return
  if (isFollowDs(row)) {
    ElMessage.warning(t('projects.ds.readonlyFollow'))
    return
  }
  await updateDataSource(props.projectId, row.id, { follow_preset: v })
  ElMessage.success(v ? t('projects.ds.followOn') : t('projects.ds.followOff'))
  await reload()
  emit('changed')
}
async function onToggleDsEnabled(row: DataSource, v: boolean) {
  if (props.readonly) return
  await updateDataSource(props.projectId, row.id, { is_enabled: v })
  ElMessage.success(v ? t('projects.ds.enabledMsg') : t('projects.ds.disabledMsg'))
  await reload()
  emit('changed')
}

/** 设为默认数据源 */
async function onSetDefaultDs(row: DataSource) {
  if (props.readonly) return
  await updateProject(props.projectId, { default_datasource_id: row.id })
  ElMessage.success(t('projects.ds.setDefault', { name: row.name }))
  await reload()
  emit('changed')
}

const DS_DEFAULT_PORTS: Record<string, number | null> = { mysql: 3306, postgres: 5432, redis: 6379, sqlite: null }
function onDsTypeChange() {
  const dbType = dsForm.value.db_type || 'mysql'
  dsForm.value.port = DS_DEFAULT_PORTS[dbType] ?? undefined as unknown as number
  if (dbType === 'sqlite') {
    dsForm.value.host = dsForm.value.host || 'localhost'
    dsForm.value.username = dsForm.value.username || '-'
    dsForm.value.password = '-'
  } else if (dbType === 'redis' && !dsForm.value.id) {
    dsForm.value.username = dsForm.value.username || ''
  }
}

async function onSaveDs() {
  if (props.readonly) return
  if (isViewingDsFollow.value) {
    ElMessage.warning(t('projects.ds.readonlyFollow'))
    return
  }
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
    ElMessage.success(t('projects.ds.saved'))
    dsDialogVisible.value = false
    await reload()
    emit('changed')
  } finally {
    saving.value = false
  }
}

async function onDeleteDs(row: DataSource) {
  if (props.readonly) return
  if (isFollowDs(row)) {
    ElMessage.warning(t('projects.ds.readonlyFollow'))
    return
  }
  if (!(await confirmAction(t('projects.ds.deleteConfirm', { name: row.name }), t('projects.ds.deleteTitle')))) return
  await deleteDataSource(props.projectId, row.id)
  ElMessage.success(t('projects.ds.deleted'))
  await reload()
  emit('changed')
}

async function onTestDs(row: DataSource) {
  testingId.value = row.id
  try {
    const { data } = await testDataSource(props.projectId, row.id)
    if (data.ok) ElMessage.success(t('projects.ds.testOk'))
    else ElMessage.error(t('projects.ds.testFail', { detail: JSON.stringify(data.detail) }))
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
/* 拍平两区标题：本项目配置 / 系统授权 */
.ai-section-title {
  margin: 4px 0 10px;
  font-size: 13.5px;
  font-weight: 600;
  color: var(--mp-color-text-primary);
}
.ai-section-title + .cfg-list {
  margin-bottom: 18px;
}
.ai-section-sub {
  margin-left: 8px;
  font-size: 12px;
  font-weight: 400;
  color: var(--mp-color-text-secondary);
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

/* 配置卡片列表：一屏无横向滚动（替代 9 列宽表） */
.cfg-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
  max-width: 100%;
}
.cfg-card {
  background: var(--mp-color-bg-card);
  border: 1px solid var(--mp-color-border);
  border-radius: var(--mp-radius-lg);
  padding: 12px 14px;
  box-shadow: var(--mp-shadow-sm);
  transition: border-color 150ms ease, box-shadow 150ms ease;
  min-width: 0;
}
.cfg-card:hover {
  border-color: #cbd5e1;
  box-shadow: var(--mp-shadow-md);
}
.cfg-top {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}
/* 状态圆点：启用绿 / 禁用灰 */
.cfg-dot {
  flex: none;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: #cbd5e1;
}
.cfg-dot.on {
  background: var(--mp-color-success);
}
.cfg-name {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--mp-color-text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 220px;
}
.cfg-spacer {
  flex: 1;
}
.cfg-switch {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  font-weight: 400;
  color: var(--mp-color-text-secondary);
  cursor: pointer;
  white-space: nowrap;
}
.cfg-actions {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  flex: none;
}
/* 元信息行：单行省略，悬停看全 */
.cfg-meta {
  margin-top: 8px;
  padding-top: 8px;
  border-top: 1px solid var(--mp-color-border-light);
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  color: var(--mp-color-text-secondary);
  overflow: hidden;
  white-space: nowrap;
  min-width: 0;
}
.cfg-meta-item {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  min-width: 0;
}
.cfg-meta-model {
  max-width: 180px;
  flex: none;
  color: var(--mp-color-text-regular);
}
.cfg-meta-url {
  flex: 1;
  font-family: ui-monospace, Menlo, Consolas, monospace;
  font-size: 11.5px;
}
.cfg-meta-db,
.cfg-meta-desc {
  max-width: 200px;
  flex: none;
}
.cfg-meta-fixed {
  flex: none;
}
.cfg-meta-sep {
  flex: none;
  color: var(--mp-color-border);
}
.cfg-think {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex: none;
}
/* 窄屏：开关组换行，避免挤出 */
@media (max-width: 900px) {
  .cfg-top {
    flex-wrap: wrap;
  }
  .cfg-spacer {
    flex-basis: 100%;
    height: 0;
  }
  .cfg-name {
    max-width: none;
  }
}
</style>
