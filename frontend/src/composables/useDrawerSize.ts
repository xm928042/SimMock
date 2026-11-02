import { computed, onBeforeUnmount, onMounted, ref } from 'vue'

/** 与 theme.css 的容器断点保持一致：窄屏抽屉占 95%，桌面使用调用方给定比例。 */
export const DRAWER_NARROW_BREAKPOINT = 900

/** 纯函数：窄屏判断以视口宽度为准，便于边界测试且不依赖浏览器全局对象。 */
export function drawerSizeForViewport(
  viewportWidth: number,
  desktopSize: string,
  narrowSize: string,
  breakpoint = DRAWER_NARROW_BREAKPOINT,
): string {
  return viewportWidth < breakpoint ? narrowSize : desktopSize
}

/**
 * 响应式抽屉尺寸。
 *
 * 不能在 computed 中直接读 window.innerWidth：它不是 Vue 响应式依赖。
 * 这里由 resize 监听更新 ref，再由 computed 产出 size；卸载时移除监听，
 * 避免多个常驻工作台抽屉反复打开后遗留全局 listener。
 */
export function useDrawerSize(
  desktopSize: string,
  narrowSize: string,
  breakpoint = DRAWER_NARROW_BREAKPOINT,
) {
  const viewportWidth = ref(
    typeof window === 'undefined' ? breakpoint : window.innerWidth,
  )
  const updateViewportWidth = () => {
    viewportWidth.value = window.innerWidth
  }

  onMounted(() => {
    updateViewportWidth()
    window.addEventListener('resize', updateViewportWidth, { passive: true })
  })

  onBeforeUnmount(() => {
    if (typeof window !== 'undefined') {
      window.removeEventListener('resize', updateViewportWidth)
    }
  })

  return computed(() =>
    drawerSizeForViewport(
      viewportWidth.value,
      desktopSize,
      narrowSize,
      breakpoint,
    ),
  )
}
