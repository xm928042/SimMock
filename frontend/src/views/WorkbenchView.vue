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
    <div class="workbench" :class="{ 'is-narrow': isNarrow }">
      <aside
        v-show="!isLogActive && (!isNarrow || sideOverlayOpen)"
        class="wb-side"
        :class="{ 'wb-side--overlay': isNarrow }"
        :style="isNarrow ? undefined : { width: sideWidth + 'px' }"
      >
        <div class="wb-side-head">
          <!-- 项目标题独占第一行，避免被右侧菜单挤成几个字 -->
          <div class="wb-title-row">
            <span class="wb-title-dot"></span>
            <span class="wb-title">{{ project?.name || '加载中...' }}</span>
          </div>
          <!--
            侧栏顶部操作菜单：
              成员：新建目录 / 新建接口 / 更多（…）
              访客（REQ-057）：按钮保留但禁用，tooltip 解释原因并指向申请入口，
              避免"按钮消失不知找谁"。
            「更多」下拉收纳低频项：导出 / 导入 / 数据银行。
            日志 / 设置 / 手册已移入全局左侧菜单，这里不再重复放。
          -->
          <nav class="wb-actions" role="toolbar" aria-label="项目操作">
            <el-tooltip
              :content="canEditProject ? '在根节点下新建目录' : '公开项目仅成员可编辑，可到项目设置页申请加入'"
              placement="bottom"
            >
              <span>
                <button class="wb-action" :disabled="!canEditProject" @click="onCreateDir">
                  <el-icon><folder-add /></el-icon>
                  <span>新建目录</span>
                </button>
              </span>
            </el-tooltip>
            <el-tooltip
              :content="canEditProject ? '在根节点下新建接口' : '公开项目仅成员可编辑，可到项目设置页申请加入'"
              placement="bottom"
            >
              <span>
                <button class="wb-action" :disabled="!canEditProject" @click="onCreateApi">
                  <el-icon><plus /></el-icon>
                  <span>新建接口</span>
                </button>
              </span>
            </el-tooltip>
            <el-dropdown v-if="canEditProject" trigger="click" @command="onMoreCommand">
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
        <!-- REQ-063：窄屏下目录收成浮层，此按钮重新打开 -->
        <button
          v-if="isNarrow && !isLogActive && !sideOverlayOpen"
          class="wb-dir-fab"
          @click="sideOverlayOpen = true"
        >
          <el-icon><fold /></el-icon><span>目录</span>
        </button>
        <router-view @api-basic-saved="treeRef?.reload()" />
      </section>
    </div>
    <div
      v-if="isNarrow && sideOverlayOpen && !isLogActive"
      class="wb-side-mask"
      @click="sideOverlayOpen = false"
    />

    <data-bank-drawer
      v-if="bankVisible"
      v-model:visible="bankVisible"
      :project-id="projectId || 0"
      :readonly="!canEditProject"
    />

    <!-- 导入三步向导之预览：新增清单 / 冲突清单 + 策略三选 -->
    <el-dialog
      v-model="importDialogVisible"
      title="导入预览"
      width="640px"
      :close-on-click-modal="false"
    >
      <div v-if="importPreview" class="import-preview">
        <div class="ip-summary">
          新增 {{ importPreview.new_apis.length }} 个接口，
          冲突 {{ importPreview.conflicts.length }} 个
        </div>
        <div class="ip-strategy">
          <span class="ip-label">冲突策略：</span>
          <el-radio-group v-model="importStrategy" size="small" :disabled="importPreview.conflicts.length === 0">
            <el-radio-button label="rename">改名导入</el-radio-button>
            <el-radio-button label="skip">跳过冲突</el-radio-button>
            <el-radio-button label="overwrite">覆盖旧接口</el-radio-button>
          </el-radio-group>
        </div>
        <el-alert
          v-if="importStrategy === 'overwrite' && importPreview.conflicts.length > 0"
          type="error"
          :closable="false"
          show-icon
          class="ip-warn"
        >
          <template #title>覆盖将删除旧接口及其全部响应模板（可审计追溯），请确认</template>
        </el-alert>
        <div v-if="importPreview.conflicts.length > 0" class="ip-section">
          <div class="ip-section-title">冲突（{{ importPreview.conflicts.length }}）</div>
          <el-table :data="importPreview.conflicts" size="small" max-height="220">
            <el-table-column prop="method" label="方法" width="80" />
            <el-table-column prop="path" label="路径" min-width="160" />
            <el-table-column label="既有 → 导入" min-width="180">
              <template #default="{ row }">
                {{ row.existing_name || '（未命名）' }}（{{ row.existing_examples }} 模板）
                →
                {{ row.incoming_name || '（未命名）' }}（{{ row.incoming_examples }} 模板）
              </template>
            </el-table-column>
          </el-table>
        </div>
        <div v-if="importPreview.new_apis.length > 0" class="ip-section">
          <div class="ip-section-title">新增（{{ importPreview.new_apis.length }}）</div>
          <el-table :data="importPreview.new_apis" size="small" max-height="180">
            <el-table-column prop="method" label="方法" width="80" />
            <el-table-column prop="path" label="路径" min-width="160" />
            <el-table-column prop="name" label="名称" min-width="140" />
            <el-table-column prop="incoming_examples" label="模板数" width="80" />
          </el-table>
        </div>
      </div>
      <template #footer>
        <el-button @click="importDialogVisible = false">取消</el-button>
        <el-button
          :type="importStrategy === 'overwrite' ? 'danger' : 'primary'"
          :loading="importConfirming"
          @click="onConfirmImport"
        >
          确认导入
        </el-button>
      </template>
    </el-dialog>
  </app-shell>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, provide, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  Coin,
  Download,
  Fold,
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
  importOpenApi,
  importProject,
  previewImport,
  type PortConflictStrategy,
  type PortExport,
  type PortImportPreview,
} from '@/api/port'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()

