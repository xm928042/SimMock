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
        <span class="ad-api-id" title="接口 ID">#{{ apiId }}</span>
        <div class="ad-name-wrap">
          <el-input
            v-model="form.name"
            class="name-input"
            size="small"
            placeholder="接口名称（必填）"
            maxlength="64"
            show-word-limit
            :disabled="!canEdit"
          />
        </div>
        <div class="ad-save-zone">
          <el-tooltip content="保存接口基本信息 + 当前模板（其他模板不受影响）；无修改时点击会提示" placement="top">
            <span>
              <el-button v-if="canEdit" type="primary" size="small" :disabled="saving" :loading="saving" @click="onSaveAll">保存接口+模板</el-button>
            </span>
          </el-tooltip>
        </div>
      </div>
      <div class="ad-desc-row" v-if="canEdit || form.description">
        <el-input
          v-model="form.description"
          class="ad-desc-input"
          size="small"
          placeholder="选填：用途、负责人"
          maxlength="200"
          :disabled="!canEdit"
        />
      </div>

      <div class="ad-meta-grid">
        <div class="ad-meta-cell">
          <div class="ad-field-label">Mock 调用</div>
          <div class="ad-url-box">
            <code class="mock-url-text" @click="onCopyMockUrl" title="点击复制 Mock URL">
              <span class="mock-url-value" :title="mockUrl">{{ mockUrl }}</span>
              <el-icon class="mock-url-copy-icon"><document-copy /></el-icon>
            </code>
            <el-tooltip content="复制 curl 命令" placement="top">
              <el-button size="small" @click="onCopyCurl">
                <el-icon><promotion /></el-icon>
                <span>cURL</span>
              </el-button>
            </el-tooltip>
          </div>
        </div>
        <div class="ad-meta-cell">
          <div class="ad-field-label">路由匹配
            <help-icon tip="路径匹配方式说明；点击打开手册" anchor="match-conditions" />
          </div>
          <!-- 路径匹配方式：决定请求 URL 如何与本接口注册的 path 比对
               * exact：完全相等才命中（默认，最常用）
               * template：path 里写 /orders/{id} 占位，抽到 path_params 供模板使用
               * regex：path 当正则跑，命名组进 path_params
               -->
          <el-select
            v-model="form.match_type"
            size="small"
            style="width: 150px"
            popper-class="match-type-popper"
            :disabled="!canEdit"
            @change="onMatchTypeChange"
          >
            <el-option label="精确匹配" value="exact">
              <div class="mt-opt">
                <span class="mt-opt-label">精确匹配</span>
              </div>
            </el-option>
            <el-option label="路径参数" value="template">
              <div class="mt-opt">
                <span class="mt-opt-label">路径参数</span>
              </div>
            </el-option>
            <el-option label="包含匹配" value="contains">
              <div class="mt-opt">
                <span class="mt-opt-label">包含匹配</span>
              </div>
            </el-option>
            <el-option label="正则匹配" value="regex">
              <div class="mt-opt">
                <span class="mt-opt-label">正则匹配</span>
              </div>
            </el-option>
          </el-select>
        </div>
        <div class="ad-meta-cell">
          <div class="ad-field-label">优先级
            <el-tooltip placement="top" content="同一 method 下多个接口同时命中同一请求时，数字越大越先命中">
              <span class="ad-help-q">?</span>
            </el-tooltip>
          </div>
          <el-input-number v-model="form.priority" :min="0" :max="1000000" size="small" class="ad-prio-input" controls-position="right" :disabled="!canEdit" />
        </div>
      </div>
    </header>

    <!-- 接口级前后置：基本信息卡之后、响应模板列表之前 -->
    <section class="ad-steps">
      <el-card id="api-pre-steps" shadow="never" class="ad-steps-card" :body-style="{ padding: '12px' }">
        <template #header>
          <div class="ad-steps-title">
            <span>前置步骤 ({{ preStepsCount }}/10)</span>
            <span class="ad-steps-hint">按序执行，空则回落模板级</span>
            <help-icon tip="查看手册：前置步骤与数据银行" anchor="data-bank" />
          </div>
        </template>
        <p class="ad-steps-desc">按顺序执行选中的数据银行操作，捕获的变量在模板里用 ${vars.bank.变量名} 引用。</p>
        <div v-if="(form.pre_steps || []).length" class="ad-steps-budget">
          <span>累计超时预算 {{ preStepsBudget }} / 5000ms</span>
          <el-progress
            :percentage="Math.min(100, Math.round((preStepsBudget / 5000) * 100))"
            :status="preStepsBudget > 5000 ? 'exception' : 'success'"
            :show-text="false"
            class="ad-steps-bar"
          />
          <span v-if="preStepsBudget > 5000" class="ad-steps-over">超预算：串行求和超网关 5s 线</span>
        </div>
        <div class="ad-steps-list">
          <div v-for="(step, i) in form.pre_steps || []" :key="i" class="ad-steps-row">
            <span class="ad-steps-idx">{{ i + 1 }}</span>
            <el-select v-model="step.op_id" size="small" placeholder="选择数据银行操作" style="flex: 1" :disabled="!canEdit">
              <el-option v-for="op in bankOps" :key="op.id" :value="op.id"
                :label="`#${op.id} ${op.name}（${op.op_type === 'db_query' ? '数据库查询' : '接口请求'}）`" />
            </el-select>
            <el-tooltip content="失败继续：该步骤失败时跳过（用兜底变量）而不是整单 500" placement="top">
              <el-checkbox
                :model-value="step.required === false"
                :disabled="!canEdit"
                size="small"
                class="ad-steps-optional"
                @change="(v: boolean) => { step.required = v ? false : undefined }"
              >失败继续</el-checkbox>
            </el-tooltip>
            <el-button v-if="canEdit" size="small" text type="danger" @click="removeApiStep('pre', i)">移除</el-button>
            <el-input
              :model-value="fallbackText(step)"
              type="textarea"
              :rows="2"
              placeholder="变量=值，每行一个"
              size="small"
              class="ad-steps-fallback"
              :disabled="!canEdit"
              @update:model-value="setFallbackText(step, $event)"
            />
          </div>
          <div v-if="canEdit" class="ad-steps-actions">
            <el-button size="small" :disabled="!bankOps.length || (form.pre_steps || []).length >= 10" @click="addApiStep('pre')">
              <el-icon><plus /></el-icon>添加步骤
            </el-button>
          </div>
          <div v-if="!(form.pre_steps || []).length" class="ad-steps-empty">暂无前置步骤</div>
          <div v-if="!bankOps.length" class="ad-steps-empty">暂无数据银行操作，先到「更多 → 数据银行」新建操作后再添加步骤。</div>
        </div>
      </el-card>
      <el-card id="api-post-steps" shadow="never" class="ad-steps-card" :body-style="{ padding: '12px' }">
        <template #header>
          <div class="ad-steps-title">
            <span>后置步骤 ({{ postStepsCount }}/10)</span>
            <span class="ad-steps-hint">响应后执行，只写回项目变量</span>
            <help-icon tip="查看手册：后置步骤与数据银行" anchor="data-bank" />
          </div>
        </template>
        <p class="ad-steps-desc">响应渲染成功后按序执行，执行失败返回后置失败错误，详情见调用日志。</p>
        <div v-if="(form.post_steps || []).length" class="ad-steps-budget">
          <span>累计超时预算（独立预算）{{ postStepsBudget }} / 5000ms</span>
          <el-progress
            :percentage="Math.min(100, Math.round((postStepsBudget / 5000) * 100))"
            :status="postStepsBudget > 5000 ? 'exception' : 'success'"
            :show-text="false"
            class="ad-steps-bar"
          />
          <span v-if="postStepsBudget > 5000" class="ad-steps-over">超预算：串行求和超网关 5s 线</span>
        </div>
        <div class="ad-steps-list">
          <div v-for="(step, i) in form.post_steps || []" :key="i" class="ad-steps-row">
            <span class="ad-steps-idx">{{ i + 1 }}</span>
            <el-select v-model="step.op_id" size="small" placeholder="选择数据银行操作" style="flex: 1" :disabled="!canEdit">
              <el-option v-for="op in bankOps" :key="op.id" :value="op.id"
                :label="`#${op.id} ${op.name}（${op.op_type === 'db_query' ? '数据库查询' : '接口请求'}）`" />
            </el-select>
            <el-tooltip content="失败继续：该步骤失败时跳过（用兜底变量）而不是整单 500" placement="top">
              <el-checkbox
                :model-value="step.required === false"
                :disabled="!canEdit"
                size="small"
                class="ad-steps-optional"
                @change="(v: boolean) => { step.required = v ? false : undefined }"
              >失败继续</el-checkbox>
            </el-tooltip>
            <el-button v-if="canEdit" size="small" text type="danger" @click="removeApiStep('post', i)">移除</el-button>
            <el-input
              :model-value="fallbackText(step)"
              type="textarea"
              :rows="2"
              placeholder="变量=值，每行一个"
              size="small"
              class="ad-steps-fallback"
              :disabled="!canEdit"
              @update:model-value="setFallbackText(step, $event)"
            />
          </div>
          <div v-if="canEdit" class="ad-steps-actions">
            <el-button size="small" :disabled="!bankOps.length || (form.post_steps || []).length >= 10" @click="addApiStep('post')">
              <el-icon><plus /></el-icon>添加步骤
            </el-button>
          </div>
          <div v-if="!(form.post_steps || []).length" class="ad-steps-empty">暂无后置步骤</div>
          <div v-if="!bankOps.length" class="ad-steps-empty">暂无数据银行操作，先到「更多 → 数据银行」新建操作后再添加步骤。</div>
        </div>
      </el-card>
    </section>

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
          <template #title>无默认兜底：条件之外的请求将返回 406</template>
          <template #default>
            <el-button link type="danger" size="small" @click="onCreateFallback">新建兜底响应</el-button>
          </template>
        </el-alert>
        <div class="sl-head">
          <span class="sl-title">响应模板 ({{ examples.length }})</span>
          <div class="sl-head-actions">
            <!-- 悬停单控已移到左侧太极胶囊下半，此处不再放 -->
            <template v-if="canEdit">
            <el-tooltip content="新增响应模板" placement="bottom">
              <el-dropdown trigger="click" @command="onCreateExample">
                <el-button size="small" type="primary" plain>
                  <el-icon><plus /></el-icon>
                </el-button>
                <template #dropdown>
                  <el-dropdown-menu>
                    <el-dropdown-item command="blank">空 JSON</el-dropdown-item>
                    <el-dropdown-item command="page">列表分页</el-dropdown-item>
                    <el-dropdown-item command="error">错误体</el-dropdown-item>
                  </el-dropdown-menu>
                </template>
              </el-dropdown>
            </el-tooltip>
            <!-- 多选/全选/批量删除收进更多，避免标题栏拥挤 -->
            <el-tooltip content="更多操作" placement="bottom">
              <el-dropdown trigger="click" @command="onStubMoreCommand">
                <el-button size="small">
                  <el-icon><more-filled /></el-icon>
                </el-button>
                <template #dropdown>
                  <el-dropdown-menu>
                    <el-dropdown-item command="toggle-multi">
                      <el-icon><operation /></el-icon>{{ multiSelectMode ? '退出多选' : '多选' }}
                    </el-dropdown-item>
                    <el-dropdown-item v-if="multiSelectMode" command="toggle-all">
                      <el-icon><finished /></el-icon>{{ allStubChecked ? '取消全选' : '全选' }}
                    </el-dropdown-item>
                    <el-dropdown-item
                      v-if="multiSelectMode && checkedStubIds.length > 0"
                      command="batch-delete"
                      class="is-danger"
                    >
                      <el-icon><delete /></el-icon>删除选中 ({{ checkedStubIds.length }})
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
                <el-tag v-if="ex.is_default" size="small" type="success" effect="plain">默认</el-tag>
                <span class="sl-item-body-preview">{{ ex.response_body?.slice(0, 40) || '' }}</span>
              </div>
              <div class="sl-item-footer">
                <span class="sl-item-id" title="响应模板 ID">#{{ idx + 1 }} · 模板 #{{ ex.id }}</span>
                <span class="sl-item-conds" :title="condSummary(ex)">{{
                  condSummary(ex)
                }}</span>
                <span
                  v-if="(exampleHits[ex.id] || 0) > 0"
                  class="sl-item-hits"
                  :title="`近 7 天命中 ${exampleHits[ex.id]} 次`"
                >{{ exampleHits[ex.id] }} 次</span>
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
          <el-icon><plus /></el-icon>新建模板
        </li>
        <li v-if="stubCtxMenu.stub && !stubCtxMenu.stub.is_default" @click="menuSetDefaultStub">
          <el-icon><star /></el-icon>设为默认
        </li>
        <li @click="menuCloneStub">
          <el-icon><copy-document /></el-icon>克隆
        </li>
        <li class="danger" @click="menuDeleteStub">
          <el-icon><delete /></el-icon>删除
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
          <el-icon><plus /></el-icon>新建模板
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
          :readonly="!canEdit"
          :api-pre-steps-count="preStepsCount"
          :api-post-steps-count="postStepsCount"
          @saved="onExampleSaved"
          @goto-steps="onGotoSteps"
        />
        <el-empty v-else description="请选择左侧响应模板进行编辑" />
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
  listExamples,
  reorderExamples,
  updateExample,
  type ApiExample,
} from '@/api/examples'
import ExampleEditor from '@/components/workbench/ExampleEditor.vue'
import { listOperations, type BankOperation } from '@/api/bank'
import { buildMockUrl, buildMockBaseUrl } from '@/utils/mockUrl'
import { copyToClipboard } from '@/utils/clipboard'
import { useCtxMenu } from '@/utils/ctxMenu'

