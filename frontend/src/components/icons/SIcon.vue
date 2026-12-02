<!--
  SIcon · 04 薄雾双调的单一渲染器。

  规格：24×24 / 1.6px 线稿 / currentColor 18% 填充 / 圆端圆角。
  几何全部在 ./paths.ts；本组件不持有任何图形，也不允许出现 hex 颜色。
  深色与浅色不需要两套资产：currentColor 自动继承所在位置的文字色。
-->
<template>
  <svg
    class="s-icon"
    :class="{ 's-icon--spin': name === 'loading' }"
    viewBox="0 0 24 24"
    fill="currentColor"
    fill-opacity=".18"
    stroke="currentColor"
    stroke-width="1.6"
    stroke-linecap="round"
    stroke-linejoin="round"
    aria-hidden="true"
    focusable="false"
    v-html="inner"
  />
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { ICON_PATHS, type IconName } from './paths'

const props = defineProps<{ name: IconName }>()
const inner = computed(() => ICON_PATHS[props.name])
</script>

<style scoped>
.s-icon {
  width: 1em;
  height: 1em;
  display: block;
  flex: none;
}
/* 只有 loading 自己转；其他图标不写第二套动画。 */
.s-icon--spin {
  animation: s-icon-spin 1s linear infinite;
}
@keyframes s-icon-spin {
  to { transform: rotate(360deg); }
}
@media (prefers-reduced-motion: reduce) {
  .s-icon--spin { animation-duration: 2.4s; }
}
</style>
