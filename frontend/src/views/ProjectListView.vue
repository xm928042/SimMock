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
        <el-radio-group v-model="scope" size="default" @change="loadProjects">
          <el-radio-button value="all">全部</el-radio-button>
          <el-radio-button value="mine">我创建的</el-radio-button>
          <el-radio-button value="joined">我加入的</el-radio-button>
          <el-radio-button value="public">公共</el-radio-button>
        </el-radio-group>
        <span class="count" v-if="!loading">共 {{ projects.length }} 个</span>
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
              {{ row.is_public ? '公共' : '私有' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="description" label="描述" min-width="200" show-overflow-tooltip />
        <el-table-column label="操作" width="200" fixed="right" align="right">
          <template #default="{ row }">
            <el-button link type="primary" @click="openWorkbench(row)">工作台</el-button>
            <el-button link type="primary" @click="openSettings(row)">设置</el-button>
            <el-popconfirm
              title="确认删除该项目？"
              confirm-button-text="删除"
              cancel-button-text="取消"
              @confirm="onDelete(row)"
            >
              <template #reference>
                <el-button link type="danger">删除</el-button>
              </template>
            </el-popconfirm>
          </template>
        </el-table-column>
      </el-table>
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
          <el-switch v-model="createForm.is_public" active-text="公共" inactive-text="私有" />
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
import { Plus } from '@element-plus/icons-vue'

import AppShell from '@/components/AppShell.vue'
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
    const res = await listProjects(
      scope.value === 'all' ? {} : { view: scope.value },
    )
    projects.value = res.data.items
  } catch {
    /* 拦截器已提示 */
  } finally {
    loading.value = false
  }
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
  justify-content: space-between;
  padding: 14px 16px;
  border-bottom: 1px solid var(--mp-color-border-light);
  gap: 12px;
}
.count {
  font-size: 12.5px;
  color: var(--mp-color-text-secondary);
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
</style>
