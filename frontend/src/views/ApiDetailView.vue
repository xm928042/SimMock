<!--
  接口详情：
    - 上方 ApiBasicForm：方法 / 路径 / match_type / priority / 名称 / 备注
    - 下方 ExampleList：example 列表 + 编辑器（左模板、右预览）

  默认选中 is_default=true 的 example，没有则取第一个。
-->
<template>
  <div v-loading="loading" class="api-detail">
    <!-- 顶部 Basic Info Bar -->
    <header class="ad-header">
      <!-- 第一行：接口定义本体 —— 方法 / 路径 / 当前匹配方式 tag
           第二行：Mock URL 复制 / 匹配方式下拉 + 优先级 + 保存
           分两行是因为单行控件超过 8 个时窄视口必然挤压换行（截图里"优先级"
           三字甚至被迫竖排），按"是什么 vs 怎么用"切开就稳定多了。 -->
      <div class="ad-header-row ad-header-row-primary">
        <div class="ad-method-path">
          <el-select v-model="form.method" class="method-select" size="small" :disabled="!canEdit">
            <el-option v-for="m in METHODS" :key="m" :label="m" :value="m" />
          </el-select>
          <el-input v-model="form.path" class="path-input" size="small" placeholder="/api/path" :disabled="!canEdit" />
          <el-input
            v-model="form.name"
            class="name-input"
            size="small"
            placeholder="接口名称（必填）"
            maxlength="64"
            show-word-limit
            :disabled="!canEdit"
          />
          <!-- match_type tag 已下沉到左侧目录树的接口节点 chip，这里不再重复展示 -->
        </div>
      </div>
      <div class="ad-header-row ad-header-row-desc" v-if="canEdit || form.description">
        <el-input
          v-model="form.description"
          size="small"
          placeholder="接口描述（选填，如用途、负责人）"
          maxlength="200"
          :disabled="!canEdit"
        />
      </div>

      <div class="ad-header-row ad-header-row-secondary">
        <div class="ad-url-group">
          <!-- Mock URL：点击即复制。带 hover 提示 + 末尾微型复制图标，
               不再单独占一个"URL"按钮，节省横向空间 -->
          <el-tooltip content="点击复制 Mock URL" placement="top">
            <code class="mock-url-text" @click="onCopyMockUrl">
              <span class="mock-url-value">{{ mockUrl }}</span>
              <el-icon class="mock-url-copy-icon"><document-copy /></el-icon>
            </code>
          </el-tooltip>
          <el-tooltip content="复制 curl 命令" placement="top">
            <el-button size="small" @click="onCopyCurl">
              <el-icon><promotion /></el-icon>
              <span>cURL</span>
            </el-button>
          </el-tooltip>
        </div>
        <div class="ad-header-actions">
          <span class="ad-api-id" title="接口 ID">接口 #{{ apiId }}</span>
          <!-- 路径匹配方式：决定请求 URL 如何与本接口注册的 path 比对
               * exact：完全相等才命中（默认，最常用）
               * template：path 里写 /orders/{id} 占位，抽到 path_params 供模板使用
               * regex：path 当正则跑，命名组进 path_params
               -->
          <el-select
            v-model="form.match_type"
            size="small"
            style="width: 130px"
            popper-class="match-type-popper"
            :disabled="!canEdit"
            @change="onMatchTypeChange"
          >
            <el-option label="精确匹配" value="exact">
              <div class="mt-opt">
                <span class="mt-opt-label">精确匹配</span>
                <span class="mt-opt-hint">完全相等：/orders/123 仅命中 /orders/123</span>
              </div>
            </el-option>
            <el-option label="路径参数" value="template">
              <div class="mt-opt">
                <span class="mt-opt-label">路径参数</span>
                <span class="mt-opt-hint">用 {id} 占位：/orders/{id} 命中 /orders/123</span>
              </div>
            </el-option>
            <el-option label="包含匹配" value="contains">
              <div class="mt-opt">
                <span class="mt-opt-label">包含匹配</span>
                <span class="mt-opt-hint">子串包含即命中：path 设 /orders 可匹配 /api/orders/...</span>
              </div>
            </el-option>
            <el-option label="正则匹配" value="regex">
              <div class="mt-opt">
                <span class="mt-opt-label">正则匹配</span>
                <span class="mt-opt-hint">把 path 当正则，命名组进 path_params</span>
              </div>
            </el-option>
          </el-select>
          <help-icon
            tip="路径匹配方式说明；点击打开手册"
            anchor="match-conditions"
          />
          <el-tooltip placement="top" content="数字越大越优先">
            <span class="ad-prio-label">优先级</span>
          </el-tooltip>
          <el-tooltip
            v-if="typePeers.count > 0"
            :content="`同匹配方式（${form.match_type}）共 ${typePeers.count} 个，最高优先级 ${typePeers.max}（${typePeers.maxPath}），数字填超过它才能压过`"
            placement="top"
          >
            <span class="ad-prio-hint">同类{{ typePeers.count }}·顶{{ typePeers.max }}</span>
          </el-tooltip>
          <el-input-number v-model="form.priority" :min="0" :max="1000000" size="small" class="ad-prio-input" controls-position="right" :disabled="!canEdit" />
          <el-tooltip
            :content="`保存接口基本信息${stubDirty ? ` + 当前模板「${currentExample?.name || ''}」` : ''}（其他模板不受影响）`"
            placement="top"
          >
            <span>
              <el-button v-if="canEdit" type="primary" size="small" :disabled="(!basicDirty && !stubDirty) || saving" :loading="saving" @click="onSaveAll">保存接口+模板</el-button>
            </span>
          </el-tooltip>
        </div>
      </div>
    </header>

    <!-- 主体：左侧 Example 列表 + 右侧编辑器 -->
    <main class="ad-body">
      <!-- 左侧 Stub 列表 -->
      <aside class="stub-list">
        <el-alert
          v-if="examples.length > 0 && !hasDefault"
          type="error"
          :closable="false"
          show-icon
          class="sl-no-default"
        >
          <template #title>无默认兜底：条件之外的请求将返回 406</template>
          <template #default>
            <el-button link type="danger" size="small" @click="onCreateFallback">新建兜底响应</el-button>
          </template>
        </el-alert>
        <div class="sl-head">
          <span class="sl-title">响应模板 ({{ examples.length }})</span>
          <div class="sl-head-actions" v-if="canEdit">
            <el-tooltip content="新增响应模板" placement="bottom">
              <el-dropdown trigger="click" @command="onCreateExample">
                <el-button size="small" type="primary" plain>
                  <el-icon><plus /></el-icon>
                </el-button>
                <template #dropdown>
                  <el-dropdown-menu>
                    <el-dropdown-item command="blank">空 JSON</el-dropdown-item>
                    <el-dropdown-item command="page">列表分页</el-dropdown-item>
                    <el-dropdown-item command="error">错误体</el-dropdown-item>
                  </el-dropdown-menu>
                </template>
              </el-dropdown>
            </el-tooltip>
            <el-tooltip :content="multiSelectMode ? '退出多选' : '多选'" placement="bottom">
              <el-button
                size="small"
                :type="multiSelectMode ? 'primary' : 'default'"
                :plain="multiSelectMode"
                @click="toggleMultiSelect"
              >
                <el-icon><operation /></el-icon>
              </el-button>
            </el-tooltip>
            <el-tooltip v-if="multiSelectMode" :content="allStubChecked ? '取消全选' : '全选'" placement="bottom">
              <el-button
                size="small"
                :type="allStubChecked ? 'primary' : 'default'"
                :plain="allStubChecked"
                @click="toggleSelectAllStubs"
              >
                <el-icon><finished /></el-icon>
              </el-button>
            </el-tooltip>
            <el-tooltip
              v-if="multiSelectMode && checkedStubIds.length > 0"
              :content="`删除选中的 ${checkedStubIds.length} 个响应模板`"
              placement="bottom"
            >
              <el-button
                size="small"
                type="danger"
                @click="onBatchDeleteStubs"
              >
                <el-icon><delete /></el-icon>
              </el-button>
            </el-tooltip>
          </div>
        </div>
        <div class="sl-items" @contextmenu.prevent="onStubListContextMenu">
          <div
            v-for="(ex, idx) in examples"
            :key="ex.id"
            :class="['sl-item', { active: ex.id === currentExampleId, 'sl-item--drag-over': dragOverId === ex.id, 'sl-item--checked': checkedStubIds.includes(ex.id) }]"
            :draggable="canEdit && !multiSelectMode"
            @click="multiSelectMode ? toggleStubCheck(ex.id) : onSwitchExample(ex.id)"
            @contextmenu.prevent="canEdit && !multiSelectMode && onStubContextMenu($event, ex)"
            @dragstart="onDragStart($event, idx)"
            @dragover.prevent="onDragOver($event, idx)"
            @dragleave="onDragLeave"
            @drop.prevent="onDrop($event, idx)"
            @dragend="onDragEnd"
          >
            <el-checkbox
              v-if="multiSelectMode"
              :model-value="checkedStubIds.includes(ex.id)"
              @change="toggleStubCheck(ex.id)"
              @click.stop
              class="sl-item-checkbox"
            />
            <div class="sl-item-content">
              <div class="sl-item-header">
                <span class="sl-item-name">{{ ex.name }}</span>
                <span class="sl-item-status">{{ ex.status_code }}</span>
              </div>
              <div class="sl-item-meta">
                <el-tag v-if="ex.is_default" size="small" type="success" effect="plain">默认</el-tag>
                <span class="sl-item-body-preview">{{ ex.response_body?.slice(0, 40) || '' }}</span>
              </div>
              <div class="sl-item-footer">
                <span class="sl-item-id" title="响应模板 ID">#{{ idx + 1 }} · 模板 #{{ ex.id }}</span>
                <span class="sl-item-conds" :title="condSummary(ex)">{{
                  condSummary(ex)
                }}</span>
                <span
                  v-if="(exampleHits[ex.id] || 0) > 0"
                  class="sl-item-hits"
                  :title="`近 7 天命中 ${exampleHits[ex.id]} 次`"
                >{{ exampleHits[ex.id] }} 次</span>
              </div>
            </div>
          </div>
        </div>
      </aside>

      <!-- Stub 卡片右键菜单 -->
      <ul
        v-if="stubCtxMenu.visible"
        class="stub-ctx-menu"
        :style="{ left: stubCtxMenu.x + 'px', top: stubCtxMenu.y + 'px' }"
        @click.stop
      >
        <li @click="menuCreateStub">
          <el-icon><plus /></el-icon>新建模板
        </li>
        <li v-if="stubCtxMenu.stub && !stubCtxMenu.stub.is_default" @click="menuSetDefaultStub">
          <el-icon><star /></el-icon>设为默认
        </li>
        <li @click="menuCloneStub">
          <el-icon><copy-document /></el-icon>克隆
        </li>
        <li class="danger" @click="menuDeleteStub">
          <el-icon><delete /></el-icon>删除
        </li>
      </ul>

      <!-- Stub 列表空白区域右键菜单 -->
      <ul
        v-if="stubListCtxMenu.visible"
        class="stub-ctx-menu"
        :style="{ left: stubListCtxMenu.x + 'px', top: stubListCtxMenu.y + 'px' }"
        @click.stop
      >
        <li @click="menuCreateStubFromList">
          <el-icon><plus /></el-icon>新建模板
        </li>
      </ul>

      <!-- 右侧编辑器 -->
      <section class="ad-editor">
        <example-editor
          v-if="currentExample"
          :key="currentExample.id"
          ref="editorRef"
          :model-value="currentExample"
          :project-id="form.project_id"
          :mock-base-url="mockBaseUrl"
          :api-path="form.path || '/'"
          :api-method="form.method || 'GET'"
          :readonly="!canEdit"
          @saved="onExampleSaved"
        />
        <el-empty v-else description="请选择左侧响应模板进行编辑" />
      </section>
    </main>
  </div>
