<template>
  <div class="v2-workspace">
    <header class="v2-header">
      <div>
        <h2>{{ t('aiAssistant.v2Title') }}</h2>
        <p>{{ t('aiAssistant.v2Subtitle') }}</p>
      </div>
      <el-button :loading="loading" @click="refresh">{{ t('aiAssistant.refreshTasks') }}</el-button>
    </header>

    <section class="v2-planner"><el-input v-model="draft" type="textarea" :rows="3" maxlength="4000" show-word-limit :placeholder="t('aiAssistant.v2PromptPlaceholder')" /><div class="v2-planner-actions"><el-button type="primary" :loading="planning" :disabled="!draft.trim()" @click="createTask">{{ t('aiAssistant.v2PlanTask') }}</el-button></div><p v-if="planError" class="v2-error">{{ planError }}</p></section>
    <section class="v2-task-list" aria-live="polite">
      <el-empty v-if="!loading && !tasks.length" :description="t('aiAssistant.noV2Tasks')" />
      <article v-for="task in tasks" :key="task.id" class="v2-task">
        <div class="v2-task-head">
          <div class="v2-task-title">
            <strong>{{ task.goal }}</strong>
            <small>#{{ task.id }} · {{ formatDate(task.updated_at) }}</small>
          </div>
          <el-tag :type="statusType(task.status)" effect="plain">{{ statusLabel(task.status) }}</el-tag>
        </div>
        <p v-if="task.summary" class="v2-summary">{{ task.summary }}</p>
        <details v-if="!['running', 'completed', 'cancelled'].includes(task.status)" class="v2-plan-editor"><summary>{{ t('aiAssistant.v2EditPlan') }}</summary><el-input v-model="planDrafts[task.id]" type="textarea" :rows="8" /><el-button size="small" @click="savePlan(task)">{{ t('aiAssistant.v2SavePlan') }}</el-button></details>
        <div v-if="task.clarifications?.length" class="v2-clarifications"><strong>{{ t('aiAssistant.v2NeedsInput') }}</strong><p v-for="q in task.clarifications" :key="q.key">{{ q.prompt }}<small v-if="q.step_id && q.field_path"> · {{ q.step_id }} / {{ q.field_path }}</small></p></div>
        <ol class="v2-steps">
          <li v-for="step in task.steps" :key="step.step_key">
            <div class="v2-step-main">
              <span class="v2-step-name">{{ step.step_key }} · {{ step.tool_name }}</span>
              <el-tag size="small" :type="statusType(step.status)">{{ statusLabel(step.status) }}</el-tag>
            </div>
            <pre v-if="step.error_code" class="v2-error">{{ step.error_code }}</pre>
            <el-button v-if="step.status === 'failed'" size="small" @click="retry(task, step)">{{ t('aiAssistant.v2Retry') }}</el-button>
            <div class="v2-input-preview"><small>{{ t('aiAssistant.v2Inputs') }}</small><pre>{{ JSON.stringify(step.input, null, 2) }}</pre><small v-if="step.depends_on.length">{{ t('aiAssistant.v2DependsOn') }}: {{ step.depends_on.join(', ') }}</small></div>
            <p v-if="step.input.upstream_api_id" class="v2-session-hint">{{ t('aiAssistant.v2SessionHint') }}</p>
            <div v-if="step.status === 'awaiting_approval' && step.approval_digest" class="v2-approval">
              <span>{{ t('aiAssistant.v2ApprovalRequired') }}</span>
              <el-button size="small" type="primary" @click="approve(task, step)">
                {{ t('aiAssistant.v2Approve') }}
              </el-button>
            </div>
            <pre v-if="step.output" class="v2-output">{{ JSON.stringify(step.output, null, 2) }}</pre>
          </li>
        </ol>
        <footer v-if="!['completed', 'cancelled', 'failed'].includes(task.status)" class="v2-task-actions">
          <el-button v-if="['queued', 'running'].includes(task.status)" size="small" type="primary" @click="continueTask(task)">{{ t('aiAssistant.v2Continue') }}</el-button>
          <el-button v-if="task.status === 'paused'" size="small" @click="resume(task)">{{ t('aiAssistant.v2Resume') }}</el-button><el-button v-else size="small" @click="pause(task)">{{ t('aiAssistant.v2Pause') }}</el-button>
          <el-button size="small" type="danger" plain @click="cancel(task)">
            {{ t('aiAssistant.v2Cancel') }}
          </el-button>
        </footer>
      </article>
    </section>
  </div>
</template>

<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { approveV2Step, cancelV2Task, grantV2Step, listV2Tasks, pauseV2Task, planV2Task, resumeV2Task, retryV2Step, runV2TaskStep, updateV2TaskPlan, type V2Task, type V2Step } from '@/api/aiAssistantV2'

const { t } = useI18n()
const route = useRoute()
const draft = ref('')
const planning = ref(false)
const planError = ref('')
const tasks = ref<V2Task[]>([])
const planDrafts = ref<Record<number, string>>({})
const loading = ref(false)
let refreshHandle: ReturnType<typeof setInterval> | undefined

