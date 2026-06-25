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
    </el-tabs>
  </app-shell>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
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
import { formatTime } from '@/utils/datetime'

const route = useRoute()
const projectId = computed(() => Number(route.params.id))

const activeTab = ref<'basic' | 'members'>('basic')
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
</style>
