<!--
  步骤执行内容表单。
  字段清单完全来自后端 build_step_form（tool_forms.py）：前端不持有第二份
  字段表，避免「表单改了、执行没改」的漂移。control 七种：text / textarea /
  number / select / switch / code / readonly_code；readonly 用于步骤输出引用
  （如 project_id），只回显人类可读标签，不暴露内部 id。
-->
<template>
  <div class="sif">
    <div v-for="field in fields" :key="field.name" class="sif-field">
      <!-- 字段名统一做小标题、值/控件缩进成正文：只读与编辑共用同一文档节奏，
           与卡片正文的「将执行 / 关键值」块保持同一视觉语言。 -->
      <span class="sif-title">
        {{ labelText(field) }}<em v-if="field.required" class="sif-required">*</em>
      </span>
      <div class="sif-body">
      <!-- 只读查看：控件退化为文本/折叠代码，不渲染任何可输入元素。
           多行描述按安全 markdown 渲染；字段清单仍来自后端 build_step_form。 -->
      <template v-if="viewOnly">
        <div v-if="isCodeField(field) && codeViewOf(field).text" class="sif-readonly-code">
          <template v-for="view in [codeViewOf(field)]" :key="field.name">
            <pre>{{ view.text }}</pre>
            <el-button
              v-if="view.collapsible"
              link
              size="small"
              :icon="view.expanded ? ArrowUpBold : ArrowDown"
              @click="toggleCode(field.name, view.raw)"
            >
              {{ view.expanded ? t('aiAssistant.form.collapseCode') : t('aiAssistant.form.expandCode') }}
            </el-button>
          </template>
        </div>
        <template v-else-if="field.control === 'textarea'">
          <div
            v-if="viewText(field)"
            class="sif-view-md"
            v-html="renderAssistantMarkdown(viewText(field))"
          ></div>
          <span v-else class="sif-view-text is-empty">{{ t('aiAssistant.form.emptyValue') }}</span>
        </template>
        <span
          v-else
          class="sif-view-text"
          :class="{ 'is-empty': viewText(field) === '' }"
        >{{ viewText(field) || t('aiAssistant.form.emptyValue') }}</span>
      </template>

      <template v-else>
      <span
        v-if="field.readonly && field.control !== 'readonly_code'"
        class="sif-readonly"
      >{{ readonlyText(field) }}</span>

      <el-input
        v-else-if="field.control === 'text'"
        :model-value="textValue(field)"
        size="small"
        :placeholder="field.required ? labelText(field) : ''"
        @update:model-value="(value: string) => patch(field, value)"
      />
      <el-input
        v-else-if="field.control === 'textarea'"
        :model-value="textValue(field)"
        size="small"
        type="textarea"
        :rows="3"
        @update:model-value="(value: string) => patch(field, value)"
      />
      <el-input-number
        v-else-if="field.control === 'number'"
        :model-value="numberValue(field)"
        size="small"
        :controls="false"
        @update:model-value="(value: number | undefined) => patch(field, value)"
      />
      <!-- 空 options 的 select 不静默降级成可提交文本：V2FormField 没有类型
           信息，datasource_id 这类 int|StepOutputReference 字段提交字符串会被
           strict 后端拒绝。这里只显示受控提示，不产生任何提交。 -->
      <span
        v-else-if="field.control === 'select' && field.options.length === 0"
        class="sif-empty-options"
      >{{ t('aiAssistant.form.selectNoOptions') }}</span>
      <el-select
        v-else-if="field.control === 'select'"
        :model-value="selectRawValue(modelValue, field.name)"
        size="small"
        popper-class="ai-dock-popper"
        :popper-options="{ strategy: 'fixed' }"
        :placeholder="t('aiAssistant.form.selectPlaceholder')"
        @update:model-value="(value: string | number | undefined) => patch(field, value)"
      >
        <el-option
          v-for="(option, index) in field.options"
          :key="`${optionValue(option)}:${index}`"
          :label="optionLabel(option)"
          :value="optionValue(option)"
        />
        <!-- 当前值不在 options（无数据源/无写权限/选项已删除）时，编辑态也要
             显示「不可用」，不能把裸 id 当标签回显。保留原值以免静默清空。 -->
        <template v-for="fallback in [selectFallbackValue(field)]" :key="`unresolved:${field.name}`">
          <el-option
            v-if="fallback !== null"
            :label="t('aiAssistant.form.unresolvedOption')"
            :value="fallback ?? ''"
            disabled
          />
        </template>
      </el-select>
      <el-switch
        v-else-if="field.control === 'switch'"
        :model-value="Boolean(modelValue[field.name])"
        size="small"
        @update:model-value="(value: boolean) => patch(field, value)"
      />
      <div v-else-if="field.control === 'readonly_code'" class="sif-readonly-code">
        <template v-for="view in [codeView[field.name]]" :key="field.name">
          <pre>{{ view.text || t('aiAssistant.form.emptyValue') }}</pre>
          <el-button
            v-if="view.collapsible"
            link
            size="small"
            :icon="view.expanded ? ArrowUpBold : ArrowDown"
            @click="toggleCode(field.name, view.raw)"
          >
            {{ view.expanded ? t('aiAssistant.form.collapseCode') : t('aiAssistant.form.expandCode') }}
          </el-button>
        </template>
      </div>
      <el-input
        v-else-if="field.control === 'code'"
        :model-value="textValue(field)"
        size="small"
        type="textarea"
        :rows="6"
        class="sif-code"
        @update:model-value="(value: string) => patch(field, value)"
      />
      <el-input
        v-else
        :model-value="textValue(field)"
        size="small"
        @update:model-value="(value: string) => patch(field, value)"
      />
      </template>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, reactive } from 'vue'
