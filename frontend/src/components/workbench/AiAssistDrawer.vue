<!--
  AI 模板助手抽屉（会话式，2026-08-30）。

  - 每次生成落历史会话，可回看、可继续对话修复（"$switch 写错了"这类反馈
    会连同历史一起带给 AI）
  - AI 回复带语法解释（syntax_notes：为什么这么写），帮助判断正确性
  - 生成结果本地试运行校验；「应用并试一试」= 填入模板编辑器 + 打开试一试
    抽屉真实发送请求验证（与既有试一试功能集成）
-->
<template>
  <el-drawer
    :model-value="visible"
    title="AI 模板助手（会话式）"
    class="ai-assist-drawer"
    size="60%"
    :close-on-press-escape="!generating"
    :close-on-click-modal="!generating"
    :show-close="!generating"
    @update:model-value="$emit('update:visible', $event)"
  >
    <div class="aa-layout">
    <el-alert v-if="!aiEnabled" type="info" :closable="false" show-icon class="aa-banner"
      title="AI 助手未启用"
      description="请到「数据银行 → AI 配置」新建并激活一个 AI 供应商配置（OpenAI 兼容协议，支持 DeepSeek/通义/GLM/Kimi 等）；也可由管理员配置 MOCKAPI_* 环境变量兜底。" />
    <div v-if="!aiEnabled" style="margin-top: -6px; margin-bottom: 10px">
      <el-button size="small" type="primary" @click="$emit('gotoBank')">前往数据银行配置 →</el-button>
    </div>
    <template v-else>
      <!-- 当前生效配置 + 会话选择 -->
      <div class="aa-banner">
        <el-tag size="small" type="success">AI 已启用</el-tag>
        <span v-if="currentConfig.name" class="aa-current">
          当前生效：{{ currentConfig.name }}（{{ sourceLabel }} · {{ currentConfig.model }}）
        </span>
        <span v-else class="aa-current">当前生效：环境变量配置（{{ currentConfig.model }}）</span>
      </div>

      <div class="aa-conv-bar">
        <el-select v-model="conversationId" size="small" placeholder="新会话" style="width: 260px"
          :disabled="generating" @change="onSelectConversation">
          <el-option :value="0" label="＋ 新会话" />
          <el-option v-for="cv in conversations" :key="cv.id" :value="cv.id"
            :label="`#${cv.id} ${cv.title}`" />
        </el-select>
        <el-tooltip content="新建会话" placement="top">
          <el-button size="small" :icon="Plus" aria-label="新建会话" :disabled="generating"
            @click="newConversation" />
        </el-tooltip>
        <el-tooltip v-if="conversationId" content="删除当前会话（含全部历史）" placement="top">
          <el-button size="small" type="danger" plain :icon="Delete" aria-label="删除当前会话"
            :disabled="generating" @click="onDeleteConversation" />
        </el-tooltip>
      </div>

      <!-- 任务状态：刷新/关闭后仍可找回后台生成结果 -->
      <el-alert v-if="taskNotice" type="warning" :closable="true" show-icon class="aa-banner"
        :title="taskNotice.conversationId
          ? `上一次生成可能仍在后台进行（会话 #${taskNotice.conversationId}）`
          : '上一次生成可能仍在后台进行（结果将存入新会话）'"
        description="结果完成后会自动存入会话——刷新或关闭页面不会丢失。"
        @close="dismissTask">
        <el-button size="small" type="primary" plain @click="gotoTaskConversation">
          {{ taskNotice.conversationId ? `打开会话 #${taskNotice.conversationId}` : '查看最新会话' }}
        </el-button>
      </el-alert>

      <!-- 消息流 -->
      <div v-if="messages.length || generating" ref="threadRef" class="aa-thread">
        <div v-for="m in messages" :key="m.id" class="aa-msg" :class="'aa-msg-' + m.role">
          <template v-if="m.role === 'user'">
            <div class="aa-user-bubble">{{ m.content }}</div>
          </template>
          <template v-else>
            <div class="aa-assistant-card" :class="{ 'is-folded': !m.expanded }">
              <!-- 折叠摘要行：轮次 + 试运行状态 + 一句话解释；点击展开/收起 -->
              <div class="aa-fold-head" @click="toggleMsg(m)">
                <span class="aa-round">第 {{ m.round }} 轮</span>
                <el-tag v-if="m.parsed?.render_ok" type="success" size="small">试运行通过</el-tag>
                <el-tag v-else-if="m.parsed && m.parsed.render_ok === false" type="danger" size="small">
                  未通过{{ m.meta?.attempts ? `（${m.meta.attempts} 轮）` : '' }}
                </el-tag>
                <el-tooltip v-if="m.parsed?.explain" :content="m.parsed.explain" placement="top"
                  :show-after="300" popper-class="aa-explain-tip">
                  <span class="aa-explain-clip"><span class="aa-explain-label">说明</span>{{ m.parsed.explain }}</span>
                </el-tooltip>
                <span v-else class="aa-explain-clip"></span>
                <el-icon class="aa-fold-arrow" :class="{ open: m.expanded }"><arrow-down /></el-icon>
              </div>
              <template v-if="m.expanded">
                <el-alert v-if="m.parsed?.render_ok === false && m.meta?.error" type="error"
                  :closable="false" :title="m.meta.error" class="aa-err" />
                <div v-if="m.parsed?.template" class="aa-section-title">模板</div>
                <pre v-if="m.parsed?.template" class="aa-pre">{{ m.parsed.template }}</pre>
                <div v-if="m.meta?.sample_output" class="aa-section-title">本地试运行输出</div>
                <pre v-if="m.meta?.sample_output" class="aa-pre aa-out">{{ formatOutput(m.meta.sample_output) }}</pre>
                <template v-if="m.parsed?.syntax_notes?.length">
                  <div class="aa-section-title">为什么这么写（语法解释）</div>
                  <ul class="aa-notes">
                    <li v-for="(n, i) in m.parsed.syntax_notes" :key="i">{{ n }}</li>
                  </ul>
                </template>
                <div v-if="m.parsed?.template" class="aa-apply-row">
                  <el-tooltip content="保存到数据库后打开试一试：「测试发送」命中的就是这条新模板，并按模板条件预填请求参数" placement="top">
                    <el-button size="small" type="primary" :disabled="!m.parsed?.render_ok"
                      @click="$emit('apply', m.parsed.template, 'try')">
                      <!-- 虫子图标（用户指定）：EP 图标库无 bug，内联 Lucide 线条 SVG -->
                      <svg class="aa-bug-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor"
                        stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                        <path d="m8 2 1.88 1.88" /><path d="M14.12 3.88 16 2" />
                        <path d="M9 7.13v-1a3.003 3.003 0 1 1 6 0v1" />
                        <path d="M12 20c-3.3 0-6-2.7-6-6v-3a4 4 0 0 1 4-4h4a4 4 0 0 1 4 4v3c0 3.3-2.7 6-6 6" />
                        <path d="M12 20v-9" /><path d="M6.53 9C4.6 8.8 3 7.1 3 5" />
                        <path d="M6 13H2" /><path d="M3 21c0-2.1 1.7-3.9 3.8-4" />
                        <path d="M20.97 5c0 2.1-1.6 3.8-3.5 4" /><path d="M22 13h-4" />
                        <path d="M17.2 17c2.1.1 3.8 1.9 3.8 4" />
                      </svg>保存并试一试
                    </el-button>
                  </el-tooltip>
                  <el-tooltip content="填进编辑器并立即保存，不打开试一试" placement="top">
                    <el-button size="small" :disabled="!m.parsed?.render_ok"
                      @click="$emit('apply', m.parsed.template, 'save')">
                      <el-icon><finished /></el-icon>填入并保存
                    </el-button>
                  </el-tooltip>
                  <el-tooltip content="只填进编辑器（不保存），可继续编辑后再手动保存" placement="top">
                    <el-button size="small" plain :disabled="!m.parsed?.render_ok"
                      @click="$emit('apply', m.parsed.template, 'editor')">
                      <el-icon><edit-pen /></el-icon>仅填入
                    </el-button>
                  </el-tooltip>
                </div>
              </template>
            </div>
          </template>
        </div>
        <!-- 任务状态占位卡：生成中可见，多轮重试时用户不至于以为卡死 -->
        <div v-if="generating" class="aa-generating">
          <span class="aa-dots"><i></i><i></i><i></i></span>
          <span>AI 正在生成（多轮本地校验可能需要 1-2 分钟），关闭页面也不会丢失进度</span>
        </div>
      </div>

      <!-- 输入区 -->
      <el-form label-position="top" size="small" class="aa-form">
        <el-form-item :label="conversationId ? '继续对话：描述要修改/修复的地方' : '想要什么样的响应？（自然语言描述业务逻辑）'" required>
          <el-input v-model="intent" type="textarea" :rows="3" :disabled="generating"
            placeholder="例如：返回订单列表，vip 用户打 8 折；订单号用 uuid；再例如：上一轮 $switch 没生效，帮我修复" />
        </el-form-item>
        <el-form-item v-if="!conversationId" label="示例请求体 JSON（可选，用于本地试运行校验）">
          <el-input v-model="bodyText" type="textarea" :rows="3"
            placeholder='例如：{"user": {"id": "u-1", "vip": true}, "amount": 99}' />
        </el-form-item>
        <el-form-item v-if="!conversationId" label="示例 Query 参数（可选，每行一个 k=v）">
          <el-input v-model="queryText" type="textarea" :rows="2" placeholder="plan=pro&#10;page=1" />
        </el-form-item>
        <el-form-item v-if="captureVars.length" label="前置步骤捕获的银行变量（试运行用这些示例值）">
          <div class="aa-vars">
            <el-input v-for="v in captureVars" :key="v" v-model="sampleVars[v]"
              size="small" class="aa-var-input">
              <template #prepend>{{ v }}</template>
            </el-input>
          </div>
        </el-form-item>
      </el-form>

      <div class="aa-actions">
        <el-button type="primary" size="small" :loading="generating" :disabled="!intent.trim()"
          @click="onGenerate">
          <el-icon><promotion /></el-icon>{{ conversationId ? '发送' : '生成模板' }}
        </el-button>
        <span v-if="lastResult" class="aa-attempts">
          <el-tag v-if="lastResult.render_ok" type="success" size="small">本地试运行通过</el-tag>
          <el-tag v-else type="danger" size="small">试运行未通过</el-tag>
          尝试 {{ lastResult.attempts }} 轮
        </span>
      </div>
    </template>
    </div>
  </el-drawer>
