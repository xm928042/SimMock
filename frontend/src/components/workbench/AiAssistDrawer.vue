<!--
  AI 模板助手（会话式，2026-08-30 起）。

  - 每次生成落历史会话，可回看、可继续对话修复（"$switch 写错了"这类反馈
    会连同历史一起带给 AI）
  - AI 回复带语法解释（syntax_notes：为什么这么写），帮助判断正确性
  - 生成结果本地试运行校验；「应用并试一试」= 填入模板编辑器 + 打开试一试
    （面板真实发送请求验证，与既有试一试功能集成）

  2026-09-30：容器从 560px 抽屉改为共享壳 `AiPanelShell`（与前后置步骤的 AI 弹窗
  同形，规格 §4.2）。**功能逻辑一行未改**，改的是外壳：消息行骨架 / 左历史列 /
  滚动容器归壳，本组件只往插槽里放「是什么」。
-->
<template>
  <!--
    2026-09-30：从 560px 抽屉改为共享壳（AiPanelShell），与前后置步骤的 AI 弹窗同形。
    - 根容器 / 消息行骨架 / 滚到底：壳的；本组件负责「是什么」（解析、编排、进度…）。
    - 三动作仍在**每张卡片内**（规格 §7：不并进壳的页脚，B 每轮各管各的）。
    - 「AI 助手未启用」提示、banner、AI 源行走 #top（全宽，与改造前的抽屉 body 顶部同宽）。
    - 删除会话 / 会话历史入口走 #side-actions（左列顶部）；720px 历史 dialog 原样保留。
    ⚠️ 挂载是**常驻**的（ExampleEditor 里没有 v-if，规格 §5.2）：生成中关掉面板再打开，
       状态与请求仍在。consumeAskSlot 也**必须**继续挂在 watch(() => props.visible) 上 ——
       日志详情「问 AI」靠它在打开那一刻消费 sessionStorage，改成 @open 槽位就静默丢了。
  -->
  <!-- ⚠️ 下面这个 <ai-panel-shell> 上**故意有两处不传 prop**，接线时别顺手补上：
         - `streamError`（靠壳的默认 ''）：B 没有「整条流失败」的态 —— 失败要么走 axios
           拦截器的全局提示，要么落在具体那条消息的卡片里（.aa-err）。原先这里绑了一个
           `computed(() => '')`，恒空，与壳的默认值完全重复。
         - `loadingHint`：B 有自己的 .aa-generating 进度卡（阶段文字 + 进度条 + 可中止），
           壳那行 loadingHint 是给「只有一行文字」的宿主用的。传了会出现两行重复的生成中提示。 -->
  <ai-panel-shell
    ref="aiShellRef"
    :model-value="visible"
    :title="t('aiAssist.title')"
    :mode="aaMode"
    :head-title="aaHeadTitle"
    :empty-hint="aaEmptyHint"
    :history-hint="aaHistoryHint"
    :loading="aaBusy"
    :convs="aaConvs"
    :convs-loading="convsLoading"
    :active-conv-id="conversationId"
    :active-turn-count="aaTurnCount"
    :messages="aaMessages"
    @update:model-value="$emit('update:visible', $event)"
    @new-conv="newConversation"
    @select-conv="aaSelectConv"
    @resume-conv="aaResumeConv"
  >
    <!-- 全宽内容（壳的 #top 在 .aip-body 之上）：这四块改造前都挂在抽屉 body 顶部
         横跨全宽，位置语义一致，逐字未改。 -->
    <template #top>
      <el-alert v-if="!aiEnabled" type="info" :closable="false" show-icon class="aa-off"
        :title="t('aiAssist.notEnabled')"
        :description="t('aiAssist.notEnabledDesc')" />
      <div v-if="!aiEnabled" class="aa-off-actions">
        <el-button size="small" type="primary" @click="$emit('gotoBank')">{{ t('aiAssist.gotoSettings') }}</el-button>
      </div>
      <template v-else>
        <!-- 当前生效配置（横幅）。源选择器不在这里了：它挪进了 #composer 的输入区，
             与基准 A（BankOpDialog）同形同位 —— 「意图 → … → AI 源 → 动作行」。 -->
        <div class="aa-banner">
          <el-tag size="small" type="success">{{ t('aiAssist.enabledTag') }}</el-tag>
          <span v-if="currentConfig.name" class="aa-current">
            {{ t('aiAssist.currentConfig', { name: currentConfig.name, source: sourceLabel, model: currentConfig.model }) }}
          </span>
          <span v-else class="aa-current">{{ t('aiAssist.currentConfigEnv', { model: currentConfig.model }) }}</span>
        </div>
      </template>
    </template>

    <!-- 左列顶部额外入口（原 header 里的两个图标按钮）：「新建会话」由壳的
         「新开窗口」承担，会话下拉由壳左列的常驻列表承担。 -->
    <template #side-actions>
      <div class="aa-side-actions">
        <el-tooltip v-if="conversationId" :content="t('aiAssist.deleteConvTip')" placement="bottom" :show-after="300">
          <button class="aa-icon-btn is-danger" :aria-label="t('aiAssist.deleteConv')" :disabled="generating" @click="onDeleteConversation">
            <el-icon><Delete /></el-icon>
          </button>
        </el-tooltip>
        <el-tooltip :content="t('aiAssist.historyTip')" placement="bottom" :show-after="300">
          <span class="aa-hist-badge" :class="{ 'has-notify': hasUnread }">
            <el-badge :value="notifyCount" :hidden="notifyCount <= 0">
              <button class="aa-icon-btn" :aria-label="t('aiAssist.history')" @click="openHistory">
                <el-icon><Clock /></el-icon>
              </button>
            </el-badge>
          </span>
        </el-tooltip>
      </div>
    </template>

    <!-- 每条 AI 消息的卡片。壳给的 `msg` 只有 `{key, role}`（它不认识 ThreadMsg，
         规格 §3.3），所以用单元素数组 v-for 把 `messages` 里那一条取回来起个 `m` ——
         目的只有一个：让下面这几十行与改造前**逐字一致**，便于逐行 diff 复核。
         序号即下标（`aaMessages` 是 `messages` 的一一映射，同序同长）。 -->
    <template #assistant="{ index }">
      <template v-for="m in [aaMsgAt(index)]" :key="m.id">
        <div class="aa-assistant-card" :class="{ 'is-folded': !m.expanded }">
          <!-- 折叠摘要行：轮次 + 试运行状态 + 一句话解释；点击展开/收起 -->
          <div class="aa-fold-head" @click="toggleMsg(m)">
            <span class="aa-round">{{ t('aiAssist.roundN', { n: m.round }) }}</span>
            <el-tag v-if="m.parsed?.render_ok" type="success" size="small">{{ t('aiAssist.runOk') }}</el-tag>
            <el-tag v-else-if="m.parsed && m.parsed.render_ok === false" type="danger" size="small">
              {{ t('aiAssist.runFail') }}
            </el-tag>
            <el-tooltip v-if="m.parsed?.explain" :content="m.parsed.explain" placement="top"
              :show-after="300" popper-class="aa-explain-tip">
              <span class="aa-explain-clip"><span class="aa-explain-label">{{ t('aiAssist.explainLabel') }}</span>{{ m.parsed.explain }}</span>
            </el-tooltip>
            <span v-else class="aa-explain-clip"></span>
            <el-icon class="aa-fold-arrow" :class="{ open: m.expanded }"><arrow-down /></el-icon>
          </div>
          <template v-if="m.expanded">
            <el-alert v-if="m.parsed?.render_ok === false && m.meta?.error" type="error"
              :closable="false" :title="errorText(m)" class="aa-err" />
            <!-- 思考过程：生成过程节点（每轮模板产物与错误），默认折叠 -->
            <el-collapse
              v-if="m.meta?.thinking_nodes?.length"
              class="aa-thinking"
              :model-value="m.thinkingOpen ? ['thinking'] : []"
              @change="(v: string[] | string) => (m.thinkingOpen = Array.isArray(v) ? v.includes('thinking') : !!v)"
            >
              <el-collapse-item :name="'thinking'" :title="t('aiAssist.thinkingProcess')">
                <div v-for="(n, i) in m.meta.thinking_nodes" :key="i" class="aa-think-node">
                  <div class="aa-think-note">{{ noteText(n) }}</div>
                  <template v-if="n.reasoning">
                    <div class="aa-think-label">{{ t('aiAssist.thinking') }}</div>
                    <body-preview-box :text="n.reasoning" format="text" max-height="200px" />
                  </template>
                  <template v-if="n.output">
                    <div class="aa-think-label">{{ t('aiAssist.output') }}</div>
                    <body-preview-box :text="n.output" format="text" max-height="200px" />
                  </template>
                </div>
              </el-collapse-item>
            </el-collapse>
            <div v-if="m.parsed?.template" class="aa-section-title">{{ t('aiAssist.templateTitle') }}</div>
            <body-preview-box v-if="m.parsed?.template" :text="m.parsed.template" format="auto" max-height="260px" />
            <div v-if="m.meta?.sample_output" class="aa-section-title">{{ t('aiAssist.sampleOutput') }}</div>
            <body-preview-box v-if="m.meta?.sample_output" :text="formatOutput(m.meta.sample_output)" format="text" max-height="260px" />
            <template v-if="m.parsed?.syntax_notes?.length">
              <div class="aa-section-title">{{ t('aiAssist.syntaxNotes') }}</div>
              <ul class="aa-notes">
                <li v-for="(n, i) in m.parsed.syntax_notes" :key="i">{{ n }}</li>
              </ul>
            </template>
            <div v-if="m.parsed?.template" class="aa-apply-row">
              <el-tooltip v-if="!readonly" :content="t('aiAssist.applyTryTip')" placement="top">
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
                  </svg>{{ t('aiAssist.applyTry') }}
                </el-button>
              </el-tooltip>
              <el-tooltip v-if="!readonly" :content="t('aiAssist.applySaveTip')" placement="top">
                <el-button size="small" :disabled="!m.parsed?.render_ok"
                  @click="$emit('apply', m.parsed.template, 'save')">
                  <el-icon><finished /></el-icon>{{ t('aiAssist.applySave') }}
                </el-button>
              </el-tooltip>
              <el-tooltip :content="t('aiAssist.applyEditorTip')" placement="top">
                <el-button size="small" plain :disabled="!m.parsed?.render_ok"
                  @click="$emit('apply', m.parsed.template, 'editor')">
                  <el-icon><edit-pen /></el-icon>{{ t('aiAssist.applyEditor') }}
                </el-button>
              </el-tooltip>
            </div>
          </template>
        </div>
      </template>
    </template>

    <template #composer>
      <!-- 任务状态占位卡：发起视图或该会话有追踪中任务时显示（打开空白会话也能看到生成中状态）。
           它原来在 .aa-thread 的末尾；壳的消息区是按 messages 逐条渲染的（占位卡不是
           消息，进不了 #assistant），所以改挂在输入区之上 —— 阶段文案 / 进度条 /
           停止按钮 / 卡顿提示一个不少，位置从「流内末尾」变成「流与输入之间」。 -->
      <div v-if="aiEnabled && showGeneratingCard" class="aa-generating">
        <div class="aa-gen-head">
          <span class="aa-dots"><i></i><i></i><i></i></span>
          <span class="aa-gen-stage">{{ genStageText }}</span>
          <el-button v-if="generating && currentAbort" size="small" type="danger" plain class="aa-stop"
            @click="stopGeneration">{{ t('aiAssist.stop') }}</el-button>
        </div>
        <el-progress
          v-if="generating && progress?.round"
          :percentage="Math.min(100, Math.round((progress.round / (progress.max_rounds || 3)) * 100))"
          :stroke-width="8"
          :show-text="false"
          class="aa-gen-bar"
        />
        <!-- 已完成节点：el-collapse 统一风格，点击展开该轮产物 -->
        <el-collapse v-if="progress?.nodes?.length" class="aa-gen-nodes">
          <el-collapse-item v-for="n in progress.nodes" :key="n.round" :name="String(n.round)">
            <template #title>
              <el-tag size="small" type="danger">{{ t('aiAssist.roundFail', { n: n.round }) }}</el-tag>
              <span class="aa-gen-node-note">{{ noteText(n) }}</span>
            </template>
            <body-preview-box v-if="n.preview" :text="n.preview" format="text" max-height="200px" />
          </el-collapse-item>
        </el-collapse>
        <div v-if="stalled" class="aa-gen-stalled">
          {{ t('aiAssist.stalled') }}
        </div>
      </div>

      <div v-if="aiEnabled" class="aa-foot">
      <!-- 输入区 -->
      <el-form label-position="top" size="small" class="aa-form">
        <el-form-item :label="conversationId ? t('aiAssist.continueLabel') : t('aiAssist.intentLabel')" required>
          <el-input v-model="intent" type="textarea" :rows="3" :disabled="generating"
            :placeholder="t('aiAssist.intentPlaceholder')" />
        </el-form-item>
        <el-form-item v-if="!conversationId" class="aa-extra-item">
          <template #label>
            <span class="aa-extra-label">
              <span>{{ t('aiAssist.extraLabel') }}</span>
              <span class="aa-seg" role="group" :aria-label="t('aiAssist.extraKindAria')">
                <button type="button" :class="{ on: extraKind === 'request' }" @click="extraKind = 'request'">{{ t('aiAssist.extraRequest') }}</button>
                <button type="button" :class="{ on: extraKind === 'example' }" @click="extraKind = 'example'">{{ t('aiAssist.extraExample') }}</button>
              </span>
            </span>
          </template>
          <el-input v-model="extraText" type="textarea" :rows="3"
            :placeholder="extraPlaceholder" />
          <div class="aa-extra-hint">{{ extraKind === 'request'
            ? t('aiAssist.extraHintRequest')
            : t('aiAssist.extraHintExample') }}</div>
        </el-form-item>
        <el-form-item v-if="interfaceCaptureVars.length" :label="t('aiAssist.ifaceVarsLabel')">
          <div class="aa-vars">
            <el-input v-for="v in interfaceCaptureVars" :key="v" v-model="ifaceSampleVars[v]"
              size="small" class="aa-var-input">
              <template #prepend>{{ v }}</template>
            </el-input>
          </div>
        </el-form-item>
        <el-form-item v-if="captureVars.length" :label="t('aiAssist.globalVarsLabel')">
          <div class="aa-vars">
            <el-input v-for="v in captureVars" :key="v" v-model="globalSampleVars[v]"
              size="small" class="aa-var-input">
              <template #prepend>{{ v }}</template>
            </el-input>
          </div>
        </el-form-item>
      </el-form>

        <!-- AI 源选择器：与基准 A（BankOpDialog）同形同位 —— A 是「意图 → AI 源 →
             动作行」，B 是「意图 → 补充信息 → 变量样例 → AI 源 → 动作行」。改造前它挂在
             #top 的全宽顶部，同一个功能在两个同形面板里位置不一致，现在统一进输入区。
             它在 .aa-foot 的**子树**里，所以「AI 未启用时不显示」由 .aa-foot 的
             v-if="aiEnabled" 自动继承 —— 不要在这里再加一个门控。 -->
        <div class="aa-source-row">
          <span class="aa-source-label">{{ t('aiAssist.sourceLabel') }}</span>
          <ai-source-select v-model="sourceSel" :sources="aiSourcesList" :loading="sourcesLoading" />
        </div>

        <div class="aa-actions">
          <el-button type="primary" size="small" :loading="generating" :disabled="!intent.trim()"
            @click="onGenerate">
            <el-icon><promotion /></el-icon>{{ conversationId ? t('aiAssist.send') : t('aiAssist.generateTemplate') }}
          </el-button>
          <span v-if="lastResult" class="aa-attempts">
            <el-tag v-if="lastResult.render_ok" type="success" size="small">{{ t('aiAssist.localRunOk') }}</el-tag>
            <el-tag v-else type="danger" size="small">{{ t('aiAssist.localRunFail') }}</el-tag>
            {{ t('aiAssist.attempts', { n: lastResult.attempts }) }}
          </span>
        </div>
      </div><!-- /.aa-foot -->

      <!-- 会话历史：按时间倒序，状态标签 + 打开/恢复追踪。
           这一块**刻意放在 .aa-foot 的 v-if="aiEnabled" 之外**，与左列的时钟按钮同门控。
           曾经它落在 .aa-foot 里，于是：按钮无条件可点（还挂着未读角标），而 AI 未启用时
           点它 → openHistory() 真发 listAIHistory 请求（Network 200）、historyVisible 翻
           true，但 dialog 不在 DOM 里 → 屏幕零反应、无报错；且 historyVisible 会一直停在
           true，AI 一旦启用 dialog 突然自己弹出来。
           不改用「给按钮加回 v-if」：localStorage 里的任务表/未读角标在未启用时也是**真实的
           信号**，屏蔽按钮等于把这个信号藏起来。 -->
      <el-dialog v-model="historyVisible" :title="t('aiAssist.historyTitle')" width="720px" append-to-body
        class="aa-history-dialog">
        <div class="aa-hist-filters">
          <el-input
            v-model="histKeyword"
            :placeholder="t('aiAssist.histKeywordPH')"
            clearable
            size="small"
            style="width: 220px"
          />
          <el-select v-model="histStatus" :placeholder="t('aiAssist.histStatusPH')" clearable size="small" style="width: 130px">
            <el-option :label="t('aiAssist.runOk')" value="ok" />
            <el-option :label="t('aiAssist.runFail')" value="fail" />
            <el-option :label="t('aiAssist.runGenerating')" value="running" />
          </el-select>
          <el-checkbox v-model="histUnreadOnly" size="small">{{ t('aiAssist.histUnreadOnly') }}</el-checkbox>
        </div>
        <div v-for="task in tasks.filter((x) => !x.conversationId)" :key="task.key" class="aa-task-row aa-task-new">
          <el-tag size="small" type="info">{{ t('aiAssist.histNewConv') }}</el-tag>
          <span class="aa-hist-title">{{ task.title || t('aiAssist.histNoDesc') }}</span>
          <el-tag size="small" type="success">{{ t('aiAssist.runGenerating') }}</el-tag>
        </div>
        <el-table :data="filteredHistoryItems" v-loading="historyLoading" size="small" max-height="440" style="width: 100%">
          <el-table-column :label="t('aiAssist.colConv')" width="80">
            <template #default="{ row }">
              <el-tag size="small" :type="unreadIds.includes(row.conversation_id) ? 'danger' : 'info'">
                #{{ row.conversation_id }}{{ unreadIds.includes(row.conversation_id) ? ' ' + t('aiAssist.histUnreadSuffix') : '' }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column :label="t('aiAssist.colIntent')" min-width="200">
            <template #default="{ row }">
              <el-tooltip :content="row.intent" placement="top" :show-after="300"
                popper-class="aa-explain-tip" :disabled="!row.intent">
                <span class="aa-hist-title">{{ row.intent || t('aiAssist.histNone') }}</span>
              </el-tooltip>
            </template>
          </el-table-column>
          <el-table-column :label="t('aiAssist.colStatus')" width="100">
            <template #default="{ row }">
              <el-tag size="small" :type="recordStatus(row).tag">{{ recordStatus(row).label }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column :label="t('aiAssist.colSentAt')" width="150">
            <template #default="{ row }">{{ formatTime(row.created_at) }}</template>
          </el-table-column>
          <el-table-column :label="t('aiAssist.colActions')" width="70" fixed="right">
            <template #default="{ row }">
              <el-button link size="small" type="primary" @click="openConversationById(row.conversation_id)">{{ t('aiAssist.open') }}</el-button>
            </template>
          </el-table-column>
        </el-table>
        <div class="aa-hist-hint">{{ t('aiAssist.histHint') }}</div>
      </el-dialog>
    </template>
  </ai-panel-shell>
</template>

<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { uiLangFor } from '@/utils/uiLang'
import { hasKeyInCurrentLocale } from '@/utils/errorText'
import { ElMessage, ElNotification } from 'element-plus'
import { confirmAction } from '@/utils/confirm'
import { parseUtc } from '@/utils/datetime'
import { prettyTemplate } from '@/utils/templateFormat'
import { intentHint, meaninglessIntent } from '@/utils/intentGuard'
import { formatTime } from '@/utils/datetime'
// MagicStick / Plus 随 header 整块进了壳：标题文字由壳的 title 承担，「新开窗口」
// 用壳自己左列的按钮。Close 原本也是这类未用导入（它随 header 一起进壳了），本轮清掉。
import { ArrowDown, Clock, Delete, EditPen, Finished, Promotion } from '@element-plus/icons-vue'
import {
  aiSources,
  aiStatus,
  aiTemplateAssist,
  listAIHistory,
  getGenerationProgress,
  listVariables,
  MAX_PAGE_SIZE,
  type AiHistoryItem,
  deleteAIConversation,
  getAIConversationMessages,
  listAIConversations,
  type AIConversationBrief,
  type AiAssistResult,
  type AISourceItem,
  type CurrentAIConfig,
} from '@/api/bank'
import AiSourceSelect, { type SourceValue } from './AiSourceSelect.vue'
import BodyPreviewBox from '@/components/common/BodyPreviewBox.vue'
import AiPanelShell, { type ShellMessage } from '@/components/common/AiPanelShell.vue'
// 壳的契约：四态判定与历史项的标题/时间/轮数共用 aiSqlPanel 的纯函数（**不改**该文件，
// 128 条断言钉着它）—— 复用，不重写一遍。
import { convTitle, panelMode, turnCount, type AiPanelMode } from '@/utils/aiSqlPanel'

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
    /** error 的 i18n 键：有键且当前语言有该键 → 按键渲染，否则回落中文原文 */
    error_key?: string | null
    sample_output?: string | null
    attempts?: number | null
    thinking_nodes?: { round?: number; note?: string; output?: string; reasoning?: string }[]
  } | null
  parsed?: { template?: string; explain?: string; syntax_notes?: string[]; render_ok?: boolean } | null
}

