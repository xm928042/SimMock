<!--
  数据银行抽屉：数据源 / 操作资产 / 变量 / AI 配置 四位一体管理。

  数据银行 = Postman 变量管理器的增强版（2026-08-29 产品裁决 B12）：
  - 数据源：数据库连接配置（密码只写不读；测试连接按钮验证连通性）
  - 操作：db_query（只读 SELECT）/ http_request，配置 JSONPath 捕获规则，
    试运行可直接调试并预览捕获出的银行变量
  - 变量：项目级手动变量，模板里 ${vars.project.xxx} 引用
-->
<template>
  <el-drawer
    :model-value="visible"
    title="数据银行"
    size="64%"
    :destroy-on-close="false"
    @update:model-value="$emit('update:visible', $event)"
    @open="onOpen"
  >
    <el-tabs v-model="activeTab">
      
      <!-- ============ 操作 ============ -->
      <el-tab-pane :label="`操作（${operations.length}）`" name="operations">
        <div class="db-toolbar">
          <el-button v-if="!readonly" size="small" type="primary" @click="openOpDialog()">
            <el-icon><plus /></el-icon>新建操作
          </el-button>
          <span class="db-hint">
            操作产出 JSON 后按捕获规则提取银行变量；在前置步骤里引用后，模板用 ${vars.bank.变量名} 取值。
          </span>
        </div>
        <el-table :data="operations" size="small" border>
          <el-table-column prop="name" label="名称" min-width="120" />
          <el-table-column label="类型" width="110">
            <template #default="{ row }">
              <el-tag size="small" :type="row.op_type === 'db_query' ? 'success' : 'warning'">
                {{ row.op_type === 'db_query' ? '数据库查询' : '接口请求' }}
              </el-tag>
              <el-tag v-if="row.is_write" size="small" type="danger">写</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="目标" min-width="200" show-overflow-tooltip>
            <template #default="{ row }">{{ row.op_type === 'db_query' ? row.sql_text : row.http_url }}</template>
          </el-table-column>
          <el-table-column label="捕获" width="70">
            <template #default="{ row }">{{ (row.capture_rules || []).length }} 项</template>
          </el-table-column>
          <el-table-column label="操作" width="150" fixed="right" align="center">
            <template #default="{ row }">
              <div class="ai-ops">
                <el-tooltip content="试运行" placement="top">
                  <button type="button" class="ai-op" :class="{ loading: runningId === row.id }"
                    :disabled="runningId === row.id" @click="onRunOp(row)">
                    <el-icon v-if="runningId !== row.id" :size="18"><video-play /></el-icon>
                  </button>
                </el-tooltip>
                <el-tooltip v-if="!readonly" content="编辑" placement="top">
                  <button type="button" class="ai-op" @click="openOpDialog(row)">
                    <el-icon :size="18"><edit /></el-icon>
                  </button>
                </el-tooltip>
                <el-tooltip v-if="!readonly" content="删除" placement="top">
                  <button type="button" class="ai-op is-danger" @click="onDeleteOp(row)">
                    <el-icon :size="18"><delete /></el-icon>
                  </button>
                </el-tooltip>
              </div>
            </template>
          </el-table-column>
        </el-table>

        <!-- 试运行结果 -->
        <el-dialog v-model="runResultVisible" title="试运行结果" width="640px" append-to-body :close-on-click-modal="false">
          <template v-if="runResult && runResultView">
            <div class="db-run-capture">
              <strong>捕获的银行变量：</strong>
              <el-tag v-for="(v, k) in runResult.capture" :key="k" size="small" class="db-cap-tag">
                {{ k }} = {{ JSON.stringify(v) }}
              </el-tag>
              <span v-if="!Object.keys(runResult.capture || {}).length" class="db-hint">（无捕获规则或全部未命中）</span>
            </div>
            <!-- 状态摘要：措辞与前后置步骤的步骤预览头一致（成功 + 状态 + 耗时） -->
            <div class="db-run-head">
              <span class="db-run-op">{{ runResultView.opName }}</span>
              <span class="db-run-status is-ok">成功</span>
              <span class="db-run-detail">{{ runResultView.status }}</span>
              <span class="db-run-ms">{{ runResultView.ms }}ms</span>
            </div>
            <body-preview-box :text="runResultView.body" :format="runResultView.kind" />
            <p v-if="runResultView.truncated" class="db-run-truncated">响应体过长，预览只显示前 200KB</p>
          </template>
        </el-dialog>
      </el-tab-pane>

      <!-- ============ 变量 ============ -->
      <el-tab-pane label="变量" name="variables">
        <div class="db-toolbar">
          <el-button v-if="!readonly" size="small" type="primary" @click="openVarDialog()">
            <el-icon><plus /></el-icon>新建变量
          </el-button>
          <span class="db-hint">项目级手动变量，模板里用 ${vars.project.变量名} 引用。</span>
        </div>
        <el-table :data="variables" size="small" border>
          <el-table-column prop="name" label="变量名" min-width="140" />
          <el-table-column prop="value" label="值" min-width="200" show-overflow-tooltip />
          <el-table-column label="引用" width="90">
            <template #default="{ row }">
              <span v-if="varUseCount(row.name)">{{ varUseCount(row.name) }} 处</span>
              <span v-else class="db-empty">0</span>
            </template>
          </el-table-column>
          <el-table-column prop="description" label="备注" min-width="160" show-overflow-tooltip />
          <el-table-column label="操作" width="110" fixed="right" align="center">
            <template #default="{ row }">
              <div class="ai-ops">
                <el-tooltip v-if="!readonly" content="编辑" placement="top">
                  <button type="button" class="ai-op" @click="openVarDialog(row)">
                    <el-icon :size="18"><edit /></el-icon>
                  </button>
                </el-tooltip>
                <el-tooltip v-if="!readonly" content="删除" placement="top">
                  <button type="button" class="ai-op is-danger" @click="onDeleteVar(row)">
                    <el-icon :size="18"><delete /></el-icon>
                  </button>
                </el-tooltip>
              </div>
            </template>
          </el-table-column>
        </el-table>
      </el-tab-pane>

          </el-tabs>

    
    <!-- 操作编辑对话框 -->
    <el-dialog v-model="opDialogVisible" :title="opForm.id ? '编辑操作' : '新建操作'" width="680px" append-to-body :close-on-click-modal="false">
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
            <el-select v-model="opForm.datasource_id" placeholder="选择数据银行中的数据源">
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
                <el-button size="small" type="primary" plain :loading="aiSqlLoading" @click="aiSqlVisible = true; loadStatusHint()">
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
                <el-button size="small" link type="primary" @click="fillTesterFromRun">用上次试运行结果填充</el-button>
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
        <el-button size="small" @click="opDialogVisible = false">取消</el-button>
        <el-button size="small" type="primary" :loading="saving" @click="onSaveOp">保存</el-button>
      </template>
    </el-dialog>

    <!-- 变量编辑对话框 -->
    <el-dialog v-model="varDialogVisible" :title="varForm.id ? '编辑变量' : '新建变量'" width="480px" append-to-body :close-on-click-modal="false">
      <el-form :model="varForm" label-width="80px" size="small">
        <el-form-item label="变量名" required>
          <el-input v-model="varForm.name" placeholder="字母开头，含字母/数字/下划线" maxlength="100" />
        </el-form-item>
        <el-form-item label="值">
          <el-input v-model="varForm.value" type="textarea" :rows="3" />
        </el-form-item>
        <el-form-item label="备注">
          <el-input v-model="varForm.description" type="textarea" :rows="2" maxlength="500" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button size="small" @click="varDialogVisible = false">取消</el-button>
        <el-button size="small" type="primary" :loading="saving" @click="onSaveVar">保存</el-button>
      </template>
    </el-dialog>
        <!-- AI 生成 SQL 对话框 -->
    <el-dialog v-model="aiSqlVisible" title="AI 生成 SQL" width="640px" append-to-body :close-on-click-modal="false">
      <el-alert v-if="aiStatusInfo && !aiStatusInfo.enabled" type="info" :closable="false" show-icon
        title="AI 未启用"
        description="请先到「AI 配置」Tab 新建并激活一个 AI 供应商配置。" class="db-hint-alert" />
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
  </el-drawer>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { confirmWriteRun } from '@/utils/bankWriteGuard'
