<!--
  项目工作台总框架：
    左侧：项目目录 / 接口树（DirectoryTree）
    右侧：根据子路由展示 接口详情 / 调用日志 / 空态

  日志视图（workbench-logs）下隐藏左侧树：日志入口已在全局侧栏，
  树在此无操作意义，隐藏后日志表格独占整宽。用 v-show（而非 v-if），
  切回工作台时树状态（展开/选中/滚动）与数据都在，无需重拉。

  这层组件只负责框架；树本身的逻辑、详情逻辑都在子组件里。
-->
<template>
  <app-shell>
    <div class="workbench">
      <aside v-show="!isLogActive" class="wb-side" :style="{ width: sideWidth + 'px' }">
        <div class="wb-side-head">
          <!-- 项目标题独占第一行，避免被右侧菜单挤成几个字 -->
          <div class="wb-title-row">
            <span class="wb-title-dot"></span>
            <span class="wb-title">{{ project?.name || '加载中...' }}</span>
          </div>
          <!--
            侧栏顶部操作菜单（仅项目成员可见）：
              新建目录 / 新建接口 / 更多（…）
            「更多」下拉收纳低频项：导出 / 导入 / 数据银行。
            日志 / 设置 / 手册已移入全局左侧菜单，这里不再重复放。
          -->
          <nav v-if="canEditProject" class="wb-actions" role="toolbar" aria-label="项目操作">
            <button class="wb-action" @click="onCreateDir">
              <el-icon><folder-add /></el-icon>
              <span>新建目录</span>
            </button>
            <button class="wb-action" @click="onCreateApi">
              <el-icon><plus /></el-icon>
              <span>新建接口</span>
            </button>
            <el-dropdown trigger="click" @command="onMoreCommand">
              <button class="wb-action">
                <el-icon><more-filled /></el-icon>
                <span>更多</span>
              </button>
              <template #dropdown>
                <el-dropdown-menu>
                  <el-dropdown-item command="export" :disabled="exporting">
                    <el-icon><download /></el-icon>导出
                  </el-dropdown-item>
                  <el-dropdown-item command="import" :disabled="importing">
                    <el-icon><upload /></el-icon>导入
                  </el-dropdown-item>
                  <el-dropdown-item command="bank">
                    <el-icon><coin /></el-icon>数据银行
                  </el-dropdown-item>
                </el-dropdown-menu>
              </template>
            </el-dropdown>
          </nav>
        </div>
        <!--
          隐藏的文件选择器：点导入按钮触发 click，文件 change 后再走 onImportFile
        -->
        <input
          ref="fileInputRef"
          type="file"
          accept=".json,application/json"
          class="hidden-file-input"
          @change="onImportFile"
        />
      <directory-tree
        ref="treeRef"
        :project-id="projectId"
        :selected-api-id="selectedApiId"
        :readonly="!canEditProject"
        @select="onSelectApi"
      />
      </aside>

      <!-- 拖拽调整宽度的手柄（日志视图无侧栏时一并隐藏） -->
      <div
        v-show="!isLogActive"
        class="wb-resize-handle"
        @mousedown="onResizeStart"
        @dblclick="resetSideWidth"
      ></div>

      <section class="wb-main">
        <router-view />
      </section>
    </div>

    <data-bank-drawer
      v-if="bankVisible"
      v-model:visible="bankVisible"
      :project-id="projectId || 0"
      :readonly="!canEditProject"
    />
  </app-shell>
</template>

<script setup lang="ts">
import { computed, onMounted, provide, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  Coin,
  Download,
  FolderAdd,
  MoreFilled,
  Plus,
  Upload,
} from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import AppShell from '@/components/AppShell.vue'
import DirectoryTree from '@/components/workbench/DirectoryTree.vue'
import DataBankDrawer from '@/components/workbench/DataBankDrawer.vue'
import { getProject, type Project } from '@/api/projects'
import { listMembers } from '@/api/members'
import { useAuthStore } from '@/stores/auth'
import {
  exportProject,
  importProject,
  type PortExport,
} from '@/api/port'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()

const projectId = computed(() => Number(route.params.id))
const project = ref<Project | null>(null)
/** 项目成员 user_id 缓存（判断可编辑用；公开项目访客不在里面） */
const strictMemberIds = ref<number[]>([])

/**
 * 内容可编辑：管理员 / 负责人 / 成员。公开项目访客只能查看 + 试一试。
 * 后端写接口有 require_member_strict 兜底，这里只控制 UI 显隐。
 */
