<template>
  <section class="task-feed">
    <div class="feed-head">
      <strong>{{ t('aiAssistant.v2Title') }}</strong>
      <el-button text size="small" :loading="loading" @click="refresh">{{ t('aiAssistant.refreshTasks') }}</el-button>
    </div>
    <el-skeleton v-if="loading && !tasks.length" :rows="4" animated />
    <el-empty v-else-if="!tasks.length" :description="t('aiAssistant.noV2Tasks')" :image-size="72" />
    <article v-for="task in tasks" :key="task.id" class="task-card">
      <div class="task-heading">
        <div class="task-title"><strong>{{ task.goal || task.request_text }}</strong><small>#{{ task.id }} · {{ formatDate(task.updated_at) }}</small></div>
        <el-tag size="small" :type="statusType(task.status)" effect="plain">{{ statusLabel(task.status) }}</el-tag>
      </div>
      <p v-if="task.summary" class="task-summary">{{ task.summary }}</p>
      <div v-if="task.clarifications?.length" class="clarifications">
        <strong>{{ t('aiAssistant.v2NeedsInput') }}</strong>
        <div v-for="q in task.clarifications" :key="q.key" class="clarification-field">
          <label>{{ q.prompt }} <em v-if="q.required">*</em></label>
          <el-input
            v-if="q.step_id && q.field_path"
            v-model="clarificationDrafts[task.id][q.key]"
            size="small"
            :placeholder="q.reason || t('aiAssistant.v2AnswerPlaceholder')"
          />
          <small v-else>{{ t('aiAssistant.v2ClarificationHint') }}</small>
        </div>
        <el-button
          v-if="task.status === 'needs_clarification'"
          size="small"
          type="primary"
          :disabled="!canSubmitClarifications(task)"
          @click="submitClarifications(task)"
        >{{ t('aiAssistant.v2SubmitAnswers') }}</el-button>
      </div>
      <details class="plan-details">
        <summary>{{ t('aiAssistant.v2EditPlan') }}</summary>
        <el-input v-model="planDrafts[task.id]" type="textarea" :rows="6" />
        <el-button size="small" @click="savePlan(task)">{{ t('aiAssistant.v2SavePlan') }}</el-button>
      </details>
      <ol class="steps">
        <li v-for="step in task.steps" :key="step.step_key">
          <div class="step-heading">
            <span>{{ step.step_key }} · {{ step.tool_name }}</span>
            <el-tag size="small" :type="statusType(step.status)">{{ statusLabel(step.status) }}</el-tag>
          </div>
          <small v-if="step.depends_on.length" class="muted">{{ t('aiAssistant.v2DependsOn') }}: {{ step.depends_on.join(', ') }}</small>
          <pre v-if="step.error_code" class="error">{{ step.error_code }}</pre>
          <div v-if="step.status === 'awaiting_approval' && step.approval_digest" class="step-actions">
            <span>{{ t('aiAssistant.v2ApprovalRequired') }}</span>
            <el-button size="small" type="primary" @click="approve(task, step)">{{ t('aiAssistant.v2Approve') }}</el-button>
          </div>
          <el-button v-if="step.status === 'failed'" size="small" @click="retry(task, step)">{{ t('aiAssistant.v2Retry') }}</el-button>
          <details v-if="step.output || Object.keys(step.input).length" class="step-data">
            <summary>{{ t('aiAssistant.v2Inputs') }} / {{ t('aiAssistant.v2Output') }}</summary>
            <pre>{{ JSON.stringify({ input: step.input, output: step.output }, null, 2) }}</pre>
          </details>
        </li>
      </ol>
      <div class="task-actions">
        <el-button v-if="['queued','running'].includes(task.status)" size="small" type="primary" @click="continueTask(task)">{{ t('aiAssistant.v2Continue') }}</el-button>
        <el-button v-if="task.status === 'paused'" size="small" @click="resume(task)">{{ t('aiAssistant.v2Resume') }}</el-button>
        <el-button v-else-if="!['completed','cancelled','failed'].includes(task.status)" size="small" @click="pause(task)">{{ t('aiAssistant.v2Pause') }}</el-button>
        <el-button v-if="!['completed','cancelled','failed'].includes(task.status)" size="small" type="danger" plain @click="cancel(task)">{{ t('aiAssistant.v2Cancel') }}</el-button>
      </div>
    </article>
  </section>
