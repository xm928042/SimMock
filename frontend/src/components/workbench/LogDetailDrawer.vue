<!--
  日志详情抽屉。

  设计取舍：
  - request / response 分两栏。前面只是 ``<pre>{{ JSON.stringify(detail, null, 2) }}</pre>``，
    一坨字串看起来不友好；这里改成 KV 表 + body 美化。
  - headers / query 用 el-table 渲染，方便复制单个值。
  - body 自动识别 JSON：能 parse 就 indent=2 美化；其它情况按原文显示。
  - 想保留"看原始 JSON"的退路：右上角加"原始视图"开关，切换成单 pre。
-->
<template>
  <el-drawer v-model="open" title="日志详情" direction="rtl" size="55%" :close-on-click-modal="true">
    <template v-if="detail">
      <header class="ld-summary">
        <div class="ld-row">
          <span :class="['m-tag', `m-${detail.request_method.toLowerCase()}`]">
            {{ detail.request_method }}
          </span>
          <span class="ld-path">{{ detail.request_path }}</span>
          <el-tooltip
            :content="detail.api_id ? '用此请求到试一试复现' : '未命中任何接口，无法定位模板复现'"
            placement="top"
          >
            <span>
              <el-button
                size="small"
                type="primary"
                plain
                :disabled="!detail.api_id"
                @click="onReplay"
              >用此请求试一试</el-button>
            </span>
          </el-tooltip>
          <el-tooltip
            :content="detail.api_id ? '带上下文问 AI（请求+响应+报错）' : '未命中任何接口，无法定位模板提问'"
            placement="top"
          >
            <span>
              <el-button
                size="small"
                plain
                :disabled="!detail.api_id"
                @click="onAskAi"
              >问 AI</el-button>
            </span>
          </el-tooltip>
          <!--
            右侧标签组单独放进一个 flex item，避免和 ld-toggle 重叠。
            wrap 时整组一起换行，不会再被绝对定位的 switch 压住。
          -->
          <div class="ld-tags">
            <el-tag :type="statusTagType(detail.response_status)" size="small">
              {{ detail.response_status }}
            </el-tag>
            <el-tag size="small" type="info">{{ ruleLabel(detail.matched_rule) }}</el-tag>
            <el-tag v-if="detail.example_name" size="small" type="success">{{ detail.example_name }}</el-tag>
            <el-tooltip
              :content="`渲染 ${detail.latency_ms ?? '-'}ms + 人工延迟 ${detail.delay_ms ?? 0}ms`"
              placement="top"
            >
              <el-tag size="small">{{ detail.total_ms ?? detail.latency_ms }} ms</el-tag>
            </el-tooltip>
            <!-- 结构化 / 原文切换，从绝对定位改成同行 flex -->
            <el-switch
              v-model="rawMode"
              inline-prompt
              active-text="原文"
              inactive-text="结构化"
              class="ld-toggle"
            />
          </div>
        </div>
        <div class="ld-meta">
          <span>客户端：{{ detail.client_ip || '—' }}</span>
          <span :title="detail.created_at">时间：{{ formatTime(detail.created_at) }}</span>
        <span>接口 ID：{{ detail.api_id ?? '-' }}</span>
        <span v-if="detail.api_name">接口名称：{{ detail.api_name }}</span>
         <span>模板 ID：{{ detail.example_id ?? '-' }}</span>
          <span v-if="detail.example_name">模板名称：{{ detail.example_name }}</span>
        </div>
        <div v-if="fullUrl" class="ld-full-url">
          <span class="ld-full-url-label">请求地址：</span>
          <code class="ld-full-url-value">{{ fullUrl }}</code>
        </div>
      </header>

      <template v-if="rawMode">
        <pre class="raw-box">{{ JSON.stringify(detail, null, 2) }}</pre>
      </template>

      <template v-else>
        <section class="ld-section">
          <h4>请求</h4>
          <kv-table
            title="Headers"
            :data="detail.request_headers"
            empty="无请求头"
          />
          <kv-table
            title="Query"
            :data="detail.request_query"
            empty="无查询参数"
          />
          <collapsible-body
            title="Body"
            :text="formatBody(detail.request_body)"
          />
        </section>

        <el-divider />

        <section class="ld-section">
          <h4>响应</h4>
          <kv-table
            title="Headers"
            :data="detail.response_headers"
            empty="无响应头"
          />
          <collapsible-body
            title="Body"
            :text="formatBody(detail.response_body)"
          />
        </section>
      </template>
    </template>

    <el-empty v-else description="选择一条日志查看详情" />
  </el-drawer>
