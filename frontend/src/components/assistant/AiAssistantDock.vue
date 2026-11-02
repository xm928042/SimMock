<!--
  全局 AI 助手面板（悬浮球 + 面板）。

  设计口径（spec D2/M8）：
  - 全局唯一、跟着人走：切页面不丢会话，只有用户点「新开会话」才断开；
  - 每次发送都带上当前页面上下文（route / project_id / api_id）；
  - 手册引用点击后走 inject('openManual')（抽屉挂在 App.vue，见 Task 12）；
  - 跳转是 router.push，不是给用户一条链接。
-->
<template>
  <div class="ai-dock">
    <!-- 收起态：悬浮球 -->
    <button
      v-if="!store.open"
      class="ai-ball"
      type="button"
      :aria-label="t('aiAssistant.button')"
      :title="t('aiAssistant.button')"
      @click="toggle"
    >
      <el-icon :size="22"><ChatDotRound /></el-icon>
    </button>

    <!-- 展开态：面板 -->
    <section
      v-else
      class="ai-panel"
      role="dialog"
      :aria-label="t('aiAssistant.title')"
      @keydown.esc="store.closeAssistant()"
    >
      <header class="ai-head">
        <div class="ai-brand">
          <span class="ai-brand-mark"><el-icon><ChatDotRound /></el-icon></span>
          <span class="ai-head-main">
            <span class="ai-title">{{ t('aiAssistant.title') }}</span>
            <span class="ai-online"><i />{{ t('aiAssistant.online', '在线') }}</span>
          </span>
        </div>
        <div class="ai-head-acts">
          <button class="ai-icon-btn" type="button" :aria-label="t('aiAssistant.history')" :class="{ active: historyOpen }" @click="historyOpen = !historyOpen"><el-icon><Clock /></el-icon></button>
          <button class="ai-icon-btn" type="button" :aria-label="t('aiAssistant.newChat')" @click="startNewChat()"><el-icon><Plus /></el-icon></button>
          <button class="ai-icon-btn" type="button" :aria-label="t('aiAssistant.close')" @click="store.closeAssistant()"><el-icon><Close /></el-icon></button>
        </div>
      </header>
      <div class="ai-session-bar">
        <span class="session-title">{{ t('aiAssistant.currentConversation', '当前会话') }}：{{ activeConversationTitle }}</span>
        <div class="session-modes">
          <button type="button" :class="{ selected: viewMode === 'chat' }" @click="viewMode = 'chat'">{{ t('aiAssistant.chatTab') }}</button>
          <button type="button" :class="{ selected: viewMode === 'tasks' }" @click="viewMode = 'tasks'">{{ t('aiAssistant.tasksTab') }}</button>
        </div>
      </div>
      <div class="ai-content">
        <aside v-if="historyOpen" class="ai-history">
          <div class="ai-history-head"><strong>{{ t('aiAssistant.history') }}</strong><button class="ai-icon-btn" type="button" @click="historyOpen = false"><el-icon><Close /></el-icon></button></div>
          <el-input
            v-model="historyQuery"
            size="small"
            clearable
            :placeholder="t('aiAssistant.searchHistory', '搜索会话…')"
            @keydown.enter.prevent="searchHistory"
            @clear="searchHistory"
          />
          <div class="ai-history-list">
            <template v-for="group in conversationGroups" :key="group.key">
              <div class="history-group-title">{{ group.label }}</div>
              <div v-for="item in group.items" :key="item.id" class="ai-history-entry" :class="{ selected: item.id === store.conversationId }">
                <el-input v-if="editingConversationId === item.id" v-model="editingTitle" size="small" @keydown.enter.prevent="saveConversationTitle(item.id)" />
                <button v-else type="button" class="ai-history-row" @click="onSelectConversation(item.id)">
                  <span>{{ item.title || ('#' + item.id) }}</span>
                  <small>{{ formatHistoryTime(item.updated_at) }}</small>
                </button>
                <span class="history-actions">
                  <button v-if="editingConversationId === item.id" type="button" :aria-label="t('aiAssistant.saveTitle')" @click="saveConversationTitle(item.id)"><el-icon><Check /></el-icon></button>
                  <button v-else type="button" :aria-label="t('aiAssistant.rename')" @click="beginRename(item.id, item.title)"><el-icon><EditPen /></el-icon></button>
                  <button type="button" :aria-label="t('aiAssistant.deleteConversation')" @click="removeConversation(item.id)"><el-icon><Delete /></el-icon></button>
                </span>
              </div>
            </template>
            <p v-if="!filteredConversations.length" class="ai-history-empty">{{ t('aiAssistant.noHistory', '暂无历史会话') }}</p>
          </div>
        </aside>
        <div v-if="viewMode === 'chat'" ref="bodyEl" class="ai-body">
          <div v-if="!store.messages.length" class="ai-empty">
            <div class="welcome-mark"><el-icon><ChatDotRound /></el-icon></div>
            <strong>{{ t('aiAssistant.welcomeTitle') }}</strong>
            <p>{{ t('aiAssistant.empty') }}</p>
            <div class="quick-prompts">
              <button type="button" @click="useQuickPrompt('aiAssistant.quickCreateProject')">{{ t('aiAssistant.quickCreateProject') }}</button>
              <button type="button" @click="useQuickPrompt('aiAssistant.quickAddApi')">{{ t('aiAssistant.quickAddApi') }}</button>
              <button type="button" @click="useQuickPrompt('aiAssistant.quickCreateTemplate')">{{ t('aiAssistant.quickCreateTemplate') }}</button>
            </div>
          </div>
          <AssistantMessage v-for="(m, i) in store.messages" :key="m.id ?? ('local-' + i)" :message="m"
            @open-manual="openManual" @navigate="onNavigate"
            @action-confirm="(card) => void onActionConfirm(card, m)"
            @action-cancel="(card) => onActionCancel(card, m)"
            @action-grant="(card) => void onActionGrant(card, m)"
            @action-undo="(card) => void onActionUndo(card, m)"
            @action-retry="(card) => void store.hydrateActionCard(card)" />
        </div>
        <div v-else class="ai-task-body">
          <AiAssistantTaskFeed :refresh-key="taskRefreshKey" :conversation-id="store.conversationId" />
        </div>
      </div>

      <div v-if="store.config && !store.config.configured && !(store.context?.project_id == null && selectedModelId != null)" class="ai-warn">
        <span class="ai-warn-text">{{ t('aiAssistant.notConfigured') }}</span>
        <el-button size="small" @click="goSettings">{{ t('aiAssistant.settings') }}</el-button>
      </div>

      <div class="ai-model-row">
        <span>{{ t('aiAssistant.modelLabel') }}</span>
        <el-dropdown :disabled="store.context?.project_id != null" trigger="click" @command="onModelSelect">
          <button class="model-trigger" type="button" :disabled="store.context?.project_id != null" :title="store.context?.project_id != null ? t('aiAssistant.projectModelHint') : ''">
            <span>{{ selectedModelLabel }}</span>
            <el-icon><ArrowDown /></el-icon>
          </button>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item command="0">{{ t('aiAssistant.modelPersonalDefault') }}</el-dropdown-item>
              <el-dropdown-item v-for="item in modelOptions" :key="item.id" :command="String(item.id)">
                {{ item.name }} · {{ item.model }}
              </el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
      </div>
      <footer v-if="viewMode === 'chat'" class="ai-foot">
        <el-input
          ref="inputRef"
          v-model="draft"
          type="textarea"
          :rows="2"
          resize="none"
          :maxlength="MESSAGE_LIMIT"
          show-word-limit
          :placeholder="t('aiAssistant.placeholder')"
          @keydown.enter.exact.prevent="onEnter"
        />
        <el-button v-if="store.sending" @click="store.stop()">{{ t('aiAssistant.stop') }}</el-button>
        <el-button v-else type="primary" :disabled="!canSend" :loading="planning" @click="submit">
          {{ t('aiAssistant.send') }}
        </el-button>
      </footer>
    </section>
  </div>