const METHODS: HttpMethod[] = [
  'GET',
  'POST',
  'PUT',
  'DELETE',
  'PATCH',
  'HEAD',
  'OPTIONS',
]


const route = useRoute()
const router = useRouter()
const apiId = computed(() => Number(route.params.apiId))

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

// 接口级前后置：操作下拉数据源复用 ExampleEditor 的拉取逻辑
const bankOps = ref<BankOperation[]>([])
async function loadBankOps() {
  if (!form.project_id) return
  try {
    const { data } = await listOperations(form.project_id)
    bankOps.value = data
  } catch { /* 拦截器已提示 */ }
}

/** 单区超时预算（Σtimeout vs 5000ms 网关线，算法照抄 ExampleEditor） */
function stepsBudget(steps: ApiStep[] | null | undefined): number {
  const byId = new Map((bankOps.value || []).map((o) => [o.id, o.timeout_ms || 0]))
  return (steps || []).reduce((s, st) => s + (byId.get(st?.op_id) || 0), 0)
}
/** 前置累计预算；后置独立预算，各走 5000ms 线 */
const preStepsBudget = computed(() => stepsBudget(form.pre_steps))
const postStepsBudget = computed(() => stepsBudget(form.post_steps))
const preStepsCount = computed(() => (form.pre_steps || []).length)
const postStepsCount = computed(() => (form.post_steps || []).length)

