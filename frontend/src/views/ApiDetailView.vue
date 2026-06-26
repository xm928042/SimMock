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
          <el-select v-model="form.method" class="method-select" size="small">
            <el-option v-for="m in METHODS" :key="m" :label="m" :value="m" />
          </el-select>
          <el-input v-model="form.path" class="path-input" size="small" placeholder="/api/path" />
          <!-- match_type tag 已下沉到左侧目录树的接口节点 chip，这里不再重复展示 -->
        </div>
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
          <el-tooltip placement="top" :content="matchTypeHelp" raw-content>
            <el-icon class="match-type-help"><question-filled /></el-icon>
          </el-tooltip>
          <span class="ad-prio-label">优先级</span>
          <el-input-number v-model="form.priority" :min="0" :max="1000000" size="small" class="ad-prio-input" controls-position="right" />
          <el-button type="primary" size="small" :disabled="!basicDirty || saving" :loading="saving" @click="onSaveBasic">保存</el-button>
        </div>
      </div>
    </header>

    <!-- 主体：左侧 Example 列表 + 右侧编辑器 -->
    <main class="ad-body">
      <!-- 左侧 Stub 列表 -->
      <aside class="stub-list">
        <div class="sl-head">
          <span class="sl-title">Stubs ({{ examples.length }})</span>
          <el-button size="small" type="primary" plain @click="onCreateExample">
            <el-icon><plus /></el-icon>新增
          </el-button>
        </div>
        <div class="sl-items">
          <div
            v-for="ex in examples"
            :key="ex.id"
            :class="['sl-item', { active: ex.id === currentExampleId }]"
            @click="onSwitchExample(ex.id)"
          >
            <div class="sl-item-header">
              <span class="sl-item-name">{{ ex.name }}</span>
              <span class="sl-item-status">{{ ex.status_code }}</span>
            </div>
            <div class="sl-item-meta">
              <el-tag v-if="ex.is_default" size="small" type="success" effect="plain">默认</el-tag>
              <span class="sl-item-body-preview">{{ ex.response_body?.slice(0, 40) || '' }}</span>
            </div>
            <!--
              操作按钮：常驻显示，独立成行。
              旧版用 link 按钮 + position:absolute + hover 才显示，按钮小、
              又叠在状态码/默认 tag 上，用户既不容易发现也容易被遮挡。
              现在做成卡片底部右侧的方块图标按钮，浅色描边 + 文字 tooltip，
              视觉权重和「默认」绿色 tag 平齐，不挤占卡片主体内容。
            -->
            <div class="sl-item-actions" @click.stop>
              <el-tooltip v-if="!ex.is_default" content="设为默认" placement="top">
                <el-button
                  class="sl-action-btn sl-action-default"
                  size="small"
                  :loading="settingDefaultId === ex.id"
                  @click="onSetDefault(ex)"
                >
                  <el-icon><star /></el-icon>
                </el-button>
              </el-tooltip>
              <el-tooltip content="克隆此 Stub" placement="top">
                <el-button
                  class="sl-action-btn"
                  size="small"
                  :loading="cloningExampleId === ex.id"
                  @click="onCloneExample(ex)"
                >
                  <el-icon><copy-document /></el-icon>
                </el-button>
              </el-tooltip>
            </div>
          </div>
        </div>
      </aside>

      <!-- 右侧编辑器 -->
      <section class="ad-editor">
        <example-editor
          v-if="currentExample"
          :key="currentExample.id"
          ref="editorRef"
          :model-value="currentExample"
          :mock-base-url="mockBaseUrl"
          :api-path="form.path || '/'"
          @saved="onExampleSaved"
          @deleted="onExampleDeleted"
        />
        <el-empty v-else description="请选择左侧 stub 进行编辑" />
      </section>
    </main>
  </div>
</template>

