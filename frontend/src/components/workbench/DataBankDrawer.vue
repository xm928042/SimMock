<!--
  数据银行抽屉：操作资产 / 变量 两位一体管理（数据源与 AI 配置已平移到项目设置）。

  数据银行 = Postman 变量管理器的增强版（2026-08-29 产品裁决 B12）：
  - 操作：db_query（只读 SELECT）/ http_request，配置 JSONPath 捕获规则，
    试运行可直接调试并预览捕获出的银行变量
  - 变量：全局变量（项目内），页面层用 global.变量名 引用（模板渲染层后续统一，
    当前仍兼容 ${vars.project.xxx}）；「接口变量」子面板本期为骨架占位，底层由另一个 agent 落地
  - 「编辑操作」弹窗是独立组件 BankOpDialog（前后置步骤行的 ✏️ 复用同一份
    表单，且不要连带开抽屉，见该组件头注）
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
    <el-tabs ref="tabsRef" v-model="activeTab">
      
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
        <!-- 操作查询栏（2026-10-12）：操作后续会越来越多，加名称/类型筛选。
             list_operations 无筛选参数、返回全量，故在此前端 computed 过滤。 -->
        <div class="db-filter">
          <el-input
            v-model="opKeyword"
            placeholder="搜索名称 / SQL / URL"
            clearable
            size="small"
            class="db-filter-kw"
          />
          <el-select v-model="opTypeFilter" placeholder="全部类型" clearable size="small" class="db-filter-type">
            <el-option label="数据库查询" value="db_query" />
            <el-option label="接口请求" value="http_request" />
          </el-select>
        </div>
        <el-table ref="tableRef" :data="filteredOperations" size="small" border>
          <el-table-column prop="name" label="名称" min-width="120" resizable />
          <el-table-column label="类型" width="110" resizable>
            <template #default="{ row }">
              <el-tag size="small" :type="row.op_type === 'db_query' ? 'success' : 'warning'">
                {{ row.op_type === 'db_query' ? '数据库查询' : '接口请求' }}
              </el-tag>
              <el-tag v-if="row.is_write" size="small" type="danger">写</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="目标" min-width="200" show-overflow-tooltip resizable>
            <template #default="{ row }">{{ row.op_type === 'db_query' ? row.sql_text : row.http_url }}</template>
          </el-table-column>
          <el-table-column label="捕获" width="70" resizable>
            <template #default="{ row }">{{ (row.capture_rules || []).length }} 项</template>
          </el-table-column>
          <!-- 备注（2026-10-10 用户要求补列）：编辑弹窗里一直有这一栏，列表上看不到
               ＝「写了备注却以为没存」。列位与变量表一致（倒数第二列、操作列之前），
               两张表同一个位置放同一语义，扫读时不用重新找。show-overflow-tooltip：
               备注最长 500 字，截断但悬浮能看全，不把表撑宽。 -->
          <el-table-column prop="description" label="备注" min-width="160" show-overflow-tooltip resizable />
          <el-table-column label="操作" width="150" fixed="right" align="center" resizable>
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
              <span v-if="!Object.keys(runResult.capture || {}).length" class="db-hint">（无新增变量或全部未命中）</span>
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
          <span class="db-hint">
            全局变量用 global.变量名 引用（模板渲染层后续统一，当前仍兼容 ${vars.project.xxx}）。
          </span>
        </div>
        <!-- 变量按作用域分两级（2026-10-12）：全局（项目内，scope=project）/
             接口（绑定具体接口，scope=interface）。各自带查询栏。 -->
        <el-tabs v-model="varSubTab" class="db-subtabs">
          <!-- 全局变量：现有 bank_variables，前端筛（抽屉已全量拉取，与操作 Tab 口径一致） -->
          <el-tab-pane label="全局变量" name="global">
            <div class="db-filter">
              <el-input v-model="varKeyword" placeholder="搜索变量名" clearable size="small" class="db-filter-kw" />
              <el-select v-model="varSourceFilter" placeholder="全部来源" clearable size="small" class="db-filter-type">
                <el-option v-for="o in varSourceOptions" :key="o" :label="o" :value="o" />
              </el-select>
            </div>
            <el-table :data="filteredVariables" size="small" border>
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

          <!-- 接口变量：本期骨架占位（底层由另一个 agent 落地，见 bank.ts listInterfaceVariables）。
               查询栏照搭（满足「都带查询」），作用于 stub 返回的空数据；对接后自动生效。 -->
          <el-tab-pane label="接口变量" name="interface">
            <div class="db-filter">
              <el-input v-model="ifaceKeyword" placeholder="搜索变量名" clearable size="small" class="db-filter-kw" />
              <el-select v-model="ifaceApiFilter" placeholder="全部接口" clearable size="small" class="db-filter-type">
                <!-- 底层未就绪：接口下拉暂无数据源，对接后填充 -->
              </el-select>
            </div>
            <el-table :data="filteredInterfaceVars" size="small" border>
              <el-table-column label="接口" min-width="120" show-overflow-tooltip>
                <template #default="{ row }">{{ row.api_name || `#${row.api_id}` }}</template>
              </el-table-column>
              <el-table-column prop="name" label="变量名" min-width="140" />
              <el-table-column prop="value" label="值" min-width="200" show-overflow-tooltip />
              <el-table-column prop="description" label="备注" min-width="160" show-overflow-tooltip />
              <template #empty>
                <div class="db-iface-empty">接口级变量按接口维护，此处汇总查看；底层能力接入中，暂为空。</div>
              </template>
            </el-table>
          </el-tab-pane>
        </el-tabs>
      </el-tab-pane>

          </el-tabs>

    
    <!-- 操作编辑弹窗：独立组件，抽屉与前后置步骤行共用（见 BankOpDialog 头注）。
         常驻挂载、不用 v-if：v-if 会把已填一半的表单连同生成中的 AI 任务一起丢掉。
         2026-09-29：不再传 lastRun —— 弹窗里变量行的求值样例改成**自动取自本弹窗
         自己的试运行结果**（preview 端点），「跨操作串味」这个隐患从根上没了。 -->
    <bank-op-dialog
      v-model="opDialogVisible"
      :project-id="props.projectId"
      :readonly="readonly"
      :op="opDialogTarget"
      @saved="onOpSaved"
    />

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
  </el-drawer>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { approveOperationRun } from '@/utils/bankWriteGuard'
