<!--
  接口详情：
    - 上方 ApiBasicForm：方法 / 路径 / match_type / priority / 名称 / 备注
    - 下方 ExampleList：example 列表 + 编辑器（左模板、右预览）

  默认选中 is_default=true 的 example，没有则取第一个。
-->
<template>
  <div v-loading="loading" class="api-detail">
    <header class="ad-header">
      <el-form :inline="true" :model="form" class="basic-form">
        <el-form-item label="方法">
          <el-select v-model="form.method" style="width: 110px">
            <el-option
              v-for="m in METHODS"
              :key="m"
              :label="m"
              :value="m"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="路径">
          <el-input v-model="form.path" style="width: 320px" />
        </el-form-item>
        <el-form-item label="匹配">
          <el-select v-model="form.match_type" style="width: 120px">
            <el-option label="精确" value="exact" />
            <el-option label="模板" value="template" />
            <el-option label="正则" value="regex" />
          </el-select>
        </el-form-item>
        <el-form-item label="优先级">
          <el-input-number v-model="form.priority" :min="0" :max="1000000" />
        </el-form-item>
        <el-form-item label="名称">
          <el-input v-model="form.name" placeholder="可选，便于在树上识别" />
        </el-form-item>
        <el-form-item>
          <el-button type="primary" :loading="saving" @click="onSaveBasic">
            保存
          </el-button>
        </el-form-item>
      </el-form>

      <!--
        Mock URL 速览：把项目 base_path 和接口 path 拼起来；
        点"复制"把完整 URL（含 location.origin）放到剪贴板。
        路径里的 {param} / 正则会原样保留——测试工程师自己替换。
      -->
      <div class="ad-mock-url">
        <el-tag type="info" effect="plain" size="small">Mock URL</el-tag>
        <code class="mock-url-text" :title="mockUrl">{{ mockUrl }}</code>
        <el-tooltip content="复制完整 URL（含 origin）" placement="top">
          <el-button size="small" link @click="onCopyMockUrl">
            <el-icon><document-copy /></el-icon>
          </el-button>
        </el-tooltip>
        <el-tooltip content="复制 curl 命令" placement="top">
          <el-button size="small" link @click="onCopyCurl">
            <el-icon><promotion /></el-icon>
          </el-button>
        </el-tooltip>
      </div>
    </header>

    <main class="ad-body">
      <aside class="example-list">
        <div class="el-head">
          <span>Example ({{ examples.length }})</span>
          <el-button size="small" type="primary" plain @click="onCreateExample">
            <el-icon><plus /></el-icon>新增
          </el-button>
        </div>
        <ul class="el-items">
          <li
            v-for="ex in examples"
            :key="ex.id"
            :class="['el-item', { active: ex.id === currentExampleId }]"
            @click="onSwitchExample(ex.id)"
          >
            <span class="el-name" :title="ex.name">
              {{ ex.name }}
              <el-tag v-if="ex.is_default" size="small" type="success">默认</el-tag>
            </span>
            <span class="el-actions">
              <!--
                非默认 example 上 hover 出现"设为默认"按钮：直接调用
                PUT /examples/{id} { is_default: true }，
                后端会自动把同 API 下其它 default 取消，前端只需 patch
                本地列表的两条状态，避免整体重拉造成抽屉折叠态等丢失。

                .stop 是关键：列表项整体绑了 click 切换选中，
                没有 .stop 的话点按钮也会触发选中事件。
              -->
              <el-tooltip
                v-if="!ex.is_default"
                content="设为默认"
                placement="left"
              >
                <el-button
                  link
                  type="primary"
                  size="small"
                  :loading="settingDefaultId === ex.id"
                  @click.stop="onSetDefault(ex)"
                >
                  <el-icon><star /></el-icon>
                </el-button>
              </el-tooltip>
              <!--
                克隆当前 example：
                后端会在同 API 下生成不冲突的 name（追加「（副本）」/「（副本）-2」/...），
                复制全部字段并把 is_default 强制为 false，
                不会动到当前的默认 example。
              -->
              <el-tooltip content="克隆此响应" placement="left">
                <el-button
                  link
                  size="small"
                  :loading="cloningExampleId === ex.id"
                  @click.stop="onCloneExample(ex)"
                >
                  <el-icon><copy-document /></el-icon>
                </el-button>
              </el-tooltip>
              <span class="el-meta">{{ ex.status_code }}</span>
            </span>
          </li>
        </ul>
      </aside>

      <section class="example-editor-wrap">
        <example-editor
          v-if="currentExample"
          :key="currentExample.id"
          ref="editorRef"
          :model-value="currentExample"
          @saved="onExampleSaved"
          @deleted="onExampleDeleted"
        />
        <el-empty v-else description="请选择左侧 example 进行编辑" />
      </section>
    </main>
  </div>
</template>

<script setup lang="ts">
import { computed, inject, onMounted, reactive, ref, watch, type Ref } from 'vue'
import { useRoute } from 'vue-router'
import { CopyDocument, DocumentCopy, Plus, Promotion, Star } from '@element-plus/icons-vue'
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
  if (editorRef.value?.isDirty.value) {
    try {
      await ElMessageBox.confirm(
        '当前 Example 有未保存的修改，切换后将丢失。是否继续？',
        '未保存的修改',
        { type: 'warning', confirmButtonText: '放弃修改', cancelButtonText: '继续编辑' },
      )
    } catch {
      return
    }
  }
  currentExampleId.value = id
}

async function onSaveBasic() {
  saving.value = true
  try {
    await updateApi(apiId.value, form)
    ElMessage.success('已保存')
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

.ad-header {
  border-bottom: 1px solid #ebeef5;
  padding: 12px 16px 0;
  background: #fff;
}

.basic-form :deep(.el-form-item) {
  margin-bottom: 12px;
}

.ad-mock-url {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 4px 0 10px;
  border-top: 1px dashed #ebeef5;
  margin-top: 6px;
}

.mock-url-text {
  flex: 1;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12.5px;
  color: #303133;
  background: #fafafa;
  padding: 2px 8px;
  border-radius: 4px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ad-body {
  flex: 1;
  display: flex;
  min-height: 0;
}

.example-list {
  flex: 0 0 220px;
  border-right: 1px solid #ebeef5;
  display: flex;
  flex-direction: column;
}

.el-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 8px 12px;
  border-bottom: 1px solid #f0f0f0;
  font-weight: 600;
  color: #606266;
}

.el-items {
  list-style: none;
  margin: 0;
  padding: 4px 0;
  flex: 1;
  overflow: auto;
}

.el-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 6px 12px;
  cursor: pointer;
  font-size: 13px;
  color: #303133;
}

.el-item:hover { background: #f5f7fa; }
.el-item.active { background: #ecf5ff; color: #409eff; font-weight: 600; }

.el-name { display: inline-flex; align-items: center; gap: 6px; }
.el-actions { display: inline-flex; align-items: center; gap: 6px; }
.el-meta { color: #909399; font-size: 12px; }

.example-editor-wrap {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
}
</style>
