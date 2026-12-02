<!--
  统一的 ? 帮助按钮。全站 ? 图标都通过它渲染，保证：
  - 视觉一致（蓝色圆点、hover 反馈、focus ring）
  - 语义一致（button 而不是 icon，有 aria-label，键盘可达）
  - 交互一致：
      * 有 tooltip 时（tip 非空），悬停展示 tip；点击行为由父组件决定
      * 若传 anchor（heading id），点击自动打开手册并滚到该小节；
        否则点击触发 @click，父组件自己处理
-->
<template>
  <el-tooltip
    v-if="tip"
    :content="tip"
    :placement="placement"
    :show-after="150"
  >
    <button
      type="button"
      class="help-btn"
      :aria-label="tip || t('common.helpAria')"
      @click.stop="onClick"
    >
      <el-icon><question-filled /></el-icon>
    </button>
  </el-tooltip>
  <button
    v-else
    type="button"
    class="help-btn"
    :aria-label="t('common.helpAria')"
    @click.stop="onClick"
  >
    <el-icon><question-filled /></el-icon>
  </button>
</template>

<script setup lang="ts">
import { inject } from 'vue'
import { useI18n } from 'vue-i18n'
import { QuestionFilled } from '@/components/icons'

const { t } = useI18n()

const props = withDefaults(
  defineProps<{
    /** hover tooltip 文本；不传则不显示 tooltip */
    tip?: string
    /** 手册锚点 id（heading slug），传了就用，点击自动打开手册并滚到该小节 */
    anchor?: string
    /** tooltip 位置，默认 top */
    placement?: 'top' | 'right' | 'bottom' | 'left'
  }>(),
  { placement: 'top' },
)

const emit = defineEmits<{ (e: 'click'): void }>()

const openManual = inject<(anchor?: string) => void>('openManual', () => {})

function onClick() {
  if (props.anchor !== undefined) {
    openManual(props.anchor)
    return
  }
  emit('click')
}
</script>

<style scoped>
.help-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 18px;
  height: 18px;
  padding: 0;
  border: none;
  border-radius: 50%;
  background: transparent;
  color: var(--el-color-primary, #409eff);
  cursor: pointer;
  font-size: 14px;
  line-height: 1;
  transition: background .15s, color .15s;
  vertical-align: middle;
}
.help-btn:hover {
  background: var(--mp-color-primary-soft);
  background: color-mix(in srgb, var(--el-color-primary) 12%, transparent);
  color: var(--el-color-primary);
}
.help-btn:focus-visible {
  outline: 2px solid var(--el-color-primary);
  outline-offset: 1px;
}
.help-btn :deep(.el-icon) { font-size: 14px; }
</style>
