<!--
  接口详情：
    - 上方 ApiBasicForm：方法 / 路径 / match_type / priority / 名称 / 备注
    - 下方 ExampleList：example 列表 + 编辑器（左模板、右预览）

  默认选中 is_default=true 的 example，没有则取第一个。
-->
<template>
  <div v-loading="loading" class="api-detail">
    <!-- 顶部 Basic Info Bar -->
    <header class="ad-header ad-header--v2">
      <!-- 方案 A：标题行只放身份（方法 / 路径 / ID / 名称 / 保存），
           调用与路由策略下沉为带标签的三栏（Mock 调用 / 路由匹配 / 优先级）。 -->
      <div class="ad-title-row">
        <el-select v-model="form.method" class="method-select" size="small" :disabled="!canEdit">
          <el-option v-for="m in METHODS" :key="m" :label="m" :value="m" />
        </el-select>
        <el-input v-model="form.path" class="path-input path-input--mono" size="small" placeholder="/api/path" :disabled="!canEdit" />
        <span class="ad-api-id" :title="t('apiDetail.apiIdTitle')">#{{ apiId }}</span>
        <div class="ad-name-wrap">
          <el-input
            v-model="form.name"
            class="name-input"
            size="small"
            :placeholder="t('apiDetail.namePlaceholder')"
            maxlength="64"
            show-word-limit
            :disabled="!canEdit"
          />
        </div>
        <div class="ad-save-zone">
          <!-- 2026-10-12：按钮文案从「保存接口+模板」收成「保存」—— 用户要求「改成保存，
               不要其余描述」。那句补充说明（保存接口基本信息 + 当前模板、其他模板不受影响）
               搬到 tooltip 里，需要的人才悬停看，按钮上只留动作本身。 -->
          <el-tooltip :content="t('apiDetail.saveTip')" placement="top">
            <span>
              <el-button v-if="canEdit" type="primary" size="small" :disabled="saving" :loading="saving" @click="onSaveAll">{{ t('common.action.save') }}</el-button>
            </span>
          </el-tooltip>
        </div>
      </div>
      <div class="ad-desc-row" v-if="canEdit || form.description">
        <el-input
          v-model="form.description"
          class="ad-desc-input"
          size="small"
          :placeholder="t('apiDetail.descPlaceholder')"
          maxlength="200"
          :disabled="!canEdit"
        />
      </div>

      <div class="ad-meta-grid">
        <div class="ad-meta-cell">
          <div class="ad-field-label">{{ t('apiDetail.mockCall') }}</div>
          <div class="ad-url-box">
            <code class="mock-url-text" @click="onCopyMockUrl" :title="t('apiDetail.copyMockUrlTitle')">
              <span class="mock-url-value" :title="mockUrl">{{ mockUrl }}</span>
              <el-icon class="mock-url-copy-icon"><document-copy /></el-icon>
            </code>
            <el-tooltip :content="t('apiDetail.copyCurlTip')" placement="top">
              <el-button size="small" @click="onCopyCurl">
                <el-icon><promotion /></el-icon>
                <span>cURL</span>
              </el-button>
            </el-tooltip>
          </div>
        </div>
        <div class="ad-meta-cell">
          <div class="ad-field-label">{{ t('apiDetail.matchLabel') }}
            <help-icon :tip="t('apiDetail.matchTip')" anchor="match-conditions" />
          </div>
          <!-- 路径匹配方式：决定请求 URL 如何与本接口注册的 path 比对
               * exact：完全相等才命中（默认，最常用）
               * template：path 里写 /orders/{id} 占位，抽到 path_params 供模板使用
               * regex：path 当正则跑，命名组进 path_params
               -->
          <el-select
            v-model="form.match_type"
            size="small"
            class="match-type-select"
            popper-class="match-type-popper"
            :disabled="!canEdit"
            @change="onMatchTypeChange"
          >
            <el-option :label="t('apiDetail.matchExact')" value="exact">
              <div class="mt-opt">
                <span class="mt-opt-label">{{ t('apiDetail.matchExact') }}</span>
              </div>
            </el-option>
            <el-option :label="t('apiDetail.matchTemplate')" value="template">
              <div class="mt-opt">
                <span class="mt-opt-label">{{ t('apiDetail.matchTemplate') }}</span>
              </div>
            </el-option>
            <el-option :label="t('apiDetail.matchContains')" value="contains">
              <div class="mt-opt">
                <span class="mt-opt-label">{{ t('apiDetail.matchContains') }}</span>
              </div>
            </el-option>
            <el-option :label="t('apiDetail.matchRegex')" value="regex">
              <div class="mt-opt">
                <span class="mt-opt-label">{{ t('apiDetail.matchRegex') }}</span>
              </div>
            </el-option>
          </el-select>
        </div>
        <div class="ad-meta-cell">
          <div class="ad-field-label">{{ t('apiDetail.priorityLabel') }}
            <el-tooltip placement="top" :content="t('apiDetail.priorityTip')">
              <span class="ad-help-q">?</span>
            </el-tooltip>
          </div>
          <el-input-number v-model="form.priority" :min="0" :max="1000000" size="small" class="ad-prio-input" controls-position="right" :disabled="!canEdit" />
        </div>
      </div>
    </header>

    <!-- 接口级前后置已搬进下方响应模板编辑器的“前置步骤 / 后置步骤”页签（ApiStepsPane），数据仍归本页 form 所有 -->
    <!-- 主体：左侧 Example 列表 + 右侧编辑器 -->
    <main class="ad-body">
      <!-- 左侧 Stub 列表：收起态收拢到 0（嵌入式，编辑器跟着挤压）；
        收起入口只剩目录树那边的太极胶囊下半（事件联动），此处无条 -->
      <aside
        class="stub-list"
        :class="{ 'stub-list--collapsed': stubCollapsed }"
        @mouseleave="onStubZoneLeave"
      >
        <el-alert
          v-if="examples.length > 0 && !hasDefault"
          type="error"
          :closable="false"
          show-icon
          class="sl-no-default"
        >
          <template #title>{{ t('apiDetail.noDefaultTitle') }}</template>
          <template #default>
            <el-button link type="danger" size="small" @click="onCreateFallback">{{ t('apiDetail.createFallback') }}</el-button>
          </template>
        </el-alert>
        <div class="sl-head">
          <span class="sl-title">{{ t('apiDetail.stubListTitle', { n: examples.length }) }}</span>
          <div class="sl-head-actions">
            <!-- 悬停单控已移到左侧太极胶囊下半，此处不再放 -->
            <template v-if="canEdit">
            <el-tooltip :content="t('apiDetail.newStubTip')" placement="bottom">
              <el-dropdown trigger="click" @command="onCreateExample">
                <el-button size="small" type="primary" plain>
                  <el-icon><plus /></el-icon>
                </el-button>
                <template #dropdown>
                  <el-dropdown-menu>
                    <el-dropdown-item command="blank">{{ t('apiDetail.tplBlank') }}</el-dropdown-item>
                    <el-dropdown-item command="page">{{ t('apiDetail.tplPage') }}</el-dropdown-item>
                    <el-dropdown-item command="error">{{ t('apiDetail.tplError') }}</el-dropdown-item>
                  </el-dropdown-menu>
                </template>
              </el-dropdown>
            </el-tooltip>
            <!-- 多选/全选/批量删除收进更多，避免标题栏拥挤 -->
            <el-tooltip :content="t('apiDetail.moreOps')" placement="bottom">
              <el-dropdown trigger="click" @command="onStubMoreCommand">
                <el-button size="small">
                  <el-icon><more-filled /></el-icon>
                </el-button>
                <template #dropdown>
                  <el-dropdown-menu>
                    <el-dropdown-item command="toggle-multi">
                      <el-icon><operation /></el-icon>{{ multiSelectMode ? t('common.action.exitMultiSelect') : t('common.action.multiSelect') }}
                    </el-dropdown-item>
                    <el-dropdown-item v-if="multiSelectMode" command="toggle-all">
                      <el-icon><finished /></el-icon>{{ allStubChecked ? t('common.action.unselectAll') : t('common.action.selectAll') }}
                    </el-dropdown-item>
                    <el-dropdown-item
                      v-if="multiSelectMode && checkedStubIds.length > 0"
                      command="batch-delete"
                      class="is-danger"
                    >
                      <el-icon><delete /></el-icon>{{ t('apiDetail.deleteSelected', { n: checkedStubIds.length }) }}
                    </el-dropdown-item>
                  </el-dropdown-menu>
                </template>
              </el-dropdown>
            </el-tooltip>
            </template>
          </div>
        </div>
        <div class="sl-items" @contextmenu.prevent="onStubListContextMenu">
          <div
            v-for="(ex, idx) in examples"
            :key="ex.id"
            :class="['sl-item', { active: ex.id === currentExampleId, 'sl-item--drag-over': dragOverId === ex.id, 'sl-item--checked': checkedStubIds.includes(ex.id) }]"
            :draggable="canEdit && !multiSelectMode"
            @click="multiSelectMode ? toggleStubCheck(ex.id) : onSwitchExample(ex.id)"
            @contextmenu.prevent="canEdit && !multiSelectMode && onStubContextMenu($event, ex)"
            @dragstart="onDragStart($event, idx)"
            @dragover.prevent="onDragOver($event, idx)"
            @dragleave="onDragLeave"
            @drop.prevent="onDrop($event, idx)"
            @dragend="onDragEnd"
          >
            <el-checkbox
              v-if="multiSelectMode"
              :model-value="checkedStubIds.includes(ex.id)"
              @change="toggleStubCheck(ex.id)"
              @click.stop
              class="sl-item-checkbox"
            />
            <div class="sl-item-content">
              <div class="sl-item-header">
                <span class="sl-item-name">{{ ex.name }}</span>
                <span class="sl-item-status">{{ ex.status_code }}</span>
              </div>
              <div class="sl-item-meta">
                <el-tag v-if="ex.is_default" size="small" type="success" effect="plain">{{ t('apiDetail.defaultTag') }}</el-tag>
                <el-tag v-if="ex.is_recorded" size="small" type="warning" effect="plain">{{ t('apiDetail.recordedTag') }}</el-tag>
                <span class="sl-item-body-preview">{{ ex.response_body?.slice(0, 40) || '' }}</span>
              </div>
              <div class="sl-item-footer">
                <span class="sl-item-id" :title="t('apiDetail.stubIdTitle')">#{{ idx + 1 }}{{ t('apiDetail.stubRef', { id: ex.id }) }}</span>
              </div>
            </div>
          </div>
        </div>
      </aside>

      <!-- Stub 卡片右键菜单 -->
      <ul
        v-if="stubCtxMenu.visible"
        ref="stubCtxMenuEl"
        class="stub-ctx-menu"
        :style="{ left: stubCtxMenu.x + 'px', top: stubCtxMenu.y + 'px' }"
        @click.stop
      >
        <li @click="menuCreateStub">
          <el-icon><plus /></el-icon>{{ t('apiDetail.newStub') }}
        </li>
        <li v-if="stubCtxMenu.stub && !stubCtxMenu.stub.is_default" @click="menuSetDefaultStub">
          <el-icon><star /></el-icon>{{ t('common.action.setDefault') }}
        </li>
        <li @click="menuCloneStub">
          <el-icon><copy-document /></el-icon>{{ t('apiDetail.clone') }}
        </li>
        <li class="danger" @click="menuDeleteStub">
          <el-icon><delete /></el-icon>{{ t('common.action.delete') }}
        </li>
      </ul>

      <!-- Stub 列表空白区域右键菜单 -->
      <ul
        v-if="stubListCtxMenu.visible"
        ref="stubListCtxMenuEl"
        class="stub-ctx-menu"
        :style="{ left: stubListCtxMenu.x + 'px', top: stubListCtxMenu.y + 'px' }"
        @click.stop
      >
        <li @click="menuCreateStubFromList">
          <el-icon><plus /></el-icon>{{ t('apiDetail.newStub') }}
        </li>
      </ul>

      <!-- 右侧编辑器 -->
      <section class="ad-editor">
        <example-editor
          v-if="currentExample"
          :key="currentExample.id"
          ref="editorRef"
          :model-value="currentExample"
          :project-id="form.project_id"
          :mock-base-url="mockBaseUrl"
          :api-path="form.path || '/'"
          :api-method="form.method || 'GET'"
          :api-match-type="form.match_type || 'exact'"
          :readonly="!canEdit"
          :api-pre-steps="form.pre_steps"
          :api-post-steps="form.post_steps"
          @saved="onExampleSaved"
        />
        <el-empty v-else :description="t('apiDetail.selectStubHint')" />
      </section>
    </main>
  </div>