import { encryptField, withFreshPubkey } from '@/api/crypto'
import { INTENT_HINT, meaninglessIntent } from '@/utils/intentGuard'
import { confirmAction } from '@/utils/confirm'
import { Connection, Delete, Edit, Plus, Promotion, VideoPlay } from '@element-plus/icons-vue'
import {
  createOperation,
  createVariable,
  countBankOperation,
  deleteOperation,
  deleteVariable,
  listDataSources,
  listOperations,
  listVariables,
  getBankUsage,
  runOperation,
  testJsonPath,
  testDataSource,
  updateOperation,
  updateVariable,
  aiSqlAssist,
  aiSources,
  currentAIConfig,
  type AISourceItem,
  type CurrentAIConfig,
  type SqlAssistResult,
  type BankOperation,
  type BankUsage,
  type BankVariable,
  type DataSource,
} from '@/api/bank'
import AiSourceSelect, { type SourceValue } from './AiSourceSelect.vue'
import BodyPreviewBox from '@/components/common/BodyPreviewBox.vue'
import { buildStepTestResult, type StepTestResult } from '@/utils/stepTestFormat'

const props = defineProps<{
  visible: boolean
  projectId: number
  /** 只读（公开项目访客）：隐藏新建/编辑/删除/激活，测试连接与试运行照常用 */
  readonly?: boolean
}>()