const canEditProject = computed(() => {
  const u = auth.user
  if (!u) return false
  if (u.is_admin) return true
  if (project.value && project.value.owner_id === u.id) return true
  return strictMemberIds.value.includes(u.id)
})
const bankVisible = ref(false)

// 侧栏宽度拖拽
const sideWidth = ref(320)
const isResizing = ref(false)
const SIDEBAR_MIN = 200
const SIDEBAR_MAX = 600

function onResizeStart(e: MouseEvent) {
  e.preventDefault()
  isResizing.value = true
  const startX = e.clientX
  const startWidth = sideWidth.value

  function onMouseMove(moveEvent: MouseEvent) {
    const delta = moveEvent.clientX - startX
    const newWidth = Math.min(SIDEBAR_MAX, Math.max(SIDEBAR_MIN, startWidth + delta))
    sideWidth.value = newWidth
  }

  function onMouseUp() {
    isResizing.value = false
    document.removeEventListener('mousemove', onMouseMove)
    document.removeEventListener('mouseup', onMouseUp)
    document.body.style.cursor = ''
    document.body.style.userSelect = ''
  }

  document.body.style.cursor = 'col-resize'
  document.body.style.userSelect = 'none'
  document.addEventListener('mousemove', onMouseMove)
  document.addEventListener('mouseup', onMouseUp)
}

function resetSideWidth() {
  sideWidth.value = 320
}
const exporting = ref(false)
const importing = ref(false)
const fileInputRef = ref<HTMLInputElement | null>(null)
const treeRef = ref<InstanceType<typeof DirectoryTree> | null>(null)

/**
 * 把 project 注入到下游：ApiDetailView 需要 project.base_path 来拼 mock URL。
 * 用 provide 而不是 props，因为中间隔了 router-view，props drilling 麻烦。
 */
provide('workbenchProject', project)
/** 内容可编辑态：详情/树/银行等只读模式共用 */
provide('canEditProject', canEditProject)

// 当前选中的接口 id（用来高亮树节点）；从路由参数读
const selectedApiId = computed(() =>
  route.params.apiId ? Number(route.params.apiId) : null,
)
const isLogActive = computed(() => route.name === 'workbench-logs')

onMounted(async () => {
  if (!auth.user) {
    await auth.fetchUser()
  }
  if (projectId.value) {
    const { data } = await getProject(projectId.value)
    project.value = data
    try {
      const { data: members } = await listMembers(projectId.value)
      strictMemberIds.value = members.map((m) => m.user_id)
    } catch {
      /* 非成员看公开项目也允许失败，可编辑态按访客处理 */
      strictMemberIds.value = []
    }
  }
})

function onSelectApi(apiId: number) {
  router.push({
    name: 'workbench-api',
    params: { id: projectId.value, apiId },
  })
}

/**
 * 顶部「新建目录 / 新建接口」按钮：直接调 DirectoryTree 暴露的 prompt 方法，
 * 在根节点（parentId=0）下创建。这样让"建一个全新目录/接口"这种高频操作
 * 始终一键可达，不必再走右键菜单或工具条小图标。
 */
function onCreateDir() {
  if (!canEditProject.value) return
  treeRef.value?.promptCreateDir?.(0)
}
function onCreateApi() {
  if (!canEditProject.value) return
  treeRef.value?.promptCreateApi?.(0)
}

/** 「更多」下拉的命令分发：导出 / 导入 / 数据银行（日志/设置/手册已移入全局菜单） */
function onMoreCommand(cmd: string) {
  if (cmd === 'export') onExport()
  else if (cmd === 'import' && canEditProject.value) onImportClick()
  else if (cmd === 'bank') bankVisible.value = true
}

/**
 * 导出：调后端 export 拿到完整快照 → 在浏览器侧拼成 Blob 触发下载。
 * 文件名带项目 code + 时间戳，便于多次导出区分。
 */
async function onExport() {
  if (!projectId.value) return
  exporting.value = true
  try {
    const { data } = await exportProject(projectId.value)
    const blob = new Blob([JSON.stringify(data, null, 2)], {
      type: 'application/json',
    })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    const code = (data.project as { code?: string }).code || 'project'
    // 时间戳精确到秒，避免一次性多次导出文件覆盖
    const ts = new Date()
      .toISOString()
      .replace(/[:.]/g, '-')
      .slice(0, 19)
    a.href = url
    a.download = `mockapi-${code}-${ts}.json`
    document.body.appendChild(a)
    a.click()
    document.body.removeChild(a)
    URL.revokeObjectURL(url)
    ElMessage.success('已导出 JSON 文件')
  } finally {
    exporting.value = false
  }
}

