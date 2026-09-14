<!--
  系统设置 - 仅系统管理员可访问（路由守卫 requiresAdmin + 本页 v-if 兜底）

  分组卡片渲染后端 SETTING_DEFS 注册项：
  - bool → 开关；int → 数字输入；str → 文本输入
  - 环境变量强制项（source=env）开关置灰
-->
<template>
  <app-shell>
    <section v-if="auth.user?.is_admin" class="sys-settings">
      <header class="ss-head">
        <div class="ss-title">
          <h2>系统设置</h2>
          <p>全局配置项，仅系统管理员可查看与修改，保存后即时生效（无需重启）</p>
        </div>
        <el-button :icon="Refresh" :loading="loading" @click="load">刷新</el-button>
      </header>

      <!-- 每个后端分组一个 Tab + AI 供应商预设 Tab：模块多了一页放不下时按 Tab 切，不再整页堆叠 -->
      <el-tabs v-model="activeTab" class="ss-tabs">
        <el-tab-pane
          v-for="g in groups"
          :key="g.name"
          :label="g.name"
          :name="g.name"
        >
          <el-card class="ss-card" shadow="never">
            <div v-for="it in g.items" :key="it.key" class="ss-row">
              <div class="ss-row-main">
                <div class="ss-row-label">
                  {{ it.label }}
                  <el-tag size="small" :type="sourceTag(it)">{{ sourceText(it) }}</el-tag>
                </div>
                <div class="ss-row-desc">{{ it.description }}</div>
                <el-alert
                  v-if="it.key === 'ai_allow_private_urls' && it.effective === true"
                  class="ss-warn"
                  type="warning"
                  :closable="false"
                  show-icon
                >
                  已放行私网：AI 服务地址可指向 127.0.0.1 / 内网 / 云元数据地址。
                  公网多租户环境请保持关闭。
                </el-alert>
              </div>
              <div class="ss-ctrl">
                <el-tooltip
                  v-if="it.type === 'bool'"
                  :disabled="!(it.source === 'env' && it.effective === true)"
                  content="环境变量已强制放行，页面开关暂不生效"
                  placement="top"
                >
                  <el-switch
                    :model-value="it.effective === true"
                    :disabled="switching || (it.source === 'env' && it.effective === true)"
                    @change="(v: boolean) => onSave(it, v)"
                  />
                </el-tooltip>
                <el-input-number
                  v-else-if="it.type === 'int'"
                  :model-value="Number(it.value)"
                  :min="it.min ?? undefined"
                  :max="it.max ?? undefined"
                  :disabled="switching"
                  controls-position="right"
                  @change="(v: number | undefined) => onSave(it, v)"
                />
                <el-input
                  v-else-if="it.key !== 'login_rate_limit'"
                  :model-value="it.value"
                  :placeholder="it.placeholder"
                  :disabled="switching"
                  style="width: 220px"
                  @change="(v: string) => onSave(it, v)"
                />
                <!-- 限流：次数 + 单位分开填，后端仍存 N/second|minute|hour -->
                <div v-else class="ss-rate">
                  <el-input-number
                    :model-value="parseRate(it.value).count"
                    :min="1"
                    :max="100000"
                    :disabled="switching"
                    controls-position="right"
                    @change="(v: number | undefined) => onSaveRate(it, v, parseRate(it.value).unit)"
                  />
                  <span class="ss-rate-sep">次 /</span>
                  <el-select
                    :model-value="parseRate(it.value).unit"
                    :disabled="switching"
                    style="width: 110px"
                    @change="(u: string) => onSaveRate(it, parseRate(it.value).count, u)"
                  >
                    <el-option label="秒" value="second" />
                    <el-option label="分钟" value="minute" />
                    <el-option label="小时" value="hour" />
                  </el-select>
                </div>
              </div>
            </div>
          </el-card>
        </el-tab-pane>
        <el-tab-pane label="AI 供应商预设" name="providers">
          <el-card class="ss-card" shadow="never">
            <div class="ss-row">
              <div class="ss-row-main">
                <div class="ss-row-label">系统级供应商模板（不存 Key）</div>
                <div class="ss-row-desc">项目从预设实例化队列行时填写 Key；预设提供地址/模型/协议/超时/代理默认值。项目队列引用非复制，预设修改不影响已实例化的行。</div>
              </div>
              <div class="ss-ctrl">
                <el-button size="small" type="primary" @click="provDialogVisible = true; provForm = {}">新建预设</el-button>
              </div>
            </div>
        <el-table :data="providers" size="small" border style="margin-top: 12px">
          <el-table-column prop="name" label="名称" min-width="120" />
          <el-table-column prop="model" label="模型" min-width="120" show-overflow-tooltip />
          <el-table-column label="协议" width="110">
            <template #default="{ row }">{{ provProto(row.api_format) }}</template>
          </el-table-column>
          <el-table-column label="地址" min-width="170" show-overflow-tooltip>
            <template #default="{ row }">{{ row.base_url }}</template>
          </el-table-column>
          <el-table-column label="状态" width="80">
            <template #default="{ row }">
              <el-tag size="small" :type="row.is_enabled ? 'success' : 'info'">{{ row.is_enabled ? '启用' : '禁用' }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="220" align="center">
            <template #default="{ row }">
              <el-button link type="primary" size="small" @click="openProvDialog(row)">编辑</el-button>
              <el-button link type="success" size="small" @click="onTestProv(row)">测试</el-button>
              <el-button link type="warning" size="small" @click="openGrantDialog('ai', row)">授权</el-button>
              <el-button link type="danger" size="small" @click="onDeleteProv(row)">删除</el-button>
            </template>
          </el-table-column>
        </el-table>
          </el-card>
        </el-tab-pane>
        <el-tab-pane label="数据源预设" name="dspresets">
          <el-card class="ss-card" shadow="never">
            <div class="ss-row">
              <div class="ss-row-main">
                <div class="ss-row-label">系统级数据源模板（不存密码）</div>
                <div class="ss-row-desc">项目新建数据源时可选用预设自动填类型/主机/端口/库名/用户，密码仍需逐个填写。预设修改不影响已建的数据源。</div>
              </div>
              <div class="ss-ctrl">
                <el-button size="small" type="primary" @click="dsProvDialogVisible = true; dsProvForm = { db_type: 'mysql' }">新建预设</el-button>
              </div>
            </div>
        <el-table :data="dsPresets" size="small" border style="margin-top: 12px">
          <el-table-column prop="name" label="名称" min-width="120" />
          <el-table-column prop="db_type" label="类型" width="100" />
          <el-table-column label="地址" min-width="150" show-overflow-tooltip>
            <template #default="{ row }">{{ row.host }}:{{ row.port ?? '-' }}</template>
          </el-table-column>
          <el-table-column prop="database_name" label="数据库" min-width="110" />
          <el-table-column label="状态" width="80">
            <template #default="{ row }">
              <el-tag size="small" :type="row.is_enabled ? 'success' : 'info'">{{ row.is_enabled ? '启用' : '禁用' }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="180" align="center">
            <template #default="{ row }">
              <el-button link type="primary" size="small" @click="openDsProvDialog(row)">编辑</el-button>
              <el-button link type="warning" size="small" @click="openGrantDialog('ds', row)">授权</el-button>
              <el-button link type="danger" size="small" @click="onDeleteDsProv(row)">删除</el-button>
            </template>
          </el-table-column>
        </el-table>
          </el-card>
        </el-tab-pane>
      </el-tabs>
      <el-dialog v-model="provDialogVisible" :title="provForm.id ? '编辑预设' : '新建预设'" width="520px" append-to-body>
        <el-form :model="provForm" label-width="90px" size="small">
          <el-form-item label="名称" required>
            <el-input v-model="provForm.name" maxlength="100" />
          </el-form-item>
          <el-form-item label="协议类型" required>
            <el-select v-model="provForm.api_format" style="width: 100%">
              <el-option label="OpenAI 对话（/chat/completions）" value="openai_chat" />
              <el-option label="Anthropic 原生（/messages）" value="anthropic" />
              <el-option label="OpenAI Responses（/responses）" value="openai_responses" />
            </el-select>
          </el-form-item>
          <el-form-item label="API 地址" required>
            <el-input v-model="provForm.base_url" placeholder="https://api.example.com/v1" />
          </el-form-item>
          <el-form-item label="模型" required>
            <el-input v-model="provForm.model" />
          </el-form-item>
          <el-form-item label="默认超时">
            <el-input-number v-model="provForm.default_timeout_s" :min="5" :max="300" />
          </el-form-item>
          <el-form-item label="默认代理">
            <el-input v-model="provForm.default_proxy_url" placeholder="http://127.0.0.1:7890（选填）" />
          </el-form-item>
          <el-form-item label="启用">
            <el-switch v-model="provForm.is_enabled" />
          </el-form-item>
          <el-form-item label="备注">
            <el-input v-model="provForm.remark" type="textarea" :rows="2" maxlength="500" />
          </el-form-item>
        </el-form>
        <template #footer>
          <el-button size="small" @click="provDialogVisible = false">取消</el-button>
          <el-button size="small" type="primary" :loading="provSaving" @click="onSaveProv">保存</el-button>
        </template>
      </el-dialog>
      <el-dialog v-model="provTestVisible" title="测试预设连通" width="440px" append-to-body>
        <el-form label-width="90px" size="small">
          <el-form-item label="API Key" required>
            <el-input v-model="provTestKey" type="password" show-password placeholder="仅本次测试用，不存库" />
          </el-form-item>
        </el-form>
        <template #footer>
          <el-button size="small" @click="provTestVisible = false">取消</el-button>
          <el-button size="small" type="primary" :loading="provSaving" @click="onDoTestProv">测试</el-button>
        </template>
      </el-dialog>
      <el-dialog v-model="dsProvDialogVisible" :title="dsProvForm.id ? '编辑预设' : '新建预设'" width="520px" append-to-body>
        <el-form :model="dsProvForm" label-width="90px" size="small">
          <el-form-item label="名称" required>
            <el-input v-model="dsProvForm.name" maxlength="100" />
          </el-form-item>
          <el-form-item label="类型" required>
            <el-select v-model="dsProvForm.db_type" style="width: 100%">
              <el-option label="MySQL" value="mysql" />
              <el-option label="PostgreSQL" value="postgres" />
              <el-option label="SQLite（本地文件）" value="sqlite" />
              <el-option label="Redis（只读命令）" value="redis" />
            </el-select>
          </el-form-item>
          <el-form-item label="主机" required>
            <el-input v-model="dsProvForm.host" placeholder="127.0.0.1" />
          </el-form-item>
          <el-form-item v-if="dsProvForm.db_type !== 'sqlite'" label="端口">
            <el-input-number v-model="dsProvForm.port" :min="1" :max="65535" />
          </el-form-item>
          <el-form-item :label="dsProvForm.db_type === 'redis' ? '库编号' : '数据库'">
            <el-input v-model="dsProvForm.database_name" />
          </el-form-item>
          <el-form-item v-if="dsProvForm.db_type !== 'sqlite'" label="用户">
            <el-input v-model="dsProvForm.username" />
          </el-form-item>
          <el-form-item label="启用">
            <el-switch v-model="dsProvForm.is_enabled" />
          </el-form-item>
          <el-form-item label="备注">
            <el-input v-model="dsProvForm.remark" type="textarea" :rows="2" maxlength="500" />
          </el-form-item>
        </el-form>
        <template #footer>
          <el-button size="small" @click="dsProvDialogVisible = false">取消</el-button>
          <el-button size="small" type="primary" :loading="dsProvSaving" @click="onSaveDsProv">保存</el-button>
        </template>
      </el-dialog>
      <!-- 授权管理：已授权项目列表 + 按名称搜索批量授权 -->
      <el-dialog v-model="grantVisible" :title="`授权「${grantTargetName}」`" width="560px" append-to-body>
        <el-input
          v-model="grantSearch"
          placeholder="搜索项目名称，回车查询"
          clearable
          size="small"
          style="margin-bottom: 12px"
          @keyup.enter="onGrantSearch"
          @clear="onGrantSearch"
        />
        <el-table :data="grantCandidates" size="small" max-height="260" empty-text="无匹配项目">
          <el-table-column prop="name" label="项目" min-width="160" />
          <el-table-column prop="code" label="编码" min-width="120" />
          <el-table-column label="状态" width="100">
            <template #default="{ row }">
              <el-tag v-if="grantedIds.has(row.id)" size="small" type="success">已授权</el-tag>
              <span v-else class="grant-un">未授权</span>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="90" align="right">
            <template #default="{ row }">
              <el-button
                v-if="!grantedIds.has(row.id)"
                link type="primary" size="small" :loading="grantSaving" @click="onGrantOne(row)"
              >授权</el-button>
              <el-button
                v-else
                link type="danger" size="small" :loading="grantSaving" @click="onRevokeOne(row)"
              >取消</el-button>
            </template>
          </el-table-column>
        </el-table>
        <div class="grant-hint">取消授权时引用此预设的跟随行自动转快照（不断服务）；影响行数在确认框显示。</div>
        <template #footer>
          <el-button size="small" @click="grantVisible = false">关闭</el-button>
        </template>
      </el-dialog>
    </section>
  </app-shell>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Refresh } from '@element-plus/icons-vue'
import AppShell from '@/components/AppShell.vue'
import { useAuthStore } from '@/stores/auth'
import {
  fetchSystemSettings,
  updateSystemSetting,
  type SystemSettingItem,
} from '@/api/systemSettings'
import {
  createAIProvider,
  createDSPreset,
  deleteAIProvider,
  deleteDSPreset,
  grantAIProvider,
  grantDSPreset,
  listAIGrants,
  listAIProviders,
  listDSGrants,
  listDSPresets,
  revokeAIGrant,
  revokeDSGrant,
  testAIProvider,
  updateAIProvider,
  updateDSPreset,
  type AIProvider,
  type AIProviderPayload,
  type DSPreset,
  type DSPresetPayload,
} from '@/api/aiProviders'
import { confirmAction } from '@/utils/confirm'
import { listProjects } from '@/api/projects'

const auth = useAuthStore()
const loading = ref(false)
const switching = ref(false)
const settings = ref<SystemSettingItem[]>([])
/** 当前 Tab：默认第一个后端分组；后端新增分组自动成为新 Tab */
const activeTab = ref('')

const groups = computed(() => {
  const order: string[] = []
  const map = new Map<string, SystemSettingItem[]>()
  for (const it of settings.value) {
    if (!map.has(it.group)) {
      map.set(it.group, [])
      order.push(it.group)
    }
    map.get(it.group)!.push(it)
  }
  return order.map((name) => ({ name, items: map.get(name)! }))
})

function sourceTag(it: SystemSettingItem) {
  return it.source === 'db' ? 'success' : it.source === 'env' ? 'warning' : 'info'
}
function sourceText(it: SystemSettingItem) {
  return it.source === 'db' ? '页面配置生效中' : it.source === 'env' ? '环境变量强制' : '默认值'
}

async function load() {
  loading.value = true
  try {
    const s = await fetchSystemSettings()
    settings.value = s.data.settings
    if (!groups.value.some((g) => g.name === activeTab.value)) {
      activeTab.value = groups.value[0]?.name ?? 'providers'
    }
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.message || '加载系统设置失败')
  } finally {
    loading.value = false
  }
  try {
    providers.value = (await listAIProviders()).data
  } catch {
    providers.value = []
  }
  try {
    dsPresets.value = (await listDSPresets()).data
  } catch {
    dsPresets.value = []
  }
}

