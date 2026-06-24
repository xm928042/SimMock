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
            @click="currentExampleId = ex.id"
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
              <span class="el-meta">{{ ex.status_code }}</span>
            </span>
          </li>
        </ul>
      </aside>

      <section class="example-editor-wrap">
        <example-editor
          v-if="currentExample"
          :key="currentExample.id"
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
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { Plus, Star } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'

import {
  getApi,
  updateApi,
  type ApiItem,
  type HttpMethod,
  type MatchType,
} from '@/api/apis'
import {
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
const currentExample = computed(() =>
  examples.value.find((e) => e.id === currentExampleId.value) || null,
)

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