</template>

<script setup lang="ts">
const emit = defineEmits<{ (e: 'api-basic-saved'): void }>()
import HelpIcon from '@/components/common/HelpIcon.vue'
import { computed, inject, onMounted, reactive, ref, watch, type Ref } from 'vue'
import { useRoute, onBeforeRouteLeave, onBeforeRouteUpdate } from 'vue-router'
import { CopyDocument, Delete, DocumentCopy, Finished, Operation, Plus, Promotion, Star } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox, ElNotification } from 'element-plus'

import {
  getApi,
  getExampleHits,
  shadowPreview,
  updateApi,
  type ApiItem,
  type HttpMethod,
  type MatchType,
} from '@/api/apis'
import type { Project } from '@/api/projects'
import {
  cloneExample,
  createExample,
  deleteExample,
  batchDeleteExamples,
  listExamples,
  reorderExamples,
  updateExample,
  type ApiExample,
} from '@/api/examples'
import ExampleEditor from '@/components/workbench/ExampleEditor.vue'
import { buildMockUrl, buildMockBaseUrl } from '@/utils/mockUrl'

const METHODS: HttpMethod[] = [
  'GET',
  'POST',
  'PUT',
  'DELETE',
  'PATCH',
  'HEAD',
  'OPTIONS',
]