// ---- AI 供应商预设 ----
const providers = ref<AIProvider[]>([])
const provDialogVisible = ref(false)
const provSaving = ref(false)
const provForm = ref<Partial<AIProviderPayload> & { id?: number }>({})
const provTestVisible = ref(false)
const provTestKey = ref('')
const provTestId = ref(0)

function provProto(fmt?: string) {
  if (fmt === 'anthropic') return 'Anthropic'
  if (fmt === 'openai_responses') return 'Responses'
  return 'OpenAI 对话'
}

function openProvDialog(row?: AIProvider) {
  provForm.value = row
    ? { ...row }
    : { api_format: 'openai_chat', is_enabled: true, default_timeout_s: 60 }
  provDialogVisible.value = true
}

async function onSaveProv() {
  provSaving.value = true
  try {
    const f = provForm.value
    if (f.id) {
      await updateAIProvider(f.id, f)
    } else {
      await createAIProvider(f as AIProviderPayload)
    }
    ElMessage.success('预设已保存')
    provDialogVisible.value = false
    providers.value = (await listAIProviders()).data
  } finally {
    provSaving.value = false
  }
}

async function onDeleteProv(row: AIProvider) {
  if (!(await confirmAction(`删除预设「${row.name}」？已实例化的项目行保留（-provider 引用置空，可独立使用）。`, '删除确认'))) return
  await deleteAIProvider(row.id)
  ElMessage.success('已删除')
  providers.value = (await listAIProviders()).data
}

