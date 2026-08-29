<!--
  数据银行抽屉：数据源 / 操作资产 / 变量 三位一体管理。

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
      <!-- ============ 数据源 ============ -->
      <el-tab-pane label="数据源" name="datasources">
        <div class="db-toolbar">
          <el-button size="small" type="primary" @click="openDsDialog()">
            <el-icon><plus /></el-icon>新建数据源
          </el-button>
          <span class="db-hint">数据库连接配置归数据银行管理；密码加密存储、永不回显。</span>
        </div>
        <el-table :data="datasources" size="small" border>
          <el-table-column prop="name" label="名称" min-width="120" />
          <el-table-column label="地址" min-width="160">
            <template #default="{ row }">{{ row.host }}:{{ row.port }}</template>
          </el-table-column>
          <el-table-column prop="database_name" label="数据库" min-width="110" />
          <el-table-column prop="username" label="用户" min-width="90" />
          <el-table-column prop="description" label="备注" min-width="120" show-overflow-tooltip />
          <el-table-column label="操作" width="180" fixed="right">
            <template #default="{ row }">
              <el-button size="small" text type="primary" :loading="testingId === row.id" @click="onTestDs(row)">测试连接</el-button>
              <el-button size="small" text type="primary" @click="openDsDialog(row)">编辑</el-button>
              <el-button size="small" text type="danger" @click="onDeleteDs(row)">删除</el-button>
            </template>
          </el-table-column>
        </el-table>
      </el-tab-pane>

      <!-- ============ 操作 ============ -->
      <el-tab-pane :label="`操作（${operations.length}）`" name="operations">
        <div class="db-toolbar">
          <el-button size="small" type="primary" @click="openOpDialog()">
            <el-icon><plus /></el-icon>新建操作
          </el-button>
          <span class="db-hint">
            操作产出 JSON 后按捕获规则提取银行变量；在前置步骤里引用后，模板用 ${'${'}vars.bank.变量名} 取值。
          </span>
        </div>
        <el-table :data="operations" size="small" border>
          <el-table-column prop="name" label="名称" min-width="120" />
          <el-table-column label="类型" width="90">
            <template #default="{ row }">
              <el-tag size="small" :type="row.op_type === 'db_query' ? 'success' : 'warning'">
                {{ row.op_type === 'db_query' ? '数据库查询' : '接口请求' }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="目标" min-width="200" show-overflow-tooltip>
            <template #default="{ row }">{{ row.op_type === 'db_query' ? row.sql_text : row.http_url }}</template>
          </el-table-column>
          <el-table-column label="捕获" width="70">
            <template #default="{ row }">{{ (row.capture_rules || []).length }} 项</template>
          </el-table-column>
          <el-table-column label="操作" width="150" fixed="right">
            <template #default="{ row }">
              <el-button size="small" text type="primary" :loading="runningId === row.id" @click="onRunOp(row)">试运行</el-button>
              <el-button size="small" text type="primary" @click="openOpDialog(row)">编辑</el-button>
              <el-button size="small" text type="danger" @click="onDeleteOp(row)">删除</el-button>
            </template>
          </el-table-column>
        </el-table>

        <!-- 试运行结果 -->
        <el-dialog v-model="runResultVisible" title="试运行结果" width="640px" append-to-body>
          <template v-if="runResult">
            <div class="db-run-capture">
              <strong>捕获的银行变量：</strong>
              <el-tag v-for="(v, k) in runResult.capture" :key="k" size="small" class="db-cap-tag">
                {{ k }} = {{ JSON.stringify(v) }}
              </el-tag>
              <span v-if="!Object.keys(runResult.capture || {}).length" class="db-hint">（无捕获规则或全部未命中）</span>
            </div>
            <div class="db-section-title">原始结果 JSON</div>
            <pre class="db-pre">{{ formatJson(runResult.result) }}</pre>
          </template>
        </el-dialog>
      </el-tab-pane>

      <!-- ============ 变量 ============ -->
      <el-tab-pane label="变量" name="variables">
        <div class="db-toolbar">
          <el-button size="small" type="primary" @click="openVarDialog()">
            <el-icon><plus /></el-icon>新建变量
          </el-button>
          <span class="db-hint">项目级手动变量，模板里用 ${vars.project.变量名} 引用。</span>
        </div>
        <el-table :data="variables" size="small" border>
          <el-table-column prop="name" label="变量名" min-width="140" />
          <el-table-column prop="value" label="值" min-width="200" show-overflow-tooltip />
          <el-table-column prop="description" label="备注" min-width="160" show-overflow-tooltip />
          <el-table-column label="操作" width="130" fixed="right">
            <template #default="{ row }">
              <el-button size="small" text type="primary" @click="openVarDialog(row)">编辑</el-button>
              <el-button size="small" text type="danger" @click="onDeleteVar(row)">删除</el-button>
            </template>
          </el-table-column>
        </el-table>
      </el-tab-pane>
    </el-tabs>

    <!-- 数据源编辑对话框 -->
    <el-dialog v-model="dsDialogVisible" :title="dsForm.id ? '编辑数据源' : '新建数据源'" width="520px" append-to-body>
      <el-form :model="dsForm" label-width="90px" size="small">
        <el-form-item label="名称" required>
          <el-input v-model="dsForm.name" maxlength="100" />
        </el-form-item>
        <el-form-item label="类型">
          <el-select v-model="dsForm.db_type" disabled>
            <el-option label="MySQL" value="mysql" />
          </el-select>
        </el-form-item>
        <el-form-item label="主机" required>
          <el-input v-model="dsForm.host" placeholder="127.0.0.1" />
        </el-form-item>
        <el-form-item label="端口" required>
          <el-input-number v-model="dsForm.port" :min="1" :max="65535" />
        </el-form-item>
        <el-form-item label="数据库" required>
          <el-input v-model="dsForm.database_name" />
        </el-form-item>
        <el-form-item label="用户名" required>
          <el-input v-model="dsForm.username" />
        </el-form-item>
        <el-form-item :label="dsForm.id ? '新密码' : '密码'" :required="!dsForm.id">
          <el-input v-model="dsForm.password" type="password" show-password
            :placeholder="dsForm.id ? '留空表示不修改' : ''" />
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

    <!-- 操作编辑对话框 -->
    <el-dialog v-model="opDialogVisible" :title="opForm.id ? '编辑操作' : '新建操作'" width="680px" append-to-body>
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
          <el-form-item label="SQL（只读）" required>
            <el-input v-model="opForm.sql_text" type="textarea" :rows="5"
              placeholder="仅允许 SELECT 语句，例如：&#10;SELECT id, name FROM users WHERE status = 1" />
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
              <el-input v-model="rule.var" placeholder="变量名（bank.xxx）" style="width: 180px" />
              <el-input v-model="rule.path" placeholder="JSONPath，如 $.rows[0].id" style="flex: 1" />
              <el-button size="small" text type="danger" @click="opForm.captureRules.splice(i, 1)">删除</el-button>
            </div>
            <el-button size="small" @click="opForm.captureRules.push({ var: '', path: '' })">
              <el-icon><plus /></el-icon>添加捕获
            </el-button>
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
    <el-dialog v-model="varDialogVisible" :title="varForm.id ? '编辑变量' : '新建变量'" width="480px" append-to-body>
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
  </el-drawer>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Plus } from '@element-plus/icons-vue'