</template>

<script setup lang="ts">
const emit = defineEmits<{ (e: 'api-basic-saved'): void }>()
import HelpIcon from '@/components/common/HelpIcon.vue'
import { computed, inject, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch, type Ref } from 'vue'
import { useRoute, useRouter, onBeforeRouteLeave, onBeforeRouteUpdate } from 'vue-router'
import { CopyDocument, Delete, DocumentCopy, Expand, Finished, MoreFilled, Operation, Plus, Promotion, Star } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox, ElNotification } from 'element-plus'
import { useI18n } from 'vue-i18n'

import {
  getApi,
  getExampleHits,
  shadowPreview,
  updateApi,
  type ApiItem,
  type ApiStep,
  type HttpMethod,
  type MatchType,
} from '@/api/apis'
import type { Project } from '@/api/projects'
import {
  cloneExample,
  createExample,
  deleteExample,
  batchDeleteExamples,
  getExample,
  listExamples,
  reorderExamples,
  updateExample,
  type ApiExample,
} from '@/api/examples'
import {
  onAssistantApplied,
  type AssistantAppliedDetail,
} from '@/utils/assistantApplied'
import ExampleEditor from '@/components/workbench/ExampleEditor.vue'
import { buildMockUrl, buildMockBaseUrl } from '@/utils/mockUrl'
import { stubTemplates, type StubTemplateKind } from '@/utils/stubTemplates'
import { copyToClipboard } from '@/utils/clipboard'
import { useCtxMenu } from '@/utils/ctxMenu'
import { writeSelection, clearSelection } from '@/utils/workbenchMemory'

const METHODS: HttpMethod[] = [
  'GET',
  'POST',
  'PUT',
  'DELETE',
  'PATCH',
  'HEAD',
  'OPTIONS',
]


const { t, locale } = useI18n()
const route = useRoute()
const router = useRouter()
const apiId = computed(() => Number(route.params.apiId))
/**
 * `examples` 当前属于哪个接口。
 *
 * 第 50 轮修复：跨接口跳转（试一试 → 跳到命中模板）时 `router.push` 会**同时**
 * 改 `params.apiId` 与 `query.exampleId`，而 `watch(route.query.exampleId)`
 * 在 `load()` 的 await 之前就触发 —— 它拿**旧接口**的 examples 去查新模板 id，
 * 于是误报「模板 #747 不存在或已删除」（模板其实存在，只是属于新接口）。
 * 现在只有「examples 已属于当前 apiId」时才让 watcher 处理，否则交给 load()。
 */
const examplesForApiId = ref<number | null>(null)

// WorkbenchView 把 project 注入下来，用来拼 mock url
const workbenchProject = inject<Ref<Project | null>>('workbenchProject')
/** 内容可编辑（公开项目访客只读）；默认 true 防止非工作台挂载时误锁 */
const canEdit = inject<Ref<boolean>>('canEditProject', ref(true))
/**
 * 模板列表的悬停开关：独立偏好（按接口存），不跟目录树共用全局开关——
 * 同一面板展开/收起态必须跟自己的开关一致，否则"固定展开了开关还亮着开"。
 * OFF→ON 先收起进悬停模式；ON→OFF 先展开进手动模式。
 */
/**
 * 模板悬停恒开（单控语义：下半鱼只管显隐，悬停行为不再设开关）。
 * stubHoverPeek 保留为 true 供守卫复用。
 */
const stubHoverPeek = ref(true)
/**
 * 悬停开关即收起总控：开=收起进悬停，关=固定展开（无条件配套当前接口收起态）。
 */
/**
 * 太极下半点击：单控模板显隐（开↔收来回切），不管悬停开关。
 * 悬停只管悬停展开行为；显隐只归这半鱼点击。
 */
function toggleStubVisible() {
  clearStubPeekTimer()
  stubCollapsed.value = !stubCollapsed.value
  saveStubCollapsed()
  notifyStubRail()
}

/**
 * 模板列表嵌入式悬停展开/收回（文档流，无浮层）：
 * - 收起态只剩 16px 占位条；悬停 150ms 自动展开，移出 300ms 收回
 * - 点击占位条 = 固定展开（关悬停开关）；记忆粒度按接口
 */