function onTestProv(row: AIProvider) {
  provTestId.value = row.id
  provTestKey.value = ''
  provTestVisible.value = true
}

async function onDoTestProv() {
  if (!provTestKey.value) {
    ElMessage.warning('请填写 API Key（仅本次测试用）')
    return
  }
  provSaving.value = true
  try {
    const { data } = await testAIProvider(provTestId.value, provTestKey.value)
    if (data.ok) ElMessage.success(`连通成功（${data.url}）`)
    else ElMessageBox.alert(data.detail || '连通失败', '预设连通测试', { type: 'error' })
  } finally {
    provSaving.value = false
  }
}

function parseRate(value: string): { count: number; unit: string } {
  const m = /^(\d+)\/(second|minute|hour)$/.exec((value || '').trim().toLowerCase())
  if (!m) return { count: 10, unit: 'minute' }
  return { count: Number(m[1]), unit: m[2] }
}

async function onSaveRate(it: SystemSettingItem, count: number | undefined, unit: string) {
  if (count === undefined || count < 1) {
    await load()
    return
  }
  await onSave(it, `${Math.floor(count)}/${unit}`)
}

async function onSave(it: SystemSettingItem, v: boolean | number | string | undefined) {
  // 空值（清空输入框）不提交，后端 400 失败时也要 reload，把显示滚回库里真实值
  if (v === undefined || v === '') {
    await load()
    return
  }
  switching.value = true
  try {
    await updateSystemSetting(it.key, v)
    await load()
    ElMessage.success(`已保存「${it.label}」`)
  } catch (e: any) {
    ElMessage.error(e?.response?.data?.message || '保存失败')
    await load()
  } finally {
    switching.value = false
  }
}

