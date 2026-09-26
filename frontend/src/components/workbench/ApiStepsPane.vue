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
      <div v-for="(step, i) in steps || []" :key="i" class="ad-steps-row">
        <span class="ad-steps-idx">{{ i + 1 }}</span>
        <el-select :model-value="step.op_id" size="small" placeholder="选择数据银行操作" class="ad-steps-op" :disabled="!canEdit"
          @change="(id: number) => { step.op_id = id }">
          <el-option v-for="op in bankOps" :key="op.id" :value="op.id"
            :label="`#${op.id} ${op.name}（${op.op_type === 'db_query' ? '数据库查询' : '接口请求'}）`" />
        </el-select>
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
        <el-tooltip content="失败继续：该步骤失败时跳过（用兜底变量）而不是整单 500" placement="top">
          <el-checkbox
            :model-value="step.required === false"
            :disabled="!canEdit"
            size="small"
            class="ad-steps-optional"
            @change="(v: boolean) => { step.required = v ? false : undefined }"
          >失败继续</el-checkbox>
        </el-tooltip>
        <el-button v-if="canEdit" size="small" text type="danger" @click="(steps || []).splice(i, 1)">移除</el-button>
        <el-input
          :model-value="fallbackText(step)"
          type="textarea"
          :rows="2"
          placeholder="变量=值，每行一个"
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
import { computed } from 'vue'
import { Collection, Plus } from '@element-plus/icons-vue'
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

/** 点「管理数据银行」/「新建数据银行操作」：抽屉由 ExampleEditor 持有（它有 projectId） */
const emit = defineEmits<{ (e: 'manage-bank'): void }>()

const isPre = computed(() => props.kind === 'pre')
const title = computed(() => (isPre.value ? '前置步骤' : '后置步骤'))
const hint = computed(() => (isPre.value ? '按序执行，空则回落模板级' : '响应后执行，只写回项目变量'))
const desc = computed(() => (isPre.value
  ? '按顺序执行选中的数据银行操作，捕获的变量在模板里用 ${vars.bank.变量名} 引用。'
  : '响应渲染成功后按序执行，执行失败返回后置失败错误，详情见调用日志。'))
const helpTip = computed(() => (isPre.value ? '查看手册：前置步骤与数据银行' : '查看手册：后置步骤与数据银行'))
const emptyText = computed(() => (isPre.value ? '暂无前置步骤' : '暂无后置步骤'))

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
  gap: 8px;
}
.ad-steps-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.ad-steps-op { flex: 1 1 220px; min-width: 180px; }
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
.ad-steps-fallback { flex: 1 1 100%; }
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