const route = useRoute()
const apiId = computed(() => Number(route.params.apiId))

// WorkbenchView 把 project 注入下来，用来拼 mock url
const workbenchProject = inject<Ref<Project | null>>('workbenchProject')
/** 内容可编辑（公开项目访客只读）；默认 true 防止非工作台挂载时误锁 */
const canEdit = inject<Ref<boolean>>('canEditProject', ref(true))

const loading = ref(false)
const saving = ref(false)
const form = reactive<Partial<ApiItem>>({
  method: 'GET',
  path: '/',
  match_type: 'exact' as MatchType,
  priority: 0,
  name: '',
  description: '',
})

// 记录上一次保存的 API 基本信息快照，判断顶部表单是否有未保存修改
let savedBasicSnapshot = JSON.stringify(form)
const basicDirty = computed(() => JSON.stringify(form) !== savedBasicSnapshot)

// 拿到 ExampleEditor 的 expose（isDirty / onSave），用于切换 example 前确认 + 统一保存
const editorRef = ref<InstanceType<typeof ExampleEditor> | null>(null)

// Stub 编辑器的未保存状态：通过 editorRef 读取
const stubDirty = computed(() => {
  const d = editorRef.value?.isDirty
  return typeof d === 'boolean' ? d : (d as any)?.value ?? false
})

const examples = ref<ApiExample[]>([])
/** 是否有默认兜底：没有时顶通栏红警（REQ-012） */
const hasDefault = computed(() => examples.value.some((e) => e.is_default))
/** REQ-005：近 7 天命中数 + 条件摘要 */
const exampleHits = ref<Record<number, number>>({})
function condCounts(ex: ApiExample): [number, number, number, number] {
  const n = (o: any) => (o ? Object.keys(o).length : 0)
  return [n(ex.match_headers), n(ex.match_query), n(ex.match_body), n((ex as any).match_path_params)]
}
function condSummary(ex: ApiExample): string {
  const [h, q, b, p] = condCounts(ex)
  const total = h + q + b + p
  if (!total) return ex.is_default ? '兜底' : '无条件'
  const mode = (ex as any).match_mode === 'any' ? '任一' : '全满足'
  return `H${h} Q${q} B${b} P${p}·${mode}`
}
async function loadExampleHits() {
  try {
    const { data } = await getExampleHits(apiId.value)
    exampleHits.value = data || {}
  } catch { /* 看板失败不挡主列表 */ }
}

/** 从红条一键新建兜底响应 */
async function onCreateFallback() {
  if (!canEdit.value) return
  const { data } = await createExample(apiId.value, {
    name: '默认响应',
    status_code: 200,
    is_default: true,
    response_body: '{\n  "ok": true\n}',
    response_headers: { 'Content-Type': 'application/json' },
  })
  examples.value.push(data)
  currentExampleId.value = data.id
  ElMessage.success('已新建默认兜底响应')
}
const currentExampleId = ref<number | null>(null)
// 单独跟踪当前正在切换默认的 example id，让按钮显示 loading 同时屏蔽重复点击
const settingDefaultId = ref<number | null>(null)
// 同理，跟踪当前正在克隆的 example id，避免双击重复发起
const cloningExampleId = ref<number | null>(null)
const currentExample = computed(() =>
  examples.value.find((e) => e.id === currentExampleId.value) || null,
)