</template>

<script setup lang="ts">
import { computed, nextTick, onUnmounted, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { confirmAction } from '@/utils/confirm'
import { prettyTemplate } from '@/utils/templateFormat'
import { ArrowDown, Delete, EditPen, Finished, Plus, Promotion } from '@element-plus/icons-vue'
import {
  aiStatus,
  aiTemplateAssist,
  deleteAIConversation,
  getAIConversationMessages,
  listAIConversations,
  currentAIConfig,
  type AIConversationBrief,
  type AiAssistResult,
  type CurrentAIConfig,
} from '@/api/bank'

interface ThreadMsg {
  id: number | string
  role: 'user' | 'assistant'
  content: string
  /** assistant 消息的轮次号（第几条回复，1 起） */
  round?: number
  /** 折叠态：默认收起，仅最新回复展开（2026-08-31 会话交互重构） */
  expanded?: boolean
  meta?: {
    render_ok?: boolean | null
    error?: string | null
    sample_output?: string | null
    attempts?: number | null
  } | null
  parsed?: { template?: string; explain?: string; syntax_notes?: string[]; render_ok?: boolean } | null
}

/** 折叠/展开单条回复 */
function toggleMsg(m: ThreadMsg) {
  m.expanded = !m.expanded
}

/** 收起全部历史轮次（新回复生成时调用，保持"默认展示最新"） */
function foldAllButLast() {
  const assistants = messages.value.filter((m) => m.role === 'assistant')
  assistants.forEach((m, i) => {
    m.expanded = i === assistants.length - 1
  })
}

const props = defineProps<{
  visible: boolean
  projectId: number
  mode: 'json' | 'text'
  currentTemplate: string
  /** 前置步骤会捕获的银行变量名（用于生成时的引用提示与本地试运行） */
  captureVars?: string[]
}>()

const emit = defineEmits<{
  (e: 'update:visible', v: boolean): void
  (e: 'apply', template: string, mode: 'editor' | 'try' | 'save'): void
  (e: 'gotoBank'): void
}>()

const aiEnabled = ref(false)
const currentConfig = ref<CurrentAIConfig>({ enabled: false, source: '', name: '', model: '', base_url: '' })
const intent = ref('')
const bodyText = ref('')
const queryText = ref('')
const generating = ref(false)

// ===== 任务状态（2026-08-31 用户需求：刷新后也能看到 AI 对话还在继续） =====
// 生成请求发往后端即开始落库（请求返回前用户刷新，结果仍会存入会话）。
// 任务写入 localStorage：抽屉重开/页面刷新后显示提示条，轮询发现新回复
// 后自动提示"生成完成"，点击即可查看。
const TASK_KEY = 'mockapi:ai-task'
const TASK_TTL_MS = 10 * 60 * 1000
const taskNotice = ref<{ conversationId: number } | null>(null)
let pollTimer: ReturnType<typeof setInterval> | null = null

function readTask(): { projectId: number; conversationId: number; assistantCount: number; startedAt: number } | null {
  try {
    const raw = localStorage.getItem(TASK_KEY)
    if (!raw) return null
    const t = JSON.parse(raw)
    if (!t || Date.now() - t.startedAt > TASK_TTL_MS) {
      localStorage.removeItem(TASK_KEY)
      return null
    }
    return t
  } catch {
    return null
  }
}

function writeTask(conversationId: number, assistantCount: number) {
  try {
    localStorage.setItem(
      TASK_KEY,
      JSON.stringify({ projectId: props.projectId, conversationId, assistantCount, startedAt: Date.now() }),
    )
  } catch {
    /* 隐私模式等写不进就算了，只少刷新恢复能力 */
  }
}

function clearTask() {
  localStorage.removeItem(TASK_KEY)
  taskNotice.value = null
  stopPolling()
}

function dismissTask() {
  taskNotice.value = null
  stopPolling()
}

/** 抽屉打开/选中会话时检查上次任务（刷新恢复入口） */
function checkTaskOnOpen() {
  const t = readTask()
  if (t && t.projectId === props.projectId && !generating.value) {
    taskNotice.value = { conversationId: t.conversationId }
  }
}

function stopPolling() {
  if (pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
}

/** 轮询任务结果：已知会话 ID → 查消息数；新会话（ID=0）→ 查会话列表新增 */
function startPolling(task: { projectId: number; conversationId: number; assistantCount: number; startedAt: number }) {
  stopPolling()
  pollTimer = setInterval(async () => {
    try {
      if (task.conversationId) {
        const { data } = await getAIConversationMessages(task.projectId, task.conversationId)
        const count = data.messages.filter((m) => m.role === 'assistant').length
        if (count > task.assistantCount) {
          clearTask()
          ElMessage.success('上一轮 AI 生成已完成，已加载最新结果')
          await onSelectConversation(task.conversationId)
        }
      } else {
        // 新会话：结果会话在后端新建，按 updated_at 找最新
        const { data } = await listAIConversations(task.projectId, 'template')
        const hit = data.find(
          (cv) => cv.updated_at && Date.parse(cv.updated_at) >= task.startedAt - 5000,
        )
        if (hit) {
          clearTask()
          ElMessage.success(`上一轮 AI 生成已完成（会话 #${hit.id}），已加载最新结果`)
          await onSelectConversation(hit.id)
        }
      }
    } catch {
      /* 轮询失败静默重试 */
    }
  }, 8000)
}

/** 提示条按钮：跳到任务会话并开始轮询 */
async function gotoTaskConversation() {
  const t = readTask()
  if (!t) {
    taskNotice.value = null
    return
  }
  if (t.conversationId) {
    conversationId.value = t.conversationId
    await onSelectConversation(t.conversationId)
    // 若结果已落库（打开即见），直接完成收尾
    const count = messages.value.filter((m) => m.role === 'assistant').length
    if (count > t.assistantCount) {
      clearTask()
      return
    }
  }
  startPolling(t)
}

watch(
  () => props.visible,
  (v) => {
    if (v) checkTaskOnOpen()
    else stopPolling() // 关抽屉保留 task（后台可能还在跑），只停轮询
  },
)
checkTaskOnOpen()
onUnmounted(stopPolling)
const sampleVars = ref<Record<string, string>>({})
const conversations = ref<AIConversationBrief[]>([])
const conversationId = ref(0)
const messages = ref<ThreadMsg[]>([])
const lastResult = ref<AiAssistResult | null>(null)
const threadRef = ref<HTMLElement | null>(null)

async function scrollThread() {
  await nextTick()
  if (threadRef.value) threadRef.value.scrollTop = threadRef.value.scrollHeight
}

const captureVars = computed(() => props.captureVars || [])

const sourceLabel = computed(() => {
  const map: Record<string, string> = {
    project_config: '本项目配置',
    public_config: '公共配置',
    env: '环境变量',
  }
  return map[currentConfig.value.source] || currentConfig.value.source
})

async function loadStatus() {
  try {
    const { data } = await aiStatus(props.projectId)
    currentConfig.value = data
    aiEnabled.value = data.enabled
  } catch {
    aiEnabled.value = false
  }
}
loadStatus()
loadConversations().catch(() => {})

async function loadConversations() {
  try {
    const { data } = await listAIConversations(props.projectId, 'template')
    conversations.value = data
  } catch {
    conversations.value = []
  }
}

function parseAssistant(content: string): ThreadMsg['parsed'] {
  try {
    const obj = JSON.parse(content)
    return {
      // AI 常输出压缩单行 JSON：展示与应用统一美化（应用模板自动格式化）
      template: prettyTemplate(obj.template),
      explain: obj.explain,
      syntax_notes: Array.isArray(obj.syntax_notes) ? obj.syntax_notes : [],
      render_ok: obj.render_ok,
    }
  } catch {
    return { template: content, explain: '', syntax_notes: [], render_ok: undefined }
  }
}

async function onSelectConversation(id: number) {
  if (!id) {
    newConversation()
    return
  }
  lastResult.value = null
  try {
    const { data } = await getAIConversationMessages(props.projectId, id)
    let round = 0
    messages.value = data.messages.map((m) => {
      const isAssistant = m.role === 'assistant'
      if (isAssistant) round += 1
      return {
        id: m.id,
        role: m.role,
        content: m.content,
        round: isAssistant ? round : undefined,
        expanded: false,
        meta: m.meta,
        parsed: isAssistant ? parseAssistant(m.content) : null,
      }
    })
    // 默认展示最新：最后一条回复展开，历史轮次收起
    foldAllButLast()
  } catch {
    messages.value = []
  }
}

function newConversation() {
  conversationId.value = 0
  messages.value = []
  lastResult.value = null
  intent.value = ''
}

async function onDeleteConversation() {
  if (!conversationId.value) return
  if (!(await confirmAction('删除当前 AI 会话及其全部历史？', '删除确认'))) return
  await deleteAIConversation(props.projectId, conversationId.value)
  ElMessage.success('已删除')
  await loadConversations()
  newConversation()
}

function parseKv(text: string): Record<string, string> {
  const out: Record<string, string> = {}
  for (const line of text.split('\n')) {
    const idx = line.indexOf('=')
    if (idx > 0) out[line.slice(0, idx).trim()] = line.slice(idx + 1).trim()
  }
  return out
}

async function onGenerate() {
  // P1 死锁修复（第六轮评审）：JSON 校验是纯同步计算且无副作用，
  // 必须放在 generating=true / 乐观上屏之前——否则校验失败 return
  // 会绕过 finally 的 generating 复位，叠加三路关闭禁用即抽屉死锁
  let body: unknown = undefined
  if (bodyText.value.trim()) {
    try {
      body = JSON.parse(bodyText.value)
    } catch {
      ElMessage.error('示例请求体不是合法 JSON')
      return
    }
  }
  generating.value = true
  const snapshotConvId = conversationId.value
  // 任务登记：刷新/关闭后提示条 + 轮询恢复（结果总会落库不丢失）
  writeTask(
    snapshotConvId,
    messages.value.filter((m) => m.role === 'assistant').length,
  )
  // 乐观上屏：用户消息先显示，失败在 finally 移除
  const pendingUserId = 'pending-u'
  messages.value.push({ id: pendingUserId, role: 'user', content: intent.value })
  scrollThread()
  try {
    const bank: Record<string, string> = {}
    for (const [k, v] of Object.entries(sampleVars.value)) bank[k] = v
    const { data } = await aiTemplateAssist(props.projectId, {
      intent: intent.value,
      mode: props.mode,
      context: {
        method: 'GET',
        path: '/',
        query: parseKv(queryText.value),
        body,
      },
      current_template: props.currentTemplate || undefined,
      sample_vars: { bank, project: {} },
      conversation_id: conversationId.value || undefined,
    })
    lastResult.value = data
    // 用真实落库结果替换乐观消息
    const idx = messages.value.findIndex((m) => m.id === pendingUserId)
    if (idx >= 0) messages.value.splice(idx, 1, { id: 'u' + Date.now(), role: 'user', content: intent.value })
    else messages.value.push({ id: 'u' + Date.now(), role: 'user', content: intent.value })
    // 新回复入列前收起全部旧轮次 → 本轮展开（默认展示最新）
    messages.value.forEach((m) => {
      if (m.role === 'assistant') m.expanded = false
    })
    const assistantCount = messages.value.filter((m) => m.role === 'assistant').length
    messages.value.push({
      id: 'a' + Date.now(),
      role: 'assistant',
      round: assistantCount + 1,
      expanded: true,
      content: JSON.stringify({
        template: data.template ?? '',
        explain: data.explain,
        syntax_notes: data.syntax_notes,
        render_ok: data.render_ok,
      }),
      meta: {
        render_ok: data.render_ok,
        error: data.error,
        sample_output: data.sample_output,
        attempts: data.attempts,
      },
      parsed: {
        template: prettyTemplate(data.template ?? ''),
        explain: data.explain,
        syntax_notes: data.syntax_notes,
        render_ok: data.render_ok,
      },
    })
    // 竞态守卫：用户中途切换了会话 → 结果已落库到正确会话，提示不挂当前流
    const moved = snapshotConvId !== data.conversation_id
    conversationId.value = data.conversation_id
    if (moved) {
      ElMessage.info(`结果已存入会话 #${data.conversation_id}（已切换视图）`)
    }
    intent.value = ''
    await loadConversations()
  } finally {
    generating.value = false
    clearTask() // 任务已完成（或失败重试），清除任务登记
    // 失败/异常时移除未替换的乐观消息（成功路径已被真实消息替换）
    const idx = messages.value.findIndex((m) => m.id === pendingUserId)
    if (idx >= 0) messages.value.splice(idx, 1)
  }
}

function formatOutput(out: string): string {
  try {
    return JSON.stringify(JSON.parse(out), null, 2)
  } catch {
    return out
  }
}
</script>

<style scoped>
.aa-banner {
  margin-bottom: 12px;
  display: flex;
  align-items: center;
  gap: 8px;
}
.aa-current {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
.aa-conv-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 12px;
}
.aa-layout {
  display: flex;
  flex-direction: column;
  flex: 1;
  min-height: 0;
}
.aa-thread {
  flex: 1;
  min-height: 120px;
  overflow: auto;
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 6px;
  padding: 10px;
  margin-bottom: 12px;
  background: var(--el-fill-color-extra-light);
}
.aa-msg {
  margin-bottom: 12px;
}
.aa-user-bubble {
  background: var(--el-color-primary-light-9);
  border-radius: 6px;
  padding: 8px 10px;
  font-size: 12.5px;
  color: var(--el-text-color-primary);
  white-space: pre-wrap;
  word-break: break-all;
}
.aa-assistant-card {
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 6px;
  background: #fff;
  padding: 10px;
}
.aa-tags {
  display: flex;
  gap: 6px;
  margin-bottom: 6px;
}
.aa-err {
  margin-bottom: 6px;
}
.aa-section-title {
  font-size: 12.5px;
  font-weight: 600;
  margin: 8px 0 4px;
}
.aa-pre {
  background: var(--el-fill-color-light);
  border-radius: 4px;
  padding: 8px;
  font-size: 12px;
  max-height: 220px;
  overflow: auto;
  margin: 0;
  white-space: pre-wrap;
  word-break: break-all;
}
.aa-out {
  border: 1px dashed var(--el-border-color);
}
.aa-notes {
  margin: 0;
  padding-left: 18px;
  font-size: 12px;
  color: var(--el-text-color-regular);
}
.aa-notes li {
  margin-bottom: 2px;
}
.aa-apply-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 8px;
}
.aa-form {
  margin-top: 4px;
}
.aa-actions {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-shrink: 0;
  margin-top: 10px;
}
.aa-attempts {
  font-size: 12px;
  color: var(--el-text-color-secondary);
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.aa-explain {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
.aa-vars {
  display: flex;
  flex-direction: column;
  gap: 6px;
  width: 100%;
}
.aa-var-input {
  width: 320px;
}

/* 会话折叠交互（2026-08-31）：摘要行 + 展开正文 */
.aa-fold-head {
  display: flex;
  align-items: center;
  gap: 8px;
  cursor: pointer;
  user-select: none;
  padding: 2px 0;
}
.aa-assistant-card.is-folded {
  padding-bottom: 2px;
}
.aa-round {
  flex-shrink: 0;
  font-weight: 600;
  font-size: 13px;
  color: var(--el-text-color-primary);
}
/* 解释摘要：line-clamp 两行（单行截断展示不全——2026-08-31 用户反馈），
   hover 走 el-tooltip 看全文，展开态另有完整说明段 */
.aa-explain-clip {
  flex: 1;
  min-width: 0;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  font-size: 13px;
  line-height: 1.4;
  color: var(--el-text-color-secondary);
}
.aa-explain-label {
  display: inline-block;
  margin-right: 6px;
  padding: 0 4px;
  border-radius: 3px;
  background: var(--el-fill-color);
  color: var(--el-text-color-secondary);
  font-size: 11px;
  line-height: 18px;
}
.aa-explain-tip {
  max-width: 480px;
  line-height: 1.5;
}
.aa-fold-arrow {
  flex-shrink: 0;
  color: var(--el-text-color-secondary);
  transition: transform 0.2s;
}
.aa-fold-arrow.open {
  transform: rotate(180deg);
}

/* 应用按钮虫子图标（内联 SVG 与 EP 图标对齐） */
.aa-bug-icon {
  width: 1em;
  height: 1em;
  margin-right: 4px;
  vertical-align: -0.125em;
}
/* 生成中任务状态占位卡（2026-08-31） */
.aa-generating {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 12px;
  margin-top: 4px;
  border: 1px dashed var(--el-border-color);
  border-radius: 6px;
  color: var(--el-text-color-secondary);
  font-size: 13px;
  background: var(--el-fill-color-extra-light);
}
.aa-dots {
  display: inline-flex;
  gap: 4px;
}
.aa-dots i {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--el-color-primary);
  animation: aa-bounce 1.2s infinite ease-in-out;
}
.aa-dots i:nth-child(2) { animation-delay: 0.15s; }
.aa-dots i:nth-child(3) { animation-delay: 0.3s; }
@keyframes aa-bounce {
  0%, 80%, 100% { transform: scale(0.6); opacity: 0.4; }
  40% { transform: scale(1); opacity: 1; }
}
/* 头部区块不参与压缩，保证输入区始终贴底固定 */
.aa-banner,
.aa-conv-bar,
.aa-form {
  flex-shrink: 0;
}
</style>

<style>
/* 抽屉满高弹性布局：EP Drawer 会 teleport 到 body，scoped :deep 与
   body-style 都够不到 .el-drawer__body（2026-08-31 两次修复失败根因），
   只能用全局类选择器。min-height:0 是关键——body 作为 flex 子项默认
   min-height:auto 会被消息内容撑高，把底部输入区挤出视口。 */
.el-drawer.ai-assist-drawer .el-drawer__body {
  display: flex;
  flex-direction: column;
  overflow: hidden;
  min-height: 0;
  height: auto;
}
</style>