<script setup lang="ts">
import { computed, inject, onMounted, reactive, ref, watch, type Ref } from 'vue'
import { useRoute, onBeforeRouteLeave, onBeforeRouteUpdate } from 'vue-router'
import { CopyDocument, DocumentCopy, Plus, Promotion, QuestionFilled, Star } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import {
  getApi,
  updateApi,
  type ApiItem,
  type HttpMethod,
  type MatchType,
} from '@/api/apis'
import type { Project } from '@/api/projects'
import {
  cloneExample,
  createExample,
  listExamples,
  updateExample,
  type ApiExample,
} from '@/api/examples'
import ExampleEditor from '@/components/workbench/ExampleEditor.vue'

const METHODS: HttpMethod[] = [
  'GET',
  'POST',
  'PUT',
  'DELETE',
  'PATCH',
  'HEAD',
  'OPTIONS',
]

/**
 * 路径匹配方式说明（在帮助 tooltip 内以 HTML 渲染）。
 * 三种模式的差异：
 *   - exact     完全相等才命中，最常见，等同 wiremock 的 urlEqualTo
 *   - template  类似 wiremock 的 urlPathTemplate：用 {param} 占位，参数会注入 path_params
 *   - regex     完整正则匹配（re.fullmatch），命名组进入 path_params
 * 优先级：当多个接口都能命中时 exact > template > regex；同模式按优先级数字大者优先。
 */
const matchTypeHelp = `
<div style="line-height:1.55;font-size:12px;max-width:340px">
  <div style="margin-bottom:6px"><b>路径匹配方式</b>：决定请求 URL 如何与本接口的 path 比对。</div>
  <div style="margin-bottom:4px"><b>精确匹配</b>（exact）：URL 路径必须完全相等。<br/>
    示例 path <code>/orders/123</code> 仅命中 <code>/orders/123</code>。
  </div>
  <div style="margin-bottom:4px"><b>路径参数</b>（template）：用 <code>{param}</code> 占位，命中后参数进入 <code>path_params</code>，模板里用 <code>${"$"}{request.path_params.id}</code> 取值。<br/>
    示例 <code>/orders/{id}</code> 命中 <code>/orders/123</code>，<code>id=123</code>。
  </div>
  <div style="margin-bottom:6px"><b>包含匹配</b>（contains）：请求路径只要出现接口 path 这一子串就命中，不抽取参数。<br/>
    示例 path <code>/orders</code> 命中 <code>/api/orders</code>、<code>/orders/123/items</code>。
  </div>
  <div style="margin-bottom:6px"><b>正则匹配</b>（regex）：path 整体当 Python 正则跑 <code>re.fullmatch</code>，命名组进 <code>path_params</code>。<br/>
    示例 <code>/orders/(?P&lt;id&gt;\\d+)</code> 命中 <code>/orders/123</code>。
  </div>
  <div style="color:#909399">同时命中多条时：精确 &gt; 路径参数 &gt; 包含 &gt; 正则；同类型再按优先级数字大者优先。</div>
</div>`

const route = useRoute()
const apiId = computed(() => Number(route.params.apiId))

// WorkbenchView 把 project 注入下来，用来拼 mock url
const workbenchProject = inject<Ref<Project | null>>('workbenchProject')

const loading = ref(false)
const saving = ref(false)
const form = reactive<Partial<ApiItem>>({
  method: 'GET',
  path: '/',
  match_type: 'exact' as MatchType,
  priority: 0,
  name: '',
})

// 记录上一次保存的 API 基本信息快照，判断顶部表单是否有未保存修改
let savedBasicSnapshot = JSON.stringify(form)
const basicDirty = computed(() => JSON.stringify(form) !== savedBasicSnapshot)

const examples = ref<ApiExample[]>([])
const currentExampleId = ref<number | null>(null)
// 单独跟踪当前正在切换默认的 example id，让按钮显示 loading 同时屏蔽重复点击
const settingDefaultId = ref<number | null>(null)
// 同理，跟踪当前正在克隆的 example id，避免双击重复发起
const cloningExampleId = ref<number | null>(null)
const currentExample = computed(() =>
  examples.value.find((e) => e.id === currentExampleId.value) || null,
)

/**
 * 拼出可访问的 mock URL：
 * - base_path 是项目设置里的前缀（例如 /demo），缺省取 project.code
 * - 接口 path 已经以 / 开头，所以直接拼
 * - 不强制 origin，使用 location.origin 让本地 / 测试 / 生产环境通用
 * - 路径里的 {param} 不替换，让测试工程师自己改成具体值
 */