/** 后端步骤归一化：只保留 op_id/required/fallback，其余丢弃 */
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
    out.push(step)
  }
  return out
}

const MAX_API_STEPS = 10
function addApiStep(kind: 'pre' | 'post') {
  if (!canEdit.value || bankOps.value.length === 0) return
  if (kind === 'pre') {
    if (!Array.isArray(form.pre_steps)) form.pre_steps = []
    if (form.pre_steps.length >= MAX_API_STEPS) return
    const id = bankOps.value[0]?.id
    if (!Number.isInteger(id) || (id as number) <= 0) return
    form.pre_steps.push({ op_id: id as number })
  } else {
    if (!Array.isArray(form.post_steps)) form.post_steps = []
    if (form.post_steps.length >= MAX_API_STEPS) return
    const id = bankOps.value[0]?.id
    if (!Number.isInteger(id) || (id as number) <= 0) return
    form.post_steps.push({ op_id: id as number })
  }
}
function removeApiStep(kind: 'pre' | 'post', i: number) {
  const list = kind === 'pre' ? form.pre_steps : form.post_steps
  list?.splice(i, 1)
}

/** fallback 双向：Record 转“变量=值”行文本展示，输入解析回 Record */
function fallbackText(step: ApiStep): string {
  const fb = step.fallback
  if (!fb || typeof fb !== 'object') return ''
  return Object.entries(fb).map(([k, v]) => `${k}=${v ?? ''}`).join('\n')
}
function setFallbackText(step: ApiStep, text: string) {
  const out: Record<string, string> = {}
  for (const line of String(text || '').split('\n')) {
    const t = line.trim()
    if (!t) continue
    const eq = t.indexOf('=')
    if (eq <= 0) continue
    const k = t.slice(0, eq).trim()
    if (k) out[k] = t.slice(eq + 1).trim()
  }
  step.fallback = Object.keys(out).length ? out : undefined
}

