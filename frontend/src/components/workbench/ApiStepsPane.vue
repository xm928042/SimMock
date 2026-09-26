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
        @mousedown="onRowMouseDown"
        @dragstart="onDragStart($event, i)"
        @dragover.prevent="onDragOver(i)"
        @dragleave="onDragLeave"
        @drop.prevent="onDrop(i)"
        @dragend="onDragEnd"
      >
        <div class="ad-steps-row-main">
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
              :label="`#${op.id} ${op.name} · ${op.op_type === 'db_query' ? '数据库查询' : '接口请求'}`" />
          </el-select>
          <el-tooltip v-if="canEdit && opById(step.op_id)" content="编辑这个操作" placement="top">
            <span>
              <button
                type="button"
                class="ad-steps-iconbtn"
                :disabled="!canEdit"
                @click="emit('edit-op', step.op_id)"
              ><el-icon><Edit /></el-icon></button>
            </span>
          </el-tooltip>
          <el-tooltip v-else-if="!opById(step.op_id)" :content="`操作 #${step.op_id} 已被删除，请重新选择`" placement="top">
            <span class="ad-steps-opname ad-steps-opname--plain ad-steps-opname--missing">
              #{{ step.op_id }} 已删除
            </span>
          </el-tooltip>
          <div class="ad-steps-tail">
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
            <el-tooltip content="试运行这一步，结果显示在下方预览" placement="top">
              <span>
                <button
                  type="button"
                  class="ad-steps-iconbtn"
                  :class="{ 'ad-steps-iconbtn--busy': testingStepIdx === i }"
                  :disabled="!canEdit"
                  @click="emit('test-step', step.op_id, i)"
                ><el-icon><VideoPlay /></el-icon></button>
              </span>
            </el-tooltip>
            <!-- 开启态用实心图标 + 不挂 tooltip：
                 ① 细线条 CircleCheck 在 26px 按钮里是白描边，缩放一糊就看不见，
                    实心图标在蓝底上是整块白，任何缩放下都清楚；
                 ② tooltip 弹在按钮正上方会压住图标，而填充蓝底本身已自明。 -->
            <el-tooltip
              v-if="step.required !== false"
              :content="canEdit ? '失败继续：这一步失败时跳过（用兜底变量）而不是整单 500' : readonlyTip"
              placement="top"
            >
              <span>
                <button
                  type="button"
                  class="ad-steps-iconbtn"
                  :disabled="!canEdit"
                  :aria-pressed="false"
                  @click="toggleOptional(step)"
                ><el-icon><CircleCheck /></el-icon></button>
              </span>
            </el-tooltip>
            <button
              v-else
              type="button"
              class="ad-steps-iconbtn ad-steps-iconbtn--on"
              :disabled="!canEdit"
              :aria-pressed="true"
              title="已开启失败继续，点一下关闭"
              @click="toggleOptional(step)"
            ><el-icon><CircleCheckFilled /></el-icon></button>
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
        </div>
        <!-- 兜底变量只在「失败继续」打开时出现：它是失败继续能生效的前提，
             但常态摊在行里只是噪音（后端 required=false 时 bank.update(fallback)） -->
        <FallbackKvList
          v-if="step.required === false"
          class="ad-steps-fallback"
          :model-value="step.fallback"
          :disabled="!canEdit"
          @update:model-value="(v: Record<string, unknown> | undefined) => { step.fallback = v }"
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

    <!-- 公共试运行预览：所有步骤的结果攒在这一块（按步号分块），不弹窗。
         视觉与响应模板的预览一致：深色 code 块 + 可折叠。 -->
    <section class="ad-steps-preview">
      <button
        type="button"
        class="ad-steps-preview-toggle"
        :aria-expanded="!previewCollapsed"
        @click="previewCollapsed = !previewCollapsed"
      >
        <el-icon class="ad-steps-caret" :class="{ 'is-folded': previewCollapsed }"><ArrowRight /></el-icon>
        <span>步骤预览</span>
        <span v-if="results.length" class="ad-steps-preview-count">{{ results.length }}</span>
        <span class="ad-steps-preview-fold">{{ previewCollapsed ? '展开' : '折叠' }}</span>
      </button>
      <div v-show="!previewCollapsed" class="ad-steps-preview-body">
        <p v-if="!results.length" class="ad-steps-preview-hint">点步骤上的 ▷ 试运行，结果按步骤显示在这里。</p>
        <div v-for="r in results" :key="r.stepIdx" class="ad-steps-preview-item">
          <div class="ad-steps-preview-head">
            <span class="ad-steps-preview-step">第 {{ r.stepIdx + 1 }} 步</span>
            <span class="ad-steps-preview-op">{{ r.opName }}</span>
            <span class="ad-steps-preview-status" :class="r.ok ? 'is-ok' : 'is-fail'">{{ r.ok ? '成功' : '失败' }}</span>
            <!-- 失败时 status 已被徽标表达，这里不再重复一遍（曾出现两个「失败」） -->
            <span v-if="r.ok" class="ad-steps-preview-kind">{{ r.status }}</span>
            <span class="ad-steps-preview-ms">{{ r.ms }}ms</span>
          </div>
          <!-- highlightBody 先 escapeHtml 再套自己的 span，外部响应体经它处理后
               用 v-html 渲染是安全的（与响应模板预览同一套着色） -->
          <pre class="ad-steps-preview-json" v-html="highlightBody(r.body)" />
          <p v-if="r.truncated" class="ad-steps-preview-truncated">响应体过长，预览只显示前 200KB</p>
        </div>
      </div>
    </section>
  </section>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { ArrowRight, CircleCheck, CircleCheckFilled, Collection, Delete, Edit, Plus, VideoPlay } from '@element-plus/icons-vue'
