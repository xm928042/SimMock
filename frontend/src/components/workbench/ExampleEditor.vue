<!--
  ApiExample 编辑器：响应头 / 状态码 / 模板 / 预览 / 校验 / 函数库。

  设计取舍：
  - 模板用 el-input textarea 而不是 Monaco；M4 先把链路打通，编辑器升级留 V2。
  - 预览实时（debounce 400ms）调用 POST /template/preview。
  - 格式化对 JSON 模板做 JSON.parse + JSON.stringify(2)；非 JSON 跳过。
  - 校验调用 /template/validate；问题列表显示在右下。
-->
<template>
  <div class="example-editor">
    <header class="ee-meta">
      <el-form :inline="true" :model="form" class="meta-form">
        <el-form-item label="名称">
          <el-input v-model="form.name" style="width: 200px" />
        </el-form-item>
        <el-form-item label="状态码">
          <el-input-number v-model="form.status_code" :min="100" :max="599" />
        </el-form-item>
        <el-form-item label="延迟(ms)">
          <el-input-number v-model="form.response_delay" :min="0" :max="60000" />
        </el-form-item>
        <el-form-item label="默认">
          <el-switch v-model="form.is_default" />
        </el-form-item>
      </el-form>

      <div class="meta-toolbar">
        <el-button-group>
          <el-tooltip content="格式化 JSON" placement="bottom">
            <el-button size="small" @click="onFormat">
              <el-icon><magic-stick /></el-icon>
            </el-button>
          </el-tooltip>
          <el-tooltip content="校验" placement="bottom">
            <el-button size="small" @click="onValidate">
              <el-icon><document-checked /></el-icon>
            </el-button>
          </el-tooltip>
          <el-tooltip content="函数库" placement="bottom">
            <el-button size="small" @click="functionVisible = true">
              <el-icon><collection /></el-icon>
            </el-button>
          </el-tooltip>
          <el-tooltip content="试一试" placement="bottom">
            <el-button size="small" @click="tryVisible = true">
              <el-icon><cpu /></el-icon>
            </el-button>
          </el-tooltip>
        </el-button-group>
        <snippet-menu @insert="onInsertSnippet" />
        <el-tooltip
          :content="isDirty ? '有未保存修改（⌘/Ctrl+S）' : '已保存'"
          placement="bottom"
        >
          <el-button
            type="primary"
            :loading="saving"
            size="small"
            :disabled="!isDirty"
            @click="onSave"
          >
            保存{{ isDirty ? ' *' : '' }}
          </el-button>
        </el-tooltip>
        <el-popconfirm title="确认删除该 example？" @confirm="onDelete">
          <template #reference>
            <el-button type="danger" plain size="small">删除</el-button>
          </template>
        </el-popconfirm>
      </div>
    </header>

    <div class="ee-body">
      <section class="ee-left">
        <div class="ee-section-title">响应模板</div>
        <!--
          M8: 模板编辑器升级到 monaco。
          v-model 走父组件 reactive form；schedulePreview 在 update:modelValue
          上触发，与原 textarea 行为保持一致。
          ref 保留给"函数库插入"用，把片段写到当前光标位置。
        -->
        <template-editor
          ref="editorRef"
          :model-value="form.response_body || ''"
          class="tpl-monaco"
          @update:model-value="onResponseBodyChange"
        />

        <!--
          M14：把「响应头」与「路由匹配条件」分成两个独立卡片，
          匹配条件放在更显眼的位置 + 配「测试命中」按钮，
          因为这是测试工程师最容易踩坑的地方
          （写完模板才发现请求一直命中 default 没走自己的 example）。
        -->
        <section class="ee-card">
          <div class="ee-card-title">
            响应头 (response_headers)
            <span class="ee-card-hint">附加在该 example 响应上的 HTTP 头</span>
          </div>
          <kv-editor
            label=""
            :model-value="(form.response_headers as any) || {}"
            @update:model-value="form.response_headers = $event"
          />
        </section>

        <section class="ee-card ee-card-match">
          <div class="ee-card-title">
            路由匹配条件
            <span class="ee-card-hint">
              请求需同时满足全部条件才会路由到本 example；
              留空则只有作为 default 时才会兜底命中。
            </span>
            <el-tooltip
              content="用上方「模拟请求」里的 headers/query 模拟一次请求，看本 example 是否命中"
              placement="top"
            >
              <el-button
                size="small"
                :loading="matchTesting"
                :disabled="!exampleId"
                @click="onMatchTest"
              >
                <el-icon><aim /></el-icon>
                测试命中
              </el-button>
            </el-tooltip>
          </div>

          <!-- Header 匹配条件 -->
          <div class="ee-match-group">
            <div class="ee-match-group-title">Header 条件</div>
            <div class="ee-match-items">
              <div v-for="(item, idx) in matchConditions.headers" :key="item._key" class="ee-match-item">
                <el-input v-model="item.key" placeholder="Header 名" size="small" style="width:140px" />
                <el-select v-model="item.operator" size="small" style="width:130px">
                  <el-option label="等于" value="equalTo" />
                  <el-option label="包含" value="contains" />
                  <el-option label="正则匹配" value="matches" />
                  <el-option label="不存在" value="absent" />
                  <el-option label="不等于" value="notEqual" />
                  <el-option label="不包含" value="doesNotContain" />
                </el-select>
                <el-input v-if="item.operator !== 'absent'" v-model="item.value" placeholder="值" size="small" style="width:200px" />
                <el-checkbox v-if="item.operator === 'equalTo'" v-model="item.caseInsensitive" size="small" label="忽略大小写" />
                <el-button size="small" link type="danger" @click="removeMatchCondition('headers', idx)">
                  <el-icon><delete /></el-icon>
                </el-button>
              </div>
            </div>
            <el-button size="small" class="ee-match-add" @click="addMatchCondition('headers')">
              <el-icon><plus /></el-icon>添加 Header 条件
            </el-button>
          </div>

          <!-- Query 匹配条件 -->
          <div class="ee-match-group">
            <div class="ee-match-group-title">Query 条件</div>
            <div class="ee-match-items">
              <div v-for="(item, idx) in matchConditions.query" :key="item._key" class="ee-match-item">
                <el-input v-model="item.key" placeholder="Query 参数名" size="small" style="width:140px" />
                <el-select v-model="item.operator" size="small" style="width:130px">
                  <el-option label="等于" value="equalTo" />
                  <el-option label="包含" value="contains" />
                  <el-option label="正则匹配" value="matches" />
                  <el-option label="不存在" value="absent" />
                </el-select>
                <el-input v-if="item.operator !== 'absent'" v-model="item.value" placeholder="值" size="small" style="width:200px" />
                <el-button size="small" link type="danger" @click="removeMatchCondition('query', idx)">
                  <el-icon><delete /></el-icon>
                </el-button>
              </div>
            </div>
            <el-button size="small" class="ee-match-add" @click="addMatchCondition('query')">
              <el-icon><plus /></el-icon>添加 Query 条件
            </el-button>
          </div>

          <el-alert
            v-if="matchResult"
            :type="matchResult.would_be_selected ? 'success' : 'warning'"
            :closable="true"
            show-icon
            class="ee-match-result"
            @close="matchResult = null"
          >
            <template #title>
              {{ matchResult.would_be_selected ? '✅ 会命中本 example' : '⚠️ 不会命中本 example' }}
            </template>
            <div>{{ matchResult.reason }}</div>
            <div
              v-if="matchResult.selected_example_name && !matchResult.would_be_selected"
              class="ee-match-actual"
            >
              实际将路由到：{{ matchResult.selected_example_name }}
            </div>
          </el-alert>
        </section>
      </section>

      <section class="ee-right">
        <div class="ee-section-title">
          实时预览
          <el-tag v-if="preview?.mode" size="small">模式：{{ preview.mode }}</el-tag>
        </div>

        <!--
          模拟请求上下文：用户在这里填的 method / path / headers / query 等
          会作为预览 / 试一试的 request.* 输入，方便调试 ${request.headers.x}
          这种依赖请求上下文的表达式。改动会自动触发 schedulePreview。
        -->
        <request-context-form
          v-model="requestCtx"
          v-model:open="ctxOpen"
          @update:model-value="schedulePreview"
        />

        <pre v-if="preview?.ok" class="preview-box">{{ formatPreview(preview.output) }}</pre>
        <div v-else-if="preview?.error" class="preview-error">
          <el-alert type="error" :closable="false" show-icon>
            <template #title>
              {{ preview.error.code }}：{{ preview.error.message }}
            </template>
            <p v-if="preview.error.path" class="err-path">
              位置：{{ preview.error.path }}
            </p>
          </el-alert>
        </div>
        <div v-else class="preview-empty">输入模板自动预览</div>

        <div v-if="issues.length" class="ee-issues">
          <div class="ee-section-title">校验结果</div>
          <ul>
            <li v-for="(i, idx) in issues" :key="idx" :class="i.level">
              <strong>[{{ i.code }}]</strong> {{ i.message }}
              <span v-if="i.path">@{{ i.path }}</span>
            </li>
          </ul>
        </div>
      </section>
    </div>

    <function-library
      v-model:visible="functionVisible"
      @insert="onInsertSnippet"
    />
    <try-runner v-model:visible="tryVisible" :request-ctx="requestCtx" />
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, toRaw, watch } from 'vue'
import {
  Aim,
  Collection,
  Cpu,
  DocumentChecked,
  MagicStick,
} from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'

