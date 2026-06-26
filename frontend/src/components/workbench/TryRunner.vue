<!--
  「试一试」抽屉：用模拟请求上下文测一发请求，看本 example 会不会命中。

  设计取舍（2026-06）：
    - 原先这里既能跑「单表达式调试」又能「测命中」，两个动作语义差很多，
      把按钮挤在一起反而让用户分不清。
    - 现在职责拆开：单表达式的运行/调试移到「函数库」抽屉里（那里本来就是
      查可用函数 + 试运行的场景，承上启下）；本抽屉只负责"模拟请求看命中"。
    - 模拟请求上下文（method/path/headers/query/body）依旧是双向同步回
      父组件 ExampleEditor 的 requestCtx，所以编辑器的「实时预览」也会
      使用同一份模拟数据。
-->
<template>
  <el-drawer v-model="open" title="试一试 / 测试请求" direction="rtl" size="40%">
    <div class="ctx-hint">
      在此填入模拟请求字段（与「实时预览」共享），点击底部「测试请求」即可看到
      该请求是否会命中本 Stub、最终会路由到哪个 Stub。
    </div>

    <!-- 模拟请求上下文：本抽屉是唯一编辑入口；默认展开 -->
    <request-context-form
      v-model="localCtx"
      v-model:open="ctxOpen"
    />

    <div class="action-bar">
      <el-tooltip content="按当前模拟请求真打一次 Mock 端点，查看完整响应（状态/响应头/响应体）" placement="top">
        <el-button
          plain
          :loading="sending"
          :disabled="!mockBaseUrl"
          @click="onSend"
        >测试发送</el-button>
      </el-tooltip>
      <el-tooltip
        :content="exampleId ? '只测匹配条件是否会路由到本 Stub（不真打接口）' : '本 Stub 尚未保存，先保存再测试'"
        placement="top"
      >
        <el-button
          type="primary"
          plain
          :loading="matchTesting"
          :disabled="!exampleId"
          @click="onMatchTest"
        >测试请求</el-button>
      </el-tooltip>
    </div>

    <!-- 命中测试结果：抽屉里就近渲染一份；同时通过 @match-result 事件
         回写到父组件，路由匹配卡下方的 alert 也会同步更新 -->
    <el-alert
      v-if="matchResult"
      :type="matchResult.would_be_selected ? 'success' : 'warning'"
      show-icon
      :closable="true"
      class="match-alert"
      @close="matchResult = null"
    >
      <template #title>{{ matchResult.would_be_selected ? '会命中本 Stub' : '不会命中本 Stub' }}</template>
      <div>{{ matchResult.reason }}</div>
      <div v-if="matchResult.selected_example_name && !matchResult.would_be_selected">
        实际将路由到：{{ matchResult.selected_example_name }}
      </div>
    </el-alert>

    <!--
      模拟响应预览：测试发送后展示真实 mock 端点返回的状态码、耗时、
      响应头、响应体。让用户在抽屉里就能完整看到"这个请求实际拿到什么"。
    -->
    <section v-if="sendResult" class="send-result">
      <div class="sr-head">
        <span class="sr-status" :style="{ background: statusColor(sendResult.status) }">
          {{ sendResult.status || 'ERR' }}
        </span>
        <span class="sr-meta">{{ sendResult.durationMs }} ms</span>
        <span class="sr-meta" v-if="sendResult.contentType">{{ sendResult.contentType }}</span>
        <el-button link size="small" type="primary" @click="sendResult = null">清除</el-button>
      </div>
      <div class="sr-url" :title="sendResult.url">{{ sendResult.url }}</div>

      <el-alert v-if="sendResult.error" type="error" :title="sendResult.error" show-icon :closable="false" />

      <template v-else>
        <details class="sr-headers" open>
          <summary>响应头 ({{ Object.keys(sendResult.headers).length }})</summary>
          <table class="sr-headers-table">
            <tr v-for="(v, k) in sendResult.headers" :key="k">
              <td class="sr-h-key">{{ k }}</td>
              <td class="sr-h-val">{{ v }}</td>
            </tr>
          </table>
        </details>

        <details class="sr-body-group" :open="bodyOpen">
          <summary class="sr-body-summary" @click.prevent="bodyOpen = !bodyOpen">
            <span class="sr-body-info">
              <el-tag size="small" type="info">{{ sendResult.format.toUpperCase() }}</el-tag>
              <span class="sr-body-size">{{ sendResult.body.length }} 字符</span>
            </span>
            <span class="sr-body-toggle">{{ bodyOpen ? '收起' : '展开' }}</span>
          </summary>
          <pre class="sr-body" :class="'sr-body-' + sendResult.format">{{ sendResult.body || '(空)' }}</pre>
        </details>
      </template>
    </section>
  </el-drawer>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'

