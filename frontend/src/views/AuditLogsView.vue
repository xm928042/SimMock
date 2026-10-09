<!--
  审计日志聚合视图 — 顶部「审计」菜单
  显示当前用户能访问的所有项目的变更记录（owner / member / public）。
-->
<template>
  <app-shell>
    <header class="page-header">
      <div>
        <h1 class="page-title">审计日志</h1>
        <p class="page-subtitle">查看你能访问的项目的配置变更记录</p>
      </div>
    </header>

    <section class="surface">
      <div class="toolbar">
        <el-select
          v-model="filters.project_id"
          placeholder="项目"
          clearable
          filterable
          style="width: 200px"
        >
          <el-option
            v-for="p in projects"
            :key="p.id"
            :label="`${p.name} (${p.code})`"
            :value="p.id"
          />
        </el-select>
        <el-select
          v-model="filters.resource_type"
          placeholder="资源类型"
          clearable
          style="width: 140px"
        >
          <el-option label="项目" value="project" />
          <el-option label="API" value="api" />
          <el-option label="响应模板" value="example" />
          <el-option label="目录" value="directory" />
          <el-option label="成员" value="member" />
        </el-select>
        <el-select
          v-model="filters.action"
          placeholder="操作类型"
          clearable
          style="width: 120px"
        >
          <el-option label="创建" value="create" />
          <el-option label="修改" value="update" />
          <el-option label="删除" value="delete" />
          <el-option label="接管" value="takeover" />
        </el-select>
        <el-date-picker
          v-model="timeRange"
          type="datetimerange"
          range-separator="至"
          start-placeholder="开始"
          end-placeholder="结束"
          format="YYYY-MM-DD HH:mm"
          value-format="YYYY-MM-DDTHH:mm:ss"
          clearable
          style="width: 340px"
        />
        <el-input
          v-model="filters.keyword"
          placeholder="关键字（资源名/快照）"
          clearable
          style="width: 200px"
          @keyup.enter="onQuery"
        />
        <el-button type="primary" :icon="Search" :loading="loading" @click="onQuery">查询</el-button>
        <el-button :icon="Download" :loading="exporting" @click="onExport">导出</el-button>
        <el-button :loading="cleaning" @click="onCleanExpired">清理过期</el-button>
      </div>

      <el-table
        v-loading="loading"
        :data="logs"
        stripe
        empty-text="暂无变更记录"
        class="audit-table"
      >
        <el-table-column type="expand" width="44">
          <template #default="{ row }">
            <div class="audit-expand">
              <audit-diff :before="row.snapshot_before" :after="row.snapshot_after" />
            </div>
          </template>
        </el-table-column>
        <!-- 行号列：用 makeRowIndex 让服务端分页下的行号跨页连续（否则每页从 1 重来）。
             列宽 96px 理由见 UserManagementView 主表 # 列注释。 -->
        <el-table-column type="index" label="#" width="96" :index="rowIndex" />
        <el-table-column label="操作人" width="110">
          <template #default="{ row }">
            <span class="audit-user">{{ row.username }}</span>
          </template>
        </el-table-column>
        <el-table-column label="项目" min-width="120">
          <template #default="{ row }">
            <span class="audit-project">
              {{ projectNameOf(row.project_id) || '—' }}
            </span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="90">
          <template #default="{ row }">
            <el-tag
              :type="actionTagType(row.action)"
              size="small"
              effect="light"
            >
              {{ actionLabel(row.action) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="资源" min-width="240">
          <template #default="{ row }">
            <div class="audit-resource-cell">
              <span class="audit-resource">
                <span class="audit-resource-type">{{ resourceTypeLabel(row.resource_type) }}</span>
                <span class="audit-resource-name">{{ row.resource_name || '—' }}</span>
              </span>
              <span v-if="changeSummary(row)" class="audit-change-summary">
                {{ changeSummary(row) }}
              </span>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="时间" width="190">
          <template #default="{ row }">
            <span class="audit-time" :title="row.created_at">{{ formatTime(row.created_at) }}</span>
          </template>
        </el-table-column>
          <el-table-column label="操作" width="100" align="right">
            <template #default="{ row }">
              <el-button
                v-if="canRestore(row)"
                link
                type="primary"
                :loading="restoringId === row.id"
                @click="onRestoreAsk(row)"
              >
                还原
              </el-button>
              <span v-else style="color: #c0c4cc">—</span>
            </template>
          </el-table-column>
      </el-table>

      <el-pagination
        v-model:current-page="page"
        v-model:page-size="pageSize"
        :page-sizes="[20, 50, 100, 200]"
        :total="total"
        layout="prev, pager, next, sizes, total"
        class="audit-pagination"
        @current-change="load"
        @size-change="onSizeChange"
      />
    </section>
  </app-shell>
</template>

<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { Download, Search } from '@element-plus/icons-vue'
import AppShell from '@/components/AppShell.vue'
import AuditDiff from '@/components/AuditDiff.vue'
import { confirmAction } from '@/utils/confirm'
import { fetchAllAuditLogs, exportAuditLogs, cleanExpiredAudits, restoreAuditLog, type AuditLogEntry } from '@/api/audit'
import { listProjects, type Project } from '@/api/projects'
import { summarizeAuditDiff } from '@/utils/auditDiff'
import { formatTime } from '@/utils/datetime'
import { makeRowIndex } from '@/utils/rowIndex'

const logs = ref<AuditLogEntry[]>([])
const projects = ref<Project[]>([])
const loading = ref(false)
const total = ref(0)
const page = ref(1)
const pageSize = ref(20)

/** # 列行号：把 el-table 的页内下标换算成跨页连续的全局行号 */
const rowIndex = makeRowIndex(
  () => page.value,
  () => pageSize.value,
)
const filters = reactive<{
  resource_type: string | undefined
  action: string | undefined
  project_id: number | undefined
  since: string | undefined
  until: string | undefined
  keyword: string | undefined
}>({
  resource_type: undefined,
  action: undefined,
  project_id: undefined,
  since: undefined,
  until: undefined,
  keyword: undefined,
})
/** 时间区间（绑定 date-picker，查询时拆成 since/until） */
const timeRange = ref<[string, string] | null>(null)

const projectIdToName = new Map<number, string>()

function projectNameOf(id: number) {
  return projectIdToName.get(id)
}

async function loadProjects() {
  try {
    const res = await listProjects()
    projects.value = res.data.items
    projectIdToName.clear()
    res.data.items.forEach((p) => projectIdToName.set(p.id, p.name))
  } catch {
    /* 拦截器已提示 */
  }
}

async function load() {
  loading.value = true
  try {
    if (timeRange.value?.length === 2) {
      filters.since = timeRange.value[0]
      filters.until = timeRange.value[1]
    } else {
      filters.since = undefined
      filters.until = undefined
    }
    const res = await fetchAllAuditLogs({
      page: page.value,
      page_size: pageSize.value,
      ...(filters.resource_type && { resource_type: filters.resource_type }),
      ...(filters.action && { action: filters.action }),
      ...(filters.project_id && { project_id: filters.project_id }),
      ...(filters.since && { since: filters.since }),
      ...(filters.until && { until: filters.until }),
      ...(filters.keyword?.trim() && { keyword: filters.keyword.trim() }),
    })
    logs.value = res.data.items
    total.value = res.data.total
  } catch {
    /* 拦截器已提示 */
  } finally {
    loading.value = false
  }
}

/** REQ-041：清理超期审计（建议先导出取证；delete 动作永久保留） */
const cleaning = ref(false)
async function onCleanExpired() {
  const ok = await confirmAction(
    '清理 180 天前的审计（delete 动作永久保留）？建议先导出取证包。',
    '清理确认',
  )
  if (!ok) return
  cleaning.value = true
  try {
    const { data } = await cleanExpiredAudits(180)
    ElMessage.success(`已清理 ${data.deleted} 条过期审计`)
    await load()
  } finally {
    cleaning.value = false
  }
}
/** REQ-040：按当前筛选导出 CSV 取证包 */
const exporting = ref(false)
async function onExport() {
  exporting.value = true
  try {
    const res = await exportAuditLogs({
      ...(filters.resource_type && { resource_type: filters.resource_type }),
      ...(filters.action && { action: filters.action }),
      ...(filters.project_id && { project_id: filters.project_id }),
      ...(filters.since && { since: filters.since }),
      ...(filters.until && { until: filters.until }),
      ...(filters.keyword?.trim() && { keyword: filters.keyword.trim() }),
    })
    const blob = new Blob([res.data], { type: 'text/csv;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = 'audit-logs.csv'
    a.click()
    URL.revokeObjectURL(url)
    ElMessage.success('导出已开始下载')
  } catch {
    /* 拦截器已提示 */
  } finally {
    exporting.value = false
  }
}

const route = useRoute()
const router = useRouter()

/** 显式查询：改完筛选条件点按钮才查（与调用日志页一致）；条件同步进 URL */
function onQuery() {
  page.value = 1
  const q: Record<string, string> = {}
  if (filters.project_id) q.project_id = String(filters.project_id)
  if (filters.resource_type) q.resource_type = filters.resource_type
  if (filters.action) q.action = filters.action
  if (filters.since) q.since = filters.since
  if (filters.until) q.until = filters.until
  if (filters.keyword?.trim()) q.keyword = filters.keyword.trim()
  router.replace({ query: q }).catch(() => {})
  load()
}

/** 切换每页条数后从第一页查 */
function onSizeChange() {
  page.value = 1
  load()
}

function actionTagType(action: string) {
  if (action === 'create') return 'success'
  if (action === 'update') return 'primary'
  if (action === 'delete') return 'danger'
  if (action === 'takeover') return 'warning'
  return 'info'
}

function actionLabel(action: string) {
  if (action === 'create') return '创建'
  if (action === 'update') return '修改'
  if (action === 'delete') return '删除'
  if (action === 'takeover') return '接管'
  return action
}

function resourceTypeLabel(type: string) {
  const map: Record<string, string> = {
    project: '项目',
    api: 'API',
    example: '响应模板',
    directory: '目录',
    member: '成员',
  }
  return map[type] || type
}

function changeSummary(row: AuditLogEntry): string {
  return summarizeAuditDiff(row.snapshot_before, row.snapshot_after)
}

const RESTORABLE_TYPES = new Set(['api', 'example', 'directory', 'project'])
const restoringId = ref<number | null>(null)

/** 只允许还原 update/delete；project 仅 admin 可还（后端 403 兜底） */
function canRestore(row: AuditLogEntry) {
  if (row.action === 'create') return false
  if (!RESTORABLE_TYPES.has(row.resource_type)) return false
  if (!row.snapshot_before) return false
  return true
}

async function onRestoreAsk(row: AuditLogEntry) {
  const ok = await confirmAction(`确认还原该${resourceTypeLabel(row.resource_type)}？`, '还原确认')
  if (ok) await onRestore(row)
}
async function onRestore(row: AuditLogEntry) {
  restoringId.value = row.id
  try {
    await restoreAuditLog(row.id)
    ElMessage.success('已还原')
    await load()
  } catch {
    /* 拦截器已提示 */
  } finally {
    restoringId.value = null
  }
}

onMounted(async () => {
  await loadProjects()
  // URL 优先恢复筛选；无 URL 参数才默认首个项目
  const q = route.query as Record<string, string>
  let restored = false
  if (q.project_id) {
    filters.project_id = Number(q.project_id) || undefined
    restored = true
  }
  if (q.resource_type) {
    filters.resource_type = q.resource_type
    restored = true
  }
  if (q.action) {
    filters.action = q.action
    restored = true
  }
  if (q.since || q.until) {
    timeRange.value = [(q.since || ''), (q.until || '')] as [string, string]
    restored = true
  }
  if (q.keyword) {
    filters.keyword = q.keyword
    restored = true
  }
  if (projects.value.length > 0 && filters.project_id === undefined && !restored) {
    filters.project_id = projects.value[0].id
  }
  await load()
})
</script>

<style scoped>
.page-header {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  margin-bottom: 20px;
}
.page-title {
  margin: 0 0 4px;
  font-size: 22px;
  font-weight: 600;
  color: var(--mp-color-text-primary);
  line-height: 1.2;
}
.page-subtitle {
  margin: 0;
  font-size: 13px;
  color: var(--mp-color-text-secondary);
}
.surface {
  background: var(--mp-color-bg-card);
  border: 1px solid var(--mp-color-border);
  border-radius: var(--mp-radius-lg);
  overflow: hidden;
  padding: 16px;
}
.toolbar {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 16px;
}
/* 「共 X 条」原本在这里，现已移除——分页栏（layout 的 total）已经有一份，
   同一页显示两遍是冗余。但那个 span 带着 `margin-left:auto`，整个工具栏的
   右对齐就是靠它撑起来的，所以把自动外边距移给最后一个按钮。 */
.toolbar > :last-child {
  margin-left: auto;
}
.audit-user {
  font-weight: 500;
  color: var(--mp-color-text-primary);
}
/* 时间单行显示，不在日期空格处折行（与调用日志/用户管理一致） */
.audit-time {
  white-space: nowrap;
  font-size: 12.5px;
  color: var(--el-text-color-regular);
  font-variant-numeric: tabular-nums;
}
.audit-project {
  color: var(--mp-color-text-regular);
  font-size: 13px;
}
.audit-resource-cell {
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.audit-resource {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.audit-resource-type {
  font-size: 11px;
  color: var(--mp-color-text-secondary);
  background: var(--mp-color-bg-soft);
  padding: 1px 6px;
  border-radius: 4px;
}
.audit-resource-name {
  color: var(--mp-color-text-primary);
}
.audit-change-summary {
  font-size: 12px;
  color: var(--mp-color-text-secondary);
  font-family: 'JetBrains Mono', 'SFMono-Regular', Menlo, Consolas, monospace;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 100%;
}
.audit-expand {
  padding: 8px 16px 16px;
}
.audit-pagination {
  margin-top: 16px;
  justify-content: flex-end;
  padding: 0 4px 4px;
}
</style>