/** ExampleEditor 只读条“去接口编辑”落点：滚到对应分区 */
function onGotoSteps(phase: 'pre' | 'post') {
  nextTick(() => {
    document.getElementById(phase === 'post' ? 'api-post-steps' : 'api-pre-steps')?.scrollIntoView()
  })
}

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
  if (!total) return ex.is_default ? '兜底' : '无条件'
  const mode = (ex as any).match_mode === 'any' ? '任一' : '全满足'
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
    name: '默认响应',
    status_code: 200,
    is_default: true,
    response_body: '{\n  "ok": true\n}',
    response_headers: { 'Content-Type': 'application/json' },
  })
  examples.value.push(data)
  currentExampleId.value = data.id
  ElMessage.success('已新建默认兜底响应')
}
const currentExampleId = ref<number | null>(null)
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
      `确认删除选中的 ${checkedStubIds.value.length} 个响应模板？` +
        (killsDefault ? '注意：这将删光默认兜底，条件之外的请求会返回 406。' : ''),
      '批量删除',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
    await batchDeleteExamples(apiId.value, checkedStubIds.value)
    ElMessage.success(`已删除 ${checkedStubIds.value.length} 个响应模板`)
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
        ? 'Mock URL 已复制（{param} 已替换为 1，可在试一试中修改）'
        : 'Mock URL 已复制到剪贴板',
    )
  } catch {
    ElMessage.error('复制失败，请手动复制')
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
      qrys.length ? 'curl 命令已复制（含当前模板的查询参数）' : 'curl 命令已复制',
    )
  } catch {
    ElMessage.error('复制失败，请手动复制')
  }
}