const emit = defineEmits<{
  (e: 'update:visible', v: boolean): void
  /** 任何资产变更后通知父级（例：前置步骤下拉需要刷新） */
  (e: 'changed'): void
}>()

const activeTab = ref('operations')
const datasources = ref<DataSource[]>([])
const operations = ref<BankOperation[]>([])
const variables = ref<BankVariable[]>([])
const saving = ref(false)
const testingId = ref<number | null>(null)
const runningId = ref<number | null>(null)

/** 正在进行的加载：openOpById 这类「打开即定位」的入口要 await 它，
 *  否则抽屉刚挂载、operations 还是空数组，定位必然落空。
 *  在 reload 自身赋值（而不是只在 onOpen），save/delete 后的 4 个 reload
 *  调用点也一并被追踪。 */
let loading: Promise<void> | null = null

async function reload() {
  loading = (async () => {
    const [ds, ops, vars] = await Promise.all([
      listDataSources(props.projectId),
      listOperations(props.projectId),
      listVariables(props.projectId),
    ])
    datasources.value = ds.data
    operations.value = ops.data
    variables.value = vars.data
    try {
      usage.value = (await getBankUsage(props.projectId)).data
    } catch { /* 看板失败不挡主列表 */ }
  })()
  return loading
}
/** REQ-049：引用计数（操作被哪些模板引用 / 变量被引用次数） */
const usage = ref<BankUsage | null>(null)
function varUseCount(name: string): number {
  return usage.value?.variables.find((v) => v.name === name)?.used_by_count || 0
}

function onOpen() {
  reload().catch(() => {/* axios 拦截器已提示 */})
}

/**
 * 外部入口：打开指定操作的编辑弹窗。
 * 由前后置步骤的「点操作名进编辑」调用——抽屉是 v-if 挂载，调用方拿实例时
 * 数据可能还在加载中，所以先等 loading 完成再定位。
 * 只读访客直接拒绝：编辑弹窗会展开 SQL / 请求头 / 目标，属于配置界面。
 */
async function openOpById(opId: number) {
  if (props.readonly) return
  if (loading) await loading
  const row = operations.value.find((o) => o.id === opId)
  if (!row) {
    ElMessage.warning(`操作 #${opId} 不存在或已被删除`)
    return
  }
  openOpDialog(row)
}
defineExpose({ openOpById })

// 组件用 v-if 挂载时抽屉已处于打开态，open 事件不会触发——挂载即加载
onMounted(() => {
  onOpen()
})

// ---- 数据源 ----
// ---- 操作 ----
const opDialogVisible = ref(false)
const opForm = ref<Partial<BankOperation> & { is_write: boolean; captureRules: { var: string; path: string; scope?: 'bank' | 'project' }[]; httpHeadersText: string }>(
  { is_write: false, captureRules: [], httpHeadersText: '' } as never,
)

