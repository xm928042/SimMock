<!--
  应用外层布局 - 左侧栏导航 + 当前项目卡 + 用户菜单 + 内容容器
  所有需要登录的页面都可以套这层 shell 保证视觉统一。

  视觉：左侧 rail (232px) —— 顶部品牌区 + 当前项目卡（仅项目内路由显示）
        + 分组导航（入口 / 当前项目 / 全局）+ 底部用户卡。
-->
<template>
  <div class="app-shell" :class="{ 'is-collapsed': railNarrow }">
    <!-- 左侧栏：收起时悬停自动展开预览 -->
    <aside class="app-rail" @mouseenter="onRailEnter" @mouseleave="onRailLeave">
      <div class="rail-brand">
        <router-link to="/projects" class="logo-link">
          <span class="logo-mark" aria-hidden="true">
            <svg viewBox="0 0 24 24">
              <!-- M形状的SimMock logo -->
              <g transform="translate(12, 9)">
                <!-- 左侧竖线 -->
                <line x1="-6" y1="-5" x2="-6" y2="5" stroke="#ffffff" stroke-width="2" stroke-linecap="round"/>
                <!-- 左上到中间的斜线 -->
                <line x1="-6" y1="-5" x2="0" y2="0" stroke="#ffffff" stroke-width="2" stroke-linecap="round"/>
                <!-- 中间到右上的斜线 -->
                <line x1="0" y1="0" x2="6" y2="-5" stroke="#ffffff" stroke-width="2" stroke-linecap="round"/>
                <!-- 右侧竖线 -->
                <line x1="6" y1="-5" x2="6" y2="5" stroke="#ffffff" stroke-width="2" stroke-linecap="round"/>
              </g>
              <!-- SimMock文字 -->
              <text x="12" y="22" font-family="Arial, sans-serif" font-size="4" font-weight="bold" fill="#ffffff" text-anchor="middle">SimMock</text>
            </svg>
          </span>
          <span class="logo-text">{{ t('shell.brand') }}</span>
        </router-link>
      </div>

      <!-- REQ-060：全局搜索（收起态隐藏；悬停预览时按展开态显示） -->
      <global-search :collapsed="railNarrow" />

      <!-- 当前项目卡：项目上下文来自路由（/projects/:id/*），点卡片回工作台；
           收起态下悬停用 tooltip 显示项目名 -->
      <!-- 2026-10-29（用户：「将他们 2 个统一在一个框内」）：项目卡与 Mock 端点
           原来是两个各自带边框的按钮，中间还有 4px 空隙 —— 读起来像两块不相干
           的东西。现在共用一个 .proj-box 外框，内部用一条细分隔线分两行：
           上行是「哪个项目」，下行是「它的 Mock 地址」，层级一眼可辨。
           ⚠️ 不能把 .proj-endpoint 塞进 .proj-card 里合成一个按钮：两者都是
           <button>，嵌套 button 是非法 HTML 且点击会双触发。外框只能是 div。
           ⚠️ el-tooltip 仍然只包 .proj-card 一个子元素（ElOnlyChild 约束）。 -->
      <div v-if="currentProjectId" class="proj-box">
        <el-tooltip
          :content="t('shell.project.cardTip', { name: project?.name || t('shell.project.loading') })"
          placement="right"
          :show-after="150"
          :disabled="!railNarrow"
        >
          <button
            class="proj-card"
            @click="goWorkbench"
          >
          <span class="proj-dot"></span>
          <span class="proj-meta">
            <span class="proj-name">{{ project?.name || t('shell.project.loading') }}</span>
            <span class="proj-sub">{{ project ? `${project.code} · ${project.base_path}` : '…' }}</span>
          </span>
          <span
            v-if="project"
            class="proj-vis"
            :class="{ 'is-private': !project.is_public }"
          >
            {{ project.is_public ? t('shell.project.public') : t('shell.project.private') }}
          </span>
          </button>
        </el-tooltip>

        <!-- Mock 端点：这个平台的产物就是这个地址，但原先只有进项目设置才看得到。
             常驻侧栏 + 一键复制（前端跑在 5173、/mock 已代理到 8000，同源可直接请求）。
             ⚠️ 必须放在 el-tooltip **外面**：tooltip 只接受一个子元素，
             塞进去就是第二个 child —— 控制台那条 ElOnlyChild 告警就是这么来的。 -->
        <button
          v-if="project && mockEndpoint"
          class="proj-endpoint"
          :title="t('shell.endpoint.copyTip', { url: mockEndpoint })"
          @click="copyEndpoint"
        >
          <span class="pe-url">{{ mockEndpoint }}</span>
          <el-icon class="pe-icon"><CopyDocument /></el-icon>
        </button>
      </div>

      <!-- 分组导航：收起态下悬停用 tooltip 显示菜单名（el-tooltip 挂载到 body，不会被 rail 的 overflow 裁剪） -->
      <nav class="rail-nav">
        <div class="nav-group">{{ t('shell.nav.groupEntry') }}</div>
        <el-tooltip :content="t('shell.nav.projects')" placement="right" :show-after="150" :disabled="!railNarrow">
          <router-link to="/projects" class="nav-item" :class="{ active: isProjectsRoot && !manualVisible }">
            <el-icon><Grid /></el-icon><span>{{ t('shell.nav.projects') }}</span>
          </router-link>
        </el-tooltip>
        <el-tooltip :content="t('aiAssistant.v2Title')" placement="right" :show-after="150" :disabled="!railNarrow">
          <router-link
            to="/ai-assistant"
            class="nav-item"
            :class="{ active: route.name === 'ai-assistant-v2' && !manualVisible }"
          >
            <el-icon><MagicStick /></el-icon><span>{{ t('aiAssistant.v2Title') }}</span>
          </router-link>
        </el-tooltip>
        <template v-if="currentProjectId">
          <div class="nav-group">{{ t('shell.nav.groupCurrent') }}</div>
          <el-tooltip :content="t('shell.nav.workbench')" placement="right" :show-after="150" :disabled="!railNarrow">
            <router-link
              :to="workbenchTarget"
              class="nav-item"
              :class="{ active: inWorkbench && !manualVisible }"
            >
              <el-icon><Cpu /></el-icon><span>{{ t('shell.nav.workbench') }}</span>
            </router-link>
          </el-tooltip>
          <el-tooltip :content="t('shell.nav.vars')" placement="right" :show-after="150" :disabled="!railNarrow">
            <router-link
              :to="{ name: 'workbench-vars', params: { id: currentProjectId } }"
              class="nav-item"
              :class="{ active: route.name === 'workbench-vars' && !manualVisible }"
            >
              <el-icon><Coin /></el-icon><span>{{ t('shell.nav.vars') }}</span>
            </router-link>
          </el-tooltip>
          <el-tooltip :content="t('shell.nav.assets')" placement="right" :show-after="150" :disabled="!railNarrow">
            <router-link
              :to="{ name: 'workbench-assets', params: { id: currentProjectId } }"
              class="nav-item"
              :class="{ active: route.name === 'workbench-assets' && !manualVisible }"
            >
              <el-icon><Picture /></el-icon><span>{{ t('shell.nav.assets') }}</span>
            </router-link>
          </el-tooltip>
          <el-tooltip :content="t('shell.nav.logs')" placement="right" :show-after="150" :disabled="!railNarrow">
            <router-link
              :to="{ name: 'workbench-logs', params: { id: currentProjectId } }"
              class="nav-item"
              :class="{ active: route.name === 'workbench-logs' && !manualVisible }"
            >
              <el-icon><Document /></el-icon><span>{{ t('shell.nav.logs') }}</span>
            </router-link>
          </el-tooltip>
          <el-tooltip :content="t('shell.nav.stats')" placement="right" :show-after="150" :disabled="!railNarrow">
            <router-link
              :to="{ name: 'workbench-stats', params: { id: currentProjectId } }"
              class="nav-item"
              :class="{ active: route.name === 'workbench-stats' && !manualVisible }"
            >
              <el-icon><TrendCharts /></el-icon><span>{{ t('shell.nav.stats') }}</span>
            </router-link>
          </el-tooltip>
          <el-tooltip :content="t('shell.nav.settings')" placement="right" :show-after="150" :disabled="!railNarrow">
            <router-link
              :to="{ name: 'project-settings', params: { id: currentProjectId } }"
              class="nav-item"
              :class="{ active: route.name === 'project-settings' && !manualVisible }"
            >
              <el-icon><Setting /></el-icon><span>{{ t('shell.nav.settings') }}</span>
            </router-link>
          </el-tooltip>
        </template>
        <div class="nav-group">{{ t('shell.nav.groupGlobal') }}</div>
        <el-tooltip :content="t('shell.nav.audit')" placement="right" :show-after="150" :disabled="!railNarrow">
          <router-link to="/audit" class="nav-item" :class="{ active: activeMenu.startsWith('/audit') && !manualVisible }">
            <el-icon><Lock /></el-icon><span>{{ t('shell.nav.audit') }}</span>
          </router-link>
        </el-tooltip>
        <el-tooltip
          v-if="authStore.user?.is_admin"
          :content="t('shell.nav.users')"
          placement="right"
          :show-after="150"
          :disabled="!railNarrow"
        >
          <router-link
            to="/users"
            class="nav-item"
            :class="{ active: activeMenu.startsWith('/users') && !manualVisible }"
          >
            <el-icon><User /></el-icon><span>{{ t('shell.nav.users') }}</span>
          </router-link>
        </el-tooltip>
        <el-tooltip
          v-if="authStore.user?.is_admin"
          :content="t('shell.nav.system')"
          placement="right"
          :show-after="150"
          :disabled="!railNarrow"
        >
          <router-link
            to="/settings"
            class="nav-item"
            :class="{ active: activeMenu.startsWith('/settings') && !manualVisible }"
          >
            <el-icon><Operation /></el-icon><span>{{ t('shell.nav.system') }}</span>
          </router-link>
        </el-tooltip>
        <el-tooltip :content="t('shell.nav.manual')" placement="right" :show-after="150" :disabled="!railNarrow">
          <button class="nav-item nav-btn" :class="{ active: manualVisible }" @click="manual.open('')">
            <el-icon><Reading /></el-icon><span>{{ t('shell.nav.manual') }}</span>
          </button>
        </el-tooltip>
      </nav>

      <div class="rail-collapse">
        <!-- 底部只有悬停开关一个语义：展开态是整行形态，收起窄栏态是小图标形态 -->
        <el-tooltip :content="railHoverPeek ? t('shell.rail.hoverOn') : t('shell.rail.hoverOff')" placement="right" :show-after="150">
        <!-- ⚠️ 判据用 railNarrow 而不是 collapsed：窄栏**外观**由 railNarrow 驱动
             （.app-shell 的 is-collapsed 类绑的是它，含 isRailForcedNarrow —— 视口
             <960 时强制窄），而按钮形态原先看 collapsed。用户手动设过「悬停：关」
             后 collapsed 恒为 false，窄视口下就会出现「外观已是 64px 窄栏、按钮还是
             整行形态」——「悬停：开/关」几个字塞进 64px 栏里被裁成一团。
             两边用同一个标志，形态才跟得上一致。 -->
        <button
          v-if="!railNarrow"
          class="collapse-btn"
          :aria-label="t('shell.rail.hoverToggleAria')"
          :aria-expanded="true"
          @click="toggleRailHoverPeek"
        >
          <el-icon><Fold /></el-icon>
          <span>{{ t('shell.rail.hoverRow', { state: railHoverPeek ? t('shell.rail.hoverStateOn') : t('shell.rail.hoverStateOff') }) }}</span>
        </button>
        <button
          v-else
          class="mp-pane-toggle"
          :class="{ 'is-on': railHoverPeek }"
          :aria-label="t('shell.rail.hoverToggleAria')"
          @click="toggleRailHoverPeek"
        >
          <el-icon><Expand /></el-icon>
        </button>
        </el-tooltip>
      </div>

      <div class="rail-user">
        <div class="lang-row">
          <lang-switcher :compact="railNarrow" />
        </div>
        <el-tooltip :content="authStore.user?.username || t('shell.user.fallback')" placement="right" :show-after="150" :disabled="!railNarrow">
          <el-dropdown @command="handleMenuCmd" @visible-change="userDropdownVisible = $event" trigger="click" placement="top-start" popper-class="user-dropdown">
            <span class="user-trigger" :class="{ 'is-open': userDropdownVisible }">
            <span class="user-avatar">{{ initial }}</span>
            <span class="user-meta">
              <span class="user-name">{{ authStore.user?.username || t('shell.user.fallback') }}</span>
              <span class="user-role">{{ authStore.user?.is_admin ? t('shell.user.admin') : t('shell.user.member') }}</span>
            </span>
            <el-icon class="arrow-icon"><arrow-down /></el-icon>
          </span>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item command="password">
                <el-icon><Lock /></el-icon><span>{{ t('shell.user.changePassword') }}</span>
              </el-dropdown-item>
              <el-dropdown-item command="ai">
                <el-icon><MagicStick /></el-icon><span>{{ t('aiAssistant.settingsMenu') }}</span>
              </el-dropdown-item>
              <el-dropdown-item v-if="authStore.user?.is_admin" command="users">
                <el-icon><User /></el-icon><span>{{ t('shell.nav.users') }}</span>
              </el-dropdown-item>
              <el-dropdown-item v-if="authStore.user?.is_admin" command="settings">
                <el-icon><Operation /></el-icon><span>{{ t('shell.nav.system') }}</span>
              </el-dropdown-item>
              <el-dropdown-item command="logout" divided class="is-danger">
                <el-icon><SwitchButton /></el-icon><span>{{ t('shell.user.logout') }}</span>
              </el-dropdown-item>
            </el-dropdown-menu>
          </template>
          </el-dropdown>
        </el-tooltip>
      </div>
    </aside>

    <!-- 主内容区 -->
    <main class="app-main">
      <slot />
    </main>

    <!-- 修改密码（REQ-035：被强制改密时不可关闭，必须改完） -->
    <el-dialog
      v-model="pwdVisible"
      :title="pwdForced ? t('shell.password.forcedTitle') : t('shell.password.title')"
      width="420px"
      :close-on-click-modal="!pwdForced"
      :close-on-press-escape="!pwdForced"
      :show-close="!pwdForced"
    >
      <el-form
        ref="pwdFormRef"
        :model="pwdForm"
        :rules="pwdRules"
        label-position="top"
        @keyup.enter="onChangePassword"
      >
        <el-form-item :label="t('shell.password.old')" prop="old_password">
          <el-input v-no-space v-model="pwdForm.old_password" type="password" show-password autocomplete="current-password" maxlength="128" />
        </el-form-item>
        <el-form-item :label="t('shell.password.new')" prop="new_password">
          <el-input v-no-space v-model="pwdForm.new_password" type="password" show-password autocomplete="new-password" maxlength="128" />
          <password-strength :value="pwdForm.new_password" />
        </el-form-item>
        <el-form-item :label="t('shell.password.confirm')" prop="confirm_password">
          <el-input v-no-space v-model="pwdForm.confirm_password" type="password" show-password autocomplete="new-password" maxlength="128" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button v-if="!pwdForced" @click="pwdVisible = false">{{ t('common.action.cancel') }}</el-button>
        <el-button type="primary" :loading="pwdLoading" @click="onChangePassword">{{ t('common.action.submit') }}</el-button>
      </template>
    </el-dialog>

  </div>
</template>

<script setup lang="ts">
import { computed, inject, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { ElMessage, type FormInstance, type FormRules } from 'element-plus'
import { ArrowDown, Coin, CopyDocument, Cpu, Document, Expand, Fold, Grid, Lock, MagicStick, Operation, Picture, Reading, Setting, SwitchButton, TrendCharts, User } from '@element-plus/icons-vue'
import { useAuthStore } from '@/stores/auth'
import { useManualStore } from '@/stores/manual'
import { changePassword } from '@/api/auth'
import { getProject, type Project } from '@/api/projects'
import PasswordStrength from '@/components/PasswordStrength.vue'
import GlobalSearch from '@/components/GlobalSearch.vue'
import LangSwitcher from '@/components/common/LangSwitcher.vue'
import { validatePassword } from '@/utils/passwordRules'
import { copyToClipboard } from '@/utils/clipboard'
import { readSelection } from '@/utils/workbenchMemory'

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()
const { t } = useI18n()
const userDropdownVisible = ref(false)

/* ---------- 侧栏展开 / 收起（偏好持久化到 localStorage） ---------- */
const COLLAPSED_KEY = 'simmock.rail.collapsed.v2'
const RAIL_PEEK_KEY = 'simmock.rail.hover-peek.v2'
function readRailHoverPref(): boolean {
  try {
    const raw = localStorage.getItem(RAIL_PEEK_KEY)
    return raw === null ? false : raw === '1'
  } catch { return false }
}
function readCollapsedPref(): boolean {
  try {
    const saved = localStorage.getItem(COLLAPSED_KEY)
    if (saved !== null) return saved === '1'
    // 无历史偏好：悬停默认关闭，宽屏默认全部展开；
    // 仅窄屏（<960px）默认收起
    if (readRailHoverPref()) return true
    return window.innerWidth < 960
  } catch {
    return false
  }
}
const collapsed = ref(readCollapsedPref())

