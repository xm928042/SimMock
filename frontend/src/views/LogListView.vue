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
          <!-- 折叠开关搬到这里（2026-10-09）：它是**整个筛选区**的显隐开关，
               不是哪个筛选字段的动作，放在字段栅格里语义不对，而且占掉一个格子。
               标题行本来只有标题，左侧这块空位正好用它。 -->
          <el-button link type="primary" class="lg-filter-toggle" @click="filterExpanded = !filterExpanded">
            <span>{{ filterExpanded ? '收起筛选' : '展开筛选' }}</span>
            <el-icon><component :is="filterExpanded ? ArrowUp : ArrowDown" /></el-icon>
          </el-button>
        </div>
      </div>
      <el-form :inline="true" :model="filter" class="filter-bar" label-width="72px">
        <div class="filter-wrap">
          <!-- 默认排：命中状态 / 接口名称 / 路径。三条刚好在常见窗口下占满一行，
               定位日志最常用；其余（状态码、方法、接口 ID、模板 ID）收进「展开」 -->
          <el-form-item label="命中状态">
            <el-select v-model="hitStatus" placeholder="全部" clearable class="lg-filter-input">
              <el-option label="命中" value="matched" />
              <el-option label="未命中" value="unmatched" />
            </el-select>
          </el-form-item>
          <el-form-item label="接口名称">
            <el-input v-model="filter.api_name" placeholder="如 订单" class="lg-filter-input" />
          </el-form-item>
          <el-form-item label="路径">
            <el-input v-model="filter.path" placeholder="如 /orders" class="lg-filter-input" />
          </el-form-item>
          <el-form-item v-show="filterExpanded" label="状态">
            <el-input-number v-model="filter.status" :min="100" :max="599" :controls="false" class="lg-filter-input" placeholder="如 404" />
          </el-form-item>
          <el-form-item v-show="filterExpanded" label="方法">
            <el-select v-model="filter.method" placeholder="全部" clearable class="lg-filter-input">
              <el-option v-for="m in METHODS" :key="m" :label="m" :value="m" />
            </el-select>
          </el-form-item>
          <el-form-item v-show="filterExpanded" label="接口 ID">
            <el-input-number v-model="filter.api_id" :min="1" :controls="false" class="lg-filter-input" placeholder="请输入" />
          </el-form-item>
          <el-form-item v-show="filterExpanded" label="模板 ID">
            <el-input-number v-model="filter.example_id" :min="1" :controls="false" class="lg-filter-input" placeholder="请输入" />
          </el-form-item>
          <el-form-item class="filter-actions">
            <el-button type="primary" :loading="loading" @click="onSearch">
              <el-icon><search /></el-icon><span>查询</span>
            </el-button>
            <el-button @click="onReset">
              <el-icon><refresh-left /></el-icon><span>重置</span>
            </el-button>
          </el-form-item>
        </div>
      </el-form>
    </header>

    <div class="lg-toolbar">
      <!-- 总数不在这里报：分页器 layout 里的 total 已经显示「共 N 条」
           （实测工具栏与分页器同时显示同一个 69），重复一遍只会挤占按钮行 -->
      <span class="lg-stats">已选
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
      <!-- 行号列：用 makeRowIndex 让服务端分页下的行号跨页连续（否则每页从 1 重来）。
           列宽 96px 理由见 UserManagementView 主表 # 列注释。 -->
      <el-table-column type="index" label="#" width="96" :index="rowIndex" />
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
      <el-table-column label="命中响应模板" min-width="150" show-overflow-tooltip>
        <template #default="{ row }">
          <span v-if="row.example_id && row.api_id" class="lg-stub">
            <span class="lg-stub-id">#{{ row.example_id }}</span>
            <span v-if="row.example_name" class="lg-stub-name">{{ row.example_name }}</span>
            <el-tooltip content="查看响应模板" placement="top">
              <el-button
                link
                type="primary"
                size="small"
                class="lg-stub-go"
                @click.stop="goExample(row)"
              ><el-icon><TopRight /></el-icon></el-button>
            </el-tooltip>
          </span>
          <span v-else-if="row.example_id" class="lg-stub">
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
        <!-- 行号列：本表不分页，页内下标即全局行号，无需 :index。
             列宽 96px 理由见本文件上方主表。 -->
        <el-table-column type="index" label="#" width="96" />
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
import { ArrowDown, ArrowUp, Delete, Download, RefreshLeft, Search, TopRight } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import {
    clearLogs,
    cleanExpiredLogs,
    exportLogs,
    getLogDetail,
  listLogs,
  type LogBrief,
  type LogDetail,
  type LogFilter,
} from '@/api/logs'
import LogDetailDrawer from '@/components/workbench/LogDetailDrawer.vue'
import { formatTime } from '@/utils/datetime'
import { makeRowIndex } from '@/utils/rowIndex'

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
const detail = ref<LogDetail | null>(null)
const detailOpen = ref(false)
const filterExpanded = ref(false)

