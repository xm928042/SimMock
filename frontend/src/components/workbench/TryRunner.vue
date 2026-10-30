<!--
  「试一试」抽屉：用模拟模拟请求发一次真实 Mock 请求，展示完整返回。

  设计取舍：
  - 之前还保留"测试请求"按钮只做匹配条件检测，但现在「测试发送」
    已经是真打一次 Mock 端点，命不命中 + 返回什么状态/body 全真实
    链路都跑到了，测试请求的结论不如测试发送直接，故去掉。
  - 模拟请求上下文（method/path/headers/query/body）双向同步回
    父组件 ExampleEditor 的 requestCtx，编辑器的「实时预览」也使用
    同一份模拟数据。
-->
<template>
  <el-drawer v-model="open" :title="t('try.drawerTitle')" direction="rtl" :size="drawerSize">
    <div class="ctx-hint">
      {{ t('try.sharedHint') }}
    </div>

    <try-request-card
      v-model="localCtx"
      :api-path="apiPath"
      :api-match-type="apiMatchType"
      :mock-base-url="mockBaseUrl"
      :project-id="projectId || 0"
      :sending="sending"
      @send="onSend"
    />

    <div class="action-bar">
      <el-alert
        v-if="(risks || []).length > 0"
        type="warning"
        :closable="false"
        show-icon
        class="try-risk"
      >
        <template #title>{{ t('try.riskTitle', { dial: (risks || []).length > 1 ? t('try.riskDial') : '', list: (risks || []).join(t('common.sep.semicolon')) }) }}</template>
      </el-alert>
      <el-tooltip :content="t('try.pasteImportTip')" placement="top">
        <el-button plain @click="openImport">{{ t('try.pasteImport') }}</el-button>
      </el-tooltip>
      <el-tooltip v-if="exampleId" :content="t('try.dryOnlyTip')" placement="top">
        <el-button plain :loading="dryRunning" @click="onDryRun">{{ t('try.dryOnly') }}</el-button>
      </el-tooltip>
      <el-tooltip :content="t('try.refillMergeTip')" placement="top">
        <el-button plain size="small" class="nowrap-btn" @click="emit('refill', 'merge')">{{ t('try.refillMerge') }}</el-button>
      </el-tooltip>
      <el-tooltip :content="t('try.refillOverwriteTip')" placement="top">
        <el-button plain size="small" class="nowrap-btn" @click="emit('refill', 'overwrite')">{{ t('try.refillOverwrite') }}</el-button>
      </el-tooltip>
    </div>

    <el-alert
      v-if="dryResult"
      :type="dryResult.would_be_selected ? 'success' : 'info'"
      :closable="false"
      show-icon
      class="dry-result"
    >
      <!-- 逐条判定已渲染时一律不渲染标题：命中/未命中都由每行自己的标签表白，
           标题再写一句「会命中当前模板」「不命中当前模板」就是重复（用户反馈
           "改头不改尾"）。两种例外保留标题：
           ① 条件快照拿不到、逐条判定没渲染 —— 没标题整块只剩图标；
           ② 条件满足但被其他模板抢先 —— 逐条判定只会显示"命中"，
              说不出被谁抢先，这句标题是唯一的信息来源。 -->
      <template v-if="!dryCondLoaded || (dryResult.matches && !dryResult.would_be_selected)" #title>{{ dryResult.would_be_selected ? t('try.dryHitCurrent') : dryResult.matches ? t('try.dryPreempted') : t('try.dryMissCurrent') }}</template>
      <template #default>
        <!-- 逐条判定会把每个条件的实况逐行列出；matches=false 时 reason 那句诊断
             只是把其中一条换个说法再说一遍（用户实测反馈"同一件事说三遍"）。
             条件快照拿不到、逐条判定没渲染时，才让 reason 兜底。 -->
        <div v-if="dryResult.reason && (dryResult.matches || !dryCondLoaded)">{{ dryResult.reason }}</div>
        <!-- 第 29 轮：候选模板被截断时结论可能失真（真正的赢家可能没被评估到）。
             被测模板本身已强制纳入，但其余模板只取前 200 条。 -->
        <div v-if="dryResult.candidates_truncated" class="dry-truncated">
          {{ t('try.candidatesTruncated', { limit: MATCH_CANDIDATE_LIMIT }) }}
        </div>
        <div v-if="dryResult.candidates.length > 1" class="dry-chain">
          <div
            v-for="c in dryResult.candidates.slice(0, 4)"
            :key="c.example_id"
            class="dry-chain-row"
            :class="{ 'is-hit': c.selected }"
          >
            <span>{{ c.selected ? '▶' : '·' }} {{ c.example_name }}{{ c.is_default ? t('try.dryDefaultTag') : '' }}</span>
            <span class="dry-score" :title="scoreTip(c.score)">{{ c.score && c.score.length ? t('try.dryScore', { cond: c.score[0], strong: c.score[1], len: c.score[2] }) : t('try.dryNoHit') }}</span>
          </div>
        </div>
        <!-- 任务 5：逐条命中色（只读渲染；无条件快照/老接口字段缺失时整块隐藏） -->
        <div v-if="dryCondLoaded" class="dry-rows">
          <div class="dry-rows-title">{{ t('try.rowsTitle') }}</div>
          <div
            v-for="(r, i) in dryRows"
            :key="i"
            class="dry-row"
            :title="dryRowTitle(r)"
          >
            <el-tooltip v-if="r.group === 'path'" :content="t('try.rowEchoTip')" placement="top">
              <el-tag size="small" type="info">{{ t('try.rowEcho') }}</el-tag>
            </el-tooltip>
            <el-tag v-else-if="r.group === 'body' && !dryBodyParseOk" size="small" type="info">{{ t('try.rowBodyRaw') }}</el-tag>
            <el-tag v-else size="small" :type="r.hit ? 'success' : 'danger'">{{ r.hit ? t('try.rowHit') : t('try.rowMiss') }}</el-tag>
            <span class="dry-row-key">{{ dryGroupLabel(r.group) }} · {{ r.key }}</span>
            <span class="dry-row-op">{{ dryOpShort(r.operator) }}</span>
            <span v-if="r.operator !== 'absent' && r.operator !== 'exists'" class="dry-row-expected">{{ r.expected }}</span>
            <code class="dry-row-actual">{{ r.actual === null ? t('try.missing') : r.actual }}</code>
          </div>
        </div>
      </template>
    </el-alert>

    <section v-if="sendResult" class="send-result">
      <div class="sr-head">
        <span class="sr-status" :style="{ background: statusColor(sendResult.status) }">
          {{ sendResult.status || 'ERR' }}
        </span>
        <span class="sr-meta">{{ sendResult.durationMs }} ms</span>
        <span class="sr-meta" v-if="sendResult.contentType">{{ sendResult.contentType }}</span>
        <span class="sr-meta" v-if="sendResult.hitRule">{{ t('try.hitBy', { rule: sendResult.hitRule }) }}</span>
        <!-- 第 50 轮：图标化 + 悬浮说明；跳转目标改为「命中的模板」（接口 + 响应模板） -->
        <el-tooltip
          v-if="sendResult.hitApiId && projectId"
          :content="t('try.jumpHitTip')"
          placement="top"
        >
          <el-button
            link
            size="small"
            type="primary"
            :icon="Promotion"
            :aria-label="t('try.jumpHitAria')"
            @click="jumpToHit"
          />
        </el-tooltip>
        <el-tooltip :content="t('try.clearTip')" placement="top">
          <el-button
            link
            size="small"
            type="primary"
            :icon="Delete"
            :aria-label="t('try.clearAria')"
            @click="clearResult"
          />
        </el-tooltip>
      </div>
      <div class="sr-url" :title="sendResult.url">{{ sendResult.url }}</div>

      <!--
        上游响应引用（设计规格 §6）：后端成功响应新增 `X-Mock-Upstream` 头，
        形如 `api:12#5,example:9#5`。纯展示用途 —— 头不存在、格式不对、
        片段缺字段都只是**少显示这一行**，不报错、不影响本次响应本身的展示
        （头是后端 best-effort 写的，不能因为它把整个响应结果弄丢）。
      -->
      <p v-if="upstreamRefs.length" class="sr-upstream" :title="upstreamTitle">
        {{ t('try.upstreamRefs', { list: upstreamText }) }}
      </p>

      <el-alert v-if="sendResult.error" type="error" :title="sendResult.error" show-icon :closable="false" />

      <template v-else>
        <el-alert
          v-if="stepsFailedKind"
          type="error"
          :closable="false"
          show-icon
          :title="stepsFailedTitle"
        >
          <template #default>
            <el-button v-if="projectId" link type="primary" size="small" @click="jumpToLogs">{{ t('try.viewLogs') }}</el-button>
          </template>
        </el-alert>

        <details class="sr-headers">
          <summary>{{ t('try.respHeaders', { n: Object.keys(sendResult.headers).length }) }}</summary>
          <table class="sr-headers-table">
            <tr v-for="(v, k) in sendResult.headers" :key="k">
              <td class="sr-h-key">{{ k }}</td>
              <td class="sr-h-val">{{ v }}</td>
            </tr>
          </table>
        </details>

        <!--
          任务 11（B5）：响应体按通道分流。判定在 `tryChannelOf`（utils，可单测），
          这里只负责按结论渲染 —— 判据与呈现分开，改判据不需要碰模板。
        -->
        <!--
          跳转提示是**附加**的一行，不取代正文：fetch 跟随完成后字节已在手上，
          所以同源跳转（两步 mock、跳登录页）仍照常显示终点内容（复审 I-3）。
          ⚠️ 终点地址**必须是可点链接** —— URL 型资源的全部用途就是「跳过去看」，
          退化成纯文本等于把这个功能的入口删了（定向复审第 1 条）。
          rel="noopener noreferrer"：跨源打开时不把 opener 交出去、也不带 referrer。
        -->
        <p v-if="sendResult.redirected" class="sr-blob-tip">
          {{ redirectNotice(sendResult.finalUrl) }}
          <a
            v-if="sendResult.finalUrl"
            :href="sendResult.finalUrl"
            target="_blank"
            rel="noopener noreferrer"
          >{{ sendResult.finalUrl }}</a>
        </p>

        <template v-if="sendResult.channel === 'image'">
          <img
            v-if="sendResult.blobUrl"
            :src="sendResult.blobUrl"
            class="sr-blob-img"
            :alt="t('try.imageAlt')"
          />
          <p v-else class="sr-blob-tip">{{ t('try.imageNotReady') }}</p>
          <p class="sr-blob-tip">{{ t('try.binaryNotText') }}</p>
        </template>

        <div v-else-if="sendResult.channel === 'download'" class="sr-blob-tip">
          <span>{{ t('try.attachmentNote') }}</span>
          <a v-if="sendResult.blobUrl" :href="sendResult.blobUrl" :download="sendResult.downloadName">
            {{ t('try.downloadName', { name: sendResult.downloadName }) }}
          </a>
        </div>

        <details v-else class="sr-body-group" :open="bodyOpen">
          <summary class="sr-body-summary" @click.prevent="bodyOpen = !bodyOpen">
            <span class="sr-body-info">
              <el-tag size="small" type="info">{{ sendResult.format.toUpperCase() }}</el-tag>
              <span class="sr-body-size">{{ t('try.bodyChars', { n: sendResult.body.length }) }}</span>
            </span>
            <span class="sr-body-toggle">{{ bodyOpen ? t('try.collapse') : t('try.expand') }}</span>
          </summary>
          <div v-if="sendResult.body" class="sr-body-wrap">
            <body-preview-box :text="sendResult.body" :format="sendResult.format" />
          </div>
          <pre v-else class="sr-body">{{ t('try.emptyBody') }}</pre>
        </details>
      </template>
    </section>

    <!-- REQ-019：历史试运行（回填 / 复制响应） -->
    <section v-if="history.length" class="try-history">
      <div class="th-head" @click="histOpen = !histOpen">
        <span>{{ t('try.historyTitle', { n: history.length }) }}</span>
        <span class="th-toggle">{{ histOpen ? t('try.collapse') : t('try.expand') }}</span>
      </div>
      <div v-if="histOpen" class="th-list">
        <div v-for="(h, i) in history" :key="`${h.t}-${i}`" class="th-row">
          <span class="th-method">{{ h.method }}</span>
          <span class="th-path" :title="h.path">{{ h.path }}</span>
          <span class="th-status" :style="{ background: statusColor(h.status) }">{{ h.status || 'ERR' }}</span>
          <span class="th-meta">{{ fmtTime(h.t) }} · {{ h.durationMs }}ms</span>
          <span class="th-ops">
            <el-button link type="primary" size="small" @click="refillFromHistory(h)">{{ t('try.refill') }}</el-button>
            <el-button link size="small" @click="copyHistoryResp(h)">{{ t('try.copyResponse') }}</el-button>
          </span>
        </div>
      </div>
    </section>
    <!-- 粘贴导入：外部复制的请求描述 → 解析预览 → 补缺/覆盖填入模拟上下文 -->
    <el-dialog
      v-model="importOpen"
      :title="t('try.importTitle')"
      width="640px"
      append-to-body
      :close-on-click-modal="false"
    >
      <div class="imp-desc">{{ t('try.importDesc') }}</div>
      <el-input
        v-model="importText"
        type="textarea"
        :rows="7"
        :placeholder="t('try.importPlaceholder')"
      />
      <div class="imp-bar">
        <el-button size="small" plain @click="pasteFromClipboard">{{ t('try.pasteFromClipboard') }}</el-button>
        <el-tag v-if="importText.trim()" size="small" :type="importResult.format === 'unknown' ? 'danger' : 'success'">
          {{ importFormatLabel(importResult.format) }}
        </el-tag>
      </div>
      <div v-if="importText.trim() && importResult.format !== 'unknown'" class="imp-preview">
        <div class="imp-row"><span class="imp-k">method</span><span class="imp-v">{{ importResult.parsed.method || t('try.keepUnchanged') }}</span></div>
        <div class="imp-row"><span class="imp-k">path</span><span class="imp-v">{{ importResult.parsed.path || t('try.keepUnchanged') }}</span></div>
        <div class="imp-row"><span class="imp-k">headers</span><span class="imp-v">{{ fmtKv(importResult.parsed.headers) }}</span></div>
        <div class="imp-row"><span class="imp-k">query</span><span class="imp-v">{{ fmtKv(importResult.parsed.query) }}</span></div>
        <div class="imp-row"><span class="imp-k">body</span><span class="imp-v imp-body">{{ importResult.parsed.body || t('try.keepUnchanged') }}</span></div>
      </div>
      <el-alert
        v-for="(w, i) in importResult.warnings"
        :key="i"
        type="warning"
        :closable="false"
        show-icon
        class="imp-warn"
      >
        <template #title>{{ w }}</template>
      </el-alert>
      <template #footer>
        <div class="imp-footer">
          <span class="imp-foot-hint">{{ t('try.importFooterHint') }}</span>
          <span class="imp-foot-btns">
            <el-button @click="importOpen = false">{{ t('common.action.cancel') }}</el-button>
            <el-button plain :disabled="!hasImportContent" @click="applyImport('merge')">{{ t('try.fillMerge') }}</el-button>
            <el-button type="primary" plain :disabled="!hasImportContent" @click="applyImport('overwrite')">{{ t('try.fillOverwrite') }}</el-button>
          </span>
        </div>
      </template>
    </el-dialog>
  </el-drawer>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Delete, Promotion } from '@element-plus/icons-vue'
