<!--
  生成前补充示例浮层。
  只由 dock 在 /v2/plan 确定性预路由命中 generate_template / generate_sql 时打开：
  模板：分段选择「示例请求 / 期望示例」+ 一个 textarea；
  SQL：单个「示例 / 补充上下文」textarea；
  「直接生成」是主按钮、打开即聚焦（Enter 触发）；「带上示例生成」空文本禁用；
  关闭 / ESC / 点遮罩都等同直接生成：未提交时 emit submit('')。
  提交值统一经 buildGenerationHint（固定标签 + 4000 整体截断），组件本身不发送请求。
  层级：el-dialog 显式 z-index=3200，压过 dock（3000）与 dock popper（3100）。
  App.vue 的 el-overlay 让位规则只在 min-width:1100px 生效；窄屏没有让位，
  不抬高就会让 dock 盖住浮层按钮（1024/640 实测 elementFromPoint 命中 .ai-panel）。
  3200 与 AssistantImagePreview 同档先例。
-->
<template>
  <el-dialog
    :model-value="visible"
    :title="t('aiAssistant.generationHintTitle')"
    width="440px"
    append-to-body
    class="ai-generation-hint-dialog"
    :z-index="3200"
    @update:model-value="onVisibleChange"
    @opened="focusDirect"
    @close="onDialogClose"
  >
    <div class="ai-hint-body">
      <div v-if="isTemplate" class="ai-hint-seg" role="group">
        <button
          type="button"
          :class="{ on: templateMode === 'request' }"
          @click="templateMode = 'request'"
        >{{ t('aiAssistant.generationHintRequest') }}</button>
        <button
          type="button"
          :class="{ on: templateMode === 'expected' }"
          @click="templateMode = 'expected'"
        >{{ t('aiAssistant.generationHintExpected') }}</button>
      </div>
      <div v-else class="ai-hint-label">{{ t('aiAssistant.generationHintSql') }}</div>
      <el-input
        v-model="text"
        type="textarea"
        :rows="5"
        resize="none"
        :placeholder="t('aiAssistant.generationHintEmpty')"
      />
      <div class="ai-hint-meta">
        <span class="ai-hint-empty">{{ t('aiAssistant.generationHintEmpty') }}</span>
        <span class="ai-hint-count" :class="{ over: text.length > maxChars }">{{
          t('aiAssistant.generationHintCount', { n: text.length, max: maxChars })
        }}</span>
      </div>
    </div>
    <template #footer>
      <div class="ai-hint-actions">
        <el-button :icon="MagicStick" :disabled="!text.trim()" @click="submitWithHint">
          {{ t('aiAssistant.generationHintWith') }}
        </el-button>
        <el-button ref="directButtonRef" type="primary" :icon="Promotion" @click="submitDirect">
          {{ t('aiAssistant.generationHintDirect') }}
        </el-button>
      </div>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import { MagicStick, Promotion } from '@/components/icons'
import {
  GENERATION_HINT_MAX_CHARS,
  buildGenerationHint,
  type GenerationTemplateMode,
} from '@/utils/generationHint'

const { t } = useI18n()

const props = withDefaults(defineProps<{
  visible: boolean
  capability: 'generate_template' | 'generate_sql'
  maxChars?: number
}>(), {
  maxChars: GENERATION_HINT_MAX_CHARS,
})

const emit = defineEmits<{
  (e: 'update:visible', v: boolean): void
  (e: 'submit', hint: string): void
}>()

const text = ref('')
const templateMode = ref<GenerationTemplateMode>('request')
/** 本次打开是否已经提交/关闭过：防止 submit 后 close 事件再发一次空串。 */
const submitted = ref(false)
const directButtonRef = ref<{ $el?: HTMLElement } | null>(null)

const isTemplate = computed(() => props.capability === 'generate_template')
const maxChars = computed(() => props.maxChars)

watch(
  () => props.visible,
  (visible) => {
    if (!visible) return
    submitted.value = false
    text.value = ''
    templateMode.value = 'request'
  },
)

/** 打开后把焦点放在主按钮「直接生成」：Enter 即直接生成，不阻断用户已发起的请求。 */
function focusDirect(): void {
  void nextTick(() => {
    const el = directButtonRef.value?.$el
    el?.focus?.()
  })
}

function onVisibleChange(visible: boolean): void {
  emit('update:visible', visible)
}

/** 提交结束：先 emit submit 再关闭；submitted 标记让 close 不重复提交。 */
function finish(hint: string): void {
  if (submitted.value) return
  submitted.value = true
  emit('submit', hint)
  emit('update:visible', false)
}

/** 直接生成（空文本 / 关闭 / ESC / 遮罩都走这一语义）。 */
function submitDirect(): void {
  finish('')
}

function submitWithHint(): void {
  if (!text.value.trim()) return
  finish(buildGenerationHint(props.capability, text.value, templateMode.value))
}

/** ESC / 点遮罩 / 右上角关闭：未提交时等同直接生成。 */
function onDialogClose(): void {
  if (submitted.value) return
  submitted.value = true
  emit('submit', '')
}
</script>

<style scoped>
.ai-hint-body { display:flex; flex-direction:column; gap:10px; }
.ai-hint-seg { display:inline-flex; align-self:flex-start; padding:3px; border:1px solid var(--mp-color-border); border-radius:9px; background:var(--mp-color-bg-soft); }
.ai-hint-seg button { padding:4px 12px; border:0; border-radius:7px; background:transparent; color:var(--mp-color-text-secondary); font-size:12px; cursor:pointer; }
.ai-hint-seg button.on { background:var(--mp-color-bg-card); color:var(--mp-color-text-primary); box-shadow:var(--mp-shadow-sm); }
.ai-hint-label { color:var(--mp-color-text-regular); font-size:12px; }
.ai-hint-meta { display:flex; align-items:center; justify-content:space-between; gap:10px; color:var(--mp-color-text-secondary); font-size:11px; line-height:1.5; }
.ai-hint-empty { min-width:0; }
.ai-hint-count { flex:0 0 auto; font-variant-numeric:tabular-nums; }
.ai-hint-count.over { color:var(--mp-color-danger); font-weight:600; }
.ai-hint-actions { display:flex; justify-content:flex-end; gap:8px; }
</style>
