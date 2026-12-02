/**
 * 文本响应预览的「打开 / 下载」工具。
 *
 * 统一用 text/plain 打开与下载：mock 响应里的 HTML/XML 可能是不可信内容，
 * 直接在标签页里按 text/html 渲染会执行脚本；预览的目标是「看原文」，
 * 不是「执行响应」。
 *
 * 实时预览的 HTML 页签仍走 ExampleEditor 自己的 openPreviewNewWindow
 */
export function textPreviewExtension(format?: string): string {
  if (format === 'json') return 'json'
  if (format === 'xml') return 'xml'
  if (format === 'html') return 'html'
  return 'txt'
}

function makeTextBlob(text: string): Blob {
  return new Blob([text], { type: 'text/plain;charset=utf-8' })
}

/** 新标签打开；返回 false = 空文本或弹窗被拦截（调用方负责提示）。 */
export function openTextPreview(text: string, format?: string): boolean {
  if (!text.trim()) return false
  const url = URL.createObjectURL(makeTextBlob(text))
  const w = window.open(url, '_blank')
  if (!w) {
    URL.revokeObjectURL(url)
    return false
  }
  try {
    w.opener = null
  } catch {
    /* 旧内核不支持置空则保持原样，不阻断预览 */
  }
  window.setTimeout(() => URL.revokeObjectURL(url), 10000)
  return true
}

/** 下载为文本文件（扩展名跟随 format）。 */
export function downloadTextPreview(
  text: string, format?: string, filename?: string,
): void {
  const url = URL.createObjectURL(makeTextBlob(text))
  const a = document.createElement('a')
  a.href = url
  a.download = filename || `response.${textPreviewExtension(format)}`
  a.style.display = 'none'
  document.body.appendChild(a)
  a.click()
  a.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}