import {
  matchTestExample,
  deleteExample,
  updateExample,
  type MatchTestResult,
  type ApiExample,
} from '@/api/examples'
import {
  previewTemplate,
  validateTemplate,
  type PreviewResult,
  type RequestCtx,
  type ValidateIssue,
} from '@/api/template'
import FunctionLibrary from './FunctionLibrary.vue'
import TryRunner from './TryRunner.vue'
import KvEditor from './KvEditor.vue'
import RequestContextForm from './RequestContextForm.vue'
import TemplateEditor from './TemplateEditor.vue'
import SnippetMenu from './SnippetMenu.vue'

const props = defineProps<{ modelValue: ApiExample }>()
const emit = defineEmits<{
  (e: 'saved', value: ApiExample): void
  (e: 'deleted', id: number): void
}>()

const form = reactive<ApiExample>({ ...props.modelValue })
const saving = ref(false)
const preview = ref<PreviewResult | null>(null)
const issues = ref<ValidateIssue[]>([])
const functionVisible = ref(false)
const tryVisible = ref(false)

// M14：命中测试相关状态
// 用本组件局部 ref 而不是塞到 form 里，因为它跟「未保存修改」无关，
// 不影响 isDirty 计算；matchResult 重新点测试按钮时整体替换。
const matchTesting = ref(false)
const matchResult = ref<MatchTestResult | null>(null)
const exampleId = computed(() => form.id)