const projectId = computed(() => Number(route.params.id))
const project = ref<Project | null>(null)
/** 项目成员 user_id 缓存（判断可编辑用；公开项目访客不在里面） */
const strictMemberIds = ref<number[]>([])
/** 可写成员 user_id（viewer 只读，不在里面） */
const writableMemberIds = ref<number[]>([])

/**
 * 内容可编辑：管理员 / 负责人 / 可写成员。viewer 与公开访客只能查看 + 试一试。
 * 后端写接口有 require_member_strict 兜底，这里只控制 UI 显隐。
 */
const canEditProject = computed(() => {
  const u = auth.user
  if (!u) return false
  if (u.is_admin) return true
  if (project.value && project.value.owner_id === u.id) return true
  return writableMemberIds.value.includes(u.id)
})
const bankVisible = ref(false)

// 侧栏宽度拖拽（REQ-004：按项目持久化到 localStorage）
const sideWidth = ref(320)
const isResizing = ref(false)
const SIDEBAR_MIN = 200
const SIDEBAR_MAX = 600
function sideWidthKey(): string {
  return `simmock:side-width:${projectId.value || 0}`
}
function loadSideWidth() {
  try {
    const v = Number(localStorage.getItem(sideWidthKey()))
    if (Number.isFinite(v)) sideWidth.value = Math.min(SIDEBAR_MAX, Math.max(SIDEBAR_MIN, v))
  } catch { /* ignore */ }
}
function saveSideWidth() {
  try {
    localStorage.setItem(sideWidthKey(), String(sideWidth.value))
  } catch { /* ignore */ }
}
loadSideWidth()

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
    saveSideWidth()
  }

  document.body.style.cursor = 'col-resize'
  document.body.style.userSelect = 'none'
  document.addEventListener('mousemove', onMouseMove)
  document.addEventListener('mouseup', onMouseUp)
}

function resetSideWidth() {
  sideWidth.value = 320
  saveSideWidth()
}
// 切项目时按项目恢复宽度
watch(projectId, () => {
  loadSideWidth()
})

/**
 * REQ-063 窄屏（<1100px）：目录树收成浮层，选接口后自动收起。
 * isNarrow 跟随窗口宽度；切回宽屏自动关闭浮层态。
 */
const isNarrow = ref(typeof window !== 'undefined' ? window.innerWidth < 1100 : false)
const sideOverlayOpen = ref(false)
function onWindowResize() {
  const narrow = window.innerWidth < 1100
  if (narrow !== isNarrow.value) {
    isNarrow.value = narrow
    if (!narrow) sideOverlayOpen.value = false
  }
}
onMounted(() => {
  window.addEventListener('resize', onWindowResize)
})
onBeforeUnmount(() => {
  window.removeEventListener('resize', onWindowResize)
})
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
      writableMemberIds.value = members
        .filter((m) => m.role !== 'viewer')
        .map((m) => m.user_id)
    } catch {
      /* 非成员看公开项目也允许失败，可编辑态按访客处理 */
      strictMemberIds.value = []
      writableMemberIds.value = []
    }
  }
})

