/**
 * 兼容性写入剪贴板。
 * 优先 navigator.clipboard.writeText（Chrome 66+ / Edge 79+ / Safari 13.1+，
 * 且要求 HTTPS 或 localhost）；在旧浏览器或非安全上下文上回退到老式
 * execCommand('copy')，两者都不可用时抛错，由调用方提示用户手动复制。
 */
export async function copyToClipboard(text: string): Promise<void> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
      return
    }
  } catch {
    /* fall through */
  }
  const ta = document.createElement('textarea')
  ta.value = text
  ta.style.position = 'fixed'
  ta.style.opacity = '0'
  document.body.appendChild(ta)
  ta.select()
  try {
    const ok = document.execCommand('copy')
    if (!ok) throw new Error('execCommand copy failed')
  } finally {
    document.body.removeChild(ta)
  }
}