import type { ApiStep } from '@/api/apis'
import type { BankOperation } from '@/api/bank'
import HelpIcon from '@/components/common/HelpIcon.vue'
import FallbackKvList from './FallbackKvList.vue'

const MAX_API_STEPS = 10
/** 单步超时：缺省 10s；区间与后端一致（100ms ~ 30s），此处按 0.1s 精度展示 */
const DEFAULT_TIMEOUT_S = 10
const MIN_TIMEOUT_S = 0.1
const MAX_TIMEOUT_S = 30

/** 一步的试运行结果：由父组件跑完后回填；本组件只负责按步号分块展示。
 *  形态与判定见 utils/stepTestFormat（db 走 JSON，http 按 XML/HTML/text 分形）。 */
import type { StepTestResult } from '@/utils/stepTestFormat'
import { highlightBody } from '@/utils/highlight'

const props = defineProps<{
  kind: 'pre' | 'post'
  /** 与父级 form.pre_steps/post_steps 同一引用，原地变更 */
  steps: ApiStep[] | null | undefined
  bankOps: BankOperation[]
  canEdit: boolean
  /** 公共预览里的结果（父组件持有，跑一次写一条） */
  results?: StepTestResult[]
  /** 正在试运行的步号：该行的 ▷ 转圈，防重复点 */
  testingStepIdx?: number | null
}>()

/** manage-bank：开数据银行抽屉；edit-op：开抽屉并落在该操作的编辑弹窗；
 *  test-step：试运行第 idx 步引用的操作（真实执行由父组件做，它有 projectId） */
const emit = defineEmits<{
  (e: 'manage-bank'): void
  (e: 'edit-op', opId: number): void
  (e: 'test-step', opId: number, stepIdx: number): void
}>()

/** 预览默认展开：跑完就能看见结果；用户可随手折叠 */
const previewCollapsed = ref(false)
const results = computed(() => props.results || [])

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
// 整行 draggable（无单独手柄）。但行内有输入框/下拉/按钮，在这些控件上
// 按下拖动是「选文本」或「点控件」，不能被当成拖行——所以在 mousedown
// 记下起点，dragstart 时若起点落在交互控件内就取消本次拖拽。
const dragFromIdx = ref<number | null>(null)
const dragOverIdx = ref<number | null>(null)
/** 交互控件选择器：命中则本次按下不允许起拖 */
const NO_DRAG_SEL = 'input, textarea, button, .el-select, .el-input-number, .el-tooltip__trigger'

function onRowMouseDown(e: MouseEvent) {
  const t = e.target as HTMLElement | null
  dragArmed = !!(t && !t.closest(NO_DRAG_SEL))
}
let dragArmed = false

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

/** fallback 双向已移到 FallbackKvList（列表式 key/value 编辑） */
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
.ad-steps-op { flex: 0 1 240px; min-width: 120px; }
/* 右侧动作组：超时 + 三个图标按钮。整体是一个 flex 单元，窄容器下
   整组换行到第二行，不会把操作名挤没（窗口化/侧栏收起时都靠这个） */