/**
 * 侧栏收起态跟随视口宽度（2026-10-11 修 P1）。
 *
 * 缺陷：`readCollapsedPref()` 里的 `innerWidth < 960` **只在 mount 求值一次**，
 * 本组件此前没有任何 resize / matchMedia 监听。于是「宽屏加载 → 拖窄窗口」
 * 这条路径上侧栏赖在 232px 不收，内容区被压到 78px：资源库查询栏的输入框
 * 只剩 9.5~36.5px、字段 label 被裁成半个字、「删除选中」被裁一半，且文档
 * 没有横向滚动条 → 被裁部分点不到（实测 10 个控件出界）。
 * 同宽度**冷加载**是正常的，所以只有缩放窗口 / 分屏 / 停靠 DevTools / 旋转
 * 平板会中招 —— 也正因为冷加载正常，这个问题在按宽度冷加载的测试里看不见。
 *
 * ⚠️ 只在用户**没有手动偏好**时同步：COLLAPSED_KEY 一旦有值，说明用户亲手
 *    点过展开/收起（toggleRailHoverPeek 也会写它）。此时窗口缩放就强行改侧栏，
 *    等于把自动行为盖到用户的选择上 —— 那种"我明明展开了又一缩就没了"更糟。
 *    悬停模式开着时同样已有 COLLAPSED_KEY，天然走不到这里。
 *
 * 与 WorkbenchView 的 onWindowResize（REQ-063，1100px 断点）同一模式：
 * 原生 resize 监听 + 卸载时 removeEventListener。
 */