/** 消息的 error 文案：有 error_key 且**当前语言**真译了 → 按键；否则回落后端原文。
 *
 *  ⚠️ 闸门不能用 te()：`locales/index.ts` 配了 `fallbackLocale: 'zh-CN'`，
 *  `te()` 的语义是「当前语言**或回退语言**有就算有」——英文目录漏译时它会
 *  返回 true，于是英文界面渲染出中文模板。用 errorText.ts 的
 *  hasKeyInCurrentLocale（同一个坑，那边有守卫钉着）。 */
function errorText(m: ThreadMsg): string {
  const k = m.meta?.error_key
  if (k && hasKeyInCurrentLocale(k)) return t(k)
  return m.meta?.error ?? ''
}

/** 思考节点的 note 文案：有 note_key 且**当前语言**真译了 → 按键；否则回落后端原文。
 *
 *  同一个闸门坑（`fallbackLocale: 'zh-CN'` 下 `te()` 会为只在 zh 有的键返回 true），
 *  见 errorText.ts 的 hasKeyInCurrentLocale。 */
function noteText(n: { note?: string; note_key?: string | null; note_params?: Record<string, unknown> | null }): string {
  const k = n.note_key
  if (k && hasKeyInCurrentLocale(k)) return t(k, { ...(n.note_params ?? {}) })
  return n.note ?? ''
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

const { t, locale } = useI18n()

const props = defineProps<{
  visible: boolean
  projectId: number
  mode: 'json' | 'text'
  currentTemplate: string
  /** **项目级（global）**变量名：用于「全局变量示例值」区块的渲染与本地试运行。
   *
   *  ⚠️ 是与 payload 一致的**全局**语义，不是"所有捕获名"：区块标题写着「喂
   *  `${vars.global.变量名}`」，发送时进的是 `sample_vars.global` 那一键
   *  （见 provideStream 的请求体）。所以父组件必须喂 `scope === 'global'` 的规则名
   *  —— 喂接口级的名单会让 ① 名字全部错位 ② 只捕获 global 变量的操作（典型：登录 op
   *  把 token 写回全局）名单为空、整个区块 `v-if` 不渲染。
   *  2026-10-14 复审 Critical：ExampleEditor 曾把按 scope 收窄后的接口级名单喂到这里。 */
  captureVars?: string[]
  /** **接口级（interface）**变量名：`sample_vars.interface` 那一半的数据源。
   *
   *  Task 7（2026-10-14）起已消费：与 `captureVars` 各撑一个输入区，一起进
   *  `sample_vars` 双键（`{ interface, global }`、与 `${vars.interface.*}` 对齐）。
   *  父组件在 `ExampleEditor.vue` 用 `:interface-capture-vars` 透传（收
   *  `scope !== 'global'` 的规则名）。删掉这个 prop 或那条绑定，接口级输入区会
   *  静默消失 —— 用户填不了值，AI 试运行就把**正确的** `${vars.interface.*}`
   *  判成未定义（本 task 要修的那个 P0）。 */
  interfaceCaptureVars?: string[]
  /** 当前**接口** id：接口级样例值的取数维度（`scope=interface&api_id=...`）。
   *
   *  2026-10-14 一期返工起**已消费**：`prefillSampleVars` 拿它去拉
   *  `listVariables(projectId, { scope: 'interface', apiId })`，把该接口的持久值
   *  预填进接口区（`api/bank.ts` 的 `VariableListQuery` 已加 scope / apiId 透传）。
   *  父组件在 `ExampleEditor.vue` 用 `:api-id` 透传。
   *  缺省 null / undefined = 拿不到接口身份 —— 接口组**宁可留空手填**也不按名字
   *  去全表硬猜（猜错等于把别的接口的值喂给 AI，比留空更坏，见 prefill 注释）。 */
  apiId?: number | null
  /** 只读（公开项目访客）：隐藏“保存并试一试/填入并保存”，仅保留“仅填入” */
  readonly?: boolean
}>()

const emit = defineEmits<{
  (e: 'update:visible', v: boolean): void
  (e: 'apply', template: string, mode: 'editor' | 'try' | 'save'): void
  (e: 'gotoBank'): void
  /** 生成中/结束：宿主用它决定「AI 助手」图标上的运行中小圆点（第 56 轮）。 */
  (e: 'busy-change', busy: boolean): void
}>()

const aiEnabled = ref(false)
const currentConfig = ref<CurrentAIConfig>({ enabled: false, source: '', name: '', model: '', base_url: '' })
const intent = ref('')
const extraText = ref('')
/** 补充信息的角色：request=示例请求（进试运行上下文）/ example=期望示例（只给 AI 看格式） */
const extraKind = ref<'request' | 'example'>('request')
const extraPlaceholder = computed(() => extraKind.value === 'request'
  ? t('aiAssist.intentPlaceholderRequest')
  : t('aiAssist.intentPlaceholderExample'))
const generating = ref(false)
// 把「是否正在生成」抛给宿主：卡片头部那个绿点以前绑的是「AI 已启用」（常亮），
// 用户反馈它应该只在**运行中**出现。
watch(generating, (v) => emit('busy-change', v), { immediate: true })
const generatingConvId = ref<number | null>(null) // 生成所属会话（占位卡只在该会话显示）
const currentAbort = ref<AbortController | null>(null)
// 生成进度（后端真实阶段：generating/validating/repairing；3s 轮询）
const progress = ref<{
  stage?: string
  round?: number
  max_rounds?: number
  updated_at?: number
  nodes?: {
    round?: number
    stage?: string
    note?: string
    /** 后端给的翻译键 + 插值；note 仍是中文原文（老客户端与日志读它） */
    note_key?: string | null
    note_params?: Record<string, unknown> | null
    preview?: string
  }[]
} | null>(null)

let progressTimer: ReturnType<typeof setInterval> | null = null

const STAGE_KEY: Record<string, string> = {
  generating: 'aiAssist.stageGenerating',
  validating: 'aiAssist.stageValidating',
  repairing: 'aiAssist.stageRepairing',
}
const STAGE_TIP_KEY: Record<string, string> = {
  generating: 'aiAssist.stageTipGenerating',
  validating: 'aiAssist.stageTipValidating',
  repairing: 'aiAssist.stageTipRepairing',
}
/** 进度卡那一行字：阶段名 +（轮次）+ 提示。模板里只放 {{ genStageText }}。 */
const genStageText = computed(() => {
  const p = progress.value
  if (generating.value && p?.stage) {
    const label = t(STAGE_KEY[p.stage] || 'aiAssist.stageGenerating')
    const tip = STAGE_TIP_KEY[p.stage] ? t(STAGE_TIP_KEY[p.stage]) : ''
    return p.round
      ? t('aiAssist.stageWithRound', { label, round: p.round, max: p.max_rounds || 3, tip })
      : t('aiAssist.stagePlain', { label, tip })
  }
  return generating.value ? t('aiAssist.generatingHint') : t('aiAssist.taskRunningHint')
})

function startProgressPolling() {
  stopProgressPolling()
  progressTimer = setInterval(async () => {
    if (!generating.value || !generatingConvId.value) return
    try {
      const { data } = await getGenerationProgress(props.projectId, generatingConvId.value)
      if (data.active) {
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
  if (!ids.includes(conversationId)) {
    persistUnread([...ids, conversationId])
    // REQ-053：新结果全局轻通知（右下角，切走也能感知回跳）
    ElNotification.success({
      title: t('aiAssist.notifyTitle', { id: conversationId }),
      message: t('aiAssist.notifyBody'),
      duration: 6000,
    })
  }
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
async function pollOnce(task: AiTask, jump = true): Promise<number | null> {
  if (task.conversationId) {
    const { data } = await getAIConversationMessages(task.projectId, task.conversationId)
    const count = data.messages.filter((m) => m.role === 'assistant').length
    if (count <= task.assistantCount) {
      // 消息数没变：查会话列表的 updated_at——任务发起后没更新过 = 后端已放弃
      const { data: convs } = await listAIConversations(task.projectId, 'template')
      const cv = convs.find((c) => c.id === task.conversationId)
      if (task.startedAt && (!cv?.updated_at || parseUtcMs(cv.updated_at) < task.startedAt)) {
        removeTask(task.key)
        ElMessage.info(t('aiAssist.taskEnded', { id: task.conversationId }))
      }
      return null
    }
    removeTask(task.key)
    if (jump) {
      ElMessage.success(t('aiAssist.taskDoneLoaded', { id: task.conversationId }))
      if (conversationId.value !== task.conversationId) await onSelectConversation(task.conversationId)
    } else {
      ElMessage.success(t('aiAssist.taskDoneView', { id: task.conversationId }))
    }
    return task.conversationId
  }
  // 新会话：按会话列表 updated_at 定位结果会话。
  // ⚠️ 必须走 parseUtcMs：updated_at 是无时区 UTC，裸 Date.parse 会按本地时区
  // 解析而慢 8 小时，与 task.startedAt（真实 epoch）比较时这个 5 秒窗口整体错位，
  // 任务完成了却判定"还没落库"（同文件 :670 一直用 parseUtcMs，这里曾漏）。
  const { data } = await listAIConversations(task.projectId, 'template')
  const hit = data.find(
    (cv) => cv.updated_at && parseUtcMs(cv.updated_at) >= task.startedAt - 5000,
  )
  if (!hit) return null
  removeTask(task.key)
  if (jump) {
    ElMessage.success(t('aiAssist.doneLoaded', { id: hit.id }))
    await onSelectConversation(hit.id)
  } else {
    ElMessage.success(t('aiAssist.taskDoneView', { id: hit.id }))
  }
  return hit.id
}

// ===== 会话历史面板：按时间展示全部会话，可打开/恢复追踪 =====
const historyVisible = ref(false)

const historyItems = ref<AiHistoryItem[]>([])
const historyLoading = ref(false)
/** REQ-053：历史筛选（关键字/状态/仅未读） */
const histKeyword = ref('')
const histStatus = ref<'' | 'ok' | 'fail' | 'running'>('')
const histUnreadOnly = ref(false)
const filteredHistoryItems = computed(() => {
  const kw = histKeyword.value.trim().toLowerCase()
  return historyItems.value.filter((row) => {
    if (histUnreadOnly.value && !unreadIds.value.includes(row.conversation_id)) return false
    if (histStatus.value === 'ok' && row.render_ok !== true) return false
    if (histStatus.value === 'fail' && row.render_ok !== false) return false
    if (histStatus.value === 'running' && (row.render_ok === true || row.render_ok === false)) return false
    if (kw && !(row.intent || '').toLowerCase().includes(kw)) return false
    return true
  })
})

/**
 * 后端时间字符串是无时区标记的 UTC（naive）——必须补 Z 按 UTC 解析，
 * 否则 Date.parse 按本地时区解析会差 8 小时（僵尸判定/活跃判定全部失真）。
 *
 * 判据收口到 `utils/datetime.ts` 的 `parseUtc`（2026-10-12 排查时区 bug 时发现
 * 这里、aiSqlPanel.convTime 各抄一份，而覆盖面最广的 formatTime 反而没补 Z）。
 * 这里返回 epoch 毫秒以维持原有调用点的比较语义。
 */
function parseUtcMs(s?: string | null): number {
  if (!s) return NaN
  return parseUtc(s).getTime()
}

/** 记录行状态：生成中（尚无回复）/ 通过 / 未通过 */
function recordStatus(row: AiHistoryItem): { label: string; tag: 'success' | 'danger' | 'warning' } {
  if (row.render_ok === true) return { label: t('aiAssist.runOk'), tag: 'success' }
  if (row.render_ok === false) return { label: t('aiAssist.runFail'), tag: 'danger' }
  return { label: t('aiAssist.runGenerating'), tag: 'warning' }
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
    if (v) {
      checkTasksOnOpen()
      consumeAskSlot()
      void prefillSampleVars()
    } else stopPolling() // 关抽屉保留任务（后台可能还在跑），只停轮询
  },
)

/**
 * 用变量表里的**当前值**预填「示例值」输入框（两个命名空间**各拉各的**）。
 *
 * 这些值本来就持久化在库里（bank_variables.value，就是项目变量页维护的那批，
 * 实测 63 条里 59 条有值），而 AI 生成模板时的本地试运行
 * （backend validate_template：真实 render_json/render_text 一遍）需要它们才有
 * 意义 —— 空着会让 AI 凭变量名猜，试运行也可能直接报变量不存在。
 * 此前这里只自动带出变量名、值要人肉重填，两道工序断在山谷里。
 *
 * 只补空缺的键：用户可能已经为这次场景改过值，重新打开抽屉不该把用户的修改
 * 冲掉。库里没有的变量名（capture_rules 写了但变量页没建）保持空 ——
 * 那种情况手填仍是唯一出路。
 *
 * 2026-10-14 一期返工（spec §5.3 / §10）：接口组**不再留空**。
 * `listVariables` 已支持 scope / api_id，于是两组各拉各的命名空间：
 * global 组拉 `scope=global`，interface 组拉 `scope=interface&api_id=当前接口`。
 * 为什么不能退一步"按名字从全表里硬匹配"：接口级行属于**哪个**接口只能由
 * api_id 说，硬匹配会把别的接口的同名值填进来 —— AI 拿错值试运行通过、
 * 真实运行却不同，比留空更坏。库里确实没有该接口的持久值时两个 dict 仍为空，
 * 那时 AI 判 undefined 是**正确**的（prompt 里已明确"不要因为未定义就改写引用层级"）。
 */
/**
 * 在途请求序号：只认最新一次打开的预填结果。
 *
 * 快速开关抽屉会并发多次请求，各自拿着"发起时算出的 missing"回来写回。两个窗口：
 * ① 请求在飞时用户手工填了某字段，返回后仍会被 item.value 覆盖（冲掉手填）；
 * ② 两次响应乱序时旧值盖新值。窗口只有一次 HTTP round-trip，且覆盖值本身就是
 * 变量表真值 —— 但"冲掉用户刚敲的东西"是明确的坏体验，加一道序号不花钱。
 */
let prefillSeq = 0

/**
 * 拉一组命名空间的变量值，补进 `sink` 的空缺键。**分页拉全**。
 *
 * MAX_PAGE_SIZE=200 只是单页上限，项目变量更多时只拉第一页会让多出的
 * captureVars 静默预填不到（失败也静默，用户完全无感）。captureVars 通常只有
 * 几个，命中即止，多拉几页的成本接近零。
 *
 * `wanted` 是该命名空间的名单（global → captureVars，interface →
 * interfaceCaptureVars）。**名单必须按命名空间分开喂**：两个命名空间允许同名，
 * 混一套名单会让用户改接口级的值、全局级的框跟着变（`sample_vars` 双键化要
 * 消灭的正是这个）。
 */
async function fillSampleVars(
  projectId: number,
  wanted: string[],
  sink: Record<string, string>,
  query: { scope: 'global' | 'interface'; apiId?: number | null },
  seq: number,
) {
  let page = 1
  while (true) {
    const { data } = await listVariables(projectId, {
      page, pageSize: MAX_PAGE_SIZE,
      scope: query.scope,
      apiId: query.apiId ?? undefined,
    })
    // 序号变了 = 抽屉又被开关过一轮，这批结果已经过时，别再写回（否则旧响应
    // 会盖掉新一轮的）。原实现只 `++` 了序号却从不检查，这里是补上那一半。
    if (seq !== prefillSeq) return
    for (const item of data.items) {
      // ⚠️ 只收**本命名空间**的行（服务端已按 scope 过滤，这是第二道）。
      // 不加这道过滤时，与全局变量**同名**的接口级行会被当成全局值发出去 ——
      // 两个命名空间互相串味正是本次双键化要消灭的东西。
      if (item.scope !== query.scope) continue
      // 写回前再判一次空：用户可能在请求在飞时填过了
      if (wanted.includes(item.name) && !sink[item.name]) {
        sink[item.name] = item.value ?? ''
      }
    }
    const loaded = page * MAX_PAGE_SIZE
    const allWantedFound = wanted.every((k) => sink[k] !== undefined)
    // `!data.items.length` 也是终止条件：total 与实际行数不一致时（并发删除）
    // 只看 loaded >= total 会空转翻页。
    if (allWantedFound || loaded >= data.total || !data.items.length) return
    page += 1
  }
}

async function prefillSampleVars() {
  if (!props.projectId) return
  const seq = ++prefillSeq
  const projectId = props.projectId
  // 两组各自只处理"名单里有、值还空着"的键；两组都空就一次请求都不发。
  const missingGlobal = captureVars.value.filter((k) => !globalSampleVars.value[k])
  const missingIface = interfaceCaptureVars.value.filter((k) => !ifaceSampleVars.value[k])
  if (missingGlobal.length) {
    try {
      await fillSampleVars(projectId, missingGlobal, globalSampleVars.value,
        { scope: 'global' }, seq)
    } catch { /* 预填失败不打断用户：留空照常可以手填 */ }
  }
  // 接口组：**必须**带当前接口 id（spec §5.3 C7 裁决）。没有 apiId 就没有
  // "该接口的持久值"可言，宁可留空让 AI 判 undefined（那是**正确**的结论），
  // 也不去全表硬匹配 —— 拿别的接口的值试运行通过、真实运行却不同，更坏。
  if (missingIface.length && props.apiId != null) {
    try {
      await fillSampleVars(projectId, missingIface, ifaceSampleVars.value,
        { scope: 'interface', apiId: props.apiId }, seq)
    } catch { /* 同上 */ }
  }
}

/** REQ-054：日志"问 AI"槽（一次性）：打开抽屉时填入诊断提问 */
const AI_ASK_KEY = 'simmock:ai-ask'
function consumeAskSlot() {
  try {
    const raw = sessionStorage.getItem(AI_ASK_KEY)
    if (!raw) return
    const slot = JSON.parse(raw)
    if (slot && typeof slot.question === 'string' && slot.question) {
      intent.value = slot.question
      if (typeof slot.context === 'string' && slot.context) {
        extraText.value = slot.context
      }
    }
    sessionStorage.removeItem(AI_ASK_KEY)
  } catch { /* ignore */ }
}
checkTasksOnOpen()
onUnmounted(stopPolling)
/** 「示例值」的两份状态：**按命名空间分开**，与 `sample_vars` 双键一一对应。
 *
 * 为什么不能沿用扁平的单份 `Record<string,string>`（Task 7 前的写法）：两个命名
 * 空间**允许同名**（模型层唯一约束是 (project_id, api_key, name) 三元，global 行
 * api_key=0、interface 行 = 所属 api），扁平结构下同名的两个输入框共用一个键 ——
 * 用户改接口级的值，全局级的那个框跟着变，发出去的"两份"其实是一份。
 * 分开存之后「这个值属于哪个命名空间」由结构本身保证，不靠名字猜。 */
const ifaceSampleVars = ref<Record<string, string>>({})
const globalSampleVars = ref<Record<string, string>>({})
const conversations = ref<AIConversationBrief[]>([])
const convsLoading = ref(false)
const conversationId = ref(0)
const messages = ref<ThreadMsg[]>([])
const lastResult = ref<AiAssistResult | null>(null)

// ---------------------------------------------------------------------------
// ===== 接共享壳（AiPanelShell）的一段：壳只管「长什么样」，这里管「是什么」 =====
// ---------------------------------------------------------------------------

/** 壳的实例：只为了「消息区滚到底」—— 滚动容器（.aip-stream）搬进壳的模板后
 *  ref 不在本组件手上，壳把滚法 expose 出来了（与 A 侧同一写法）。 */
const aiShellRef = ref<InstanceType<typeof AiPanelShell> | null>(null)
function scrollThread() {
  void aiShellRef.value?.scrollToEnd()
}

/**
 * 归一化成壳认识的 `ShellMessage`（规格 §4.3 —— 壳不认识 ThreadMsg）。
 *
 * 一一映射、同序同长，所以模板里 `#assistant="{ index }"` 的序号即 `messages` 的下标。
 * user 行由壳自己渲染（.aip-user-text，取代改造前的 .aa-user-bubble 灰泡）；
 * assistant 行的内部整块走 #assistant，壳不碰 parsed / meta。
 */
const aaMessages = computed<ShellMessage[]>(() => messages.value.map((m) => ({
  key: String(m.id),
  role: m.role,
  userText: m.content,
})))
/** `#assistant` 插槽里按序号取回那一条（壳给的 `msg` 只有 `{key, role}`）。 */
function aaMsgAt(i: number): ThreadMsg {
  return messages.value[i]
}

/** 左列会话列表：AI 未启用时不列（改造前整个主体被 v-else 挡掉，等价）。 */
const aaConvs = computed(() => (aiEnabled.value ? conversations.value : []))

const aaTurnCount = computed(() => turnCount(messages.value))

/**
 * 四态。`browsing` 恒为 false：B 没有只读浏览态 —— 720px 历史面板里的「打开」
 * 是**可以接着追问**的（openConversationById → onSelectConversation 之后输入区
 * 照常可发），与 A 的「历史浏览 = 只读，要先点继续编辑」语义相反。
 * 所以壳的「历史浏览」tag 与「继续编辑」按钮在 B 里不会出现（见 aaResumeConv）。
 */
const aaMode = computed<AiPanelMode>(() => panelMode({
  visible: props.visible, convId: conversationId.value, browsing: false,
}))

/** 顶栏标题：会话标题（= 首条意图）；新会话没有会话，说清楚从哪开始。 */
const aaHeadTitle = computed(() => {
  if (aaMode.value === 'new') return t('aiAssist.headNew')
  return convTitle(conversations.value.find((c) => c.id === conversationId.value))
})
const aaHistoryHint = computed(
  () => t('aiAssist.historyHintList', { n: aaConvs.value.length }),
)
const aaEmptyHint = computed(() => {
  if (!aiEnabled.value) return t('aiAssist.emptyNotEnabled')
  if (aaMode.value === 'last') return t('aiAssist.emptyLast')
  return t('aiAssist.emptyNew')
})
/** 壳的 `loading`：生成在飞时锁住左列与「继续编辑」。
 *  顺带把「AI 未启用」也算进去 —— 那个状态下面板本就不可用（改造前主体被 v-else
 *  挡掉），用同一个锁把左列一起锁住，行为与改造前等价。 */
const aaBusy = computed(() => generating.value || !aiEnabled.value)

/** 壳左列点会话：必须显式设 conversationId —— onSelectConversation 只加载消息
 *  不改状态，漏掉会让高亮停在旧会话（2026-08-31 用户实测的坑，见 openConversationById）。 */
async function aaSelectConv(id: number) {
  conversationId.value = id
  await onSelectConversation(id)
}

/** 壳的「继续编辑」（只在 browse 态出现）。B 恒不在 browse 态（见 aaMode），所以这个
 *  处理器今天不会被调用 —— 写出来是为了契约完整：将来真给 B 加只读浏览，按钮已经接
 *  在这，不会静默无反应。语义上「退出浏览态」= 回到可编辑的新会话。 */
function aaResumeConv() {
  newConversation()
}

const captureVars = computed(() => props.captureVars || [])
/** 接口级（`${vars.interface.*}`）名单。两个输入区各吃一份，**不互相代填**：
 *  名单错了不是"少一个框"，是把值发到另一个命名空间（见 captureVars 的注释）。 */
const interfaceCaptureVars = computed(() => props.interfaceCaptureVars || [])

const sourceLabel = computed(() => {
  const map: Record<string, string> = {
    project_config: t('aiAssist.srcProject'),
    public_config: t('aiAssist.srcPublic'),
    env: t('aiAssist.srcEnv'),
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
// 源切换器（Phase 4）：抽屉级状态，默认 default，切会话保留
const sourceSel = ref<SourceValue>({ kind: 'default', key: 'default:' })
const aiSourcesList = ref<AISourceItem[]>([])
const sourcesLoading = ref(false)
async function loadSources() {
  sourcesLoading.value = true
  try {
    aiSourcesList.value = (await aiSources(props.projectId)).data.sources
  } catch {
    aiSourcesList.value = []
  } finally {
    sourcesLoading.value = false
  }
}
loadStatus()
loadSources()
loadConversations().catch(() => {})

async function loadConversations() {
  convsLoading.value = true
  try {
    const { data } = await listAIConversations(props.projectId, 'template')
    conversations.value = data
  } catch {
    conversations.value = []
  } finally {
    convsLoading.value = false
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
  extraText.value = ''
}

async function onDeleteConversation() {
  if (!conversationId.value) return
  if (!(await confirmAction(t('aiAssist.deleteConvConfirm'), t('aiAssist.deleteConvTitle')))) return
  await deleteAIConversation(props.projectId, conversationId.value)
  ElMessage.success(t('aiAssist.deleted'))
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

const SMART_META_KEYS = new Set(['method', 'path', 'query', 'params', 'headers', 'body', 'path_params'])

interface SmartExtra {
  query: Record<string, string>
  body?: unknown
  /** 信封之外的 method/path 等直透字段 */
  passthrough: Record<string, unknown>
  /** 无法结构化的自然语言补充，直接拼进 intent */
  notes: string
}

/** 智能补充信息解析：JSON 请求体 / {query,body} 信封 / k=v / 带参 URL / 自然语言。
 *  返回 { query, body, passthrough, notes }；首字符像 JSON 却解析失败时抛错。 */
function parseSmartExtra(raw: string): SmartExtra {
  const empty: SmartExtra = { query: {}, passthrough: {}, notes: '' }
  let text = (raw || '').trim()
  if (!text) return empty
  // 去 markdown 代码围栏（```json ... ```）
  const fence = text.match(/^```(?:json|http|text)?\s*\n([\s\S]*?)\n```\s*$/i)
  if (fence) text = fence[1].trim()
  if (!text) return empty

  // 1) JSON：对象→请求体（或信封）；数组→请求体；像 JSON 却非法→报错
  if (text.startsWith('{') || text.startsWith('[')) {
    let parsed: unknown
    try {
      parsed = JSON.parse(text)
    } catch {
      throw new Error(t('aiAssist.extraJsonInvalid'))
    }
    if (Array.isArray(parsed)) return { ...empty, body: parsed }
    if (parsed && typeof parsed === 'object') {
      const obj = parsed as Record<string, unknown>
      const keys = Object.keys(obj)
      if (keys.some((k) => SMART_META_KEYS.has(k))) {
        const queryRaw = (obj.query ?? obj.params ?? {}) as Record<string, unknown>
        const query: Record<string, string> = {}
        for (const [k, v] of Object.entries(queryRaw)) query[k] = String(v ?? '')
        const rest: Record<string, unknown> = {}
        for (const k of keys) if (!SMART_META_KEYS.has(k)) rest[k] = obj[k]
        const body = 'body' in obj ? obj.body : (Object.keys(rest).length ? rest : undefined)
        const passthrough: Record<string, unknown> = {}
        if (obj.method !== undefined) passthrough.method = obj.method
        if (obj.path !== undefined) passthrough.path = obj.path
        if (obj.headers !== undefined) passthrough.headers = obj.headers
        if (obj.path_params !== undefined) passthrough.path_params = obj.path_params
        return { query, body, passthrough, notes: '' }
      }
      return { ...empty, body: obj }
    }
    return { ...empty, notes: text }
  }

  // 2) 带参 URL：取 query，路径（非根）记入 notes
  if (/^https?:\/\//i.test(text) || /\?.*=/.test(text)) {
    try {
      const u = new URL(text, 'http://localhost')
      const query: Record<string, string> = {}
      u.searchParams.forEach((v, k) => { query[k] = v })
      if (Object.keys(query).length) {
        const notes = u.pathname && u.pathname !== '/' ? t('aiAssist.requestPath', { path: u.pathname }) : ''
        return { ...empty, query, notes }
      }
    } catch {
      /* 不是合法 URL，继续往下走 */
    }
  }

  // 3) 每行 k=v → Query
  const lines = text.split('\n').map((l) => l.trim()).filter(Boolean)
  if (lines.length && lines.every((l) => /^[^=]+=[\s\S]*$/.test(l))) {
    return { ...empty, query: parseKv(text) }
  }

  // 4) 自然语言补充
  return { ...empty, notes: text }
}

async function onGenerate() {
  // P1 死锁修复（第六轮评审）：JSON 校验是纯同步计算且无副作用，
  // 必须放在 generating=true / 乐观上屏之前——否则校验失败 return
  // 会绕过 finally 的 generating 复位，叠加三路关闭禁用即抽屉死锁
  // 意图守卫：无意义输入（纯数字/重复字符）直接引导，不烧 LLM 调用
  if (meaninglessIntent(intent.value)) {
    ElMessage.warning(intentHint())
    return
  }
  let smart: SmartExtra = { query: {}, passthrough: {}, notes: '' }
  let exampleRef = ''
  const extra = extraText.value.trim()
  if (extra) {
    if (extraKind.value === 'example') {
      // 期望示例：原文直达 intent 做格式参考，不解析、不进试运行
      exampleRef = extra
    } else {
      try {
        smart = parseSmartExtra(extra)
      } catch (e) {
        ElMessage.error((e as Error).message)
        return
      }
    }
  }
  const extras: string[] = []
  if (smart.notes) extras.push(t('aiAssist.promptExtraInfo', { text: smart.notes }))
  if (exampleRef) extras.push(t('aiAssist.promptExpected', { text: exampleRef }))
  const finalIntent = extras.length ? `${intent.value}\n\n${extras.join('\n\n')}` : intent.value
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
        .sort((a, b) => parseUtcMs(b.updated_at) - parseUtcMs(a.updated_at))[0]
      if (!hit) return
      const task = tasks.value.find((x) => x.conversationId === 0)
      if (task) {
        task.conversationId = hit.id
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
    // 双键：两个命名空间**各发一份**（后端 _build_validation_context 原样透传成
    // `vars`）。只发 global 一键时，${vars.interface.x} 在本地试运行里恒为
    // 「变量未定义」，AI 会把**正确**的接口级模板"修"成 global —— 这正是本 task 的 P0。
    const { data } = await aiTemplateAssist(
      props.projectId,
      {
        intent: finalIntent,
        mode: props.mode,
        context: {
          method: 'GET',
          path: '/',
          ...smart.passthrough,
          query: smart.query,
          body: smart.body,
        },
        current_template: props.currentTemplate || undefined,
        sample_vars: { interface: ifaceSampleVars.value, global: globalSampleVars.value },
        conversation_id: conversationId.value || undefined,
        // ⚠️ 取**界面语言**，不是浏览器语言（2026-10-30 审计实测）：原来用
        // `navigator.language` 时，英文界面 + 中文浏览器会发 'zh'，后端提示词第 4 行
        // 变成"全程使用简体中文"，AI 的说明与示例载荷整段中文 —— 与界面相反。
        // ⚠️ 也不能直接传 `currentLocaleTag()`：'zh-CN' 会被后端 `ui_lang == "zh"`
        // 判成英文（实测）。这里只发归一化后的 'zh' | 'en'。
        ui_lang: uiLangFor(locale.value),
        // 源切换器（default 不传，后端走正常链路；温度/上限走服务端缺省）
        source: sourceSel.value.kind === 'default'
          ? undefined
          : { kind: sourceSel.value.kind, binding_id: sourceSel.value.binding_id ?? undefined },
      },
      { signal: currentAbort.value?.signal },
    )
    lastResult.value = data
    if (data.warning) ElMessage.warning(data.warning)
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
      ElMessage.info(t('aiAssist.resultStored', { id: data.conversation_id }))
    }
    intent.value = ''
    await loadConversations()
  } catch (e) {
    const err = e as { code?: string; name?: string }
    if (err?.code === 'ERR_CANCELED' || err?.name === 'CanceledError') {
      cancelled = true
      // 后端已协作式取消（客户端断开 → 生成循环中止并落"已停止"标记），
      // 任务彻底移除：停止 = 用户明确不要了
      ElMessage.info(t('aiAssist.stopped'))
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
/* ==========================================================================
   #top 全宽区（未启用提示 / banner）：改造前它们挂在抽屉 body 顶部，水平内边距
   20px 是为了对齐 drawer 的 body 内边距；改接壳后它们在弹窗 body 里，弹窗自带
   内边距 —— 20px 的横向缩进去掉，垂直节奏原样（不然会多缩一截显得偏左）。
   ⚠️ 源切换器**不在这一块**了：2026-10-08 挪进 #composer 的 .aa-foot（与基准 A
   BankOpDialog 的「意图 → AI 源 → 动作行」同形同位），见下面 .aa-source-row 处的
   注释。它的规则仍留在本文件（只是从 #top 段挪到了 .aa-foot 段的说明里）。
   ========================================================================== */
.aa-banner {
  padding: 0 0 8px;
  display: flex;
  align-items: center;
  gap: 8px;
}
/* 未启用态：独立块布局（禁止复用 .aa-banner——它的 flex 行样式会和 el-alert
 * 内部结构打架；禁止负 margin 叠块，按钮与提示保持正常文档流间距） */
.aa-off { margin: 0 0 8px; }
.aa-off-actions { margin: 0 0 12px; }
/* 源切换器行（2026-10-08 从 #top 全宽区挪进 .aa-foot，与基准 A 同位）。
 *
 * 间距/缩进**实测得来**，不是估的（Playwright + getComputedStyle，项目 6 的 B 面板开
 * 着、AI 已启用态实测值）：
 *   - 横向：.aa-foot / .el-form / .el-form-item__content / .aa-source-row 的
 *     left **全部 = 531px** → 源行的横向缩进天然就是 0，已经落在 form 的 label 列起点上，
 *     与输入框、动作行左边对齐。所以 `padding: 0` 保持不动（早先为「全宽顶部」写的
 *     20px 横向缩进，在接共享壳那轮就已经去掉了 —— 这里不是新写的）。
 *   - 纵向：.aa-foot 内同级 .el-form-item 的 computed padding = 0px，节奏来自
 *     `.aa-foot .el-form-item { margin-bottom: 10px }`（EP 默认 18px 被这条覆盖）。
 *     源行紧跟 .el-form 之后，它**不需要自己的上边距**：最后一个 form-item 的
 *     10px margin-bottom 已经穿透 .el-form 落到源行上方（实测 form 底 733.19px →
 *     源行顶 743.19px = 10.0px，与两个 form-item 之间的间距完全相同）。
 *     加 margin-top 会多出一截（A 的 .db-sql-actions 用 6px，但那是它自己的动作行）。
 * 所以这一块维持 padding: 0 / 无 margin —— 值本身不动，位置变了而已。 */
.aa-source-row {
  padding: 0;
  display: flex;
  align-items: center;
  gap: 8px;
}
.aa-source-label {
  flex: none;
  font-size: 12px;
  color: var(--mp-color-text-secondary);
}
/* ⚠️ 这条**看着**够不到、实际生效（2026-10-08 实测钉住），别当死规则删：`.el-select`
 * 是 el-select 组件的**根元素**。Vue 3 的 scoped 只把 data-v 打在「本组件模板里写出的
 * 元素」+「子组件的根元素」上 —— 根元素算后者，所以它带得住宿主的 data-v。
 * 实测（B 面板，宿主 scope = data-v-ec6fba65）：
 *   dv = [data-v-6412a120(AiSourceSelect 自己的), data-v-ec6fba65(B 的)]、matches=true、
 *   computed flex = 1 1 0%。删掉它源行里的 select 立刻不伸展、右侧留一截。 */
.aa-source-row .el-select {
  flex: 1;
}
/* 状态 pill：收敛为柔和语义色（EP 默认 tag 高饱和，显"炸"）
 *
 * ⚠️ 下面 4 组选择器（.el-tag 与三个 --类型 修饰类）**看着**够不到 EP 的内部节点、
 * 实际全部生效，原因是同一个：`.el-tag` 与 `.el-tag--success/info/danger` 都是
 * **el-tag 组件根元素**上的类（修饰类与基类在同一个 <span> 上），而子组件的根元素
 * 带得住宿主的 data-v，所以这些 scoped 规则正常命中。
 * 实测（项目 6 的 B 面板已开会话，宿主 scope = data-v-ec6fba65）：
 *   - `.aa-banner .el-tag`            tag 根 dv=[data-v-ec6fba65]、matches=true、
 *                                     border-radius=999px、font-weight=600、
 *                                     border-color=transparent
 *   - `.aa-banner .el-tag--success`   background-color=rgb(220,252,231)=#dcfce7
 *     （EP 默认 --el-color-success-light-9=#f0f9eb，被这条压过 → 确实是本条在起作用，
 *      不是碰巧同色）
 *   - `.aa-actions .el-tag--danger`   同理 #fee2e2/#b91c1c（EP 默认 #fef0f0/var(--mp-chip-delete)）
 *   - `.aa-assistant-card .el-tag--info` 同理 var(--mp-color-bg-soft)=#f1f5f9 /
 *     var(--mp-color-text-secondary)=#64748b（EP 默认 #f4f4f5/var(--mp-color-text-secondary)）
 *
 * `--info` 这两项目前在 B 的 banner / 卡片里**还没有对应的 el-tag**（banner 只有
 * type="success"，卡片只有 success / danger），规则本身有效、只是暂时打不到东西 ——
 * 以后往这两处加 type="info" 的 tag 会自动吃到柔和配色，不必再写规则。
 *
 * 真正够不到的是 EP 的**内部后代节点**（类名带 `__` 段的那种），B 侧唯一的例子
 * `.el-form-item__label` 已于同日删掉，见下面 .aa-foot 处的留档。判别口诀与全仓机器
 * 判据见 frontend/scripts/ai-panel-shell.test.mts 第 ⑥ 组。
 *
 * 2026-10-08 补：本段上一版注释只写「EP 默认 tag 高饱和，显炸」，读起来像在描述一条
 * 够不到的规则。实测证明它一直生效，所以意图与实现一致 —— 不改值，只补上「为什么
 * 够得到」，免得下一个人把它当死代码删掉（删了状态 pill 会当场变回高饱和方角）。 */
.aa-banner .el-tag,
.aa-assistant-card .el-tag,
.aa-actions .el-tag {
  border-radius: 999px;
  font-weight: 600;
  border-color: transparent;
}
.aa-banner .el-tag--success,
.aa-assistant-card .el-tag--success,
.aa-actions .el-tag--success {
  background: #dcfce7;
  color: #15803d;
}
.aa-banner .el-tag--info,
.aa-assistant-card .el-tag--info {
  background: var(--mp-color-bg-soft);
  color: var(--mp-color-text-secondary);
}
.aa-assistant-card .el-tag--danger,
.aa-actions .el-tag--danger {
  background: #fee2e2;
  color: #b91c1c;
}
/* #side-actions（左列顶部额外入口）：原 header 的两个图标按钮。
   壳的「新开窗口」与左列会话列表已经占了左列最显眼的位置，这里只放「删除当前会话」
   和「会话历史」（带未读角标）。图标按钮本身的样式一字未改。 */
.aa-side-actions {
  display: flex;
  align-items: center;
  gap: 6px;
}
.aa-icon-btn {
  flex: none;
  border: 1px solid transparent;
  background: none;
  color: var(--mp-color-text-secondary);
  padding: 7px;
  border-radius: var(--mp-radius-md);
  display: inline-grid;
  place-items: center;
  cursor: pointer;
  transition: background 150ms ease, color 150ms ease;
}
.aa-icon-btn:hover:not(:disabled) {
  background: var(--mp-color-bg-soft);
  color: var(--mp-color-text-primary);
}
.aa-icon-btn:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}
/* 同样是「根元素带宿主 data-v」那一类（`.el-icon` 是 el-icon 的根，判别口诀见上面
 * .aa-source-row .el-select 处）：实测两个图标 dv=[data-v-ec6fba65]、matches=true、
 * computed font-size=15px。别当死规则删。 */
.aa-icon-btn .el-icon {
  font-size: 15px;
  display: block;
}
.aa-icon-btn.is-danger:hover:not(:disabled) {
  background: var(--el-color-danger-light-9);
  color: var(--el-color-danger);
}
.aa-hist-badge {
  flex: none;
  display: inline-grid;
  place-items: center;
}
.aa-current {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
/* 对话流的**外层容器与消息行骨架**（.aa-thread / .aa-msg / .aa-msg-* / .aa-user-bubble）
   2026-09-30 随共享壳一起移走：壳的 .aip-stream 承担滚动容器，.aip-msg + .aip-msg-role
   + .aip-msg-body 承担消息行骨架，user 行由壳的 .aip-user-text 渲染（取代左灰泡）。
   卡片本体（.aa-assistant-card）留下：它仍是 B 的折叠态蓝卡，一行未改。
   原先那条 `align-self: flex-end` 已删：父级从 .aa-thread（column flex）变成壳的
   .aip-msg-body（普通块）后，AI 卡片**实际从右对齐变成了左对齐** —— 是一次可见变化，
   而结果正是我们要的（与 A 的左对齐统一）。留着一条什么都不做的声明只会让下一个人读
   注释以为卡片还是右对齐的。`max-width: 92%` 仍生效（那是相对 .aip-msg-body 的宽度）。 */
.aa-assistant-card {
  max-width: 92%;
  background: var(--mp-color-primary-soft);
  border: 1px solid #dbeafe;
  border-radius: 12px 12px 4px 12px;
  padding: 12px 14px;
  font-size: 13px;
}
/* 错误提示：白底 + 浅红边 + 深红字，避免整块高饱和红 */
.aa-err {
  margin: 8px 0 6px;
  background: #fff;
  border: 1px solid #fecaca;
  border-radius: var(--mp-radius-md);
}
.aa-section-title {
  font-size: 13px;
  font-weight: 700;
  margin: 10px 0 6px;
  color: var(--mp-color-text-primary);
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
/* 底部输入区（壳的 #composer，在 .aip-main 末尾）。
   原来是抽屉里的「贴底固定条」：border-top 分隔线 + 14px 20px 内边距，撑的是
   `.el-drawer__body` 那条满高弹性布局。改接壳后它在弹窗里，弹窗 body 自带内边距 ——
   保留 border-top 会在「消息区 / 输入区」之间多出一道 A 没有的分隔线，
   保留 20px 会比 A 的输入区多缩一截，所以两处去掉，让结构与 A 一致。
   内部只留 .aa-form 与下面那条 .aa-foot .el-form-item —— 原先这里还有第三条
   `.aa-foot .el-form-item__label`，2026-10-08 删了（它从来没生效过，留档见其后）。 */
.aa-foot {
  flex: none;
}
.aa-form {
  margin-top: 0;
}
/* 活的：`.el-form-item` 是 el-form-item 的**根元素**，带得住宿主 data-v（判别口诀见
 * 上面 tag 那段与 .aa-source-row .el-select 处）。实测（B 面板）：
 * dv=[data-v-ec6fba65]、
 * matches('.aa-foot[data-v-ec6fba65] .el-form-item[data-v-ec6fba65]')=true、
 * computed margin-bottom=10px（EP 默认 18px 被这条压住）——
 * 上面 .aa-source-row 那段「实测间距 10.0px」的结论就是靠它成立的，所以这条不能删。 */
.aa-foot .el-form-item {
  margin-bottom: 10px;
}

/* ===== 2026-10-08 删掉一条**从来没生效过**的 scoped 规则（原样留档）=====
 *
 *   .aa-foot .el-form-item__label {
 *     font-size: 13px;
 *     font-weight: 600;
 *     color: var(--mp-color-text-primary);
 *     padding-bottom: 6px;
 *   }
 *
 * 为什么它够不到：`.el-form-item__label` 是 el-form-item **内部**的 <label>，由 EP 自己
 * 渲染，既不是「B 模板里写出的元素」也不是「子组件的根元素」，所以不带 B 的 data-v。
 * 编译成 `.aa-foot[data-v-x] .el-form-item__label[data-v-x]` 之后永远匹配不上 ——
 * 不报错、不报警、测试全绿，只是上面四个声明一个都不生效（静默失效的典型形态）。
 *
 * 实测（B 面板已开会话，宿主 scope = data-v-ec6fba65）：
 *   - 该 <label> 的 data-v 属性列表 = **空数组**（对照：同页 .el-form-item 根节点
 *     dv=[data-v-ec6fba65]、el-tag 根节点 dv=[data-v-ec6fba65]）
 *   - matches('.aa-foot[data-v-ec6fba65] .el-form-item__label[data-v-ec6fba65]')=**false**
 *   - computed：font-size=12px（EP 默认；规则想要的 13px 从未出现过）、
 *     font-weight=400（不是 600）、color=rgb(51,65,85)（EP 的 --el-text-color-regular，
 *     不是 --mp-color-text-primary）、padding-bottom=0px（不是 6px）
 *   - 删掉前后把这四条的 computed 值与元素盒子（x/y/w/h）逐项对比过，**完全相同**
 *     —— 死规则留着不留，渲染结果一个像素都不差。
 *
 * 连带作废的注释：原 .aa-foot 那段末尾写的「内部的 .el-form-item / .el-form-item__label
 * 规则一字未改」，其中 `__label` 那一半已不成立，已在上面改成「原先还有第三条，已删」。
 *
 * ⚠️ 待定 —— **这条的意图没有实现，别当成已完成**（用户已明确：本次让 B 跟基准面板 A
 * 走、零像素变化，所以不加 :deep()）：
 *   那条规则想表达的是「输入区的 label 要比 EP 默认（12px / 400 / 弱化色）更醒目一点」：
 *   13px、600、主色、6px 下间距。真要落地只能走 `:deep()`，例如
 *     .aa-foot :deep(.el-form-item__label) { font-size: 13px; … }
 * 而**基准 A（BankOpDialog.vue）那边必须同时改** —— A 的 #composer 里有同形状的
 * el-form-item + AiSourceSelect，只改 B 会让 B 的输入区 label 比 A 更重，
 * 「两个同形面板里同一个控件长得不一样」正是这一系列改造要消灭的东西（规格 §6.2 以 A
 * 为视觉基准，A 只读不写）。所以这里只把意图与前置条件记下来，等两侧一起改时再动。
 * 全仓同类形状的机器判据（含豁免名单）：frontend/scripts/ai-panel-shell.test.mts ⑥ 组。 */
/* 补充信息类型切换（原型 seg 分段） */
.aa-extra-label {
  display: flex;
  align-items: center;
  justify-content: space-between;
  width: 100%;
  gap: 8px;
}
.aa-seg {
  display: inline-flex;
  border: 1px solid var(--mp-color-border);
  border-radius: var(--mp-radius-md);
  overflow: hidden;
  flex: none;
}
.aa-seg button {
  border: none;
  background: var(--mp-color-bg-card);
  padding: 4px 10px;
  font-size: 12px;
  font-weight: 500;
  color: var(--mp-color-text-secondary);
  cursor: pointer;
  transition: background 150ms ease, color 150ms ease;
}
.aa-seg button.on {
  background: var(--mp-color-primary);
  color: #fff;
  font-weight: 600;
}
.aa-extra-hint {
  font-size: 12px;
  color: var(--mp-color-text-secondary);
  line-height: 1.6;
  margin-top: 6px;
}
.aa-actions {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-shrink: 0;
  margin-top: 10px;
}
/* 主按钮右对齐（原型：银行变量提示居左，生成按钮居右） */
/* 同上（`.el-button` 是 el-button 的根元素）：实测发送按钮 dv=[data-v-ec6fba65]、
 * matches=true，这条负责把它推到动作行右端。 */
.aa-actions > .el-button {
  margin-left: auto;
}
.aa-attempts {
  font-size: 12px;
  color: var(--el-text-color-secondary);
  display: inline-flex;
  align-items: center;
  gap: 6px;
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
/* 生成中占位：原型 typing 灰泡（左对齐 + shimmer 由 .aa-dots 承担） */
.aa-generating {
  align-self: flex-start;
  max-width: 88%;
  display: flex;
  flex-direction: column;
  align-items: stretch;
  gap: 8px;
  padding: 12px 16px;
  border: none;
  border-radius: 4px 12px 12px 12px;
  color: var(--mp-color-text-regular);
  font-size: 13px;
  background: var(--mp-color-bg-soft);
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
/* 原 `.aa-banner, .aa-foot { flex-shrink: 0 }`（抽屉满高弹性布局的配套）已删：
   .aa-banner 现在在壳的 #top 里（不在任何 flex 容器中），.aa-foot 自己已经写了
   `flex: none`。两条都无处可压，规则已是纯冗余。 */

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
.aa-hist-title {
  color: var(--el-text-color-primary);
}
/* REQ-053：历史筛选条 */
.aa-hist-filters {
  display: flex;
  gap: 8px;
  align-items: center;
  margin-bottom: 10px;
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
.aa-gen-node-note {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
/* 死代码（规格 §5.6，2026-09-30 清）：模板里从来没用过 .aa-gen-node /
   .aa-gen-node-head / .aa-gen-node-arrow —— 节点列表是 `el-collapse.aa-gen-nodes`
   （内部节点由 EP 渲染）+ 一行上面那条 .aa-gen-node-note。留着会让人以为还有第三种
   节点样式。⚠️ 上一版清理把 .aa-gen-node-note 一起删掉了（它不是死代码），
   节点标题会失去单行省略号 —— 「不报错、只是样式掉了」的那一类，靠断言钉住。 */

.aa-think-label {
  font-size: 12px;
  font-weight: 600;
  color: var(--el-text-color-secondary);
  margin: 6px 0 2px;
}
/* 思考过程节点：半透明白卡片，与蓝底融合（不再是死白整块） */
.aa-think-node {
  background: rgba(255, 255, 255, 0.7);
  border: 1px solid #dbeafe;
  border-radius: var(--mp-radius-md);
  padding: 8px 10px;
  margin-bottom: 8px;
}
.aa-think-node:last-child {
  margin-bottom: 0;
}
.aa-think-note {
  font-size: 12.5px;
  color: var(--mp-color-text-regular);
  line-height: 1.6;
}
</style>

<style>
/* ==========================================================================
   全局块存在的**唯一**理由：Element Plus 的内部节点（.el-collapse-item__* /
   .el-alert__* / .el-badge__content / tooltip popper）由 EP 自己的组件渲染，
   不带本组件的 scoped data-v —— scoped 规则（含 :deep）够不到，只能全局类选择器。
   本组件自己写的类名（.aa-*）一律留在上面的 scoped 块里，不要往这里搬。

   2026-09-30 接共享壳时同步清理（规格 §4.2）：
   - 删 `.el-drawer.ai-assist-drawer` 那 2 条：抽屉容器不存在了。满高弹性布局
     （原靠 `.el-drawer__body` 的 flex + min-height:0）现在由壳的 .aip-body /
     .aip-main 承担，弹窗不需要满高。
   - 删与 scoped **逐字节重复**的 16 条（会话历史面板 6 + 生成进度 4 +
     生成节点 5 + .aa-think-label 1）：两份一模一样 = 改一处漏一处的典型来源。
   - 删 3 条死代码 .aa-gen-node / .aa-gen-node-head / .aa-gen-node-arrow
     （规格 §5.6）。
   - `.ai-assist-drawer` 前缀**整体去掉**，不再靠抽屉祖先选择器定位。为什么不给壳
     加一个同名 class 顶上（这是被问到过的备选，做法与理由记在这里）：
     ① 壳是 A/B 共用的，挂 `ai-assist-drawer` 这种 B 专属名会让 A 也背上它，语义错；
     ② el-dialog 是 teleport 到 body 的组件，宿主在 <ai-panel-shell> 上写 class
        能不能落到 .el-overlay 上取决于 EP 的 attrs 继承细节，脆且没人测；
     ③ 下面这些规则要够的全是 EP 内部节点，后代类名（.aa-thinking / .aa-err /
        .aa-hist-badge）在仓库里**只有 B 在用**，限定祖先本来就没收窄任何东西。
        真正起隔离作用的是 `aa-` 前缀，不是祖先。
   ========================================================================== */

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
.has-notify .aa-icon-btn {
  border-color: var(--el-color-danger);
  animation: aa-btn-alert 1.2s infinite ease-in-out;
}
/* prefers-reduced-motion：两处 infinite 动画是**持续运动**，正是该降级的对象
   （前庭不适 / 持续抢占注意力）。短过渡（background/color 150ms）不在降级范围 ——
   那类只改颜色的反馈在 reduced-motion 下无害，全加一遍反而是噪音。
   ⚠️ 降级用 animation:none 而不是缩短时长：缩短了它还是在动。
   ⚠️ 必须保留 border-color：脉冲是"提醒"，红色边框这个静态信号不能一起弄丢，
      否则未读提示在 reduced-motion 下完全看不见。 */
@media (prefers-reduced-motion: reduce) {
  .aa-dots i { animation: none; }
  .has-notify .aa-icon-btn { animation: none; }
}
/* 角标数字稳定显示，不参与脉冲 */
.has-notify .el-badge__content {
  animation: none;
}
/* 角标只展示不交互，否则会挡住历史按钮的点击 */
.aa-hist-badge .el-badge__content {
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

/* 思考过程折叠：去掉白色整块外壳，与蓝卡融为一体（EP 内部节点，需全局） */
.aa-thinking.el-collapse {
  border-top: none;
  border-bottom: none;
}
.aa-thinking .el-collapse-item__header {
  background: transparent;
  border-bottom: none;
  height: 40px;
  font-size: 13px;
  color: var(--mp-color-text-regular);
}
.aa-thinking .el-collapse-item__wrap {
  background: transparent;
  border-bottom: none;
}
.aa-thinking .el-collapse-item__content {
  padding: 4px 0 6px;
}
/* 错误提示内部：深红字 + 红图标（配白底浅红边） */
.aa-err .el-alert__title {
  color: #b91c1c;
  font-size: 13px;
  line-height: 1.6;
  word-break: break-all;
}
.aa-err .el-alert__description {
  color: #b91c1c;
}
.aa-err .el-alert__icon {
  color: #dc2626;
}
</style>
