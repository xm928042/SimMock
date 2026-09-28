<!--
  数据银行「操作」编辑弹窗（2026-09-29 从 DataBankDrawer 抽出，独立挂载）。

  为什么必须独立成一个组件：前后置步骤行上的 ✏️ 要求「只开这个操作的编辑弹窗，
  不开数据银行抽屉」。但 Element Plus 的 el-drawer 首开前不渲染 body（rendered 门），
  弹窗只要还挂在抽屉模板里，就必然连带把抽屉打开（此前就是靠 openOpById 先
  bankVisible=true 才画得出来）。抽出后抽屉与步骤行复用同一份表单，两边口径一致。

  搬来时顺带修掉的三处（都在本组件内闭环，不影响外部）：
  - AI 会话 id 每次打开重置：原实现跨操作复用 conversation_id，给 A 生成过 SQL
    再编辑 B 会把 B 的需求续到 A 的会话里（可能还是另一个数据源）。
  - 「用上次试运行结果填充」只在试运行的就是当前操作时出现：原实现填的是
    「上一次任意操作」的样例，改 B 的捕获规则却灌 A 的 JSON，极易调错。
  - AI 未启用的提示指向「项目设置 → AI 配置」：AI 配置早已平移出抽屉，
    原文案指的 Tab 已经不存在。
