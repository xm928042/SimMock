import { computed, onMounted, onUnmounted, ref } from 'vue'

/** Keep drawer sizing responsive to viewport changes; shared breakpoint is 900px. */
export function useDrawerSize(desktopSize: string, narrowSize: string, breakpoint = 900) {
  const viewportWidth = ref(0)
  const update = () => {
    viewportWidth.value = window.innerWidth
  }

  onMounted(() => {
    update()
    window.addEventListener('resize', update, { passive: true })
  })
  onUnmounted(() => {
    window.removeEventListener('resize', update)
  })

  return computed(() => (
    viewportWidth.value > 0 && viewportWidth.value < breakpoint
      ? narrowSize
      : desktopSize
  ))
}