const mockUrl = computed(() => {
  const p = workbenchProject?.value
  if (!p) return ''
  const origin = typeof window !== 'undefined' ? window.location.origin : ''
  const base = p.base_path || `/${p.code}`
  return `${origin}${base}${form.path || ''}`
})

/**
 * 试一试用的 mock 基础 URL：origin + base_path（不带 api path）。
 * 试一试里的"模拟请求 path"由用户自由填（比如把模板 /orders/{id} 改成
 * /orders/123 看真实命中），所以这里只给前缀。
 */
const mockBaseUrl = computed(() => {
  const p = workbenchProject?.value
  if (!p) return ''
  const origin = typeof window !== 'undefined' ? window.location.origin : ''
  const base = p.base_path || `/${p.code}`
  return `${origin}${base}`
})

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
  await copyToClipboard(mockUrl.value)
  ElMessage.success('Mock URL 已复制到剪贴板')
}

async function onCopyCurl() {
  // 简易 curl 拼装：方法 + URL；POST/PUT 留个 -d '' 占位提示用户填 body
  const method = (form.method || 'GET').toUpperCase()
  const hasBody = ['POST', 'PUT', 'PATCH', 'DELETE'].includes(method)
  const parts = ['curl -i', `-X ${method}`, `'${mockUrl.value}'`]
  if (hasBody) parts.push(`-H 'Content-Type: application/json' -d '{}'`)
  await copyToClipboard(parts.join(' '))
  ElMessage.success('curl 命令已复制')
}

// 拿到 ExampleEditor 的 expose（isDirty），用于切换 example 前确认
const editorRef = ref<{ isDirty: { value: boolean } } | null>(null)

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
    })
    examples.value = ex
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
  if (!editorRef.value?.isDirty.value) return true
  try {
    await ElMessageBox.confirm(
      '当前 Stub 有未保存的修改（包含名称、状态码、响应模板、匹配条件等），离开后将丢失。是否继续？',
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

async function onSaveBasic() {
  saving.value = true
  try {
    await updateApi(apiId.value, form)
    ElMessage.success('已保存')
    savedBasicSnapshot = JSON.stringify(form)
  } catch (e: any) {
    // updateApi 失败时 axios 拦截器已弹错误 toast，这里静默
  } finally {
    saving.value = false
  }
}

async function onCreateExample() {
  const { data } = await createExample(apiId.value, {
    name: `响应 ${examples.value.length + 1}`,
    status_code: 200,
    is_default: examples.value.length === 0,
    response_body: '{\n  "ok": true\n}',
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
    ElMessage.success(`已克隆为「${data.name}」`)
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
.ad-method-path {
  display: flex;
  align-items: center;
  gap: 6px;
}
.method-select { width: 88px; }
.path-input { width: 300px; }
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
.sl-items {
  flex: 1;
  overflow-y: auto;
  padding: 4px;
}
.sl-item {
  padding: 8px 10px;
  margin-bottom: 4px;
  border-radius: 6px;
  cursor: pointer;
  border: 1px solid transparent;
  transition: background 150ms, border-color 150ms;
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
/* 操作按钮区：常驻显示，独立成行，不依赖 hover */
.sl-item-actions {
  display: flex;
  justify-content: flex-end;
  gap: 6px;
  margin-top: 6px;
}
/* 方块图标按钮：28x28，比 link 按钮更显眼且不挤占卡片宽度 */
.sl-action-btn.el-button {
  width: 28px;
  height: 28px;
  padding: 0;
  border-radius: 4px;
}
.sl-action-btn .el-icon {
  font-size: 14px;
}
/* "设为默认"按钮：常态浅色星，hover 时变金黄，
   让"设为默认"这件事在视觉上比"克隆"略重一些 */
.sl-action-btn.sl-action-default {
  color: #909399;
}
.sl-action-btn.sl-action-default:hover {
  color: #e6a23c;
  border-color: #f5dab1;
  background: #fdf6ec;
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