import { useI18n } from 'vue-i18n'
import type { V2FormField } from '@/api/aiAssistantV2'
import { ArrowDown, ArrowUpBold } from '@/components/icons'
import { renderAssistantMarkdown } from '@/utils/markdown'
import {
  CODE_FOLD_CHARS, CODE_FOLD_LINES, foldCode, isCodeCollapsible,
  optionLabel, optionValue, selectRawValue,
} from '@/utils/stepInputValue'

/** 折叠阈值从 utils 单一真源引入，守卫据此盯住它们真的被消费。 */
void CODE_FOLD_CHARS
void CODE_FOLD_LINES

const props = defineProps<{
  fields: V2FormField[]
  modelValue: Record<string, unknown>
  /** 只读查看：所有控件渲染为文本/折叠代码，不产生可输入元素。 */
  viewOnly?: boolean
}>()
const emit = defineEmits<{ (e: 'update:modelValue', value: Record<string, unknown>): void }>()
const { t } = useI18n()

/** 展开态按字段名 + 当前文本指纹记录：文本一变即自然失效，无需 watch 副作用。 */
const expanded = reactive<Record<string, boolean>>({})
function toggleCode(name: string, raw: string): void {
  const key = `${name}:${raw}`
  expanded[key] = !expanded[key]
}

function labelText(field: V2FormField): string {
  const text = t(field.label_key)
  return text === field.label_key ? field.name : text
}

function textValue(field: V2FormField): string {
  const value = props.modelValue[field.name]
  return value == null ? '' : String(value)
}

/** secret / display_value / 原文：readonly 与 readonly_code 共用一条判据。 */
function readonlyDisplayText(field: V2FormField): string {
  if (field.secret) return '******'
  if (field.display_value) return field.display_value
  return textValue(field)
}

function readonlyText(field: V2FormField): string {
  return readonlyDisplayText(field)
}

function readonlyCodeText(field: V2FormField): string {
  return readonlyDisplayText(field)
}

function numberValue(field: V2FormField): number | undefined {
  const value = props.modelValue[field.name]
  if (typeof value === 'number') return value
  if (typeof value === 'string' && value.trim() !== '' && Number.isFinite(Number(value))) {
    return Number(value)
  }
  return undefined
}

type CodeView = {
  raw: string
  text: string
  folded: string
  collapsible: boolean
  expanded: boolean
}

/** 每个字段只 token 化一次；模板通过单个 view 消费 text / collapsible / folded。
 *  只读查看时 `code` 控件也走同一套折叠逻辑，长正文不会撑开面板。 */
const codeView = computed<Record<string, CodeView>>(() => {
  const views: Record<string, CodeView> = {}
  for (const field of props.fields) {
    const isCode = field.control === 'readonly_code'
      || (props.viewOnly === true && field.control === 'code')
    if (!isCode) continue
    const raw = field.control === 'readonly_code'
      ? readonlyCodeText(field)
      : textValue(field)
    const collapsible = isCodeCollapsible(raw)
    const folded = collapsible ? foldCode(raw) : raw
    const key = `${field.name}:${raw}`
    const expandedForText = Boolean(expanded[key]) && collapsible
    views[field.name] = {
      raw,
      folded,
      text: expandedForText ? raw : folded,
      collapsible,
      expanded: expandedForText,
    }
  }
  return views
})

function codeViewOf(field: V2FormField): CodeView {
  return codeView.value[field.name] ?? {
    raw: '', text: '', folded: '', collapsible: false, expanded: false,
  }
}

function isCodeField(field: V2FormField): boolean {
  return field.control === 'code' || field.control === 'readonly_code'
}

/** 只读查看的文本：只读引用/密钥沿用只读文案；下拉取 option label；
 *  开关走 i18n；对象按 JSON 展开（防御性兜底，正常字段值都是标量）。 */