// ===== 路由匹配条件（参考 wiremock-ui predicate 设计） =====
interface MatchCondition {
  _key: string
  key: string
  operator: string
  value: string
  caseInsensitive?: boolean
}

function createMatchCondition(): MatchCondition {
  return {
    _key: Math.random().toString(36).slice(2, 9),
    key: '',
    operator: 'equalTo',
    value: '',
    caseInsensitive: false,
  }
}

function initMatchConditions() {
  const hdrs = (form.match_headers as any) || {}
  const qrys = (form.match_query as any) || {}
  matchConditions.value = {
    headers: Object.entries(hdrs).map(([k, v]) => ({
      _key: Math.random().toString(36).slice(2, 9),
      key: k,
      operator: 'equalTo',
      value: typeof v === 'string' ? v : JSON.stringify(v),
      caseInsensitive: false,
    })),
    query: Object.entries(qrys).map(([k, v]) => ({
      _key: Math.random().toString(36).slice(2, 9),
      key: k,
      operator: 'equalTo',
      value: typeof v === 'string' ? v : JSON.stringify(v),
      caseInsensitive: false,
    })),
  }
}

const matchConditions = ref<{ headers: MatchCondition[]; query: MatchCondition[] }>({
  headers: [],
  query: [],
})

initMatchConditions()