-->
<template>
  <el-dialog
    v-model="dialogVisible"
    :title="opForm.id ? '编辑操作' : '新建操作'"
    width="680px"
    append-to-body
    :close-on-click-modal="false"
  >
    <el-form :model="opForm" label-width="90px" size="small">
      <el-form-item label="名称" required>
        <el-input v-model="opForm.name" maxlength="100" />
      </el-form-item>
      <el-form-item label="类型" required>
        <el-radio-group v-model="opForm.op_type" :disabled="!!opForm.id">
          <el-radio-button value="db_query">数据库查询</el-radio-button>
          <el-radio-button value="http_request">接口请求</el-radio-button>
        </el-radio-group>
      </el-form-item>

      <template v-if="opForm.op_type === 'db_query'">
        <el-form-item label="数据源" required>
          <el-select v-model="opForm.datasource_id" placeholder="选择项目数据源（项目设置 → 数据源）">
            <el-option v-for="d in datasources" :key="d.id" :value="d.id"
              :label="`${d.name}（${d.host}:${d.port}/${d.database_name}）`" />
          </el-select>
        </el-form-item>
        <el-form-item :label="opForm.is_write ? 'SQL（写入）' : 'SQL（只读）'" required>
          <div class="db-sql-wrap">
            <el-input v-model="opForm.sql_text" type="textarea" :rows="5"
              :placeholder="opForm.is_write
                ? '单条 INSERT / UPDATE / DELETE，例如：\nUPDATE users SET status = 1 WHERE id = 1'
                : '仅允许 SELECT 语句，例如：\nSELECT id, name FROM users WHERE status = 1'" />
            <div class="db-sql-actions">
              <el-button size="small" type="primary" plain :loading="aiSqlLoading" @click="openAiSql">
                <el-icon><promotion /></el-icon>AI 生成 SQL
              </el-button>
              <span class="db-hint">生成后在本数据源试运行，通过才应用</span>
            </div>
          </div>
        </el-form-item>
        <el-form-item label="允许写入">
          <el-switch v-model="opForm.is_write" />
          <span class="db-hint">仅允许单条写 SQL，仅自建源</span>
        </el-form-item>
      </template>
      <template v-else>
        <el-form-item label="方法" required>
          <el-select v-model="opForm.http_method" style="width: 110px">
            <el-option v-for="m in ['GET', 'POST', 'PUT', 'PATCH', 'DELETE']" :key="m" :value="m" :label="m" />
          </el-select>
        </el-form-item>
        <el-form-item label="URL" required>
          <el-input v-model="opForm.http_url" placeholder="https://example.com/api/xxx" />
        </el-form-item>
        <el-form-item label="Headers">
          <el-input v-model="opForm.httpHeadersText" type="textarea" :rows="2" placeholder='{"Authorization": "Bearer xxx"}' />
        </el-form-item>
        <el-form-item label="Body">
          <el-input v-model="opForm.http_body" type="textarea" :rows="3" />
        </el-form-item>
      </template>

      <el-form-item label="捕获规则">
        <div class="db-capture-list">
          <div v-for="(rule, i) in opForm.captureRules" :key="i" class="db-capture-row">
            <el-input v-model="rule.var" placeholder="变量名：裸名进 bank，global. 写回项目（如 global.token）" style="width: 240px" />
            <el-input v-model="rule.path" placeholder="JSONPath，如 $.rows[0].id" style="flex: 1" />
            <el-button size="small" @click="fillTester(rule.path)">测试</el-button>
            <el-button size="small" text type="danger" @click="opForm.captureRules.splice(i, 1)">删除</el-button>
          </div>
          <el-button size="small" @click="opForm.captureRules.push({ var: '', path: '' })">
            <el-icon><plus /></el-icon>添加捕获
          </el-button>
          <div class="db-tester">
            <div class="db-tester-row">
              <el-input v-model="testerPath" placeholder="JSONPath，如 $.rows[0].id" size="small" style="flex: 1" />
              <el-button size="small" type="primary" plain :loading="testerRunning" @click="onTestPath">求值</el-button>
            </div>
            <el-input
              v-model="testerSample"
              type="textarea"
              :rows="3"
              size="small"
              placeholder="样例 JSON，可用试运行结果填充"
            />
            <div class="db-tester-row">
              <el-button v-if="canFillFromRun" size="small" link type="primary" @click="fillTesterFromRun">用上次试运行结果填充</el-button>
              <span v-if="testerResult" class="db-tester-result">取值：{{ testerResult }}</span>
            </div>
          </div>
        </div>
      </el-form-item>

      <el-form-item label="超时(ms)">
        <el-input-number v-model="opForm.timeout_ms" :min="100" :max="30000" :step="500" />
      </el-form-item>
      <el-form-item v-if="opForm.op_type === 'db_query'" label="行数上限">
        <el-input-number v-model="opForm.max_rows" :min="1" :max="1000" />
      </el-form-item>
      <el-form-item label="备注">
        <el-input v-model="opForm.description" type="textarea" :rows="2" maxlength="500" />
      </el-form-item>
    </el-form>
    <template #footer>
      <el-button size="small" @click="dialogVisible = false">取消</el-button>
      <el-button size="small" type="primary" :loading="saving" @click="onSaveOp">保存</el-button>
    </template>
  </el-dialog>

  <!-- AI 生成 SQL：与操作表单同生命周期（要用 opForm.datasource_id），故同组件 -->
  <el-dialog v-model="aiSqlVisible" title="AI 生成 SQL" width="640px" append-to-body :close-on-click-modal="false">
    <el-alert v-if="aiStatusInfo && !aiStatusInfo.enabled" type="info" :closable="false" show-icon
      title="AI 未启用"
      description="请先到「项目设置 → AI 配置」新建并启用一个 AI 供应商配置。" class="db-hint-alert" />
    <el-form label-position="top" size="small">
      <el-form-item :label="aiSqlConvId ? '继续对话：描述要修改的地方（同一数据源）' : '想查什么？（自然语言描述，AI 会自动读取本数据源的表结构）'" required>
        <el-input v-model="aiSqlIntent" type="textarea" :rows="3"
          placeholder="例如：查最近 10 个注册用户的用户名和创建时间" />
      </el-form-item>
      <el-form-item label="AI 源">
        <ai-source-select v-model="aiSqlSource" :sources="aiSqlSources" :loading="aiSqlSourcesLoading" />
      </el-form-item>
    </el-form>
    <div class="db-sql-actions">
      <el-button type="primary" size="small" :loading="aiSqlLoading" :disabled="!aiSqlIntent.trim() || !opForm.datasource_id"
        @click="onGenerateSql">
        <el-icon><promotion /></el-icon>{{ aiSqlConvId ? '发送（继续修复）' : '生成并在本数据源试运行' }}
      </el-button>
    </div>
    <template v-if="aiSqlResult">
      <div class="db-section-title">
        试运行结果
        <el-tag v-if="aiSqlResult.run_ok" size="small" type="success">通过（{{ aiSqlResult.row_count }} 行样例）</el-tag>
        <el-tag v-else size="small" type="danger">未通过（第 {{ aiSqlResult.attempts }} 轮）</el-tag>
      </div>
      <el-alert v-if="aiSqlResult.error" type="error" :closable="false" :title="aiSqlResult.error" />
      <template v-if="aiSqlResult.run_ok">
        <div class="db-section-title">生成的 SQL</div>
        <body-preview-box :text="aiSqlResult.sql" format="text" max-height="180px" />
        <div v-if="aiSqlResult.sample_rows.length" class="db-section-title">样例数据</div>
        <body-preview-box v-if="aiSqlResult.sample_rows.length"
          :text="formatJson(aiSqlResult.sample_rows)" format="json" max-height="260px" />
        <div v-if="(aiSqlResult.capture_suggestions || []).length" class="db-section-title">捕获建议（点击应用）</div>
        <div v-if="(aiSqlResult.capture_suggestions || []).length" class="db-capture-list">
          <div v-for="(s, i) in aiSqlResult.capture_suggestions" :key="i" class="db-capture-row">
            <el-tag size="small">{{ s.var }}</el-tag>
            <span class="db-hint">{{ s.path }}</span>
            <el-button size="small" text type="primary"
              @click="applyCaptureSuggestion(s)">应用</el-button>
          </div>
        </div>
      </template>
    </template>
    <template #footer>
      <el-button size="small" @click="aiSqlVisible = false">关闭</el-button>
      <el-button size="small" type="primary" :disabled="!aiSqlResult || !aiSqlResult.run_ok"
        @click="onApplyAiSql">应用到 SQL</el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { Plus, Promotion } from '@element-plus/icons-vue'
