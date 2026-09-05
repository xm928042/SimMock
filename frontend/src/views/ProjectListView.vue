<!--
  项目列表页 - 当前用户可见的所有项目，支持新建/进入设置/删除。

  视觉：顶部 page-header（标题 + 描述 + 主操作）+ filter bar + 卡片表格。
  注意：所有视觉 token 走 styles/theme.css；这里只放页面专属的间距。
-->
<template>
  <app-shell>
    <header class="page-header">
      <div>
        <h1 class="page-title">项目</h1>
        <p class="page-subtitle">管理你能访问的 mock 项目</p>
      </div>
      <el-button type="primary" @click="openCreateDialog">
        <el-icon><plus /></el-icon>
        <span>新建项目</span>
      </el-button>
    </header>

    <section class="surface">
      <div class="toolbar">
        <el-radio-group v-model="scope" size="default" class="scope-seg" @change="onQuery">
          <el-radio-button value="all">全部</el-radio-button>
          <el-radio-button value="mine">我创建的</el-radio-button>
          <el-radio-button value="joined">我加入的</el-radio-button>
          <el-radio-button value="public">公开</el-radio-button>
        </el-radio-group>
        <el-input
          v-model="keyword"
          placeholder="搜索编码 / 名称"
          clearable
          style="max-width: 260px"
          :prefix-icon="Search"
          @keyup.enter="onQuery"
          @clear="onQuery"
        />
        <span class="count" v-if="!loading">共 {{ total }} 个</span>
      </div>

      <el-table
        v-loading="loading"
        :data="projects"
        empty-text="暂无项目"
        :show-overflow-tooltip="false"
        class="project-table"
      >
        <el-table-column prop="code" label="编码" width="160">
          <template #default="{ row }">
            <span class="mono">{{ row.code }}</span>
          </template>
        </el-table-column>
        <el-table-column prop="name" label="名称" min-width="180">
          <template #default="{ row }">
            <span class="cell-strong">{{ row.name }}</span>
          </template>
        </el-table-column>
        <el-table-column prop="base_path" label="Base Path" width="140">
          <template #default="{ row }">
            <span class="mono mono-muted">{{ row.base_path || '/' }}</span>
          </template>
        </el-table-column>
        <el-table-column label="可见性" width="100">
          <template #default="{ row }">
            <el-tag
              :type="row.is_public ? 'success' : 'info'"
              size="small"
              effect="light"
            >
              {{ row.is_public ? '公开' : '私有' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="description" label="描述" min-width="200" show-overflow-tooltip />
        <el-table-column label="操作" width="220" fixed="right" align="right">
          <template #default="{ row }">
            <el-button type="primary" size="small" @click="openWorkbench(row)">工作台</el-button>
            <el-button v-if="canManage(row)" link type="primary" @click="openSettings(row)">设置</el-button>
            <el-button v-if="canManage(row)" link type="danger" @click="onDeleteAsk(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>

      <el-pagination
        v-model:current-page="page"
        v-model:page-size="pageSize"
        :page-sizes="[20, 50, 100, 200]"
        :total="total"
        layout="prev, pager, next, sizes, total"
        class="project-pagination"
        @current-change="loadProjects"
        @size-change="onSizeChange"
      />
    </section>

    <!-- 新建项目对话框 -->
    <el-dialog v-model="createDialogVisible" title="新建项目" width="480px">
      <el-form ref="createFormRef" :model="createForm" :rules="createRules" label-width="90px">
        <el-form-item label="编码" prop="code">
          <el-input v-model="createForm.code" placeholder="字母/数字/-_, 3-50 字符" />
        </el-form-item>
        <el-form-item label="名称" prop="name">
          <el-input v-model="createForm.name" placeholder="项目名称" />
        </el-form-item>
        <el-form-item label="Base Path" prop="base_path">
          <el-input v-model="createForm.base_path" placeholder="/{编码}" @input="onBasePathInput" />
        </el-form-item>
        <el-form-item label="描述">
          <el-input
            v-model="createForm.description"
            type="textarea"
            :rows="3"
          />
        </el-form-item>
        <el-form-item label="可见性">
          <el-switch v-model="createForm.is_public" active-text="公开" inactive-text="私有" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="createDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="creating" @click="onCreate">
          创建
        </el-button>
      </template>
    </el-dialog>
  </app-shell>
</template>

<script setup lang="ts">
import { onMounted, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, type FormInstance, type FormRules } from 'element-plus'
import { Plus, Search } from '@element-plus/icons-vue'

import AppShell from '@/components/AppShell.vue'
import { confirmAction } from '@/utils/confirm'
import {
  createProject,
  deleteProject,
  listProjects,
  type Project,
} from '@/api/projects'
import { useAuthStore } from '@/stores/auth'

const router = useRouter()
const auth = useAuthStore()

const projects = ref<Project[]>([])
const loading = ref(false)
const scope = ref<'all' | 'mine' | 'joined' | 'public'>('all')
const keyword = ref('')
const page = ref(1)
const pageSize = ref(20)
const total = ref(0)

const createDialogVisible = ref(false)
const creating = ref(false)
const createFormRef = ref<FormInstance>()
const createForm = reactive({
  code: '',
  name: '',
  description: '',
  base_path: '/',
  is_public: false,
})

const createRules: FormRules = {
  code: [
    { required: true, message: '请输入项目编码', trigger: 'blur' },
    {
      pattern: /^[a-zA-Z0-9_-]{3,50}$/,
      message: '编码须为 3-50 位字母/数字/-/_',
      trigger: 'blur',
    },
  ],
  name: [{ required: true, message: '请输入项目名称', trigger: 'blur' }],
  base_path: [
    { required: true, message: 'Base Path 不能为空，至少填 /', trigger: 'blur' },
    {
      pattern: /^\/[A-Za-z0-9_\-/]*$/,
      message: 'Base Path 需以 / 开头，仅允许字母/数字/-/_',
      trigger: 'blur',
    },
  ],
}

/**
 * 用户是否手动改过 base_path。
 * true 后不再随编码自动回填，避免覆盖用户输入。
 */
const basePathTouched = ref(false)

function onBasePathInput() {
  basePathTouched.value = true
}

// 编码变化时自动回填 base_path = /{code}，仅在用户未手动改过时生效
watch(
  () => createForm.code,
  (code) => {
    if (basePathTouched.value) return
    createForm.base_path = code ? `/${code}` : '/'
  },
)

async function loadProjects() {
  loading.value = true
  try {
    // 后端返回 PaginatedResponse：{items, total, page, page_size}
    // 之前误把整个分页对象当成 Project[] 赋给 el-table，会让表格
    // 一直显示空 / 加载中，dialog 也连带渲染异常。这里取 items 即可。
    // 注意：后端 query 名是 view，不是 scope；前端 scope.value 复用作为视图
    // 关键词走服务端 search（编码 / 名称模糊），与分页正交。
    const q = keyword.value.trim()
    const res = await listProjects({
      ...(scope.value === 'all' ? {} : { view: scope.value }),
      ...(q ? { search: q } : {}),
      page: page.value,
      page_size: pageSize.value,
    })
    projects.value = res.data.items
    total.value = res.data.total
    // 当前页因删除变空时自动退一页（第一页除外）
    if (projects.value.length === 0 && page.value > 1) {
      page.value -= 1
      await loadProjects()
    }
  } catch {
    /* 拦截器已提示 */
  } finally {
    loading.value = false
  }
}

/** 改视图 / 关键词后从第一页查 */
function onQuery() {
  page.value = 1
  loadProjects()
}

/** 切换每页条数后从第一页查 */
function onSizeChange() {
  page.value = 1
  loadProjects()
}

function openCreateDialog() {
  createDialogVisible.value = true
  basePathTouched.value = false
  Object.assign(createForm, {
    code: '',
    name: '',
    description: '',
    base_path: '/',
    is_public: false,
  })
}

async function onCreate() {
  if (!createFormRef.value) return
  const valid = await createFormRef.value.validate().catch(() => false)
  if (!valid) return

  creating.value = true
  try {
    await createProject(createForm)
    ElMessage.success('创建成功')
    createDialogVisible.value = false
    await loadProjects()
  } catch {
    /* 拦截器已提示 */
  } finally {
    creating.value = false
  }
}

async function onDeleteAsk(row: Project) {
  const ok = await confirmAction(`确认删除项目「${row.name}」？删除后可在审计日志中还原`, '删除确认')
  if (ok) await onDelete(row)
}
async function onDelete(row: Project) {
  try {
    await deleteProject(row.id)
    ElMessage.success('已删除')
    await loadProjects()
  } catch {
    /* 拦截器已提示 */
  }
}

function openSettings(row: Project) {
  router.push({ name: 'project-settings', params: { id: row.id } })
}

/**
 * 是否可管理项目（设置 / 删除按钮可见性）。
 * 对齐后端 require_owner：owner 本人或系统管理员可见；
 * 普通成员 / 公开项目访客仅保留「工作台」入口。
 */
function canManage(row: Project) {
  const u = auth.user
  if (!u) return false
  if (u.is_admin) return true
  return row.owner_id === u.id
}

/** 进入项目工作台（接口编辑 + 模板调试 + 日志）。*/
function openWorkbench(row: Project) {
  router.push({ name: 'workbench-home', params: { id: row.id } })
}

onMounted(async () => {
  if (!auth.user) {
    await auth.fetchUser()
  }
  await loadProjects()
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
}

.toolbar {
  display: flex;
  align-items: center;
  padding: 14px 16px;
  border-bottom: 1px solid var(--mp-color-border-light);
  gap: 12px;
  flex-wrap: wrap;
}
.count {
  margin-left: auto;
  font-size: 12.5px;
  color: var(--mp-color-text-secondary);
  white-space: nowrap;
}

/* scope 分段：选中态走主色实心，强化"当前视图"感知 */
.scope-seg :deep(.el-radio-button__inner) {
  border-color: var(--mp-color-border);
  color: var(--mp-color-text-regular);
  font-weight: 500;
  box-shadow: none;
}
.scope-seg :deep(.el-radio-button__orig-radio:checked + .el-radio-button__inner) {
  background: var(--mp-color-primary);
  border-color: var(--mp-color-primary);
  color: #fff;
  box-shadow: none;
}

/* 表格嵌在 surface 内，去掉自己的 border / radius，由父容器控形状 */
.project-table {
  --el-table-border-color: var(--mp-color-border-light);
  width: 100%;
}
.cell-strong {
  font-weight: 500;
  color: var(--mp-color-text-primary);
}
.mono {
  font-family: 'JetBrains Mono', 'SFMono-Regular', Menlo, Consolas, monospace;
  font-size: 12.5px;
  color: var(--mp-color-text-regular);
}
.mono-muted {
  color: var(--mp-color-text-secondary);
}
.project-pagination {
  margin-top: 16px;
  justify-content: flex-end;
  padding: 0 16px 16px;
}
</style>
