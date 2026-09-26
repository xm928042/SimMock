<!--
  接口级前后置步骤编辑区（前置/后置页签共用）。
  - steps 与父级 form.pre_steps/post_steps 为同一数组引用，原地变更（push/splice/字段赋值），
    与搬迁前写在 ApiDetailView 模板里的内联写法一致；保存仍由父级整 form 透传。
  - 每步独立超时（timeout_ms，缺省 10s）：不做整段预算，步骤之间不互相挤占时间。
-->
<template>
  <section class="ad-steps-pane">
    <div class="ad-steps-title">
      <span>{{ title }} ({{ (steps || []).length }}/10)</span>
      <span class="ad-steps-hint">{{ hint }}</span>
      <help-icon :tip="helpTip" anchor="data-bank" />
      <el-button
        v-if="canEdit"
        size="small"
        plain
        type="primary"
        class="ad-steps-bank-btn"
        @click="emit('manage-bank')"
      >
        <el-icon><Collection /></el-icon>管理数据银行
      </el-button>
    </div>
    <p class="ad-steps-desc">{{ desc }}</p>
    <div class="ad-steps-list">
      <div
        v-for="(step, i) in steps || []"
        :key="i"
        :class="['ad-steps-row', { 'ad-steps-row--drag-over': dragOverIdx === i && dragFromIdx !== null && dragFromIdx !== i }]"
        :draggable="canEdit"
        @dragstart="onDragStart($event, i)"
        @dragover.prevent="onDragOver(i)"
        @dragleave="onDragLeave"
        @drop.prevent="onDrop(i)"
        @dragend="onDragEnd"
      >
        <div class="ad-steps-row-main">
          <el-tooltip v-if="canEdit" content="拖动调顺序" placement="top">
            <span class="ad-steps-handle" @mousedown="armDrag"><el-icon><Rank /></el-icon></span>
          </el-tooltip>
          <span class="ad-steps-idx">{{ i + 1 }}</span>
          <el-select
            :model-value="step.op_id"
            size="small"
            filterable
            placeholder="选择数据银行操作"
            class="ad-steps-op"
            :disabled="!canEdit"
            @change="(id: number) => { step.op_id = id }"
          >
            <el-option v-for="op in bankOps" :key="op.id" :value="op.id"
              :label="`#${op.id} ${op.name}（${op.op_type === 'db_query' ? '数据库查询' : '接口请求'}）`" />
          </el-select>
          <el-tooltip v-if="canEdit && opById(step.op_id)" content="编辑这个操作" placement="top">
            <button type="button" class="ad-steps-opname" @click="emit('edit-op', step.op_id)">
              {{ opById(step.op_id)?.name }}
            </button>
          </el-tooltip>
          <span v-else class="ad-steps-opname ad-steps-opname--plain">
            {{ opById(step.op_id)?.name || `#${step.op_id}（已删除）` }}
          </span>
          <div class="ad-steps-timeout">
            <el-tooltip content="单步超时：这一步自己最多跑多久，默认 10 秒" placement="top">
              <span class="ad-steps-timeout-label">超时</span>
            </el-tooltip>
            <el-input-number
              :model-value="timeoutSeconds(step)"
              :min="MIN_TIMEOUT_S"
              :max="MAX_TIMEOUT_S"
              :step="0.5"
              :precision="1"
              size="small"
              controls-position="right"
              :disabled="!canEdit"
              @change="(v: number | undefined) => setTimeoutSeconds(step, v)"
            />
            <span class="ad-steps-timeout-unit">秒</span>
          </div>
          <!-- 只读访客：按钮禁用但保留，并用 tooltip 说明原因（同 WorkbenchView 工具栏的
               只读约定）。禁用 button 不派发鼠标事件，所以外层必须套 <span> 承载 tooltip。 -->
          <el-tooltip
            :content="step.required === false
              ? '失败继续：已开启'
              : (canEdit ? '失败继续：这一步失败时跳过（用兜底变量）而不是整单 500' : readonlyTip)"
            placement="top"
          >
            <span>
              <button
                type="button"
                class="ad-steps-iconbtn"
                :class="{ 'ad-steps-iconbtn--on': step.required === false }"
                :aria-pressed="step.required === false"
                :disabled="!canEdit"
                @click="toggleOptional(step)"
              ><el-icon><CircleCheck /></el-icon></button>
            </span>
          </el-tooltip>
          <el-tooltip :content="canEdit ? '移除这一步' : readonlyTip" placement="top">
            <span>
              <button
                type="button"
                class="ad-steps-iconbtn ad-steps-iconbtn--danger"
                :disabled="!canEdit"
                @click="(steps || []).splice(i, 1)"
              ><el-icon><Delete /></el-icon></button>
            </span>
          </el-tooltip>
        </div>
        <!-- 兜底变量只在「失败继续」打开时出现：它是失败继续能生效的前提，
             但常态摊在行里只是噪音（后端 required=false 时 bank.update(fallback)） -->
        <el-input
          v-if="step.required === false"
          :model-value="fallbackText(step)"
          type="textarea"
          :rows="2"
          placeholder="失败时用这些变量：每行一个，格式 变量=值"
          size="small"
          class="ad-steps-fallback"
          :disabled="!canEdit"
          @update:model-value="(t: string) => setFallbackText(step, t)"
        />
      </div>
      <div v-if="canEdit" class="ad-steps-actions">
        <el-button size="small" :disabled="!bankOps.length || (steps || []).length >= 10" @click="addStep">
          <el-icon><plus /></el-icon>添加步骤
        </el-button>
        <el-button
          v-if="!bankOps.length"
          size="small"
          type="primary"
          @click="emit('manage-bank')"
        >新建数据银行操作</el-button>
      </div>
      <div v-if="!(steps || []).length" class="ad-steps-empty">{{ emptyText }}</div>
      <div v-if="!bankOps.length" class="ad-steps-empty">暂无数据银行操作，先新建一个再添加步骤。</div>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { CircleCheck, Collection, Delete, Plus, Rank } from '@element-plus/icons-vue'