async function refresh() {
  loading.value = true
  try {
    tasks.value = await listV2Tasks()
    for (const task of tasks.value) planDrafts.value[task.id] ??= JSON.stringify(task.plan, null, 2)
  } finally {
    loading.value = false
  }
}
async function savePlan(task: V2Task) {
  try {
    const parsed = JSON.parse(planDrafts.value[task.id] || '') as Record<string, unknown>
    await updateV2TaskPlan(task.id, parsed)
    await refresh()
  } catch { planError.value = t('aiAssistant.v2PlanEditFailed') }
}
async function createTask() {
  if (!draft.value.trim()) return
  planning.value = true
  planError.value = ''
  try {
    const projectId = Number(route.params.id) || undefined
    await planV2Task({ message: draft.value.trim(), project_id: projectId })
    draft.value = ''
    await refresh()
  } catch { planError.value = t('aiAssistant.v2PlanFailed') }
  finally { planning.value = false }
}
async function approve(task: V2Task, step: V2Step) {
  if (!step.approval_digest) return
  try {
    await grantV2Step(task.id, step.step_key)
    await approveV2Step(task.id, step.step_key, step.approval_digest)
    await runV2TaskStep(task.id)
    await refresh()
  } catch { /* shared API interceptor presents the error */ }
}
async function pause(task: V2Task) { try { await pauseV2Task(task.id); await refresh() } catch { /* API interceptor */ } }
async function resume(task: V2Task) { try { await resumeV2Task(task.id); await refresh() } catch { /* API interceptor */ } }
async function retry(task: V2Task, step: V2Step) { try { await retryV2Step(task.id, step.step_key); await refresh() } catch { /* API interceptor */ } }
async function continueTask(task: V2Task) { try { await runV2TaskStep(task.id); await refresh() } catch { /* API interceptor */ } }
async function cancel(task: V2Task) {
  try {
    await cancelV2Task(task.id)
    await refresh()
  } catch { /* shared API interceptor presents the error */ }
}
function formatDate(value: string) {
  return new Date(value).toLocaleString()
}
function statusLabel(value: string) {
  const key = `aiAssistant.v2Status.${value}`
  const translated = t(key)
  return translated === key ? value : translated
}
function statusType(value: string): 'success' | 'warning' | 'danger' | 'info' {
  if (['completed'].includes(value)) return 'success'
  if (['awaiting_approval', 'needs_clarification', 'queued', 'running'].includes(value)) return 'warning'
  if (['failed', 'blocked'].includes(value)) return 'danger'
  return 'info'
}
onMounted(() => {
  void refresh()
  refreshHandle = setInterval(() => { if (!document.hidden) void refresh() }, 5000)
})
onUnmounted(() => { if (refreshHandle) clearInterval(refreshHandle) })
</script>

<style scoped>
.v2-workspace { display:flex; flex-direction:column; gap:16px; min-height:100%; padding:20px; }
.v2-header,.v2-task-head,.v2-step-main,.v2-task-actions,.v2-approval { display:flex; align-items:center; justify-content:space-between; gap:12px; }
.v2-header h2 { margin:0; font-size:20px; }
.v2-header p,.v2-task-title small { margin:4px 0 0; color:var(--mp-color-text-secondary); font-size:12px; }
.v2-plan-editor { margin:10px 0; padding:10px; border:1px solid var(--mp-color-border); border-radius:var(--mp-radius-sm); }
.v2-plan-editor summary { cursor:pointer; margin-bottom:8px; font-size:13px; }
.v2-planner { display:flex; flex-direction:column; gap:8px; padding:14px; border:1px solid var(--mp-color-border); border-radius:var(--mp-radius-lg); background:var(--mp-color-bg-card); }
.v2-planner-actions { display:flex; justify-content:flex-end; }
.v2-task-list { display:flex; flex-direction:column; gap:12px; }
.v2-task { padding:16px; border:1px solid var(--mp-color-border); border-radius:var(--mp-radius-lg); background:var(--mp-color-bg-card); }
.v2-task-title { display:flex; flex-direction:column; min-width:0; gap:3px; }
.v2-clarifications { padding:10px; border-radius:var(--mp-radius-md); background:var(--mp-color-warning-soft); font-size:13px; }
.v2-clarifications p { margin:6px 0 0; }
.v2-summary,.v2-session-hint { color:var(--mp-color-text-secondary); font-size:13px; }
.v2-session-hint { margin:8px 0; }
.v2-steps { display:flex; flex-direction:column; gap:10px; padding-left:22px; }
.v2-steps li { padding:8px 0; border-bottom:1px solid var(--mp-color-border-light); }
.v2-step-name { font-size:13px; overflow-wrap:anywhere; }
.v2-input-preview { margin-top:8px; padding:8px; border-radius:var(--mp-radius-sm); background:var(--mp-color-bg-soft); }
.v2-input-preview pre { max-height:160px; overflow:auto; white-space:pre-wrap; overflow-wrap:anywhere; font-size:11px; }
.v2-error { color:var(--mp-color-danger); }
.v2-output,.v2-error { max-height:180px; overflow:auto; white-space:pre-wrap; overflow-wrap:anywhere; font-size:12px; }
.v2-approval { justify-content:flex-start; flex-wrap:wrap; margin-top:8px; }
.v2-task-actions { justify-content:flex-end; margin-top:10px; }
@media(max-width:600px) { .v2-workspace { padding:12px; } .v2-task-head { align-items:flex-start; } }
</style>
