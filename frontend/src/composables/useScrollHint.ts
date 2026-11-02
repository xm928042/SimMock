import { nextTick, onMounted, onUnmounted, type Ref } from 'vue'

/** Add edge hints only while a list action bar has horizontally hidden content. */
export function useScrollHint(
  target: Ref<HTMLElement | null | undefined>,
): () => void {
  let resizeObserver: ResizeObserver | null = null
  let mutationObserver: MutationObserver | null = null
  let frame = 0
  let element: HTMLElement | null = null

  const sync = () => {
    const el = target.value
    if (!el) return

    const maxScrollLeft = Math.max(0, el.scrollWidth - el.clientWidth)
    const overflow = maxScrollLeft > 1
    el.classList.toggle('mp-bar--scrollable', overflow)
    el.dataset.scrollLeft = String(overflow && el.scrollLeft > 1)
    el.dataset.scrollRight = String(overflow && el.scrollLeft < maxScrollLeft - 1)
  }

  const schedule = () => {
    if (frame) cancelAnimationFrame(frame)
    frame = requestAnimationFrame(() => {
      frame = 0
      sync()
    })
  }

  onMounted(() => {
    element = target.value ?? null
    if (!element) return

    element.addEventListener('scroll', schedule, { passive: true })
    window.addEventListener('resize', schedule, { passive: true })
    resizeObserver = new ResizeObserver(schedule)
    resizeObserver.observe(element)
    mutationObserver = new MutationObserver(() => {
      void nextTick(schedule)
    })
    mutationObserver.observe(element, {
      attributes: true,
      childList: true,
      characterData: true,
      subtree: true,
    })
    void nextTick(sync)
  })

  onUnmounted(() => {
    if (frame) cancelAnimationFrame(frame)
    element?.removeEventListener('scroll', schedule)
    window.removeEventListener('resize', schedule)
    resizeObserver?.disconnect()
    mutationObserver?.disconnect()
    element?.classList.remove('mp-bar--scrollable')
    if (element) {
      delete element.dataset.scrollLeft
      delete element.dataset.scrollRight
    }
    element = null
  })

  return sync
}
