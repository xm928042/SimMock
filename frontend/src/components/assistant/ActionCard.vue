<!--
  助手确认卡（Task 7）：授权卡 / diff 卡 / 删除影响卡三种形态。

  设计口径（spec §7.4 / D10 / D15）：
  - 授权卡：写清「以你的身份做什么」（grantBody），同意后走 store 签发。
  - diff 卡：before/after 并排展示，确认执行 = 带票据 apply。
  - 删除卡：具体清单 + 影响范围计数 + 不可恢复提示（D10 三要素齐全），
    确认按钮按 destructive 语义着色。
  - 已执行态给一次性撤销按钮；撤销失败（人改过目标）明确说明。
  - 所有文案走 i18n（组件零中文硬编码，守卫 scripts/ai-assistant-actions.test.mts）。

  组件只负责展示与派发事件；执行/撤销/签发都在 store（动作方法负责
  装载摘要、签票据、处理失败文案），保持组件可被别的容器复用。
-->
<template>
  <div class="ai-card" :class="`ai-card--${card.kind}`" role="group">
    <!-- 卡片出现后必须先向服务端核对执行清单；核对完成前确认按钮禁用，
         核对失败则只能取消。绝不在点击时补算基线（第五轮审计 P0）。 -->
    <p v-if="showPreviewState && card.hydrating" class="ai-card-meta">
      {{ t('aiAssistant.actionPreviewing') }}
    </p>
    <p v-else-if="showPreviewState && card.preview_failed" class="ai-card-warning">
      {{ t('aiAssistant.actionPreviewFailed') }}
    </p>

    <!-- 授权卡 -->
    <template v-if="card.kind === 'grant'">
      <p class="ai-card-title">
        <el-icon><Key /></el-icon>{{ t('aiAssistant.actionGrantTitle') }}
      </p>
      <p class="ai-card-body">{{ t('aiAssistant.actionGrantBody') }}</p>
      <p v-if="grantScopeText" class="ai-card-meta">{{ grantScopeText }}</p>
      <div class="ai-card-acts">
        <button type="button" class="ai-btn ai-btn--primary" @click="emit('grant')">
          {{ t('aiAssistant.actionGrantAllow') }}
        </button>
        <button type="button" class="ai-btn" @click="emit('cancel')">
          {{ t('aiAssistant.actionCancel') }}
        </button>
      </div>
    </template>

    <!-- diff 卡（C4/C5 模板变更 / C8 SQL 操作） -->
    <template v-else-if="card.kind === 'diff'">
      <p class="ai-card-title">
        <el-icon><Document /></el-icon>{{ isSqlCard ? t('aiAssistant.actionSqlDiffTitle') : t('aiAssistant.actionDiffTitle') }}
      </p>
      <p v-if="isSqlCard" class="ai-card-body">
        {{ t('aiAssistant.actionSqlSaveHint') }}
      </p>
      <!-- 目标披露（审计 I-5）：用户必须能核对「确认的清单」=「要执行的清单」，
           只给 id 等于没披露。名称全部来自服务端解析结果。
           C4/C8 共用——模板卡同样要让用户知道改的是哪个项目的哪个示例。 -->
      <p v-if="card.project_name" class="ai-card-meta">
        <span class="ai-diff-label">{{ t('aiAssistant.actionSqlTargetProject') }}</span>
        <span>{{ card.project_name }}</span>
      </p>
      <p v-if="card.api_path" class="ai-card-meta">
        <span class="ai-diff-label">{{ t('aiAssistant.actionSqlTargetApi') }}</span>
        <span>{{ card.api_path }}</span>
      </p>
      <p v-if="card.example_name" class="ai-card-meta">
        <span class="ai-diff-label">{{ t('aiAssistant.actionSqlTargetExample') }}</span>
        <span>{{ card.example_name }}</span>
      </p>
      <p v-if="card.datasource_name" class="ai-card-meta">
        <span class="ai-diff-label">{{ t('aiAssistant.actionSqlTargetDatasource') }}</span>
        <span>{{ card.datasource_name }}</span>
      </p>
      <p v-if="card.name" class="ai-card-meta">
        <span class="ai-diff-label">{{ t('aiAssistant.actionSqlName') }}</span>
        <span>{{ card.name }}</span>
      </p>
      <!-- C5 确认清单：顺序即执行顺序，名字来自服务端真值。
           before/after 里只有裸 op_id，光看数字用户没法核对改了什么（审计 I-4）。 -->
      <div v-if="card.steps_detail && card.steps_detail.length" class="ai-card-meta ai-steps">
        <span class="ai-diff-label">{{ t('aiAssistant.actionPreStepsList') }}</span>
        <ol class="ai-steps-list">
          <li v-for="(s, i) in card.steps_detail" :key="s.op_id">
            <span class="ai-steps-name">{{ i + 1 }}. {{ s.name || `#${s.op_id}` }}</span>
            <span v-if="!s.required" class="ai-steps-optional">
              {{ t('aiAssistant.actionPreStepsOptional') }}
            </span>
          </li>
        </ol>
      </div>
      <!-- 试运行两态与「必需前置步骤」是 C8 专属：C4 不跑 SQL、也不挂前置步骤 -->
      <template v-if="isSqlCard">
        <p v-if="card.run_ok === true" class="ai-card-meta ai-card-meta--ok">
          {{ t('aiAssistant.actionSqlRunOk') }}
        </p>
        <p v-else-if="card.run_ok === false" class="ai-card-warning">
          {{ t('aiAssistant.actionSqlRunFailed') }}
        </p>
        <!-- 副作用披露（审计 I-5）：新建的操作会被追加为**必需**前置步骤，
             失败会连带该接口的公开 mock 一起失败。 -->
        <p class="ai-card-warning">{{ t('aiAssistant.actionSqlRequiredStep') }}</p>
      </template>
      <div class="ai-diff">
        <div class="ai-diff-pane">
          <span class="ai-diff-label">{{ t('aiAssistant.actionBefore') }}</span>
          <pre class="ai-diff-code">{{ card.before }}</pre>
        </div>
        <div class="ai-diff-pane">
          <span class="ai-diff-label ai-diff-label--after">{{ t('aiAssistant.actionAfter') }}</span>
          <pre class="ai-diff-code">{{ card.after }}</pre>
        </div>
      </div>
      <!-- 生成说明：C4 是模板说明、C5 是排序理由、C8 是 SQL 说明——三种都该给 -->
      <p v-if="card.explain" class="ai-card-meta">
        <span class="ai-diff-label">{{ t('aiAssistant.actionExplain') }}</span>
        <span>{{ card.explain }}</span>
      </p>
      <div class="ai-card-acts">
        <button type="button" class="ai-btn ai-btn--primary" :disabled="!card.payload_digest" @click="emit('confirm')">
          {{ t('aiAssistant.actionConfirm') }}
        </button>
        <button type="button" class="ai-btn" @click="emit('cancel')">
          {{ t('aiAssistant.actionCancel') }}
        </button>
      </div>
    </template>

    <!-- 删除影响卡（C7） -->
    <template v-else-if="card.kind === 'delete'">
      <p class="ai-card-title ai-card-title--danger">
        <el-icon><WarningFilled /></el-icon>{{ t('aiAssistant.actionDeleteTitle') }}
      </p>
      <ul class="ai-del-list">
        <li v-for="tg in card.targets" :key="tg.id">
          <span class="ai-del-name">{{ tg.name }}</span>
          <span class="ai-del-meta">
            {{ impactLine(tg) }}
          </span>
        </li>
      </ul>
      <p class="ai-card-impact">
        {{ t('aiAssistant.actionImpact') }}：
        <span class="ai-impact-recover">{{ recoverText }}</span>
      </p>
      <p class="ai-card-warning">{{ t('aiAssistant.actionIrrecoverable') }}</p>
      <div class="ai-card-acts">
        <button type="button" class="ai-btn ai-btn--danger" :disabled="!card.payload_digest" @click="emit('confirm')">
          {{ t('aiAssistant.actionConfirm') }}
        </button>
        <button type="button" class="ai-btn" @click="emit('cancel')">
          {{ t('aiAssistant.actionCancel') }}
        </button>
      </div>
    </template>

    <!-- C6 创建项目确认卡 -->
    <template v-else-if="card.kind === 'project'">
      <p class="ai-card-title">
        <el-icon><Document /></el-icon>{{ t('aiAssistant.actionProjectTitle') }}
      </p>
      <ul class="ai-del-list">
        <li>
          <span class="ai-del-name">{{ t('aiAssistant.actionProjectCode') }}</span>
          <input v-model="projectCode" class="ai-project-input" :placeholder="t('aiAssistant.actionProjectCodePlaceholder')" />
        </li>
        <li>
          <span class="ai-del-name">{{ t('aiAssistant.actionProjectName') }}</span>
          <input v-model="projectName" class="ai-project-input" :placeholder="t('aiAssistant.actionProjectNamePlaceholder')" />
        </li>
      </ul>
      <div class="ai-card-acts">
        <button type="button" class="ai-btn ai-btn--primary" :disabled="!projectCode.trim() || !projectName.trim()" @click="emit('complete-project', { code: projectCode, name: projectName })">
          {{ t('aiAssistant.actionProjectComplete') }}
        </button>
        <button type="button" class="ai-btn ai-btn--primary" :disabled="!card.payload_digest" @click="emit('confirm')">
          {{ t('aiAssistant.actionConfirm') }}
        </button>
        <button type="button" class="ai-btn" @click="emit('cancel')">
          {{ t('aiAssistant.actionCancel') }}
        </button>
      </div>
    </template>

    <!-- 已执行：一次性撤销（删除没有撤销实现，M15：C7 依赖回收站，
         卡片不摆一个点了必失败的按钮） -->
    <template v-else-if="card.kind === 'applied'">
      <p class="ai-card-ok">
        <el-icon><CircleCheck /></el-icon>{{ t('aiAssistant.actionApplied') }}
      </p>
      <button v-if="undoable" type="button" class="ai-btn" @click="emit('undo')">
        {{ t('aiAssistant.actionUndo') }}
      </button>
    </template>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { CircleCheck, Document, Key, WarningFilled } from '@element-plus/icons-vue'