const RAIL_AUTO_BREAKPOINT = 960
/** 窄屏强制收侧栏的开关（见 railNarrow 的注释）。跟着视口宽度实时更新。 */
const isRailForcedNarrow = ref(
  typeof window === 'undefined' ? false : window.innerWidth < RAIL_AUTO_BREAKPOINT,
)
/** 与 onWindowResize 分开：那个管「无手动偏好时自动收」，这个管「窄屏一律收」，
 *  两件事触发条件不同，合成一个会互相干扰。 */
function onRailForcedNarrowResize() {
  isRailForcedNarrow.value = window.innerWidth < RAIL_AUTO_BREAKPOINT
}
function onWindowResize() {
  let saved = null
  try { saved = localStorage.getItem(COLLAPSED_KEY) } catch { /* ignore */ }
  if (saved !== null) return
  const shouldCollapse = window.innerWidth < RAIL_AUTO_BREAKPOINT
  if (shouldCollapse !== collapsed.value) collapsed.value = shouldCollapse
}
onMounted(() => { window.addEventListener('resize', onWindowResize) })
onMounted(() => { window.addEventListener('resize', onRailForcedNarrowResize) })
onUnmounted(() => { window.removeEventListener('resize', onWindowResize) })
onUnmounted(() => { window.removeEventListener('resize', onRailForcedNarrowResize) })
/**
 * 悬停开关翻转 + 配套默认态（无条件执行）：
 * OFF→ON：先收起进悬停模式（否则展开态下悬停感应区不存在，机制永远触发不了）；
 * ON→OFF：先展开进手动模式（否则收起态下手动按钮虽在但面板藏着，用户要多点一次）。
 * 配套态会写偏好，等同于用户亲手点了一次收起/展开。
 */