import type { ApiStep } from '@/api/apis'
import type { BankOperation } from '@/api/bank'
import HelpIcon from '@/components/common/HelpIcon.vue'

const MAX_API_STEPS = 10
/** 单步超时：缺省 10s；区间与后端一致（100ms ~ 30s），此处按 0.1s 精度展示 */
const DEFAULT_TIMEOUT_S = 10
const MIN_TIMEOUT_S = 0.1
const MAX_TIMEOUT_S = 30

const props = defineProps<{
  kind: 'pre' | 'post'
  /** 与父级 form.pre_steps/post_steps 同一引用，原地变更 */
  steps: ApiStep[] | null | undefined
  bankOps: BankOperation[]
  canEdit: boolean
}>()

/** manage-bank：开数据银行抽屉；edit-op：开抽屉并落在该操作的编辑弹窗 */
const emit = defineEmits<{
  (e: 'manage-bank'): void
  (e: 'edit-op', opId: number): void
}>()

const isPre = computed(() => props.kind === 'pre')
const title = computed(() => (isPre.value ? '前置步骤' : '后置步骤'))
const hint = computed(() => (isPre.value ? '按序执行，空则回落模板级' : '响应后执行，只写回项目变量'))
const desc = computed(() => (isPre.value
  ? '按顺序执行选中的数据银行操作，捕获的变量在模板里用 ${vars.bank.变量名} 引用。'
  : '响应渲染成功后按序执行，执行失败返回后置失败错误，详情见调用日志。'))
const helpTip = computed(() => (isPre.value ? '查看手册：前置步骤与数据银行' : '查看手册：后置步骤与数据银行'))
const emptyText = computed(() => (isPre.value ? '暂无前置步骤' : '暂无后置步骤'))

const opById = (id: number | undefined) =>
  (props.bankOps || []).find((o) => o.id === id)

/** 只读态下禁用按钮的说明（与 WorkbenchView 工具栏同一措辞） */
const readonlyTip = '公开项目仅成员可编辑，可到项目设置页申请加入'