function onSelectApi(apiId: number) {
  if (isNarrow.value) sideOverlayOpen.value = false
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
 * 文件选完后的处理（三步向导）：
 * 1. 读文件 → 解析 JSON（格式错直接报错）
 * 2. 调后端 import-preview → 弹预览框（新增清单/冲突清单 + 策略三选）
 * 3. 确认 → 按策略导入 → 弹摘要 → 重拉树
 */
const importDialogVisible = ref(false)
const importPreview = ref<PortImportPreview | null>(null)
const importStrategy = ref<PortConflictStrategy>('rename')
const importPayload = ref<PortExport | null>(null)
const importConfirming = ref(false)

async function onImportFile(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  // 清空 value 防止下次选同一个文件不触发 change
  input.value = ''
  if (!file) return
  importing.value = true
  try {
    // REQ-046：前端 10MB 预警，超限不读文件直接拒
    if (file.size > 10 * 1024 * 1024) {
      ElMessage.error('文件超过 10MB 上限，请拆分后导入')
      return
    }
    const text = await file.text()
    let parsed: PortExport
    try {
      parsed = JSON.parse(text) as PortExport
    } catch (e) {
      ElMessage.error('文件不是合法 JSON')
      return
    }
    if (parsed.schema_version !== 1 && parsed.schema_version !== 2 && !(parsed as any).openapi) {
      ElMessage.error(`不支持的文件格式（原生 schema_version=1/2，或 OpenAPI 3）`)
      return
    }
    // REQ-043：OpenAPI 专线（无预览，冲突按改名；可在导入后到列表整理）
    if ((parsed as any).openapi) {
      const nPaths = Object.keys((parsed as any).paths || {}).length
      try {
        await ElMessageBox.confirm(
          `检测到 OpenAPI ${String((parsed as any).openapi)}，含 ${nPaths} 个路径，` +
            `将按原生规则导入（path 冲突自动改名），确认？`,
          '导入 OpenAPI',
          { type: 'info', confirmButtonText: '确认导入', cancelButtonText: '取消' },
        )
      } catch { return }
      importing.value = true
      try {
        const { data: summary } = await importOpenApi(projectId.value, parsed as any)
        ElMessage.success(
          `OpenAPI 导入完成：接口 ${summary.apis_created}（改名 ${summary.apis_renamed}），` +
            `Stub ${summary.examples_created}`,
        )
        await treeRef.value?.reload()
      } finally {
        importing.value = false
      }
      return
    }
    const { data: preview } = await previewImport(projectId.value, parsed)
    importPayload.value = parsed
    importPreview.value = preview
    // 无冲突时策略无意义，锁死改名（与旧行为一致）
    importStrategy.value = 'rename'
    importDialogVisible.value = true
  } catch (e) {
    // 异常由 axios 拦截器统一弹错误，这里不重复
  } finally {
    importing.value = false
  }
}

/** 预览框确认：按所选策略执行导入 */
async function onConfirmImport() {
  if (!importPayload.value) return
  importConfirming.value = true
  try {
    const { data: summary } = await importProject(
      projectId.value, importPayload.value, importStrategy.value,
    )
    const parts = [
      `新建目录 ${summary.directories_created}`,
      `接口 ${summary.apis_created}`,
    ]
    if (summary.apis_renamed) parts.push(`改名 ${summary.apis_renamed}`)
    if (summary.apis_skipped) parts.push(`跳过 ${summary.apis_skipped}`)
    if (summary.apis_overwritten) parts.push(`覆盖 ${summary.apis_overwritten}`)
    parts.push(`Stub ${summary.examples_created}`)
    ElMessage.success(`导入完成：${parts.join('，')}`)
    if ((summary.warnings || []).length > 0) {
      ElMessage.warning({
        message: `注意：${summary.warnings[0]}` +
          (summary.warnings.length > 1 ? `（等 ${summary.warnings.length} 项）` : ''),
        duration: 8000,
        showClose: true,
      })
    }
    importDialogVisible.value = false
    importPayload.value = null
    await treeRef.value?.reload()
  } catch (e) {
    // 异常由 axios 拦截器统一弹错误，这里不重复
  } finally {
    importConfirming.value = false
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
/* REQ-063：窄屏目录浮层 */
.wb-side--overlay {
  position: fixed;
  top: 0;
  bottom: 0;
  left: 64px;
  z-index: 100;
  width: 300px !important;
  background: #fff;
  box-shadow: 8px 0 24px rgba(15, 23, 42, 0.16);
}
.wb-side-mask {
  position: fixed;
  inset: 0;
  z-index: 99;
  background: rgba(15, 23, 42, 0.35);
}
.wb-dir-fab {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  margin-bottom: 8px;
  padding: 6px 12px;
  font-size: 13px;
  color: #409eff;
  background: #ecf5ff;
  border: 1px solid #d9ecff;
  border-radius: 6px;
  cursor: pointer;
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
  pointer-events: none;
}
/* 导入预览框 */
.import-preview .ip-summary {
  font-size: 13px;
  color: #606266;
  margin-bottom: 12px;
}
.import-preview .ip-strategy {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 12px;
}
.import-preview .ip-label {
  font-size: 13px;
  color: #303133;
  flex-shrink: 0;
}
.import-preview .ip-warn {
  margin-bottom: 12px;
}
.import-preview .ip-section {
  margin-top: 12px;
}
.import-preview .ip-section-title {
  font-size: 13px;
  font-weight: 600;
  margin-bottom: 6px;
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
