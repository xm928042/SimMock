<!--
  面板收起后的「把手」：一条竖线 + 36px 宽的整条点击热区。
  收起态只露一条线（默认 1px 灰，悬停/聚焦变 2px 品牌色 + 淡光晕），
  不再放图标或竖排文字——用户评审：图标也突兀，竖线即可。
  视觉样式在 styles/theme.css 的 .mp-pane-handle（全局一份，两个页面共用）。
  提示只在**键盘聚焦**时出现：悬停 120ms 后面板就展开、把手随即卸载，
  hover 提示永远来不及显示，不如留给读屏/键盘用户。
  ghost：预览刚展开的 ~400ms 内，把手不卸载而是绝对定位盖在面板左缘
  （线隐藏）。否则悬停展开瞬间把手消失，紧接着的点击会落进刚滑到指针
  下的目录树/接口列表，误选节点；按下与抬起跨过展开时刻还会丢 click。
  固定（pin）或宽限期结束后才真正卸载。见 usePaneCollapse.ghostHit。
-->
<template>
  <el-tooltip :content="tip" placement="right" trigger="focus">
    <button
      type="button"
      class="mp-pane-handle"
      :class="[`mp-pane-handle--${tone}`, { 'mp-pane-handle--ghost': ghost }]"
      :aria-label="label"
      :aria-controls="controls"
      :aria-expanded="ghost ? 'true' : 'false'"
      :tabindex="ghost ? -1 : 0"
      @mouseenter="$emit('enter')"
      @mouseleave="$emit('leave')"
      @pointerdown="onPointerDown"
      @click="$emit('click')"
    ></button>
  </el-tooltip>
</template>

<script setup lang="ts">
defineProps<{
  /** 读屏名称，例如「展开接口目录」 */
  label: string
  /** 悬停提示，例如「接口目录 · 点击固定」 */
  tip: string
  /** 被控面板的 id（aria-controls） */
  controls: string
  /** 强调色：目录用琥珀、模板用靛蓝，与旧感应条一致 */
  tone: 'dir' | 'stub'
  /** 预览刚展开的宽限期内盖在面板左缘（不参与布局，只接点击） */
  ghost?: boolean
}>()

const emit = defineEmits<{
  (e: 'enter'): void
  (e: 'leave'): void
  (e: 'click'): void
  (e: 'press'): void
}>()

/**
 * 按下即固定：按下与抬起跨过「预览展开」时刻时，click 会被派发到
 * 共同祖先而不是按钮上，等到 click 已经晚了。
 */
function onPointerDown(e: PointerEvent) {
  if (e.button !== 0) return
  emit('press')
}
</script>