function syncMatchConditionsToForm() {
  const hdrs: Record<string, string> = {}
  const qrys: Record<string, string> = {}
  for (const c of matchConditions.value.headers) {
    if (c.key) hdrs[c.key] = c.value || ''
  }
  for (const c of matchConditions.value.query) {
    if (c.key) qrys[c.key] = c.value || ''
  }
  form.match_headers = hdrs as any
  form.match_query = qrys as any
}

function addMatchCondition(type: 'headers' | 'query') {
  matchConditions.value[type].push(createMatchCondition())
  syncMatchConditionsToForm()
}

function removeMatchCondition(type: 'headers' | 'query', idx: number) {
  matchConditions.value[type].splice(idx, 1)
  syncMatchConditionsToForm()
}

// 编辑器实例引用：函数库插入片段时用 editorRef.value?.insert(text)
const editorRef = ref<{
  insert: (t: string) => void
  getValue: () => string
  setValue: (v: string) => void
  focus: () => void
  setMarkers: (m: any[]) => void
  clearMarkers: () => void
} | null>(null)

/**
 * "未保存修改"追踪：
 * - snapshot 是上一次"已保存"的快照 JSON 字符串
 * - isDirty 用当前 form 的 JSON 与 snapshot 对比；任何字段（包含 KV 嵌套）
 *   变了都算 dirty
 * - 用 JSON.stringify 而不是浅比较，主要因为 response_headers / match_*
 *   是嵌套对象，浅比较会漏检；副作用是大模板序列化稍慢，但 example 体量
 *   一般 <10KB，可以忽略。
 */
function snapshotOf(v: ApiExample): string {
  return JSON.stringify(v)
}
let savedSnapshot = snapshotOf(props.modelValue)
const isDirty = ref(false)
// 用 watch 监听 form 变化来更新 isDirty，比 computed 更可靠
watch(
  () => [form.response_body, form.response_headers, form.match_headers, form.match_query],
  () => {
    isDirty.value = snapshotOf(toRaw(form)) !== savedSnapshot
  },
  { deep: true, immediate: true },
)

// 模拟请求上下文：第一次进编辑器时默认 GET /demo + 空 headers/query/body
// 用 ref 而不是 reactive，方便整体替换；初始打开折叠态由 ctxOpen 控制
const requestCtx = ref<RequestCtx>({
  method: 'GET',
  path: '/demo',
  headers: {},
  query: {},
  path_params: {},
  body: '',
  client_ip: '',
})
const ctxOpen = ref(false)

let previewTimer: ReturnType<typeof setTimeout> | null = null

function schedulePreview() {
  if (previewTimer) clearTimeout(previewTimer)
  previewTimer = setTimeout(runPreview, 400)
}

/**
 * 响应模板编辑器内容变化时的统一回调。
 *
 * 历史 bug：原来这里写 ``v-model="form.response_body as any"``，
 * Vue 编译器会把它展开成 ``form.response_body as any = $event``，
 * 这是非法 JS，等价于回写被静默丢弃 —— 用户改了模板，``form.response_body``
 * 永远不变，``isDirty`` 一直为 false，保存按钮永远 disabled。
 *
 * 改回显式的 ``:model-value`` + ``@update:model-value``：在 handler 里
 * 既写回 form，又顺便调度预览，行为和原 v-model 一致但绑定可靠。
 */
function onResponseBodyChange(next: string) {
  form.response_body = next
  schedulePreview()
  // isDirty 由 computed 自动计算，无需手动触发
}