</template>

<script setup lang="ts">
import { computed, inject, nextTick, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { ArrowDown, ChatDotRound, Check, Clock, Close, Delete, EditPen, Plus } from '@element-plus/icons-vue'

import AssistantMessage from '@/components/assistant/AssistantMessage.vue'
import AiAssistantTaskFeed from '@/components/assistant/AiAssistantTaskFeed.vue'
import { planV2Task } from '@/api/aiAssistantV2'
import { listMyAIConfigs, setMyAIConfig, type PersonalAIConfig } from '@/api/aiProviders'
import { ElMessage, ElMessageBox } from 'element-plus'
import { currentLocaleTag } from '@/locales'
import { deleteAssistantConversation, renameAssistantConversation, setAssistantConversationModel } from '@/api/aiAssistant'
import { useAssistantStore, type ChatItem } from '@/stores/assistant'
import { isNavigationIntent } from '@/utils/assistantIntents'
import { routeDiffCard } from '@/utils/assistantActionRoute'
import type { ActionCardState, AssistantContext } from '@/api/aiAssistant'

const { t } = useI18n()
const route = useRoute()
const router = useRouter()
const store = useAssistantStore()

// 手册抽屉由 App.vue 提供（Task 12）；默认空函数保证单独挂载时不炸
const openManual = inject<(anchor?: string) => void>('openManual', () => {})
// 个人 AI 配置由 App.vue 提供；不跳 /settings——那是管理员路由，非管理员
// 会被弹回项目列表，而这条横幅的目标人群恰恰是没有个人配置的普通用户。
const openPersonalAiSettings = inject<() => void>('openPersonalAiSettings', () => {})

const draft = ref('')
const planning = ref(false)
const historyOpen = ref(true)
const historyQuery = ref('')
const viewMode = ref<'chat' | 'tasks'>('chat')
const taskRefreshKey = ref(0)
const modelOptions = ref<PersonalAIConfig[]>([])
const selectedModelId = ref<number | null>(null)
const selectedModelLabel = computed(() => {
  if (store.context?.project_id != null) return store.config?.model || t('aiAssistant.modelDefault')
  if (selectedModelId.value != null) {
    const selected = modelOptions.value.find(item => item.id === selectedModelId.value)
    return selected ? `${selected.name} · ${selected.model}` : t('aiAssistant.modelUnavailable')
  }
  const personalDefault = modelOptions.value.find(item => item.is_default)
  return personalDefault ? `${personalDefault.name} · ${personalDefault.model}`
    : (store.config?.model || t('aiAssistant.modelDefault'))
}
const editingConversationId = ref<number | null>(null)
const editingTitle = ref('')
const filteredConversations = computed(() => store.conversations)
const conversationGroups = computed(() => {
  const today = new Date()
  today.setHours(0, 0, 0, 0)
  const yesterday = new Date(today)
  yesterday.setDate(yesterday.getDate() - 1)
  const week = new Date(today)
  week.setDate(week.getDate() - 7)
  const groups = new Map<string, { key: string; label: string; items: typeof filteredConversations.value }>()
  for (const item of filteredConversations.value) {
    const date = new Date(item.updated_at)
    const day = new Date(date)
    day.setHours(0, 0, 0, 0)
    const key = day >= today ? 'today' : day >= yesterday ? 'yesterday' : day >= week ? 'week' : 'earlier'
    if (!groups.has(key)) {
      const labels: Record<string, string> = {
        today: t('aiAssistant.historyToday'),
        yesterday: t('aiAssistant.historyYesterday'),
        week: t('aiAssistant.historyLast7Days'),
        earlier: t('aiAssistant.historyEarlier'),
      }
      groups.set(key, { key, label: labels[key], items: [] })
    }
    groups.get(key)!.items.push(item)
  }
  return [...groups.values()]
})
const activeConversationTitle = computed(() => store.conversations.find((item) => item.id === store.conversationId)?.title || t('aiAssistant.newChat'))
const bodyEl = ref<HTMLElement | null>(null)
const inputRef = ref<{ focus?: () => void } | null>(null)

/**
 * 单条消息的字符上限，必须与后端 `prompt.MESSAGE_LIMIT` 一致
 * （守卫 scripts/ai-assistant-dock.test.mts 直接读后端源码对账）。
 *
 * 后端会按同一个数截断，所以超出的部分即使发出去也到不了模型 ——
 * 在前端挡住，用户当场看得见被截了，而不是发完才发现答案对不上。
 */
const MESSAGE_LIMIT = 4000

const canSend = computed(() => {
  const text = draft.value.trim()
  if (!text || planning.value) return false
  // 导航不调用模型：无 AI 配置时「打开审计」也必须能发（C2 是读类能力）
  if (isNavigationIntent(text)) return true
  if (store.context?.project_id == null && selectedModelId.value != null) return true
  return store.config?.configured !== false
})

/** 当前页面上下文；不在项目/接口页时对应 id 为 null。 */
function currentContext(): AssistantContext {
  const params = route.params as Record<string, string | string[] | undefined>
  return {
    route: route.path,
    project_id: Number(params.id) || null,
    api_id: Number(params.apiId) || null,
  }
}

function toggle() {
  void store.openAssistant(currentContext())
}

function useQuickPrompt(key: string) {
  draft.value = t(key)
  void nextTick(() => inputRef.value?.focus?.())
}

// 上下文随页面更新（spec D3）：会话不丢，但提问打向当前这一页。
// 只在打开面板时取一次的话，从项目 A 切到项目 B 后问「这个接口」仍查 A。
watch(
  () => route.fullPath,
  () => store.updateContext(currentContext()),
)

/** 回车发送，但输入法组词时不发。
 *
 * 拼音输入中按回车是「选候选词」，此时 keydown 带 isComposing（部分浏览器
 * 是 keyCode 229）。不挡的话半成品拼音被当成消息发出，草稿还清空 ——
 * 中文用户每条消息都可能踩到。
 */
function onEnter(e: KeyboardEvent) {
  if (e.isComposing || e.keyCode === 229) return
  void submit()
}

async function submit() {
  const text = draft.value.trim()
  if (!canSend.value || !text) return
  draft.value = ''
  if (isNavigationIntent(text)) {
    const selectedForScope = store.context?.project_id == null ? selectedModelId.value : undefined
    const ok = await store.send(text, selectedForScope)
    if (!ok && !draft.value) draft.value = text
    return
  }
  planning.value = true
  try {
    const result = await planV2Task({
      message: text,
      project_id: store.context?.project_id ?? null,
      conversation_id: store.conversationId,
      context: store.context ?? {},
      locale: currentLocaleTag(),
      ...(store.context?.project_id == null ? { selected_config_id: selectedModelId.value } : {}),
    })
    taskRefreshKey.value += 1
    viewMode.value = 'tasks'
    await store.refreshConversations()
    await store.selectConversation(result.conversation_id)
  } catch {
    if (!draft.value) draft.value = text
    // Refresh safe model options so a revoked selection is visibly marked
    // unavailable instead of silently presenting the old model label.
    await loadModelOptions()
  } finally {
    planning.value = false
  }
}

async function loadModelOptions() {
  // Project-scoped AI resolution follows the project's authorized binding queue.
  // The personal selector only controls global actions; do not offer a choice
  // that the project resolver would silently ignore.
  if (store.context?.project_id != null) {
    modelOptions.value = []
    return
  }
  try { modelOptions.value = (await listMyAIConfigs()).data } catch { /* keep the last known safe options on transient failures */ }
}

async function onModelSelect(command: string | number | object) {
  const parsed = Number(command)
  const selected = parsed > 0 ? parsed : null
  try {
    if (store.conversationId != null) {
      await setAssistantConversationModel(store.conversationId, selected)
      await store.refreshConversations(historyQuery.value)
    }
    selectedModelId.value = selected
    ElMessage.success(t('aiAssistant.settingsSaved'))
    await loadModelOptions()
  } catch { /* shared API interceptor */ }
}

function onNavigate(name: string) {
  void router.push({ name })
  store.closeAssistant()
}

async function searchHistory() {
  try {
    await store.refreshConversations(historyQuery.value)
  } catch { /* shared API interceptor */ }
}

function formatHistoryTime(value: string): string {
  const date = new Date(value)
  const now = new Date()
  if (date.toDateString() === now.toDateString()) {
    return date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
  }
  return date.toLocaleDateString()
}

function onSelectConversation(id: number) {
  viewMode.value = 'chat'
  void store.selectConversation(id)
}

function startNewChat() {
  store.newChat()
  selectedModelId.value = null
  viewMode.value = 'chat'
}

function beginRename(id: number, title: string) {
  editingConversationId.value = id
  editingTitle.value = title
}

async function saveConversationTitle(id: number) {
  const title = editingTitle.value.trim()
  if (!title) return
  try {
    await renameAssistantConversation(id, title)
    await store.refreshConversations()
    editingConversationId.value = null
  } catch { /* shared API interceptor */ }
}

async function removeConversation(id: number) {
  try {
    await ElMessageBox.confirm(t('aiAssistant.deleteConversationConfirm'), t('aiAssistant.deleteConversation'), { type: 'warning' })
    await deleteAssistantConversation(id)
    if (store.conversationId === id) startNewChat()
    await store.refreshConversations()
  } catch { /* cancelled or shared API interceptor */ }
}

// ---------------------------------------------------------------------------
// 确认卡事件 → store 动作（Task 7）。卡片是消息上的数据（ChatItem.action），
// 执行结果写回同一张卡：applied（带撤销）/ 失败留在原地可重试。
// ---------------------------------------------------------------------------

/** 按能力分派确认执行；结果写回卡片。 */
async function onActionConfirm(card: ActionCardState, msg: { action: ActionCardState | null }): Promise<void> {
  const kind = card.kind
  if (kind === 'diff') {
    // diff 卡被三条能力共用：按载荷通道分派，认不出来的一律**不执行**
    // ——猜错会把一份 SQL 写进响应模板（审计 I-3），宁可让用户重问。
    const route = routeDiffCard(card)
    if (route === 'sql') await store.applySqlCard(card)
    else if (route === 'template') await store.applyTemplateCard(card)
  } else if (kind === 'delete') {
    await store.applyDeleteCard(card)
  } else if (kind === 'project') {
    const result = await store.applyProjectCard(card)
    // spec §9.4 第 5 步：确认 → 执行并跳转到新项目。project_id 来自 apply 响应，
    // 不用 code 反查（同名/编码规则可能变化）。
    if (result === 'applied' && card.project_id != null) {
      store.closeAssistant()
      void router.push({ name: 'project-workbench', params: { id: card.project_id } })
    }
  }
  // card 是 reactive 的（挂在对应对上），方法内部已把 kind 改为 applied
  void msg
}

function onActionCancel(card: ActionCardState, msg?: { action: ActionCardState | null }): void {
  // 取消 = 放弃本次动作（spec §7.4：明确说明已放弃 + 手动路径）。
  // 卡片从消息上摘掉，正文消息仍在（历史可查）。
  const target = msg ?? undefined
  if (target) target.action = null
}

async function onActionGrant(card: ActionCardState, msg: ChatItem): Promise<void> {
  const ok = await store.grantAction(card)
  if (ok) {
    // 授权卡摘掉后必须真的「继续」（按钮文案 = 同意并继续，spec §9.4）：
    // 重发触发这张卡的最近一条用户消息，让生成/创建流程接着跑。
    // 不自动续跑时用户得把同一句话再打一遍，grant 卡看起来像没生效。
    msg.action = null
    const idx = store.messages.indexOf(msg)
    for (let i = (idx < 0 ? store.messages.length : idx) - 1; i >= 0; i--) {
      const prev = store.messages[i]
      if (prev.role === 'user') {
        await store.send(prev.content)
        break
      }
    }
  }
}

async function onActionUndo(card: ActionCardState, msg: { action: ActionCardState | null }): Promise<void> {
  const ok = await store.undoAction(card)
  if (ok) msg.action = null  // 撤销成功：收尾卡也摘掉
  // 撤销失败（人改过目标/已撤销）保留卡片，错误由 toast 提示（apply 端点 409 文案）
}

function goSettings() {
  openPersonalAiSettings()
}

/** 新消息 / 流式增量都滚到底，否则用户看不到正在打的字。 */
function scrollToBottom() {
  const el = bodyEl.value
  if (el) el.scrollTop = el.scrollHeight
}

watch(
  () => [store.messages.length, store.messages.at(-1)?.content.length, store.sending] as const,
  () => { void nextTick(scrollToBottom) },
)

// 打开面板时把焦点放进输入框
watch(
  () => store.open,
  (isOpen) => {
    if (isOpen) {
      void nextTick(() => inputRef.value?.focus?.())
      void loadModelOptions()
    }
  },
)

watch(
  () => store.context?.project_id,
  () => { if (store.open) void loadModelOptions() },
)

watch(
  () => [store.conversationId, store.conversations] as const,
  () => {
    if (store.conversationId == null) return
    const conversation = store.conversations.find(item => item.id === store.conversationId)
    if (conversation) selectedModelId.value = conversation.selected_config_id ?? null
  },
)
</script>

<style scoped>
.ai-dock { position:fixed; right:24px; bottom:24px; z-index:1800; }
.ai-ball { display:inline-flex; align-items:center; justify-content:center; width:58px; height:58px; border:5px solid #e7efff; border-radius:50%; background:linear-gradient(145deg,#3685ff,#0759dc); color:#fff; cursor:pointer; box-shadow:0 8px 26px #1459bf35; transition:transform .18s ease; }
.ai-ball:hover { transform:translateY(-3px) scale(1.03); }
.ai-ball:focus-visible { outline:2px solid #2563eb; outline-offset:3px; }
.ai-panel { display:flex; flex-direction:column; width:min(620px,calc(100vw - 40px)); height:min(820px,calc(100vh - 100px)); border:1px solid #dce5f5; border-radius:22px; background:#fff; box-shadow:0 18px 55px #17396b30; overflow:hidden; }
.ai-head { display:flex; flex:0 0 auto; align-items:center; justify-content:space-between; gap:10px; padding:14px 18px; background:linear-gradient(110deg,#edf4ff,#f8faff); border-bottom:1px solid #e5ecf7; }
.ai-brand { display:flex; align-items:center; gap:11px; min-width:0; }
.ai-brand-mark { display:grid; place-items:center; width:38px; height:38px; flex:0 0 auto; border-radius:50%; background:#fff; color:#2474ef; box-shadow:0 2px 8px #245eaa16; font-size:19px; }
.ai-head-main { display:flex; flex-direction:column; min-width:0; gap:2px; }
.ai-title { font-size:15px; font-weight:700; color:#17233d; }
.ai-online { display:flex; align-items:center; gap:5px; color:#7c8aa3; font-size:11px; }
.ai-online i { width:7px; height:7px; border-radius:50%; background:#27bd80; }
.ai-head-acts { display:flex; align-items:center; gap:5px; }
.ai-icon-btn { display:inline-flex; align-items:center; justify-content:center; width:32px; height:32px; border:0; border-radius:9px; background:transparent; color:#77849b; cursor:pointer; }
.ai-icon-btn:hover,.ai-icon-btn.active { background:#e5edfb; color:#2563eb; }
.ai-session-bar { display:flex; flex:0 0 auto; align-items:center; justify-content:space-between; gap:8px; padding:9px 14px; border-bottom:1px solid #edf0f6; color:#34425c; font-size:12px; font-weight:600; }
.session-title { overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.session-modes { display:flex; flex:0 0 auto; gap:3px; padding:3px; border-radius:9px; background:#f1f5fb; }
.session-modes button { border:0; border-radius:7px; padding:5px 8px; background:transparent; color:#75839a; font-size:11px; cursor:pointer; }
.session-modes button.selected { background:#fff; color:#2169d8; box-shadow:0 1px 3px #1b376315; }
.ai-session-bar .el-icon { color:#7e8da6; }
.ai-content { display:flex; flex:1 1 auto; min-height:0; }
.ai-history { display:flex; flex:0 0 190px; flex-direction:column; gap:10px; padding:13px 11px; border-right:1px solid #edf0f6; background:#fbfcff; min-height:0; }
.ai-history-head { display:flex; align-items:center; justify-content:space-between; color:#34425c; font-size:13px; }
.ai-history-list { display:flex; flex-direction:column; gap:4px; overflow:auto; }
.history-group-title { padding:8px 9px 3px; color:#9aa6b8; font-size:10px; font-weight:600; }
.ai-history-entry { display:flex; align-items:center; gap:3px; min-width:0; border-radius:9px; }
.ai-history-entry.selected { background:#e8f1ff; }
.ai-history-entry .ai-history-row { flex:1; min-width:0; }
.history-actions { display:flex; flex:0 0 auto; opacity:0; }
.ai-history-entry:hover .history-actions,.ai-history-entry.selected .history-actions { opacity:1; }
.history-actions button { display:inline-flex; align-items:center; justify-content:center; width:23px; height:27px; border:0; border-radius:6px; background:transparent; color:#8b98aa; cursor:pointer; }
.history-actions button:hover { background:#dce8fb; color:#2563eb; }
.ai-history-row { display:flex; flex-direction:column; align-items:flex-start; gap:2px; min-width:0; padding:8px 10px; border:0; border-radius:9px; background:transparent; color:#475569; text-align:left; font-size:12px; cursor:pointer; overflow:hidden; }
.ai-history-row span { width:100%; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.ai-history-row small { color:#9aa6b8; font-size:10px; }
.ai-history-row:hover { background:#eef4ff; }
.ai-history-row.selected { background:#e8f1ff; color:#1767dc; font-weight:600; }
.ai-history-empty { color:#9aa6b8; font-size:12px; text-align:center; }
.ai-body,.ai-task-body { flex:1 1 auto; min-width:0; min-height:0; padding:14px; overflow-y:auto; background:#fff; }
.ai-model-row { display:flex; flex:0 0 auto; align-items:center; justify-content:space-between; padding:8px 14px; border-top:1px solid #edf0f6; color:#7b879a; font-size:11px; }
.model-trigger { display:flex; align-items:center; gap:8px; max-width:75%; border:1px solid #e7edf6; border-radius:9px; padding:7px 10px; background:#f8faff; color:#34425c; font-size:11px; cursor:pointer; }
.model-trigger span { overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.model-trigger:disabled { cursor:not-allowed; opacity:.72; }
.ai-empty { display:flex; flex-direction:column; align-items:center; gap:9px; margin:34px 12px; color:#8b98ad; font-size:12px; line-height:1.7; text-align:center; }
.ai-empty strong { color:#263650; font-size:15px; }
.ai-empty p { max-width:280px; margin:0; }
.welcome-mark { display:grid; place-items:center; width:42px; height:42px; border-radius:50%; background:linear-gradient(145deg,#edf4ff,#dceaff); color:#2474ef; font-size:20px; }
.quick-prompts { display:flex; flex-wrap:wrap; justify-content:center; gap:7px; margin-top:8px; }
.quick-prompts button { border:1px solid #e6edf8; border-radius:18px; padding:7px 11px; background:#f8faff; color:#52627a; font-size:11px; cursor:pointer; }
.quick-prompts button:hover { border-color:#b9d1fb; background:#edf4ff; color:#2169d8; }
.ai-warn { display:flex; flex:0 0 auto; align-items:center; gap:8px; padding:8px 14px; border-top:1px solid #f2e2bf; background:#fff9ec; }
.ai-warn-text { flex:1; color:#7c5a22; font-size:12px; line-height:1.5; }
.ai-foot { display:flex; flex:0 0 auto; align-items:flex-end; gap:8px; padding:12px 14px 14px; border-top:1px solid #edf0f6; background:#fff; }
.ai-foot :deep(.el-textarea) { flex:1; }
@media(max-width:640px) { .ai-dock { right:12px; bottom:12px; } .ai-panel { width:calc(100vw - 24px); height:calc(100dvh - 24px); border-radius:18px; } .ai-history { flex-basis:138px; padding:10px 7px; } .ai-body { padding:11px; } .history-actions { opacity:1; } }
@media(max-width:420px) { .ai-history { flex-basis:112px; } }
</style>
