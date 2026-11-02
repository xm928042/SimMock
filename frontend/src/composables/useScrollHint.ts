import { onBeforeUnmount, onMounted, watch, type Ref } from 'vue'

export const SCROLL_HINT_CLASS = 'mp-bar--scrollable'

type ScrollMetrics = Pick<HTMLElement, 'scrollWidth' | 'clientWidth'>

/** 纯判据：只在内容确实超出可视宽度时展示右侧渐隐提示。 */
export function hasHorizontalOverflow(element: ScrollMetrics): boolean {
  return element.scrollWidth > element.clientWidth
}

/**
 * 为横向滚动操作栏同步渐隐提示 class。
 *
 * 观察容器与直接子项的尺寸变化，并监听工具栏内的节点/文本变更：
 * ResizeObserver 单独观察父容器时，按钮增减可能只改变 scrollWidth 而不改变
 * 容器自身宽度，因此 MutationObserver 也必须在。返回 sync 函数供调用方在
 * nextTick 后对“勾选后新增按钮”等不改变容器尺寸的变更主动同步。
 */
export function useScrollHint(target: Ref<HTMLElement | null | undefined>) {
  let observedElement: HTMLElement | null = null
  let resizeObserver: ResizeObserver | null = null
  let mutationObserver: MutationObserver | null = null
  const observedChildren = new Set<Element>()

  const sync = () => {
    const element = target.value
    if (!element) return
    element.classList.toggle(SCROLL_HINT_CLASS, hasHorizontalOverflow(element))
  }

  const observeChildren = () => {
    if (!resizeObserver || !observedElement) return
    const current = new Set(Array.from(observedElement.children))
    for (const child of observedChildren) {
      if (!current.has(child)) {
        resizeObserver.unobserve(child)
        observedChildren.delete(child)
      }
    }
    for (const child of current) {
      if (!observedChildren.has(child)) {
        resizeObserver.observe(child)
        observedChildren.add(child)
      }
    }
  }

  const detach = () => {
    if (observedElement) {
      observedElement.removeEventListener('load', sync, true)
      observedElement.classList.remove(SCROLL_HINT_CLASS)
    }
    if (typeof window !== 'undefined') window.removeEventListener('resize', sync)
    resizeObserver?.disconnect()
    mutationObserver?.disconnect()
    resizeObserver = null
    mutationObserver = null
    observedChildren.clear()
    observedElement = null
  }

  const attach = () => {
    const element = target.value
    if (element === observedElement) {
      sync()
      return
    }
    detach()
    if (!element) return

    observedElement = element
    element.addEventListener('load', sync, true)
    window.addEventListener('resize', sync, { passive: true })

    if (typeof ResizeObserver !== 'undefined') {
      resizeObserver = new ResizeObserver(sync)
      resizeObserver.observe(element)
      observeChildren()
    }
    if (typeof MutationObserver !== 'undefined') {
      mutationObserver = new MutationObserver(() => {
        observeChildren()
        sync()
      })
      mutationObserver.observe(element, {
        attributes: true,
        characterData: true,
        childList: true,
        subtree: true,
      })
    }
    sync()
  }

  const stopWatchingTarget = watch(target, attach, { flush: 'post' })
  onMounted(attach)
  onBeforeUnmount(() => {
    stopWatchingTarget()
    detach()
  })

  return sync
}