async function runPreview() {
  const tpl = form.response_body ?? ''
  if (!tpl) {
    preview.value = { ok: true, mode: 'text', output: '' }
    editorRef.value?.clearMarkers()
    return
  }
  try {
    // M10-B：preview 与 validate 并行跑，markers 合并显示
    //   - preview 反映"实际渲染时会不会失败"，含表达式求值错误
    //   - validate 反映"模板结构是否合法"，含 JSON 解析、$if/$switch 形状等
    // 两者侧重不同：纯静态错误（比如多写个逗号）validate 能命中；
    // 动态错误（比如 ${undefined_fn()}）只有 preview 才能看到。
    const [previewRes, validateRes] = await Promise.allSettled([
      previewTemplate({ template: tpl, mode: 'auto', request: requestCtx.value }),
      validateTemplate({ template: tpl, mode: 'auto' }),
    ])

    const previewData =
      previewRes.status === 'fulfilled'
        ? previewRes.value.data
        : { ok: false, mode: 'auto', error: { code: 'request_failed', message: '预览接口请求失败' } } as PreviewResult
    preview.value = previewData

    const validateIssues =
      validateRes.status === 'fulfilled' ? validateRes.value.data.issues : []
    // 把后台校验问题写到右下角问题列表（与点"校验"按钮一致）
    issues.value = validateIssues

    syncCombinedMarkers(previewData, validateIssues)
  } catch {
    preview.value = {
      ok: false,
      mode: 'auto',
      error: { code: 'request_failed', message: '预览接口请求失败' },
    }
  }
}

async function onValidate() {
  const { data } = await validateTemplate({
    template: form.response_body ?? '',
    mode: 'auto',
  })
  issues.value = data.issues
  syncCombinedMarkers(preview.value, data.issues)
  if (data.ok) ElMessage.success('校验通过')
  else ElMessage.warning(`发现 ${data.issues.length} 个问题`)
}

/**
 * 把 validate + preview 错误合并成 monaco markers。
 *
 * 合并策略：
 *   - validate 的每条 issue 单独一条 marker
 *   - 如果 preview 也失败：再加一条 preview 错误 marker（多半是表达式/
 *     渲染期错误，validate 抓不到）
 *   - 完全干净时清空，避免上一轮的红线残留
 */
function syncCombinedMarkers(
  previewData: PreviewResult | null,
  validateIssues: ValidateIssue[],
) {
  if (!editorRef.value) return
  // 统一一个本地形状，line/column 全部允许 undefined；TemplateEditor.setMarkers
  // 内部会再做默认值处理。
  type LocalMarker = {
    severity: 'warning' | 'error'
    message: string
    code?: string
    line?: number
    column?: number
    endLine?: number
    endColumn?: number
  }
  const markers: LocalMarker[] = validateIssues.map((i) => ({
    severity: i.level === 'warning' ? 'warning' : 'error',
    message: `[${i.code}] ${i.message}` + (i.path ? `  @ ${i.path}` : ''),
    line: i.line ?? undefined,
    column: i.column ?? undefined,
    endLine: i.end_line ?? undefined,
    endColumn: i.end_column ?? undefined,
    code: i.code,
  }))

  if (previewData && !previewData.ok && previewData.error) {
    const e = previewData.error
    const dup = markers.some(
      (m) => m.code === e.code && m.message.includes(e.message),
    )
    if (!dup) {
      markers.push({
        severity: 'error',
        message: `[${e.code}] ${e.message}` + (e.path ? `  @ ${e.path}` : ''),
        code: e.code,
      })
    }
  }

  if (markers.length === 0) {
    editorRef.value.clearMarkers()
  } else {
    editorRef.value.setMarkers(markers)
  }
}

