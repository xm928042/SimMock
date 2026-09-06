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
          <span class="lg-title">调用日志</span>
        </div>
      </div>
      <el-form :inline="true" :model="filter" class="filter-bar" label-width="72px">
        <div class="filter-row">
          <el-form-item label="命中状态">
            <el-select v-model="hitStatus" placeholder="全部" clearable class="lg-filter-input">
              <el-option label="命中" value="matched" />
              <el-option label="未命中" value="unmatched" />
            </el-select>
          </el-form-item>
          <el-form-item label="状态">
            <el-input-number v-model="filter.status" :min="100" :max="599" :controls="false" class="lg-filter-input" placeholder="如 404" />
          </el-form-item>
          <el-form-item label="路径包含">
            <el-input v-model="filter.path" placeholder="如 /orders" class="lg-filter-input" />
          </el-form-item>
          <el-form-item label="接口名称">
            <el-input v-model="filter.api_name" placeholder="如 订单" class="lg-filter-input" />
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
          <el-form-item label="方法">
            <el-select v-model="filter.method" placeholder="全部" clearable class="lg-filter-input">
              <el-option v-for="m in METHODS" :key="m" :label="m" :value="m" />
            </el-select>
          </el-form-item>
          <el-form-item label="接口 ID">
            <el-input-number v-model="filter.api_id" :min="1" :controls="false" class="lg-filter-input" placeholder="请输入" />
          </el-form-item>
          <el-form-item label="模板 ID">
            <el-input-number v-model="filter.example_id" :min="1" :controls="false" class="lg-filter-input" placeholder="请输入" />
          </el-form-item>
        </div>
      </el-form>
    </header>

    <!-- REQ-027：迷你看板（与当前项目全量日志联动，不随筛选变） -->
    <section v-if="stats" class="lg-dash">
      <div class="lg-dash-cards">
        <div class="lg-card"><span class="lg-card-v">{{ stats.total }}</span><span class="lg-card-k">总请求</span></div>
        <div class="lg-card"><span class="lg-card-v">{{ hitRate }}%</span><span class="lg-card-k">命中率</span></div>
        <div class="lg-card"><span class="lg-card-v">{{ stats.avg_latency_ms }}ms</span><span class="lg-card-k">平均耗时</span></div>
        <div class="lg-card"><span class="lg-card-v">{{ stats.status_2xx }}/{{ stats.status_4xx }}/{{ stats.status_5xx }}</span><span class="lg-card-k">2xx/4xx/5xx</span></div>
      </div>
      <div class="lg-dash-lists">
        <div v-if="stats.top_slow.length" class="lg-dash-list">
          <div class="lg-dash-title">最慢 Top{{ stats.top_slow.length }}</div>
          <div
            v-for="t in stats.top_slow"
            :key="t.path"
            class="lg-dash-row"
            @click="jumpToPath(t.path)"
          >
            <span class="lg-dash-path">{{ t.path }}</span>
            <span class="lg-dash-num">{{ t.latency_ms }}ms</span>
          </div>
        </div>
        <div v-if="stats.top_miss.length" class="lg-dash-list">
          <div class="lg-dash-title">未命中 Top{{ stats.top_miss.length }}</div>
          <div
            v-for="t in stats.top_miss"
            :key="t.path"
            class="lg-dash-row"
            @click="jumpToPath(t.path)"
          >
            <span class="lg-dash-path">{{ t.path }}</span>
            <span class="lg-dash-num">×{{ t.count }}</span>
          </div>
        </div>
      </div>
    </section>

    <div class="lg-toolbar">
      <span class="lg-stats">共 {{ total }} 条</span>      <span class="lg-stats">已选
        <el-button
          link
          type="primary"
          size="small"
          :disabled="selectedCount === 0"
          @click="selectedVisible = true"
        >{{ selectedCount }}</el-button>
        条</span>
      <el-button
        link
        type="primary"
        size="small"
        :disabled="selectedCount === 0"
        @click="clearSelection"
      >清空</el-button>
      <el-button
        type="danger"
        plain
        size="small"
        :disabled="selectedCount === 0"
        @click="onDeleteSelected"
      >
        <el-icon><delete /></el-icon><span>删除选中({{ selectedCount }})</span>
      </el-button>
      <el-dropdown trigger="click" @command="onClearCommand">
        <el-button type="danger" plain size="small">
          <el-icon><delete /></el-icon><span>清理</span><el-icon class="lg-cd-arrow"><arrow-down /></el-icon>
        </el-button>
        <template #dropdown>
          <el-dropdown-menu>
            <el-dropdown-item command="expired">清理过期日志（按保留期）</el-dropdown-item>
            <el-dropdown-item command="filtered">按当前筛选清理</el-dropdown-item>
            <el-dropdown-item command="all" divided>清空全部日志</el-dropdown-item>
          </el-dropdown-menu>
        </template>
      </el-dropdown>
      <el-dropdown trigger="click" @command="onExportCommand">
        <el-button plain size="small" :loading="exporting">
          <el-icon><download /></el-icon><span>导出</span><el-icon class="lg-cd-arrow"><arrow-down /></el-icon>
        </el-button>
        <template #dropdown>
          <el-dropdown-menu>
            <el-dropdown-item command="csv">按当前筛选导出 CSV</el-dropdown-item>
            <el-dropdown-item command="json">按当前筛选导出 JSON</el-dropdown-item>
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
      <el-table-column type="selection" width="44" :selectable="() => true" :reserve-selection="true" />
      <el-table-column type="index" label="#" width="44" />
      <el-table-column prop="request_method" label="方法" width="76">
        <template #default="{ row }">
          <span :class="['m-tag', `m-${row.request_method.toLowerCase()}`]">
            {{ row.request_method }}
          </span>
        </template>
      </el-table-column>
      <el-table-column prop="request_path" label="路径" min-width="150" show-overflow-tooltip>
        <template #default="{ row }">
          <span>{{ row.request_path }}</span>
        </template>
      </el-table-column>
      <el-table-column prop="api_name" label="接口名称" min-width="110" show-overflow-tooltip>
        <template #default="{ row }">
          <span v-if="row.api_name" class="lg-api-name">{{ row.api_name }}</span>
          <span v-else class="lg-stub-empty">-</span>
        </template>
      </el-table-column>
      <el-table-column prop="response_status" label="状态" width="72">
        <template #default="{ row }">
          <el-tag :type="row.response_status >= 500 ? 'danger' : row.response_status >= 400 ? 'warning' : 'success'" size="small">
            {{ row.response_status }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="是否命中" width="84">
        <template #default="{ row }">
          <el-tag v-if="row.api_id" size="small" type="success" effect="plain">命中</el-tag>
          <el-tag v-else size="small" type="warning" effect="plain">未命中</el-tag>
        </template>
      </el-table-column>
      <el-table-column label="命中响应模板" min-width="130" show-overflow-tooltip>
        <template #default="{ row }">
          <span v-if="row.example_id" class="lg-stub">
            <span class="lg-stub-id">#{{ row.example_id }}</span>
            <span v-if="row.example_name" class="lg-stub-name">{{ row.example_name }}</span>
          </span>
          <span v-else class="lg-stub-empty">—</span>
        </template>
      </el-table-column>
        <el-table-column label="耗时(ms)" width="110">
          <template #default="{ row }">
            <el-tooltip
              :content="`渲染 ${row.latency_ms ?? '-'} + 延迟 ${row.delay_ms ?? 0}`"
              placement="top"
            >
              <span>{{ row.total_ms ?? row.latency_ms }}</span>
            </el-tooltip>
          </template>
        </el-table-column>
      <el-table-column prop="client_ip" label="客户端" width="120">
        <template #default="{ row }">
          <span>{{ row.client_ip }}</span>
        </template>
      </el-table-column>
      <el-table-column prop="created_at" label="时间" width="160">
        <template #default="{ row }">
          <span class="lg-time" :title="row.created_at">{{ formatTime(row.created_at) }}</span>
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

    <log-detail-drawer v-model:visible="detailOpen" :detail="detail" :project-id="projectId" />

    <!-- 已选清单：点“已选 N 条”查看，可逐个取消勾选 -->
    <el-dialog v-model="selectedVisible" title="已选日志" width="920px">
      <el-table :data="selectedList" empty-text="暂无已选" max-height="360">
        <el-table-column type="index" label="#" width="44" />
        <el-table-column prop="request_method" label="方法" width="76" />
        <el-table-column prop="api_name" label="接口名称" min-width="110" show-overflow-tooltip>
          <template #default="{ row }">
            {{ row.api_name || '—' }}
          </template>
        </el-table-column>
        <el-table-column prop="request_path" label="路径" min-width="150" show-overflow-tooltip />
        <el-table-column prop="example_name" label="命中模板" min-width="120" show-overflow-tooltip>
          <template #default="{ row }">
            {{ row.example_name || '—' }}
          </template>
        </el-table-column>
        <el-table-column prop="response_status" label="状态" width="72" />
        <el-table-column prop="created_at" label="时间" width="160">
          <template #default="{ row }">
            <span class="lg-time" :title="row.created_at">{{ formatTime(row.created_at) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="80" align="right">
          <template #default="{ row }">
            <el-button link type="danger" size="small" @click="unselectLog(row.id)">移除</el-button>
          </template>
        </el-table-column>
      </el-table>
      <template #footer>
        <el-button @click="clearSelection">清空</el-button>
        <el-button type="primary" @click="selectedVisible = false">关闭</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ArrowDown, ArrowUp, Delete, Download, RefreshLeft, Search } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import {
    clearLogs,
    cleanExpiredLogs,
    exportLogs,
    getLogDetail,
    getLogStats,
  listLogs,
  type LogBrief,
  type LogDetail,
  type LogStats,
  type LogFilter,
} from '@/api/logs'
import LogDetailDrawer from '@/components/workbench/LogDetailDrawer.vue'
import { formatTime } from '@/utils/datetime'

const METHODS = ['GET', 'POST', 'PUT', 'DELETE', 'PATCH', 'HEAD', 'OPTIONS']

const hitStatus = ref<'matched' | 'unmatched' | ''>('')

const route = useRoute()
const router = useRouter()
// 项目 id 跟着路由参数走，切项目时 watch 会重新触发 load。
// 之前直接 ``Number(route.params.id)`` 一次取值，路由变化时 projectId 不变，
// 会出现进了 B 项目还在拉 A 项目日志的诡异问题。
const projectId = computed(() => Number(route.params.id))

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
/** REQ-027 看板数据（项目全量，不随列表筛选变；列表 load 时顺带刷新） */
const stats = ref<LogStats | null>(null)
const hitRate = computed(() => {
  const t = stats.value?.total || 0
  if (!t) return 0
  return Math.round(((stats.value?.matched_count || 0) / t) * 100)
})
/** 点 Top 行：按路径筛选并查询（走 onSearch，同步进 URL） */
function jumpToPath(path: string) {
  filter.path = path
  onSearch()
}
const detail = ref<LogDetail | null>(null)
const detailOpen = ref(false)
const filterExpanded = ref(false)

/** REQ-024：从 URL 恢复筛选（分享链接可复现） */
function restoreFromQuery() {
  const q = route.query as Record<string, string>
  if (q.method) filter.method = q.method
  if (q.status) filter.status = Number(q.status) || undefined
  if (q.path) filter.path = q.path
  if (q.api_name) filter.api_name = q.api_name
  if (q.api_id) filter.api_id = Number(q.api_id) || undefined
  if (q.example_id) filter.example_id = Number(q.example_id) || undefined
  if (q.matched_rule) filter.matched_rule = q.matched_rule
  if (q.unmatched_only) filter.unmatched_only = q.unmatched_only === 'true'
  if (q.hit === 'matched' || q.hit === 'unmatched') hitStatus.value = q.hit
}

onMounted(() => {
  restoreFromQuery()
  load()
})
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
    try {
      const { data: st } = await getLogStats(projectId.value)
      stats.value = st
    } catch { /* 看板失败不挡列表 */ }
    // 用本页新鲜数据刷新缓存里的同 id 记录
    for (const r of rows.value) {
      if (selectedMap.value.has(r.id)) selectedMap.value.set(r.id, r)
    }
    // 按缓存回显本页勾选（双向同步）
    await nextTick()
    if (tableRef.value?.toggleRowSelection) {
      for (const r of rows.value) {
        tableRef.value.toggleRowSelection(r, selectedMap.value.has(r.id))
      }
    }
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
  // REQ-024：筛选进 URL，分享可复现
  const q: Record<string, string> = {}
  const params = buildParams() as Record<string, unknown>
  for (const [k, v] of Object.entries(params)) {
    if (k === 'page' || k === 'page_size') continue
    if (v !== undefined && v !== null && v !== '') q[k] = String(v)
  }
  if (hitStatus.value) q.hit = hitStatus.value
  router.replace({ query: q }).catch(() => {})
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
  router.replace({ query: {} }).catch(() => {})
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
/** 跨页勾选缓存（翻页/重查不丢），存整行以便已选清单展示 */
const selectedMap = ref(new Map<number, LogBrief>())
const selectedCount = computed(() => selectedMap.value.size)
const selectedList = computed(() => [...selectedMap.value.values()])
const selectedVisible = ref(false)

/** 合并本页勾选变化进缓存：本页出现但未选中的剔除，选中的并入 */
function onSelectionChange(pageRows: LogBrief[]) {
  const pageIds = new Set(rows.value.map((r) => r.id))
  const checked = new Set(pageRows.map((r) => r.id))
  for (const r of rows.value) {
    if (checked.has(r.id)) selectedMap.value.set(r.id, r)
    else selectedMap.value.delete(r.id)
  }
  for (const r of pageRows) {
    if (!pageIds.has(r.id)) selectedMap.value.set(r.id, r)
  }
}
function clearSelection() {
  selectedMap.value.clear()
  tableRef.value?.clearSelection?.()
}
/** 已选清单里逐个取消勾选 */
function unselectLog(id: number) {
  selectedMap.value.delete(id)
  const row = rows.value.find((r) => r.id === id)
  if (row) tableRef.value?.toggleRowSelection(row, false)
}

/**
 * 删除勾选的日志。
 * 直接调后端 DELETE /projects/{id}/logs?ids=... 走"按 id 删除"分支，
 * 忽略当前筛选条件，防止勾选的行不在筛选范围内被误漏。
 */
async function onDeleteSelected() {
  if (selectedMap.value.size === 0) return
  try {
    await ElMessageBox.confirm(
      `确认删除选中的 ${selectedMap.value.size} 条日志？此操作不可恢复`,
      '删除选中日志',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  const { data } = await clearLogs(projectId.value, undefined, [...selectedMap.value.keys()])
  ElMessage.success(`已删除 ${data.deleted} 条日志`)
  clearSelection()
  await load()
}

/**
 * 下拉「导出」：按当前筛选导出 CSV/JSON（后端上限 2 万条），浏览器直接下载。
 */
const exporting = ref(false)
async function onExportCommand(cmd: 'csv' | 'json') {
  exporting.value = true
  try {
    const res = await exportLogs(projectId.value, buildParams(), cmd)
    const blob = new Blob([res.data], {
      type: cmd === 'csv' ? 'text/csv;charset=utf-8' : 'application/json',
    })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `logs-${projectId.value}.${cmd}`
    a.click()
    URL.revokeObjectURL(url)
    ElMessage.success('导出已开始下载')
  } catch {
    /* 拦截器已提示 */
  } finally {
    exporting.value = false
  }
}

/**
 * 下拉「清理」两个动作：
 * - filtered：按当前筛选条件删（含 method/status/path/rule/since/until）
 * - all：删除本项目全部日志（更严格的二次确认）
 */
async function onClearCommand(cmd: 'filtered' | 'all' | 'expired') {
  if (cmd === 'expired') {
    try {
      const { data } = await cleanExpiredLogs(projectId.value)
      ElMessage.success(`已清理 ${data.deleted} 条过期日志`)
      await load()
    } catch {
      /* 未设保留期 400 由拦截器提示 */
    }
    return
  }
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
    clearSelection()
    await load()
    return
  }
  // 全部清空：不带任何筛选也不带 ids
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
  clearSelection()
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
/* 筛选区分两行：第一行状态/路径/接口名称 + 操作按钮（定宽刚好一行，无换行变形）；
   第二行（展开区）方法/接口 ID/模板 ID/命中状态 */
.filter-bar { display: flex; flex-direction: column; gap: 0; }
/* 行内允许换行（窄屏 inputs 先换行）；按钮组见下，整体行动不拆散 */
.filter-row { display: flex; align-items: center; gap: 0; flex-wrap: wrap; }
/* 每列定宽不定伸：label 72 + 输入 170 + 间距 16 = 258，两行严格对成四列（操作组除外） */
.filter-row > .el-form-item:not(.filter-actions) { flex: none; }
/* 统一筛选输入框宽度，避免参差不齐 */
.lg-filter-input { width: 170px !important; }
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
/* 操作按钮组：占满行内剩余宽度——查询/重置加宽后起点仍与"命中状态"字段名对齐，
   收起推到最右白边；组内永不拆散，窄屏时整组掉到下一行 */
.filter-actions {
  margin-left: 0;
  flex: 1;
  min-width: 0;
}
.filter-actions :deep(.el-form-item__content) {
  flex: 1;
  flex-wrap: nowrap;
  align-items: center;
  gap: 12px; /* 按钮间距只走 gap，不叠加 EP 相邻边距 */
  padding-left: 0;
  box-sizing: border-box;
}
/* 查询/重置定宽：115 + 12 + 115 = 242px，与下方"命中状态"整列（72 label + 170 输入）左右平齐 */
.filter-actions :deep(.el-button:not(.filter-toggle-btn)) {
  width: 115px;
  padding-left: 0;
  padding-right: 0;
}
.filter-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}
/* 收起推到最右白边 */
.filter-actions :deep(.filter-toggle-btn) {
  margin-left: auto;
}
/* 展开/收起按钮缩小 */
.filter-toggle-btn {
  font-size: 12px !important;
}
.filter-toggle-btn :deep(.el-icon) {
  font-size: 12px;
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
/* REQ-027 迷你看板 */
.lg-dash { margin-bottom: 12px; }
.lg-dash-cards { display: flex; gap: 10px; flex-wrap: wrap; margin-bottom: 10px; }
.lg-card {
  display: flex;
  flex-direction: column;
  min-width: 110px;
  padding: 8px 14px;
  background: #fff;
  border: 1px solid #ebeef5;
  border-radius: 8px;
}
.lg-card-v { font-size: 17px; font-weight: 700; color: #303133; }
.lg-card-k { font-size: 12px; color: #909399; }
.lg-dash-lists { display: flex; gap: 10px; flex-wrap: wrap; }
.lg-dash-list {
  flex: 1 1 260px;
  max-width: 420px;
  background: #fff;
  border: 1px solid #ebeef5;
  border-radius: 8px;
  padding: 8px 12px;
}
.lg-dash-title { font-size: 12px; font-weight: 600; color: #606266; margin-bottom: 4px; }
.lg-dash-row {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  font-size: 12px;
  padding: 3px 0;
  cursor: pointer;
}
.lg-dash-row:hover .lg-dash-path { color: #409eff; }
.lg-dash-path {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: #606266;
}
.lg-dash-num { flex-shrink: 0; color: #909399; font-variant-numeric: tabular-nums; }
/* 时间单行显示，不在日期空格处折行 */
.lg-time {
  white-space: nowrap;
  font-size: 12.5px;
  color: var(--el-text-color-regular);
  font-variant-numeric: tabular-nums;
}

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
