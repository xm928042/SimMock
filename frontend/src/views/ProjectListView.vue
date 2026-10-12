<!--
  项目列表页 - 当前用户可见的所有项目，支持新建/进入设置/删除。

  视觉：顶部 page-header（标题 + 描述 + 主操作）+ filter bar + 卡片表格。
  注意：所有视觉 token 走 styles/theme.css；这里只放页面专属的间距。
-->
<template>
  <app-shell>
    <!-- ★ 统一列表页骨架 .mp-*（2026-10-11 接入，与其余五页一致）。
         ⚠️ 页面描述已移除（五页统一口径：用户「没什么用」）。 -->
    <div class="mp-page" ref="pageRef">
      <div class="mp-sec mp-head">
        <h1 class="mp-title">项目</h1>
        <div class="mp-head-r" />
      </div>

      <!--
        ★ 视图范围条（2026-10-11 重构，用户反馈「查询栏突兀变形」）。

        scope 分段器**不是筛选项**，而是「看哪一拨项目」的视图切换 —— 它原先和
        关键字挤在同一个 mp-grid 里，4 个 radio-button 合计约 320px 占掉近一整行，
        把查询栏撑到 93~127px（其余五页 57~59px），且 label「范围」+ 分段器的
        形态和其他页的「label + 输入框」完全不是一种节奏，看着就突兀。

        改成独立一行后：查询栏只剩「关键字 + 查询/重置/新建」，与其余五页完全同构；
        分段器的快捷切换优势保留，语义也更准（它是视图，不是条件）。
      -->
      <div class="mp-sec mp-scope">
        <el-radio-group v-model="scope" size="default" class="scope-seg" @change="onQuery">
          <el-radio-button value="all">全部</el-radio-button>
          <el-radio-button value="mine">我创建的</el-radio-button>
          <el-radio-button value="joined">我加入的</el-radio-button>
          <el-radio-button value="public">公开</el-radio-button>
        </el-radio-group>
      </div>

      <!-- 查询栏：关键字 + 查询/重置/新建（与其余五页同构）。
           ⚠️ 按钮是栅格最后一项，3 个按钮占 2 列。 -->
      <div class="mp-sec mp-query">
        <form class="mp-query-body" @submit.prevent="onQuery">
          <div class="mp-grid mp-grid-fixed">
            <div class="mp-fld">
              <span class="mp-fld-l">关键字</span>
              <el-input
                v-model="keyword"
                placeholder="编码 / 名称"
                clearable
                class="page-filter-input"
                :prefix-icon="Search"
              />
            </div>
            <div class="mp-acts mp-acts--wide">
              <el-button type="primary" :loading="loading" @click="onQuery">
                <el-icon><search /></el-icon><span>查询</span>
              </el-button>
              <el-button @click="onResetFilters">
                <el-icon><refresh-left /></el-icon><span>重置</span>
              </el-button>
              <el-button type="primary" plain @click="openCreateDialog">
                <el-icon><plus /></el-icon><span>新建项目</span>
              </el-button>
            </div>
          </div>
        </form>
      </div>

      <div class="mp-sec mp-bar">
        <div class="mp-bar-l"><span class="mp-sel" v-if="!loading">共 <b>{{ total }}</b> 个</span></div>
        <div class="mp-bar-r" />
      </div>

      <div v-loading="loading" class="mp-sec mp-tbl-scroll">
      <el-table
        ref="tableRef"
        :data="projects"
        empty-text="暂无项目"
        :show-overflow-tooltip="false"
        class="project-table"
      >
        <el-table-column v-if="!hideCode" prop="code" label="编码" min-width="110" show-overflow-tooltip resizable>
          <template #default="{ row }">
            <span class="mono">{{ row.code }}</span>
          </template>
        </el-table-column>
        <!-- ⚠️ 名称列里原先挂了一个「已禁用」tag，状态独立成列后已删除 ——
             同一信息在一行里显示两遍是本仓反复在治的问题（参照「展示」列的教训）。 -->
        <el-table-column prop="name" label="名称" min-width="160" show-overflow-tooltip resizable>
          <template #default="{ row }">
            <span class="cell-strong">{{ row.name }}</span>
          </template>
        </el-table-column>
        <!-- ⚠️ 窄屏隐藏（mp-col-opt）+ min-width 而非 width：路径前缀与描述是
             优先级最低的两列，窄屏先收掉它们，表格才不横滚（用户：「不要横向
             滚动条，做成兼容一屏」）。列名改中文，与其余表头一致（审计 P3-6）。 -->
        <el-table-column v-if="!hideBasePath" prop="base_path" label="路径前缀" min-width="120" show-overflow-tooltip resizable>
          <template #default="{ row }">
            <span class="mono mono-muted">{{ row.base_path || '/' }}</span>
          </template>
        </el-table-column>
        <el-table-column v-if="!hideVisibility" label="可见性" width="100" resizable>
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
        <!-- 状态列（2026-10-11 新增，用户要求）：回显禁用 / 正常。
             口径与后端 is_disabled 一致 —— 禁用后 Mock 引擎返回 503，管理端照常可用。 -->
        <el-table-column label="状态" width="100" resizable>
          <template #default="{ row }">
            <el-tag
              :type="row.is_disabled ? 'danger' : 'success'"
              size="small"
              effect="light"
            >
              {{ row.is_disabled ? '已禁用' : '正常' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column v-if="!hideDesc" prop="description" label="描述" min-width="160" show-overflow-tooltip resizable />
        <el-table-column label="操作" width="220" fixed="right" align="right" resizable>
          <template #default="{ row }">
            <el-button type="primary" size="small" @click="openWorkbench(row)">工作台</el-button>
            <el-button v-if="canManage(row)" link type="primary" @click="openSettings(row)">设置</el-button>
          </template>
        </el-table-column>
      </el-table>
      </div>

      <!-- 分页走全局 .mp-pager；layout 去掉 total（操作栏已有「共 N 个」） -->
      <div class="mp-sec mp-pager">
        <el-pagination
          v-model:current-page="page"
          v-model:page-size="pageSize"
          :page-sizes="[20, 50, 100, 200]"
          :total="total"
          layout="prev, pager, next, sizes"
          @current-change="loadProjects"
          @size-change="onSizeChange"
        />
      </div>
    </div>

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
import { useContainerNarrow } from '@/utils/useContainerNarrow'
import { useRouter } from 'vue-router'
import { ElMessage, type FormInstance, type FormRules } from 'element-plus'
import { Plus, RefreshLeft, Search } from '@element-plus/icons-vue'

import AppShell from '@/components/AppShell.vue'
import {
  createProject,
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
/** 容器窄于 975 时藏「描述」列 —— 断点 = 藏掉它之后剩余列最小宽之和 + 5px 余量 */
/** `.mp-page` 卡片自身的 ref —— 收列标尺量的是它，不是视口（见 useContainerNarrow.ts） */
const pageRef = ref<HTMLElement>()
/** 主表 ref：容器宽度变化后让 EP 重算列宽（它的 observer 挂在表格自己身上，
    而表格被 min-width 钉住，容器单独变宽时不触发） */
const tableRef = ref<any>(null)
const hideDesc = useContainerNarrow(pageRef, 975, tableRef)
/** 容器窄于 815 时藏「路径前缀」列 —— 断点 = 藏掉它之后剩余列最小宽之和 + 5px 余量 */
const hideBasePath = useContainerNarrow(pageRef, 815, tableRef)
/** 容器窄于 695 时藏「编码」列 —— 断点 = 藏掉它之后剩余列最小宽之和 + 5px 余量 */
const hideCode = useContainerNarrow(pageRef, 695, tableRef)
/** 容器窄于 585 时藏「可见性」列 —— 断点 = 藏掉它之后剩余列最小宽之和 + 5px 余量 */
const hideVisibility = useContainerNarrow(pageRef, 585, tableRef)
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

/**
 * 重置：清空关键字 + 范围回「全部」+ 回第 1 页 + 查。
 * 2026-10-11 接入统一骨架时新增 —— 五页查询栏都是「查询/重置」成对，
 * 少一个就不统一。scope 必须一起回默认，只清 keyword 的话范围筛选还生效，
 * 用户看到的是「重置了但列表没变全」。
 */
function onResetFilters() {
  keyword.value = ''
  scope.value = 'all'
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
  // ⚠️ loading 必须置在**任何 await 之前**（2026-10-11 修「假空态」）。
  //    原先第一行是 `await auth.fetchUser()`，loadProjects() 里的
  //    `loading.value = true` 要等它跑完才执行 —— 首屏那段时间界面显示
  //    「暂无项目 / 共 0 个」且没有遮罩。先置 true 让遮罩立即盖上。
  loading.value = true
  if (!auth.user) {
    await auth.fetchUser()
  }
  await loadProjects()
})
</script>

<style scoped>
/* ⚠️ 2026-10-11：.surface / .toolbar / .count 三段整块删除 —— 本页接入统一
   骨架 .mp-* 后，卡片外壳、查询栏、计数分别由 theme.css 的 .mp-page /
   .mp-query / .mp-sel 承担（五页共用一份，本页不再自带）。
   .project-table / .project-pagination 的改动见下方保留段。 */

/* ★ 视图范围条（2026-10-11 从查询栏里独立出来，用户反馈「查询栏突兀变形」）。
   独立一行的理由：4 个 radio-button 合计约 320px，并回查询栏的 mp-grid 会把
   查询栏撑到 93~127px（其余五页 57~59px），且「label + 分段器」与其余页的
   「label + 输入框」不是一种节奏。独立后查询栏与其余五页完全同构。 */
.mp-scope {
  padding: 12px 20px;
  border-bottom: 1px solid var(--mp-color-border-light);
}

/* scope 分段：选中态走主色实心，强化"当前视图"感知 */
/* ⚠️ min-width:0 + nowrap + overflow-x：scope 有 4 个 radio-button（合计约 320px），
   容器窄于它时会撑破宽度。
   ⚠️ flex-wrap:nowrap 是承重的一条：EP 的 .el-radio-group 默认 flex-wrap:wrap，
   只写 overflow-x:auto 根本不生效（子项直接换行，scrollWidth 恒等于 clientWidth，
   实测 768/360 折成 4 行 120px，而且非单调 —— 560 时 1 行、414 时 2 行、768 时
   4 行）。nowrap 让子项溢出，overflow-x 才有东西可滚。 */
.scope-seg {
  min-width: 0;
  max-width: 100%;
  flex-wrap: nowrap;
  overflow-x: auto;
  scrollbar-width: none;
}
.scope-seg::-webkit-scrollbar { display: none; }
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