</template>

<script setup lang="ts">
import { computed, defineComponent, h, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'

import type { LogDetail } from '@/api/logs'
import { formatTime } from '@/utils/datetime'

const RULE_LABELS: Record<string, string> = {
  exact: '精确匹配',
  template: '模板匹配',
  contains: '包含匹配',
 regex: '正则匹配',
  not_matched: '未命中模板',
  not_found_api: '未命中接口',
 render_failed: '模板渲染失败',
}
function ruleLabel(rule: string | null | undefined): string {
  if (!rule) return '—'
  return RULE_LABELS[rule] || rule
}

const props = defineProps<{
  visible: boolean
  detail: LogDetail | null
  /** 所属项目 id（回放跳转用） */
  projectId?: number | null
}>()
const emit = defineEmits<{ (e: 'update:visible', v: boolean): void }>()

const open = computed({
  get: () => props.visible,
  set: (v) => emit('update:visible', v),
})

/**
 * REQ-025：用此请求试一试——把方法/路径/头/query/body 存入回放槽，
 * 跳到对应接口详情页，编辑器自动打开试一试复现。未命中请求无 api 挂载，
 * 按钮禁用并解释。
 */
const router = useRouter()
function subPathOf(full: string | null | undefined): string {
  const p = full || '/'
  const m = p.match(/^\/mock\/[^/]+(\/.*)?$/)
  return (m && m[1]) || '/'
}
function onReplay() {
  const d = props.detail
  if (!d?.api_id || !props.projectId) return
  try {
    sessionStorage.setItem(
      'simmock:replay',
      JSON.stringify({
        apiId: d.api_id,
        projectId: props.projectId,
        ctx: {
          method: d.request_method || 'GET',
          path: subPathOf(d.request_path),
          headers: d.request_headers || {},
          query: d.request_query || {},
          body: d.request_body || '',
        },
      }),
    )
  } catch {
    ElMessage.error('回放数据暂存失败')
    return
  }
  open.value = false
  router.push({
    name: 'workbench-api',
    params: { id: props.projectId, apiId: d.api_id },
  })
}

/** REQ-054：带上下文问 AI——诊断提问与请求/响应快照存槽，跳模板页后点 AI 助手即带入 */
function onAskAi() {
  const d = props.detail
  if (!d?.api_id || !props.projectId) return
  const clip = (s: unknown, n = 1500) => {
    const t = typeof s === 'string' ? s : JSON.stringify(s ?? '')
    return t.length > n ? t.slice(0, n) + '\n……（已截断）' : t
  }
  const question =
    `我的 Mock 请求返回了 ${d.response_status}，请帮我诊断原因并给出修复建议。` +
    (d.example_name ? `命中模板是「${d.example_name}」。` : '没有命中任何响应模板。')
  const context =
    `请求：${d.request_method || ''} ${d.request_path || ''}\n` +
    `请求头：${clip(d.request_headers)}\n` +
    `query：${clip(d.request_query)}\n` +
    `请求体：${clip(d.request_body)}\n` +
    `响应状态：${d.response_status}\n` +
    `响应体：${clip(d.response_body)}`
  try {
    sessionStorage.setItem('simmock:ai-ask', JSON.stringify({ question, context }))
  } catch {
    ElMessage.error('暂存失败')
    return
  }
  open.value = false
  router.push({
    name: 'workbench-api',
    params: { id: props.projectId, apiId: d.api_id },
  })
  ElMessage.success('已带入诊断上下文，打开 AI 助手即可提问')
}

/** 拼接用户实际发送的完整请求地址：origin + request_path + query */
const fullUrl = computed(() => {
  if (!props.detail?.request_path) return ''
  const origin = typeof window !== 'undefined' ? window.location.origin : ''
  let url = `${origin}${props.detail.request_path}`
  const query = props.detail.request_query
  if (query && Object.keys(query).length > 0) {
    const qs = new URLSearchParams(query as Record<string, string>).toString()
    if (qs) url += `?${qs}`
  }
  return url
})

// "原始视图"开关：保留 JSON 全文显示，方便复制完整 payload。
const rawMode = ref(false)

function statusTagType(s: number) {
  if (s >= 500) return 'danger'
  if (s >= 400) return 'warning'
  return 'success'
}

/**
 * 尝试把 body 当 JSON 美化；失败就按原文。
 *
 * 故意不基于 Content-Type 判断：用户的接口可能 text/plain 但 body 仍是 JSON，
 * 或者反过来（缺 Content-Type），用启发式更贴近真实场景。
 */
function formatBody(body: string | null | undefined): string {
  if (!body) return ''
  const trimmed = body.trim()
  if (!trimmed) return ''
  if (trimmed.startsWith('{') || trimmed.startsWith('[')) {
    try {
      return JSON.stringify(JSON.parse(trimmed), null, 2)
    } catch {
      /* 失败回落到原文 */
    }
  }
  return body
}

/**
 * KvTable：把 ``{ a: '1', b: '2' }`` 渲染成两列表格。
 *
 * 写成同文件局部组件避免再开一份独立 .vue。容忍 data 为 null/undefined/空对象
 * 三种"没有内容"的形态，统一用 empty 文案兜底，避免 el-table 报"没有数据"。
 */
const KvTable = defineComponent({
  name: 'KvTable',
  props: {
    title: { type: String, required: true },
    data: {
      type: Object as () => Record<string, any> | null | undefined,
      default: null,
    },
    empty: { type: String, default: '无' },
  },
  setup(p) {
    return () => {
      const entries = p.data
        ? Object.entries(p.data).map(([k, v]) => ({
            key: k,
            // 值用 String 强转，对象/数组先 stringify，避免 cell 渲染失败
            value:
              typeof v === 'object' && v !== null
                ? JSON.stringify(v)
                : String(v),
          }))
        : []
      return h('div', { class: 'kv-table-block' }, [
        h('div', { class: 'kv-table-title' }, p.title),
        entries.length
          ? h(
              'table',
              { class: 'kv-table' },
              [
                h('tbody', entries.map((e) =>
                  h('tr', { key: e.key }, [
                    h('td', { class: 'kv-k' }, e.key),
                    h('td', { class: 'kv-v' }, e.value),
                  ]),
                )),
              ],
            )
          : h('div', { class: 'kv-empty' }, p.empty),
      ])
    }
  },
})

/**
 * CollapsibleBody：Body 折叠展示。
 * - 短内容 (<= COLLAPSE_THRESHOLD 行) 全量铺开
 * - 长内容默认折叠成 220px 高，底部 24px 渐变遮罩 + 「展开全部 (剩余 N 行)」按钮
 * - 展开后按钮变成「折叠」
 * 写成同文件 defineComponent，避免再开一份独立 .vue
 */
const COLLAPSE_THRESHOLD = 18
const CollapsibleBody = defineComponent({
  name: 'CollapsibleBody',
  props: {
    title: { type: String, required: true },
    text: { type: String, default: '' },
  },
  setup(p) {
    const expanded = ref(false)
    return () => {
      const body = p.text || ''
      const lineCount = body ? body.split('\n').length : 0
      const needCollapse = lineCount > COLLAPSE_THRESHOLD
      const showFade = needCollapse && !expanded.value
      const remain = Math.max(lineCount - COLLAPSE_THRESHOLD, 0)

      return h('div', { class: 'ld-body' }, [
        h('div', { class: 'ld-body-head' }, [
          h('span', { class: 'ld-body-title' }, p.title),
          needCollapse
            ? h(
                'button',
                {
                  type: 'button',
                  class: 'ld-body-toggle',
                  onClick: () => (expanded.value = !expanded.value),
                },
                expanded.value ? '折叠' : `展开全部 (剩余 ${remain} 行)`,
              )
            : null,
        ]),
        h(
          'div',
          {
            class: ['body-wrap', { collapsed: showFade }],
          },
          [
            h(
              'pre',
              { class: 'body-box' },
              body || '—',
            ),
            showFade ? h('div', { class: 'body-fade' }) : null,
          ],
        ),
      ])
    }
  },
})
</script>

<style scoped>
.ld-summary {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding-bottom: 10px;
  border-bottom: 1px solid #ebeef5;
  margin-bottom: 12px;
}

.ld-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.ld-path {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  word-break: break-all;
  flex: 1;
  min-width: 0;
}

.ld-meta {
  font-size: 12px;
  color: #909399;
  display: flex;
  gap: 16px;
  flex-wrap: wrap;
}

.ld-full-url {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-top: 6px;
  font-size: 12px;
  color: #606266;
  word-break: break-all;
}
.ld-full-url-label {
  flex: 0 0 auto;
  color: #909399;
}
.ld-full-url-value {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  background: #f5f7fa;
  padding: 2px 6px;
  border-radius: 3px;
  color: #303133;
  user-select: all;
}

/*
 * 之前 .ld-toggle 用 position: absolute 贴在右上角，
 * 当 status/exact/latency 标签换行时会和 switch 重叠。
 * 现改为同一 flex 行内的尾元素，留 8px 左间距区分标签组。
 */
.ld-tags {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.ld-toggle {
  margin-left: 8px;
  flex: 0 0 auto;
}

.ld-section { padding-bottom: 6px; }
.ld-section h4 {
  margin: 4px 0 8px;
  font-size: 13px;
  color: #303133;
}

.ld-body { margin-top: 8px; }
/* 二级小标题：Body（与 KV 表格的 Headers / Query 同级同式：12px 次级灰）。
 * 必须 :deep：标题节点由同文件 defineComponent（CollapsibleBody/BodyView 一类非 SFC）
 * 渲染，拿不到本 SFC 的 scope id，裸 .ld-body-title 永不命中（实测回退到 16px 深色字） */
:deep(.ld-body-title) {
  font-size: 12px;
  font-weight: 600;
  color: var(--mp-color-text-secondary);
  margin-bottom: 4px;
}

/* Body 正文 <pre>：.body-box 由同文件 defineComponent 渲染，必须 :deep，
 * 否则深字（默认继承 --mp-color-text-primary #0f172a）落深底 #1e1e1e 不可读；
 * .raw-box 在 SFC 模板内，保持 scoped 即可 */
:deep(.body-box), .raw-box {
  background: #1e1e1e;
  color: #d4d4d4;
  padding: 10px 12px;
  border-radius: 12px;
  font-size: 12.5px;
  white-space: pre-wrap;
  word-break: break-all;
  max-height: 480px;
  overflow: auto;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}

/* 折叠 Body：collapsed 状态下限高 220px 并叠加底部渐变蒙层 */
:deep(.ld-body-head) {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 4px;
}
:deep(.ld-body-toggle) {
  border: none;
  background: transparent;
  color: var(--mp-color-primary, #2563eb);
  font-size: 12px;
  cursor: pointer;
  padding: 0;
}
:deep(.ld-body-toggle:hover) { text-decoration: underline; }
:deep(.body-wrap) {
  position: relative;
  background: #1e1e1e;
  border: 1px solid #3e3e3e;
  border-radius: 12px;
  overflow: auto;
}
:deep(.body-wrap.collapsed .body-box) {
  max-height: 220px;
  overflow: hidden;
}
:deep(.body-wrap.collapsed) .body-fade {
  position: absolute;
  left: 0;
  right: 0;
  bottom: 0;
  height: 56px;
  pointer-events: none;
  background: linear-gradient(to bottom, rgba(30, 30, 30, 0) 0%, rgba(30, 30, 30, 0.95) 100%);
  border-bottom-left-radius: 12px;
  border-bottom-right-radius: 12px;
}

:deep(.kv-table-block) { margin-bottom: 10px; }
:deep(.kv-table-title) {
  font-size: 12px;
  color: #606266;
  margin-bottom: 4px;
}
:deep(.kv-table) {
  width: 100%;
  border-collapse: collapse;
  font-size: 12.5px;
  border: 1px solid #ebeef5;
}
:deep(.kv-table td) {
  border: 1px solid #ebeef5;
  padding: 4px 8px;
  vertical-align: top;
  word-break: break-all;
}
:deep(.kv-table .kv-k) {
  background: #fafafa;
  width: 30%;
  color: #606266;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}
:deep(.kv-table .kv-v) {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}
:deep(.kv-empty) {
  font-size: 12px;
  color: #909399;
  padding: 4px 0;
}

.m-tag {
  font-size: 10px;
  font-weight: 700;
  padding: 1px 6px;
  border-radius: 3px;
  color: #fff;
}
.m-get { background: #67c23a; }
.m-post { background: #409eff; }
.m-put { background: #e6a23c; }
.m-delete { background: #f56c6c; }
.m-patch { background: #909399; }
.m-head, .m-options { background: #606266; }
</style>