function onFormat() {
  const tpl = form.response_body ?? ''
  const stripped = tpl.trim()
  if (!stripped.startsWith('{') && !stripped.startsWith('[')) {
    ElMessage.info('当前模板不是 JSON，已跳过格式化')
    return
  }
  try {
    const parsed = JSON.parse(stripped)
    form.response_body = JSON.stringify(parsed, null, 2)
    ElMessage.success('已格式化')
  } catch (e: any) {
    ElMessage.error(`JSON 解析失败：${e?.message || e}`)
  }
}

async function onSave() {
  saving.value = true
  try {
    const payload = toRaw(form)
    const { data } = await updateExample(payload.id, payload)
    ElMessage.success('已保存')
    // 用刚刚保存返回值作为新的 snapshot，避免乐观更新与服务器实际值漂移
    savedSnapshot = snapshotOf(data)
    Object.assign(form, data)
    emit('saved', data)
  } finally {
    saving.value = false
  }
}

async function onDelete() {
  await deleteExample(form.id)
  ElMessage.success('已删除')
  emit('deleted', form.id)
}

/**
 * M14：用上方「模拟请求上下文」里的 headers + query 做一次命中测试。
 *
 * 关键判断：
 * - 用 saved 后的 example id 调后端（exampleId）；如果当前有未保存修改，
 *   后端拿到的还是上次保存的 match_headers/match_query，结果可能与
 *   屏幕上正在编辑的不一致 —— 给用户一个温和提示，让他先保存
 * - 把 requestCtx 里复杂结构（path_params/body）有意忽略：本接口只看
 *   header/query 是否被满足，避免把 UI 上的杂项数据传过去引发误解
 */
async function onMatchTest() {
  if (!exampleId.value) return
  if (isDirty.value) {
    ElMessage.warning('请先保存当前修改，否则测试基于的是上次保存的匹配条件')
    return
  }
  matchTesting.value = true
  try {
    const { data } = await matchTestExample(exampleId.value, {
      headers: requestCtx.value.headers || {},
      query: requestCtx.value.query || {},
    })
    matchResult.value = data
  } finally {
    matchTesting.value = false
  }
}

function onInsertSnippet(snippet: string) {
  // 如果编辑器已经初始化，把片段插到光标处；否则降级到追加末尾。
  if (editorRef.value) {
    editorRef.value.insert(snippet)
  } else {
    form.response_body = (form.response_body || '') + snippet
  }
  schedulePreview()
}

function formatPreview(out: string | null | undefined): string {
  if (!out) return ''
  const trimmed = out.trim()
  if (trimmed.startsWith('{') || trimmed.startsWith('[')) {
    try {
      return JSON.stringify(JSON.parse(trimmed), null, 2)
    } catch {
      return out
    }
  }
  return out
}

// 第一次进编辑器立刻预览一次
schedulePreview()

// 父组件切换 example 时重置本组件状态
watch(
  () => props.modelValue,
  (next) => {
    Object.assign(form, next)
    savedSnapshot = snapshotOf(next)
    preview.value = null
    issues.value = []
    schedulePreview()
    // modelValue 变化时同步路由匹配条件
    initMatchConditions()
    console.log('[ExampleEditor] modelValue updated, isDirty=', isDirty.value)
  },
)

/**
 * 全局快捷键：⌘/Ctrl+S 触发保存。
 *
 * - 仅在编辑器挂载期间生效；卸载时移除监听，避免离开后还拦截浏览器原生
 *   "保存网页"
 * - 即使不 dirty 也会阻断浏览器默认行为：在 mock 平台里"保存网页"几乎
 *   没有意义，拦掉更好
 */
function onKeyDown(e: KeyboardEvent) {
  const isSave = (e.metaKey || e.ctrlKey) && (e.key === 's' || e.key === 'S')
  if (!isSave) return
  e.preventDefault()
  if (isDirty.value && !saving.value) onSave()
}

/**
 * 离开页面（关闭/刷新/导航）时若有未保存修改，触发浏览器原生确认弹窗。
 * 注意浏览器只看 returnValue 是否被设置，不会展示自定义文案。
 */
function onBeforeUnload(e: BeforeUnloadEvent) {
  if (isDirty.value) {
    e.preventDefault()
    e.returnValue = ''
  }
}