// 命中测试 API：和模板试一试是两件事，单表达式调试已经搬到 FunctionLibrary
import { matchTestExample, type MatchTestResult } from '@/api/examples'
import type { RequestCtx } from '@/api/template'
import { ElMessage } from 'element-plus'
import RequestContextForm from './RequestContextForm.vue'

const props = defineProps<{
  visible: boolean
  requestCtx?: RequestCtx
  /** 当前 example 的 id；为 null 表示用户还没保存过本 example，无法测命中 */
  exampleId?: number | null
  /** 父组件是否有未保存改动；测命中要基于已保存的匹配条件，否则误导 */
  isDirty?: boolean
  /** Mock 端点的基础 URL（origin + project.base_path），用来拼出"测试发送"按钮真正打的目标 */
  mockBaseUrl?: string
}>()
const emit = defineEmits<{
  (e: 'update:visible', v: boolean): void
  (e: 'update:requestCtx', v: RequestCtx): void
  /** 把命中测试结果抛回父组件，父组件会在路由匹配卡下方渲染 alert */
  (e: 'match-result', v: MatchTestResult): void
}>()

const open = computed({
  get: () => props.visible,
  set: (v) => emit('update:visible', v),
})

// 抽屉内维护一份 ctx 副本，避免直接改父组件的预览上下文；
// 抽屉每次打开时同步一次父组件最新值
const localCtx = ref<RequestCtx>(cloneCtx(props.requestCtx))
const ctxOpen = ref(true)

watch(
  () => props.visible,
  (v) => {
    if (v) localCtx.value = cloneCtx(props.requestCtx)
  },
)
// 任何变化都回写父组件，让「实时预览」也用同一份数据
watch(
  localCtx,
  (v) => {
    emit('update:requestCtx', v)
  },
  { deep: true },
)

// 切换 example 时清掉旧结论，避免误导
watch(
  () => props.exampleId,
  () => {
    matchResult.value = null
  },
)

function cloneCtx(src: RequestCtx | undefined): RequestCtx {
  if (!src) {
    return {
      method: 'GET', path: '/', headers: {}, query: {},
      path_params: {}, body: '', client_ip: '',
    }
  }
  return {
    method: src.method ?? 'GET',
    path: src.path ?? '/',
    headers: { ...(src.headers || {}) },
    query: { ...(src.query || {}) },
    path_params: { ...(src.path_params || {}) },
    body: src.body ?? '',
    client_ip: src.client_ip ?? '',
  }
}

const matchTesting = ref(false)
const matchResult = ref<MatchTestResult | null>(null)

async function onMatchTest() {
  if (!props.exampleId) return
  // 有未保存改动时拦截：否则测试用的是上次保存的匹配条件，结论会和
  // 用户当前编辑器里看到的不一致，反而误导
  if (props.isDirty) {
    ElMessage.warning('请先保存当前修改，否则测试基于的是上次保存的匹配条件')
    return
  }
  matchTesting.value = true
  try {
    const { data } = await matchTestExample(props.exampleId, {
      method: localCtx.value.method || 'GET',
      headers: localCtx.value.headers || {},
      query: localCtx.value.query || {},
    })
    matchResult.value = data
    emit('match-result', data)
  } finally {
    matchTesting.value = false
  }
}

/* ============================================================
 *  测试发送：用模拟请求真打一次 mock 端点，展示完整响应
 *  - 不走 axios client：避免被全局 token 拦截器加 Authorization
 *  - URL = mockBaseUrl + localCtx.path + ?query
 *  - body 仅在非 GET/HEAD 时带
 *  - 响应 body 按 Content-Type 简单格式化，方便阅读
 * ============================================================ */
interface SendResp {
  status: number
  durationMs: number
  url: string
  contentType: string
  headers: Record<string, string>
  body: string
  /** 渲染用：json/xml/html/text，由 contentType 推断 */
  format: 'json' | 'xml' | 'html' | 'text'
  error?: string
}

const bodyOpen = ref(true)
const sending = ref(false)
const sendResult = ref<SendResp | null>(null)

watch(
  () => props.exampleId,
  () => { sendResult.value = null },
)