import {
  createDataSource,
  createOperation,
  createVariable,
  deleteDataSource,
  deleteOperation,
  deleteVariable,
  listDataSources,
  listOperations,
  listVariables,
  runOperation,
  testDataSource,
  updateDataSource,
  updateOperation,
  updateVariable,
  type BankOperation,
  type BankVariable,
  type DataSource,
  type DataSourcePayload,
} from '@/api/bank'

const props = defineProps<{
  visible: boolean
  projectId: number
}>()

const emit = defineEmits<{
  (e: 'update:visible', v: boolean): void
  /** 任何资产变更后通知父级（例：前置步骤下拉需要刷新） */
  (e: 'changed'): void
}>()

const activeTab = ref('datasources')
const datasources = ref<DataSource[]>([])
const operations = ref<BankOperation[]>([])
const variables = ref<BankVariable[]>([])
const saving = ref(false)
const testingId = ref<number | null>(null)
const runningId = ref<number | null>(null)

async function reload() {
  const [ds, ops, vars] = await Promise.all([
    listDataSources(props.projectId),
    listOperations(props.projectId),
    listVariables(props.projectId),
  ])
  datasources.value = ds.data
  operations.value = ops.data
  variables.value = vars.data
}

function onOpen() {
  reload().catch(() => {/* axios 拦截器已提示 */})
}

