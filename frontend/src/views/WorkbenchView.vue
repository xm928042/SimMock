<!--
  项目工作台总框架：
    左侧：项目目录 / 接口树（DirectoryTree）
    右侧：根据子路由展示 接口详情 / 调用日志 / 空态

  **四个「不针对某个接口」的页面走全屏**（`isFullWidthRoute`）：调用日志、
  全局变量、资源库、调用统计。它们与接口树没有操作关系——日志/变量/资源/统计
  都从属于当前项目，树在这里既选不中什么、也改不了什么，留着只是把内容挤窄。
  于是隐藏左栏，让表格/图表独占整宽。
  ⚠️ 调用统计是 2026-10-29 补进来的（用户截图圈出左栏：「调用统计里不展示
  接口目录，与其余页面保持一致」）——它和调用日志是同一类页面，此前被漏掉。

  用 `v-show`（而非 `v-if`）是关键：切回工作台时树状态（展开/选中/滚动）
  与数据都还在，无需重拉、也不会闪一下。

  这层组件只负责框架；树本身的逻辑、详情逻辑都在子组件里。
-->
<template>
  <app-shell>
    <div class="workbench" :class="{ 'is-narrow': isNarrow }">
      <!--
        三段式感应条（嵌入式，无浮层）：
        - 上段悬停只展 API 目录，下段悬停只展响应模板，中段太极悬停同时展两边
        - 每段独立悬停开关：开=长亮+悬停有效，关=暗+悬停无效；点击该段切换开关
        - 悬停上方 show 对应描述 tooltip；三段互斥（同时只展一边，太极态除外）
      -->
      <div
        v-show="!isFullWidthRoute && !isNarrow"
        class="mp-peek-rail mp-peek-rail--3seg"
        role="group"
        :aria-label="t('workbench.sensorAria')"
      >
        <!-- 上段：API 目录 -->
        <div
          class="mp-seg mp-seg--dir"
          :class="{ 'is-on': segDirOn, 'is-hot': hotSeg === 'dir' }"
          :title="segDirOn ? t('workbench.dirHoverOn') : t('workbench.dirHoverOff')"
          role="button"
          :aria-label="t('workbench.dirHoverAria')"
          tabindex="0"
          @mouseenter="onSegEnter('dir')"
          @mouseleave="onSegLeave('dir')"
          @click="toggleSeg('dir')"
          @keydown.enter="toggleSeg('dir')"
        ></div>
        <!-- 中段：太极（悬停同时展两边；点击同时开/关两边开关） -->
        <div
          class="mp-seg mp-seg--taiji"
          :class="{ 'is-hot-dir': hotSeg === 'dir' || hotSeg === 'taiji', 'is-hot-stub': hotSeg === 'stub' || hotSeg === 'taiji' }"
          :title="taijiActive ? t('workbench.bothOpen') : t('workbench.bothClosed')"
          role="button"
          :aria-label="t('workbench.bothAria')"
          tabindex="0"
          @mouseenter="onSegEnter('taiji')"
          @mouseleave="onSegLeave('taiji')"
          @click="toggleTaiji"
          @keydown.enter="toggleTaiji"
        >
          <span class="mp-peek-pill mp-sysicons" :class="{ 'is-active': taijiActive }">
            <span
              class="mp-sysicon mp-sysicon--dir"
              :class="{ 'is-on': segDirOn, 'is-hot': hotSeg === 'dir' || hotSeg === 'taiji' }"
            ><el-icon><fold /></el-icon></span>
            <span
              class="mp-sysicon mp-sysicon--stub"
              :class="{ 'is-on': segStubOn, 'is-hot': hotSeg === 'stub' || hotSeg === 'taiji' }"
            ><el-icon><document /></el-icon></span>
          </span>
        </div>
        <!-- 下段：响应模板 -->
        <div
          class="mp-seg mp-seg--stub"
          :class="{ 'is-on': segStubOn, 'is-hot': hotSeg === 'stub' }"
          :title="segStubOn ? t('workbench.stubHoverOn') : t('workbench.stubHoverOff')"
          role="button"
          :aria-label="t('workbench.stubHoverAria')"
          tabindex="0"
          @mouseenter="onSegEnter('stub')"
          @mouseleave="onSegLeave('stub')"
          @click="toggleSeg('stub')"
          @keydown.enter="toggleSeg('stub')"
        ></div>
      </div>
      <aside
        v-show="!isFullWidthRoute && (!isNarrow || sideOverlayOpen)"
        class="wb-side"
        :class="{
          'wb-side--overlay': isNarrow,
          'wb-side--collapsed': !isNarrow && sideCollapsed,
        }"
        :style="isNarrow ? undefined : { width: sideWidth + 'px' }"
        @mouseleave="onSideLeave"
      >
        <div class="wb-side-head">
          <!-- 项目标题行：悬停开关已移到左侧太极胶囊（上半单控目录），此处不再放 -->
          <div class="wb-title-row">
            <span class="wb-title-dot"></span>
            <span class="wb-title">{{ project?.name || t('workbench.loading') }}</span>
          </div>
          <!--
            侧栏顶部操作菜单：
              成员：新建目录 / 新建接口 / 更多（…）
              访客（REQ-057）：按钮保留但禁用，tooltip 解释原因并指向申请入口，
              避免"按钮消失不知找谁"。
            「更多」下拉收纳低频项：导出 / 导入 / 数据银行。
            日志 / 设置 / 手册已移入全局左侧菜单，这里不再重复放。
          -->
          <nav class="wb-actions" role="toolbar" :aria-label="t('workbench.projectActionsAria')">
            <el-tooltip
              :content="canEditProject ? t('workbench.newDirTip') : t('workbench.readonlyProjectTip')"
              placement="bottom"
            >
              <span>
                <button class="wb-action" :disabled="!canEditProject" @click="onCreateDir">
                  <el-icon><folder-add /></el-icon>
                  <span>{{ t('workbench.newDir') }}</span>
                </button>
              </span>
            </el-tooltip>
            <el-tooltip
              :content="canEditProject ? t('workbench.newApiTip') : t('workbench.readonlyProjectTip')"
              placement="bottom"
            >
              <span>
                <button class="wb-action" :disabled="!canEditProject" @click="onCreateApi">
                  <el-icon><plus /></el-icon>
                  <span>{{ t('workbench.newApi') }}</span>
                </button>
              </span>
            </el-tooltip>
            <el-dropdown v-if="canEditProject" trigger="click" @command="onMoreCommand">
              <button class="wb-action">
                <el-icon><more-filled /></el-icon>
                <span>{{ t('workbench.more') }}</span>
              </button>
              <template #dropdown>
                <el-dropdown-menu>
                  <el-dropdown-item command="export" :disabled="exporting">
                    <el-icon><download /></el-icon>{{ t('workbench.export') }}
                  </el-dropdown-item>
                  <el-dropdown-item command="import" :disabled="importing">
                    <el-icon><upload /></el-icon>{{ t('workbench.import') }}
                  </el-dropdown-item>
                  <el-dropdown-item command="bank">
                    <el-icon><coin /></el-icon>{{ t('workbench.dataBank') }}
                  </el-dropdown-item>
                  <el-dropdown-item command="toggle-auto-collapse" divided>
                    <el-icon><fold /></el-icon>{{ autoCollapseOnSelect ? t('workbench.autoCollapseOff') : t('workbench.autoCollapseOn') }}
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
        v-show="!isFullWidthRoute"
        class="wb-resize-handle"
        @mousedown="onResizeStart"
        @dblclick="resetSideWidth"
      ></div>

      <section class="wb-main">
        <!-- 目录 / 收起模板 两个入口并排放一行：原先是两个各自 block 的浮层按钮，
             会各占满一行、把内容整体往下推（用户反馈排版不合理）。
             仍限窄屏：宽屏侧栏常驻，没有"再展开"的必要。 -->
        <div
          v-if="isNarrow && !isFullWidthRoute && (route.name === 'workbench-api' || !sideOverlayOpen)"
          class="wb-dir-fabs"
        >
          <!-- REQ-063：窄屏下目录收成浮层，此按钮重新打开（浮层盖住左侧系统菜单） -->
          <button
            v-if="!sideOverlayOpen"
            class="wb-dir-fab"
            @click="sideOverlayOpen = true"
          >
            <el-icon><fold /></el-icon><span>{{ t('workbench.dirTab') }}</span>
          </button>
          <!--
            窄屏下三段感应条隐藏（v-show 关），收起的响应模板列表否则无任何展开入口。
            此按钮复用 mp-toggle-stub 让详情侧翻转显隐；空态/日志下无详情监听，按钮无意义故只在接口详情路由展示。
          -->
          <button
            v-if="route.name === 'workbench-api'"
            class="wb-dir-fab"
            @click="emitStubEvent(STUB_TOGGLE_EVENT)"
          >
            <el-icon><document /></el-icon><span>{{ stubIsCollapsed ? t('workbench.stubTab') : t('workbench.stubCollapse') }}</span>
          </button>
        </div>
        <router-view @api-basic-saved="treeRef?.reload()" />
      </section>
    </div>
    <div
      v-if="isNarrow && sideOverlayOpen && !isFullWidthRoute"
      class="wb-side-mask"
      @click="sideOverlayOpen = false"
    />

    <!-- 变量/操作增删改后失效模板补全的变量名册缓存：否则回接口页打
         ${vars.global. 时列出的还是旧名单（缓存只在切项目/整页刷新时才换）。
         与 ExampleEditor.onBankChanged 同一处理，见 utils/bankVarNames。 -->
    <data-bank-drawer
      v-if="bankVisible"
      v-model:visible="bankVisible"
      :project-id="projectId || 0"
      :readonly="!canEditProject"
      @changed="invalidateBankVars"
    />

    <!-- 导入三步向导之预览：新增清单 / 冲突清单 + 策略三选 -->
    <el-dialog
      v-model="importDialogVisible"
      :title="t('workbench.importTitle')"
      width="640px"
      :close-on-click-modal="false"
    >
      <div v-if="importPreview" class="import-preview">
        <div class="ip-summary">
          {{ t('workbench.importSummary', { apis: importPreview.new_apis.length, conflicts: importPreview.conflicts.length }) }}
        </div>
        <div class="ip-strategy">
          <span class="ip-label">{{ t('workbench.conflictStrategy') }}</span>
          <el-radio-group v-model="importStrategy" size="small" :disabled="importPreview.conflicts.length === 0">
            <el-radio-button value="rename">{{ t('workbench.importRename') }}</el-radio-button>
            <el-radio-button value="skip">{{ t('workbench.importSkip') }}</el-radio-button>
            <el-radio-button value="overwrite">{{ t('workbench.importOverwrite') }}</el-radio-button>
          </el-radio-group>
        </div>
        <el-alert
          v-if="importStrategy === 'overwrite' && importPreview.conflicts.length > 0"
          type="error"
          :closable="false"
          show-icon
          class="ip-warn"
        >
          <template #title>{{ t('workbench.overwriteWarn') }}</template>
        </el-alert>
        <div v-if="importPreview.conflicts.length > 0" class="ip-section">
          <div class="ip-section-title">{{ t('workbench.conflictsTitle', { n: importPreview.conflicts.length }) }}</div>
          <el-table :data="importPreview.conflicts" size="small" max-height="220">
            <el-table-column prop="method" :label="t('workbench.colMethod')" width="80" />
            <el-table-column prop="path" :label="t('workbench.colPath')" min-width="160" />
            <el-table-column :label="t('workbench.colExistingToIncoming')" min-width="180">
              <template #default="{ row }">
                {{ row.existing_name || t('workbench.unnamed') }}{{ t('workbench.templateCountSuffix', { n: row.existing_examples }) }}
                →
                {{ row.incoming_name || t('workbench.unnamed') }}{{ t('workbench.templateCountSuffix', { n: row.incoming_examples }) }}
              </template>
            </el-table-column>
          </el-table>
        </div>
        <div v-if="importPreview.new_apis.length > 0" class="ip-section">
          <div class="ip-section-title">{{ t('workbench.incomingTitle', { n: importPreview.new_apis.length }) }}</div>
          <el-table :data="importPreview.new_apis" size="small" max-height="180">
            <el-table-column prop="method" :label="t('workbench.colMethod')" width="80" />
            <el-table-column prop="path" :label="t('workbench.colPath')" min-width="160" />
            <el-table-column prop="name" :label="t('workbench.colName')" min-width="140" />
            <el-table-column prop="incoming_examples" :label="t('workbench.colTemplateCount')" width="80" />
          </el-table>
        </div>
      </div>
      <template #footer>
        <el-button @click="importDialogVisible = false">{{ t('common.action.cancel') }}</el-button>
        <el-button
          :type="importStrategy === 'overwrite' ? 'danger' : 'primary'"
          :loading="importConfirming"
          @click="onConfirmImport"
        >
          {{ t('workbench.confirmImport') }}
        </el-button>
      </template>
    </el-dialog>
  </app-shell>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, provide, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import {
  Coin,
  Document,
  Download,
  Expand,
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
import { invalidateBankVars } from '@/utils/bankVarNames'

const { t } = useI18n()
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
const sideWidth = ref(360)
const isResizing = ref(false)
const SIDEBAR_MIN = 300
const SIDEBAR_MAX = 600
function sideWidthKey(): string {
  return `simmock:side-width:${projectId.value || 0}`
}
function loadSideWidth() {
  try {
    const raw = localStorage.getItem(sideWidthKey())
    let v = Number(raw)
    // 老默认值 320 放不下一行三个按钮：存量恰好等于 320 的视为"没手动调过"，跟新默认走
    if (raw !== null && v === 320) v = 360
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
  sideWidth.value = 360
  saveSideWidth()
}
// 切项目时按项目恢复宽度
watch(projectId, () => {
  loadSideWidth()
  loadSideCollapsed()
  loadAutoCollapse()
})

/**
 * 目录面板收起 / 自动收起（按项目持久化）：
 * - sideCollapsed：手动收起态，底部按钮/细边切换，跟全局 rail 同风格
 * - autoCollapseOnSelect：选中接口后自动收起，「更多」下拉里开关，
 *   默认关闭（切接口频繁时自动开合会很烦），开一次就记住
 * - 三段开关 segDirOn / segStubOn：各段独立（localStorage 全局偏好，默认关闭）
 * - 无收起偏好的新用户：面板默认展开（悬停默认关闭，无悬停可用）
 */
const sideCollapsed = ref(false)
function sideCollapsedKey(): string {
  return `simmock:side-collapsed:${projectId.value || 0}`
}
function hasSidePref(): boolean {
  try {
    return localStorage.getItem(sideCollapsedKey()) !== null
  } catch { return false }
}
function loadSideCollapsed(fallbackToHover = true) {
  try {
    const raw = localStorage.getItem(sideCollapsedKey())
    if (raw !== null) {
      sideCollapsed.value = raw === '1'
    } else if (fallbackToHover) {
      // 初次进入默认关闭悬停 → 面板默认展开
      sideCollapsed.value = false
    } else {
      sideCollapsed.value = false
    }
  } catch { sideCollapsed.value = false }
}
function saveSideCollapsed() {
  try {
    localStorage.setItem(sideCollapsedKey(), sideCollapsed.value ? '1' : '0')
  } catch { /* ignore */ }
}
/**
 * 三段式感应条状态：
 * - segDirOn / segStubOn：各段独立悬停开关（localStorage 全局偏好，默认关闭）
 * - hotSeg：当前悬停命中的段（高亮+半鱼放大用）
 * - 感应条常驻左侧（开关固定，不藏条）；面板显隐走各自收拢过渡
 * - 模板收起态经 mp-stub-rail 事件同步（ApiDetailView 广播）
 */
const SEG_DIR_KEY = 'simmock:seg-dir-on'
const SEG_STUB_KEY = 'simmock:seg-stub-on'
function readSeg(key: string): boolean {
  try {
    const raw = localStorage.getItem(key)
    return raw === null ? false : raw === '1'
  } catch { return false }
}
const segDirOn = ref(readSeg(SEG_DIR_KEY))
const segStubOn = ref(readSeg(SEG_STUB_KEY))
function saveSeg(key: string, v: boolean) {
  try { localStorage.setItem(key, v ? '1' : '0') } catch { /* ignore */ }
}
const hotSeg = ref<'' | 'dir' | 'taiji' | 'stub'>('')
/** 太极整体状态：任一边展开=激活态（彩），都收起=未激活（灰） */
const taijiActive = computed(() => !sideCollapsed.value || !stubIsCollapsed.value)
/** 模板收起态（经 mp-stub-rail 同步；初始与详情侧一致默认展开，避免首次进入闪烁） */
/** 模板收起态（经 mp-stub-rail 同步；初始与详情侧一致默认展开，避免首次进入闪烁） */
const stubIsCollapsed = ref(false)
function onStubRailEvent(e: Event) {
  stubIsCollapsed.value = !!(e as CustomEvent).detail
}
const STUB_RAIL_EVENT = 'mp-stub-rail'
const autoCollapseOnSelect = ref(false)
function autoCollapseKey(): string {
  return `simmock:side-auto-collapse:${projectId.value || 0}`
}
function loadAutoCollapse() {
  try {
    autoCollapseOnSelect.value = localStorage.getItem(autoCollapseKey()) === '1'
  } catch { autoCollapseOnSelect.value = false }
}
function saveAutoCollapse() {
  try {
    localStorage.setItem(autoCollapseKey(), autoCollapseOnSelect.value ? '1' : '0')
  } catch { /* ignore */ }
}
loadSideWidth()

loadSideCollapsed()
loadAutoCollapse()
// 模板收起态广播（mp-stub-rail）必须在 setup 期注册：
// ApiDetailView 在 setup 同步执行 loadStubCollapsed + notifyStubRail，
// 父组件 onMounted 晚于子组件 setup，在 onMounted 里注册会丢掉首访那次广播。
window.addEventListener(STUB_RAIL_EVENT, onStubRailEvent)

/**
 * 目录嵌入式悬停展开/收回（文档流，无浮层）：
 * - 收起态只剩 16px 占位条；悬停 150ms 自动展开（aside 显示，内容区被挤开）
 * - 鼠标移出面板 300ms 自动收回；点击占位条 = 固定展开（关悬停开关）
 * - 展开态 sideCollapsed=false，占位条 v-show 自动隐藏，无需 sidePeek 中间态
 */
let peekTimer: ReturnType<typeof setTimeout> | null = null
const PEEK_OPEN_DELAY = 150
function clearPeekTimer() {
  if (peekTimer !== null) {
    clearTimeout(peekTimer)
    peekTimer = null
  }
}
/**
 * 三段式悬停（互斥，同时只展一边，太极态同时展两边）：
 * - 上段：开关开且目录收起→150ms 展目录；进段即高亮对应半鱼
 * - 下段：开关开且模板收起→经事件展模板
 * - 中段太极：同时展两边
 * 悬停只展不收——收回走各段点击（切换开关：开→展，关→收）。
 */
function segActive(seg: 'dir' | 'taiji' | 'stub'): boolean {
  if (isNarrow.value || isFullWidthRoute.value) return false
  if (seg === 'dir') return segDirOn.value && sideCollapsed.value
  if (seg === 'stub') return segStubOn.value && stubIsCollapsed.value
  return (segDirOn.value && sideCollapsed.value) ||
    (segStubOn.value && stubIsCollapsed.value)
}
function onSegEnter(seg: 'dir' | 'taiji' | 'stub') {
  hotSeg.value = seg
  if (seg === 'taiji') {
    if (!segActive('taiji')) return
  } else if (!segActive(seg)) {
    return
  }
  clearPeekTimer()
  peekTimer = setTimeout(() => {
    peekTimer = null
    if (seg === 'dir' || seg === 'taiji') {
      if (sideCollapsed.value && (seg === 'taiji' ? segDirOn.value : true)) {
        sideCollapsed.value = false
        saveSideCollapsed()
        nextTick(() => {
          document.querySelector('.wb-side .dir-tree-body')?.scrollTo({ top: 0 })
        })
      }
    }
    if (seg === 'stub' || seg === 'taiji') {
      emitStubEvent(STUB_ENTER_EVENT)
    }
  }, PEEK_OPEN_DELAY)
}
function onSegLeave(seg: 'dir' | 'taiji' | 'stub') {
  clearPeekTimer()
  if (hotSeg.value === seg) hotSeg.value = ''
}
const PEEK_CLOSE_DELAY = 300
/** 鼠标移出目录面板 → 悬停开关开着就自动收回（模板侧同理） */
function onSideLeave() {
  clearPeekTimer()
  if (!segDirOn.value || sideCollapsed.value) return
  peekTimer = setTimeout(() => {
    sideCollapsed.value = true
    saveSideCollapsed()
    peekTimer = null
  }, PEEK_CLOSE_DELAY)
}
/**
 * 点击该段：切换对应悬停开关。
 * 开→关：开关灭+面板固定展开常驻；关→开：开关亮（面板保持当前显隐，下次悬停展）。
 */
const SEG_ON_EVENT = 'mp-seg-on'
function notifySegOn() {
  try {
    window.dispatchEvent(new CustomEvent(SEG_ON_EVENT, {
      detail: { dir: segDirOn.value, stub: segStubOn.value },
    }))
  } catch { /* ignore */ }
}
/**
 * 中段点击：同时开/关两边。
 * 任一边展开或任一开关开着→同时关闭（两边固定展开常驻）；
 * 都收起且开关都关→同时开启（保持收起，下次悬停展）。
 */
function toggleTaiji() {
  clearPeekTimer()
  const anyOn = segDirOn.value || segStubOn.value
  segDirOn.value = !anyOn
  segStubOn.value = !anyOn
  saveSeg(SEG_DIR_KEY, segDirOn.value)
  saveSeg(SEG_STUB_KEY, segStubOn.value)
  notifySegOn()
  if (!anyOn) return
  // 同时关闭→两边固定展开常驻
  if (sideCollapsed.value) {
    sideCollapsed.value = false
    saveSideCollapsed()
  }
  emitStubEvent(STUB_EXPAND_EVENT)
}
function toggleSeg(seg: 'dir' | 'stub') {
  clearPeekTimer()
  if (seg === 'dir') {
    segDirOn.value = !segDirOn.value
    saveSeg(SEG_DIR_KEY, segDirOn.value)
    if (!segDirOn.value && sideCollapsed.value) {
      // 关开关→目录固定展开常驻
      sideCollapsed.value = false
      saveSideCollapsed()
    }
  } else {
    segStubOn.value = !segStubOn.value
    saveSeg(SEG_STUB_KEY, segStubOn.value)
    // 先同步开关态再发展开事件：详情侧 onStubZoneEnter 依赖 seg 开关守卫，
    // 顺序反了会导致“开开关当次不展开、要再悬停一次”的问题
    notifySegOn()
    emitStubEvent(segStubOn.value ? STUB_ENTER_EVENT : STUB_COLLAPSE_EVENT)
    return
  }
  notifySegOn()
}
const STUB_ENTER_EVENT = 'mp-peek-stub-enter'
const STUB_TOGGLE_EVENT = 'mp-toggle-stub'
const STUB_COLLAPSE_EVENT = 'mp-collapse-stub'
const STUB_EXPAND_EVENT = 'mp-expand-stub'
function emitStubEvent(name: string) {
  try {
    window.dispatchEvent(new CustomEvent(name))
  } catch { /* ignore */ }
}

onBeforeUnmount(clearPeekTimer)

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
  window.removeEventListener(STUB_RAIL_EVENT, onStubRailEvent)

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
/**
 * 「不针对某个接口」的四个页面走全屏：调用日志 / 全局变量 / 资源库 / 调用统计。
 * 它们的入口都在全局侧栏，与接口树没有操作关系；树留着只会把内容挤窄。
 * 侧栏、拖拽手柄、三段感应条、遮罩都跟着它走（见模板里 5 处 v-show）。
 * ⚠️ 新增此类页面时必须加进这个集合 —— 少了就会出现「同一类页面，有的带
 *    目录树有的不带」的不一致（调用统计 2026-10-29 就是被用户这样发现的）。
 */
const FULL_WIDTH_ROUTES = new Set([
  'workbench-logs',
  'workbench-vars',
  'workbench-assets',
  'workbench-stats',
])
const isFullWidthRoute = computed(() => FULL_WIDTH_ROUTES.has(route.name as string))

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
  // 自动收起开着：选接口后目录让位给详情，偏好顺手存下
  if (autoCollapseOnSelect.value && !isNarrow.value) {
    clearPeekTimer()
    sideCollapsed.value = true
    saveSideCollapsed()
  }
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
  else if (cmd === 'toggle-auto-collapse') {
    autoCollapseOnSelect.value = !autoCollapseOnSelect.value
    saveAutoCollapse()
    ElMessage.success(autoCollapseOnSelect.value ? t('workbench.autoCollapseEnabled') : t('workbench.autoCollapseDisabled'))
  }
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
    ElMessage.success(t('workbench.exportedJson'))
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
      ElMessage.error(t('workbench.fileTooLarge'))
      return
    }
    const text = await file.text()
    let parsed: PortExport
    try {
      parsed = JSON.parse(text) as PortExport
    } catch (e) {
      ElMessage.error(t('workbench.invalidJson'))
      return
    }
    if (parsed.schema_version !== 1 && parsed.schema_version !== 2 && !(parsed as any).openapi) {
      ElMessage.error(t('workbench.unsupportedFormat'))
      return
    }
    // REQ-043：OpenAPI 专线（无预览，冲突按改名；可在导入后到列表整理）
    if ((parsed as any).openapi) {
      const nPaths = Object.keys((parsed as any).paths || {}).length
      try {
        await ElMessageBox.confirm(
          t('workbench.openApiConfirm', { version: String((parsed as any).openapi), n: nPaths }),
          t('workbench.openApiTitle'),
          { type: 'info', confirmButtonText: t('workbench.confirmImport'), cancelButtonText: t('common.action.cancel') },
        )
      } catch { return }
      importing.value = true
      try {
        const { data: summary } = await importOpenApi(projectId.value, parsed as any)
        ElMessage.success(
          t('workbench.openApiImported', {
            apis: summary.apis_created,
            renamed: summary.apis_renamed,
            stubs: summary.examples_created,
          }),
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
      t('workbench.summaryDirs', { n: summary.directories_created }),
      t('workbench.summaryApis', { n: summary.apis_created }),
    ]
    if (summary.apis_renamed) parts.push(t('workbench.summaryRenamed', { n: summary.apis_renamed }))
    if (summary.apis_skipped) parts.push(t('workbench.summarySkipped', { n: summary.apis_skipped }))
    if (summary.apis_overwritten) parts.push(t('workbench.summaryOverwritten', { n: summary.apis_overwritten }))
    parts.push(`Stub ${summary.examples_created}`)
    ElMessage.success(t('workbench.importDone', { list: parts.join(t('common.sep.list')) }))
    if ((summary.warnings || []).length > 0) {
      ElMessage.warning({
        message: t('workbench.warningNotice', { first: summary.warnings[0] }) +
          (summary.warnings.length > 1 ? t('workbench.warningMore', { n: summary.warnings.length }) : ''),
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
/* 嵌入式收起：aside 显示/隐藏走 width 过渡，内容区跟着挤压，无浮层 */
.workbench {
  display: flex;
  gap: 16px;
  position: relative;
  /* 撑满 app-main 纵向剩余空间（app-main 已是纵向 flex）；
   * min-height 保留做兜底，防非 flex 上下文 */
  flex: 1;
  min-height: calc(100vh - 64px - 48px - 56px);
}
/* REQ-063：窄屏目录浮层。
   left:0 —— 浮层盖住左侧系统菜单栏（原先 left:64px 恰好让开导航条，
   目录面板贴在导航右侧，展开时导航始终可见）。z-index 100 高于
   .app-rail 的 sticky(auto)，同层叠上下文内浮层在上。 */
.wb-side--overlay {
  position: fixed;
  top: 0;
  bottom: 0;
  left: 0;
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
/* 两个入口的容器：一行、靠左、间距 8px。按钮自身的 margin-bottom 交给容器统一管。 */
.wb-dir-fabs {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}
.wb-dir-fab {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 6px 12px;
  font-size: 13px;
  color: var(--mp-color-primary);
  background: #ecf5ff;
  border: 1px solid #d9ecff;
  border-radius: 6px;
  cursor: pointer;
}

.wb-side {
  flex: 0 0 auto;
  width: 360px;
  background: #fff;
  border: 1px solid var(--mp-color-border-light);
  border-radius: var(--mp-radius-md);
  display: flex;
  flex-direction: column;
  overflow: hidden;
  transition: max-width 220ms ease, opacity 180ms ease, margin 220ms ease,
    visibility 0s 220ms;
  max-width: 640px;
}
/* 展开态 visibility 立刻恢复 */
.wb-side:not(.wb-side--collapsed) {
  transition: max-width 220ms ease, opacity 180ms ease, margin 220ms ease,
    visibility 0s 0s;
}
/* 嵌入式收起：收拢到 0，内容区被占位条+面板残余挤压，无浮层 */
.wb-side--collapsed {
  max-width: 0;
  opacity: 0;
  margin: 0 -8px;
  border-width: 0;
  visibility: hidden;
  pointer-events: none;
}
@media (prefers-reduced-motion: reduce) {
  .wb-side {
    transition: none;
  }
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
  color: var(--mp-color-text-regular);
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
  color: var(--mp-color-text-primary);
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
/* 标题行右侧小开关：悬停开关开态高亮，收起按钮 hover 显形 */
.wb-title-row .mp-pane-toggle {
  opacity: 0.75;
}
.wb-title-row .mp-pane-toggle:hover,
.wb-title-row .mp-pane-toggle.is-on {
  opacity: 1;
}

/*
 * 侧栏顶部菜单：图标+中文按钮，hover 走主色 soft，active 是当前路由（日志）。
 * 用原生 button 而不是 el-button，控制更细，也避免 el-button-group 把图标尺寸固定死。
 */
.wb-actions {
  display: flex;
  flex-wrap: nowrap;
  gap: 4px;
}
.wb-action {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 10px;
  font-size: 12.5px;
  font-weight: 500;
  white-space: nowrap;
  flex: 0 0 auto;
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
  /* ⚠️ 用 inset box-shadow 而不是 border：border 会占 2px 布局空间，使里面的
     列表卡片比 app-main 直下的两页（审计日志/用户管理）窄 2px、矮 2px ——
     实测五页卡片宽 1201 vs 1203、高 896 vs 898，「几个菜单来回点感觉宽高
     有点不一样」就是这 2px。inset shadow 视觉上是同一条 1px 线，但不占位。 */
  box-shadow: inset 0 0 0 1px var(--mp-color-border-light);
  border-radius: var(--mp-radius-md);
  min-width: 0;
  display: flex;
  flex-direction: column;
}
</style>