watch(apiId, load, { immediate: true })

async function load() {
  if (!apiId.value) return
  loading.value = true
  try {
    const [{ data: api }, { data: ex }] = await Promise.all([
      getApi(apiId.value),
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
    loadBankOps()
    // 加载完成即为干净基线，否则保存会被误判为"有修改"
    //（初始快照是空表单默认值，还多了 project_id 键）
    savedBasicSnapshot = JSON.stringify(form)
    prevMatchType.value = api.match_type || 'exact'
    examples.value = ex
    loadExampleHits()
    // 调用日志可带 ?exampleId= 跳到命中模板：存在则选中，不存在（已删/跨接口）则警告并回落默认
    const requested = requestedExampleId()
    if (requested !== null) {
      if (ex.some((e) => e.id === requested)) {
        currentExampleId.value = requested
      } else {
        const def = ex.find((e) => e.is_default) || ex[0]
        currentExampleId.value = def?.id ?? null
        ElMessage.warning(`模板 #${requested} 不存在或已删除，已定位默认模板`)
      }
    } else {
      // 优先选默认 example
      const def = ex.find((e) => e.is_default) || ex[0]
      currentExampleId.value = def?.id ?? null
    }
  } finally {
    loading.value = false
  }
}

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
    if (!apiId.value || examples.value.length === 0) return
    const s = Array.isArray(v) ? v[0] : v
    if (s === null || s === undefined || s === '') return
    const n = Number(s)
    if (!Number.isInteger(n) || n <= 0) return
    if (n === currentExampleId.value) return
    if (!examples.value.some((e) => e.id === n)) {
      ElMessage.warning(`模板 #${n} 不存在或已删除`)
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
      '当前接口或响应模板有未保存的修改（包含基本信息、名称、状态码、响应模板、匹配条件等），离开后将丢失。是否继续？',
      '未保存的修改',
      {
        type: 'warning',
        confirmButtonText: '放弃修改并离开',
        cancelButtonText: '继续编辑',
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
      const { data: shadowed } = await shadowPreview(
        form.project_id || 0, form.method || 'GET', apiId.value,
        form.path || '', v,
      )
      if (shadowed.length > 0) {
        const list = shadowed.slice(0, 8)
          .map((a) => `${a.method} ${a.path}${a.name ? `（${a.name}）` : ''}`)
          .join('\n')
        const more = shadowed.length > 8 ? `\n……等共 ${shadowed.length} 个` : ''
        await ElMessageBox.confirm(
          `宽泛匹配会吞掉同方法接口的流量，请确认不受影响：\n${list}${more}`,
          '覆盖预警',
          { type: 'warning', confirmButtonText: '确认切换', cancelButtonText: '取消' },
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
      `切换匹配方式后 ${affected.length} 个模板的 Path 条件将失效，是否一并清除？`,
      '清理死条件',
      { type: 'warning', confirmButtonText: '清除并继续', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  for (const ex of affected) {
    const { data: updated } = await updateExample(ex.id, { match_path_params: null })
    const idx = examples.value.findIndex((e) => e.id === ex.id)
    if (idx >= 0) examples.value[idx] = updated
  }
  ElMessage.success(`已清除 ${affected.length} 个模板的 Path 条件`)
}

async function onSaveAll() {
  if (!canEdit.value) return
  // REQ-001：名称必填，空名称禁存（否则目录树与日志无法辨识）
  if (!(form.name || '').trim()) {
    ElMessage.warning('请填写接口名称')
    return
  }
  // 按需对比一次，决定本次保存什么；都没改就直接提示返回，避免空 PUT
  const needBasic = hasBasicChanges()
  const needStub = hasStubChanges()
  if (!needBasic && !needStub) {
    ElMessage.info('没有需要保存的修改')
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
      if (savedBasic) ElMessage.success('接口基本信息已保存')
      return
    }
    // 仅保存了基本信息时才弹提示
    if (savedBasic) {
      ElMessage.success('接口基本信息已保存')
    }
  } catch (e: any) {
    // updateApi / updateExample 失败时 axios 拦截器已弹错误 toast，这里静默
  } finally {
    saving.value = false
  }
}

/** REQ-006：新建三选一（空 JSON / 列表分页 / 错误体） */
const STUB_TEMPLATES: Record<string, { status_code: number; body: string }> = {
  blank: { status_code: 200, body: '{\n  "ok": true\n}' },
  page: {
    status_code: 200,
    body: '{\n  "code": 0,\n  "message": "ok",\n  "data": {\n    "list": [],\n    "total": 0,\n    "page": 1,\n    "page_size": 20\n  }\n}',
  },
  error: {
    status_code: 400,
    body: '{\n  "code": 40001,\n  "message": "参数错误"\n}',
  },
}
async function onCreateExample(kind: string = 'blank') {
  if (!canEdit.value) return
  const tpl = STUB_TEMPLATES[kind] || STUB_TEMPLATES.blank
  const { data } = await createExample(apiId.value, {
    name: `响应 ${examples.value.length + 1}`,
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
    ElMessage.success(`已将「${ex.name}」设为默认响应`)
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
          `「${data.name}」已复制源模板的全部匹配条件，改名不代表生效，建议先验证命中。`,
          '克隆成功',
          { type: 'info', confirmButtonText: '去试一试验证', cancelButtonText: '知道了' },
        )
        editorRef.value?.openTry?.()
      } catch { /* 用户选知道了 */ }
    } else {
      ElMessage.success(`已克隆为「${data.name}」`)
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
    title: '已删除',
    message: '删错了？到审计日志中还原；模板内容改错可用历史版本回滚。',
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
      `确认删除「${ex.name}」？` +
        (isLastDefault ? '这是唯一的默认兜底，删除后条件之外的请求将返回 406。' : ''),
      '确认删除',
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
    ElMessage.success('已调整排序')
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
  color: #909399;
  white-space: nowrap;   /* 防止「优」「先」「级」被压成竖排 */
  margin-right: 2px;
}
.ad-prio-input { width: 96px; flex: 0 0 auto; }
.ad-prio-hint {
  font-size: 11px;
  color: #909399;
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
  color: #409eff;
  background: #ecf5ff;
  border: 1px solid #d9ecff;
  padding: 1px 6px;
  border-radius: 3px;
  flex-shrink: 0;
  white-space: nowrap;
}
.method-select { width: 88px; }
.path-input { width: 300px; }
.name-input { width: 220px; }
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
.ad-title-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.path-input--mono :deep(.el-input__inner) {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-weight: 700;
}
.ad-name-wrap { flex: 1 1 220px; min-width: 200px; display: flex; }
.ad-name-wrap .el-input { flex: 1; }
.ad-save-zone { margin-left: auto; display: flex; align-items: center; gap: 8px; }
.ad-desc-row { margin-top: 8px; }
.ad-desc-input :deep(.el-input__wrapper) { box-shadow: none; background: transparent; }
.ad-desc-input :deep(.el-input__wrapper):hover { box-shadow: 0 0 0 1px var(--mp-color-border) inset; background: var(--mp-color-bg-soft, #f7f8fa); }
.ad-desc-input :deep(.el-input__wrapper.is-focus) { box-shadow: 0 0 0 1px var(--el-color-primary) inset; background: #fff; }
.ad-meta-grid { display: grid; grid-template-columns: 1.5fr 1fr 1fr; gap: 0; margin-top: 10px; border-top: 1px dashed var(--mp-color-border-light, #ebeef5); padding-top: 10px; }
.ad-meta-cell { padding: 0 16px; min-width: 0; }
.ad-meta-cell:first-child { padding-left: 0; }
.ad-meta-cell + .ad-meta-cell { border-left: 1px solid var(--mp-color-border-light, #eef0f3); }
.ad-field-label { font-size: 12px; color: #909399; margin-bottom: 6px; display: flex; align-items: center; gap: 6px; }
.ad-help-q { width: 15px; height: 15px; border-radius: 50%; background: #eef2ff; color: #2f6fed; font-size: 11px; display: inline-flex; align-items: center; justify-content: center; cursor: help; }
.ad-url-box { display: flex; align-items: center; gap: 6px; }
.ad-url-box .mock-url-text { flex: 1 1 auto; }
@media (max-width: 900px) {
  .ad-meta-grid { grid-template-columns: 1fr; }
  .ad-meta-cell { padding-left: 0; }
  .ad-meta-cell + .ad-meta-cell { border-left: 0; border-top: 1px solid var(--mp-color-border-light, #eef0f3); padding-top: 10px; margin-top: 10px; }
}

/* ===== 接口级前后置（基本信息卡之后、响应模板之前）===== */
.ad-steps {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
  padding: 10px 16px;
  border-bottom: 1px solid var(--mp-color-border);
  background: var(--mp-color-bg-card);
}
.ad-steps-title {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  font-weight: 600;
  color: #303133;
}
.ad-steps-hint {
  font-weight: normal;
  font-size: 12px;
  color: #909399;
}
.ad-steps-desc {
  font-size: 12px;
  color: #909399;
  line-height: 1.6;
  margin: 0 0 8px;
}
.ad-steps-budget {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  color: #909399;
  margin: 6px 0 2px;
}
.ad-steps-bar { flex: 1; max-width: 220px; }
.ad-steps-over { color: #f56c6c; }
.ad-steps-list {
  margin-top: 6px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.ad-steps-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.ad-steps-idx {
  width: 20px;
  height: 20px;
  border-radius: 50%;
  background: var(--mp-color-primary-soft, #ecf5ff);
  color: var(--mp-color-primary, #409eff);
  font-size: 12px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex: 0 0 auto;
}
.ad-steps-fallback { flex: 1 1 100%; }
.ad-steps-fallback :deep(textarea) {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12px;
}
.ad-steps-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.ad-steps-empty {
  font-size: 12px;
  line-height: 1.6;
  color: var(--el-text-color-secondary);
}
@media (max-width: 900px) {
  .ad-steps { grid-template-columns: 1fr; }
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
.sl-item-conds {
  font-size: 11px;
  color: #909399;
}
.sl-item-hits {
  font-size: 11px;
  color: #67c23a;
  font-weight: 600;
}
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
  background: #f0f2f5;
  border-color: #e4e7ed;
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
  color: #e6a23c;
  background: #fdf6ec;
  border: 1px solid #faecd8;
  padding: 0 5px;
  border-radius: 3px;
  flex-shrink: 0;
}
.sl-item-status {
  font-size: 12px;
  font-weight: 600;
  color: #67c23a;
  padding: 0 4px;
}
.sl-item-meta {
  display: flex;
  align-items: center;
  gap: 6px;
}
.sl-item-body-preview {
  font-size: 11px;
  color: #909399;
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
  border-top: 2px solid #409eff !important;
}

/* Stub 右键菜单（复用目录树 ctx-menu 风格） */
.stub-ctx-menu {
  position: fixed;
  z-index: 3000;
  list-style: none;
  margin: 0;
  padding: 4px 0;
  background: #fff;
  border: 1px solid #e4e7ed;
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
  color: #606266;
  transition: background 0.12s;
}
.stub-ctx-menu li:hover {
  background: #f5f7fa;
}
.stub-ctx-menu li.danger {
  color: #f56c6c;
}
.stub-ctx-menu li.danger:hover {
  background: #fef0f0;
}

/* ===== 右侧编辑器 ===== */
.ad-editor {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  background: #fff;
}

</style>