import type { ActionCardState } from '@/api/aiAssistant'
import { routeDiffCard } from '@/utils/assistantActionRoute'
import { impactParts } from './impactParts'

/**
 * 确认卡的三种形态 + 已执行态。字段与后端 preview 响应同形：
 * - grant：签发授权所需五元组（前端展示用不到 capability/action 的完整语义，
 *   但 emit('grant') 时上层要从 card 上取）。
 * - diff：before/after 原文（模板 JSON 或 SQL，等宽展示）。
 * - delete：目标清单 + 计数 + 可恢复性。
 * - applied：apply 成功后的收尾卡（带撤销）。
 *
 * 类型直接用 api 层的 ActionCardState（审计 M-8：两处手写接口会漂移，
 * 组件真正需要的只是它的一个子集）。
 */
const props = defineProps<{ card: ActionCardState }>()
const emit = defineEmits<{
  (e: 'confirm'): void
  (e: 'cancel'): void
  (e: 'grant'): void
  (e: 'undo'): void
  (e: 'complete-project', values: { code: string; name: string }): void
}>()

const { t } = useI18n()
const projectCode = ref(props.card.code ?? '')
const projectName = ref(props.card.name ?? '')

/** 删除动作没有撤销实现（M15），不显示必失败的「撤销」。 */
const undoable = computed(() => props.card.capability !== 'delete')