/** 点导入按钮：触发隐藏 input 的文件选择对话框。*/
function onImportClick() {
  fileInputRef.value?.click()
}

/**
 * 文件选完后的处理：读文件 → 解析 JSON → 调后端 import →
 * 弹摘要 → 重拉树。中间任何一步出错都给一个明确提示。
 */
async function onImportFile(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  // 清空 value 防止下次选同一个文件不触发 change
  input.value = ''
  if (!file) return
  importing.value = true
  try {
    const text = await file.text()
    let parsed: PortExport
    try {
      parsed = JSON.parse(text) as PortExport
    } catch (e) {
      ElMessage.error('文件不是合法 JSON')
      return
    }
    if (parsed.schema_version !== 1 && parsed.schema_version !== 2) {
      ElMessage.error(`不支持的 schema_version=${parsed.schema_version}`)
      return
    }
    await ElMessageBox.confirm(
      `将把该 JSON 中的 ${(parsed.apis || []).length} 个接口` +
        `合并到当前项目，path 冲突会自动加 -copy 后缀，确认导入？`,
      '导入项目',
      { type: 'warning' },
    ).catch(() => {
      throw new Error('CANCEL')
    })
    const { data: summary } = await importProject(projectId.value, parsed)
    ElMessage.success(
      `导入完成：新建目录 ${summary.directories_created}，` +
        `接口 ${summary.apis_created}（改名 ${summary.apis_renamed}），` +
        `Stub ${summary.examples_created}`,
    )
    await treeRef.value?.reload()
  } catch (e) {
    if (e instanceof Error && e.message === 'CANCEL') return
    // 其它异常由 axios 拦截器统一弹错误，这里不重复
  } finally {
    importing.value = false
  }
}
</script>

<style scoped>
.workbench {
  display: flex;
  gap: 16px;
  /* 撑满 app-main 纵向剩余空间（app-main 已是纵向 flex）；
   * min-height 保留做兜底，防非 flex 上下文 */
  flex: 1;
  min-height: calc(100vh - 64px - 48px - 56px);
}

.wb-side {
  flex: 0 0 auto;
  width: 320px;
  background: #fff;
  border: 1px solid #ebeef5;
  border-radius: var(--mp-radius-md);
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.wb-resize-handle {
  flex: 0 0 4px;
  width: 4px;
  cursor: col-resize;
  background: transparent;
  transition: background 150ms ease;
  position: relative;
}
.wb-resize-handle:hover,
.wb-resize-handle:active {
  background: var(--mp-color-primary);
  opacity: 0.4;
}

.wb-side-head {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px 12px 10px;
  border-bottom: 1px solid var(--mp-color-border-light);
  background: var(--mp-color-bg-card);
}
.hidden-file-input {
  position: absolute;
  width: 0;
  height: 0;
  opacity: 0;
  overflow: hidden;
  pointer-events: none;
}

.wb-title-row {
  display: flex;
  align-items: center;
  gap: 8px;
}
.wb-title-dot {
  width: 8px;
  height: 8px;
  border-radius: 2px;
  background: var(--mp-color-primary);
  box-shadow: 0 0 0 2px var(--mp-color-primary-soft);
  flex: 0 0 auto;
}
.wb-title {
  font-weight: 600;
  font-size: 14px;
  color: var(--mp-color-text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  flex: 1;
}

/*
 * 侧栏顶部菜单：图标+中文按钮，hover 走主色 soft，active 是当前路由（日志）。
 * 用原生 button 而不是 el-button，控制更细，也避免 el-button-group 把图标尺寸固定死。
 */
.wb-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}
.wb-action {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 10px;
  font-size: 12.5px;
  font-weight: 500;
  color: var(--mp-color-text-regular);
  background: transparent;
  border: 1px solid transparent;
  border-radius: 6px;
  cursor: pointer;
  transition: background 180ms ease, color 180ms ease;
}
.wb-action:hover {
  background: var(--mp-color-bg-soft);
  color: var(--mp-color-text-primary);
}
.wb-action:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}
.wb-action.active {
  background: var(--mp-color-primary-soft);
  color: var(--mp-color-primary);
}


.wb-main {
  flex: 1;
  background: #fff;
  border: 1px solid #ebeef5;
  border-radius: var(--mp-radius-md);
  min-width: 0;
  display: flex;
  flex-direction: column;
}
</style>