function buildSendUrl(): string {
  const base = (props.mockBaseUrl || '').replace(/\/$/, '')
  const rawPath = localCtx.value.path || '/'
  const path = rawPath.startsWith('/') ? rawPath : '/' + rawPath
  const url = new URL(base + path, typeof window !== 'undefined' ? window.location.origin : 'http://localhost')
  // 把模拟 query 写到 URL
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

async function onSend() {
  // 不必要求 example 已保存——发送走的是真实 mock 路由，
  // 命中谁就显示谁的响应；用户能直接看到"现在改了模板但没保存"会拿到什么
  const url = buildSendUrl()
  const method = (localCtx.value.method || 'GET').toUpperCase()
  const headers = new Headers()
  for (const [k, v] of Object.entries(localCtx.value.headers || {})) {
    if (k) headers.set(k, v ?? '')
  }
  const init: RequestInit = { method, headers }
  if (!['GET', 'HEAD'].includes(method) && localCtx.value.body) {
    init.body = localCtx.value.body
  }
  sending.value = true
  const start = performance.now()
  try {
    const resp = await fetch(url, init)
    const text = await resp.text()
    const respHeaders: Record<string, string> = {}
    resp.headers.forEach((v, k) => { respHeaders[k] = v })
    const ct = respHeaders['content-type'] || ''
    const fmt = pickFormat(ct)
    sendResult.value = {
      status: resp.status,
      durationMs: Math.round(performance.now() - start),
      url,
      contentType: ct,
      headers: respHeaders,
      body: prettyBody(text, fmt),
      format: fmt,
    }
  } catch (e: any) {
    sendResult.value = {
      status: 0,
      durationMs: Math.round(performance.now() - start),
      url,
      contentType: '',
      headers: {},
      body: '',
      format: 'text',
      error: String(e?.message || e),
    }
  } finally {
    sending.value = false
  }
}

function statusColor(code: number): string {
  if (code >= 200 && code < 300) return '#67c23a'
  if (code >= 300 && code < 400) return '#409eff'
  if (code >= 400 && code < 500) return '#e6a23c'
  if (code >= 500) return '#f56c6c'
  return '#909399'
}
</script>

<style scoped>
.ctx-hint {
  font-size: 12px;
  color: #606266;
  background: #f5f7fa;
  border: 1px solid #ebeef5;
  border-radius: 4px;
  padding: 8px 10px;
  margin-bottom: 10px;
  line-height: 1.5;
}

/* 测试请求按钮独立成一行 action-bar：和列表 / 表单留出呼吸空间 */
.action-bar {
  margin: 14px 0 8px;
  display: flex;
  justify-content: flex-end;
}

.match-alert {
  margin-top: 8px;
}

/* 模拟响应预览 ================================ */
.send-result {
  margin-top: 14px;
  border: 1px solid #ebeef5;
  border-radius: 6px;
  padding: 10px 12px;
  background: #fafbfc;
}
.sr-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 6px;
}
.sr-status {
  color: #fff;
  font-weight: 600;
  font-size: 12px;
  padding: 1px 8px;
  border-radius: 3px;
  min-width: 36px;
  text-align: center;
}
.sr-meta {
  font-size: 12px;
  color: #909399;
}
.sr-url {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 11.5px;
  color: #606266;
  background: #fff;
  border: 1px solid #ebeef5;
  border-radius: 3px;
  padding: 4px 6px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  margin-bottom: 8px;
}
.sr-headers summary {
  cursor: pointer;
  font-size: 12px;
  color: #606266;
  margin-bottom: 4px;
}
.sr-headers-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12px;
  margin: 4px 0 8px;
}
.sr-headers-table td {
  border-top: 1px solid #f0f2f5;
  padding: 3px 4px;
  word-break: break-all;
}
.sr-h-key {
  color: #606266;
  font-weight: 500;
  width: 35%;
}
.sr-h-val {
  color: #303133;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}
.sr-body-group {
  margin-top: 6px;
}
.sr-body-summary {
  cursor: pointer;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 4px 0;
  user-select: none;
}
.sr-body-summary::-webkit-details-marker {
  display: none;
}
.sr-body-info {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: #606266;
}
.sr-body-size { color: #909399; }
.sr-body-toggle { font-size: 12px; color: #409eff; }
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
.sr-body-json { color: #b5cea8; }
.sr-body-xml { color: #d7ba7d; }
.sr-body-html { color: #ce9178; }
</style>
