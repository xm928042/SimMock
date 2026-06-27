<!--
  项目设置页 - 基本信息编辑 + 成员管理
-->
<template>
  <app-shell>
    <el-tabs v-model="activeTab" v-loading="loading">
      <el-tab-pane label="基本信息" name="basic">
        <el-form
          :model="form"
          label-width="100px"
          style="max-width: 640px; margin-top: 16px"
        >
          <el-form-item label="编码">
            <el-input v-model="form.code" disabled />
          </el-form-item>
          <el-form-item label="名称">
            <el-input v-model="form.name" />
          </el-form-item>
          <el-form-item label="描述">
            <el-input v-model="form.description" type="textarea" :rows="3" />
          </el-form-item>
          <el-form-item label="Base Path">
            <el-input v-model="form.base_path" />
          </el-form-item>
          <el-form-item label="可见性">
            <el-switch v-model="form.is_public" active-text="公共" inactive-text="私有" />
          </el-form-item>
          <el-form-item>
            <el-button type="primary" :loading="saving" @click="onSave">保存</el-button>
            <el-button @click="$router.back()">返回</el-button>
          </el-form-item>
        </el-form>
      </el-tab-pane>

      <el-tab-pane label="成员" name="members">
        <div class="member-toolbar">
          <!--
            用户名输入用 el-autocomplete：
              - 聚焦时立即拉一批候选（fetch-suggestions 在空串也会触发）
              - 输入时按 q 模糊查（用户名 / 姓名都能匹配）
              - 键盘上下键可逐项选择，回车直接添加
              - 显示行：用户名 + 灰色姓名/管理员标签，多账号一眼分清
          -->
          <el-autocomplete
            v-model="newMemberUsername"
            :fetch-suggestions="queryUsers"
            :trigger-on-focus="true"
            value-key="username"
            placeholder="输入用户名或姓名"
            style="width: 280px; margin-right: 8px"
            @select="onSelectUser"
            @keyup.enter="onAddMember"
          >
            <template #default="{ item }">
              <div class="user-suggest">
                <span class="us-name">{{ item.username }}</span>
                <span v-if="item.display_name" class="us-display">{{ item.display_name }}</span>
                <el-tag v-if="item.is_admin" size="small" type="warning" class="us-role">管理员</el-tag>
              </div>
            </template>
          </el-autocomplete>
          <el-button type="primary" :loading="addingMember" @click="onAddMember">
            添加成员
          </el-button>
        </div>

        <el-table :data="members" stripe empty-text="暂无成员">
          <el-table-column prop="username" label="用户名" />
          <el-table-column label="角色" width="120">
            <template #default="{ row }">
              <el-tag :type="row.role === 'owner' ? 'success' : 'info'">
                {{ row.role === 'owner' ? '负责人' : '成员' }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="加入时间" prop="joined_at" width="200">
            <template #default="{ row }">
              <span :title="row.joined_at">{{ formatTime(row.joined_at) }}</span>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="120">
            <template #default="{ row }">
              <el-popconfirm
                v-if="row.role !== 'owner'"
                title="确认移除该成员？"
                @confirm="onRemoveMember(row)"
              >
                <template #reference>
                  <el-button link type="danger">移除</el-button>
                </template>
              </el-popconfirm>
              <span v-else style="color: #909399">—</span>
            </template>
          </el-table-column>
        </el-table>
      </el-tab-pane>

      <el-tab-pane label="变更历史" name="audit" lazy>
        <div class="audit-toolbar">
          <el-select
            v-model="auditFilters.resource_type"
            placeholder="资源类型"
            clearable
            style="width: 140px"
            @change="loadAuditLogs"
          >
            <el-option label="全部" value="" />
            <el-option label="项目" value="project" />
            <el-option label="API" value="api" />
            <el-option label="Example" value="example" />
            <el-option label="目录" value="directory" />
            <el-option label="成员" value="member" />
          </el-select>
          <el-select
            v-model="auditFilters.action"
            placeholder="操作类型"
            clearable
            style="width: 120px"
            @change="loadAuditLogs"
          >
            <el-option label="全部" value="" />
            <el-option label="创建" value="create" />
            <el-option label="修改" value="update" />
            <el-option label="删除" value="delete" />
          </el-select>
          <span class="audit-count" v-if="!auditLoading">
            共 {{ auditTotal }} 条
          </span>
        </div>

        <el-table
          v-loading="auditLoading"
          :data="auditLogs"
          empty-text="暂无变更记录"
          class="audit-table"
          @expand-change="onAuditExpand"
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
                v-if="canRestoreAudit(row)"
                :title="`确认还原此 ${resourceTypeLabel(row.resource_type)}？`"
                confirm-button-text="还原"
                cancel-button-text="取消"
                @confirm="onRestoreAudit(row)"
              >
                <template #reference>
                  <el-button link type="primary" :loading="auditRestoringId === row.id">
                    还原
                  </el-button>
                </template>
              </el-popconfirm>
              <span v-else style="color: #c0c4cc">—</span>
            </template>
          </el-table-column>
        </el-table>

        <el-pagination
          v-if="auditTotal > 0"
          v-model:current-page="auditPage"
          :page-size="auditPageSize"
          :total="auditTotal"
          layout="prev, pager, next"
          class="audit-pagination"
          @current-change="loadAuditLogs"
        />
      </el-tab-pane>
    </el-tabs>
  </app-shell>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage } from 'element-plus'