/** 需要「先核对执行清单」的三种待确认卡（授权卡没有清单）。 */
const showPreviewState = computed(() =>
  props.card.kind === 'diff' || props.card.kind === 'delete'
  || props.card.kind === 'project',
)

/**
 * C8 的 diff 卡（SQL 操作）。判定走与 dock 完全相同的纯函数——
 * 两边各写一份条件时，一旦漂移就会出现「卡片按 SQL 渲染、执行走模板通道」
 * 这种最危险的错配（审计 I-3）。
 */
const isSqlCard = computed(() => routeDiffCard(props.card) === 'sql')

/** 授权卡披露能力与动作（审计 M-6）：只写「以你的身份执行」等于没说。 */
const GRANT_CAPABILITY_KEYS: Record<string, string> = {
  sql: 'aiAssistant.capabilitySql',
  project: 'aiAssistant.capabilityProject',
  delete: 'aiAssistant.capabilityDelete',
  response_template: 'aiAssistant.capabilityResponseTemplate',
  pre_steps: 'aiAssistant.capabilityPreSteps',
}
const GRANT_ACTION_KEYS: Record<string, string> = {
  create: 'aiAssistant.capabilityActionCreate',
  update: 'aiAssistant.capabilityActionUpdate',
  delete: 'aiAssistant.capabilityActionDelete',
}
const grantScopeText = computed(() => {
  const capKey = GRANT_CAPABILITY_KEYS[props.card.capability ?? '']
  const actKey = GRANT_ACTION_KEYS[props.card.action ?? '']
  if (!capKey || !actKey) return ''
  return t('aiAssistant.actionGrantScope', {
    capability: t(capKey), action: t(actKey),
  })
})

/** 删除卡单行影响摘要：后端给多少类计数就展示多少类（含级联删除面）。
 *  逻辑在 impactParts.ts 里，守卫可直接调用；这里只负责拼成一行。 */
function impactLine(tg: NonNullable<ActionCardState['targets']>[number]): string {
  return impactParts(tg, t).join(' · ')
}

const recoverText = computed(() =>
  props.card.recoverable
    ? t('aiAssistant.actionRecoverable')
    : t('aiAssistant.actionRecoverableFalse'),
)
</script>