onMounted(load)

// ---- 数据源预设 ----
const dsPresets = ref<DSPreset[]>([])
const dsProvDialogVisible = ref(false)
const dsProvSaving = ref(false)
const dsProvForm = ref<Partial<DSPresetPayload> & { id?: number }>({})

function openDsProvDialog(row?: DSPreset) {
  dsProvForm.value = row
    ? { ...row }
    : { db_type: 'mysql', host: '127.0.0.1', port: 3306, is_enabled: true }
  dsProvDialogVisible.value = true
}

async function onSaveDsProv() {
  dsProvSaving.value = true
  try {
    const f = dsProvForm.value
    if (f.id) {
      await updateDSPreset(f.id, f)
    } else {
      await createDSPreset(f as DSPresetPayload)
    }
    ElMessage.success('预设已保存')
    dsProvDialogVisible.value = false
    dsPresets.value = (await listDSPresets()).data
  } finally {
    dsProvSaving.value = false
  }
}

async function onDeleteDsProv(row: DSPreset) {
  if (!(await confirmAction(`删除预设「${row.name}」？已建的数据源不受影响。`, '删除确认'))) return
  await deleteDSPreset(row.id)
  ElMessage.success('已删除')
  dsPresets.value = (await listDSPresets()).data
}

// ---- 授权管理（Q1 显式授权） ----
type GrantKind = 'ai' | 'ds'
const grantVisible = ref(false)
const grantKind = ref<GrantKind>('ai')
const grantTargetId = ref(0)
const grantTargetName = ref('')
const grantSearch = ref('')
const grantCandidates = ref<{ id: number; name: string; code: string }[]>([])
const grantedIds = ref<Set<number>>(new Set())
const grantSaving = ref(false)