import { confirmAction } from '@/utils/confirm'
import { Delete, Edit, Plus, VideoPlay } from '@element-plus/icons-vue'
import {
  MAX_PAGE_SIZE,
  createVariable,
  deleteOperation,
  deleteVariable,
  listInterfaceVariables,
  listOperations,
  listVariables,
  getBankUsage,
  runOperation,
  updateVariable,
  type BankOperation,
  type BankUsage,
  type BankVariable,
  type InterfaceVariable,
  type OperationRunResult,
} from '@/api/bank'
import BankOpDialog from './BankOpDialog.vue'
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
/** 抽屉内容容器：宽度随抽屉（size=64%）变，列宽拖拽后要能重新收缩 */
const tabsRef = ref<HTMLElement>()
const tableRef = ref<any>(null)
useTableColumnResize(tabsRef, tableRef)
const operations = ref<BankOperation[]>([])
const variables = ref<BankVariable[]>([])
const saving = ref(false)
const testingId = ref<number | null>(null)
const runningId = ref<number | null>(null)

// ---- 查询栏筛选（2026-10-12：操作/变量后续会越来越多，加前端筛选）----
// 操作：list_operations 无筛选参数、返回全量 → 前端 computed 过滤
const opKeyword = ref('')
const opTypeFilter = ref<'db_query' | 'http_request' | ''>('')
const filteredOperations = computed(() => {
  const kw = opKeyword.value.trim().toLowerCase()
  const ty = opTypeFilter.value
  if (!kw && !ty) return operations.value
  return operations.value.filter((op) => {
    if (ty && op.op_type !== ty) return false
    if (kw) {
      const hay = `${op.name || ''} ${op.sql_text || ''} ${op.http_url || ''}`.toLowerCase()
      if (!hay.includes(kw)) return false
    }
    return true
  })
})

// 变量：全局 / 接口 两个子列表
const varSubTab = ref('global')
// 全局变量筛选（前端，抽屉已全量拉取）
const varKeyword = ref('')
const varSourceFilter = ref('')
// source 选项从全量变量 distinct 而来（与后端 list_variable_sources 同源，省一次请求）
const varSourceOptions = computed(() => {
  const set = new Set<string>()
  for (const v of variables.value) if (v.source) set.add(v.source)
  return [...set]
})
const filteredVariables = computed(() => {
  const kw = varKeyword.value.trim().toLowerCase()
  const src = varSourceFilter.value
  if (!kw && !src) return variables.value
  return variables.value.filter((v) => {
    if (kw && !v.name.toLowerCase().includes(kw)) return false
    if (src && v.source !== src) return false
    return true
  })
})