</template>

<script setup lang="ts">
import { onMounted, onUnmounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { ElMessage } from 'element-plus'
import { answerV2Clarifications, approveV2Step, cancelV2Task, getV2Task, grantV2Step, listV2Tasks, pauseV2Task, resumeV2Task, retryV2Step, runV2TaskStep, updateV2TaskPlan, type V2Task, type V2Step } from '@/api/aiAssistantV2'

const props = defineProps<{ refreshKey: number; conversationId: number | null }>()
const { t } = useI18n()
const tasks = ref<V2Task[]>([])
const planDrafts = ref<Record<number,string>>({})
const clarificationDrafts = ref<Record<number, Record<string,string>>>({})
const loading = ref(false)
let timer: ReturnType<typeof setInterval> | undefined
let refreshSequence = 0

async function refresh() {
  const sequence = ++refreshSequence
  const conversationId = props.conversationId
  loading.value = true
  try {
    // A new/empty chat has no task history of its own. Never fall back to the
    // unfiltered endpoint here, or tasks from other conversations leak into
    // this panel and appear to belong to the selected conversation.
    if (props.conversationId == null) {
      tasks.value = []
      return
    }
    const nextTasks = await listV2Tasks(conversationId)
    if (sequence !== refreshSequence || props.conversationId !== conversationId) return
    tasks.value = nextTasks
    for (const task of tasks.value) {
      planDrafts.value[task.id] ??= JSON.stringify(task.plan, null, 2)
      clarificationDrafts.value[task.id] ??= {}
      for (const question of task.clarifications ?? []) {
        clarificationDrafts.value[task.id][question.key] ??= ''
      }
    }
  } finally {
    if (sequence === refreshSequence) loading.value = false
  }
}
watch(() => [props.refreshKey, props.conversationId] as const, () => { void refresh() })
function canSubmitClarifications(task: V2Task): boolean {
  const questions = task.clarifications ?? []
  if (!questions.length || questions.some(q => q.required && (!q.step_id || !q.field_path))) return false
  return questions.every(q => !q.required || Boolean(clarificationDrafts.value[task.id]?.[q.key]?.trim()))
}
async function submitClarifications(task: V2Task) {
  if (!canSubmitClarifications(task)) return
  const answers = Object.fromEntries(
    (task.clarifications ?? [])
      .filter(q => clarificationDrafts.value[task.id]?.[q.key]?.trim())
      .map(q => [q.key, clarificationDrafts.value[task.id][q.key].trim()]),
  )
  try {
    const updated = await answerV2Clarifications(task.id, answers)
    planDrafts.value[task.id] = JSON.stringify(updated.plan, null, 2)
    await refresh()
    ElMessage.success(t('aiAssistant.v2AnswersSaved'))
  } catch { /* API interceptor displays the error */ }
}
async function savePlan(task: V2Task) {
  try {
    const plan = JSON.parse(planDrafts.value[task.id] || '') as Record<string,unknown>
    const updated = await updateV2TaskPlan(task.id, plan)
    planDrafts.value[task.id] = JSON.stringify(updated.plan, null, 2)
    await refresh()
    ElMessage.success(t('aiAssistant.v2PlanSaved'))
  } catch { ElMessage.error(t('aiAssistant.v2PlanEditFailed')) }
}
async function approve(task: V2Task, step: V2Step) {
  if (!step.approval_digest) return
  try {
    await grantV2Step(task.id, step.step_key)
    await approveV2Step(task.id, step.step_key, step.approval_digest)
    const queued = await refreshTask(task.id)
    if (queued) await continueTask(queued)
    else await refresh()
  } catch { /* API interceptor displays the error */ }
}
async function refreshTask(id: number): Promise<V2Task | null> {
  try {
    const task = await getV2Task(id)
    const index = tasks.value.findIndex(item => item.id === id)
    if (index >= 0) tasks.value[index] = task
    return task
  } catch { return null }
}
async function continueTask(task: V2Task) {
  try {
    // The API intentionally executes one step per request. Advance the ready
    // dependency chain here, stopping at any human gate or terminal state.
    let current = task
    for (let count = 0; count < 100; count += 1) {
      if (!['queued', 'running'].includes(current.status)) break
      current = await runV2TaskStep(task.id)
      if (current.status === 'awaiting_approval' || current.status === 'needs_clarification'
        || current.status === 'blocked' || current.status === 'paused'
        || ['completed', 'failed', 'cancelled', 'cancelling'].includes(current.status)) break
    }
    await refresh()
  } catch { /* API interceptor */ }
}
async function pause(task: V2Task) { try { await pauseV2Task(task.id); await refresh() } catch { /* API interceptor */ } }
async function resume(task: V2Task) { try { await resumeV2Task(task.id); await refresh() } catch { /* API interceptor */ } }
async function retry(task: V2Task, step: V2Step) { try { await retryV2Step(task.id, step.step_key); await refresh() } catch { /* API interceptor */ } }
async function cancel(task: V2Task) { try { await cancelV2Task(task.id); await refresh() } catch { /* API interceptor */ } }
function formatDate(value: string) { return new Date(value).toLocaleString() }
function statusLabel(value: string) {
  const key = 'aiAssistant.v2Status.' + value
  const translated = t(key)
  return translated === key ? value : translated
}
function statusType(value: string): 'success'|'warning'|'danger'|'info' {
  if (value === 'completed') return 'success'
  if (['awaiting_approval','needs_clarification','queued','running'].includes(value)) return 'warning'
  if (['failed','blocked'].includes(value)) return 'danger'
  return 'info'
}
onMounted(() => { void refresh(); timer = setInterval(() => { if (!document.hidden) void refresh() }, 5000) })
onUnmounted(() => { if (timer) clearInterval(timer) })
</script>

<style scoped>
.task-feed { display:flex; flex-direction:column; gap:12px; min-height:0; }
.feed-head,.task-heading,.step-heading,.step-actions,.task-actions { display:flex; align-items:center; justify-content:space-between; gap:8px; }
.feed-head { color:#263650; font-size:13px; }
.task-card { padding:12px; border:1px solid #e8edf5; border-radius:13px; background:#fff; }
.task-title { display:flex; flex-direction:column; min-width:0; gap:3px; }
.task-title strong { color:#263650; font-size:13px; overflow-wrap:anywhere; }
.task-title small,.muted { color:#8a97aa; font-size:10px; }
.task-summary { color:#64748b; font-size:12px; }
.clarifications { margin:8px 0; padding:9px; border-radius:9px; background:#fff8e9; color:#795a24; font-size:12px; }
.clarifications p { margin:5px 0 0; }
.clarification-field { display:flex; flex-direction:column; gap:5px; margin-top:9px; }
.clarification-field label { color:#5b4a2a; font-size:11px; }
.clarification-field em { color:#d97706; font-style:normal; }
.clarification-field small { color:#8b7350; font-size:10px; }
.plan-details,.step-data { margin-top:8px; color:#52627a; font-size:11px; }
.plan-details summary,.step-data summary { cursor:pointer; margin-bottom:7px; }
.steps { display:flex; flex-direction:column; gap:8px; padding-left:18px; }
.steps li { padding:6px 0; border-bottom:1px solid #f0f3f8; }
.step-heading { color:#3e4c63; font-size:11px; }
.step-actions { justify-content:flex-start; flex-wrap:wrap; margin-top:7px; font-size:11px; }
pre { max-height:140px; overflow:auto; white-space:pre-wrap; overflow-wrap:anywhere; padding:7px; border-radius:7px; background:#f6f8fc; font-size:10px; }
.error { color:#c2413b; }
.task-actions { justify-content:flex-end; flex-wrap:wrap; margin-top:10px; }
</style>
