<!--
  接口级前后置步骤编辑区（前置/后置页签共用）。
  - steps 与父级 form.pre_steps/post_steps 为同一数组引用，原地变更（push/splice/字段赋值），
    与搬迁前写在 ApiDetailView 模板里的内联写法一致；保存仍由父级整 form 透传。
  - bankOps/canEdit 由调用方传入；预算在本组件内按 bankOps 计。
-->
<template>
  <section class="ad-steps-pane">
    <div class="ad-steps-title">
      <span>{{ title }} ({{ (steps || []).length }}/10)</span>
      <span class="ad-steps-hint">{{ hint }}</span>
      <help-icon :tip="helpTip" anchor="data-bank" />
    </div>
    <p class="ad-steps-desc">{{ desc }}</p>
    <div v-if="(steps || []).length" class="ad-steps-budget">
      <span>累计超时预算{{ budgetSuffix }} {{ budget }} / 5000ms</span>
      <el-progress
        :percentage="Math.min(100, Math.round((budget / 5000) * 100))"
        :status="budget > 5000 ? 'exception' : 'success'"
        :show-text="false"
        class="ad-steps-bar"
      />
      <span v-if="budget > 5000" class="ad-steps-over">超预算：串行求和超网关 5s 线</span>
    </div>
    <div class="ad-steps-list">
      <div v-for="(step, i) in steps || []" :key="i" class="ad-steps-row">
        <span class="ad-steps-idx">{{ i + 1 }}</span>
        <el-select :model-value="step.op_id" size="small" placeholder="选择数据银行操作" style="flex: 1" :disabled="!canEdit"
          @change="(id: number) => { step.op_id = id }">
          <el-option v-for="op in bankOps" :key="op.id" :value="op.id"
            :label="`#${op.id} ${op.name}（${op.op_type === 'db_query' ? '数据库查询' : '接口请求'}）`" />
        </el-select>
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
      </div>
      <div v-if="!(steps || []).length" class="ad-steps-empty">{{ emptyText }}</div>
      <div v-if="!bankOps.length" class="ad-steps-empty">暂无数据银行操作，先到「更多 → 数据银行」新建操作后再添加步骤。</div>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { Plus } from '@element-plus/icons-vue'
import type { ApiStep } from '@/api/apis'
import type { BankOperation } from '@/api/bank'
import HelpIcon from '@/components/common/HelpIcon.vue'

const MAX_API_STEPS = 10

const props = defineProps<{
  kind: 'pre' | 'post'
  /** 与父级 form.pre_steps/post_steps 同一引用，原地变更 */
  steps: ApiStep[] | null | undefined
  bankOps: BankOperation[]
  canEdit: boolean
}>()

const isPre = computed(() => props.kind === 'pre')
const title = computed(() => (isPre.value ? '前置步骤' : '后置步骤'))
const hint = computed(() => (isPre.value ? '按序执行，空则回落模板级' : '响应后执行，只写回项目变量'))
const desc = computed(() => (isPre.value
  ? '按顺序执行选中的数据银行操作，捕获的变量在模板里用 ${vars.bank.变量名} 引用。'
  : '响应渲染成功后按序执行，执行失败返回后置失败错误，详情见调用日志。'))
const helpTip = computed(() => (isPre.value ? '查看手册：前置步骤与数据银行' : '查看手册：后置步骤与数据银行'))
const budgetSuffix = computed(() => (isPre.value ? '' : '（独立预算）'))
const emptyText = computed(() => (isPre.value ? '暂无前置步骤' : '暂无后置步骤'))

/** 单区超时预算（Σtimeout vs 5000ms 网关线） */
const budget = computed(() => {
  const byId = new Map((props.bankOps || []).map((o) => [o.id, o.timeout_ms || 0]))
  return (props.steps || []).reduce((s, st) => s + (byId.get(st?.op_id) || 0), 0)
})

function addStep() {
  const list = props.steps
  if (!props.canEdit || !Array.isArray(list)) return
  if ((props.bankOps || []).length === 0 || list.length >= MAX_API_STEPS) return
  const id = props.bankOps[0]?.id
  if (!Number.isInteger(id) || (id as number) <= 0) return
  list.push({ op_id: id as number })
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
.ad-steps-desc {
  font-size: 12px;
  color: #909399;
  line-height: 1.6;
  margin: 0 0 8px;
}
.ad-steps-budget {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  color: #909399;
  margin: 6px 0 2px;
}
.ad-steps-bar { flex: 1; max-width: 220px; }
.ad-steps-over { color: #f56c6c; }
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
