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

      <!-- 消息流 -->
      <div v-if="messages.length" ref="threadRef" class="aa-thread">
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
                      @click="$emit('apply', m.parsed.template, 'try')">保存并试一试</el-button>
                  </el-tooltip>
                  <el-tooltip content="填进编辑器并立即保存，不打开试一试" placement="top">
                    <el-button size="small" :disabled="!m.parsed?.render_ok"
                      @click="$emit('apply', m.parsed.template, 'save')">填入并保存</el-button>
                  </el-tooltip>
                  <el-tooltip content="只填进编辑器（不保存），可继续编辑后再手动保存" placement="top">
                    <el-button size="small" plain :disabled="!m.parsed?.render_ok"
                      @click="$emit('apply', m.parsed.template, 'editor')">仅填入</el-button>
                  </el-tooltip>
                </div>
              </template>
            </div>
          </template>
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
import { computed, nextTick, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { confirmAction } from '@/utils/confirm'
import { prettyTemplate } from '@/utils/templateFormat'
import { ArrowDown, Delete, Plus, Promotion } from '@element-plus/icons-vue'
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
/* 满高弹性布局（2026-08-31 用户反馈：发送按钮下方留白过多）：
   消息流 flex:1 撑满剩余高度滚动，输入区/按钮贴底 */
:deep(.el-drawer__body) {
  display: flex;
  flex-direction: column;
  overflow: hidden;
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
</style>