import type { RequestCtx } from '@/api/template'
import type { MatchType } from '@/api/apis'
import { getExample, matchTestExample } from '@/api/examples'
import type { ApiExample } from '@/api/examples'
import { useDrawerSize } from '@/composables/useDrawerSize'
import TryRequestCard from './TryRequestCard.vue'
import BodyPreviewBox from '@/components/common/BodyPreviewBox.vue'
import { copyToClipboard } from '@/utils/clipboard'
import { importFormatLabel, parseImport } from '@/utils/importRequest'
import { pathForParamExtraction } from '@/utils/tryRequestCard'
import { ctxEquals } from '@/utils/requestCtxSync'
import { hasKeyInCurrentLocale } from '@/utils/errorText'
import {
  createBlobSlot,
  downloadNameOf,
  readTryBody,
  redirectNotice,
  tryChannelOf,
  tryFetchErrorText,
  type TryChannel,
} from '@/utils/assetLibrary'

const { t } = useI18n()

const props = defineProps<{
  visible: boolean
  requestCtx?: RequestCtx
  mockBaseUrl?: string
  /** 当前 API 的 path（如 /test），打开试一试时填进模拟请求的 path 默认值 */
  apiPath?: string
  /** 当前 API 的匹配方式。只有 template 才在卡片里推导 path_params 回显 */
  apiMatchType?: MatchType
  /** 当前编辑的模板 id（dry-run 命中测试用；无 id 时隐藏该按钮） */
  exampleId?: number | null
  /** 外呼风险提示（前置步骤/http_函数），非空则发送前二次确认 */
  risks?: string[]
  /** 所属项目 id（命中跳转用） */
  projectId?: number | null
}>()
const emit = defineEmits<{
  (e: 'update:visible', v: boolean): void
  (e: 'update:requestCtx', v: RequestCtx): void
  (e: 'refill', mode: 'merge' | 'overwrite'): void
  /** 试运行发送完成（成功或失败都发）：前置步骤可能刚写回了新的全局变量值，
      宿主该重跑预览，否则编辑器里那份预览还是旧值（用户 2026-10-12 反馈：
      "试一试之后变量更新了，预览里没有实时更新"）。 */
  (e: 'sent'): void
}>()

