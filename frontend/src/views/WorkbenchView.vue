<!--
  项目工作台总框架：
    左侧：项目目录 / 接口树（DirectoryTree）
    右侧：根据子路由展示 接口详情 / 调用日志 / 空态

  这层组件只负责框架；树本身的逻辑、详情逻辑都在子组件里。
-->
<template>
  <app-shell>
    <div class="workbench">
      <aside class="wb-side">
        <div class="wb-side-head">
          <!-- 项目标题独占第一行，避免被右侧菜单挤成几个字 -->
          <div class="wb-title-row">
            <span class="wb-title-dot"></span>
            <span class="wb-title">{{ project?.name || '加载中...' }}</span>
          </div>
          <!--
            侧栏顶部操作菜单：图标 + 中文，比纯图标按钮容易看懂。
            横向排列；窄宽时会自动换行（项目设置 / 导出 / 导入 / 手册）。
            «日志» 单独高亮：进入日志视图时给一个 primary 软色背景。
          -->
          <nav class="wb-actions" role="toolbar" aria-label="项目操作">
            <button class="wb-action" :class="{ active: isLogActive }" @click="goLogs">
              <el-icon><document /></el-icon>
              <span>日志</span>
            </button>
            <button class="wb-action" @click="goSettings">
              <el-icon><setting /></el-icon>
              <span>设置</span>
            </button>
            <button class="wb-action" :disabled="exporting" @click="onExport">
              <el-icon><download /></el-icon>
              <span>导出</span>
            </button>
            <button class="wb-action" :disabled="importing" @click="onImportClick">
              <el-icon><upload /></el-icon>
              <span>导入</span>
            </button>
            <button class="wb-action" @click="manualVisible = true">
              <el-icon><reading /></el-icon>
              <span>手册</span>
            </button>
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

      <section class="wb-main">
        <router-view />
      </section>
    </div>

    <manual-drawer v-model:visible="manualVisible" />
  </app-shell>
</template>

<script setup lang="ts">
import { computed, onMounted, provide, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  Document,
  Download,
  Reading,
  Setting,
  Upload,
} from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import AppShell from '@/components/AppShell.vue'
import DirectoryTree from '@/components/workbench/DirectoryTree.vue'
import ManualDrawer from '@/components/workbench/ManualDrawer.vue'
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

onMounted(async () => {
  if (projectId.value) {
    const { data } = await getProject(projectId.value)
    project.value = data
  }
})

function onSelectApi(apiId: number) {
  router.push({
    name: 'workbench-api',
    params: { id: projectId.value, apiId },
  })
}

function goLogs() {
  router.push({ name: 'workbench-logs', params: { id: projectId.value } })
}

function goSettings() {
  router.push({ name: 'project-settings', params: { id: projectId.value } })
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
    a.download = `mockplant-${code}-${ts}.json`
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
    if (parsed.schema_version !== 1) {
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
        `example ${summary.examples_created}`,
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
  flex: 0 0 320px;
  background: #fff;
  border: 1px solid #ebeef5;
  border-radius: 4px;
  display: flex;
  flex-direction: column;
  overflow: hidden;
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
