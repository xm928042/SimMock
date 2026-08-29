<!--
  项目工作台总框架：
    左侧：项目目录 / 接口树（DirectoryTree）
    右侧：根据子路由展示 接口详情 / 调用日志 / 空态

  这层组件只负责框架；树本身的逻辑、详情逻辑都在子组件里。
-->
<template>
  <app-shell>
    <div class="workbench">
      <aside class="wb-side" :style="{ width: sideWidth + 'px' }">
        <div class="wb-side-head">
          <!-- 项目标题独占第一行，避免被右侧菜单挤成几个字 -->
          <div class="wb-title-row">
            <span class="wb-title-dot"></span>
            <span class="wb-title">{{ project?.name || '加载中...' }}</span>
          </div>
          <!--
            侧栏顶部操作菜单（始终 4 个按钮）：
              新建目录 / 新建接口 / 更多（…）
            其中「更多」下拉收纳低频项：日志 / 设置 / 导出 / 导入 / 手册，
            避免顶部塞 5+ 个按钮拥挤、还要换行的问题。
            当前若处于「日志」视图，「更多」按钮会保持 primary 软色高亮，
            提示用户当前所在位置。
          -->
          <nav class="wb-actions" role="toolbar" aria-label="项目操作">
            <button class="wb-action" @click="onCreateDir">
              <el-icon><folder-add /></el-icon>
              <span>新建目录</span>
            </button>
            <button class="wb-action" @click="onCreateApi">
              <el-icon><plus /></el-icon>
              <span>新建接口</span>
            </button>
            <el-dropdown trigger="click" @command="onMoreCommand">
              <button class="wb-action" :class="{ active: isLogActive }">
                <el-icon><more-filled /></el-icon>
                <span>更多</span>
              </button>
              <template #dropdown>
                <el-dropdown-menu>
                  <el-dropdown-item command="logs">
                    <el-icon><document /></el-icon>日志
                  </el-dropdown-item>
                  <el-dropdown-item command="settings">
                    <el-icon><setting /></el-icon>设置
                  </el-dropdown-item>
                  <el-dropdown-item command="export" :disabled="exporting">
                    <el-icon><download /></el-icon>导出
                  </el-dropdown-item>
                  <el-dropdown-item command="import" :disabled="importing">
                    <el-icon><upload /></el-icon>导入
                  </el-dropdown-item>
                  <el-dropdown-item command="bank">
                    <el-icon><coin /></el-icon>数据银行
                  </el-dropdown-item>
                  <el-dropdown-item command="manual" divided>
                    <el-icon><reading /></el-icon>手册
                  </el-dropdown-item>
                </el-dropdown-menu>
              </template>
            </el-dropdown>
          </nav>
          <!--
            隐藏的文件选择器：点导入按钮触发 click，文件 change 后再走 onImportFile
          -->
          <input
            ref="fileInputRef"
            type="file"
            accept=".json,application/json"
            style="display: none"
            @change="onImportFile"
          />
        </div>
      <directory-tree
        ref="treeRef"
        :project-id="projectId"
        :selected-api-id="selectedApiId"
        @select="onSelectApi"
      />
      </aside>

      <!-- 拖拽调整宽度的手柄 -->
      <div
        class="wb-resize-handle"
        @mousedown="onResizeStart"
        @dblclick="resetSideWidth"
      ></div>

      <section class="wb-main">
        <router-view />
      </section>
    </div>

    <manual-drawer v-if="manualVisible" v-model:visible="manualVisible" :anchor="manualAnchor" />
    <data-bank-drawer
      v-if="bankVisible"
      v-model:visible="bankVisible"
      :project-id="projectId || 0"
    />
  </app-shell>
</template>

