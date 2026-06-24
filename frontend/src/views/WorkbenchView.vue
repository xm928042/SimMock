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
          <span class="wb-title">{{ project?.name || '加载中...' }}</span>
          <div class="wb-side-actions">
            <el-button-group>
              <el-tooltip content="调用日志" placement="bottom">
                <el-button
                  :type="isLogActive ? 'primary' : 'default'"
                  size="small"
                  @click="goLogs"
                >
                  <el-icon><document /></el-icon>
                </el-button>
              </el-tooltip>
              <el-tooltip content="项目设置" placement="bottom">
                <el-button size="small" @click="goSettings">
                  <el-icon><setting /></el-icon>
                </el-button>
              </el-tooltip>
              <el-tooltip content="用户手册" placement="bottom">
                <el-button size="small" @click="manualVisible = true">
                  <el-icon><reading /></el-icon>
                </el-button>
              </el-tooltip>
            </el-button-group>
          </div>
        </div>
        <directory-tree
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
import { Document, Reading, Setting } from '@element-plus/icons-vue'

import AppShell from '@/components/AppShell.vue'
import DirectoryTree from '@/components/workbench/DirectoryTree.vue'
import ManualDrawer from '@/components/workbench/ManualDrawer.vue'
import { getProject, type Project } from '@/api/projects'

const route = useRoute()
const router = useRouter()

const projectId = computed(() => Number(route.params.id))
const project = ref<Project | null>(null)
const manualVisible = ref(false)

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
  align-items: center;
  justify-content: space-between;
  padding: 10px 12px;
  border-bottom: 1px solid #ebeef5;
  background: #fafafa;
}

.wb-title {
  font-weight: 600;
  color: #303133;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  flex: 1;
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
