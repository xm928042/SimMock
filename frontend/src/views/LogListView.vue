<!--
  调用日志列表 + 详情抽屉 + 手动清理。

  设计要点：
  - 过滤条件下沉到 LogFilter；列表分页；点击行打开详情抽屉
  - "清理"按钮二次确认；会带上当前筛选条件，仅清理可见集合
-->
<template>
  <div class="log-list">
    <header class="lg-head">
      <div class="lg-head-top">
        <div class="lg-back-row">
          <el-button link type="primary" :icon="ArrowLeft" @click="onBack">
            返回上一级
          </el-button>
          <span class="lg-title">调用日志</span>
        </div>
      </div>
      <el-form :inline="true" :model="filter" class="filter-bar" label-width="72px">
        <div class="filter-row">
          <el-form-item label="方法">
            <el-select v-model="filter.method" placeholder="全部" clearable class="lg-filter-input">
              <el-option v-for="m in METHODS" :key="m" :label="m" :value="m" />
            </el-select>
          </el-form-item>
          <el-form-item label="状态">
            <el-input-number v-model="filter.status" :min="100" :max="599" :controls="false" class="lg-filter-input" placeholder="请输入" />
          </el-form-item>
          <el-form-item label="路径包含">
            <el-input v-model="filter.path" placeholder="请输入" class="lg-filter-input" />
          </el-form-item>
          <el-form-item label="接口名称">
            <el-input v-model="filter.api_name" placeholder="请输入" class="lg-filter-input" />
          </el-form-item>
          <el-form-item class="filter-actions">
            <el-button type="primary" :loading="loading" @click="onSearch">
              <el-icon><search /></el-icon><span>查询</span>
            </el-button>
            <el-button @click="onReset">
              <el-icon><refresh-left /></el-icon><span>重置</span>
            </el-button>
            <el-button link type="primary" class="filter-toggle-btn" @click="filterExpanded = !filterExpanded">
              <span>{{ filterExpanded ? '收起' : '展开' }}</span>
              <el-icon><component :is="filterExpanded ? ArrowUp : ArrowDown" /></el-icon>
            </el-button>
          </el-form-item>
        </div>
        <div v-show="filterExpanded" class="filter-row">
          <el-form-item label="接口 ID">
            <el-input-number v-model="filter.api_id" :min="1" :controls="false" class="lg-filter-input" placeholder="请输入" />
          </el-form-item>
          <el-form-item label="模板 ID">
            <el-input-number v-model="filter.example_id" :min="1" :controls="false" class="lg-filter-input" placeholder="请输入" />
          </el-form-item>
          <el-form-item label="命中状态">
            <el-select v-model="hitStatus" placeholder="全部" clearable class="lg-filter-input">
              <el-option label="命中" value="matched" />
              <el-option label="未命中" value="unmatched" />
            </el-select>
          </el-form-item>
        </div>
      </el-form>
    </header>

    <div class="lg-toolbar">
      <span class="lg-stats">共 {{ total }} 条</span>
      <el-button
        type="danger"
        plain
        size="small"
        :disabled="selectedIds.length === 0"
        @click="onDeleteSelected"
      >
        <el-icon><delete /></el-icon><span>删除选中({{ selectedIds.length }})</span>
      </el-button>
      <el-dropdown trigger="click" @command="onClearCommand">
        <el-button type="danger" plain size="small">
          <el-icon><delete /></el-icon><span>清理</span><el-icon class="lg-cd-arrow"><arrow-down /></el-icon>
        </el-button>
        <template #dropdown>
          <el-dropdown-menu>
            <el-dropdown-item command="filtered">按当前筛选清理</el-dropdown-item>
            <el-dropdown-item command="all" divided>清空全部日志</el-dropdown-item>
          </el-dropdown-menu>
        </template>
      </el-dropdown>
    </div>

    <el-table
      ref="tableRef"
      v-loading="loading"
      :data="rows"
      stripe
      height="100%"
      row-key="id"
      @row-click="onRowClick"
      @selection-change="onSelectionChange"
    >
      <el-table-column type="selection" width="44" :selectable="() => true" />
      <el-table-column type="index" label="#" width="48" />
      <el-table-column prop="request_method" label="方法" width="80">
        <template #default="{ row }">
          <span :class="['m-tag', `m-${row.request_method.toLowerCase()}`]">
            {{ row.request_method }}
          </span>
        </template>
      </el-table-column>
     <el-table-column prop="request_path" label="路径" min-width="200" show-overflow-tooltip>
        <template #default="{ row }">
          <span>{{ extractDisplayPath(row.request_path) }}</span>
        </template>
      </el-table-column>
      <el-table-column prop="api_name" label="接口名称" min-width="140" show-overflow-tooltip>
        <template #default="{ row }">
          <span v-if="row.api_name" class="lg-api-name">{{ row.api_name }}</span>
          <span v-else class="lg-stub-empty">-</span>
        </template>
      </el-table-column>
     <el-table-column prop="response_status" label="状态" width="80">
        <template #default="{ row }">
          <el-tag :type="row.response_status >= 500 ? 'danger' : row.response_status >= 400 ? 'warning' : 'success'" size="small">
            {{ row.response_status }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="是否命中" width="90">
        <template #default="{ row }">
          <el-tag v-if="row.api_id" size="small" type="success" effect="plain">命中</el-tag>
          <el-tag v-else size="small" type="warning" effect="plain">未命中</el-tag>
        </template>
      </el-table-column>
      <el-table-column label="命中响应模板" min-width="160" show-overflow-tooltip>
        <template #default="{ row }">
          <span v-if="row.example_id" class="lg-stub">
            <span class="lg-stub-id">#{{ row.example_id }}</span>
            <span v-if="row.example_name" class="lg-stub-name">{{ row.example_name }}</span>
          </span>
          <span v-else class="lg-stub-empty">—</span>
        </template>
      </el-table-column>
     <el-table-column prop="latency_ms" label="耗时(ms)" width="100" />
      <el-table-column prop="client_ip" label="客户端" width="140" />
      <el-table-column prop="created_at" label="时间" width="160">
        <template #default="{ row }">
          <span :title="row.created_at">{{ formatTime(row.created_at) }}</span>
        </template>
      </el-table-column>
    </el-table>

    <el-pagination
      class="lg-page"
      :current-page="filter.page"
      :page-size="filter.page_size"
      :total="total"
      layout="prev, pager, next, sizes, total"
      :page-sizes="[20, 50, 100, 200]"
      @current-change="onPage"
      @size-change="onSize"
    />

    <log-detail-drawer v-model:visible="detailOpen" :detail="detail" />
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { useRouter } from 'vue-router'
import { ArrowDown, ArrowLeft, ArrowUp, Delete, RefreshLeft, Search } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import {
  clearLogs,
  getLogDetail,
  listLogs,
  type LogBrief,
  type LogDetail,
  type LogFilter,
} from '@/api/logs'
import LogDetailDrawer from '@/components/workbench/LogDetailDrawer.vue'
import { formatTime } from '@/utils/datetime'

const METHODS = ['GET', 'POST', 'PUT', 'DELETE', 'PATCH', 'HEAD', 'OPTIONS']

const hitStatus = ref<'matched' | 'unmatched' | ''>('')

const route = useRoute()
// 项目 id 跟着路由参数走，切项目时 watch 会重新触发 load。
// 之前直接 ``Number(route.params.id)`` 一次取值，路由变化时 projectId 不变，
// 会出现进了 B 项目还在拉 A 项目日志的诡异问题。
const projectId = computed(() => Number(route.params.id))

const router = useRouter()
function onBack() {
  // 用 history back 保证回到用户"进入日志页"之前的位置（接口详情 / 工作台首页均可）；
  // 若没有可回退的历史（比如直接刷新到 /logs），兜底跳到项目工作台
  if (window.history.length > 1) {
    router.back()
  } else {
    router.push({ name: 'project-workbench' })
  }
}

const filter = reactive<LogFilter>({
  method: undefined,
  status: undefined,
  path: undefined,
  api_name: undefined,
  api_id: undefined,
  example_id: undefined,
  page: 1,
  page_size: 50,
})

const rows = ref<LogBrief[]>([])
const total = ref(0)
const loading = ref(false)
const detail = ref<LogDetail | null>(null)
const detailOpen = ref(false)
const filterExpanded = ref(false)

onMounted(load)
// immediate:false 是为了不和 onMounted 重复拉一次
watch(() => route.params.id, load, { immediate: false })

async function load() {
  // 兜底：路由参数尚未就绪时直接返回，避免 NaN 进入查询
  if (!projectId.value || Number.isNaN(projectId.value)) return
  loading.value = true
  try {
    const params = buildParams()
    const { data } = await listLogs(projectId.value, params)
    rows.value = data.items
    total.value = data.total
  } finally {
    loading.value = false
  }
}

function buildParams(): LogFilter {
  const out: LogFilter = { ...filter }
  if (hitStatus.value === 'unmatched') {
    out.unmatched_only = true
  }
  // 去掉空值字段
  const clean: any = {}
  Object.entries(out).forEach(([k, v]) => {
    if (v === '' || v === null || v === undefined) return
    clean[k] = v
  })
  return clean
}

function normalize(f: LogFilter): LogFilter {
  // 去掉空字符串字段，避免后端 422
  const out: any = {}
  Object.entries(f).forEach(([k, v]) => {
    if (v === '' || v === null || v === undefined) return
    out[k] = v
  })
  return out
}

function onSearch() {
  filter.page = 1
  load()
}

function onReset() {
  Object.assign(filter, {
    method: undefined,
    status: undefined,
    path: undefined,
    api_name: undefined,
    api_id: undefined,
    example_id: undefined,
    page: 1,
  })
  hitStatus.value = ''
  load()
}

function onPage(p: number) {
  filter.page = p
  load()
}
function onSize(s: number) {
  filter.page_size = s
  filter.page = 1
  load()
}

async function onRowClick(row: LogBrief) {
  const { data } = await getLogDetail(row.id)
  detail.value = data
  detailOpen.value = true
}

const tableRef = ref<any>(null)
const selectedIds = ref<number[]>([])

function onSelectionChange(rows: LogBrief[]) {
  selectedIds.value = rows.map((r) => r.id)
}

/**
 * 删除勾选的日志。
 * 直接调后端 DELETE /projects/{id}/logs?ids=... 走"按 id 删除"分支，
 * 忽略当前筛选条件，防止勾选的行不在筛选范围内被误漏。
 */
async function onDeleteSelected() {
  if (selectedIds.value.length === 0) return
  try {
    await ElMessageBox.confirm(
      `确认删除选中的 ${selectedIds.value.length} 条日志？此操作不可恢复`,
      '删除选中日志',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  const { data } = await clearLogs(projectId.value, undefined, selectedIds.value)
  ElMessage.success(`已删除 ${data.deleted} 条日志`)
  selectedIds.value = []
  tableRef.value?.clearSelection?.()
  await load()
}

/**
 * 下拉「清理」两个动作：
 * - filtered：按当前筛选条件删（含 method/status/path/rule/since/until）
 * - all：删除本项目全部日志（更严格的二次确认）
 */
/**
 * 从完整请求路径中提取展示路径：
 * - /mock/{project_code}/api/users → /api/users
 * - /mock/{project_code} → /
 * - 其他路径 → /
 */
function extractDisplayPath(fullPath: string | null | undefined): string {
  if (!fullPath) return '/'
  // 匹配 /mock/{project_code}/ 后面的部分
  const match = fullPath.match(/^\/mock\/[^/]+(\/.*)?$/)
  if (match) {
    return match[1] || '/'
  }
  return '/'
}

async function onClearCommand(cmd: 'filtered' | 'all') {
  if (cmd === 'filtered') {
    try {
      await ElMessageBox.confirm(
        '按当前筛选条件清理日志？此操作不可恢复',
        '清理筛选结果',
        { type: 'warning', confirmButtonText: '清理', cancelButtonText: '取消' },
      )
    } catch {
      return
    }
    const { data } = await clearLogs(projectId.value, normalize(filter))
    ElMessage.success(`已清理 ${data.deleted} 条日志`)
    tableRef.value?.clearSelection?.()
    await load()
    return
  }
  try {
    await ElMessageBox.confirm(
      '将清空本项目的全部调用日志，此操作不可恢复。是否继续？',
      '清空全部日志',
      {
        type: 'error',
        confirmButtonText: '清空全部',
        cancelButtonText: '取消',
        confirmButtonClass: 'el-button--danger',
      },
    )
  } catch {
    return
  }
  const { data } = await clearLogs(projectId.value, undefined)
  ElMessage.success(`已清空 ${data.deleted} 条日志`)
  tableRef.value?.clearSelection?.()
  await load()
}

</script>

<style scoped>
.log-list {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-height: 0;
}

.lg-head {
  padding: 8px 12px;
  border-bottom: 1px solid #ebeef5;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.lg-head-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  width: 100%;
}

.filter-bar :deep(.el-form-item) { margin-bottom: 4px; margin-right: 16px; }
/* 筛选区域分两行：第一行方法/状态/路径/规则 + 操作按钮，第二行 API ID/Stub ID */
.filter-bar { display: flex; flex-direction: column; gap: 0; }
.filter-row { display: flex; align-items: center; gap: 0; flex-wrap: nowrap; }
/* 统一筛选输入框宽度，避免参差不齐 */
.lg-filter-input { width: 140px !important; }
.lg-filter-input :deep(.el-input__wrapper) { width: 100%; }
/* el-input-number 默认居中，统一改为左对齐 */
.lg-filter-input :deep(.el-input__inner) { text-align: left; }
/* 统一 label 宽度，保证上下两行对齐 */
.filter-bar :deep(.el-form-item__label) {
  width: 72px !important;
  text-align: right;
  justify-content: flex-end;
  padding-right: 8px;
  box-sizing: border-box;
}
/* 操作按钮区域：靠右对齐 */
.filter-actions {
  margin-left: auto;
}
/* 展开/收起按钮缩小 */
.filter-toggle-btn {
  font-size: 12px !important;
}
.filter-toggle-btn :deep(.el-icon) {
  font-size: 12px;
}
.filter-actions :deep(.el-form-item__content) {
  display: flex;
  align-items: center;
  gap: 8px;
}

.lg-toolbar {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 6px 12px;
  border-bottom: 1px solid #ebeef5;
  background: #fafafa;
}
.lg-stats { color: #909399; font-size: 13px; }

.lg-page {
  padding: 8px 12px;
  border-top: 1px solid #ebeef5;
  justify-content: flex-end;
}

.m-tag {
  font-size: 10px;
  font-weight: 700;
  padding: 1px 5px;
  border-radius: 3px;
  color: #fff;
}
.m-get { background: #67c23a; }
.m-post { background: #409eff; }
.m-put { background: #e6a23c; }
.m-delete { background: #f56c6c; }
.m-patch { background: #909399; }
.m-head, .m-options { background: #606266; }

/* 规则字段 label 旁的问号图标 + tooltip 文案 */
.lg-stub {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
}
.lg-stub-id {
  flex-shrink: 0;
  padding: 0 6px;
  border-radius: 4px;
  background: #ecf5ff;
  color: #409eff;
  font-family: var(--el-font-family-mono, monospace);
  font-weight: 600;
}
.lg-stub-name {
  color: #303133;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.lg-stub-empty {
  color: #c0c4cc;
}
.lg-api-name {
  font-size: 12px;
  color: #303133;
}
.lg-back-row {
  display: flex;
  align-items: center;
  gap: 8px;
}
.lg-title {
  font-size: 14px;
  font-weight: 600;
  color: #303133;
}
.lg-cd-arrow {
  margin-left: 4px;
  font-size: 12px;
}
</style>