import {
  aiSources,
  aiSqlAssist,
  createOperation,
  currentAIConfig,
  listDataSources,
  testJsonPath,
  updateOperation,
  type AISourceItem,
  type BankOperation,
  type CurrentAIConfig,
  type DataSource,
  type OperationRunResult,
  type SqlAssistResult,
} from '@/api/bank'
import AiSourceSelect, { type SourceValue } from './AiSourceSelect.vue'
import BodyPreviewBox from '@/components/common/BodyPreviewBox.vue'
import { INTENT_HINT, meaninglessIntent } from '@/utils/intentGuard'

const props = defineProps<{
  /** 弹窗开关（v-model） */
  modelValue: boolean
  projectId: number
  /** 要编辑的操作行；空 = 新建 */
  op?: BankOperation | null
  /** 只读（公开项目访客）：调用方不该打开，兜底拦一道保存 */
  readonly?: boolean
  /**
   * 上一次试运行的结果，供「用上次试运行结果填充」灌样例 JSON。
   * 带 opId 是为了只填当前操作自己的结果：试了 A 再编辑 B 时，灌 A 的 JSON
   * 会让人照着错误的样例调 JSONPath。
   */
  lastRun?: { opId: number; payload: OperationRunResult } | null
}>()

const emit = defineEmits<{
  (e: 'update:modelValue', v: boolean): void
  /** 保存成功后通知父级刷新（操作名/捕获规则可能已变，步骤下拉要跟着更新） */
  (e: 'saved'): void
}>()

const dialogVisible = computed({
  get: () => props.modelValue,
  set: (v: boolean) => emit('update:modelValue', v),
})

/** 表单模型：Partial<BankOperation> + 三个纯前端的展示态字段 */
type OpForm = Partial<BankOperation> & {
  is_write: boolean
  captureRules: { var: string; path: string; scope?: 'bank' | 'project' }[]
  httpHeadersText: string
}

const opForm = ref<OpForm>(blankForm())
const datasources = ref<DataSource[]>([])
const saving = ref(false)

function blankForm(): OpForm {
  return {
    op_type: 'db_query',
    http_method: 'GET',
    timeout_ms: 5000,
    max_rows: 100,
    is_write: false,
    captureRules: [],
    httpHeadersText: '',
  } as OpForm
}

function fillForm(row: BankOperation): OpForm {
  return {
    ...row,
    is_write: !!row.is_write,
    // scope==='project' 的行拼回 `global.` 前缀显示；裸名即进 bank
    captureRules: (row.capture_rules || []).map((r) => ({
      var: r.scope === 'project' ? `global.${r.var}` : r.var,
      path: r.path,
      scope: r.scope,
    })),
    httpHeadersText: row.http_headers ? JSON.stringify(row.http_headers) : '',
  }
}