const stubCollapsed = ref(false)
let stubPeekTimer: ReturnType<typeof setTimeout> | null = null
const STUB_PEEK_OPEN_DELAY = 150
const STUB_PEEK_CLOSE_DELAY = 300
function stubCollapsedKey(): string {
  return `simmock:stub-collapsed:${apiId.value || 0}`
}
function loadStubCollapsed() {
  try {
    const raw = localStorage.getItem(stubCollapsedKey())
    if (raw !== null) {
      stubCollapsed.value = raw === '1'
    } else {
      // 无偏好的新接口：与目录侧一致默认展开，保证首次点进接口就能看到响应模板列表
      stubCollapsed.value = false
    }
  } catch { stubCollapsed.value = false }
}
function saveStubCollapsed() {
  try {
    localStorage.setItem(stubCollapsedKey(), stubCollapsed.value ? '1' : '0')
  } catch { /* ignore */ }
}
function clearStubPeekTimer() {
  if (stubPeekTimer !== null) {
    clearTimeout(stubPeekTimer)
    stubPeekTimer = null
  }
}
/** 模板段开关态（经 mp-seg-on 同步；关=悬停无效+固定展开；默认关闭） */
const segStubOnLocal = ref(false)
try {
  const raw = localStorage.getItem('simmock:seg-stub-on')
  if (raw !== null) segStubOnLocal.value = raw === '1'
} catch { /* ignore */ }
function canStubPeek(): boolean {
  return segStubOnLocal.value && stubCollapsed.value
}
function onStubZoneEnter() {
  if (!canStubPeek()) return
  clearStubPeekTimer()
  stubPeekTimer = setTimeout(() => {
    if (!canStubPeek()) {
      stubPeekTimer = null
      return
    }
    stubCollapsed.value = false
    saveStubCollapsed()
    stubPeekTimer = null
    // 每次展开都从顶部展示：复位模板滚动容器
    nextTick(() => {
      document.querySelector('.stub-list .sl-items')?.scrollTo({ top: 0 })
    })
  }, STUB_PEEK_OPEN_DELAY)
}
function onStubZoneLeave() {
  clearStubPeekTimer()
  // 段开关关=固定展开，移出不收回；开+展着才自动收回
  if (!segStubOnLocal.value || stubCollapsed.value) return
  stubPeekTimer = setTimeout(() => {
    stubCollapsed.value = true
    saveStubCollapsed()
    stubPeekTimer = null
    notifyStubRail()
  }, STUB_PEEK_CLOSE_DELAY)
}
/**
 * 太极联动：目录树那边的合成胶囊需要知道模板是否收起（任一收起就露条）。
 * 收起态变化就广播，WorkbenchView 维护显隐。
 */
const STUB_RAIL_EVENT = 'mp-stub-rail'
function notifyStubRail() {
  try {
    window.dispatchEvent(new CustomEvent(STUB_RAIL_EVENT, { detail: stubCollapsed.value }))
  } catch { /* ignore */ }
}
/**
 * 太极联动（只剩两个事件）：
 * - mp-peek-stub-enter：太极悬停→模板走 150ms 延迟展开
 * - mp-toggle-stub：下半点击→单控模板显隐
 * - mp-stub-rail：模板广播收起态→太极条显隐+下半高亮
 */
const STUB_ENTER_EVENT = 'mp-peek-stub-enter'
const STUB_TOGGLE_EVENT = 'mp-toggle-stub'
const STUB_COLLAPSE_EVENT = 'mp-collapse-stub'
const STUB_EXPAND_EVENT = 'mp-expand-stub'
const SEG_ON_EVENT = 'mp-seg-on'
function onTaijiEvent(e: Event) {
  const t = (e as CustomEvent).type
  if (t === STUB_ENTER_EVENT) onStubZoneEnter()
  else if (t === STUB_TOGGLE_EVENT) toggleStubVisible()
  else if (t === STUB_EXPAND_EVENT) {
    // 开关关/太极同时关：模板固定展开常驻
    clearStubPeekTimer()
    if (stubCollapsed.value) {
      stubCollapsed.value = false
      saveStubCollapsed()
      notifyStubRail()
    }
  } else if (t === SEG_ON_EVENT) {
    // 段开关态同步：关→悬停无效（守卫自动拦）
    segStubOnLocal.value = !!((e as CustomEvent).detail?.stub ?? true)
  } else {
    // 关模板开关：模板固定展开常驻
    clearStubPeekTimer()
    if (stubCollapsed.value) {
      stubCollapsed.value = false
      saveStubCollapsed()
      notifyStubRail()
    }
  }
}
window.addEventListener(STUB_ENTER_EVENT, onTaijiEvent)
window.addEventListener(STUB_TOGGLE_EVENT, onTaijiEvent)
window.addEventListener(STUB_COLLAPSE_EVENT, onTaijiEvent)
window.addEventListener(STUB_EXPAND_EVENT, onTaijiEvent)
window.addEventListener(SEG_ON_EVENT, onTaijiEvent)
/**
 * 关闭/刷新页面的原生拦截：基本信息改了但模板没改时，编辑器内部的
 * beforeunload 不会触发，这里补上。只在卸载那一刻对比一次，无常驻消耗。
 */
function onPageBeforeUnload(e: BeforeUnloadEvent) {
  if (hasBasicChanges() || hasStubChanges()) {
    e.preventDefault()
    e.returnValue = ''
  }
}
window.addEventListener('beforeunload', onPageBeforeUnload)
loadStubCollapsed()
notifyStubRail()
/** 切接口时换收起记忆、清预览态 */
watch(apiId, () => {
  clearStubPeekTimer()
  loadStubCollapsed()
  notifyStubRail()
})
watch(stubCollapsed, () => notifyStubRail())
onBeforeUnmount(() => {
  clearStubPeekTimer()
  window.removeEventListener('beforeunload', onPageBeforeUnload)
  window.removeEventListener(STUB_ENTER_EVENT, onTaijiEvent)
  window.removeEventListener(STUB_TOGGLE_EVENT, onTaijiEvent)
  window.removeEventListener(STUB_COLLAPSE_EVENT, onTaijiEvent)
  window.removeEventListener(STUB_EXPAND_EVENT, onTaijiEvent)
  window.removeEventListener(SEG_ON_EVENT, onTaijiEvent)
})

const loading = ref(false)
const saving = ref(false)
const form = reactive<Partial<ApiItem>>({
  method: 'GET',
  path: '/',
  match_type: 'exact' as MatchType,
  priority: 0,
  name: '',
  description: '',
})

// 记录上一次保存的 API 基本信息快照；是否"有未保存修改"只在保存 / 切换 /
// 离开等离散时机按需对比一次，不做常驻监听（之前 basicDirty/stubDirty
// computed 被保存按钮 :disabled 绑定，每次击键都触发全量 JSON 序列化，多余消耗）。
let savedBasicSnapshot = JSON.stringify(form)
/** 顶部基本信息表单是否有未保存修改（按需对比） */
function hasBasicChanges(): boolean {
  return JSON.stringify(form) !== savedBasicSnapshot
}

// 拿到 ExampleEditor 的 expose（hasUnsavedChanges / onSave），用于切换 example 前确认 + 统一保存
const editorRef = ref<InstanceType<typeof ExampleEditor> | null>(null)

/** 当前响应模板是否有未保存修改（按需对比，调编辑器快照函数） */
function hasStubChanges(): boolean {
  try {
    return editorRef.value?.hasUnsavedChanges?.() ?? false
  } catch {
    return false
  }
}

// 接口级前后置：数据由 ApiStepsPane 在模板页签内直接编辑 form.pre_steps/post_steps（同引用，原地变更）

/** 后端步骤归一化：只保留 op_id/required/fallback/timeout_ms，其余丢弃 */
function normalizeApiSteps(raw: unknown): ApiStep[] {
  if (!Array.isArray(raw)) return []
  const out: ApiStep[] = []
  for (const s of raw) {
    if (!s || typeof s !== 'object') continue
    const r = s as Record<string, unknown>
    const opId = Number(r.op_id)
    if (!Number.isInteger(opId) || opId <= 0) continue
    const step: ApiStep = { op_id: opId }
    if (r.required === false) step.required = false
    if (r.fallback && typeof r.fallback === 'object') {
      step.fallback = { ...(r.fallback as Record<string, unknown>) }
    }
    // timeout_ms 缺失/脏值不落到 form：交给 ApiStepsPane 按 10s 展示，
    // 避免把后端回落后的默认值当成用户显式配置存回去
    const t = Number(r.timeout_ms)
    if (Number.isFinite(t) && t >= 100 && t <= 30_000) step.timeout_ms = Math.round(t)
    out.push(step)
  }
  return out
}

/** 接口级前后置编辑已搬进 ApiStepsPane（模板页签内），增删与 fallback 解析见该组件；数据仍归本页 form 所有，随保存透传 */