async function openGrantDialog(kind: GrantKind, row: AIProvider | DSPreset) {
  grantKind.value = kind
  grantTargetId.value = row.id
  grantTargetName.value = row.name
  grantSearch.value = ''
  grantVisible.value = true
  await refreshGrants()
}
async function refreshGrants() {
  const id = grantTargetId.value
  const grants = grantKind.value === 'ai'
    ? (await listAIGrants(id)).data
    : (await listDSGrants(id)).data
  grantedIds.value = new Set(grants.map((g) => g.project_id))
  await onGrantSearch()
}
async function onGrantSearch() {
  const { data } = await listProjects({
    search: grantSearch.value.trim() || undefined, page_size: 50,
  })
  grantCandidates.value = (data.items ?? data ?? []).map((p: { id: number; name: string; code: string }) => ({
    id: p.id, name: p.name, code: p.code,
  }))
}
async function onGrantOne(row: { id: number; name: string }) {
  grantSaving.value = true
  try {
    if (grantKind.value === 'ai') await grantAIProvider(grantTargetId.value, [row.id])
    else await grantDSPreset(grantTargetId.value, [row.id])
    ElMessage.success(`已授权项目「${row.name}」`)
    await refreshGrants()
  } finally {
    grantSaving.value = false
  }
}
async function onRevokeOne(row: { id: number; name: string }) {
  // 二次确认（宽限语义 Q3）：取消后跟随行转快照，不断服务；精确影响数执行后告知
  const ok = await confirmAction(
    `确认取消项目「${row.name}」对预设「${grantTargetName.value}」的授权？` +
    '引用此预设的跟随行将自动转快照（不断服务），可重新授权恢复。',
    '取消授权确认',
  )
  if (!ok) return
  grantSaving.value = true
  try {
    const res = grantKind.value === 'ai'
      ? await revokeAIGrant(grantTargetId.value, row.id)
      : await revokeDSGrant(grantTargetId.value, row.id)
    const n = res.data.affected_follow_rows
    ElMessage.success(`已取消授权${n ? `（${n} 行转快照）` : ''}`)
    await refreshGrants()
  } finally {
    grantSaving.value = false
  }
}
</script>

