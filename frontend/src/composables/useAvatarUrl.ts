/**
 * 把受保护的头像 URL 变成可直接喂 `<img>` 的 objectURL（项目 C）。
 *
 * 承重约束：受保护端点要 Bearer 头，`<img>` 发不了 → 必须 axios 取 Blob。
 * 另外两件事容易忘：
 *   1. objectURL 必须 revoke，否则切换头像/离开页面会一直占着内存；
 *   2. 快速切换时旧请求可能晚到 —— 用递增 token 丢弃过期结果。
 */
import { onUnmounted, ref, watch } from 'vue'

import { fetchAvatarBlob } from '@/api/profile'

export function useAvatarUrl(getUrl: () => string | null | undefined) {
  const src = ref('')
  let objectUrl: string | null = null
  let token = 0

  function revoke() {
    if (objectUrl) {
      URL.revokeObjectURL(objectUrl)
      objectUrl = null
    }
  }

  async function load(url: string | null | undefined) {
    const mine = ++token
    revoke()
    src.value = ''
    if (!url) return
    try {
      const { data } = await fetchAvatarBlob(url)
      if (mine !== token) return
      objectUrl = URL.createObjectURL(data)
      src.value = objectUrl
    } catch {
      /* 装饰性：失败保持首字母 */
    }
  }

  watch(getUrl, (u) => { void load(u) }, { immediate: true })
  onUnmounted(() => {
    token++
    revoke()
  })

  return { src }
}
