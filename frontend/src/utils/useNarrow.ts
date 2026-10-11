import { onMounted, onUnmounted, ref } from 'vue'

/**
 * 视口是否窄于指定断点（默认 1440）。
 *
 * 用途：`el-table-column` 的 `v-if` 收列。
 *
 * ⚠️ 为什么不能用 CSS 隐藏列（`display:none` on td/th）：Element Plus 的列宽由
 *    `colgroup` 里的 `<col>` 决定，而 `el-table-column` 的 `class-name` 只应用到
 *    td/th，**不会**应用到 `<col>`。所以 CSS 能把格子藏起来，却减不掉表格宽度
 *    —— 实测给列加 class-name + `display:none` 后，表格仍保持 1172px 自然宽、
 *    仍横滚 29px，等于没收。要真正收窄表格，只能让列从 DOM 里消失（v-if）。
 *
 * ⚠️ 用视口而不是容器查询：el-table 的列宽是 JS 按当前布局算的，本就要知道
 *    「现在窄不窄」；CSS 容器查询只能改样式、改不了「这一列存不存在」。
 *
 * ⚠️ 判定是 `<=` 而不是 `<`：1440 / 1280 / 1024 这些**整数常见分辨率必须算"窄"**。
 *    用 `<` 会把它们恰好漏掉 —— 实测调用日志 11 列在 1440 视口下容器只有 1144px、
 *    差 28px 就横滚，而 `<1440` 判成"不窄"于是不收列，滚动条照旧。
 */
export function useNarrow(breakpoint = 1440) {
  const narrow = ref(
    typeof window === 'undefined' ? false : window.innerWidth <= breakpoint,
  )
  function onResize() {
    narrow.value = window.innerWidth <= breakpoint
  }
  onMounted(() => window.addEventListener('resize', onResize))
  onUnmounted(() => window.removeEventListener('resize', onResize))
  return narrow
}