<style scoped>
.sys-settings {
  padding: 16px 20px;
  max-width: 960px;
}
.ss-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 12px;
}
.ss-title h2 {
  margin: 0;
  font-size: 18px;
}
.ss-title p {
  margin: 4px 0 0;
  color: var(--mp-color-text-secondary);
  font-size: 13px;
}
.ss-card {
  margin-bottom: 12px;
}
.ss-row {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  padding: 8px 0;
}
.ss-row + .ss-row {
  border-top: 1px solid var(--mp-color-border-light);
}
.ss-row-label {
  display: flex;
  align-items: center;
  gap: 8px;
  font-weight: 600;
  font-size: 14px;
}
.ss-row-desc {
  margin-top: 4px;
  color: var(--mp-color-text-regular);
  font-size: 13px;
}
.ss-warn {
  margin-top: 8px;
}
.ss-ctrl {
  flex-shrink: 0;
  padding-top: 2px;
}
.ss-rate {
  display: flex;
  align-items: center;
  gap: 8px;
}
.ss-rate-sep {
  color: var(--mp-color-text-secondary);
  font-size: 13px;
  white-space: nowrap;
}
/* 授权 dialog */
.grant-un {
  font-size: 12px;
  color: var(--mp-color-text-placeholder);
}
.grant-hint {
  margin-top: 12px;
  font-size: 12px;
  color: var(--mp-color-text-secondary);
  line-height: 1.5;
}
</style>