<script setup lang="ts">
import { computed, onMounted, provide, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  Coin,
  Document,
  Download,
  FolderAdd,
  MoreFilled,
  Plus,
  Reading,
  Setting,
  Upload,
} from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import AppShell from '@/components/AppShell.vue'
import DirectoryTree from '@/components/workbench/DirectoryTree.vue'
import ManualDrawer from '@/components/workbench/ManualDrawer.vue'
import DataBankDrawer from '@/components/workbench/DataBankDrawer.vue'
import { getProject, type Project } from '@/api/projects'
import {
  exportProject,
  importProject,
  type PortExport,
} from '@/api/port'

const route = useRoute()
const router = useRouter()

const projectId = computed(() => Number(route.params.id))
const project = ref<Project | null>(null)
const manualVisible = ref(false)
const manualAnchor = ref<string>('')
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

/**
 * 提供给子组件用的手册打开器：任何深层组件 inject('openManual') 后即可
 * 传入 anchor（heading slug）打开手册并滚到相应小节。
 * 传空表示打开手册首页。
 */
function openManual(anchor: string = '') {
  manualAnchor.value = anchor
  if (!manualVisible.value) {
    manualVisible.value = true
  } else {
    // 已经打开，只更新 anchor
    manualVisible.value = false
    setTimeout(() => { manualVisible.value = true }, 100)
  }
}
provide('openManual', openManual)
const exporting = ref(false)
const importing = ref(false)
const fileInputRef = ref<HTMLInputElement | null>(null)
const treeRef = ref<InstanceType<typeof DirectoryTree> | null>(null)

/**
 * 把 project 注入到下游：ApiDetailView 需要 project.base_path 来拼 mock URL。
 * 用 provide 而不是 props，因为中间隔了 router-view，props drilling 麻烦。
 */
provide('workbenchProject', project)

// 当前选中的接口 id（用来高亮树节点）；从路由参数读
const selectedApiId = computed(() =>
  route.params.apiId ? Number(route.params.apiId) : null,
)
const isLogActive = computed(() => route.name === 'workbench-logs')

// 路由变化时自动关闭手册抽屉
watch(() => route.fullPath, () => {
  manualVisible.value = false
})

onMounted(async () => {
  if (projectId.value) {
    const { data } = await getProject(projectId.value)
    project.value = data
  }
})

function onSelectApi(apiId: number) {
  // 切接口时关闭可能打开的手册抽屉，避免遮罩残留遮挡 header
  manualVisible.value = false
  router.push({
    name: 'workbench-api',
    params: { id: projectId.value, apiId },
  })
}

function goLogs() {
  manualVisible.value = false
  router.push({ name: 'workbench-logs', params: { id: projectId.value } })
}

function goSettings() {
  router.push({ name: 'project-settings', params: { id: projectId.value } })
}

/**
 * 顶部「新建目录 / 新建接口」按钮：直接调 DirectoryTree 暴露的 prompt 方法，
 * 在根节点（parentId=0）下创建。这样让"建一个全新目录/接口"这种高频操作
 * 始终一键可达，不必再走右键菜单或工具条小图标。
 */
function onCreateDir() {
  treeRef.value?.promptCreateDir?.(0)
}
function onCreateApi() {
  treeRef.value?.promptCreateApi?.(0)
}

/** 「更多」下拉的命令分发：把低频操作统一收进同一个 dropdown */
function onMoreCommand(cmd: string) {
  if (cmd === 'logs') goLogs()
  else if (cmd === 'settings') goSettings()
  else if (cmd === 'export') onExport()
  else if (cmd === 'import') onImportClick()
  else if (cmd === 'bank') bankVisible.value = true
  else if (cmd === 'manual') openManual('')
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
  /* 撑满 app-main 内的可用空间；64px 头 + 24px*2 内边距 + 面包屑 ~ 56px */
  min-height: calc(100vh - 64px - 48px - 56px);
}

.wb-side {
  flex: 0 0 auto;
  width: 320px;
  background: #fff;
  border: 1px solid #ebeef5;
  border-radius: 4px;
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
  border-radius: 4px;
  min-width: 0;
  display: flex;
  flex-direction: column;
}
</style>