/** 底部悬停开关即总控：开=收起进悬停，关=固定展开（无条件配套显隐）。 */
function toggleRailHoverPeek() {
  railHoverPeek.value = !railHoverPeek.value
  try {
    localStorage.setItem(RAIL_PEEK_KEY, railHoverPeek.value ? '1' : '0')
  } catch { /* ignore */ }
  clearRailPeekTimer()
  collapsed.value = railHoverPeek.value
  try {
    localStorage.setItem(COLLAPSED_KEY, collapsed.value ? '1' : '0')
  } catch { /* ignore */ }
}

/**
 * 全局菜单嵌入式悬停展开/收回（文档流，无浮层）：
 * 收起窄栏本身就是感应区，悬停 150ms 自动展开（width 过渡挤压内容区），
 * 移出 300ms 自动收回。展开/收起都写偏好，与手动效果一致。
 */
const railHoverPeek = ref(readRailHoverPref())
let railPeekTimer: ReturnType<typeof setTimeout> | null = null
const RAIL_PEEK_OPEN_DELAY = 150
const RAIL_PEEK_CLOSE_DELAY = 300
/** 收起态 = 窄栏（文字隐藏、tooltip 生效），无中间预览态 */
/** 窄屏（<960）强制收起，覆盖手动展开偏好。理由见 isRailForcedNarrow 注释。 */
const railNarrow = computed(() => collapsed.value || isRailForcedNarrow.value)
function clearRailPeekTimer() {
  if (railPeekTimer !== null) {
    clearTimeout(railPeekTimer)
    railPeekTimer = null
  }
}
function canRailPeek(): boolean {
  return railHoverPeek.value && collapsed.value
}
function saveRailCollapsed() {
  try {
    localStorage.setItem(COLLAPSED_KEY, collapsed.value ? '1' : '0')
  } catch { /* ignore */ }
}
function onRailEnter() {
  if (!canRailPeek()) return
  clearRailPeekTimer()
  railPeekTimer = setTimeout(() => {
    if (!canRailPeek()) {
      railPeekTimer = null
      return
    }
    collapsed.value = false
    saveRailCollapsed()
    railPeekTimer = null
  }, RAIL_PEEK_OPEN_DELAY)
}
function onRailLeave() {
  clearRailPeekTimer()
  // 只在悬停模式下自动收回；固定展开（悬停关）不收
  if (!railHoverPeek.value || collapsed.value) return
  railPeekTimer = setTimeout(() => {
    collapsed.value = true
    saveRailCollapsed()
    railPeekTimer = null
  }, RAIL_PEEK_CLOSE_DELAY)
}
onUnmounted(clearRailPeekTimer)

// 高亮当前菜单
const activeMenu = computed(() => route.path)