const examples = ref<ApiExample[]>([])
/** 是否有默认兜底：没有时顶通栏红警（REQ-012） */
const hasDefault = computed(() => examples.value.some((e) => e.is_default))
/** REQ-005：近 7 天命中数 + 条件摘要 */
const exampleHits = ref<Record<number, number>>({})
function condCounts(ex: ApiExample): [number, number, number, number] {
  const n = (o: any) => (o ? Object.keys(o).length : 0)
  return [n(ex.match_headers), n(ex.match_query), n(ex.match_body), n((ex as any).match_path_params)]
}
function condSummary(ex: ApiExample): string {
  const [h, q, b, p] = condCounts(ex)
  const total = h + q + b + p
  if (!total) return ex.is_default ? t('apiDetail.condFallback') : t('apiDetail.condUnconditional')
  const mode = (ex as any).match_mode === 'any' ? t('apiDetail.condAny') : t('apiDetail.condAll')
  return `H${h} Q${q} B${b} P${p}·${mode}`
}
async function loadExampleHits() {
  try {
    const { data } = await getExampleHits(apiId.value)
    exampleHits.value = data || {}
  } catch { /* 看板失败不挡主列表 */ }
}

/** 从红条一键新建兜底响应 */
async function onCreateFallback() {
  if (!canEdit.value) return
  const { data } = await createExample(apiId.value, {
    name: t('apiDetail.fallbackName'),
    status_code: 200,
    is_default: true,
    response_body: '{\n  "ok": true\n}',
    response_headers: { 'Content-Type': 'application/json' },
  })
  examples.value.push(data)
  currentExampleId.value = data.id
  ElMessage.success(t('apiDetail.fallbackCreated'))
}
const currentExampleId = ref<number | null>(null)

/**
 * 把「当前位置」记进 workbench 记忆，供侧栏「工作台」返回时还原。
 *
 * 为什么记这里而不是在 AppShell 里监听路由：模板的选中项有几条**不经过路由**
 * 的变化路径——新建（onCreateFallback）、克隆、删除当前项后回落默认。
 * 只认路由的话，这几种切走再回来会落到旧模板上。挂在 `currentExampleId` 上
 * 则「屏幕上显示的是哪张」与「记下来的是哪张」永远一致。
 */
watch(
  [currentExampleId, apiId],
  ([exId, id]) => {
    if (typeof id !== 'number' || id <= 0) return
    // 项目 id 取 form.project_id（load() 从接口填的），而不是路由的 params.id ——
    // 后者在接口详情页存在，但换成 form 这份「已与后端对齐」的值更稳，
    // 且写记忆发生在接口加载之后，不存在「project_id 还没填就先记了空」。
    writeSelection(form.project_id, { apiId: id, exampleId: exId })
  },
  { immediate: true },
)

// 单独跟踪当前正在切换默认的 example id，让按钮显示 loading 同时屏蔽重复点击
const settingDefaultId = ref<number | null>(null)
// 同理，跟踪当前正在克隆的 example id，避免双击重复发起
const cloningExampleId = ref<number | null>(null)
const currentExample = computed(() =>
  examples.value.find((e) => e.id === currentExampleId.value) || null,
)

// ----------- 多选模式 -----------
const multiSelectMode = ref(false)
const checkedStubIds = ref<number[]>([])
const allStubChecked = computed(() =>
  examples.value.length > 0 && checkedStubIds.value.length === examples.value.length,
)

function toggleMultiSelect() {
  multiSelectMode.value = !multiSelectMode.value
  if (!multiSelectMode.value) {
    checkedStubIds.value = []
  }
}

/** 标题栏「更多」命令分发：多选 / 全选 / 批量删除 */
function onStubMoreCommand(cmd: string) {
  if (cmd === 'toggle-multi') toggleMultiSelect()
  else if (cmd === 'toggle-all') toggleSelectAllStubs()
  else if (cmd === 'batch-delete') onBatchDeleteStubs()
}

function toggleSelectAllStubs() {
  if (allStubChecked.value) {
    checkedStubIds.value = []
  } else {
    checkedStubIds.value = examples.value.map((e) => e.id)
  }
}

function toggleStubCheck(id: number) {
  const idx = checkedStubIds.value.indexOf(id)
  if (idx >= 0) {
    checkedStubIds.value.splice(idx, 1)
  } else {
    checkedStubIds.value.push(id)
  }
}

async function onBatchDeleteStubs() {
  if (!canEdit.value) return
  if (checkedStubIds.value.length === 0) return
  try {
    const killsDefault =
      checkedStubIds.value.length > 0 &&
      examples.value.filter((e) => e.is_default).every((e) => checkedStubIds.value.includes(e.id))
    await ElMessageBox.confirm(
      t('apiDetail.batchDeleteConfirm', {
        n: checkedStubIds.value.length,
        detail: killsDefault ? t('apiDetail.batchDeleteDetailDefault') : '',
      }),
      t('apiDetail.batchDeleteTitle'),
      { type: 'warning', confirmButtonText: t('common.action.delete'), cancelButtonText: t('common.action.cancel') },
    )
    await batchDeleteExamples(apiId.value, checkedStubIds.value)
    ElMessage.success(t('apiDetail.deletedCount', { n: checkedStubIds.value.length }))
    // 从本地列表移除已删除的
    const deletedIds = new Set(checkedStubIds.value)
    examples.value = examples.value.filter((e) => !deletedIds.has(e.id))
    // 如果当前选中的被删除了，切到第一个
    if (currentExampleId.value && deletedIds.has(currentExampleId.value)) {
      currentExampleId.value = examples.value[0]?.id ?? null
    }
    checkedStubIds.value = []
    multiSelectMode.value = false
  } catch {
    // 用户取消
  }
}

/**
 * 拼出可访问的 mock URL：
 * - base_path 是项目设置里的前缀（例如 /demo），缺省取 project.code
 * - 接口 path 已经以 / 开头，所以直接拼
 * - 不强制 origin，使用 location.origin 让本地 / 测试 / 生产环境通用
 * - 路径里的 {param} 不替换，让测试工程师自己改成具体值
 */
const mockUrl = computed(() => buildMockUrl(workbenchProject?.value, form.path))
/** REQ-003：复制用 URL——{param} 占位替换为示例值 1，直接 curl 可调通 */
const mockUrlForCopy = computed(() => mockUrl.value.replace(/\{[^/]+\}/g, '1'))
const mockUrlHasParams = computed(() => /\{[^/]+\}/.test(mockUrl.value))

/**
 * 试一试用的 mock 基础 URL：origin + base_path（不带 api path）。
 * 试一试里的"模拟请求 path"由用户自由填（比如把模板 /orders/{id} 改成
 * /orders/123 看真实命中），所以这里只给前缀。
 */
const mockBaseUrl = computed(() => buildMockBaseUrl(workbenchProject?.value))

/**
 * Mock URL 横向滚轮：URL 超长被截断时，悬浮上去滚滚轮即可横向查看全文。
 * 只靠 CSS 的 overflow-x 在部分浏览器（Safari）下竖滚轮不会自动转横滚，
 * 所以这里显式接管；短 URL 无溢出时不拦截，页面正常滚动不受影响。
 */

async function onCopyMockUrl() {
  try {
    await copyToClipboard(mockUrlForCopy.value)
    ElMessage.success(
      mockUrlHasParams.value
        ? t('apiDetail.copyMockWithParams', { param: '{param}' })
        : t('apiDetail.copyMock'),
    )
  } catch {
    ElMessage.error(t('apiDetail.copyFailed'))
  }
}

/** 当前模板 equalTo 条件 → curl 的 query/header（REQ-003 开箱可命中） */
function condEqualPairs(obj: any): [string, string][] {
  const out: [string, string][] = []
  if (obj && typeof obj === 'object') {
    for (const [k, v] of Object.entries(obj)) {
      const vv: any = v
      if (vv && typeof vv === 'object' && (vv.operator || 'equalTo') === 'equalTo') {
        out.push([k, String(vv.value ?? '')])
      } else if (typeof vv === 'string') {
        out.push([k, vv])
      }
    }
  }
  return out
}