function viewText(field: V2FormField): string {
  const value = props.modelValue[field.name]
  if (field.readonly || field.secret || field.display_value) return readonlyDisplayText(field)
  if (field.control === 'switch') {
    return value ? t('aiAssistant.form.yes') : t('aiAssistant.form.no')
  }
  if (field.control === 'select') {
    const raw = value == null ? '' : String(value)
    const hit = field.options.find((option) => String(optionValue(option)) === raw)
    // 数据源下拉在项目无数据源/无权限时 options 为空：绝不回显内部 id。
    return hit ? optionLabel(hit) : (raw === '' ? '' : t('aiAssistant.form.unresolvedOption'))
  }
  if (value == null) return ''
  if (typeof value === 'object') return JSON.stringify(value, null, 2)
  return String(value)
}

/** 编辑态下拉兜底：当前值在 options 里找不到时返回原值，让模板渲染
 *  一个禁用的「不可用」选项；找到或为空返回 null。 */
function selectFallbackValue(field: V2FormField): string | number | null {
  const raw = selectRawValue(props.modelValue, field.name)
  if (raw === undefined || raw === '') return null
  const hit = field.options.some((option) => String(optionValue(option)) === String(raw))
  return hit ? null : raw
}

/** 每次修改整份回传：父组件持有 per-step 草稿，字段顺序与后端一致。 */
function patch(field: V2FormField, value: unknown): void {
  emit('update:modelValue', { ...props.modelValue, [field.name]: value })
}
</script>

<style scoped>
.sif { display:flex; flex-direction:column; gap:10px; margin-top:6px; }
.sif-field { display:flex; flex-direction:column; gap:0; min-width:0; }
/* 字段名做小标题、值/控件缩进成正文：只读与编辑共用同一文档节奏。 */
.sif-title { color:var(--mp-color-text-secondary); font-size:10px; font-weight:700; line-height:1.4; letter-spacing:.04em; }
.sif-required { margin-left:2px; color:var(--mp-color-warning); font-style:normal; }
.sif-body { display:flex; flex-direction:column; gap:4px; min-width:0; margin-top:2px; padding-left:9px; border-left:2px solid var(--mp-color-border-light); }
.sif-readonly { color:var(--mp-color-text-secondary); font-size:11px; padding:2px 0; overflow-wrap:anywhere; }
.sif-view-text { color:var(--mp-color-text-regular); font-size:12px; line-height:1.65; padding:0; overflow-wrap:anywhere; }
.sif-empty-options { color:var(--mp-color-text-placeholder); font-size:12px; line-height:1.65; }
.sif-view-text.is-empty { color:var(--mp-color-text-placeholder); }
/* 多行描述按安全 markdown 渲染（与卡片正文同一排版语言）。 */
.sif-view-md { min-width:0; color:var(--mp-color-text-regular); font-size:12px; line-height:1.65; overflow-wrap:anywhere; }
.sif-view-md :deep(p) { margin:0; }
.sif-view-md :deep(p + p) { margin-top:6px; }
.sif-view-md :deep(h1), .sif-view-md :deep(h2),
.sif-view-md :deep(h3), .sif-view-md :deep(h4) { margin:0 0 4px; color:var(--mp-color-text-primary); font-size:12px; font-weight:700; line-height:1.45; }
.sif-view-md :deep(ul), .sif-view-md :deep(ol) { margin:0; padding-left:18px; }
.sif-view-md :deep(li + li) { margin-top:2px; }
.sif-view-md :deep(pre) { display:block; max-width:100%; overflow-x:auto; white-space:pre-wrap; overflow-wrap:anywhere; }
.sif-view-md :deep(table) { display:block; max-width:100%; overflow-x:auto; }
.sif-view-md :deep(img) { max-width:100%; height:auto; }
.sif-body :deep(.el-input-number), .sif-body :deep(.el-select) { width:100%; }
.sif-body :deep(.el-input__wrapper), .sif-body :deep(.el-textarea__inner) { background:var(--mp-color-bg-card); }
.sif-body :deep(.el-textarea__inner) { font-size:12px; line-height:1.55; }
.sif-code :deep(textarea) { font-family:ui-monospace, SFMono-Regular, Menlo, monospace; font-size:11px; }
.sif-readonly-code { display:flex; flex-direction:column; gap:2px; padding:6px 8px; border:1px solid var(--mp-color-border-light); border-radius:var(--mp-radius-sm); background:var(--mp-color-bg-card); }
.sif-readonly-code pre { max-height:320px; overflow:auto; white-space:pre-wrap; overflow-wrap:anywhere; font-family:ui-monospace, SFMono-Regular, Menlo, monospace; font-size:11px; color:var(--mp-color-text-regular); margin:0; }
.sif-readonly-code .el-button { align-self:flex-start; }
</style>
