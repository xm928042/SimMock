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
          @change="onSelectConversation">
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
        <el-tooltip content="会话历史：按时间查看全部会话，可打开或恢复追踪" placement="top">
          <span class="aa-hist-badge" :class="{ 'has-notify': hasUnread }">
            <el-badge :value="notifyCount" :hidden="notifyCount <= 0">
              <el-button size="small" :icon="Clock" aria-label="会话历史" @click="openHistory" />
            </el-badge>
          </span>
        </el-tooltip>
      </div>

      <!-- 消息流 -->
      <div v-if="messages.length || showGeneratingCard" ref="threadRef" class="aa-thread">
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
                <!-- 思考过程：生成过程节点（每轮模板产物与错误），默认折叠 -->
                <div v-if="m.meta?.thinking_nodes?.length" class="aa-thinking">
                  <div class="aa-thinking-head" @click="m.thinkingOpen = !m.thinkingOpen">
                    <span class="aa-thinking-title">思考过程（{{ m.meta.thinking_nodes.length }} 轮）</span>
                    <el-icon class="aa-fold-arrow" :class="{ open: m.thinkingOpen }"><arrow-down /></el-icon>
                  </div>
                  <div v-if="m.thinkingOpen" class="aa-thinking-body">
                    <div v-for="(n, i) in m.meta.thinking_nodes" :key="i" class="aa-think-node">
                      <div class="aa-think-note">{{ n.note }}</div>
                      <template v-if="n.reasoning">
                        <div class="aa-think-label">思考</div>
                        <pre class="aa-gen-node-preview">{{ n.reasoning }}</pre>
                      </template>
                      <template v-if="n.output">
                        <div class="aa-think-label">输出</div>
                        <pre class="aa-gen-node-preview">{{ n.output }}</pre>
                      </template>
                    </div>
                  </div>
                </div>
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
        <!-- 任务状态占位卡：发起视图或该会话有追踪中任务时显示（打开空白会话也能看到生成中状态） -->
        <div v-if="showGeneratingCard" class="aa-generating">
          <div class="aa-gen-head">
            <span class="aa-dots"><i></i><i></i><i></i></span>
            <span class="aa-gen-stage">{{
              generating && progress?.stage
                ? `${STAGE_LABELS[progress.stage] || '生成中'}${progress.round ? `（第 ${progress.round}/${progress.max_rounds || 3} 轮）` : ''} —— ${STAGE_TIPS[progress.stage] || ''}`
                : generating
                  ? 'AI 正在生成（多轮本地校验可能需要 1-2 分钟），关闭页面也不会丢失进度'
                  : '生成任务进行中，完成后会自动提醒您查看结果'
            }}</span>
            <el-button v-if="generating && currentAbort" size="small" type="danger" plain class="aa-stop"
              @click="stopGeneration">停止生成</el-button>
          </div>
          <el-progress
            v-if="generating && progress?.round"
            :percentage="Math.min(100, Math.round((progress.round / (progress.max_rounds || 3)) * 100))"
            :stroke-width="8"
            :show-text="false"
            class="aa-gen-bar"
          />
          <!-- 已完成节点：点击展开该轮"思考过程"（模板产物 + 错误），判断是否偏移 -->
          <div v-if="progress?.nodes?.length" class="aa-gen-nodes">
            <div v-for="n in progress.nodes" :key="n.round" class="aa-gen-node">
              <div class="aa-gen-node-head" @click="toggleNode(n.round)">
                <el-tag size="small" type="danger">第 {{ n.round }} 轮未通过</el-tag>
                <span class="aa-gen-node-note">{{ n.note }}</span>
                <el-icon class="aa-gen-node-arrow"><arrow-down /></el-icon>
              </div>
              <pre v-if="expandedNodes.has(n.round!) && n.preview" class="aa-gen-node-preview">{{ n.preview }}</pre>
            </div>
          </div>
          <div v-if="stalled" class="aa-gen-stalled">
            ⚠ 该步骤耗时异常（超过单轮上限），可能是上游服务拥堵——可停止后重试
          </div>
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

      <!-- 会话历史：按时间倒序，状态标签 + 打开/恢复追踪 -->
      <el-dialog v-model="historyVisible" title="会话历史（按更新时间）" width="1100px" append-to-body
        class="aa-history-dialog">
        <div v-for="t in tasks.filter((x) => !x.conversationId)" :key="t.key" class="aa-task-row aa-task-new">
          <el-tag size="small" type="info">新会话</el-tag>
          <span class="aa-hist-title">{{ t.title || '（无描述）' }}</span>
          <el-tag size="small" type="success">生成中</el-tag>
        </div>
        <el-table :data="historyItems" v-loading="historyLoading" size="small" max-height="540" style="width: 100%">
          <el-table-column label="会话" width="96">
            <template #default="{ row }">
              <el-tag size="small" :type="unreadIds.includes(row.conversation_id) ? 'danger' : 'info'">
                #{{ row.conversation_id }}{{ unreadIds.includes(row.conversation_id) ? ' 未读' : '' }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="发送内容" min-width="280">
            <template #default="{ row }">
              <el-tooltip :content="row.intent" placement="top" :show-after="300"
                popper-class="aa-explain-tip" :disabled="!row.intent">
                <span class="aa-hist-title">{{ row.intent || '（无）' }}</span>
              </el-tooltip>
            </template>
          </el-table-column>
          <el-table-column label="状态" width="110">
            <template #default="{ row }">
              <el-tag size="small" :type="recordStatus(row).tag">{{ recordStatus(row).label }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="发送时间" width="160">
            <template #default="{ row }">{{ formatTime(row.created_at) }}</template>
          </el-table-column>
          <el-table-column label="操作" width="90" fixed="right">
            <template #default="{ row }">
              <el-button link size="small" type="primary" @click="openConversationById(row.conversation_id)">打开</el-button>
            </template>
          </el-table-column>
        </el-table>
        <div class="aa-hist-hint">每次发送一条记录（跨会话，最新在前）——生成结果总会存入对应会话，点「打开」查看。</div>
      </el-dialog>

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
import { INTENT_HINT, meaninglessIntent } from '@/utils/intentGuard'
import { formatTime } from '@/utils/datetime'
import { ArrowDown, Clock, Close, Delete, EditPen, Finished, Plus, Promotion } from '@element-plus/icons-vue'
import {
  aiStatus,
  aiTemplateAssist,
  listAIHistory,
  getGenerationProgress,
  type AiHistoryItem,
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
  thinkingOpen?: boolean
  meta?: {
    render_ok?: boolean | null
    error?: string | null
    sample_output?: string | null
    attempts?: number | null
    thinking_nodes?: { round?: number; note?: string; output?: string; reasoning?: string }[]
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
const generatingConvId = ref<number | null>(null) // 生成所属会话（占位卡只在该会话显示）
const currentAbort = ref<AbortController | null>(null)
// 生成进度（后端真实阶段：generating/validating/repairing；3s 轮询）
const progress = ref<{
  stage?: string
  round?: number
  max_rounds?: number
  updated_at?: number
  nodes?: { round?: number; stage?: string; note?: string; preview?: string }[]
} | null>(null)
// 展开的节点（查看该轮模板产物）
const expandedNodes = ref<Set<number>>(new Set())

function toggleNode(round: number | undefined) {
  if (round === undefined) return
  const s = new Set(expandedNodes.value)
  if (s.has(round)) s.delete(round)
  else s.add(round)
  expandedNodes.value = s
}
let progressTimer: ReturnType<typeof setInterval> | null = null

const STAGE_LABELS: Record<string, string> = {
  generating: 'AI 生成中',
  validating: '本地试运行校验中',
  repairing: '回喂修复中',
}
const STAGE_TIPS: Record<string, string> = {
  generating: '模型正在生成模板（思考模型较慢属正常）',
  validating: '生成完成，正在本地真实渲染校验',
  repairing: '上一轮未通过，正在把错误回喂给模型修复',
}

function startProgressPolling() {
  stopProgressPolling()
  progressTimer = setInterval(async () => {
    if (!generating.value || !generatingConvId.value) return
    try {
      const { data } = await getGenerationProgress(props.projectId, generatingConvId.value)
      if (data.active) {
        if ((data.nodes?.length || 0) !== (progress.value?.nodes?.length || 0)) {
          expandedNodes.value = new Set()
        }
        progress.value = data
        // 卡顿判断：后端 updated_at 距今超过单轮 LLM 上限（60s）+ 余量
        if (data.updated_at && Date.now() / 1000 - data.updated_at > 75) {
          stalled.value = true
        }
      }
    } catch {
      /* 静默 */
    }
  }, 3000)
}

function stopProgressPolling() {
  if (progressTimer) {
    clearInterval(progressTimer)
    progressTimer = null
  }
  progress.value = null
  stalled.value = false
}

const stalled = ref(false)

/** 停止生成：取消等待中的请求；后端结果仍会落库（可在任务栏/会话里查看） */
function stopGeneration() {
  currentAbort.value?.abort()
}

// ===== 任务状态（2026-08-31）：刷新可恢复 + 多任务并行 =====
// 生成请求发往后端即开始落库（用户刷新/关闭，结果仍会存入会话）。
// 任务按项目分桶存 localStorage；任务栏逐条展示，轮询发现新回复后
// 自动移除该条并提示，全部完成后收起。
const TASK_KEY = 'mockapi:ai-tasks'
const UNREAD_KEY = 'mockapi:ai-unread'
const TASK_TTL_MS = 30 * 60 * 1000

interface AiTask {
  key: string
  projectId: number
  conversationId: number // 0 = 新会话（结果会话 ID 由后端生成）
  assistantCount: number
  startedAt: number
  /** 会话内容摘要（生成时的需求文本；新会话结果会话标题未知时展示它） */
  title: string
}

const tasks = ref<AiTask[]>([])
const checkingKey = ref('')
let pollTimer: ReturnType<typeof setInterval> | null = null

function readAllTasks(): Record<string, AiTask[]> {
  try {
    return JSON.parse(localStorage.getItem(TASK_KEY) || '{}')
  } catch {
    return {}
  }
}

function syncTasks() {
  const all = readAllTasks()
  const now = Date.now()
  tasks.value = (all[String(props.projectId)] || []).filter(
    (t) => now - t.startedAt <= TASK_TTL_MS,
  )
}

function readUnread(): number[] {
  try {
    return (JSON.parse(localStorage.getItem(UNREAD_KEY) || '{}') as Record<string, number[]>)[
      String(props.projectId)
    ] || []
  } catch {
    return []
  }
}

function persistUnread(ids: number[]) {
  try {
    const all = JSON.parse(localStorage.getItem(UNREAD_KEY) || '{}') as Record<string, number[]>
    all[String(props.projectId)] = ids
    localStorage.setItem(UNREAD_KEY, JSON.stringify(all))
  } catch {
    /* 写不进就算了 */
  }
}

function markUnread(conversationId: number) {
  const ids = readUnread()
  if (!ids.includes(conversationId)) persistUnread([...ids, conversationId])
  syncUnread()
}

function clearUnread(conversationId: number) {
  const ids = readUnread()
  if (ids.includes(conversationId)) {
    persistUnread(ids.filter((i) => i !== conversationId))
  }
  syncUnread()
}

function syncUnread() {
  unreadIds.value = readUnread()
}

const unreadIds = ref<number[]>([])
/** 历史图标角标：追踪中的任务 + 未读新结果（去重） */
const notifyCount = computed(() => {
  const tracked = tasks.value.map((t) => t.conversationId)
  const extraUnread = unreadIds.value.filter((id) => !tracked.includes(id))
  return tracked.length + extraUnread.length
})
/** 闪烁只表示"有未读新结果"——追踪中任务不闪，避免一直闪 */
const hasUnread = computed(() => unreadIds.value.length > 0)

/** 生成中占位卡：发起视图或当前会话有追踪中任务（打开空会话也能看到生成中状态） */
const showGeneratingCard = computed(
  () =>
    (generating.value && conversationId.value === generatingConvId.value) ||
    tasks.value.some((t) => t.conversationId === conversationId.value),
)

function persistTasks() {
  const all = readAllTasks()
  // 保留其它项目任务，当前项目以内存为准
  const others = Object.fromEntries(
    Object.entries(all).filter(([pid]) => Number(pid) !== props.projectId),
  )
  localStorage.setItem(TASK_KEY, JSON.stringify({ ...others, [String(props.projectId)]: tasks.value }))
}

function writeTask(conversationId: number, assistantCount: number, title: string) {
  syncTasks()
  const task: AiTask = {
    key: `${conversationId}-${Date.now()}`,
    projectId: props.projectId,
    conversationId,
    assistantCount,
    startedAt: Date.now(),
    title: title.slice(0, 60),
  }
  // 同一会话重复生成 → 覆盖旧任务；新会话（0）每次都是新任务
  const idx = conversationId
    ? tasks.value.findIndex((t) => t.conversationId === conversationId)
    : -1
  if (idx >= 0) tasks.value.splice(idx, 1, task)
  else tasks.value.push(task)
  persistTasks()
  return task.key
}

function removeTask(key: string) {
  tasks.value = tasks.value.filter((t) => t.key !== key)
  persistTasks()
  if (!tasks.value.length) stopPolling()
}


/** 抽屉打开时同步任务栏并立即检查：已完成 → 主动提醒「请查看」；
 *  未完成 → 继续轮询（2026-08-31 用户反馈：之前打开毫无反应） */
function checkTasksOnOpen() {
  syncTasks()
  syncUnread()
  if (tasks.value.length) void autoCheckTasks()
}

async function autoCheckTasks() {
  for (const t of [...tasks.value]) {
    try {
      const done = await pollOnce(t, false) // 只提醒不跳转，是否查看由用户决定
      if (done !== null) markUnread(done)
    } catch {
      /* 单个任务检查失败静默 */
    }
  }
  if (tasks.value.length) startPolling()
}

/** 单次检查一个任务。
 *  返回：完成的会话 ID（无则 null）。jump=是否自动跳转加载结果——
 *  跳转即用户已看到，不计未读；仅"只提醒不跳转"（打开抽屉自动检查）
 *  才记未读，由调用方在完成后 markUnread。
 *  僵尸任务清理：消息数没变且会话在任务发起后没有任何更新
 *  （后端未落库/请求中断）→ 判定已结束，自动移除，不再永远"追踪中"。 */
async function pollOnce(t: AiTask, jump = true): Promise<number | null> {
  if (t.conversationId) {
    const { data } = await getAIConversationMessages(t.projectId, t.conversationId)
    const count = data.messages.filter((m) => m.role === 'assistant').length
    if (count <= t.assistantCount) {
      // 消息数没变：查会话列表的 updated_at——任务发起后没更新过 = 后端已放弃
      const { data: convs } = await listAIConversations(t.projectId, 'template')
      const cv = convs.find((c) => c.id === t.conversationId)
      if (t.startedAt && (!cv?.updated_at || parseUtc(cv.updated_at) < t.startedAt)) {
        removeTask(t.key)
        ElMessage.info(`会话 #${t.conversationId} 的任务已结束（无新结果）`)
      }
      return null
    }
    removeTask(t.key)
    if (jump) {
      ElMessage.success(`会话 #${t.conversationId} 生成已完成，已加载最新结果`)
      if (conversationId.value !== t.conversationId) await onSelectConversation(t.conversationId)
    } else {
      ElMessage.success(`AI 任务已完成（会话 #${t.conversationId}），请查看`)
    }
    return t.conversationId
  }
  // 新会话：按会话列表 updated_at 定位结果会话
  const { data } = await listAIConversations(t.projectId, 'template')
  const hit = data.find((cv) => cv.updated_at && Date.parse(cv.updated_at) >= t.startedAt - 5000)
  if (!hit) return null
  removeTask(t.key)
  if (jump) {
    ElMessage.success(`生成已完成（会话 #${hit.id}），已加载最新结果`)
    await onSelectConversation(hit.id)
  } else {
    ElMessage.success(`AI 任务已完成（会话 #${hit.id}），请查看`)
  }
  return hit.id
}

/** 历史面板按会话 ID 查看结果（模板表达式是 JS，find 非空断言放脚本里） */
async function gotoTaskOf(convId: number) {
  const t = tasks.value.find((x) => x.conversationId === convId)
  if (!t) return
  await gotoTask(t)
}

/** 任务栏「查看结果」：立即跳转检查一次；仍在后台跑则启动轮询等待 */
async function gotoTask(t: AiTask) {
  checkingKey.value = t.key
  try {
    if (t.conversationId) {
      conversationId.value = t.conversationId
      await onSelectConversation(t.conversationId)
    }
    if (await pollOnce(t)) return
    startPolling()
    ElMessage.info('生成仍在后台进行中，完成后将自动加载并提示（可放心关闭抽屉）')
  } finally {
    checkingKey.value = ''
  }
}

// ===== 会话历史面板：按时间展示全部会话，可打开/恢复追踪 =====
const historyVisible = ref(false)

const historyItems = ref<AiHistoryItem[]>([])
const historyLoading = ref(false)

/** 后端时间字符串是无时区标记的 UTC（naive）——必须补 Z 按 UTC 解析，
 *  否则 Date.parse 按本地时区解析会差 8 小时（僵尸判定/活跃判定全部失真） */
function parseUtc(s?: string | null): number {
  if (!s) return NaN
  if (s.includes('+') || s.endsWith('Z')) return Date.parse(s)
  return Date.parse(s.replace(' ', 'T') + 'Z')
}

/** 记录行状态：生成中（尚无回复）/ 通过 / 未通过 */
function recordStatus(row: AiHistoryItem): { label: string; tag: 'success' | 'danger' | 'warning' } {
  if (row.render_ok === true) return { label: '试运行通过', tag: 'success' }
  if (row.render_ok === false) return { label: '未通过', tag: 'danger' }
  return { label: '生成中', tag: 'warning' }
}
/** 打开指定会话（历史记录行）：必须显式设置 conversationId——
 *  onSelectConversation 只加载消息不改 v-model，漏掉会导致下拉
 *  停留在旧会话、生成中占位卡丢失（2026-08-31 用户实测） */
async function openConversationById(convId: number) {
  historyVisible.value = false
  conversationId.value = convId
  await onSelectConversation(convId)
}

async function openHistory() {
  historyVisible.value = true
  historyLoading.value = true
  try {
    const { data } = await listAIHistory(props.projectId, 50)
    historyItems.value = data
  } catch {
    historyItems.value = []
  } finally {
    historyLoading.value = false
  }
}

async function openConversation(cv: AIConversationBrief) {
  historyVisible.value = false
  await onSelectConversation(cv.id)
}

function startPolling() {
  stopPolling()
  pollTimer = setInterval(async () => {
    for (const t of [...tasks.value]) {
      try {
        await pollOnce(t)
      } catch {
        /* 单个任务轮询失败静默重试 */
      }
    }
    if (!tasks.value.length) stopPolling()
  }, 8000)
}

function stopPolling() {
  if (pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
}

watch(
  () => props.visible,
  (v) => {
    if (v) checkTasksOnOpen()
    else stopPolling() // 关抽屉保留任务（后台可能还在跑），只停轮询
  },
)
checkTasksOnOpen()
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
  clearUnread(id)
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
  // 意图守卫：无意义输入（纯数字/重复字符）直接引导，不烧 LLM 调用
  if (meaninglessIntent(intent.value)) {
    ElMessage.warning(INTENT_HINT)
    return
  }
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
  startProgressPolling()
  let cancelled = false // 停止的请求：后端仍可能落库，任务保留待提醒
  const snapshotConvId = conversationId.value
  generatingConvId.value = snapshotConvId
  currentAbort.value = new AbortController()
  // 任务登记：刷新/关闭后任务栏可找回（结果总会落库不丢失）
  const taskKey = writeTask(
    snapshotConvId,
    messages.value.filter((m) => m.role === 'assistant').length,
    intent.value,
  )
  // 新会话场景：后端在请求开始时就落库会话+用户消息——稍后刷新下拉，
  // 按标题找到刚创建的会话，把任务/生成状态/视图都切换过去，
  // 用户即可在该会话里看到自己的提问 + 生成中占位卡 + 停止按钮
  if (!snapshotConvId) {
    setTimeout(async () => {
      await loadConversations()
      const prefix = intent.value.trim().slice(0, 20)
      if (!prefix) return
      const hit = [...conversations.value]
        .filter((cv) => cv.kind === 'template' && (cv.title || '').startsWith(prefix))
        .sort((a, b) => Date.parse(b.updated_at || '') - Date.parse(a.updated_at || ''))[0]
      if (!hit) return
      const t = tasks.value.find((x) => x.conversationId === 0)
      if (t) {
        t.conversationId = hit.id
        persistTasks()
      }
      generatingConvId.value = hit.id
      // 视图与下拉都切到真实会话（user 消息已落库，打开即见提问+生成中状态）
      conversationId.value = hit.id
      await onSelectConversation(hit.id)
    }, 1500)
  }
  // 乐观上屏：用户消息先显示，失败在 finally 移除
  const pendingUserId = 'pending-u'
  messages.value.push({ id: pendingUserId, role: 'user', content: intent.value })
  scrollThread()
  try {
    const bank: Record<string, string> = {}
    for (const [k, v] of Object.entries(sampleVars.value)) bank[k] = v
    const { data } = await aiTemplateAssist(
      props.projectId,
      {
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
      },
      { signal: currentAbort.value?.signal },
    )
    lastResult.value = data
    // 用真实落库结果替换乐观消息；若中途已切到结果会话视图（user 消息
    // 已由后端落库），重拉消息而不是本地 push——避免重复气泡
    if (conversationId.value === data.conversation_id) {
      // 已在结果会话视图：重拉后端落库的 user+assistant 消息（后端已落库，
      // 不能再本地 push assistant——否则同一回复显示两遍，2026-09-01 用户实测）
      const idx = messages.value.findIndex((m) => m.id === pendingUserId)
      if (idx >= 0) messages.value.splice(idx, 1)
      await onSelectConversation(data.conversation_id)
      foldAllButLast()
    } else {
      // 本地组装（用户中途切走了，结果会话不在当前视图）
      const idx = messages.value.findIndex((m) => m.id === pendingUserId)
      if (idx >= 0) messages.value.splice(idx, 1, { id: 'u' + Date.now(), role: 'user', content: intent.value })
      else messages.value.push({ id: 'u' + Date.now(), role: 'user', content: intent.value })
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
        thinking_nodes: data.thinking_nodes,
      },
        parsed: {
          template: prettyTemplate(data.template ?? ''),
          explain: data.explain,
          syntax_notes: data.syntax_notes,
          render_ok: data.render_ok,
        },
      })
    }
    // 竞态守卫：用户中途切换了会话 → 结果已落库到正确会话，提示不挂当前流
    const moved = snapshotConvId !== data.conversation_id
    conversationId.value = data.conversation_id
    if (moved) {
      ElMessage.info(`结果已存入会话 #${data.conversation_id}（已切换视图）`)
    }
    intent.value = ''
    await loadConversations()
  } catch (e) {
    const err = e as { code?: string; name?: string }
    if (err?.code === 'ERR_CANCELED' || err?.name === 'CanceledError') {
      cancelled = true
      // 后端已协作式取消（客户端断开 → 生成循环中止并落"已停止"标记），
      // 任务彻底移除：停止 = 用户明确不要了
      ElMessage.info('已停止生成')
    }
    // 其它错误已由 axios 拦截器统一提示，这里吞掉避免 unhandled rejection
  } finally {
    generating.value = false
    generatingConvId.value = null
    currentAbort.value = null
    stopProgressPolling()
    removeTask(taskKey) // 成功/失败/停止都移除：停止语义 = 彻底终止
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
.aa-stop {
  margin-left: auto;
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

/* 会话历史面板 */
.aa-task-row {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 4px;
  margin-bottom: 6px;
  border: 1px dashed var(--el-border-color);
  border-radius: 4px;
  font-size: 13px;
}
.aa-task-new .aa-hist-title {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--el-text-color-regular);
}
.aa-hist-id {
  color: var(--el-text-color-secondary);
  font-size: 12px;
  margin-right: 6px;
}
.aa-hist-title {
  color: var(--el-text-color-primary);
}
.aa-history-dialog .aa-hist-title {
  white-space: normal;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  line-height: 1.4;
}
.aa-hist-hint {
  margin-top: 8px;
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

/* 生成进度条与卡顿提示 */
.aa-gen-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.aa-gen-stage {
  flex: 1;
  min-width: 0;
}
.aa-gen-bar {
  margin-top: 6px;
}
.aa-gen-stalled {
  margin-top: 6px;
  font-size: 12px;
  color: var(--el-color-warning);
}

/* 生成节点列表（每轮思考过程，点击展开） */
.aa-gen-nodes {
  margin-top: 8px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.aa-gen-node {
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 4px;
  overflow: hidden;
}
.aa-gen-node-head {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 4px 8px;
  cursor: pointer;
  background: var(--el-fill-color-light);
}
.aa-gen-node-note {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
.aa-gen-node-arrow {
  color: var(--el-text-color-secondary);
}
.aa-gen-node-preview {
  margin: 0;
  padding: 8px;
  background: #fafafa;
  font-size: 12px;
  max-height: 200px;
  overflow: auto;
  white-space: pre-wrap;
  word-break: break-all;
  border-top: 1px solid var(--el-border-color-lighter);
}

.aa-think-label {
  font-size: 12px;
  font-weight: 600;
  color: var(--el-text-color-secondary);
  margin: 6px 0 2px;
}
</style>

<style>
/* 抽屉满高弹性布局：EP Drawer 会 teleport 到 body，scoped :deep 与
   body-style 都够不到 .el-drawer__body（2026-08-31 两次修复失败根因），
   只能用全局类选择器。min-height:0 是关键——body 作为 flex 子项默认
   min-height:auto 会被消息内容撑高，把底部输入区挤出视口。 */
/* 历史图标：有未读新结果时红色脉冲（与工具栏 AI 助手按钮同款提醒） */
@keyframes aa-btn-alert {
  0%, 100% {
    box-shadow: 0 0 0 0 rgba(245, 108, 108, 0);
    background-color: transparent;
  }
  50% {
    box-shadow: 0 0 0 5px rgba(245, 108, 108, 0.28);
    background-color: var(--el-color-danger-light-9);
  }
}
.ai-assist-drawer .has-notify .el-button {
  border-color: var(--el-color-danger);
  animation: aa-btn-alert 1.2s infinite ease-in-out;
}
/* 角标数字稳定显示，不参与脉冲 */
.ai-assist-drawer .has-notify .el-badge__content {
  animation: none;
}
/* 角标只展示不交互，否则会挡住历史按钮的点击 */
.ai-assist-drawer .el-badge__content {
  pointer-events: none;
}
/* tooltip popper 挂在 body 下：scoped 限宽无效（曾致长解释横向全屏），
   全局限宽限高 + 滚动，内容短则自适应收缩 */
.el-popper.aa-explain-tip {
  box-sizing: border-box; /* content-box 默认会让 padding 撑破 max-width（444>420 实测） */
  max-width: 420px;
  max-height: 220px;
  overflow: auto;
  line-height: 1.5;
  word-break: break-word;
}
/* 会话历史对话框：高个子、无横向滚动（描述列弹性吸收剩余宽度） */
.aa-history-dialog {
  max-width: 92vw;
}
.aa-history-dialog .el-dialog__body {
  padding-top: 8px;
}
.aa-history-dialog .el-table__body-wrapper {
  overflow-x: hidden;
}
.el-drawer.ai-assist-drawer .el-drawer__body {
  display: flex;
  flex-direction: column;
  overflow: hidden;
  min-height: 0;
  height: auto;
}

/* 会话历史面板 */
.aa-task-row {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 4px;
  margin-bottom: 6px;
  border: 1px dashed var(--el-border-color);
  border-radius: 4px;
  font-size: 13px;
}
.aa-task-new .aa-hist-title {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--el-text-color-regular);
}
.aa-hist-id {
  color: var(--el-text-color-secondary);
  font-size: 12px;
  margin-right: 6px;
}
.aa-hist-title {
  color: var(--el-text-color-primary);
}
.aa-history-dialog .aa-hist-title {
  white-space: normal;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  line-height: 1.4;
}
.aa-hist-hint {
  margin-top: 8px;
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

/* 生成进度条与卡顿提示 */
.aa-gen-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.aa-gen-stage {
  flex: 1;
  min-width: 0;
}
.aa-gen-bar {
  margin-top: 6px;
}
.aa-gen-stalled {
  margin-top: 6px;
  font-size: 12px;
  color: var(--el-color-warning);
}

/* 生成节点列表（每轮思考过程，点击展开） */
.aa-gen-nodes {
  margin-top: 8px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.aa-gen-node {
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 4px;
  overflow: hidden;
}
.aa-gen-node-head {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 4px 8px;
  cursor: pointer;
  background: var(--el-fill-color-light);
}
.aa-gen-node-note {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
.aa-gen-node-arrow {
  color: var(--el-text-color-secondary);
}
.aa-gen-node-preview {
  margin: 0;
  padding: 8px;
  background: #fafafa;
  font-size: 12px;
  max-height: 200px;
  overflow: auto;
  white-space: pre-wrap;
  word-break: break-all;
  border-top: 1px solid var(--el-border-color-lighter);
}

.aa-think-label {
  font-size: 12px;
  font-weight: 600;
  color: var(--el-text-color-secondary);
  margin: 6px 0 2px;
}
</style>
