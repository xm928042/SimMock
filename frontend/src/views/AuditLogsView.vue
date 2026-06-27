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
          @change="onFilterChange"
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
          @change="onFilterChange"
        >
          <el-option label="项目" value="project" />
          <el-option label="API" value="api" />
          <el-option label="Example" value="example" />
          <el-option label="目录" value="directory" />
          <el-option label="成员" value="member" />
        </el-select>
        <el-select
          v-model="filters.action"
          placeholder="操作类型"
          clearable
          style="width: 120px"
          @change="onFilterChange"
        >
          <el-option label="创建" value="create" />
          <el-option label="修改" value="update" />
          <el-option label="删除" value="delete" />
        </el-select>
        <span class="audit-count" v-if="!loading">共 {{ total }} 条</span>
      </div>

      <el-table
        v-loading="loading"
        :data="logs"
        empty-text="暂无变更记录"
        class="audit-table"
      >
        <el-table-column type="expand">
          <template #default="{ row }">
            <div class="audit-snapshot-pair">
              <div class="audit-snapshot-col" v-if="row.snapshot_before">
                <div class="audit-snapshot-label">变更前</div>
                <pre class="audit-json">{{ formatSnapshot(row.snapshot_before) }}</pre>
              </div>
              <div class="audit-snapshot-col" v-if="row.snapshot_after">
                <div class="audit-snapshot-label">变更后</div>
                <pre class="audit-json">{{ formatSnapshot(row.snapshot_after) }}</pre>
              </div>
              <div
                v-if="!row.snapshot_before && !row.snapshot_after"
                class="audit-snapshot-empty"
              >
                无快照数据
              </div>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="操作人" width="120">
          <template #default="{ row }">
            <span class="audit-user">{{ row.username }}</span>
          </template>
        </el-table-column>
        <el-table-column label="项目" width="160">
          <template #default="{ row }">
            <span class="audit-project">
              {{ projectNameOf(row.project_id) || '—' }}
            </span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="100">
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
        <el-table-column label="资源" min-width="200">
          <template #default="{ row }">
            <span class="audit-resource">
              <span class="audit-resource-type">{{ resourceTypeLabel(row.resource_type) }}</span>
              <span class="audit-resource-name">{{ row.resource_name || '—' }}</span>
            </span>
          </template>
        </el-table-column>
        <el-table-column label="时间" width="180">
          <template #default="{ row }">
            <span :title="row.created_at">{{ formatTime(row.created_at) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="100" align="right">
          <template #default="{ row }">
            <el-popconfirm
              v-if="canRestore(row)"
              :title="`确认还原此 ${resourceTypeLabel(row.resource_type)}？`"
              confirm-button-text="还原"
              cancel-button-text="取消"
              @confirm="onRestore(row)"
            >
              <template #reference>
                <el-button link type="primary" :loading="restoringId === row.id">
                  还原
                </el-button>
              </template>
            </el-popconfirm>
            <span v-else style="color: #c0c4cc">—</span>
          </template>
        </el-table-column>
      </el-table>

      <el-pagination
        v-if="total > 0"
        v-model:current-page="page"
        :page-size="pageSize"
        :total="total"
        layout="prev, pager, next"
        class="audit-pagination"
        @current-change="load"
      />
    </section>
  </app-shell>
</template>

<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import AppShell from '@/components/AppShell.vue'
import { fetchAllAuditLogs, restoreAuditLog, type AuditLogEntry } from '@/api/audit'
import { listProjects, type Project } from '@/api/projects'
import { formatTime } from '@/utils/datetime'

const logs = ref<AuditLogEntry[]>([])
const projects = ref<Project[]>([])
const loading = ref(false)
const total = ref(0)
const page = ref(1)
const pageSize = 20
const filters = reactive<{
  resource_type: string | undefined
  action: string | undefined
  project_id: number | undefined
}>({
  resource_type: undefined,
  action: undefined,
  project_id: undefined,
})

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
    const res = await fetchAllAuditLogs({
      page: page.value,
      page_size: pageSize,
      ...(filters.resource_type && { resource_type: filters.resource_type }),
      ...(filters.action && { action: filters.action }),
      ...(filters.project_id && { project_id: filters.project_id }),
    })
    logs.value = res.data.items
    total.value = res.data.total
  } catch {
    /* 拦截器已提示 */
  } finally {
    loading.value = false
  }
}

function onFilterChange() {
  page.value = 1
  load()
}

function actionTagType(action: string) {
  if (action === 'create') return 'success'
  if (action === 'update') return 'primary'
  if (action === 'delete') return 'danger'
  return 'info'
}

function actionLabel(action: string) {
  if (action === 'create') return '创建'
  if (action === 'update') return '修改'
  if (action === 'delete') return '删除'
  return action
}

function resourceTypeLabel(type: string) {
  const map: Record<string, string> = {
    project: '项目',
    api: 'API',
    example: 'Example',
    directory: '目录',
    member: '成员',
  }
  return map[type] || type
}

function formatSnapshot(snapshot: Record<string, any> | null): string {
  if (!snapshot) return ''
  return JSON.stringify(snapshot, null, 2)
}

const RESTORABLE_TYPES = new Set(['api', 'example', 'directory'])
const restoringId = ref<number | null>(null)

/** 只允许还原 update/delete + api/example/directory 三种资源 */
function canRestore(row: AuditLogEntry) {
  if (row.action === 'create') return false
  if (!RESTORABLE_TYPES.has(row.resource_type)) return false
  if (!row.snapshot_before) return false
  return true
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
.audit-count {
  font-size: 12.5px;
  color: var(--mp-color-text-secondary);
  margin-left: auto;
}
.audit-user {
  font-weight: 500;
  color: var(--mp-color-text-primary);
}
.audit-project {
  color: var(--mp-color-text-regular);
  font-size: 13px;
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
.audit-snapshot-pair {
  display: flex;
  gap: 16px;
  padding: 8px 16px 16px;
}
.audit-snapshot-col {
  flex: 1;
  min-width: 0;
}
.audit-snapshot-label {
  font-size: 12px;
  font-weight: 600;
  color: var(--mp-color-text-secondary);
  margin-bottom: 6px;
}
.audit-json {
  margin: 0;
  padding: 12px;
  background: var(--mp-color-bg-soft);
  border-radius: 6px;
  font-size: 12px;
  line-height: 1.5;
  max-height: 400px;
  overflow: auto;
  white-space: pre-wrap;
  word-break: break-all;
}
.audit-snapshot-empty {
  color: var(--mp-color-text-secondary);
  font-size: 13px;
  padding: 16px;
}
.audit-pagination {
  margin-top: 16px;
  justify-content: flex-end;
}
</style>