// 组件用 v-if 挂载时抽屉已处于打开态，open 事件不会触发——挂载即加载
onMounted(() => {
  onOpen()
})

// ---- 数据源 ----
const dsDialogVisible = ref(false)
const dsForm = ref<Partial<DataSourcePayload> & { id?: number; password?: string }>({})

function openDsDialog(row?: DataSource) {
  dsForm.value = row
    ? { id: row.id, name: row.name, db_type: row.db_type, host: row.host, port: row.port,
        database_name: row.database_name, username: row.username, password: '', description: row.description }
    : { db_type: 'mysql', port: 3306, password: '' }
  dsDialogVisible.value = true
}

async function onSaveDs() {
  saving.value = true
  try {
    const f = dsForm.value
    if (f.id) {
      const payload = { ...f } as Record<string, unknown>
      if (!f.password) delete payload.password
      await updateDataSource(props.projectId, f.id, payload)
    } else {
      await createDataSource(props.projectId, f as Required<DataSourcePayload>)
    }
    ElMessage.success('数据源已保存')
    dsDialogVisible.value = false
    await reload()
    emit('changed')
  } finally {
    saving.value = false
  }
}

async function onDeleteDs(row: DataSource) {
  await ElMessageBox.confirm(`删除数据源「${row.name}」？引用它的查询操作也会失效。`, '删除确认', { type: 'warning' })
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

// ---- 操作 ----
const opDialogVisible = ref(false)
const opForm = ref<Partial<BankOperation> & { captureRules: { var: string; path: string }[]; httpHeadersText: string }>(
  { captureRules: [], httpHeadersText: '' } as never,
)

function openOpDialog(row?: BankOperation) {
  if (row) {
    opForm.value = {
      ...row,
      captureRules: (row.capture_rules || []).map((r) => ({ ...r })),
      httpHeadersText: row.http_headers ? JSON.stringify(row.http_headers) : '',
    }
  } else {
    opForm.value = {
      op_type: 'db_query',
      http_method: 'GET',
      timeout_ms: 5000,
      max_rows: 100,
      captureRules: [],
      httpHeadersText: '',
    } as never
  }
  opDialogVisible.value = true
}

async function onSaveOp() {
  saving.value = true
  try {
    const f = opForm.value as Partial<BankOperation> & {
      captureRules: { var: string; path: string }[]
      httpHeadersText: string
    }
    const captureRules = (f.captureRules || [])
      .filter((r) => r.var && r.path)
      .map((r) => ({ var: r.var.trim(), path: r.path.trim() }))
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
  await ElMessageBox.confirm(`删除操作「${row.name}」？已引用它的前置步骤会失效。`, '删除确认', { type: 'warning' })
  await deleteOperation(props.projectId, row.id)
  ElMessage.success('已删除')
  await reload()
  emit('changed')
}

const runResultVisible = ref(false)
const runResult = ref<{ result: unknown; capture: Record<string, unknown> } | null>(null)

async function onRunOp(row: BankOperation) {
  runningId.value = row.id
  try {
    const { data } = await runOperation(props.projectId, row.id)
    runResult.value = data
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
  await ElMessageBox.confirm(`删除变量「${row.name}」？模板里引用它的位置将取不到值。`, '删除确认', { type: 'warning' })
  await deleteVariable(props.projectId, row.id)
  ElMessage.success('已删除')
  await reload()
  emit('changed')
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
.db-section-title {
  font-size: 13px;
  font-weight: 600;
  margin: 10px 0 6px;
}
.db-pre {
  background: var(--el-fill-color-light);
  border-radius: 4px;
  padding: 10px;
  font-size: 12px;
  max-height: 320px;
  overflow: auto;
  margin: 0;
}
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
.db-capture-row {
  display: flex;
  gap: 6px;
  align-items: center;
}
</style>
