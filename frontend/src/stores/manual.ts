/**
 * 全局用户手册抽屉的状态。
 *
 * 抽屉本身挂在 App.vue（而不是 AppShell），这样登录后的**任何**页面都能打开它 ——
 * 包括不经过 AppShell 的全局助手面板。深层组件用 `inject('openManual')` 传
 * anchor（heading slug）直达小节，传空开首页。
 */
import { defineStore } from 'pinia'
import { ref } from 'vue'

export const useManualStore = defineStore('manual', () => {
  const visible = ref(false)
  const anchor = ref('')

  /**
   * 已经打开时再点「手册」：先关再开，强制抽屉重新挂载。
   * ManualDrawer 只在 visible 由 false→true 时按 anchor 定位，直接改 anchor
   * 不会滚动（见其 watch(props.visible)），所以这里必须制造一次开关。
   */
  let reopenTimer: ReturnType<typeof setTimeout> | null = null

  function open(next: string = '') {
    anchor.value = next
    if (reopenTimer !== null) {
      clearTimeout(reopenTimer)
      reopenTimer = null
    }
    if (!visible.value) {
      visible.value = true
      return
    }
    visible.value = false
    reopenTimer = setTimeout(() => {
      visible.value = true
      reopenTimer = null
    }, 100)
  }

  function close() {
    // 用户主动关闭时取消挂起的重开，否则 100ms 后抽屉会自己弹回来
    if (reopenTimer !== null) {
      clearTimeout(reopenTimer)
      reopenTimer = null
    }
    visible.value = false
  }

  return { visible, anchor, open, close }
})