const open = computed({
  get: () => props.visible,
  set: (v) => emit('update:visible', v),
})

/**
 * REQ-063：窄屏抽屉全屏化。
 *
 * 2026-10-28：走 useDrawerSize 唯一真源（Desktop 40% / 窄屏 95%）。
 *
 * 这里原来自己写了一份"winWidth ref + resize 监听 + computed"—— 注意上面那段
 * 注释正是本项目踩过的坑：在 computed 里裸读 `window.innerWidth` 不是响应式依赖，
 * 只在对它求值那一刻读一次，之后用户拖窄窗口**不会变**（UI 测试实测：
 * 820px 视口下抽屉仍是 40% = 328px，请求卡被压成一条）。所以 resize 监听是
 * 必需的，而这份正确实现现在只有 TryRunner 一家有，ManualDrawer 那份没有。
 * useDrawerSize 把"挂监听"这件事做成默认，四个抽屉共用。 */
const drawerSize = useDrawerSize('40%', '95%')

const localCtx = ref<RequestCtx>(cloneCtx(props.requestCtx))

watch(
  () => props.visible,
  (v) => {
    if (v) {
      localCtx.value = cloneCtx(props.requestCtx)
      // ⚠️ 这里也必须走 clearResult 而不是裸 `sendResult.value = null`：
      // 重新打开抽屉会丢掉上一次那条结果的 blobUrl，裸置空等于泄漏
      // （与「清除」按钮同一条路径，本轮一起修）。
      clearResult()
      dryResult.value = null
      dryRows.value = []
      dryCondLoaded.value = false
      dryBodyParseOk.value = false
      loadHistory()
    }
  },
)
watch(
  localCtx,
  (v) => { emit('update:requestCtx', v) },
  { deep: true },
)

// 父级整对象替换上下文时接进发送路径（抽屉开着也要生效）：
// 智能预填（onOpenTry）、抽屉内补缺/覆盖重填（refillTryCtx）、日志复现
// （consumeReplaySlot）都是直接换掉 ExampleEditor 的 requestCtx。旧版这里
// 只在 props.visible 变化时 clone 一次，抽屉开着期间的外部替换到不了
// onSend 用的 localCtx，表现为「重填了 body 但发出去的请求没有 body」。
// 内容相同则跳过，避免与表单回灌互相触发。
watch(
  () => props.requestCtx,
  (v) => {
    if (!v || ctxEquals(localCtx.value, v)) return
    localCtx.value = cloneCtx(v)
  },
  { deep: true },
)

function cloneCtx(src: RequestCtx | undefined): RequestCtx {
  if (!src) {
    const defPath = props.apiPath && props.apiPath !== '/' ? props.apiPath : '/'
    return {
      method: 'GET', path: defPath, headers: {}, query: {},
      path_params: {}, body: '', client_ip: '',
    }
  }
  const path = (src.path === '/' || !src.path) && props.apiPath && props.apiPath !== '/'
    ? props.apiPath : src.path
  return {
    method: src.method ?? 'GET',
    path: path || '/',
    headers: { ...(src.headers || {}) },
    query: { ...(src.query || {}) },
    path_params: { ...(src.path_params || {}) },
    body: src.body ?? '',
    client_ip: src.client_ip ?? '',
  }
}

/* 测试发送：用模拟请求真打一次 mock 端点，展示完整响应 */
interface SendResp {
  status: number
  durationMs: number
  url: string
  contentType: string
  headers: Record<string, string>
  body: string
  format: 'json' | 'xml' | 'html' | 'text'
  error?: string
  /** REQ-021：命中来源（后端 X-Mock-* 头） */
  hitApiId?: number | null
  hitExampleId?: number | null
  hitRule?: string
  /**
   * 任务 11（B5）：响应体通道。判据在 `tryChannelOf`（utils/assetLibrary），
   * 这里是**它的结果**而不是判据本身 —— 组件只按结论渲染。
   *
   * `image`/`download` 时 `body` 恒为空串，字节在 `blobUrl`（objectURL）。
   */
  channel: TryChannel
  blobUrl?: string
  downloadName?: string
  /**
   * 本次是否跟随过跳转。**只用于多给一行提示**，不改变通道、不影响读正文
   * （复审 I-3：`resp.redirected` 为真的形态远多于「302 资源」，
   * 把它当最高优先级会让普通同源跳转丢失终点正文）。
   */
  redirected?: boolean
  /** 跟随完跳转后的终点地址（`redirected` 为真且拿得到时） */
  finalUrl?: string
}