async function onSaveOp() {
  if (props.readonly) return
  saving.value = true
  try {
    const f = opForm.value
    // `global.` 前缀拆分：global.xxx → {var: xxx, scope: 'project'}，裸名 → scope 'bank'
    // （后端含点 var 直接 422，故提交前必须剥离前缀）
    const captureRules: { var: string; path: string; scope: 'bank' | 'project' }[] = []
    for (const r of f.captureRules || []) {
      const v = (r.var || '').trim()
      const p = (r.path || '').trim()
      if (!v || !p) continue
      if (v.startsWith('global.')) {
        const bare = v.slice('global.'.length).trim()
        if (!/^[a-zA-Z_][a-zA-Z0-9_]*$/.test(bare)) {
          ElMessage.error(`变量名 ${v} 不合法：global. 后须接裸名`)
          return
        }
        captureRules.push({ var: bare, path: p, scope: 'project' })
      } else {
        if (!/^[a-zA-Z_][a-zA-Z0-9_]*$/.test(v)) {
          ElMessage.error(`变量名 ${v} 不合法：字母开头，仅裸名`)
          return
        }
        captureRules.push({ var: v, path: p, scope: 'bank' })
      }
    }
    let headers: Record<string, string> | null = null
    if (f.httpHeadersText && f.httpHeadersText.trim()) {
      try {
        headers = JSON.parse(f.httpHeadersText)
      } catch {
        ElMessage.error('Headers 不是合法 JSON')
        return
      }
    }
    const payload: Record<string, unknown> = {
      name: f.name,
      op_type: f.op_type,
      description: f.description,
      capture_rules: captureRules,
      timeout_ms: f.timeout_ms,
      is_write: !!f.is_write,
    }
    if (f.op_type === 'db_query') {
      payload.datasource_id = f.datasource_id
      payload.sql_text = f.sql_text
      payload.max_rows = f.max_rows
    } else {
      payload.http_method = f.http_method
      payload.http_url = f.http_url
      payload.http_headers = headers
      payload.http_body = f.http_body
    }
    if (f.id) await updateOperation(props.projectId, f.id, payload as Partial<BankOperation>)
    else await createOperation(props.projectId, payload as Partial<BankOperation>)
    ElMessage.success('操作已保存')
    dialogVisible.value = false
    emit('saved')
  } finally {
    saving.value = false
  }
}

// ---- REQ-050：JSONPath 即时求值（捕获规则保存前验证）----
const testerPath = ref('')
const testerSample = ref('')
const testerResult = ref('')
const testerRunning = ref(false)
/** 只有「试运行的就是当前这条操作」才允许灌样例，避免跨操作串味 */
const canFillFromRun = computed(() => !!props.lastRun && props.lastRun.opId === opForm.value.id)

function fillTester(path: string) {
  testerPath.value = path || ''
  testerResult.value = ''
}
function fillTesterFromRun() {
  if (!props.lastRun) return
  testerSample.value = formatJson(props.lastRun.payload.result)
  testerResult.value = ''
}
async function onTestPath() {
  if (!testerPath.value.trim()) return
  if (!testerSample.value.trim()) {
    testerResult.value = ''
    ElMessage.warning('请先填写样例 JSON，再点求值')
    return
  }
  testerRunning.value = true
  try {
    const { data } = await testJsonPath(props.projectId, testerSample.value, testerPath.value.trim())
    const vals = data.values ?? []
    testerResult.value = vals.length ? vals.map((v) => JSON.stringify(v)).join('、') : '（无命中）'
  } finally {
    testerRunning.value = false
  }
}

// ---- AI 生成 SQL（db_query 操作）----
const aiSqlVisible = ref(false)
const aiSqlIntent = ref('')
const aiSqlConvId = ref(0) // SQL 会话续用：生成后保存，下轮透传（每次打开弹窗重置）
const aiSqlLoading = ref(false)
const aiSqlResult = ref<SqlAssistResult | null>(null)
const aiStatusInfo = ref<CurrentAIConfig | null>(null)
// SQL 生成的 AI 源切换（与模板助手抽屉复用同一组件）
const aiSqlSource = ref<SourceValue>({ kind: 'default', key: 'default:' })
const aiSqlSources = ref<AISourceItem[]>([])
const aiSqlSourcesLoading = ref(false)