// ----------- 多选模式 -----------
const multiSelectMode = ref(false)
const checkedStubIds = ref<number[]>([])
const allStubChecked = computed(() =>
  examples.value.length > 0 && checkedStubIds.value.length === examples.value.length,
)

function toggleMultiSelect() {
  multiSelectMode.value = !multiSelectMode.value
  if (!multiSelectMode.value) {
    checkedStubIds.value = []
  }
}

function toggleSelectAllStubs() {
  if (allStubChecked.value) {
    checkedStubIds.value = []
  } else {
    checkedStubIds.value = examples.value.map((e) => e.id)
  }
}

function toggleStubCheck(id: number) {
  const idx = checkedStubIds.value.indexOf(id)
  if (idx >= 0) {
    checkedStubIds.value.splice(idx, 1)
  } else {
    checkedStubIds.value.push(id)
  }
}

async function onBatchDeleteStubs() {
  if (!canEdit.value) return
  if (checkedStubIds.value.length === 0) return
  try {
    const killsDefault =
      checkedStubIds.value.length > 0 &&
      examples.value.filter((e) => e.is_default).every((e) => checkedStubIds.value.includes(e.id))
    await ElMessageBox.confirm(
      `确认删除选中的 ${checkedStubIds.value.length} 个响应模板？` +
        (killsDefault ? '注意：这将删光默认兜底，条件之外的请求会返回 406。' : ''),
      '批量删除',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
    await batchDeleteExamples(apiId.value, checkedStubIds.value)
    ElMessage.success(`已删除 ${checkedStubIds.value.length} 个响应模板`)
    // 从本地列表移除已删除的
    const deletedIds = new Set(checkedStubIds.value)
    examples.value = examples.value.filter((e) => !deletedIds.has(e.id))
    // 如果当前选中的被删除了，切到第一个
    if (currentExampleId.value && deletedIds.has(currentExampleId.value)) {
      currentExampleId.value = examples.value[0]?.id ?? null
    }
    checkedStubIds.value = []
    multiSelectMode.value = false
  } catch {
    // 用户取消
  }
}

/**
 * 拼出可访问的 mock URL：
 * - base_path 是项目设置里的前缀（例如 /demo），缺省取 project.code
 * - 接口 path 已经以 / 开头，所以直接拼
 * - 不强制 origin，使用 location.origin 让本地 / 测试 / 生产环境通用
 * - 路径里的 {param} 不替换，让测试工程师自己改成具体值
 */
const mockUrl = computed(() => buildMockUrl(workbenchProject?.value, form.path))
/** REQ-003：复制用 URL——{param} 占位替换为示例值 1，直接 curl 可调通 */
const mockUrlForCopy = computed(() => mockUrl.value.replace(/\{[^/]+\}/g, '1'))
const mockUrlHasParams = computed(() => /\{[^/]+\}/.test(mockUrl.value))

/**
 * 试一试用的 mock 基础 URL：origin + base_path（不带 api path）。
 * 试一试里的"模拟请求 path"由用户自由填（比如把模板 /orders/{id} 改成
 * /orders/123 看真实命中），所以这里只给前缀。
 */
const mockBaseUrl = computed(() => buildMockBaseUrl(workbenchProject?.value))

/**
 * 兼容性写入剪贴板。
 * 优先 navigator.clipboard.writeText；在 http://localhost 或没权限的旧浏览器
 * 上，回退到老式 execCommand('copy')，避免直接报错。
 */
async function copyToClipboard(text: string) {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
      return
    }
  } catch {
    /* fall through */
  }
  const ta = document.createElement('textarea')
  ta.value = text
  ta.style.position = 'fixed'
  ta.style.opacity = '0'
  document.body.appendChild(ta)
  ta.select()
  document.execCommand('copy')
  document.body.removeChild(ta)
}

async function onCopyMockUrl() {
  await copyToClipboard(mockUrlForCopy.value)
  ElMessage.success(
    mockUrlHasParams.value
      ? 'Mock URL 已复制（{param} 已替换为 1，可在试一试中修改）'
      : 'Mock URL 已复制到剪贴板',
  )
}

/** 当前模板 equalTo 条件 → curl 的 query/header（REQ-003 开箱可命中） */
function condEqualPairs(obj: any): [string, string][] {
  const out: [string, string][] = []
  if (obj && typeof obj === 'object') {
    for (const [k, v] of Object.entries(obj)) {
      const vv: any = v
      if (vv && typeof vv === 'object' && (vv.operator || 'equalTo') === 'equalTo') {
        out.push([k, String(vv.value ?? '')])
      } else if (typeof vv === 'string') {
        out.push([k, vv])
      }
    }
  }
  return out
}