/**
 * 全局用户手册：抽屉与 openManual 的注入都在 App.vue（登录后任何页面都能开，
 * 包括不经过 AppShell 的助手面板）。这里只读 visible 做导航高亮与侧栏收起判断。
 */
const manual = useManualStore()
const manualVisible = computed(() => manual.visible)

/**
 * 当前项目上下文（粘性）：
 * - 项目内路由（/projects/:id/*）→ 取路由 id，并记为"上次项目"；
 * - 项目列表 / 审计 / 用户等全局页 → 回退"上次项目"，项目卡与项目分组保留，
 *   点工作台/日志/设置可直接回去；只有选中别的项目才会替换记忆。
 */
const LAST_PROJECT_KEY = 'simmock.rail.lastProject'
const routeProjectId = computed(() => {
  const id = Number(route.params.id)
  return Number.isFinite(id) && id > 0 ? id : null
})
function readLastProject(): number | null {
  try {
    const id = Number(localStorage.getItem(LAST_PROJECT_KEY))
    return Number.isFinite(id) && id > 0 ? id : null
  } catch {
    return null
  }
}
const rememberedProjectId = ref<number | null>(readLastProject())
watch(
  routeProjectId,
  (id) => {
    if (!id) return
    rememberedProjectId.value = id
    try {
      localStorage.setItem(LAST_PROJECT_KEY, String(id))
    } catch {
      /* 无痕模式等写失败可忽略 */
    }
  },
  { immediate: true },
)
function clearLastProject() {
  rememberedProjectId.value = null
  try {
    localStorage.removeItem(LAST_PROJECT_KEY)
  } catch {
    /* 忽略 */
  }
}
const currentProjectId = computed(() => routeProjectId.value ?? rememberedProjectId.value)

/**
 * 侧栏「工作台」的目标：**带上上次看的接口与响应模板**，而不是固定回空态。
 *
 * 从资源库/调用日志切回来时，若回 `workbench-home` 就等于把刚才那张卡片丢了。
 * 那两个值在切走时已记进 workbench 记忆（由 ApiDetailView 写，见
 * `utils/workbenchMemory.ts`），这里读回来拼成路由对象；没有记录时退回
 * `workbench-home`（安全的一侧）。
 *
 * 用 `computed` 而非 `:to` 内联对象：`:to` 传新对象时 router 每次都当新
 * location 比较，内联会制造多余导航与重复点击态。
 */
const workbenchTarget = computed(() => {
  // ⚠️ **必须显式依赖 `route.fullPath`**。记忆存在 localStorage 里，那是
  // **非响应式**来源；本组件又比 ApiDetailView 先挂载，所以挂载那一刻记忆
  // 还没写。若只依赖 `currentProjectId`，这个 computed 只算一次就把
  // 「空态目标」缓存住，之后永不重算 —— 表现正是「记忆写了但点工作台仍回空态」。
  // 挂上路由后：只要发生导航（含从资源库/日志切回来）就会重算，此时记忆已在。
  void route.fullPath
  const id = currentProjectId.value
  if (id == null) return { name: 'workbench-home' }
  const sel = readSelection(id)
  if (!sel) return { name: 'workbench-home', params: { id } }
  return {
    name: 'workbench-api',
    params: { id, apiId: sel.apiId },
    // 有具体模板才带 ?exampleId=，否则让详情页走「默认模板」那条路
    ...(sel.exampleId != null ? { query: { exampleId: String(sel.exampleId) } } : {}),
  }
})

const isProjectsRoot = computed(() => route.name === 'projects')
const inWorkbench = computed(() => {
  const n = route.name as string | undefined
  return n === 'workbench-home' || n === 'workbench-api'
})

/** 当前项目信息（供项目卡展示），切项目时重拉。 */
const project = ref<Project | null>(null)
watch(
  currentProjectId,
  async (id) => {
    project.value = null
    if (!id) return
    try {
      const { data } = await getProject(id)
      project.value = data
    } catch {
      // 路由指定的项目：拦截器已提示，卡片保持"加载中"；
      // 记忆回退的项目：可能已被删除/无权限，清掉记忆避免幽灵卡片
      // （下次进入真实项目路由会自动重记，自愈）。
      if (routeProjectId.value !== id) clearLastProject()
    }
  },
  { immediate: true },
)

function goWorkbench() {
  if (currentProjectId.value) {
    router.push({ name: 'workbench-home', params: { id: currentProjectId.value } })
  }
}

/** 当前项目的 Mock 根地址。用 `location.origin` 而非写死 5173 —— 生产部署时
 *  前端与 /mock 同源，同一个地址拿来就能用（dev 下 /mock 已由 Vite 代理到 8000）。 */
const mockEndpoint = computed(() =>
  project.value ? `${location.origin}/mock/${project.value.code}` : '',
)

async function copyEndpoint() {
  if (!mockEndpoint.value) return
  try {
    await copyToClipboard(mockEndpoint.value)
    ElMessage.success(t('common.copy.success'))
  } catch {
    // copyToClipboard 只在两种剪贴板通道都不可用时才抛；这时让用户自己选文本
    ElMessage.error(t('common.copy.failed'))
  }
}

// 用户名首字母（中英文均支持），用于头像圆点
const initial = computed(() => {
  const name = authStore.user?.username || ''
  return name ? name.slice(0, 1).toUpperCase() : 'U'
})

async function handleMenuCmd(cmd: string) {
  if (cmd === 'logout') {
    // 登出只清理登录态 token，保留「记住我」保存的账号密码（下次打开登录页自动填充）；
    // 上次项目记忆随登录态清空，避免下个登录用户看到别人的项目。
    clearLastProject()
    authStore.logout()
  }
  else if (cmd === 'password') openPwdDialog()
  else if (cmd === 'ai') openPersonalAiSettings()
  else if (cmd === 'users') router.push('/users')
  else if (cmd === 'settings') router.push('/settings')
}