const bodyOpen = ref(true)

/** REQ-019：试跑历史（按接口隔离存 localStorage，最近 20 次） */
interface TryHistoryItem {
  t: number
  method: string
  path: string
  query: Record<string, string>
  headers: Record<string, string>
  body: string
  status: number
  durationMs: number
  respBody: string
}
const histKey = computed(
  () => `simmock:try-history:${props.mockBaseUrl || ''}${props.apiPath || ''}`,
)
const history = ref<TryHistoryItem[]>([])
const histOpen = ref(false)
function loadHistory() {
  try {
    const raw = localStorage.getItem(histKey.value)
    history.value = raw ? JSON.parse(raw) : []
  } catch {
    history.value = []
  }
}
function pushHistory(item: TryHistoryItem) {
  history.value.unshift(item)
  history.value = history.value.slice(0, 20)
  try {
    localStorage.setItem(histKey.value, JSON.stringify(history.value))
  } catch { /* 配额满则丢弃 */ }
}
function refillFromHistory(item: TryHistoryItem) {
  localCtx.value = {
    method: item.method,
    path: item.path,
    headers: { ...item.headers },
    query: { ...item.query },
    path_params: {},
    body: item.body,
    client_ip: '',
  }
}
async function copyHistoryResp(item: TryHistoryItem) {
  try {
    await copyToClipboard(item.respBody)
    ElMessage.success(t('try.copiedResponse'))
  } catch {
    ElMessage.error(t('common.copy.failed'))
  }
}
function fmtTime(t: number): string {
  const d = new Date(t)
  const p = (n: number) => String(n).padStart(2, '0')
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`
}
/* 粘贴导入：curl / wget / PowerShell / fetch / HTTP 报文 / URL / JSON → 模拟上下文 */
const importOpen = ref(false)
const importText = ref('')
const importResult = computed(() => parseImport(importText.value))
const hasImportContent = computed(() => {
  const p = importResult.value.parsed
  return !!(
    p.method || p.path || (p.headers && Object.keys(p.headers).length) ||
    (p.query && Object.keys(p.query).length) || p.body
  )
})
function openImport() {
  importText.value = ''
  importOpen.value = true
}
async function pasteFromClipboard() {
  try {
    importText.value = await navigator.clipboard.readText()
    if (!importText.value.trim()) ElMessage.info(t('try.clipboardEmpty'))
  } catch {
    ElMessage.error(t('try.clipboardFailed'))
  }
}
function fmtKv(m?: Record<string, string>): string {
  const es = Object.entries(m || {})
  if (!es.length) return t('try.keepUnchanged')
  const shown = es.slice(0, 4).map(([k, v]) => `${k}=${v}`).join('；')
  return es.length > 4 ? t('try.andMore', { shown, n: es.length }) : shown
}
function applyImport(mode: 'merge' | 'overwrite') {
  const p = importResult.value.parsed
  const cur = localCtx.value
  if (mode === 'overwrite') {
    // 解析出的字段整体替换，没解析出的保留原值
    localCtx.value = {
      method: p.method || cur.method,
      path: p.path || cur.path,
      headers: p.headers ? { ...p.headers } : { ...(cur.headers || {}) },
      query: p.query ? { ...p.query } : { ...(cur.query || {}) },
      path_params: { ...(cur.path_params || {}) },
      body: p.body ?? cur.body,
      client_ip: cur.client_ip ?? '',
    }
  } else {
    // 合并：headers/query 合并（导入优先）；method/path/body 只填空项，不冲掉已有值
    localCtx.value = {
      method: p.method && !cur.method ? p.method : cur.method,
      path: p.path && (!cur.path || cur.path === '/') ? p.path : cur.path,
      headers: { ...(cur.headers || {}), ...(p.headers || {}) },
      query: { ...(cur.query || {}), ...(p.query || {}) },
      path_params: { ...(cur.path_params || {}) },
      body: p.body !== undefined && !cur.body ? p.body : cur.body,
      client_ip: cur.client_ip ?? '',
    }
  }
  importOpen.value = false
  ElMessage.success(mode === 'merge' ? t('try.filledMerge') : t('try.filledOverwrite'))
}

const sending = ref(false)
const sendResult = ref<SendResp | null>(null)

/**
 * 上游响应引用（设计规格 §6）：后端成功响应新增 `X-Mock-Upstream` 响应头，
 * 值形如 `api:12#5,example:9#5`（逗号分隔，`#` 后是该快照 id）。
 *
 * 解析是**纯展示**用途，判据只有一条：不合法就丢。头缺失 / 空串 / 片段格式
 * 不对 / 数字不是数字 → 返回空数组，模板里 `v-if` 自然不渲染这一行。
 * 这里刻意**不抛异常**：头由后端 best-effort 写出，前端任何解析错误都不该
 * 影响响应本身的展示（用户此刻要的是 body，不是一行元信息）。
 */
interface UpstreamRef {
  kind: 'api' | 'example'
  id: number
  /** 快照 id；头里没带 `#` 时为 null（老后端/半截头） */
  snapshotId: number | null
}

const upstreamKindLabel = (kind: UpstreamRef['kind']): string =>
  kind === 'example' ? t('try.upstreamKindExample') : 'API'

/** 解析 `X-Mock-Upstream`；不合法片段逐段跳过，永不抛错。 */
function parseUpstreamHeader(raw: string | null | undefined): UpstreamRef[] {
  if (typeof raw !== 'string' || !raw.trim()) return []
  const out: UpstreamRef[] = []
  for (const seg of raw.split(',')) {
    // 只认 `kind:id` 与 `kind:id#snapshot`（`#` 后没数字也算认识 id、只是没快照）；
    // 空白容错，其余一律丢弃
    const m = /^\s*(api|example)\s*:\s*(\d+)\s*(?:#\s*(\d*)\s*)?$/.exec(seg)
    if (!m) continue
    const id = Number(m[2])
    if (!Number.isFinite(id)) continue
    const snap = m[3] ? Number(m[3]) : null
    out.push({
      kind: m[1] as UpstreamRef['kind'],
      id,
      snapshotId: snap !== null && Number.isFinite(snap) ? snap : null,
    })
  }
  return out
}

/** 原始头值（`fetch` 的 headers 键名已小写）；用于 title 排障回显 */
const upstreamRaw = computed(() => sendResult.value?.headers?.['x-mock-upstream'] || '')
const upstreamRefs = computed<UpstreamRef[]>(() => parseUpstreamHeader(upstreamRaw.value))
/** 一行文案：`API 12（快照 #5）、模板 9（快照 #5）` */
const upstreamText = computed(() =>
  upstreamRefs.value
    .map((r) => {
      const label = `${upstreamKindLabel(r.kind)} ${r.id}`
      return r.snapshotId === null ? label : t('try.upstreamSnapshot', { label, id: r.snapshotId })
    })
    .join('、'),
)
const upstreamTitle = computed(() =>
  upstreamRaw.value ? `X-Mock-Upstream: ${upstreamRaw.value}` : upstreamText.value,
)

function buildSendUrl(): string {
  const base = (props.mockBaseUrl || '').replace(/\/$/, '')
  // 路径里可能还留着用户刚打、还没失焦摘走的查询串与 fragment（卡片 @change 才摘）。
  // 查询的唯一真相是 ctx.query，下面会逐项 append —— 不裁掉这里，同一个键就发两遍；
  // fragment 浏览器发送时本就会丢掉，留着只会让 URL 显示与实际请求不一致。
  const rawPath = pathForParamExtraction(localCtx.value.path) || '/'
  const path = rawPath.startsWith('/') ? rawPath : '/' + rawPath
  const url = new URL(base + path, typeof window !== 'undefined' ? window.location.origin : 'http://localhost')
  const q = localCtx.value.query || {}
  for (const [k, v] of Object.entries(q)) {
    if (k) url.searchParams.append(k, v ?? '')
  }
  return url.toString()
}

function pickFormat(ct: string): SendResp['format'] {
  const c = (ct || '').toLowerCase()
  if (c.includes('json')) return 'json'
  if (c.includes('xml')) return 'xml'
  if (c.includes('html')) return 'html'
  return 'text'
}

function prettyBody(body: string, fmt: SendResp['format']): string {
  if (!body) return ''
  if (fmt === 'json') {
    try { return JSON.stringify(JSON.parse(body), null, 2) } catch { return body }
  }
  return body
}

/**
 * 响应字节的 objectURL 槽位（`createBlobSlot`）。
 *
 * 换入/清空/卸载的回收纪律**全在槽位里**：手写 `if (x) revoke(x)` 有三个
 * 漏点（换入第二次、界面清空、卸载），每一个都不报错、只是慢慢吃内存
 * （资源可达 11MB）。详见 `createBlobSlot` 的 docstring。
 */
const blobSlot = createBlobSlot()

/** 「清除」按钮：槽位回收 → 再置空（顺序反了等于没回收）。 */
function clearResult() {
  blobSlot.clear()
  sendResult.value = null
}

async function onSend() {
  // REQ-017：真请求写日志、可触发外呼；有风险项时二次确认
  if ((props.risks || []).length > 0) {
    try {
      await ElMessageBox.confirm(
        t('try.confirmSend', { list: (props.risks || []).join('\n') }),
        t('try.confirmSendTitle'),
        { type: 'warning', confirmButtonText: t('try.confirmSendBtn'), cancelButtonText: t('common.action.cancel') },
      )
    } catch {
      return
    }
  }
  const url = buildSendUrl()
  const method = (localCtx.value.method || 'GET').toUpperCase()
  const headers = new Headers()
  for (const [k, v] of Object.entries(localCtx.value.headers || {})) {
    if (k) headers.set(k, v ?? '')
  }
  const init: RequestInit = { method, headers }
  if (!['GET', 'HEAD'].includes(method)) {
    // 第 50 轮：Body 四分类。form-data 必须用 FormData 发送（boundary 由浏览器
    // 生成），不能把行拼成字符串；其余格式直接发序列化后的字符串。
    if (localCtx.value.body_format === 'form_data') {
      const fd = new FormData()
      for (const r of localCtx.value.body_rows ?? []) {
        if (r.enabled === false || !r.key) continue
        fd.append(r.key, r.value ?? '')
      }
      headers.delete('content-type')  // 交给浏览器写 multipart boundary
      init.body = fd
    } else if (localCtx.value.body) {
      init.body = localCtx.value.body
    }
  }
  sending.value = true
  const start = performance.now()
  try {
    const resp = await fetch(url, init)
    const respHeaders: Record<string, string> = {}
    resp.headers.forEach((v, k) => { respHeaders[k] = v })
    const ct = respHeaders['content-type'] || ''
    const fmt = pickFormat(ct)
    const elapsed = Math.round(performance.now() - start)
    // 通道**只**由 CT/Disposition 决定 —— 它回答「手上这些字节怎么显示」。
    // `resp.redirected` 是**另一条轴**（要不要多给一行提示），不参与分流：
    // fetch 跟随完成后字节已在手上，没有理由丢弃（复审 I-3）。
    const channel = tryChannelOf(ct, respHeaders['content-disposition'])
    const redirected = resp.redirected === true
    const base = {
      status: resp.status,
      durationMs: elapsed,
      url,
      contentType: ct,
      headers: respHeaders,
      format: fmt,
      channel,
      redirected,
      finalUrl: redirected ? (resp.url || undefined) : undefined,
      hitApiId: respHeaders['x-mock-api-id'] ? Number(respHeaders['x-mock-api-id']) : null,
      hitExampleId: respHeaders['x-mock-example-id'] ? Number(respHeaders['x-mock-example-id']) : null,
      hitRule: respHeaders['x-mock-matched-rule'] || '',
    }
    // ⚠️ 读法由 `readTryBody` 按通道决定（判据在 utils，可单测）：
    // 二进制走 text() 会按 UTF-8 解码，出来是乱码且不可逆。
    // 返回值以 channel 为判别键，所以下面只能顺着 `read.channel` 走 ——
    // 不存在「channel 是 image 但读到的是 text」这种不一致（复审 Minor：
    // 上一版的 `new Blob()` 静默兜底已随该改动删除）。
    const read = await readTryBody(resp, channel)
    if (read.channel === 'image' || read.channel === 'download') {
      const name = downloadNameOf(
        respHeaders['content-disposition'],
        (localCtx.value.path || '/').split('/').pop() || 'download',
      )
      // ⚠️ set() 内部先回收上一份：连点两次发送时第一份不会泄漏
      sendResult.value = { ...base, body: '', blobUrl: blobSlot.set(read.blob), downloadName: name }
      pushHistory({
        t: Date.now(), method, path: localCtx.value.path || '/',
        query: { ...(localCtx.value.query || {}) },
        headers: { ...(localCtx.value.headers || {}) },
        body: localCtx.value.body || '',
        status: resp.status, durationMs: elapsed,
        // 历史里只存一行摘要，不存 base64（11MB 会撑爆 localStorage）
        respBody: `[${read.channel === 'image' ? t('try.respImageTag') : t('try.respAttachmentTag')} ${ct} · ${read.blob.size}B]`,
      })
      return
    }
    const text = read.text
    sendResult.value = { ...base, body: prettyBody(text, fmt) }
    // 每次新发送都展开响应体（与日志/预览默认展开一致）
    bodyOpen.value = true
    pushHistory({
      t: Date.now(),
      method,
      path: localCtx.value.path || '/',
      query: { ...(localCtx.value.query || {}) },
      headers: { ...(localCtx.value.headers || {}) },
      body: localCtx.value.body || '',
      status: resp.status,
      durationMs: elapsed,
      respBody: text.slice(0, 4000),
    })
  } catch (e: unknown) {
    blobSlot.clear()
    sendResult.value = {
      status: 0,
      durationMs: Math.round(performance.now() - start),
      url,
      contentType: '',
      headers: {},
      body: '',
      format: 'text',
      channel: 'text',
      // ⚠️ 不再 `String(e.message)` —— 那会把英文浏览器报错
      // （"Failed to fetch"）摆到界面上，而跨源 302 是 URL 型资源的主场景。
      error: tryFetchErrorText(e),
    }
  } finally {
    sending.value = false
    // 无论成功失败都通知：失败时前置步骤可能也跑了（部分写回），
    // 宿主重跑预览不亏；且失败信息已经在 sendResult 里展示，不需要再发一次。
    emit('sent')
  }
}

/** dry-run：只调 match-test 做匹配判定，不写日志、不渲染、不触发外呼 */
const dryRunning = ref(false)
/** 与后端 `mock_router._MAX_MATCH_EXAMPLES` 对齐（前端无法 import 后端常量）。
 *  改后端上限时这里必须同步，否则提示文案会撒谎。 */
const MATCH_CANDIDATE_LIMIT = 200

const dryResult = ref<{
  matches: boolean
  would_be_selected: boolean
  reason: string
  candidates: { example_id: number; example_name: string; is_default: boolean; score: number[] | null; selected: boolean }[]
  candidates_truncated: boolean
} | null>(null)

/* 任务 5：dry-run 逐条命中色 — 只读渲染，不改请求逻辑。
 * 后端 match-test 当前只回汇总结论（matches/would_be_selected/reason/candidates），
 * 无逐条明细字段，故行级命中由前端按后端同语义只读计算（条件快照来自 getExample，
 * 算子语义对齐 mock_router._check_condition；body 只做 JSON dot-path + $raw 近似，
 * 不含表单/XML 解析）；权威结论仍以后端汇总为准。条件快照拉取失败或本模板无任何
 * 匹配条件时整块隐藏（老接口兼容）。 */
type DryGroup = 'headers' | 'query' | 'body' | 'path'
interface DryRow {
  group: DryGroup
  key: string
  operator: string
  expected: string
  actual: string | null
  hit: boolean
}
const dryRows = ref<DryRow[]>([])
const dryCondLoaded = ref(false)
/** 本次 dry-run 请求体是否为合法 JSON：body 行仅此时给红/绿，否则中性灰（S1 收敛） */
const dryBodyParseOk = ref(false)

type CondShape = string | { operator?: string; value?: string | number | boolean; caseInsensitive?: boolean } | null | undefined
function parseDryCond(cond: CondShape): { operator: string; expected: string; ci: boolean } {
  if (typeof cond === 'string') return { operator: 'equalTo', expected: cond, ci: false }
  if (cond && typeof cond === 'object') {
    const v = cond.value
    return {
      operator: cond.operator || 'equalTo',
      expected: v === undefined || v === null ? '' : String(v),
      ci: cond.caseInsensitive === true,
    }
  }
  return { operator: 'equalTo', expected: '', ci: false }
}
function checkDryCond(actual: string | null, operator: string, expected: string, ci: boolean): boolean {
  if (operator === 'absent') return actual === null
  if (operator === 'exists') return actual !== null
  if (actual === null) return false
  let a = actual
  let e = expected
  if (ci) { a = a.toLowerCase(); e = e.toLowerCase() }
  if (operator === 'equalTo') return a === e
  if (operator === 'notEqual') return a !== e
  if (operator === 'contains') return a.includes(e)
  if (operator === 'notContains') return !a.includes(e)
  if (operator === 'matches') {
    try { return new RegExp(e).test(a) } catch { return false }
  }
  return a === e
}
/** body 取值：$raw 取原文；支持 $. / @. 前缀与 dot-path（含 key[idx]）；仅 JSON 解析。 */
function resolveDryBodyActual(body: string, fieldPath: string): string | null {
  if (fieldPath === '$raw') return body
  const path = fieldPath.replace(/^[@$]+\.?/, '')
  let cur: any
  try { cur = JSON.parse(body) } catch { return null }
  if (!path) return typeof cur === 'string' ? cur : JSON.stringify(cur)
  for (const seg of path.split('.')) {
    const m = /^(\w+)\[(\d+)\]$/.exec(seg)
    if (m) {
      const key = m[1]
      const idx = Number(m[2])
      if (cur === null || typeof cur !== 'object' || Array.isArray(cur) || !(key in cur)) return null
      cur = cur[key]
      if (!Array.isArray(cur) || idx >= cur.length) return null
      cur = cur[idx]
    } else {
      if (cur === null || typeof cur !== 'object' || Array.isArray(cur) || !(seg in cur)) return null
      cur = cur[seg]
    }
  }
  if (cur === null || cur === undefined) return null
  return typeof cur === 'string' ? cur : JSON.stringify(cur)
}
function strOrNull(v: unknown): string | null {
  if (v === undefined || v === null) return null
  return typeof v === 'string' ? v : String(v)
}
function buildDryRows(ex: ApiExample, ctx: RequestCtx): DryRow[] {
  const rows: DryRow[] = []
  const push = (group: DryGroup, key: string, cond: CondShape, actual: string | null) => {
    const { operator, expected, ci } = parseDryCond(cond)
    rows.push({ group, key, operator, expected, actual, hit: checkDryCond(actual, operator, expected, ci) })
  }
  if (ex.match_headers) {
    const hLower: Record<string, string> = {}
    for (const [k, v] of Object.entries(ctx.headers || {})) hLower[k.toLowerCase()] = v ?? ''
    for (const [k, cond] of Object.entries(ex.match_headers)) {
      push('headers', k, cond as CondShape, k.toLowerCase() in hLower ? hLower[k.toLowerCase()] : null)
    }
  }
  if (ex.match_query) {
    const q = ctx.query || {}
    for (const [k, cond] of Object.entries(ex.match_query)) push('query', k, cond as CondShape, strOrNull(q[k]))
  }
  if (ex.match_body) {
    const body = typeof ctx.body === 'string' ? ctx.body : (ctx.body ?? '')
    for (const [k, cond] of Object.entries(ex.match_body)) push('body', k, cond as CondShape, resolveDryBodyActual(String(body), k))
  }
  if (ex.match_path_params) {
    const p = ctx.path_params || {}
    for (const [k, cond] of Object.entries(ex.match_path_params)) push('path', k, cond as CondShape, strOrNull(p[k]))
  }
  return rows
}
const DRY_GROUP_KEY: Record<DryGroup, string> = {
  headers: 'try.groupHeaders', query: 'try.groupQuery', body: 'try.groupBody', path: 'try.groupPath',
}
function dryGroupLabel(group: DryGroup): string {
  return t(DRY_GROUP_KEY[group])
}
const DRY_OP_KEY: Record<string, string> = {
  equalTo: 'try.opEqual', notEqual: 'try.opNotEqual', contains: 'try.opContains', notContains: 'try.opNotContains',
  matches: 'try.opMatches', absent: 'try.opAbsent', exists: 'try.opExists',
}
function dryOpLabel(r: DryRow): string {
  const opKey = DRY_OP_KEY[r.operator]
  const label = opKey ? t(opKey) : r.operator
  return (r.operator === 'absent' || r.operator === 'exists') ? label : `${label} ${r.expected}`
}
/** 算子短标签（op 与 expected 分列展示用） */
function dryOpShort(operator: string): string {
  const key = DRY_OP_KEY[operator]
  return key ? t(key) : operator
}
/** 行 title：完整回显（实际值超长省略时悬浮可见） */
function dryRowTitle(r: DryRow): string {
  return t('try.dryRowTitle', {
    group: dryGroupLabel(r.group),
    key: r.key,
    op: dryOpLabel(r),
    actual: r.actual === null ? t('try.missing') : r.actual,
  })
}
/**
 * 精确度三元的 title 说明。三维度与后端 _example_match_score 同口径
 * （backend/app/services/mock_router.py）：条件总数（any 模式下为命中数）、
 * 强约束数（equalTo/matches）、值总长度——都越大越优先。
 * 不解释就是三个没来源的数字，用户既看不懂也没法据此改条件。
 */
function scoreTip(score: number[] | null): string {
  // null 与空数组都要判：空数组是 truthy，只判 !score 会拼出
  // "条件 undefined · 强 undefined · 值长度 undefined"（后端目前只发 null
  // 或非空数组，但契约不该靠"目前"兜底）。
  if (!score || !score.length) return t('try.dryNoHit')
  return t('try.dryScoreTip', { cond: score[0], strong: score[1], len: score[2] })
}
async function onDryRun() {
  if (!props.exampleId) return
  const eid = props.exampleId
  dryRunning.value = true
  dryResult.value = null
  dryRows.value = []
  dryCondLoaded.value = false
  dryBodyParseOk.value = false
  try {
    const { data } = await matchTestExample(eid, {
      method: localCtx.value.method || 'GET',
      headers: { ...(localCtx.value.headers || {}) },
      query: { ...(localCtx.value.query || {}) },
      body: localCtx.value.body || null,
      path: localCtx.value.path || '/',
    })
    dryResult.value = {
      matches: data.matches,
      would_be_selected: data.would_be_selected,
      reason: (data as any).reason || '',
      candidates: (data as any).candidates || [],
      candidates_truncated: data.candidates_truncated === true,
    }
    // 只读快照：另起 getExample 取条件做行级着色，不碰上面的判定请求
    try {
      const ex = (await getExample(eid)).data
      try {
        JSON.parse(String(typeof localCtx.value.body === 'string' ? localCtx.value.body : (localCtx.value.body ?? '')))
        dryBodyParseOk.value = true
      } catch {
        dryBodyParseOk.value = false
      }
      dryRows.value = buildDryRows(ex, localCtx.value)
      dryCondLoaded.value = dryRows.value.length > 0
    } catch {
      dryRows.value = []
      dryCondLoaded.value = false
    }
  } finally {
    dryRunning.value = false
  }
}

/** 前置/后置失败体解析一次，两个 computed 共用（原来标题那个又 parse 了一遍）。 */
const stepsFailedBody = computed<{ error?: unknown; message_key?: unknown } | null>(() => {
  const body = sendResult.value?.body
  if (!body) return null
  try {
    const parsed = JSON.parse(body)
    return parsed && typeof parsed === 'object' ? parsed : null
  } catch { return null } // 非 JSON 体不处理
})

/** 响应 JSON 的 error 为 pre/post_steps_failed 时横条提示并给日志入口 */
const stepsFailedKind = computed<'pre' | 'post' | null>(() => {
  const e = stepsFailedBody.value?.error
  if (e === 'pre_steps_failed') return 'pre'
  if (e === 'post_steps_failed') return 'post'
  return null
})
function jumpToLogs() {
  if (!props.projectId) return
  open.value = false
  router.push({ name: 'workbench-logs', params: { id: props.projectId } })
}
/** 失败横条标题提进 computed，模板只剩单绑定。
 *
 * 2026-10-30 i18n：优先用后端 `message_key`（mock.py 的 pre/post_steps_failed
 * 错误体已带），让它成为单一真相 —— 本组件原来硬编码 t('try.preFailed')，
 * 与后端 message、errors.mock.* 三份说法各不相同（后端那句多「到数据银行
 * 试运行对应操作」，这里多了错误码）。现在：有键且当前语言译了 → 用键；
 * 否则回落到本地文案（保住「含错误码」这个诊断信息）。
 */
const stepsFailedTitle = computed(() => {
  const k = stepsFailedBody.value?.message_key
  if (typeof k === 'string' && hasKeyInCurrentLocale(k)) return t(k)
  return stepsFailedKind.value === 'post' ? t('try.postFailed') : t('try.preFailed')
})

/** REQ-021 / 第 50 轮：跳到本次命中的**模板**（接口 + 响应模板）。
 *
 * 后端在响应头里给了 `X-Mock-Example-Id`（命中的响应模板），此前只用了
 * `X-Mock-Api-Id`，于是只跳到接口、还要用户自己再找那条模板。
 * 工作台的选中模板由 `?exampleId=` 承载（见 utils/workbenchMemory.ts）。
 */
const router = useRouter()
function jumpToHit() {
  const hit = sendResult.value
  if (!hit?.hitApiId || !props.projectId) return
  open.value = false
  router.push({
    name: 'workbench-api',
    params: { id: props.projectId, apiId: hit.hitApiId },
    query: hit.hitExampleId ? { exampleId: String(hit.hitExampleId) } : {},
  })
}

function statusColor(code: number): string {  if (code >= 200 && code < 300) return '#67c23a'
  if (code >= 300 && code < 400) return '#409eff'
  if (code >= 400 && code < 500) return '#e6a23c'
  if (code >= 500) return '#f56c6c'
  return '#909399'
}

/**
 * 卸载时回收 objectURL。**必须**有：一次页面里可能开几十次「试一试」，
 * 而单次资源可达 11MB，漏掉就是几十 MB 常驻（浏览器直到刷新才回收）。
 *
 * 这条路径的**回收纪律**（换入/清空/卸载三处都在回收）由 `createBlobSlot`
 * 承担并被单测覆盖；这里只负责「卸载时把槽位 dispose 掉」这一个接线动作。
 */
onBeforeUnmount(() => {
  blobSlot.dispose()
  /* ⚠️ resize 监听已由 useDrawerSize 自己在 onUnmounted 里摘掉，
     这里不要再 removeEventListener('resize', onWinResize) —— 那个函数
     随 drawerSize 重构一起删了（2026-10-28）。留着会 TS 编译不过。 */
})
</script>

<style scoped>
.ctx-hint {
  font-size: 12px;
  color: var(--mp-color-text-regular);
  background: #f5f7fa;
  border: 1px solid var(--mp-color-border-light);
  border-radius: 4px;
  padding: 8px 10px;
  margin-bottom: 10px;
  line-height: 1.5;
}
.action-bar {
  margin: 14px 0 8px;
  display: flex;
  justify-content: flex-end;
}
.match-alert { margin-top: 8px; }
/* REQ-017：外呼风险提示与 dry-run 结果 */
.try-risk, .dry-result { margin-bottom: 8px; }
.dry-truncated {
  margin-top: 4px;
  font-size: 12px;
  /* EP 默认 warning var(--mp-chip-template) 在浅底上只有 2.0:1；与 .try-risk 同一个解法 */
  color: #8a5a00;
}
/* EP 默认 warning 是 var(--mp-chip-template) 字配 #fdf6ec 底，对比度只有 2.04:1 —— 这条是「真实
   发送会写日志、可能外呼」的安全警告，不能让人费力读。局部覆盖成 #8a5a00（同底
   约 5.4:1，过 AA）。全站 EP warning 一起改属于主题级决策，不在本次范围。 */
.try-risk :deep(.el-alert__title),
.try-risk :deep(.el-alert__description) { color: #8a5a00; }
.try-risk :deep(.el-alert__icon) { color: #b45309; }
/* 粘贴导入弹窗 */
.imp-desc { font-size: 12px; color: var(--mp-color-text-secondary); margin-bottom: 8px; line-height: 1.5; }
.imp-bar { display: flex; align-items: center; gap: 8px; margin: 8px 0; }
.imp-preview { border: 1px solid var(--mp-color-border-light); border-radius: 4px; padding: 8px 10px; margin-bottom: 8px; }
.imp-row { display: flex; gap: 8px; font-size: 12px; padding: 2px 0; }
.imp-k { flex: 0 0 64px; color: var(--mp-color-text-secondary); }
.imp-v { flex: 1; color: var(--mp-color-text-primary); word-break: break-all; }
.imp-body { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; max-height: 120px; overflow: auto; white-space: pre-wrap; }
.imp-warn { margin-bottom: 6px; }
.imp-footer { display: flex; align-items: center; gap: 8px; }
.imp-foot-hint { flex: 1 1 auto; min-width: 0; font-size: 12px; color: var(--mp-color-text-secondary); text-align: left; line-height: 1.5; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.imp-foot-btns { flex-shrink: 0; display: flex; gap: 8px; align-items: center; }
.imp-foot-btns .el-button { white-space: nowrap; flex-shrink: 0; margin-left: 0; }
.nowrap-btn { white-space: nowrap; flex-shrink: 0; }
/* REQ-014：命中链 */
.dry-chain { margin-top: 6px; border-top: 1px dashed var(--mp-color-border-light); padding-top: 6px; }
.dry-chain-row { display: flex; justify-content: space-between; font-size: 12px; padding: 1px 0; color: var(--mp-color-text-secondary); }
.dry-chain-row.is-hit { color: var(--mp-chip-get); font-weight: 600; }
.dry-score { flex-shrink: 0; margin-left: 8px; }
/* 任务 5：dry-run 逐条命中色 */
.dry-rows { margin-top: 6px; border-top: 1px dashed var(--mp-color-border-light); padding-top: 6px; display: flex; flex-direction: column; gap: 4px; }
.dry-rows-title { font-size: 12px; font-weight: 600; color: var(--mp-color-text-regular); }
/* .dry-rows-note 已随元素一起删除（2026-10-12：那句"仅供参考"是纯免责、
   零信息量，用户反馈"废话一堆"）。样式不留，否则下一个人会以为还有地方在用。 */
.dry-row { display: flex; align-items: center; gap: 6px; font-size: 12px; }
.dry-row-key { color: var(--mp-color-text-regular); font-weight: 500; flex-shrink: 0; }
.dry-row-op { color: var(--mp-color-text-secondary); flex-shrink: 0; }
.dry-row-expected { color: var(--mp-color-text-regular); flex-shrink: 0; max-width: 40%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.dry-row-actual { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--mp-color-text-primary); background: #f5f7fa; border-radius: 3px; padding: 1px 6px; }
/* ⚠️ flex-wrap 必须是 wrap：下面 .try-risk 的 flex-basis 是 100%（要独占一行），
   nowrap 下它换不了行，只能被同排 4 个 flex-shrink:0 的按钮挤成一条缝 —— 实测
   1024–1440px（含常见笔记本 1366/1440）下警告内容盒只有 35–114px 宽、逐字竖排，
   安全警告在最该被读到的时刻读不到。按钮改为换行而不是横向滚动。 */
.action-bar { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; overflow-x: auto; }
.action-bar .el-button { white-space: nowrap; flex-shrink: 0; }
.action-bar .try-risk { flex: 1 1 100%; }
/* REQ-019：历史试跑 */
.try-history { margin-top: 10px; border-top: 1px dashed var(--mp-color-border-light); padding-top: 8px; }
.th-head {
  display: flex;
  justify-content: space-between;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  padding: 2px 0;
}
.th-toggle { font-size: 12px; color: var(--mp-color-primary); font-weight: 400; }
.th-list { margin-top: 6px; }
.th-row {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  padding: 4px 0;
  border-bottom: 1px solid #f2f6fc;
}
.th-method { font-weight: 700; color: var(--mp-color-text-regular); flex-shrink: 0; }
.th-path { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--mp-color-text-regular); }
.th-status { color: #fff; border-radius: 3px; padding: 0 5px; font-size: 11px; flex-shrink: 0; }
.th-meta { color: var(--mp-color-text-secondary); flex-shrink: 0; }
.th-ops { flex-shrink: 0; }
.send-result {
  margin-top: 12px;
  border: 1px solid var(--mp-color-bg-soft);
  border-radius: 4px;
  padding: 8px 10px;
  background: #fff;
}
.sr-head {
  display: flex;
  align-items: center;
  gap: 8px;
  /* 抽屉变窄时**整项换行**，而不是把「经 X 命中」这类中文压成两行：
     子项一律不收缩（flex: 0 0 auto），文字不折行（white-space: nowrap），
     放不下就整体换到下一行 —— 否则行高不随折行撑开，会叠字。 */
  flex-wrap: wrap;
  row-gap: 4px;
  margin-bottom: 6px;
}
.sr-head > * { flex: 0 0 auto; }
.sr-status {
  color: #fff;
  font-weight: 600;
  font-size: 12px;
  padding: 1px 8px;
  border-radius: 3px;
  min-width: 36px;
  text-align: center;
  flex: 0 0 auto;
  white-space: nowrap;
}
.sr-meta {
  font-size: 12px;
  color: var(--mp-color-text-secondary);
  white-space: nowrap;
}
.sr-url {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 11px;
  color: var(--mp-color-text-secondary);
  background: #f9f9f9;
  border: 1px solid var(--mp-color-bg-soft);
  border-radius: 3px;
  padding: 3px 6px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  margin-bottom: 6px;
}
/* 上游快照引用行：与 .sr-meta 同一字号/字色（响应元信息行），
   但它可能有多条引用，所以允许折行而不是省略号截断。 */
.sr-upstream {
  font-size: 12px;
  color: var(--mp-color-text-secondary);
  line-height: 1.6;
  margin: 0 0 6px;
  word-break: break-word;
}
.sr-headers summary {
  cursor: pointer;
  font-size: 12px;
  color: var(--mp-color-text-regular);
  margin-bottom: 4px;
}
.sr-headers-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12px;
  margin: 4px 0 8px;
}
.sr-headers-table td {
  border-top: 1px solid var(--mp-color-bg-soft);
  padding: 3px 4px;
  word-break: break-all;
}
.sr-h-key { color: var(--mp-color-text-regular); font-weight: 500; width: 35%; }
.sr-h-val {
  color: var(--mp-color-text-primary);
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}
.sr-body-group { margin-top: 6px; }
.sr-body-summary {
  cursor: pointer;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 4px 0;
  user-select: none;
}
.sr-body-summary::-webkit-details-marker { display: none; }
.sr-body-info { display: flex; align-items: center; gap: 6px; font-size: 12px; color: var(--mp-color-text-regular); }
.sr-body-size { color: var(--mp-color-text-secondary); }
.sr-body-toggle { font-size: 12px; color: var(--mp-color-primary); }
.sr-body {
  background: #1e1e1e;
  color: #d4d4d4;
  padding: 10px 12px;
  border-radius: 4px;
  font-size: 12.5px;
  white-space: pre-wrap;
  word-break: break-word;
  margin: 4px 0 0;
  max-height: 320px;
  overflow: auto;
}
/* 试运行响应体：与日志/预览同一树组件，深色底 */
/* 只留间距：底色/边框/圆角/内距/滚动都由 BodyPreviewBox 统一提供 */
.sr-body-wrap { margin: 4px 0 0; }
/* 任务 11（B5）：二进制与跳转两种通道的呈现 */
.sr-blob-img {
  max-width: 100%;
  max-height: 320px;
  object-fit: contain;
  border: 1px solid var(--mp-color-border-light, #eef0f3);
  border-radius: 4px;
  background: #fff;
  display: block;
  margin: 6px 0 0;
}
.sr-blob-tip {
  font-size: 12px;
  color: var(--mp-color-text-secondary);
  margin: 6px 0 0;
  line-height: 1.6;
  word-break: break-all;
}
.sr-blob-tip a {
  color: var(--el-color-primary, #409eff);
  margin-left: 4px;
}
</style>
