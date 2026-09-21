<!--
  全局搜索（REQ-060）：项目 / 接口 path / 模板名 / 日志 ID，全站 ≤3s 定位。
  放左侧 rail 品牌下方；收起态隐藏（tooltip 模式下无处展示结果）。
-->
<template>
  <div v-if="!collapsed" class="global-search">
    <el-input
      v-model="keyword"
      size="small"
      placeholder="搜索项目 / 接口 / 模板…"
      clearable
      @input="onInput"
      @keyup.enter="doSearch"
      @blur="hideLater"
      @focus="showResults = !!hasAny"
    >
      <template #prefix>
        <el-icon><search /></el-icon>
      </template>
    </el-input>
    <div v-if="showResults && searched" class="gs-panel">
      <div v-if="!hasAny" class="gs-empty">无匹配结果</div>
      <template v-if="result">
        <div v-if="result.projects.length" class="gs-group">项目</div>
        <div
          v-for="p in result.projects"
          :key="'p' + p.id"
          class="gs-item"
          @mousedown.prevent="goProject(p.id)"
        >
          <span class="gs-name">{{ p.name }}</span>
          <span class="gs-sub">{{ p.code }}</span>
        </div>
        <div v-if="result.apis.length" class="gs-group">接口</div>
        <div
          v-for="a in result.apis"
          :key="'a' + a.id"
          class="gs-item"
          @mousedown.prevent="goApi(a)"
        >
          <span class="gs-method">{{ a.method }}</span>
          <span class="gs-name">{{ a.name || a.path }}</span>
          <span class="gs-sub">{{ a.path }}</span>
        </div>
        <div v-if="result.examples.length" class="gs-group">模板</div>
        <div
          v-for="e in result.examples"
          :key="'e' + e.id"
          class="gs-item"
          @mousedown.prevent="goExample(e)"
        >
          <span class="gs-name">{{ e.name }}</span>
          <span class="gs-sub">模板 #{{ e.id }}</span>
        </div>
        <div v-if="result.logs.length" class="gs-group">日志</div>
        <div
          v-for="l in result.logs"
          :key="'l' + l.id"
          class="gs-item"
          @mousedown.prevent="goLog(l)"
        >
          <span class="gs-name">#{{ l.id }}</span>
          <span class="gs-sub">{{ l.path }} · {{ l.status }}</span>
        </div>
      </template>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'
import { Search } from '@element-plus/icons-vue'

import { globalSearch, type GlobalSearchResult } from '@/api/search'

defineProps<{ collapsed: boolean }>()

const router = useRouter()
const keyword = ref('')
const result = ref<GlobalSearchResult | null>(null)
const searched = ref(false)
const showResults = ref(false)
let timer: ReturnType<typeof setTimeout> | null = null

const hasAny = computed(() => {
  const r = result.value
  return !!r && (r.projects.length + r.apis.length + r.examples.length + r.logs.length) > 0
})

function onInput() {
  searched.value = false
  if (timer) clearTimeout(timer)
  const q = keyword.value.trim()
  if (!q) {
    result.value = null
    return
  }
  timer = setTimeout(doSearch, 350)
}

async function doSearch() {
  const q = keyword.value.trim()
  if (!q) return
  try {
    const { data } = await globalSearch(q)
    result.value = data
    searched.value = true
    showResults.value = true
  } catch {
    /* 拦截器已提示 */
  }
}

function hideLater() {
  setTimeout(() => { showResults.value = false }, 150)
}

function goProject(id: number) {
  showResults.value = false
  router.push({ name: 'project-settings', params: { id } })
}

async function goApi(a: { id: number; project_id: number }) {
  showResults.value = false
  router.push({ name: 'workbench-api', params: { id: a.project_id, apiId: a.id } })
}

async function goExample(e: { id: number; api_id: number; project_id: number | null }) {
  showResults.value = false
  if (!e.project_id) return
  router.push({
    name: 'workbench-api',
    params: { id: e.project_id, apiId: e.api_id },
    query: { exampleId: String(e.id) },
  })
}

function goLog(l: { id: number; project_id: number | null }) {
  showResults.value = false
  if (!l.project_id) return
  router.push({ name: 'workbench-logs', params: { id: l.project_id } })
}
</script>

<style scoped>
.global-search {
  position: relative;
  padding: 8px 12px 4px;
}
.gs-panel {
  position: absolute;
  top: 100%;
  left: 8px;
  right: 8px;
  z-index: 50;
  max-height: 420px;
  overflow-y: auto;
  background: #fff;
  border: 1px solid var(--mp-color-border);
  border-radius: 8px;
  box-shadow: 0 8px 24px rgba(15, 23, 42, 0.12);
  padding: 6px;
}
.gs-empty {
  padding: 12px;
  font-size: 12px;
  color: #909399;
  text-align: center;
}
.gs-group {
  font-size: 11px;
  font-weight: 600;
  color: #909399;
  padding: 6px 8px 2px;
}
.gs-item {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 8px;
  border-radius: 6px;
  cursor: pointer;
  font-size: 13px;
}
.gs-item:hover {
  background: var(--mp-color-bg-soft);
}
.gs-method {
  font-size: 10px;
  font-weight: 700;
  color: #67c23a;
  flex-shrink: 0;
}
.gs-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.gs-sub {
  margin-left: auto;
  font-size: 11px;
  color: #909399;
  flex-shrink: 0;
}
</style>