<style scoped>
.ai-card {
  margin-top: 8px;
  padding: 10px 12px;
  border: 1px solid var(--mp-color-border);
  border-radius: var(--mp-radius-md);
  background: var(--mp-color-bg-page);
  font-size: 12px;
}
.ai-card--delete {
  border-color: var(--mp-color-danger);
}
.ai-card-title {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 0 0 6px;
  font-weight: 600;
  color: var(--mp-color-text-primary);
}
.ai-card-title--danger {
  color: var(--mp-color-danger);
}
.ai-card-body {
  margin: 0 0 8px;
  color: var(--mp-color-text-regular);
  line-height: 1.6;
}
/* C8：执行清单里的名称/说明/试运行结果（只读，不是可编辑表单）。 */
.ai-card-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin: 0 0 6px;
  color: var(--mp-color-text-regular);
  line-height: 1.6;
  overflow-wrap: anywhere;
}
.ai-card-meta--ok {
  color: var(--mp-color-success);
}
.ai-card-acts {
  display: flex;
  gap: 8px;
  margin-top: 8px;
}
/* C5 前置步骤清单：顺序有意义（执行顺序），用有序列表表达 */
.ai-steps {
  flex-direction: column;
  gap: 2px;
}
.ai-steps-list {
  margin: 0;
  padding-left: 0;
  list-style: none;
  line-height: 1.7;
}
.ai-steps-name {
  color: var(--mp-color-text-primary);
}
.ai-steps-optional {
  margin-left: 6px;
  font-size: 11px;
  color: var(--mp-color-text-secondary);
}
.ai-btn {
  padding: 4px 12px;
  border: 1px solid var(--mp-color-border);
  border-radius: var(--mp-radius-sm);
  background: var(--mp-color-bg-card);
  color: var(--mp-color-text-regular);
  font-size: 12px;
  cursor: pointer;
}
.ai-btn:hover {
  border-color: var(--mp-color-primary);
  color: var(--mp-color-primary);
}
.ai-btn:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
.ai-btn:disabled:hover {
  border-color: var(--mp-color-border);
  color: var(--mp-color-text-regular);
}
.ai-btn--primary:disabled:hover {
  border-color: var(--mp-color-primary);
  color: #fff;
}
.ai-btn--primary {
  border-color: var(--mp-color-primary);
  background: var(--mp-color-primary);
  color: #fff;
}
.ai-btn--primary:hover {
  background: var(--mp-color-primary-hover);
  color: #fff;
}
.ai-btn--danger {
  border-color: var(--mp-color-danger);
  background: var(--mp-color-danger);
  color: #fff;
}
.ai-btn--danger:hover {
  filter: brightness(0.95);
  color: #fff;
}
.ai-diff {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 8px;
}
.ai-diff-pane {
  min-width: 0;
}
.ai-diff-label {
  display: block;
  margin-bottom: 4px;
  font-size: 11px;
  color: var(--mp-color-text-secondary);
}
.ai-diff-label--after {
  color: var(--mp-color-primary);
}
.ai-diff-code {
  margin: 0;
  padding: 6px;
  max-height: 140px;
  overflow: auto;
  border: 1px solid var(--mp-color-border-light);
  border-radius: var(--mp-radius-sm);
  background: var(--mp-color-bg-card);
  font-family: var(--mp-font-mono, monospace);
  font-size: 11px;
  line-height: 1.5;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.ai-del-list {
  margin: 0 0 8px;
  padding-left: 18px;
  color: var(--mp-color-text-regular);
  line-height: 1.7;
}
.ai-del-name {
  font-weight: 500;
}
.ai-del-meta {
  margin-left: 6px;
  color: var(--mp-color-text-secondary);
  font-size: 11px;
}
.ai-card-impact {
  margin: 0 0 4px;
  color: var(--mp-color-text-regular);
}
.ai-impact-recover {
  color: var(--mp-color-danger);
}
.ai-project-input {
  width: 100%;
  min-width: 0;
  padding: 4px 7px;
  border: 1px solid var(--mp-color-border);
  border-radius: var(--mp-radius-sm);
  background: var(--mp-color-bg-card);
  color: var(--mp-color-text-primary);
  font-size: 12px;
}
.ai-card-warning {
  margin: 0 0 4px;
  color: var(--mp-color-danger);
  font-weight: 500;
}
.ai-card-ok {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 0 0 8px;
  color: var(--mp-color-success, var(--mp-color-primary));
}

@media (max-width: 560px) {
  .ai-diff {
    grid-template-columns: 1fr;
  }
}
</style>