async function openAiSql() {
  aiSqlVisible.value = true
  await loadStatusHint()
}

async function loadAiSqlSources() {
  aiSqlSourcesLoading.value = true
  try {
    aiSqlSources.value = (await aiSources(props.projectId)).data.sources
  } catch {
    aiSqlSources.value = []
  } finally {
    aiSqlSourcesLoading.value = false
  }
}

async function loadStatusHint() {
  try {
    const { data } = await currentAIConfig(props.projectId)
    aiStatusInfo.value = data
  } catch {
    aiStatusInfo.value = null
  }
  await loadAiSqlSources()
}

async function onGenerateSql() {
  if (meaninglessIntent(aiSqlIntent.value)) {
    ElMessage.warning(INTENT_HINT)
    return
  }
  if (!props.projectId || !opForm.value.datasource_id) {
    ElMessage.warning('请先选择数据源')
    return
  }
  aiSqlLoading.value = true
  aiSqlResult.value = null
  try {
    const { data } = await aiSqlAssist(props.projectId, {
      intent: aiSqlIntent.value,
      datasource_id: Number(opForm.value.datasource_id),
      conversation_id: aiSqlConvId.value || undefined,
      source: aiSqlSource.value.kind === 'default'
        ? undefined
        : { kind: aiSqlSource.value.kind, binding_id: aiSqlSource.value.binding_id ?? undefined },
    })
    aiSqlResult.value = data
    aiSqlConvId.value = data.conversation_id
  } finally {
    aiSqlLoading.value = false
  }
}

function applyCaptureSuggestion(s: { var: string; path: string }) {
  if (!/^[a-zA-Z_][a-zA-Z0-9_]*$/.test(s.var)) {
    ElMessage.error(`变量名${s.var}不合法：字母开头，仅字母数字下划线`)
    return
  }
  opForm.value.captureRules.push({ var: s.var, path: s.path })
  ElMessage.success(`已添加捕获规则 ${s.var}`)
}

function onApplyAiSql() {
  if (aiSqlResult.value?.run_ok) {
    opForm.value.sql_text = aiSqlResult.value.sql
    aiSqlVisible.value = false
    ElMessage.success('已应用到 SQL（记得保存操作）')
  }
}

function formatJson(v: unknown): string {
  try {
    return JSON.stringify(v, null, 2)
  } catch {
    return String(v)
  }
}

/**
 * 每次打开都重置表单、AI 会话与求值结果。
 * 组件是常驻挂载的（不用 v-if），不重置的话上一条操作的未保存改动、
 * 甚至它的 AI 会话 id 会漏到下一条上。
 * 放在脚本末尾：它要用到下面才声明的 aiSqlConvId / aiSqlResult / testerResult。
 */
watch(() => props.modelValue, async (open) => {
  if (!open) return
  opForm.value = props.op ? fillForm(props.op) : blankForm()
  aiSqlConvId.value = 0
  aiSqlResult.value = null
  testerResult.value = ''
  if (props.projectId) {
    try {
      datasources.value = (await listDataSources(props.projectId)).data
    } catch {
      /* 拦截器已提示；下拉空着，用户自会知道 */
    }
  }
})
</script>

<style scoped>
.db-hint {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
.db-section-title {
  font-size: 13px;
  font-weight: 600;
  margin: 10px 0 6px;
}
.db-capture-list {
  width: 100%;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.db-sql-wrap {
  width: 100%;
}
.db-sql-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 6px;
}
.db-hint-alert {
  margin-bottom: 10px;
}
.db-capture-row {
  display: flex;
  gap: 6px;
  align-items: center;
}
/* REQ-050：JSONPath 即时求值 */
.db-tester {
  margin-top: 8px;
  padding: 8px;
  background: #f8fafc;
  border-radius: 6px;
}
.db-tester-row {
  display: flex;
  gap: 6px;
  align-items: center;
  margin-bottom: 6px;
}
.db-tester-row:last-child { margin-bottom: 0; }
.db-tester-result {
  font-size: 12px;
  color: #67c23a;
  overflow-wrap: anywhere;
}
</style>