.ad-steps-tail {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex: 0 0 auto;
  margin-left: auto;
}
/* 操作名不再单独显示：下拉里已经是「#id 名称 · 类型」，再挂一个同名链接
   等于同一个名字出现两次（用户反馈「看不懂为什么要这些」）。
   这里只保留「操作已删除」的异常态提示。 */
.ad-steps-opname--plain {
  color: #909399;
  font-size: 12px;
  flex: 0 1 auto;
  min-width: 0;
}
.ad-steps-opname--missing { color: #e6a23c; }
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
/* 试运行中：转圈提示（与抽屉里 runningId 的 loading 态一致） */
.ad-steps-iconbtn--busy { color: var(--mp-color-primary, #409eff); }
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

/* ===== 公共试运行预览（深色 code 块 + 折叠，与响应模板预览同一套观感）===== */
.ad-steps-preview {
  margin-top: 8px;
  background: #1e1e1e;
  border: 1px solid #3e3e3e;
  border-radius: 8px;
  padding: 8px 10px;
  color: #d4d4d4;
}
/* 折叠开关做得显眼：整行可点、带 hover 底色、箭头会转 90°。
   之前是 12px 浅蓝小字 + ▸/▾ 字符，太弱，看着不像能点。 */
.ad-steps-preview-toggle {
  background: none;
  border: 0;
  color: #9cdcfe;
  cursor: pointer;
  font-size: 13px;
  padding: 4px 6px;
  margin: -4px -6px;
  border-radius: 4px;
  display: flex;
  align-items: center;
  gap: 6px;
  width: 100%;
  text-align: left;
}
.ad-steps-preview-toggle:hover { background: #2a2a2a; }
.ad-steps-caret { transition: transform 0.15s ease; }
.ad-steps-caret.is-folded { transform: rotate(0deg); }
.ad-steps-caret:not(.is-folded) { transform: rotate(90deg); }
.ad-steps-preview-fold {
  margin-left: auto;
  font-size: 12px;
  color: #8b949e;
}
.ad-steps-preview-count {
  background: #3e3e3e;
  border-radius: 8px;
  padding: 0 6px;
  font-size: 11px;
  color: #d4d4d4;
}
.ad-steps-preview-body { margin-top: 8px; }
.ad-steps-preview-hint {
  margin: 0;
  font-size: 12px;
  color: #8b949e;
}
.ad-steps-preview-item {
  border-top: 1px solid #3e3e3e;
  padding-top: 8px;
  margin-top: 8px;
}
.ad-steps-preview-item:first-child { border-top: 0; padding-top: 0; margin-top: 0; }
.ad-steps-preview-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 12px;
}
.ad-steps-preview-step { color: #9cdcfe; }
.ad-steps-preview-op { color: #d4d4d4; }
.ad-steps-preview-status.is-ok { color: #7ee787; }
.ad-steps-preview-status.is-fail { color: #ff7b72; }
.ad-steps-preview-ms { color: #8b949e; margin-left: auto; }
.ad-steps-preview-kind { color: #8b949e; }
.ad-steps-preview-truncated {
  margin: 4px 0 0;
  font-size: 11px;
  color: #d29922;
}
.ad-steps-preview-json {
  margin: 6px 0 0;
  padding: 8px;
  background: #161616;
  border: 1px solid #2d2d2d;
  border-radius: 6px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12px;
  line-height: 1.5;
  color: #d4d4d4;
  max-height: 320px;
  overflow: auto;
  white-space: pre-wrap;
  word-break: break-all;
}
/* highlightBody 注入的 span 没有 scoped 属性，配色得在这里补一份
   （与 JsonTreeView 同款 Postman 配色；那边是 scoped + :deep，跨组件不生效） */
.ad-steps-preview-json :deep(.jk-key) { color: #9cdcfe; }
.ad-steps-preview-json :deep(.jk-str) { color: #ce9178; }
.ad-steps-preview-json :deep(.jk-num) { color: #b5cea8; }
.ad-steps-preview-json :deep(.jk-bool) { color: #569cd6; }
.ad-steps-preview-json :deep(.xk-tag) { color: #569cd6; }
.ad-steps-preview-json :deep(.xk-attr) { color: #9cdcfe; }
.ad-steps-preview-json :deep(.xk-val) { color: #ce9178; }
.ad-steps-preview-json :deep(.xk-cmt) { color: #6a9955; font-style: italic; }
.ad-steps-preview-json :deep(.xk-punc) { color: #808080; }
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