import AppShell from '@/components/AppShell.vue'
import {
  getProject,
  updateProject,
  type Project,
} from '@/api/projects'
import {
  addMember,
  listMembers,
  removeMember,
  type ProjectMember,
} from '@/api/members'
import { searchUsers, type UserBrief } from '@/api/auth'
import { fetchAuditLogs, restoreAuditLog, type AuditLogEntry } from '@/api/audit'
import { formatTime } from '@/utils/datetime'

const route = useRoute()
const projectId = computed(() => Number(route.params.id))

const activeTab = ref<'basic' | 'members' | 'audit'>('basic')
const loading = ref(false)
const saving = ref(false)

const form = reactive<Partial<Project>>({
  code: '',
  name: '',
  description: '',
  base_path: '/',
  is_public: false,
})

const members = ref<ProjectMember[]>([])
const newMemberUsername = ref('')
const addingMember = ref(false)

const auditLogs = ref<AuditLogEntry[]>([])
const auditLoading = ref(false)
const auditTotal = ref(0)
const auditPage = ref(1)
const auditPageSize = 20
const auditFilters = reactive({
  resource_type: '',
  action: '',
})

async function loadProject() {
  loading.value = true
  try {
    const res = await getProject(projectId.value)
    Object.assign(form, res.data)
  } catch {
    /* 拦截器已提示 */
  } finally {
    loading.value = false
  }
}

async function loadMembers() {
  try {
    const res = await listMembers(projectId.value)
    members.value = res.data
  } catch {
    /* 拦截器已提示 */
  }
}

async function onSave() {
  saving.value = true
  try {
    await updateProject(projectId.value, {
      name: form.name,
      description: form.description,
      base_path: form.base_path,
      is_public: form.is_public,
    })
    ElMessage.success('保存成功')
  } catch {
    /* 拦截器已提示 */
  } finally {
    saving.value = false
  }
}

async function onAddMember() {
  if (!newMemberUsername.value.trim()) return
  addingMember.value = true
  try {
    await addMember(projectId.value, newMemberUsername.value.trim())
    ElMessage.success('已添加')
    newMemberUsername.value = ''
    await loadMembers()
  } catch {
    /* 拦截器已提示 */
  } finally {
    addingMember.value = false
  }
}

/**
 * el-autocomplete 的取数函数：cb 接受候选数组；
 * 失败时回 []，让下拉里显示"暂无候选"而不是把页面带崩。
 */
async function queryUsers(
  q: string,
  cb: (items: UserBrief[]) => void,
) {
  try {
    const res = await searchUsers(q || '', 10)
    cb(res.data)
  } catch {
    cb([])
  }
}

/**
 * 选中候选时，输入框默认会被 value-key="username" 自动填上；
 * 这里再显式把 model 同步成 username，避免使用 Object 模式时塞进整对象。
 */
function onSelectUser(item: UserBrief) {
  newMemberUsername.value = item.username
}

async function onRemoveMember(row: ProjectMember) {
  try {
    await removeMember(projectId.value, row.id)
    ElMessage.success('已移除')
    await loadMembers()
  } catch {
    /* 拦截器已提示 */
  }
}

async function loadAuditLogs() {
  auditLoading.value = true
  try {
    const res = await fetchAuditLogs(projectId.value, {
      page: auditPage.value,
      page_size: auditPageSize,
      ...(auditFilters.resource_type && { resource_type: auditFilters.resource_type }),
      ...(auditFilters.action && { action: auditFilters.action }),
    })
    auditLogs.value = res.data.items
    auditTotal.value = res.data.total
  } catch {
    /* 拦截器已提示 */
  } finally {
    auditLoading.value = false
  }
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

function onAuditExpand(_row: AuditLogEntry) {
  // Expand toggle — no extra fetch needed; snapshots are inline
}

const AUDIT_RESTORABLE_TYPES = new Set(['api', 'example', 'directory'])
const auditRestoringId = ref<number | null>(null)

function canRestoreAudit(row: AuditLogEntry) {
  if (row.action === 'create') return false
  if (!AUDIT_RESTORABLE_TYPES.has(row.resource_type)) return false
  if (!row.snapshot_before) return false
  return true
}

async function onRestoreAudit(row: AuditLogEntry) {
  auditRestoringId.value = row.id
  try {
    await restoreAuditLog(row.id)
    ElMessage.success('已还原')
    await loadAuditLogs()
  } catch {
    /* 拦截器已提示 */
  } finally {
    auditRestoringId.value = null
  }
}

watch(activeTab, (tab) => {
  if (tab === 'audit') {
    auditPage.value = 1
    loadAuditLogs()
  }
})

onMounted(async () => {
  await Promise.all([loadProject(), loadMembers()])
})
</script>

<style scoped>
.member-toolbar {
  margin-bottom: 16px;
}

/* 自动联想里的一行：用户名加粗，姓名灰色辅助，管理员 tag 在右侧 */
.user-suggest {
  display: flex;
  align-items: center;
  gap: 8px;
  line-height: 1.6;
}
.us-name {
  font-weight: 500;
  color: var(--mp-color-text-primary);
}
.us-display {
  color: var(--mp-color-text-secondary);
  font-size: 12.5px;
}
.us-role {
  margin-left: auto;
}

.audit-toolbar {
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