function toggleOptional(step: ApiStep) {
  if (!props.canEdit) return
  step.required = step.required === false ? undefined : false
  // 关掉失败继续时一并清掉兜底变量：它只在 required=false 时被读，
  // 留着就成了永远不生效的死配置（下次勾上又悄悄回来，更难懂）
  if (step.required !== false && step.fallback) step.fallback = undefined
}

// ===== 拖拽调顺序（与响应模板列表同一套原生 DnD 模式）=====
// 行整体 draggable，但只有按住左侧手柄才允许起拖：否则在超时输入框里
// 拖选文本会被浏览器当成拖行。armDrag 置位，dragstart 里校验。
const dragFromIdx = ref<number | null>(null)
const dragOverIdx = ref<number | null>(null)
let dragArmed = false

function armDrag() {
  if (props.canEdit) dragArmed = true
}
function onDragStart(event: DragEvent, idx: number) {
  if (!dragArmed) {
    event.preventDefault()
    return
  }
  dragArmed = false
  dragFromIdx.value = idx
  if (event.dataTransfer) {
    event.dataTransfer.effectAllowed = 'move'
    // Firefox 要求必须 setData 才会启动拖拽
    event.dataTransfer.setData('text/plain', String(idx))
  }
}
function onDragOver(idx: number) {
  if (dragFromIdx.value === null || dragFromIdx.value === idx) {
    dragOverIdx.value = null
    return
  }
  dragOverIdx.value = idx
}
function onDragLeave() {
  dragOverIdx.value = null
}
function onDrop(toIdx: number) {
  const fromIdx = dragFromIdx.value
  dragOverIdx.value = null
  if (fromIdx === null || fromIdx === toIdx) return
  const list = props.steps
  if (!Array.isArray(list) || !props.canEdit) return
  const next = [...list]
  const [moved] = next.splice(fromIdx, 1)
  next.splice(toIdx, 0, moved)
  // props.steps 是父级 form.pre_steps/post_steps 的同一引用，原地替换
  // 数组内容（splice 搬移）以保持引用不变，父级保存时能透传新顺序
  list.splice(0, list.length, ...next)
}
function onDragEnd() {
  dragFromIdx.value = null
  dragOverIdx.value = null
  dragArmed = false
}

/** 展示用（秒）：缺省/脏值回落 10s，夹到后端区间，与 resolve_step_timeout_ms 同口径 */
function timeoutSeconds(step: ApiStep): number {
  const ms = step.timeout_ms
  if (typeof ms !== 'number' || !Number.isFinite(ms) || ms <= 0) return DEFAULT_TIMEOUT_S
  return clampSeconds(ms / 1000)
}
function setTimeoutSeconds(step: ApiStep, v: number | undefined) {
  const s = typeof v === 'number' && Number.isFinite(v) ? v : DEFAULT_TIMEOUT_S
  step.timeout_ms = Math.round(clampSeconds(s) * 1000)
}
/** 夹到 [0.1, 30] 秒，保留 0.1s 精度（避免浮点尾数进 JSON） */
function clampSeconds(s: number): number {
  return Math.min(MAX_TIMEOUT_S, Math.max(MIN_TIMEOUT_S, Math.round(s * 10) / 10))
}

function addStep() {
  const list = props.steps
  if (!props.canEdit || !Array.isArray(list)) return
  if ((props.bankOps || []).length === 0 || list.length >= MAX_API_STEPS) return
  const id = props.bankOps[0]?.id
  if (!Number.isInteger(id) || (id as number) <= 0) return
  list.push({ op_id: id as number, timeout_ms: DEFAULT_TIMEOUT_S * 1000 })
}

/** fallback 双向：Record 转“变量=值”行文本展示，输入解析回 Record */
function fallbackText(step: ApiStep): string {
  const fb = step.fallback
  if (!fb || typeof fb !== 'object') return ''
  return Object.entries(fb).map(([k, v]) => `${k}=${v ?? ''}`).join('\n')
}
function setFallbackText(step: ApiStep, text: string) {
  const out: Record<string, string> = {}
  for (const line of String(text || '').split('\n')) {
    const t = line.trim()
    if (!t) continue
    const eq = t.indexOf('=')
    if (eq <= 0) continue
    const k = t.slice(0, eq).trim()
    if (k) out[k] = t.slice(eq + 1).trim()
  }
  step.fallback = Object.keys(out).length ? out : undefined
}
</script>

