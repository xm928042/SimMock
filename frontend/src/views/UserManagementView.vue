<!--
  用户管理 - 列表 + 新建 + 重置密码 + 删除

  设计取舍：
  - V1 没有 admin 角色概念，任何登录用户都可访问；UI 不显式标记「需 admin」
  - 表格列：ID / 用户名 / 创建时间 / 操作（重置密码 / 删除）
  - 「重置密码」是管理员动作，无需旧密码；「修改自己密码」走 AppShell 下拉
  - 「删除」二次确认，并禁止删自己（按钮置灰 + tooltip）
  - 新建用户复用 AppShell 已有 dialog 的同一组规则（用户名 1-50，密码 ≥6 位）
-->
<template>
  <app-shell>
    <section class="user-mgmt">
      <header class="um-head">
        <div class="um-title">
          <h2>用户管理</h2>
          <p>当前已有 {{ total }} 个账号</p>
        </div>
        <div class="um-actions">
          <el-input
            v-model="kw"
            placeholder="按用户名搜索"
            clearable
            size="default"
            style="width: 220px"
            @clear="kw = ''"
          >
            <template #prefix>
              <el-icon><search /></el-icon>
            </template>
          </el-input>
          <el-button :icon="Refresh" :loading="loading" @click="load">刷新</el-button>
          <el-button type="primary" :icon="Plus" @click="openCreateDialog">新建用户</el-button>
        </div>
      </header>

      <el-table
        v-loading="loading"
        :data="filtered"
        stripe
        empty-text="暂无用户"
        class="um-table"
      >
        <el-table-column prop="id" label="ID" width="80" />
        <el-table-column prop="username" label="用户名" min-width="200">
          <template #default="{ row }">
            <span class="um-name">{{ row.username }}</span>
            <el-tag v-if="row.id === authStore.user?.id" size="small" type="info" class="um-me-tag">我</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="created_at" label="创建时间" width="200">
          <template #default="{ row }">
            <span :title="row.created_at">{{ formatTime(row.created_at) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="220" align="right">
          <template #default="{ row }">
            <el-button size="small" :icon="Key" @click="openResetDialog(row)">重置密码</el-button>
            <el-tooltip
              v-if="row.id === authStore.user?.id"
              content="不能删除当前登录用户"
              placement="top"
            >
              <el-button size="small" type="danger" plain disabled :icon="Delete">删除</el-button>
            </el-tooltip>
            <el-popconfirm
              v-else
              :title="`确认删除用户「${row.username}」？此操作不可恢复`"
              width="240"
              @confirm="onDelete(row)"
            >
              <template #reference>
                <el-button size="small" type="danger" plain :icon="Delete">删除</el-button>
              </template>
            </el-popconfirm>
          </template>
        </el-table-column>
      </el-table>
    </section>

    <!-- 新建用户 -->
    <el-dialog v-model="createVisible" title="新建用户" width="420px">
      <el-form
        ref="createFormRef"
        :model="createForm"
        :rules="createRules"
        label-position="top"
        @keyup.enter="onCreate"
      >
        <el-form-item label="用户名" prop="username">
          <el-input v-model="createForm.username" placeholder="字母/数字/-_, 1-50 字符" />
        </el-form-item>
        <el-form-item label="初始密码" prop="password">
          <el-input v-model="createForm.password" type="password" show-password placeholder="至少 6 位" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="createVisible = false">取消</el-button>
        <el-button type="primary" :loading="createLoading" @click="onCreate">创建</el-button>
      </template>
    </el-dialog>

    <!-- 重置密码 -->
    <el-dialog v-model="resetVisible" :title="`重置「${resetTarget?.username}」的密码`" width="420px">
      <el-form
        ref="resetFormRef"
        :model="resetForm"
        :rules="resetRules"
        label-position="top"
        @keyup.enter="onReset"
      >
        <el-form-item label="新密码" prop="new_password">
          <el-input v-model="resetForm.new_password" type="password" show-password placeholder="至少 6 位" />
        </el-form-item>
        <el-form-item label="确认新密码" prop="confirm_password">
          <el-input v-model="resetForm.confirm_password" type="password" show-password />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="resetVisible = false">取消</el-button>
        <el-button type="primary" :loading="resetLoading" @click="onReset">提交</el-button>
      </template>
    </el-dialog>
  </app-shell>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage, type FormInstance, type FormRules } from 'element-plus'
import { Delete, Key, Plus, Refresh, Search } from '@element-plus/icons-vue'

import AppShell from '@/components/AppShell.vue'
import {
  adminResetPassword,
  createUser,
  deleteUser,
  listUsers,
  type UserBrief,
} from '@/api/auth'
import { useAuthStore } from '@/stores/auth'

const authStore = useAuthStore()

/* ---------- 列表 ---------- */
const loading = ref(false)
const rows = ref<UserBrief[]>([])
const kw = ref('')
const total = computed(() => rows.value.length)
const filtered = computed(() => {
  const q = kw.value.trim().toLowerCase()
  if (!q) return rows.value
  return rows.value.filter((r) => r.username.toLowerCase().includes(q))
})

onMounted(load)

async function load() {
  loading.value = true
  try {
    const res = await listUsers()
    rows.value = res.data
  } finally {
    loading.value = false
  }
}

/* ---------- 时间格式化 ---------- */
function pad(n: number) { return n < 10 ? `0${n}` : String(n) }
function formatTime(raw: string | null | undefined): string {
  if (!raw) return ''
  const d = new Date(raw)
  if (Number.isNaN(d.getTime())) return raw
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
}

/* ---------- 新建 ---------- */
const createVisible = ref(false)
const createLoading = ref(false)
const createFormRef = ref<FormInstance>()
const createForm = reactive({ username: '', password: '' })
const createRules: FormRules = {
  username: [
    { required: true, message: '请输入用户名', trigger: 'blur' },
    { min: 1, max: 50, message: '长度 1-50 位', trigger: 'blur' },
  ],
  password: [
    { required: true, message: '请输入初始密码', trigger: 'blur' },
    { min: 6, max: 128, message: '长度 6-128 位', trigger: 'blur' },
  ],
}
function openCreateDialog() {
  createForm.username = ''
  createForm.password = ''
  createVisible.value = true
}
async function onCreate() {
  if (!createFormRef.value) return
  const valid = await createFormRef.value.validate().catch(() => false)
  if (!valid) return
  createLoading.value = true
  try {
    await createUser(createForm.username, createForm.password)
    ElMessage.success(`已创建用户 ${createForm.username}`)
    createVisible.value = false
    await load()
  } finally {
    createLoading.value = false
  }
}

/* ---------- 重置密码 ---------- */
const resetVisible = ref(false)
const resetLoading = ref(false)
const resetFormRef = ref<FormInstance>()
const resetTarget = ref<UserBrief | null>(null)
const resetForm = reactive({ new_password: '', confirm_password: '' })
const resetRules: FormRules = {
  new_password: [
    { required: true, message: '请输入新密码', trigger: 'blur' },
    { min: 6, max: 128, message: '长度 6-128 位', trigger: 'blur' },
  ],
  confirm_password: [
    { required: true, message: '请再次输入新密码', trigger: 'blur' },
    {
      validator: (_r, v: string, cb) => {
        if (v !== resetForm.new_password) cb(new Error('两次输入不一致'))
        else cb()
      },
      trigger: 'blur',
    },
  ],
}
function openResetDialog(row: UserBrief) {
  resetTarget.value = row
  resetForm.new_password = ''
  resetForm.confirm_password = ''
  resetVisible.value = true
}
async function onReset() {
  if (!resetFormRef.value || !resetTarget.value) return
  const valid = await resetFormRef.value.validate().catch(() => false)
  if (!valid) return
  resetLoading.value = true
  try {
    await adminResetPassword(resetTarget.value.id, resetForm.new_password)
    ElMessage.success(`已重置 ${resetTarget.value.username} 的密码`)
    resetVisible.value = false
  } finally {
    resetLoading.value = false
  }
}

/* ---------- 删除 ---------- */
async function onDelete(row: UserBrief) {
  await deleteUser(row.id)
  ElMessage.success(`已删除用户 ${row.username}`)
  await load()
}
</script>

<style scoped>
.user-mgmt {
  flex: 1;
  display: flex;
  flex-direction: column;
  padding: 8px 4px 0;
  min-height: 0;
}

.um-head {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 14px;
  flex-wrap: wrap;
}

.um-title h2 {
  margin: 0 0 4px;
  font-size: 18px;
  font-weight: 700;
  color: var(--mp-color-text-primary);
}
.um-title p {
  margin: 0;
  font-size: 12.5px;
  color: var(--mp-color-text-secondary);
}

.um-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.um-table {
  width: 100%;
}

.um-name {
  font-weight: 500;
  color: var(--mp-color-text-primary);
}
.um-me-tag {
  margin-left: 8px;
}
</style>