/* ---------- 个人 AI 配置：对话框挂在 App.vue（助手面板也用同一个） ---------- */
const openPersonalAiSettings = inject<() => void>('openPersonalAiSettings', () => {})

/* ---------- 修改密码 dialog ---------- */
const pwdVisible = ref(false)
/** 被强制改密（新建/重置后首登）：弹窗不可关闭，改完才放行 */
const pwdForced = ref(false)
const pwdLoading = ref(false)
const pwdFormRef = ref<FormInstance>()
const pwdForm = reactive({ old_password: '', new_password: '', confirm_password: '' })
const pwdRules = computed<FormRules>(() => ({
  old_password: [{ required: true, message: t('shell.password.oldRequired'), trigger: 'blur' }],
  new_password: [
    { required: true, message: t('shell.password.newRequired'), trigger: 'blur' },
    {
      // 复用集中策略：长度 8-128 + 大写 + 小写 + 数字
      validator: (_r, v: string, cb) => {
        const err = validatePassword(v)
        if (err) cb(new Error(err))
        else cb()
      },
      trigger: 'blur',
    },
  ],
  confirm_password: [
    { required: true, message: t('shell.password.confirmRequired'), trigger: 'blur' },
    {
      validator: (_r, v: string, cb) => {
        if (v !== pwdForm.new_password) cb(new Error(t('shell.password.mismatch')))
        else cb()
      },
      trigger: 'blur',
    },
  ],
}))
function openPwdDialog(forced = false) {
  pwdForm.old_password = ''
  pwdForm.new_password = ''
  pwdForm.confirm_password = ''
  pwdForced.value = forced
  pwdVisible.value = true
}
// 被标强制改密的用户：任何页面打开都弹不可关闭的改密框
watch(
  () => authStore.user?.must_change_password,
  (v) => { if (v) openPwdDialog(true) },
  { immediate: true },
)
async function onChangePassword() {
  if (!pwdFormRef.value) return
  const valid = await pwdFormRef.value.validate().catch(() => false)
  if (!valid) return
  pwdLoading.value = true
  try {
    await changePassword(pwdForm.old_password, pwdForm.new_password)
    ElMessage.success(t('shell.password.updated'))
    pwdVisible.value = false
    pwdForced.value = false
    await authStore.fetchUser()
  } catch {
    // 拦截器统一弹错误
  } finally {
    pwdLoading.value = false
  }
}
</script>

<style scoped>
.app-shell {
  min-height: 100vh;
  display: flex;
  align-items: stretch;
}

/* ---------- 左侧 rail ---------- */
.app-rail {
  width: 232px;
  flex: none;
  background: var(--mp-color-bg-card);
  border-right: 1px solid var(--mp-color-border);
  display: flex;
  flex-direction: column;
  position: sticky;
  top: 0;
  height: 100vh;
  overflow: hidden;
  transition: width 220ms ease;
}
.app-shell.is-collapsed .app-rail {
  width: 64px;
}
/* 嵌入式悬停：展开/收起走 .app-rail 自身 width 过渡，内容区跟着挤压，无浮层 */

.rail-brand {
  height: 56px;
  flex: none;
  display: flex;
  align-items: center;
  padding: 0 16px;
  border-bottom: 1px solid var(--mp-color-border-light);
}

/* 左：品牌（对齐截图：深蓝圆角方块 + 白色闪电 glyph，
 * 右侧产品名 + 英文副标题；logo.svg 含 {code:200} 细节只适合大尺寸展示，
 * 侧栏用深蓝 glyph 保证小尺寸清晰；品牌是身份标识，hover 无背景变化、无选中样式） */
.rail-brand .logo-link {
  display: flex;
  align-items: center;
  gap: 10px;
  color: var(--mp-color-text-primary);
  text-decoration: none;
  border-radius: var(--mp-radius-md);
}
.rail-brand .logo-link:hover {
  background: none;
}
.logo-mark {
  width: 28px;
  height: 28px;
  flex: none;
  border-radius: 7px;
  background: #000;
  display: grid;
  place-items: center;
  color: #00d4ff;
}
.logo-mark svg {
  width: 16px;
  height: 16px;
  display: block;
}
.logo-text {
  font-size: 14px;
  font-weight: 700;
  letter-spacing: -0.01em;
  line-height: 1.25;
  white-space: nowrap;
}

/* 当前项目卡：点回工作台（对齐截图：12px 大圆角 + 绿点 + 项目名/编码两行 + 浅绿胶囊） */
/* 项目卡 + Mock 端点共用的外框（2026-10-29 合并）。
   边框 / 圆角 / 底色只在这一处定义，里面两行都是"无边"的整宽按钮——
   一个外框两个热区，视觉是一块、交互仍是两个独立动作。 */
