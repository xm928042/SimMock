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
          <el-input
            v-model="newMemberUsername"
            placeholder="输入用户名"
            style="width: 240px; margin-right: 8px"
            @keyup.enter="onAddMember"
          />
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
          <el-table-column label="加入时间" prop="joined_at" width="220" />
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
</style>