/** # 列行号：把 el-table 的页内下标换算成跨页连续的全局行号（本表分页状态在 filter 上） */
const rowIndex = makeRowIndex(
  () => filter.page,
  () => filter.page_size,
)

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

/** 收在「展开」里的筛选字段：默认不可见 */
const COLLAPSED_KEYS = ['status', 'method', 'api_id', 'example_id'] as const

/**
 * 折叠区带值时自动撑开「展开」。
 * 状态码这类条件已挪进折叠区，若带着 ?status=404 打开页面却看不到条件，
 * 用户会以为列表莫名变空——所以从 URL 恢复后只要折叠区有值就自动展开。
 */
function autoExpandIfHiddenFilter() {
  const has = COLLAPSED_KEYS.some((k) => {
    const v = filter[k]
    return v !== undefined && v !== null && v !== ('' as unknown)
  })
  if (has) filterExpanded.value = true
}

onMounted(() => {
  restoreFromQuery()
  autoExpandIfHiddenFilter()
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

/** 跳到命中模板：打开对应接口详情并选中该模板（止冒泡，避免同时打开详情抽屉） */
function goExample(row: LogBrief) {
  if (!row.api_id || !row.example_id || !projectId.value) return
  router.push({
    name: 'workbench-api',
    params: { id: projectId.value, apiId: row.api_id },
    query: { exampleId: String(row.example_id) },
  })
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

/* 行距/列距交给 grid 的 row-gap / column-gap，item 自身 margin 必须清零，
   否则会与 gap 叠加把列挤窄（原来 16px margin 再叠 16px 间距就是右侧空档的来源） */
.filter-bar :deep(.el-form-item) { margin-bottom: 0; margin-right: 0; }
.filter-bar { display: block; }
/* 条件区用 grid，而不是 flex-wrap + 每项定宽硬凑：
   - 列宽按容器均分（1fr），右侧不再留空档，输入框随列一起变宽吃满空间；
   - 同一列在各行宽度天然一致，不必再依赖"每项定宽 258"这种巧合式对齐；
   - auto-fit 让列数随宽度增减：容器 496px 以下 1 列、752 以下 2 列、1008 以下 3 列……
     最小轨宽必须 ≥ 240（= label 72 + 输入 170），否则列数会多出一档、输入框被压回 140px
     左右（实测 667px 容器下 min 200 会排成 3 列 × 140px，比 2 列 × 254px 难看得多）；
     定死 240 也顺带保证输入框在任何宽度下都不窄于原来的 170px；
   - min(240px, 100%) 兜底：容器比 240 还窄时轨宽收缩到 100%，不横向溢出。
     仅 1 列的窄容器（<496px）下输入框会拉满整行，那是常规竖排表单形态，可接受。
   末行只剩一个条件时 grid 只占第一列、右侧留空——这正是要的（不让单个输入框拉满整行） */
.filter-wrap {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(240px, 100%), 1fr));
  column-gap: 16px;
  row-gap: 4px;
  align-items: center;
}
/* 输入框吃掉列内剩余宽度（label 固定 72px），列宽变化时输入框跟着伸缩 */
.lg-filter-input { width: 100% !important; }
/* 「查询/重置/展开」参与栅格流，与筛选条件同排排布。
   原来是 `grid-column: 1 / -1` 独占一整行 + 「展开」margin-left:auto 甩到最右，
   于是在 667px 容器下量到：重置结束于 x=520、展开却在 x=903，中间 383px 空洞 ——
   看上去就是「按钮掉到下一行、孤零零一个展开挂在右边」（实测 1000px 视口）。
   现在它只是普通栅格项：
   - 容器 1250px（4 列）→ 3 个条件 + 动作区正好排满第一行；
   - 容器 667px（2 列 × 325px）→ 动作区落进第二行第二列，296px 内容放得下；
   - 仅 1 列的窄容器放不下时，靠下面 content 的 wrap + min-width:0 兜住，
     不会横向溢出。 */
.filter-actions { min-width: 0; }
/* 统一三种控件的内框几何：EP 默认 el-input(1px 11px) / el-select(4px 12px) /
   el-input-number(1px 15px) 各不相同，外框虽对齐但框内文字起始分别在 11/12/15px，
   同一行扫过去明显参差。这里按 el-input 的规格统一，min-height 也一起钉死 32px */
.lg-filter-input :deep(.el-input__wrapper),
.lg-filter-input :deep(.el-select__wrapper) {
  width: 100%;
  padding: 1px 11px;
  min-height: 32px;
  box-sizing: border-box;
}
/* el-input-number 默认居中（is-center），与 el-input/el-select 的左对齐不一致，统一为左。
   本规则(.lg-filter-input[data-v-x] .el-input__inner)与 EP 的
   .el-input.is-center .el-input__inner 特异度相同(0,3,0)，只能靠样式表先后顺序取胜——
   dev 与 prod 打包顺序不保证一致，故加 !important 断掉这个隐患 */
.lg-filter-input :deep(.el-input__inner) { text-align: left !important; }
/* 统一 label 宽度，保证各行对齐 */
.filter-bar :deep(.el-form-item__label) {
  width: 72px !important;
  text-align: right;
  justify-content: flex-end;
  padding-right: 8px;
  box-sizing: border-box;
}
/* 操作按钮组独占一整行：grid-column 1 / -1 跨满所有列，且它在 DOM 里排最后
   → 查询/重置必然落在全部条件之下，任意宽度都成立。
   之前那套 flex basis:100% + order/margin-left:auto 靠 auto margin 甩到行尾，
   一旦同一行还有条件（宽屏 600~1600px 都会发生）按钮就与条件同行、
   中间留 700~800px 空白，看起来像属于上一行 */
.filter-actions {
  box-sizing: border-box;
}
.filter-actions :deep(.el-form-item__content) {
  flex: 1;
  /* 动作区不再独占整行，所在栅格列可能只有一轨宽（窄容器下 240px）。
     wrap 在那里兜底：宽容器下本来就不折，只有真的放不下时按钮才落到组内下一行
     —— 是收在动作区内部，不是把按钮甩到别处去，也不会横向溢出。 */
  flex-wrap: wrap;
  align-items: center;
  gap: 12px; /* 按钮间距只走 gap，不叠加 EP 相邻边距 */
  /* 空标签位 72px：动作项没有 label，若从列左边界起排，按钮会比同一列上方的
     「状态」输入框左边缘往左突出约一截，跟标签文字也对不齐（实测截图里就是这样）。
     补齐这 72px 后，按钮与所有输入框共享同一条起始边，一列看下来成一条直线。
     代价是最窄轨（240px）下内容 72+84+12+84=252 > 240 会折行 —— 见下面的注释。 */
  padding-left: 72px;
  box-sizing: border-box;
}
/* 查询/重置**吃满**可用宽度，不定宽。
   定宽是错的：可用宽度 = 列宽 - 72(对齐位)，而列宽随窗口变。实测同一份代码
   在我模拟的窄容器里列宽 241px（按钮只能 74px，看着偏小），在你窗口里列宽
   约 329px（同样 74px 就更显得小、且两键合计 160px 比上方输入框 169px 窄一截 ——
   左边缘齐了右边缘差 9px，眼睛就读成「没对齐」）。
   改成 flex 均分：两键 + 12px gap 正好铺满与输入框同宽的内容区，
   左右边缘同时对齐，宽度还随窗口自适应。
     窄容器（内容 169px）→ 每枚约 78px，仍不折行
     你的窗口（内容约 257px）→ 每枚约 122px，与输入框同量级
   min-width 48px = 图标 14 + 文字 28 + 按钮自身间距，保证任何宽度都不裁字；
   max-width 160px 防止超宽屏上被拉成一条荒谬的长条。 */
.filter-actions :deep(.el-button) {
  flex: 1 1 0;
  min-width: 48px;
  max-width: 160px;
  padding-left: 0;
  padding-right: 0;
}
.filter-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}
/* 折叠开关已搬到标题旁（.lg-filter-toggle），这里只留样式 */
.lg-filter-toggle {
  font-size: 12px !important;
  padding: 0 !important;
  height: auto;
}
.lg-filter-toggle :deep(.el-icon) {
  font-size: 12px;
}
.lg-toolbar {
  display: flex;
  align-items: center;
  /* 允许换行而不是横向溢出：容器变窄时（侧栏占位、窗口缩小）按钮组整体
     折到下一行，仍旧是左对齐的一条，不会把「导出」顶出可视区。
     row-gap 给折行后的行距，避免两行贴在一起 */
  flex-wrap: wrap;
  column-gap: 12px;
  row-gap: 6px;
  padding: 6px 12px;
  border-bottom: 1px solid #ebeef5;
  background: #fafafa;
}
.lg-stats { color: #909399; font-size: 13px; }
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
/* 模板列查看按钮：紧凑，不撑行高 */
.lg-stub-go {
  padding: 0;
  min-height: 0;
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
  /* 与全局 `.page-title` 对齐（对抗审计 D 项实测：字号已对齐到 14px，
     但色值 #303133 与 line-height 仍各说各话，并排时标题基线差 ~9px）。
     #303133 是 Element Plus 的默认正文色、硬编码；改用项目 token 后
     两页同源 —— 方向是「让硬编码的迁就 token 的」，不是反过来：
     token 是这个仓的颜色真源（theme.css:21）。 */
  font-size: 14px;
  font-weight: 600;
  color: var(--mp-color-text-primary);
  line-height: 1.2;
}
.lg-cd-arrow {
  margin-left: 4px;
  font-size: 12px;
}
</style>