// 接口变量：本期 stub 恒空（底层由另一个 agent 落地，见 bank.ts listInterfaceVariables）。
// 查询栏 UI 照搭，对接后 reloadInterfaceVars 拉到真实数据即自动渲染、页面无需再改。
const ifaceKeyword = ref('')
const ifaceApiFilter = ref<number | ''>('')
const interfaceVars = ref<InterfaceVariable[]>([])
const filteredInterfaceVars = computed(() => {
  const kw = ifaceKeyword.value.trim().toLowerCase()
  const api = ifaceApiFilter.value
  if (!kw && !api) return interfaceVars.value
  return interfaceVars.value.filter((v) => {
    if (api && v.api_id !== api) return false
    if (kw && !v.name.toLowerCase().includes(kw)) return false
    return true
  })
})
async function reloadInterfaceVars() {
  try {
    const { data } = await listInterfaceVariables(props.projectId, {
      keyword: ifaceKeyword.value || undefined,
      apiId: ifaceApiFilter.value || undefined,
    })
    interfaceVars.value = data.items
  } catch {
    interfaceVars.value = []
  }
}

async function reload() {
  const [ops, vars] = await Promise.all([
    listOperations(props.projectId),
    // 列表端点已分页（2026-10-10），取响应信封里的 items；page_size 顶到后端上界
    // 200 —— 抽屉这个 Tab 不分页，它要的是「本项目全部变量」，而变量是人工维护的
    // 项目级数据（几十上百条到头），200 条足够；再多的走「全局变量」页翻页。
    listVariables(props.projectId, { pageSize: MAX_PAGE_SIZE }),
  ])
  operations.value = ops.data
  variables.value = vars.data.items
  try {
    usage.value = (await getBankUsage(props.projectId)).data
  } catch { /* 看板失败不挡主列表 */ }
  // 接口变量底层未就绪（stub 恒空）；不 await、不阻塞主列表，失败静默
  reloadInterfaceVars()
}
/** REQ-049：引用计数（操作被哪些模板引用 / 变量被引用次数） */
const usage = ref<BankUsage | null>(null)
function varUseCount(name: string): number {
  return usage.value?.variables.find((v) => v.name === name)?.used_by_count || 0
}

function onOpen() {
  reload().catch(() => {/* axios 拦截器已提示 */})
}

// 组件用 v-if 挂载时抽屉已处于打开态，open 事件不会触发——挂载即加载
onMounted(() => {
  onOpen()
})

// ---- 操作 ----
const opDialogVisible = ref(false)
/** 弹窗要编辑的行；null = 新建（新建/编辑走同一个弹窗，靠它区分标题与提交） */
const opDialogTarget = ref<BankOperation | null>(null)

function openOpDialog(row?: BankOperation) {
  if (props.readonly) return
  opDialogTarget.value = row || null
  opDialogVisible.value = true
}

/** 保存成功后由弹窗抛出：刷新列表并通知父级（步骤下拉要跟着变） */
function onOpSaved() {
  reload().catch(() => {/* 拦截器已提示 */})
  emit('changed')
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
const runResult = ref<OperationRunResult | null>(null)
/** 展示用视图模型：kind/status/body/truncated 由 stepTestFormat 统一判定
 *  （与前后置步骤的步骤预览同一条代码路径，响应体分形逻辑不允许两处各写一遍） */
const runResultView = ref<StepTestResult | null>(null)

/** 试运行前先过统一入口：参数化操作采集 ctx → 写操作再过红框闸门 */
// 采集 ctx 与红框闸门都抽到 utils/bankWriteGuard，与前后置步骤的
// 「试运行这一步」共用同一份实现（破坏性路径不允许两处各写一遍）


async function onRunOp(row: BankOperation) {
  const approval = await approveOperationRun(props.projectId, row)
  if (!approval) return
  runningId.value = row.id
  const t0 = performance.now()
  try {
    const { data } = await runOperation(props.projectId, row.id, approval.requestCtx)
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

</script>

<style scoped>
.db-toolbar {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 10px;
}
/* 查询栏：抽屉内紧凑一行（不套 .mp-* 全屏骨架，那是五页专用）。
   关键词输入占主要宽度、类型/来源下拉定宽。 */
.db-filter {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
}
.db-filter-kw {
  flex: 1;
  min-width: 0;
  max-width: 320px;
}
.db-filter-type {
  width: 140px;
}
/* 变量二级 Tab（全局/接口）：压扁头部下边距，让查询栏与表格更贴近 */
.db-subtabs :deep(.el-tabs__header) {
  margin-bottom: 10px;
}
.db-iface-empty {
  padding: 24px 0;
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
.db-hint {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
.db-empty {
  font-size: 12px;
  color: var(--el-text-color-placeholder);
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