onMounted(() => {
  window.addEventListener('keydown', onKeyDown)
  window.addEventListener('beforeunload', onBeforeUnload)
})
onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKeyDown)
  window.removeEventListener('beforeunload', onBeforeUnload)
})

// 通过 defineExpose 把 isDirty 暴露给父组件，便于在切换 example 时确认
defineExpose({ isDirty })
</script>

<style scoped>
.example-editor {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-height: 0;
}

.ee-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 8px 12px;
  border-bottom: 1px solid #ebeef5;
  gap: 12px;
  flex-wrap: wrap;
}

.meta-form :deep(.el-form-item) { margin-bottom: 0; }
.meta-toolbar { display: flex; align-items: center; gap: 8px; }

.ee-body {
  flex: 1;
  display: flex;
  min-height: 0;
}

.ee-left, .ee-right {
  flex: 1;
  padding: 12px 14px;
  min-width: 0;
  display: flex;
  flex-direction: column;
  min-height: 0;
}

.ee-right { border-left: 1px solid #ebeef5; }

.ee-section-title {
  font-size: 13px;
  font-weight: 600;
  color: #606266;
  margin-bottom: 6px;
  display: inline-flex;
  gap: 6px;
  align-items: center;
}

.tpl-area :deep(textarea) {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12.5px;
}

.tpl-monaco {
  flex: 1;
  min-height: 360px;
  margin-bottom: 8px;
  display: flex;
}

.preview-box {
  flex: 1;
  margin: 0;
  background: #1e1e1e;
  color: #d4d4d4;
  padding: 10px 12px;
  border-radius: 4px;
  font-size: 12.5px;
  overflow: auto;
}

.preview-empty {
  flex: 1;
  color: #909399;
  font-size: 13px;
  border: 1px dashed #ebeef5;
  border-radius: 4px;
  display: flex;
  align-items: center;
  justify-content: center;
}

.preview-error { margin-bottom: 8px; }
.err-path { margin: 4px 0 0; font-size: 12px; color: #606266; }

.ee-extra {
  margin-top: 12px;
  border: 1px dashed #ebeef5;
  padding: 6px 10px;
  border-radius: 4px;
}

/*
 * M14：把响应头 / 匹配条件改成两张并列卡片
 * - 普通卡片用浅边框
 * - 匹配条件卡片用稍粗一点的左边框做颜色提示，
 *   提醒「这块影响 mock 路由是否选你」
 */
.ee-card {
  margin-top: 12px;
  border: 1px solid #ebeef5;
  border-radius: 4px;
  padding: 10px 12px;
  background: #fafbfc;
}
.ee-card-match {
  border-left: 3px solid #409eff;
}
.ee-card-title {
  display: flex;
  align-items: center;
  gap: 8px;
  font-weight: 600;
  font-size: 13px;
  color: #303133;
  margin-bottom: 6px;
}
.ee-card-hint {
  font-weight: normal;
  font-size: 12px;
  color: #909399;
  flex: 1;
}
.ee-match-result {
  margin-top: 10px;
}
.ee-match-actual {
  margin-top: 4px;
  font-size: 12px;
  color: #606266;
}

.ee-issues ul {
  list-style: none;
  margin: 0;
  padding: 0;
  font-size: 12.5px;
}
.ee-issues li.error { color: #f56c6c; }
.ee-issues li.warning { color: #e6a23c; }

/* ===== 路由匹配条件（predicate 模式） ===== */
.ee-match-group {
  margin-top: 12px;
  padding: 8px;
  background: #fafafa;
  border-radius: 6px;
}
.ee-match-group-title {
  font-size: 12px;
  font-weight: 600;
  color: #606266;
  margin-bottom: 6px;
}
.ee-match-item {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-bottom: 6px;
}
.ee-match-add {
  margin-top: 4px;
}
.ee-match-result {
  margin-top: 12px;
}

</style>