function openOpDialog(row?: BankOperation) {
  if (row) {
    opForm.value = {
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
  } else {
    opForm.value = {
      op_type: 'db_query',
      http_method: 'GET',
      timeout_ms: 5000,
      max_rows: 100,
      is_write: false,
      captureRules: [],
      httpHeadersText: '',
    } as never
  }
  opDialogVisible.value = true
}

async function onSaveOp() {
  if (props.readonly) return
  saving.value = true
  try {
    const f = opForm.value as Partial<BankOperation> & {
      is_write: boolean
      captureRules: { var: string; path: string; scope?: 'bank' | 'project' }[]
      httpHeadersText: string
    }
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
    opDialogVisible.value = false
    await reload()
    emit('changed')
  } finally {
    saving.value = false
  }
}

async function onDeleteOp(row: BankOperation) {
  if (props.readonly) return
  if (!(await confirmAction(`删除操作「${row.name}」？已引用它的前置步骤会失效。`, '删除确认'))) return
  await deleteOperation(props.projectId, row.id)
  ElMessage.success('已删除')
  await reload()
  emit('changed')
}

const runResultVisible = ref(false)
const runResult = ref<{ result: unknown; capture: Record<string, unknown> } | null>(null)
/** 展示用视图模型：kind/status/body/truncated 由 stepTestFormat 统一判定
 *  （与前后置步骤的步骤预览同一条代码路径，响应体分形逻辑不允许两处各写一遍） */
const runResultView = ref<StepTestResult | null>(null)

/** REQ-050：JSONPath 即时求值（捕获规则保存前验证） */
const testerPath = ref('')
const testerSample = ref('')
const testerResult = ref('')
const testerRunning = ref(false)
function fillTester(path: string) {
  testerPath.value = path || ''
  testerResult.value = ''
}
function fillTesterFromRun() {
  if (runResult.value) {
    testerSample.value = formatJson(runResult.value.result)
    testerResult.value = ''
  }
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

/** 写操作试运行先过红框：COUNT 预览行数，无 WHERE 或影响超 1 行时红色确认 */
// 写操作红框闸门与表名猜测已抽到 utils/bankWriteGuard，与前后置步骤的
// 「试运行这一步」共用同一份实现（破坏性路径不允许两处各写一遍）


async function onRunOp(row: BankOperation) {
  if (row.op_type === 'db_query' && row.is_write) {
    if (!(await confirmWriteRun(props.projectId, row))) return
  }
  runningId.value = row.id
  const t0 = performance.now()
  try {
    const { data } = await runOperation(props.projectId, row.id)
    const ms = Math.round(performance.now() - t0)
    runResult.value = data
    runResultView.value = buildStepTestResult(row, -1, ms, data)
    runResultVisible.value = true
  } finally {
    runningId.value = null
  }
}

// ---- 变量 ----
const varDialogVisible = ref(false)
const varForm = ref<Partial<BankVariable> & { id?: number }>({})

function openVarDialog(row?: BankVariable) {
  varForm.value = row ? { id: row.id, name: row.name, value: row.value, description: row.description } : {}
  varDialogVisible.value = true
}

async function onSaveVar() {
  if (props.readonly) return
  saving.value = true
  try {
    const f = varForm.value
    if (f.id) await updateVariable(props.projectId, f.id, f as Partial<BankVariable>)
    else await createVariable(props.projectId, f as Partial<BankVariable>)
    ElMessage.success('变量已保存')
    varDialogVisible.value = false
    await reload()
    emit('changed')
  } finally {
    saving.value = false
  }
}

async function onDeleteVar(row: BankVariable) {
  if (props.readonly) return
  if (!(await confirmAction(`删除变量「${row.name}」？模板里引用它的位置将取不到值。`, '删除确认'))) return
  await deleteVariable(props.projectId, row.id)
  ElMessage.success('已删除')
  await reload()
  emit('changed')
}

// ---- AI 生成 SQL（db_query 操作） ----
const aiSqlVisible = ref(false)
const aiSqlIntent = ref('')
const aiSqlConvId = ref(0) // SQL 会话续用：生成后保存，下轮透传
const aiSqlLoading = ref(false)
const aiSqlResult = ref<SqlAssistResult | null>(null)
const aiStatusInfo = ref<CurrentAIConfig | null>(null)
// SQL 生成的 AI 源切换（与模板助手抽屉复用同一组件）
const aiSqlSource = ref<SourceValue>({ kind: 'default', key: 'default:' })
const aiSqlSources = ref<AISourceItem[]>([])
const aiSqlSourcesLoading = ref(false)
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
</script>

<style scoped>
.db-toolbar {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 10px;
}
.db-hint {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
.db-empty {
  font-size: 12px;
  color: var(--el-text-color-placeholder);
}
.db-section-title {
  font-size: 13px;
  font-weight: 600;
  margin: 10px 0 6px;
}
/* 状态摘要行：与步骤预览头同款措辞与配色 */
.db-run-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin: 8px 0 6px;
  font-size: 12px;
}
.db-run-op { color: #303133; font-weight: 600; }
.db-run-status.is-ok { color: #67c23a; }
.db-run-detail, .db-run-ms { color: #909399; }
.db-run-ms { margin-left: auto; }
.db-run-truncated { margin: 4px 0 0; font-size: 11px; color: #e6a23c; }
.db-run-capture {
  margin-bottom: 8px;
}
.db-cap-tag {
  margin: 2px 4px 2px 0;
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

/* AI 配置操作列：18px 图标按钮组（hover 高亮，单行居中） */
.ai-ops {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.ai-op {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 6px;
  background: #fff;
  color: var(--el-color-primary);
  cursor: pointer;
  transition: all 0.15s;
}
.ai-op:hover {
  border-color: var(--el-color-primary);
  background: var(--el-color-primary-light-9);
}
.ai-op.is-success {
  color: var(--el-color-success);
}
.ai-op.is-success:hover {
  border-color: var(--el-color-success);
  background: var(--el-color-success-light-9);
}
/* 删除按钮与同排其它图标按钮同色（中性），红色留给悬停——
   与全站删除图标口径一致（theme.css 的 .mp-icon-danger 注释） */
.ai-op.is-danger:hover {
  border-color: var(--el-color-danger);
  background: var(--el-color-danger-light-9);
}
.ai-op:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}
</style>