async function onCopyCurl() {
  const method = (form.method || 'GET').toUpperCase()
  const hasBody = ['POST', 'PUT', 'PATCH', 'DELETE'].includes(method)
  let url = mockUrlForCopy.value
  const ex = currentExample.value
  const qrys = condEqualPairs((ex as any)?.match_query)
  if (qrys.length) {
    const sep = url.includes('?') ? '&' : '?'
    url += sep + qrys.map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(v)}`).join('&')
  }
  const parts = ['curl -i', `-X ${method}`, `'${url}'`]
  for (const [k, v] of condEqualPairs((ex as any)?.match_headers)) {
    parts.push(`-H '${k}: ${v}'`)
  }
  if (hasBody) parts.push(`-H 'Content-Type: application/json' -d '{}'`)
  await copyToClipboard(parts.join(' '))
  ElMessage.success(
    qrys.length ? 'curl 命令已复制（含当前模板的查询参数）' : 'curl 命令已复制',
  )
}

watch(apiId, load, { immediate: true })

async function load() {
  if (!apiId.value) return
  loading.value = true
  try {
    const [{ data: api }, { data: ex }] = await Promise.all([
      getApi(apiId.value),
      listExamples(apiId.value),
    ])
    Object.assign(form, {
      method: api.method,
      path: api.path,
      match_type: api.match_type,
      priority: api.priority,
      name: api.name || '',
      description: api.description || '',
      project_id: api.project_id,
    })
    prevMatchType.value = api.match_type || 'exact'
    loadTypePeers()
    examples.value = ex
    loadExampleHits()
    // 优先选默认 example
    const def = ex.find((e) => e.is_default) || ex[0]
    currentExampleId.value = def?.id ?? null
  } finally {
    loading.value = false
  }
}

/**
 * 切换 example 前的拦截：
 * 当前编辑器有未保存修改时，先弹个确认；用户选"放弃"才真的切。
 * 不能放在 watch 里做拦截——因为 currentExampleId 是 v-model 模式的本地状态，
 * 在 setter 阶段拦截需要 setter 函数，复杂；这里把 li 的 click handler
 * 改成显式调用，简单直接。
 */
async function onSwitchExample(id: number) {
  if (id === currentExampleId.value) return
  if (await confirmDiscardIfDirty() === false) return
  currentExampleId.value = id
}

/**
 * 公用未保存确认：当前编辑器有未改保存时弹确认弹窗。
 * 返回 true 表示"可以继续/丢弃"，false 表示"用户取消、保持原状"。
 * 抽公共方法是为了让 切 Stub / 切 API / 离开本路由 三处复用同一文案
 * 和按钮顺序，体验一致。
 */
async function confirmDiscardIfDirty(): Promise<boolean> {
  const dirty = editorRef.value?.isDirty as any
  const isDirtyVal = typeof dirty === 'boolean' ? dirty : dirty?.value
  if (!isDirtyVal) return true
  try {
    await ElMessageBox.confirm(
      '当前响应模板有未保存的修改（包含名称、状态码、响应模板、匹配条件等），离开后将丢失。是否继续？',
      '未保存的修改',
      {
        type: 'warning',
        confirmButtonText: '放弃修改并离开',
        cancelButtonText: '继续编辑',
      },
    )
    return true
  } catch {
    return false
  }
}

/**
 * 路由更新拦截：在 /projects/X/workbench/apis/1 ↔ /apis/2 之间切换属于
 * 路由 update（同一个组件实例复用）。在 props.apiId 真正变化之前问一下，
 * 用户选「继续编辑」则中断本次导航。
 */
onBeforeRouteUpdate(async (to, from, next) => {
  if (to.params.apiId === from.params.apiId) {
    next()
    return
  }
  const ok = await confirmDiscardIfDirty()
  next(ok)
})

/**
 * 路由离开拦截：跳到日志、回到项目列表、退出登录等情况触发。
 * 关闭/刷新页面由 ExampleEditor 内部的 beforeunload 监听负责，
 * 那是浏览器原生弹窗，不能定制文案但能拦住整页关闭。
 */
onBeforeRouteLeave(async (_to, _from, next) => {
  const ok = await confirmDiscardIfDirty()
  next(ok)
})

/** REQ-015：同匹配方式的接口数与最高优先级（填优先级时可见压过谁） */
const typePeers = ref<{ count: number; max: number; maxPath: string }>({ count: 0, max: 0, maxPath: '' })
async function loadTypePeers() {
  try {
    const { data: list } = await shadowPreview(form.project_id || 0, form.method || 'GET', apiId.value)
    const same = list.filter((a) => a.match_type === form.match_type)
    if (!same.length) {
      typePeers.value = { count: 0, max: 0, maxPath: '' }
      return
    }
    const top = same.reduce((m, a) => ((a.priority || 0) > (m.priority || 0) ? a : m), same[0])
    typePeers.value = { count: same.length, max: top.priority || 0, maxPath: top.path }
  } catch { /* 看板失败不挡主流程 */ }
}

/** REQ-010：切离 template/regex 时，Path 条件提不出参数成死条件。
 * 有残留则二次确认，确认后立即清除落库（结构性变更不等保存按钮）。 */
const prevMatchType = ref<string>('exact')
async function onMatchTypeChange(v: string) {
  if (!canEdit.value) { prevMatchType.value = v; return }
  // REQ-009：切到 contains/regex 先看覆盖面（同 method 接口都可能被吞流量）
  if (v === 'contains' || v === 'regex') {
    try {
      const { data: shadowed } = await shadowPreview(
        form.project_id || 0, form.method || 'GET', apiId.value,
      )
      if (shadowed.length > 0) {
        const list = shadowed.slice(0, 8)
          .map((a) => `${a.method} ${a.path}${a.name ? `（${a.name}）` : ''}`)
          .join('\n')
        const more = shadowed.length > 8 ? `\n……等共 ${shadowed.length} 个` : ''
        await ElMessageBox.confirm(
          `宽泛匹配会吞掉同方法接口的流量，请确认不受影响：\n${list}${more}`,
          '覆盖预警',
          { type: 'warning', confirmButtonText: '确认切换', cancelButtonText: '取消' },
        )
      }
    } catch {
      // 取消或网络失败一律回滚下拉框，安全优先
      form.match_type = prevMatchType.value as any
      return
    }
  }
  prevMatchType.value = v
  loadTypePeers()
  if (v === 'template' || v === 'regex') return
  const affected = examples.value.filter(
    (e) => e.match_path_params && Object.keys(e.match_path_params).length > 0,
  )
  if (affected.length === 0) return
  try {
    await ElMessageBox.confirm(
      `切换匹配方式后 ${affected.length} 个模板的 Path 条件将失效，是否一并清除？`,
      '清理死条件',
      { type: 'warning', confirmButtonText: '清除并继续', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  for (const ex of affected) {
    const { data: updated } = await updateExample(ex.id, { match_path_params: null })
    const idx = examples.value.findIndex((e) => e.id === ex.id)
    if (idx >= 0) examples.value[idx] = updated
  }
  ElMessage.success(`已清除 ${affected.length} 个模板的 Path 条件`)
}

async function onSaveAll() {
  if (!canEdit.value) return
  // REQ-001：名称必填，空名称禁存（否则目录树与日志无法辨识）
  if (!(form.name || '').trim()) {
    ElMessage.warning('请填写接口名称')
    return
  }
  saving.value = true
  try {
    let savedBasic = false
    // 保存 API 基本信息（如果有修改）
    if (basicDirty.value) {
      await updateApi(apiId.value, form)
      savedBasicSnapshot = JSON.stringify(form)
      savedBasic = true
      // 名称/路径变了要同步左侧目录树显示
      emit('api-basic-saved')
    }
    // 保存当前 Stub（如果有修改）—— onSave 内部会弹带模板名的提示，直接返回
    if (stubDirty.value && editorRef.value?.onSave) {
      await editorRef.value.onSave()
      if (savedBasic) ElMessage.success('接口基本信息已保存')
      return
    }
    // 仅保存了基本信息时才弹提示
    if (savedBasic) {
      ElMessage.success('接口基本信息已保存')
    }
  } catch (e: any) {
    // updateApi / updateExample 失败时 axios 拦截器已弹错误 toast，这里静默
  } finally {
    saving.value = false
  }
}

/** REQ-006：新建三选一（空 JSON / 列表分页 / 错误体） */
const STUB_TEMPLATES: Record<string, { status_code: number; body: string }> = {
  blank: { status_code: 200, body: '{\n  "ok": true\n}' },
  page: {
    status_code: 200,
    body: '{\n  "code": 0,\n  "message": "ok",\n  "data": {\n    "list": [],\n    "total": 0,\n    "page": 1,\n    "page_size": 20\n  }\n}',
  },
  error: {
    status_code: 400,
    body: '{\n  "code": 40001,\n  "message": "参数错误"\n}',
  },
}
async function onCreateExample(kind: string = 'blank') {
  if (!canEdit.value) return
  const tpl = STUB_TEMPLATES[kind] || STUB_TEMPLATES.blank
  const { data } = await createExample(apiId.value, {
    name: `响应 ${examples.value.length + 1}`,
    status_code: tpl.status_code,
    is_default: examples.value.length === 0,
    response_body: tpl.body,
    response_headers: { 'Content-Type': 'application/json' },
  })
  examples.value.push(data)
  currentExampleId.value = data.id
}

function onExampleSaved(updated: ApiExample) {
  const idx = examples.value.findIndex((e) => e.id === updated.id)
  if (idx >= 0) examples.value[idx] = updated
  // 切换默认时其它 example 的 is_default 也要刷新，简便起见整体重拉
  if (updated.is_default) load()
}

/**
 * 在列表项上点"设为默认"。
 *
 * 这里不复用 load()：因为整列表重拉会导致用户在编辑器里的草稿状态、
 * 折叠态、滚动位置全部丢失。所以只在本地数组里把所有 is_default 翻成
 * false，再把目标那条置为 true。后端的"同 API 唯一默认"约束已经
 * 在 PUT /examples 内部维护好，前端只是把视图同步过去。
 */
async function onSetDefault(ex: ApiExample) {
  if (ex.is_default) return
  settingDefaultId.value = ex.id
  try {
    const { data } = await updateExample(ex.id, { is_default: true })
    examples.value = examples.value.map((e) =>
      e.id === ex.id ? data : { ...e, is_default: false },
    )
    ElMessage.success(`已将「${ex.name}」设为默认响应`)
  } finally {
    settingDefaultId.value = null
  }
}

/**
 * 克隆一个 example。
 *
 * 后端会自动选不冲突的 name（追加「（副本）」/「（副本）-2」/...），
 * 并把 is_default 强制为 false。
 * 这里不重拉整个列表，原因和 onSetDefault 一样：保持编辑器草稿、
 * 折叠态等本地视图不被破坏，只在数组末尾 push 新条目并切到它，
 * 方便用户在它的基础上继续微调。
 */
async function onCloneExample(ex: ApiExample) {
  cloningExampleId.value = ex.id
  try {
    const { data } = await cloneExample(ex.id)
    examples.value.push(data)
    currentExampleId.value = data.id
    // REQ-013：克隆体继承全部条件但非默认，易"改名即以为生效"。
    // 有条件时明确提示并引导去试一试验证。
    const hasConds = [data.match_headers, data.match_query, data.match_body, data.match_path_params]
      .some((c) => c && Object.keys(c).length > 0)
    if (hasConds && !data.is_default) {
      try {
        await ElMessageBox.confirm(
          `「${data.name}」已复制源模板的全部匹配条件，改名不代表生效，建议先验证命中。`,
          '克隆成功',
          { type: 'info', confirmButtonText: '去试一试验证', cancelButtonText: '知道了' },
        )
        editorRef.value?.openTry?.()
      } catch { /* 用户选知道了 */ }
    } else {
      ElMessage.success(`已克隆为「${data.name}」`)
    }
  } finally {
    cloningExampleId.value = null
  }
}

function onExampleDeleted(id: number) {
  examples.value = examples.value.filter((e) => e.id !== id)
  if (currentExampleId.value === id) {
    currentExampleId.value = examples.value[0]?.id ?? null
  }
}

async function onDeleteExample(id: number) {
  await deleteExample(id)
  // REQ-042：删错指引（内容改错→历史版本回滚；整条删错→审计还原）
  ElNotification.success({
    title: '已删除',
    message: '删错了？到审计日志中还原；模板内容改错可用历史版本回滚。',
    duration: 6000,
  })
  onExampleDeleted(id)
}

// ----------- Stub 右键菜单 -----------
const stubCtxMenu = ref<{ visible: boolean; x: number; y: number; stub: ApiExample | null }>({
  visible: false, x: 0, y: 0, stub: null,
})
const stubListCtxMenu = ref<{ visible: boolean; x: number; y: number }>({
  visible: false, x: 0, y: 0,
})

function onStubContextMenu(event: MouseEvent, ex: ApiExample) {
  event.preventDefault()
  event.stopPropagation()
  stubListCtxMenu.value.visible = false
  stubCtxMenu.value = { visible: true, x: event.clientX, y: event.clientY, stub: ex }
  window.addEventListener('click', closeStubCtxMenu, { once: true })
}

function onStubListContextMenu(event: MouseEvent) {
  event.preventDefault()
  stubCtxMenu.value.visible = false
  stubListCtxMenu.value = { visible: true, x: event.clientX, y: event.clientY }
  window.addEventListener('click', closeStubListCtxMenu, { once: true })
}

function closeStubCtxMenu() {
  stubCtxMenu.value.visible = false
}

function closeStubListCtxMenu() {
  stubListCtxMenu.value.visible = false
}

async function menuCreateStub() {
  if (!canEdit.value) return
  closeStubCtxMenu()
  await onCreateExample()
}

async function menuCreateStubFromList() {
  if (!canEdit.value) return
  closeStubListCtxMenu()
  await onCreateExample()
}

async function menuCloneStub() {
  if (!canEdit.value) return
  const ex = stubCtxMenu.value.stub
  closeStubCtxMenu()
  if (!ex) return
  await onCloneExample(ex)
}

async function menuSetDefaultStub() {
  if (!canEdit.value) return
  const ex = stubCtxMenu.value.stub
  closeStubCtxMenu()
  if (!ex || ex.is_default) return
  await onSetDefault(ex)
}

async function menuDeleteStub() {
  if (!canEdit.value) return
  const ex = stubCtxMenu.value.stub
  closeStubCtxMenu()
  if (!ex) return
  try {
    const isLastDefault =
      ex.is_default && examples.value.filter((e) => e.is_default).length <= 1
    await ElMessageBox.confirm(
      `确认删除「${ex.name}」？` +
        (isLastDefault ? '这是唯一的默认兜底，删除后条件之外的请求将返回 406。' : ''),
      '确认删除',
      { type: 'warning' },
    )
    await onDeleteExample(ex.id)
  } catch {
    // 用户取消
  }
}

// ----------- Stub 拖拽排序 -----------
const dragFromIdx = ref<number | null>(null)
const dragOverId = ref<number | null>(null)

function onDragStart(event: DragEvent, idx: number) {
  dragFromIdx.value = idx
  event.dataTransfer!.effectAllowed = 'move'
  event.dataTransfer!.setData('text/plain', String(idx))
}

function onDragOver(event: DragEvent, idx: number) {
  if (dragFromIdx.value === null || dragFromIdx.value === idx) {
    dragOverId.value = null
    return
  }
  dragOverId.value = examples.value[idx].id
}

function onDragLeave() {
  dragOverId.value = null
}

async function onDrop(event: DragEvent, toIdx: number) {
  if (!canEdit.value) return
  const fromIdx = dragFromIdx.value
  dragOverId.value = null
  if (fromIdx === null || fromIdx === toIdx) return

  const list = [...examples.value]
  const [moved] = list.splice(fromIdx, 1)
  list.splice(toIdx, 0, moved)
  examples.value = list

  // 写入后端
  const items = list.map((ex, i) => ({ id: ex.id, sort_order: i }))
  try {
    await reorderExamples(apiId.value, items)
    ElMessage.success('已调整排序')
  } catch {
    await load()
  }
}

function onDragEnd() {
  dragFromIdx.value = null
  dragOverId.value = null
}
</script>

<style scoped>
.api-detail {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-height: 0;
}

/* ===== 顶部信息栏 ===== */
.ad-header {
  border-bottom: 1px solid var(--mp-color-border);
  padding: 8px 12px;
  background: var(--mp-color-bg-card);
}
.ad-header-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}
.ad-header-row-primary {
  /* 接口定义本身：方法 + 路径 + tag */
}
.ad-header-row-secondary {
  margin-top: 8px;
  padding-top: 8px;
  border-top: 1px dashed var(--mp-color-border-light, #ebeef5);
}
.ad-url-group {
  display: flex;
  align-items: center;
  gap: 6px;
  flex: 1 1 auto;
  min-width: 0;          /* 让内部 ellipsis 真的生效 */
}
.ad-prio-label {
  font-size: 12px;
  color: #909399;
  white-space: nowrap;   /* 防止「优」「先」「级」被压成竖排 */
  margin-right: 2px;
}
.ad-prio-input { width: 96px; flex: 0 0 auto; }
.ad-prio-hint {
  font-size: 11px;
  color: #909399;
  white-space: nowrap;
  cursor: help;
}
.ad-method-path {
  display: flex;
  align-items: center;
  gap: 6px;
}
.ad-api-id {
  font-size: 11px;
  font-weight: 600;
  color: #409eff;
  background: #ecf5ff;
  border: 1px solid #d9ecff;
  padding: 1px 6px;
  border-radius: 3px;
  flex-shrink: 0;
  white-space: nowrap;
}
.method-select { width: 88px; }
.path-input { width: 300px; }
.name-input { width: 220px; }
.ad-header-row-desc { margin-top: 8px; }
.ad-header-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: nowrap;            /* 第二行的右侧控件块尽量保持一行 */
  flex: 0 0 auto;
}
.mock-url-text {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12px;
  color: var(--mp-color-text-secondary);
  background: var(--mp-color-bg-soft);
  padding: 3px 8px;
  border-radius: 4px;
  flex: 1 1 auto;
  min-width: 0;
  cursor: pointer;
  transition: background 0.15s ease;
}
.mock-url-text:hover {
  background: var(--mp-color-fill-light, #ecf5ff);
}
.mock-url-value {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.mock-url-copy-icon {
  flex: 0 0 auto;
  font-size: 12px;
  color: var(--mp-color-text-tertiary, #909399);
}
.mock-url-text:hover .mock-url-copy-icon {
  color: var(--mp-color-primary, #409eff);
}

/* ===== 主体 ===== */
.ad-body {
  flex: 1;
  display: flex;
  min-height: 0;
}

/* ===== 左侧 Stub 列表 ===== */
.stub-list {
  flex: 0 0 260px;
  border-right: 1px solid var(--mp-color-border);
  display: flex;
  flex-direction: column;
  background: #fafafa;
}
.sl-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 8px 10px;
  border-bottom: 1px solid var(--mp-color-border-light);
}
.sl-title {
  font-weight: 600;
  font-size: 13px;
  color: var(--mp-color-text-primary);
}
.sl-head-actions {
  display: flex;
  align-items: center;
  gap: 2px;
}
/* 无默认兜底红条（REQ-012） */
.sl-no-default {
  margin-bottom: 8px;
}
/* REQ-005：卡片密度（序号/条件摘要/命中数） */
.sl-item-conds {
  font-size: 11px;
  color: #909399;
}
.sl-item-hits {
  font-size: 11px;
  color: #67c23a;
  font-weight: 600;
}
.sl-items {
  flex: 1;
  overflow-y: auto;
  padding: 4px;
}
.sl-item {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 10px;
  margin-bottom: 4px;
  border-radius: 6px;
  cursor: pointer;
  border: 1px solid transparent;
  transition: background 150ms, border-color 150ms;
}
.sl-item-content {
  flex: 1;
  min-width: 0;
}
.sl-item:hover {
  background: #f0f2f5;
  border-color: #e4e7ed;
}
.sl-item.active {
  background: #ecf5ff;
  border-color: #b3d8ff;
}
.sl-item-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 2px;
}
.sl-item-name {
  font-weight: 500;
  font-size: 13px;
  color: var(--mp-color-text-primary);
}
.sl-item-footer {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-top: 4px;
}
.sl-item-id {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 10px;
  font-weight: 600;
  color: #e6a23c;
  background: #fdf6ec;
  border: 1px solid #faecd8;
  padding: 0 5px;
  border-radius: 3px;
  flex-shrink: 0;
}
.sl-item-status {
  font-size: 12px;
  font-weight: 600;
  color: #67c23a;
  padding: 0 4px;
}
.sl-item-meta {
  display: flex;
  align-items: center;
  gap: 6px;
}
.sl-item-body-preview {
  font-size: 11px;
  color: #909399;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  flex: 1;
}
/* 多选模式：勾选状态 */
.sl-item-checkbox {
  flex-shrink: 0;
  height: auto;
}
.sl-item--checked {
  background: #f0f9eb !important;
  border-color: #e1f3d8 !important;
}

/* 拖拽状态 */
.sl-item[draggable='true'] {
  cursor: grab;
}
.sl-item[draggable='true']:active {
  cursor: grabbing;
}
.sl-item--drag-over {
  border-top: 2px solid #409eff !important;
}

/* Stub 右键菜单（复用目录树 ctx-menu 风格） */
.stub-ctx-menu {
  position: fixed;
  z-index: 3000;
  list-style: none;
  margin: 0;
  padding: 4px 0;
  background: #fff;
  border: 1px solid #e4e7ed;
  border-radius: var(--mp-radius-md);
  box-shadow: 0 2px 12px rgba(0, 0, 0, 0.1);
  min-width: 140px;
}
.stub-ctx-menu li {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 14px;
  font-size: 13px;
  cursor: pointer;
  color: #606266;
  transition: background 0.12s;
}
.stub-ctx-menu li:hover {
  background: #f5f7fa;
}
.stub-ctx-menu li.danger {
  color: #f56c6c;
}
.stub-ctx-menu li.danger:hover {
  background: #fef0f0;
}

/* ===== 右侧编辑器 ===== */
.ad-editor {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  background: #fff;
}

</style>