async function onCopyCurl() {
  const method = (form.method || 'GET').toUpperCase()
  const hasBody = ['POST', 'PUT', 'PATCH', 'DELETE'].includes(method)
  let url = mockUrlForCopy.value
  const ex = currentExample.value
  const qrys = condEqualPairs((ex as any)?.match_query)
  if (qrys.length) {
    const sep = url.includes('?') ? '&' : '?'
    url += sep + qrys.map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(v)}`).join('&')
  }
  const parts = ['curl -i', `-X ${method}`, `'${url}'`]
  for (const [k, v] of condEqualPairs((ex as any)?.match_headers)) {
    parts.push(`-H '${k}: ${v}'`)
  }
  if (hasBody) parts.push(`-H 'Content-Type: application/json' -d '{}'`)
  try {
    await copyToClipboard(parts.join(' '))
    ElMessage.success(
      qrys.length ? t('apiDetail.copyCurlWithParams') : t('apiDetail.copyCurl'),
    )
  } catch {
    ElMessage.error(t('apiDetail.copyFailed'))
  }
}

watch(apiId, load, { immediate: true })

async function load() {
  if (!apiId.value) return
  examplesForApiId.value = null   // 加载期间 examples 还属于旧接口
  loading.value = true
  try {
    const [{ data: api }, { data: ex }] = await Promise.all([
      // silent：接口可能刚好被删了（尤其从侧栏「工作台」还原上次位置时）。
      // 那不是异常路径，交给下面的 catch 说人话，而不是弹接口层的原始报错。
      getApi(apiId.value, { silent: true }),
      listExamples(apiId.value),
    ])
    Object.assign(form, {
      method: api.method,
      path: api.path,
      match_type: api.match_type,
      priority: api.priority,
      name: api.name || '',
      description: api.description || '',
      project_id: api.project_id,
      pre_steps: normalizeApiSteps((api as ApiItem).pre_steps),
      post_steps: normalizeApiSteps((api as ApiItem).post_steps),
    })
    // 加载完成即为干净基线，否则保存会被误判为"有修改"
    //（初始快照是空表单默认值，还多了 project_id 键）
    savedBasicSnapshot = JSON.stringify(form)
    prevMatchType.value = api.match_type || 'exact'
    examples.value = ex
    examplesForApiId.value = apiId.value
    loadExampleHits()
    // 调用日志可带 ?exampleId= 跳到命中模板：存在则选中，不存在（已删/跨接口）则警告并回落默认
    const requested = requestedExampleId()
    if (requested !== null) {
      if (ex.some((e) => e.id === requested)) {
        currentExampleId.value = requested
      } else {
        const def = ex.find((e) => e.is_default) || ex[0]
        currentExampleId.value = def?.id ?? null
        ElMessage.warning(t('apiDetail.stubNotFound', { n: requested }))
      }
    } else {
      // 优先选默认 example
      const def = ex.find((e) => e.is_default) || ex[0]
      currentExampleId.value = def?.id ?? null
    }
  } catch (e) {
    // 接口取不到（被删 / 无权 / 网络故障）。原本这里是 `try/finally` 无 catch，
    // 失败会变成 unhandled rejection 并把人留在半加载的坏页面上。
    // 侧栏「工作台」会还原上次看的位置，这让「那个接口已被删除」变得可达。
    // 清掉这条失效记录并退回工作台空态——空态是安全的一侧。
    clearSelection(form.project_id)
    const pid = Number(route.params.id)
    ElMessage.warning(t('apiDetail.apiGone'))
    router.replace(
      Number.isFinite(pid) && pid > 0
        ? { name: 'workbench-home', params: { id: pid } }
        : { name: 'projects' },
    ).catch(() => {})
  } finally {
    loading.value = false
  }
}

/**
 * 助手应用 / 撤销后的刷新（2026-11-01 真实 UI 实测）。
 *
 * 不刷新时编辑器停在旧数据（响应体、名称、示例级 pre_steps），Save 却仍可点——
 * 后端已改成落 ai_apply 版本（旧编辑器再保存会 409），但显示仍然骗人。这里按
 * example_id 重新拉一次：有未保存修改时**不覆盖**用户草稿，只提示；否则替换
 * 列表项，ExampleEditor 的 modelValue watcher 会重置表单与干净基线。
 */
/** 连续两次 AI 应用时，慢的旧响应不能覆盖快的新响应 */
let assistantRefreshSeq = 0

async function refreshAfterAssistantApply(
  detail: AssistantAppliedDetail,
): Promise<void> {
  if (detail.example_id == null) return
  const pid = workbenchProject?.value?.id
  if (detail.project_id != null && pid != null && detail.project_id !== pid) return
  if (!examples.value.some((e) => e.id === detail.example_id)) return
  // 序号必须在**脏检查**提前返回之前自增：否则本次因「有草稿」提前返回时，
  // 前一次仍在途的刷新不会被作废，回来后会把用户草稿覆盖掉。（前面三个
  // return 是「这条广播与我无关」，不会启动刷新，无需作废在途请求。）
  const seq = ++assistantRefreshSeq
  if (editorRef.value?.hasUnsavedChanges?.()) {
    ElMessage.warning(t('apiDetail.assistantAppliedDirty'))
    return
  }
  const isCurrent = currentExampleId.value === detail.example_id
  try {
    // 先取版本、后取内容：两次请求之间若发生并发写，得到「旧版本 + 新内容」，
    // 保存会 409（安全）；反过来「新版本 + 旧内容」会以新 If-Match 静默覆盖。
    // undefined = 取版本失败 → 不落版本，保留编辑器旧值（宁可 409）。
    const version = isCurrent
      ? await editorRef.value?.fetchLatestVersion?.()
      : undefined
    if (seq !== assistantRefreshSeq) return
    const { data } = await getExample(detail.example_id)
    // await 期间可能：① 又来了一次应用（seq 过期）；② 用户开始编辑
    // （草稿会被下面的 splice 重置丢掉）；③ 切走了示例（版本不能串号）。
    // 三者都必须放弃本次刷新。
    if (seq !== assistantRefreshSeq) return
    if (editorRef.value?.hasUnsavedChanges?.()) {
      ElMessage.warning(t('apiDetail.assistantAppliedDirty'))
      return
    }
    // await 期间列表可能变了：按 id 重新定位，不按旧下标写回
    const at = examples.value.findIndex((e) => e.id === detail.example_id)
    if (at >= 0) examples.value.splice(at, 1, data)
    // id 不变 → ExampleEditor 的 id watcher 不会重跑；内容与版本都取到后才
    // 显式落版本，否则下一次保存拿旧 If-Match 必 409。
    if (
      isCurrent &&
      currentExampleId.value === detail.example_id &&
      version !== undefined
    ) {
      editorRef.value?.setLatestVersion?.(version ?? null)
    }
  } catch {
    // 刷新失败不打断当前编辑：下次切换 / 保存时的版本冲突检查会兜住
  }
}
const stopAssistantApplied = onAssistantApplied((detail) => {
  void refreshAfterAssistantApply(detail)
})
onBeforeUnmount(stopAssistantApplied)

/**
 * 日志跳转用：从 ?exampleId= 解析目标模板 id。
 * 非数字（缺省/乱串）返回 null——调用方按默认模板处理，不弹警告。
 */
function requestedExampleId(): number | null {
  const raw = route.query.exampleId
  const s = Array.isArray(raw) ? raw[0] : raw
  if (s === null || s === undefined || s === '') return null
  const n = Number(s)
  return Number.isInteger(n) && n > 0 ? n : null
}

/** ?exampleId= 变化（同接口内跳转另一模板）：脏检查后切换；目标不存在则警告并保持当前 */
watch(
  () => route.query.exampleId,
  async (v) => {
    // 跨接口跳转时 examples 还是旧接口的 —— 由 load() 在加载完后按 ?exampleId= 选中
    if (!apiId.value || examplesForApiId.value !== apiId.value) return
    if (examples.value.length === 0) return
    const s = Array.isArray(v) ? v[0] : v
    if (s === null || s === undefined || s === '') return
    const n = Number(s)
    if (!Number.isInteger(n) || n <= 0) return
    if (n === currentExampleId.value) return
    if (!examples.value.some((e) => e.id === n)) {
      ElMessage.warning(t('apiDetail.stubGone', { n }))
      return
    }
    if ((await confirmDiscardIfDirty()) === false) {
      // 用户选继续编辑：把 URL  query 拧回当前模板，避免地址与选中不一致
      router.replace({ query: { ...route.query, exampleId: String(currentExampleId.value ?? '') } }).catch(() => {})
      return
    }
    currentExampleId.value = n
  },
)

/**
 * 切换 example 前的拦截：
 * 当前编辑器有未保存修改时，先弹个确认；用户选"放弃"才真的切。
 * 不能放在 watch 里做拦截——因为 currentExampleId 是 v-model 模式的本地状态，
 * 在 setter 阶段拦截需要 setter 函数，复杂；这里把 li 的 click handler
 * 改成显式调用，简单直接。
 */
async function onSwitchExample(id: number) {
  if (id === currentExampleId.value) return
  if (await confirmDiscardIfDirty() === false) return
  currentExampleId.value = id
  // 手动切换后把 ?exampleId= 同步进 URL：刷新/分享可复现当前模板；replace 不污染历史
  if (String(route.query.exampleId ?? '') !== String(id)) {
    router.replace({ query: { ...route.query, exampleId: String(id) } }).catch(() => {})
  }
}

/**
 * 公用未保存确认：当前编辑器有未改保存时弹确认弹窗。
 * 返回 true 表示"可以继续/丢弃"，false 表示"用户取消、保持原状"。
 * 抽公共方法是为了让 切 Stub / 切 API / 离开本路由 三处复用同一文案
 * 和按钮顺序，体验一致。
 */
async function confirmDiscardIfDirty(): Promise<boolean> {
  if (!hasBasicChanges() && !hasStubChanges()) return true
  try {
    await ElMessageBox.confirm(
      t('apiDetail.discardConfirm'),
      t('apiDetail.discardTitle'),
      {
        type: 'warning',
        confirmButtonText: t('apiDetail.leaveConfirm'),
        cancelButtonText: t('apiDetail.keepEditing'),
      },
    )
    return true
  } catch {
    return false
  }
}

/**
 * 路由更新拦截：在 /projects/X/workbench/apis/1 ↔ /apis/2 之间切换属于
 * 路由 update（同一个组件实例复用）。在 props.apiId 真正变化之前问一下，
 * 用户选「继续编辑」则中断本次导航。
 */
onBeforeRouteUpdate(async (to, from, next) => {
  if (to.params.apiId === from.params.apiId) {
    next()
    return
  }
  const ok = await confirmDiscardIfDirty()
  next(ok)
})

/**
 * 路由离开拦截：跳到日志、回到项目列表、退出登录等情况触发。
 * 关闭/刷新页面由 ExampleEditor 内部的 beforeunload 监听负责，
 * 那是浏览器原生弹窗，不能定制文案但能拦住整页关闭。
 */
onBeforeRouteLeave(async (_to, _from, next) => {
  const ok = await confirmDiscardIfDirty()
  next(ok)
})

/** REQ-010：切离 template/regex 时，Path 条件提不出参数成死条件。
 * 有残留则二次确认，确认后立即清除落库（结构性变更不等保存按钮）。 */
const prevMatchType = ref<string>('exact')
async function onMatchTypeChange(v: string) {
  if (!canEdit.value) { prevMatchType.value = v; return }
  // REQ-009：切到 contains/regex 先看覆盖面（同 method 接口都可能被吞流量）
  if (v === 'contains' || v === 'regex') {
    try {
      const { data: shadowed, truncated } = await shadowPreview(
        form.project_id || 0, form.method || 'GET', apiId.value,
        form.path || '', v,
      )
      // 截断时不能把 length 当总数（第 27 轮 P2-1）：服务端扫描有墙钟预算，
      // 返回的只是"已扫描部分"，必须显式告诉用户自己再核一遍。
      if (shadowed.length > 0 || truncated) {
        const list = shadowed.slice(0, 8)
          .map((a) => `${a.method} ${a.path}${a.name ? `（${a.name}）` : ''}`)
          .join('\n')
        // 截断有两种来源（扫描时间预算 / 结果条数上限），文案统一说"已达上限"
        // 而不是"时间上限"；ElMessageBox 默认纯文本，不能用 Markdown 的 **。
        const more = truncated
          ? t('apiDetail.shadowTruncated', { n: shadowed.length })
          : (shadowed.length > 8 ? t('apiDetail.shadowMore', { n: shadowed.length }) : '')
        await ElMessageBox.confirm(
          t('apiDetail.shadowConfirm', { list, more }),
          t('apiDetail.shadowTitle'),
          { type: 'warning', confirmButtonText: t('apiDetail.switchConfirm'), cancelButtonText: t('common.action.cancel') },
        )
      }
    } catch {
      // 取消或网络失败一律回滚下拉框，安全优先
      form.match_type = prevMatchType.value as any
      return
    }
  }
  prevMatchType.value = v
  if (v === 'template' || v === 'regex') return
  const affected = examples.value.filter(
    (e) => e.match_path_params && Object.keys(e.match_path_params).length > 0,
  )
  if (affected.length === 0) return
  try {
    await ElMessageBox.confirm(
      t('apiDetail.clearDeadConfirm', { n: affected.length }),
      t('apiDetail.clearDeadTitle'),
      { type: 'warning', confirmButtonText: t('apiDetail.clearAndContinue'), cancelButtonText: t('common.action.cancel') },
    )
  } catch {
    return
  }
  for (const ex of affected) {
    const { data: updated } = await updateExample(ex.id, { match_path_params: null })
    const idx = examples.value.findIndex((e) => e.id === ex.id)
    if (idx >= 0) examples.value[idx] = updated
  }
  ElMessage.success(t('apiDetail.clearedDead', { n: affected.length }))
}

async function onSaveAll() {
  if (!canEdit.value) return
  // REQ-001：名称必填，空名称禁存（否则目录树与日志无法辨识）
  if (!(form.name || '').trim()) {
    ElMessage.warning(t('apiDetail.nameRequired'))
    return
  }
  // 按需对比一次，决定本次保存什么；都没改就直接提示返回，避免空 PUT
  const needBasic = hasBasicChanges()
  const needStub = hasStubChanges()
  if (!needBasic && !needStub) {
    ElMessage.info(t('apiDetail.noChanges'))
    return
  }
  saving.value = true
  try {
    let savedBasic = false
    // 保存 API 基本信息（如果有修改）
    if (needBasic) {
      await updateApi(apiId.value, form)
      savedBasicSnapshot = JSON.stringify(form)
      savedBasic = true
      // 名称/路径变了要同步左侧目录树显示
      emit('api-basic-saved')
    }
    // 保存当前 Stub（如果有修改）—— onSave 内部会弹带模板名的提示，直接返回
    if (needStub && editorRef.value?.onSave) {
      await editorRef.value.onSave()
      if (savedBasic) ElMessage.success(t('apiDetail.basicSaved'))
      return
    }
    // 仅保存了基本信息时才弹提示
    if (savedBasic) {
      ElMessage.success(t('apiDetail.basicSaved'))
    }
  } catch (e: any) {
    // updateApi / updateExample 失败时 axios 拦截器已弹错误 toast，这里静默
  } finally {
    saving.value = false
  }
}

/** REQ-006：新建三选一（空 JSON / 列表分页 / 错误体）。
 *  正文是**仿后端响应体**的示例数据（不是界面文案），但示例值跟界面语言走
 *  —— 英文界面新建 Error body 却拿到「参数错误」是个假 bug 信号
 *  （2026-10-30 用户实测）。两个语言的常量都维护在 utils/stubTemplates.ts，
 *  守卫直接 import 真跑，不在 .vue 里堆三元表达式。 */
async function onCreateExample(kind: string = 'blank') {
  if (!canEdit.value) return
  const templates = stubTemplates(locale.value === 'en')
  const tpl = templates[kind as StubTemplateKind] || templates.blank
  const { data } = await createExample(apiId.value, {
    name: t('apiDetail.stubName', { n: examples.value.length + 1 }),
    status_code: tpl.status_code,
    is_default: examples.value.length === 0,
    response_body: tpl.body,
    response_headers: { 'Content-Type': 'application/json' },
  })
  examples.value.push(data)
  currentExampleId.value = data.id
}

function onExampleSaved(updated: ApiExample) {
  const idx = examples.value.findIndex((e) => e.id === updated.id)
  if (idx >= 0) examples.value[idx] = updated
  // 切换默认时其它 example 的 is_default 也要刷新，简便起见整体重拉
  if (updated.is_default) load()
}

/**
 * 在列表项上点"设为默认"。
 *
 * 这里不复用 load()：因为整列表重拉会导致用户在编辑器里的草稿状态、
 * 折叠态、滚动位置全部丢失。所以只在本地数组里把所有 is_default 翻成
 * false，再把目标那条置为 true。后端的"同 API 唯一默认"约束已经
 * 在 PUT /examples 内部维护好，前端只是把视图同步过去。
 */
async function onSetDefault(ex: ApiExample) {
  if (ex.is_default) return
  settingDefaultId.value = ex.id
  try {
    const { data } = await updateExample(ex.id, { is_default: true })
    examples.value = examples.value.map((e) =>
      e.id === ex.id ? data : { ...e, is_default: false },
    )
    ElMessage.success(t('apiDetail.defaultSet', { name: ex.name }))
  } finally {
    settingDefaultId.value = null
  }
}

/**
 * 克隆一个 example。
 *
 * 后端会自动选不冲突的 name（追加「（副本）」/「（副本）-2」/...），
 * 并把 is_default 强制为 false。
 * 这里不重拉整个列表，原因和 onSetDefault 一样：保持编辑器草稿、
 * 折叠态等本地视图不被破坏，只在数组末尾 push 新条目并切到它，
 * 方便用户在它的基础上继续微调。
 */
async function onCloneExample(ex: ApiExample) {
  cloningExampleId.value = ex.id
  try {
    const { data } = await cloneExample(ex.id)
    examples.value.push(data)
    currentExampleId.value = data.id
    // REQ-013：克隆体继承全部条件但非默认，易"改名即以为生效"。
    // 有条件时明确提示并引导去试一试验证。
    const hasConds = [data.match_headers, data.match_query, data.match_body, data.match_path_params]
      .some((c) => c && Object.keys(c).length > 0)
    if (hasConds && !data.is_default) {
      try {
        await ElMessageBox.confirm(
          t('apiDetail.cloneHasConds', { name: data.name }),
          t('apiDetail.cloneTitle'),
          { type: 'info', confirmButtonText: t('apiDetail.goTry'), cancelButtonText: t('apiDetail.gotIt') },
        )
        editorRef.value?.openTry?.()
      } catch { /* 用户选知道了 */ }
    } else {
      ElMessage.success(t('apiDetail.cloned', { name: data.name }))
    }
  } finally {
    cloningExampleId.value = null
  }
}

function onExampleDeleted(id: number) {
  examples.value = examples.value.filter((e) => e.id !== id)
  if (currentExampleId.value === id) {
    currentExampleId.value = examples.value[0]?.id ?? null
  }
}

async function onDeleteExample(id: number) {
  await deleteExample(id)
  // REQ-042：删错指引（内容改错→历史版本回滚；整条删错→审计还原）
  ElNotification.success({
    title: t('apiDetail.deletedNotifyTitle'),
    message: t('apiDetail.deletedNotifyMsg'),
    duration: 6000,
  })
  onExampleDeleted(id)
}

// ----------- Stub 右键菜单 -----------
const stubCtxMenu = ref<{ visible: boolean; x: number; y: number; stub: ApiExample | null }>({
  visible: false, x: 0, y: 0, stub: null,
})
const stubListCtxMenu = ref<{ visible: boolean; x: number; y: number }>({
  visible: false, x: 0, y: 0,
})

const stubCtxMenuEl = ref<HTMLElement | null>(null)
const stubListCtxMenuEl = ref<HTMLElement | null>(null)
const { open: openStubCtxMenu, close: closeStubCtxMenu } = useCtxMenu(stubCtxMenu, stubCtxMenuEl)
const { open: openStubListCtxMenu, close: closeStubListCtxMenu } = useCtxMenu(
  stubListCtxMenu,
  stubListCtxMenuEl,
)

function onStubContextMenu(event: MouseEvent, ex: ApiExample) {
  event.preventDefault()
  event.stopPropagation()
  closeStubListCtxMenu()
  stubCtxMenu.value.stub = ex
  // capture 阶段监听关闭，见 @/utils/ctxMenu
  openStubCtxMenu(event.clientX, event.clientY)
}

function onStubListContextMenu(event: MouseEvent) {
  event.preventDefault()
  closeStubCtxMenu()
  // capture 阶段监听关闭，同上
  openStubListCtxMenu(event.clientX, event.clientY)
}

async function menuCreateStub() {
  if (!canEdit.value) return
  closeStubCtxMenu()
  await onCreateExample()
}

async function menuCreateStubFromList() {
  if (!canEdit.value) return
  closeStubListCtxMenu()
  await onCreateExample()
}

async function menuCloneStub() {
  if (!canEdit.value) return
  const ex = stubCtxMenu.value.stub
  closeStubCtxMenu()
  if (!ex) return
  await onCloneExample(ex)
}

async function menuSetDefaultStub() {
  if (!canEdit.value) return
  const ex = stubCtxMenu.value.stub
  closeStubCtxMenu()
  if (!ex || ex.is_default) return
  await onSetDefault(ex)
}

async function menuDeleteStub() {
  if (!canEdit.value) return
  const ex = stubCtxMenu.value.stub
  closeStubCtxMenu()
  if (!ex) return
  try {
    const isLastDefault =
      ex.is_default && examples.value.filter((e) => e.is_default).length <= 1
    await ElMessageBox.confirm(
      t('apiDetail.deleteConfirm', {
        name: ex.name,
        detail: isLastDefault ? t('apiDetail.deleteDetailDefault') : '',
      }),
      t('apiDetail.deleteTitle'),
      { type: 'warning' },
    )
    await onDeleteExample(ex.id)
  } catch {
    // 用户取消
  }
}

// ----------- Stub 拖拽排序 -----------
const dragFromIdx = ref<number | null>(null)
const dragOverId = ref<number | null>(null)

function onDragStart(event: DragEvent, idx: number) {
  dragFromIdx.value = idx
  event.dataTransfer!.effectAllowed = 'move'
  event.dataTransfer!.setData('text/plain', String(idx))
}

function onDragOver(event: DragEvent, idx: number) {
  if (dragFromIdx.value === null || dragFromIdx.value === idx) {
    dragOverId.value = null
    return
  }
  dragOverId.value = examples.value[idx].id
}

function onDragLeave() {
  dragOverId.value = null
}

async function onDrop(event: DragEvent, toIdx: number) {
  if (!canEdit.value) return
  const fromIdx = dragFromIdx.value
  dragOverId.value = null
  if (fromIdx === null || fromIdx === toIdx) return

  const list = [...examples.value]
  const [moved] = list.splice(fromIdx, 1)
  list.splice(toIdx, 0, moved)
  examples.value = list

  // 写入后端
  const items = list.map((ex, i) => ({ id: ex.id, sort_order: i }))
  try {
    await reorderExamples(apiId.value, items)
    ElMessage.success(t('apiDetail.sorted'))
  } catch {
    await load()
  }
}

function onDragEnd() {
  dragFromIdx.value = null
  dragOverId.value = null
}
</script>

<style scoped>
.api-detail {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-height: 0;
}

/* ===== 顶部信息栏 ===== */
.ad-header {
  border-bottom: 1px solid var(--mp-color-border);
  padding: 8px 12px;
  background: var(--mp-color-bg-card);
}
.ad-header-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}
.ad-header-row-primary {
  /* 接口定义本身：方法 + 路径 + tag */
}
.ad-header-row-secondary {
  margin-top: 8px;
  padding-top: 8px;
  border-top: 1px dashed var(--mp-color-border-light, #ebeef5);
}
.ad-url-group {
  display: flex;
  align-items: center;
  gap: 6px;
  flex: 1 1 auto;
  min-width: 0;          /* 让内部 ellipsis 真的生效 */
}
.ad-prio-label {
  font-size: 12px;
  color: var(--mp-color-text-secondary);
  white-space: nowrap;   /* 防止「优」「先」「级」被压成竖排 */
  margin-right: 2px;
}
.ad-prio-input { width: 96px; flex: 0 0 auto; }
/* 与 .path-input 同一条道理：el-select 原先 style="width:150px" 写死，
   而 .ad-meta-grid 的列宽由视口决定（宽屏 1fr 实测只有 140px），
   150px 的控件会向右溢出 26px、压住「优先级」那一格。
   改成吃满列宽 + max-width 保住宽屏下的观感宽度。 */
.match-type-select { width: 100%; max-width: 150px; min-width: 0; }
.ad-prio-hint {
  font-size: 11px;
  color: var(--mp-color-text-secondary);
  white-space: nowrap;
  cursor: help;
}
.ad-method-path {
  display: flex;
  align-items: center;
  gap: 6px;
}
.ad-api-id {
  font-size: 11px;
  font-weight: 600;
  color: var(--mp-color-primary);
  background: #ecf5ff;
  border: 1px solid #d9ecff;
  padding: 1px 6px;
  border-radius: 3px;
  flex-shrink: 0;
  white-space: nowrap;
}
.method-select { width: 88px; }
/* ⚠️ path 输入框必须吃满网格列，不能写死 width：
   .ad-title-row 的列是 minmax(120px, 1.3fr)，列宽由视口决定。
   写死 300px 时，列只有 ~210px 的那些宽度下输入框会向右溢出，
   盖住紧跟其后的 .ad-api-id（实测：path right=1047 而 id x=903，
   数字被压在输入框底下，用户看到的就是「标签会存在遮挡」）。
   300px 只是常见的观感宽度，交给 flex/grid 去算。 */
.path-input { width: 100%; max-width: 300px; min-width: 0; }
/* 同 .path-input：列宽由 grid 决定，写死宽度会在窄列下溢出。
   220px 只作上限 —— 宽屏下列够宽就吃满，窄屏下收缩而不是盖住邻居。 */
.name-input { width: 100%; max-width: 220px; min-width: 0; }
.ad-header-row-desc { margin-top: 8px; }
.ad-header-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: nowrap;            /* 第二行的右侧控件块尽量保持一行 */
  flex: 0 0 auto;
}
.mock-url-text {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12px;
  color: var(--mp-color-text-secondary);
  background: var(--mp-color-bg-soft);
  padding: 3px 8px;
  border-radius: 4px;
  flex: 1 1 auto;
  min-width: 0;
  cursor: pointer;
  transition: background 0.15s ease;
}
.mock-url-text:hover {
  background: var(--mp-color-fill-light, #ecf5ff);
}
.mock-url-value {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.mock-url-copy-icon {
  flex: 0 0 auto;
  font-size: 12px;
  color: var(--mp-color-text-tertiary, #909399);
}
.mock-url-text:hover .mock-url-copy-icon {
  color: var(--mp-color-primary, #409eff);
}

/* ===== 页头 v2（方案 A：身份行 + 三栏） ===== */
.ad-header--v2 { padding: 12px 16px; }
.ad-title-row {
  display: grid;
  grid-template-columns: auto minmax(120px, 1.3fr) auto minmax(140px, 1fr) auto;
  align-items: center;
  gap: 8px;
}
.path-input--mono :deep(.el-input__inner) {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-weight: 700;
}
.ad-name-wrap { display: flex; min-width: 0; }
.ad-name-wrap .el-input { flex: 1; min-width: 0; }
.ad-save-zone { display: flex; align-items: center; gap: 8px; justify-self: end; }
.ad-desc-row { margin-top: 8px; }
.ad-desc-input :deep(.el-input__wrapper) { box-shadow: none; background: transparent; }
.ad-desc-input :deep(.el-input__wrapper):hover { box-shadow: 0 0 0 1px var(--mp-color-border) inset; background: var(--mp-color-bg-soft, #f7f8fa); }
.ad-desc-input :deep(.el-input__wrapper.is-focus) { box-shadow: 0 0 0 1px var(--el-color-primary) inset; background: #fff; }
.ad-meta-grid { display: grid; grid-template-columns: 1.5fr 1fr 1fr; gap: 0; margin-top: 10px; border-top: 1px dashed var(--mp-color-border-light, #ebeef5); padding-top: 10px; }
.ad-meta-cell { padding: 0 16px; min-width: 0; }
.ad-meta-cell:first-child { padding-left: 0; }
.ad-meta-cell + .ad-meta-cell { border-left: 1px solid var(--mp-color-border-light, #eef0f3); }
.ad-field-label { font-size: 12px; color: var(--mp-color-text-secondary); margin-bottom: 6px; display: flex; align-items: center; gap: 6px; }
.ad-help-q { width: 15px; height: 15px; border-radius: 50%; background: #eef2ff; color: #2f6fed; font-size: 11px; display: inline-flex; align-items: center; justify-content: center; cursor: help; }
.ad-url-box { display: flex; align-items: center; gap: 6px; }
.ad-url-box .mock-url-text { flex: 1 1 auto; }
/* 窄屏**不要**把三格齐平塌成三行。
   「Mock 调用」确实需要满宽（URL 长），但「路由匹配」(150px) 与「优先级」(96px)
   是固定宽控件 —— 齐平塌成整行会在右侧各空出约 460px，还白占两行高度：
   实测 800px 视口下这块 194px，内容只需约 85px。
   改成「URL 独占一行 + 两个窄控件并排一行」，行高省回约 110px。 */
@media (max-width: 900px) {
  /* 三列：前两列 max-content 贴着「路由匹配」「优先级」这两个固定宽控件并排，
     第三列 minmax(0,1fr) 只负责吃掉余量。**不能只写两列**——那样
     「Mock 调用」的 grid-column:1/-1 只跨到两列之和，URL 反而比原来更挤。 */
  .ad-meta-grid { grid-template-columns: max-content max-content minmax(0, 1fr); column-gap: 16px; }
  .ad-meta-cell { padding: 0; }
  .ad-meta-cell:first-child { grid-column: 1 / -1; }
  /* 两格并排，竖分隔线会紧贴控件故去掉；上边框与行间距沿用基础规则，
     两格同在第二行，保留反而左右一致 */
  .ad-meta-cell + .ad-meta-cell { border-left: 0; }
}

/* ===== 主体 ===== */
.ad-body {
  flex: 1;
  display: flex;
  min-height: 0;
  position: relative;
}

/* ===== 左侧 Stub 列表（嵌入式收起，收拢走过渡，编辑器跟着挤压） ===== */
.stub-list {
  flex: 0 0 260px;
  max-width: 400px;
  border-right: 1px solid var(--mp-color-border);
  display: flex;
  flex-direction: column;
  background: #fafafa;
  overflow: hidden;
  transition: max-width 220ms ease, opacity 180ms ease, visibility 0s 220ms;
}
.stub-list:not(.stub-list--collapsed) {
  transition: max-width 220ms ease, opacity 180ms ease, visibility 0s 0s;
}
.stub-list--collapsed {
  max-width: 0;
  opacity: 0;
  border-right-width: 0;
  visibility: hidden;
  pointer-events: none;
}
@media (prefers-reduced-motion: reduce) {
  .stub-list {
    transition: none;
  }
}
.sl-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 8px 10px;
  border-bottom: 1px solid var(--mp-color-border-light);
}
.sl-title {
  font-weight: 600;
  font-size: 13px;
  color: var(--mp-color-text-primary);
}
.sl-head-actions {
  display: flex;
  align-items: center;
  gap: 2px;
}
/* 无默认兜底红条（REQ-012） */
.sl-no-default {
  margin-bottom: 8px;
}
/* REQ-005：卡片密度（序号/条件摘要/命中数） */
.sl-items {
  flex: 1;
  overflow-y: auto;
  padding: 4px;
}
.sl-item {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 10px;
  margin-bottom: 4px;
  border-radius: 6px;
  cursor: pointer;
  border: 1px solid transparent;
  transition: background 150ms, border-color 150ms;
}
.sl-item-content {
  flex: 1;
  min-width: 0;
}
.sl-item:hover {
  background: var(--mp-color-bg-soft);
  border-color: var(--mp-color-border);
}
.sl-item.active {
  background: #ecf5ff;
  border-color: #b3d8ff;
}
.sl-item-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 2px;
}
.sl-item-name {
  font-weight: 500;
  font-size: 13px;
  color: var(--mp-color-text-primary);
}
.sl-item-footer {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-top: 4px;
}
.sl-item-id {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 10px;
  font-weight: 600;
  color: var(--mp-chip-template);
  background: #fdf6ec;
  border: 1px solid #faecd8;
  padding: 0 5px;
  border-radius: 3px;
  flex-shrink: 0;
}
.sl-item-status {
  font-size: 12px;
  font-weight: 600;
  color: var(--mp-chip-get);
  padding: 0 4px;
}
.sl-item-meta {
  display: flex;
  align-items: center;
  gap: 6px;
}
.sl-item-body-preview {
  font-size: 11px;
  color: var(--mp-color-text-secondary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  flex: 1;
}
/* 多选模式：勾选状态 */
.sl-item-checkbox {
  flex-shrink: 0;
  height: auto;
}
.sl-item--checked {
  background: #f0f9eb !important;
  border-color: #e1f3d8 !important;
}

/* 拖拽状态 */
.sl-item[draggable='true'] {
  cursor: grab;
}
.sl-item[draggable='true']:active {
  cursor: grabbing;
}
.sl-item--drag-over {
  border-top: 2px solid var(--mp-color-primary) !important;
}

/* Stub 右键菜单（复用目录树 ctx-menu 风格） */
.stub-ctx-menu {
  position: fixed;
  z-index: 3000;
  list-style: none;
  margin: 0;
  padding: 4px 0;
  background: #fff;
  border: 1px solid var(--mp-color-border);
  border-radius: var(--mp-radius-md);
  box-shadow: 0 2px 12px rgba(0, 0, 0, 0.1);
  min-width: 140px;
}
.stub-ctx-menu li {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 14px;
  font-size: 13px;
  cursor: pointer;
  color: var(--mp-color-text-regular);
  transition: background 0.12s;
}
.stub-ctx-menu li:hover {
  background: #f5f7fa;
}
.stub-ctx-menu li.danger {
  color: var(--mp-chip-delete);
}
.stub-ctx-menu li.danger:hover {
  background: #fef0f0;
}

/* ===== 右侧编辑器 ===== */
.ad-editor {
  flex: 1;
  min-width: 0;
  /* 第 70 轮：缺 min-height:0 时 flex 子项不会收缩到内容高度以下，
     整条链（api-detail → ad-body → ad-editor → example-editor → ee-body）
     会被内容撑高，卡片也就没法「撑满一屏」。 */
  min-height: 0;
  display: flex;
  flex-direction: column;
  background: #fff;
}

</style>