.proj-box {
  margin: 12px 12px 4px;
  width: calc(100% - 24px);
  border: 1px solid var(--mp-color-border);
  border-radius: var(--mp-radius-md);
  background: var(--mp-color-bg-page);
  overflow: hidden;
  transition: border-color 150ms ease, box-shadow 150ms ease;
}
.proj-box:hover {
  border-color: #cbd5e1;
  box-shadow: var(--mp-shadow-sm);
}
.proj-card {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 9px 10px;
  width: 100%;
  border: none;
  border-radius: 0;
  background: transparent;
  text-align: left;
  cursor: pointer;
  font: inherit;
  transition: background 150ms ease;
}
.proj-card:hover {
  background: var(--mp-color-bg-soft);
}
.proj-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--mp-color-success);
  flex: none;
}
.proj-meta {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
}
.proj-name {
  font-size: 13px;
  font-weight: 700;
  line-height: 1.3;
  color: var(--mp-color-text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.proj-sub {
  font-size: 11px;
  color: var(--mp-color-text-secondary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
/* 可见性胶囊（对齐原型 pill-green：success-soft 底 + 深绿字 + 满圆角） */
.proj-vis {
  flex: none;
  font-size: 12px;
  font-weight: 600;
  padding: 2px 9px;
  border-radius: 999px;
  white-space: nowrap;
  background: var(--mp-color-success-soft);
  color: #15803d;
}
.proj-vis.is-private {
  background: var(--mp-color-bg-soft);
  color: var(--mp-color-text-regular);
}

/* Mock 端点：等宽 + 次级色，是"可读的正文"不是占位符（--mp-color-text-placeholder
   在白底上只有 2.56:1，那是给 input placeholder 用的）。 */
/* 端点行：外框内的第二行，靠一条细线和大卡分开 —— 不再有自己的边框/圆角，
   否则就是一个框里套一个框（用户说的"两块"正是这个观感）。 */
.proj-endpoint {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 5px 10px;
  /* Compensate horizontal padding in content-box sizing so the endpoint row
     fits the .proj-box inner width instead of being clipped by overflow:hidden. */
  width: calc(100% - 20px);
  border: none;
  border-top: 1px solid var(--mp-color-border-light);
  border-radius: 0;
  /* 2026-10-29（用户：「颜色不统一」）：原来是 bg-soft 浅灰底，和上半行
     （bg-page 白）在同一个框里形成两块色差 —— 框是要"合"的，色块却又"分"了。
     统一成透明（= 外框底色），两行只靠那条分隔线和字号/颜色区分。
     hover 才给浅灰：那是交互反馈，不是版面色块。 */
  background: transparent;
  cursor: pointer;
  font: inherit;
  text-align: left;
  min-width: 0;
  transition: background 150ms ease, color 150ms ease;
}
.proj-endpoint:hover {
  background: var(--mp-color-bg-soft);
}
.pe-url {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 11px;
  color: var(--mp-color-text-secondary);
}
.pe-icon {
  flex: none;
  font-size: 12px;
  color: var(--mp-color-text-secondary);
}
.proj-endpoint:hover .pe-url,
.proj-endpoint:hover .pe-icon {
  color: var(--mp-color-primary);
}

/* 分组导航 */
.rail-nav {
  flex: 1;
  overflow-y: auto;
  overflow-x: hidden;
  padding: 8px;
}
.nav-group {
  font-size: 11px;
  font-weight: 600;
  color: var(--mp-color-text-secondary);
  text-transform: uppercase;
  letter-spacing: 0.06em;
  padding: 12px 10px 6px;
}
.nav-item {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  /* ⚠️ border-box 是承重的：默认 content-box 下 `width:100%` 只算内容盒，
     再加上左右各 10px padding，实测项宽 236px、右边界超出 233px 的侧栏 11px
     （.app-rail 是 overflow:hidden，多出的部分被直接裁掉，选中态的蓝色底框
     右边被切一刀）。加上这条后项宽 = 侧栏内容宽，两态都不会溢出。 */
  box-sizing: border-box;
  padding: 8px 10px;
  border-radius: var(--mp-radius-md);
  font-size: 14px;
  font-weight: 500;
  color: var(--mp-color-text-regular);
  text-decoration: none;
  transition: background 150ms ease, color 150ms ease;
}
.nav-item .el-icon {
  font-size: 17px;
  color: var(--mp-color-text-secondary);
}
.nav-item:hover {
  background: var(--mp-color-bg-soft);
}
.nav-item.active {
  background: var(--mp-color-primary-soft);
  color: var(--mp-color-primary);
  font-weight: 600;
}
.nav-item.active .el-icon {
  color: var(--mp-color-primary);
}
/* 手册入口是 button，需抹掉原生按钮样式以对齐 router-link 外观 */
button.nav-item {
  background: none;
  border: none;
  cursor: pointer;
  font-family: inherit;
  text-align: left;
}

/* 底部用户卡 */
.rail-user {
  padding: 8px;
  border-top: 1px solid var(--mp-color-border-light);
}
/* 语言切换：展开态左对齐文字，窄态居中一枚图标（不隐藏） */
.lang-row {
  display: flex;
  align-items: center;
  padding: 0 4px 6px;
}
.app-shell.is-collapsed .lang-row {
  justify-content: center;
  padding: 0 0 6px;
}
.rail-user .el-dropdown {
  width: 100%;
}

.user-trigger {
  cursor: pointer;
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  padding: 8px 10px;
  border-radius: var(--mp-radius-md);
  color: var(--mp-color-text-regular);
  user-select: none;
  transition: background 200ms ease;
}
.user-trigger:hover {
  background: var(--mp-color-bg-soft);
}
.user-trigger.is-open {
  background: var(--mp-color-primary-soft);
}
.user-avatar {
  width: 32px;
  height: 32px;
  flex: none;
  border-radius: 50%;
  background: var(--mp-color-primary-soft);
  color: var(--mp-color-primary);
  font-size: 13px;
  font-weight: 700;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border: 1px solid #dbeafe;
}
.user-meta {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  text-align: left;
}
.user-name {
  font-size: 13px;
  font-weight: 600;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.user-role {
  font-size: 11px;
  color: var(--mp-color-text-secondary);
}
.arrow-icon {
  flex: none;
  font-size: 14px;
  color: var(--mp-color-text-secondary);
  transition: transform 200ms ease, color 200ms ease;
}
.user-trigger:hover .arrow-icon {
  color: var(--mp-color-text-secondary);
}
.user-trigger.is-open .arrow-icon {
  transform: rotate(180deg);
  color: var(--mp-color-primary);
}

/* 收起态：隐藏品牌文字 / 分组标题 / 导航文字 / 项目卡详情 / 用户信息，仅留图标 */
.app-shell.is-collapsed .rail-brand {
  padding: 0;
  justify-content: center;
}
.app-shell.is-collapsed .logo-text {
  display: none;
}
.app-shell.is-collapsed .proj-box {
  margin: 12px 10px 4px;
  width: calc(100% - 20px);
}
.app-shell.is-collapsed .proj-card {
  justify-content: center;
  /* 9px 与展开态 .proj-card 的上下 padding 一致 —— 垂直节奏不随收起跳变 */
  padding: 9px 0;
}
.app-shell.is-collapsed .proj-meta,
.app-shell.is-collapsed .proj-vis,
.app-shell.is-collapsed .proj-endpoint {
  display: none;
}
.app-shell.is-collapsed .rail-nav {
  padding: 8px 10px;
}
/* ⚠️ 收起态的分组标签**不退场**，改成一条 1px 细分隔线。
   原先直接 display:none，11 个导航图标连成一片，「入口 / 当前项目 / 全局」
   三组的边界彻底消失 —— 展开态有标签分隔、收起态一锅粥，用户看到的
   「排版变样」主要就是这一处。留着一条等宽线，分组节奏在两态之间才对得上。
   左右内缩 14px（比 44px 图标盒再收 8px），让线比图标窄一圈，不像表格线。 */
.app-shell.is-collapsed .nav-group {
  display: flex;
  height: 1px;
  margin: 8px 14px;
  padding: 0;
  background: var(--mp-color-border-light);
  font-size: 0;
  line-height: 0;
  color: transparent;
  overflow: hidden;
}
.app-shell.is-collapsed .nav-item {
  justify-content: center;
  /* 8px 与展开态 .nav-item 的上下 padding 一致 */
  padding: 8px 0;
}
.app-shell.is-collapsed .nav-item span {
  display: none;
}
.app-shell.is-collapsed .rail-user {
  padding: 8px 10px;
}
.app-shell.is-collapsed .user-trigger {
  justify-content: center;
  padding: 6px 0;
}
.app-shell.is-collapsed .user-meta,
.app-shell.is-collapsed .arrow-icon {
  display: none;
}

/* 底部收起区：展开态整行按钮，窄栏下竖排（展开图标+悬停开关） */
.rail-collapse {
  padding: 4px 8px 8px;
}
.rail-collapse .collapse-btn {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  width: 100%;
  padding: 8px 10px;
  border: 1px solid transparent;
  border-radius: var(--mp-radius-md);
  background: transparent;
  color: var(--mp-color-text-secondary);
  font: inherit;
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  transition: background 150ms ease, color 150ms ease;
}
.rail-collapse .collapse-btn:hover {
  background: var(--mp-color-bg-soft);
  color: var(--mp-color-text-regular);
}
.rail-collapse .collapse-btn .el-icon {
  font-size: 16px;
}
.app-shell.is-collapsed .rail-collapse {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
  padding: 4px 10px 8px;
}
.app-shell.is-collapsed .rail-collapse .collapse-btn.is-icon {
  width: auto;
  padding: 8px;
}
@media (prefers-reduced-motion: reduce) {
  .app-rail {
    transition: none;
  }
}

.app-main {
  flex: 1;
  box-sizing: border-box;
  min-width: 0;
  overflow-x: hidden;
  width: 100%;
  padding: 28px 32px 24px;
  /* 纵向 flex：内容短的视图（如工作台空态）可 flex:1 撑满剩余高度，
   * 不再依赖 calc(100vh - ...) 硬扣偏移 */
  display: flex;
  flex-direction: column;
}

</style>

<style>
/* 左下角用户菜单：圆角浮层 + 图标行 + 危险项（el-dropdown 挂载到 body，需全局样式） */
.user-dropdown.el-popper {
  border-radius: var(--mp-radius-lg) !important;
  border: 1px solid var(--mp-color-border) !important;
  box-shadow: 0 8px 24px rgba(15, 23, 42, 0.12), 0 2px 6px rgba(15, 23, 42, 0.08) !important;
  padding: 6px !important;
  overflow: hidden;
}
.user-dropdown .el-dropdown-menu {
  width: 200px !important;
  min-width: 200px !important;
  padding: 6px !important;
  border: none !important;
  box-shadow: none !important;
  background: var(--mp-color-bg-card) !important;
}
.user-dropdown .el-dropdown-menu__item {
  display: flex;
  align-items: center;
  gap: 9px;
  padding: 9px 12px !important;
  margin: 1px 0;
  border-radius: var(--mp-radius-md);
  font-size: 13.5px;
  font-weight: 500;
  line-height: 1.4;
  color: var(--mp-color-text-regular);
}
.user-dropdown .el-dropdown-menu__item .el-icon {
  font-size: 16px;
  color: var(--mp-color-text-secondary);
}
.user-dropdown .el-dropdown-menu__item:hover,
.user-dropdown .el-dropdown-menu__item:focus {
  background: var(--mp-color-primary-soft) !important;
  color: var(--mp-color-primary) !important;
}
.user-dropdown .el-dropdown-menu__item:hover .el-icon,
.user-dropdown .el-dropdown-menu__item:focus .el-icon {
  color: var(--mp-color-primary) !important;
}
/* 退出登录：红色危险语义，hover 浅红底 */
.user-dropdown .el-dropdown-menu__item.is-danger {
  color: var(--mp-color-danger);
}
.user-dropdown .el-dropdown-menu__item.is-danger .el-icon {
  color: var(--mp-color-danger);
}
.user-dropdown .el-dropdown-menu__item.is-danger:hover,
.user-dropdown .el-dropdown-menu__item.is-danger:focus {
  background: #fef2f2 !important;
  color: var(--mp-color-danger) !important;
}
.user-dropdown .el-dropdown-menu__item.is-danger:hover .el-icon,
.user-dropdown .el-dropdown-menu__item.is-danger:focus .el-icon {
  color: var(--mp-color-danger) !important;
}
/* divided 分隔线与 Element 默认的 margin 对齐 */
.user-dropdown .el-dropdown-menu__item--divided {
  margin-top: 6px !important;
  border-top: 1px solid var(--mp-color-border-light) !important;
}
.user-dropdown .el-dropdown-menu__item--divided::before {
  display: none !important;
}
</style>