<style scoped>
.ad-steps-title {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  font-weight: 600;
  color: #303133;
}
.ad-steps-hint {
  font-weight: normal;
  font-size: 12px;
  color: #909399;
}
/* 「管理数据银行」靠右：标题行左半是只读说明，右半留给动作 */
.ad-steps-bank-btn { margin-left: auto; }
.ad-steps-desc {
  font-size: 12px;
  color: #909399;
  line-height: 1.6;
  margin: 0 0 8px;
}
.ad-steps-list {
  margin-top: 6px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
/* 每步一个浅底行：拖拽/图标操作都收在行内，兜底输入（开启失败继续时）占第二行 */
.ad-steps-row {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 6px 8px;
  border: 1px solid var(--mp-color-border-light, #eef0f3);
  border-radius: 4px;
  background: #fafbfc;
}
.ad-steps-row--drag-over {
  border-color: var(--mp-color-primary, #409eff);
  background: var(--mp-color-primary-soft, #ecf5ff);
}
.ad-steps-row-main {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.ad-steps-handle {
  cursor: grab;
  color: #c0c4cc;
  display: inline-flex;
  align-items: center;
  flex: 0 0 auto;
}
.ad-steps-handle:active { cursor: grabbing; }
.ad-steps-op { flex: 1 1 200px; min-width: 160px; }
/* 操作名：可点时是链接态，悬停有下划线；只读时退化为静态文本 */
.ad-steps-opname {
  border: 0;
  background: none;
  padding: 0;
  font-size: 13px;
  color: var(--mp-color-primary, #409eff);
  cursor: pointer;
  text-align: left;
  max-width: 160px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.ad-steps-opname:hover { text-decoration: underline; }
.ad-steps-opname--plain {
  color: #606266;
  cursor: default;
}
.ad-steps-opname--plain:hover { text-decoration: none; }
/* 图标按钮：替代原先的「失败继续」勾选框与「移除」文字按钮 */
.ad-steps-iconbtn {
  border: 1px solid var(--mp-color-border-light, #eef0f3);
  background: #fff;
  border-radius: 4px;
  width: 26px;
  height: 26px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  color: #909399;
  cursor: pointer;
  flex: 0 0 auto;
}
.ad-steps-iconbtn:disabled {
  cursor: not-allowed;
  opacity: 0.5;
  background: #f5f7fa;
}
.ad-steps-iconbtn:not(:disabled):hover { color: var(--mp-color-primary, #409eff); border-color: var(--mp-color-primary, #409eff); }
.ad-steps-iconbtn--on {
  color: #fff;
  background: var(--mp-color-primary, #409eff);
  border-color: var(--mp-color-primary, #409eff);
}
.ad-steps-iconbtn--danger:not(:disabled):hover { color: #f56c6c; border-color: #f56c6c; }
/* 单步超时：标签 + 数字输入 + 单位，横向紧凑排布 */
.ad-steps-timeout {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  flex: 0 0 auto;
}
.ad-steps-timeout-label,
.ad-steps-timeout-unit {
  font-size: 12px;
  color: #909399;
  white-space: nowrap;
}
.ad-steps-timeout :deep(.el-input-number) { width: 84px; }
.ad-steps-idx {
  width: 20px;
  height: 20px;
  border-radius: 50%;
  background: var(--mp-color-primary-soft, #ecf5ff);
  color: var(--mp-color-primary, #409eff);
  font-size: 12px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex: 0 0 auto;
}
.ad-steps-fallback { width: 100%; }
.ad-steps-fallback :deep(textarea) {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12px;
}
.ad-steps-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.ad-steps-empty {
  font-size: 12px;
  line-height: 1.6;
  color: var(--el-text-color-secondary);
}
</style>
