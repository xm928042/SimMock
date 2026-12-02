/**
 * AI 助手图片的客户端压缩。
 *
 * 口径：
 * 只接受 PNG / JPEG / WebP 静态图；单张 >10MB 直接拒绝并提示。
 * canvas 长边缩到 2048（不放大），优先 WebP q82；浏览器不支持 WebP
 * 编码时回落到 JPEG q85。
 * 必须把**压缩后的图片流**交给上传接口 —— 原图可能 >10MB，压缩后才
 * 符合服务端的单张上限。
 */

export const MAX_IMAGE_BYTES = 10 * 1024 * 1024
export const IMAGE_MAX_EDGE = 2048
export const WEBP_QUALITY = 0.82
export const JPEG_QUALITY = 0.85
export const ACCEPTED_IMAGE_TYPES = ['image/png', 'image/jpeg', 'image/webp'] as const

export type AIInputImageErrorCode = 'too-large' | 'unsupported-type' | 'decode-failed'

export class AIInputImageError extends Error {
  code: AIInputImageErrorCode

  constructor(code: AIInputImageErrorCode, message: string) {
    super(message)
    this.name = 'AIInputImageError'
    this.code = code
  }
}

/** 校验文件（类型 + 原始大小）；通过返回 null。 */
export function validateImageFile(file: File): AIInputImageError | null {
  if (!ACCEPTED_IMAGE_TYPES.includes(file.type as (typeof ACCEPTED_IMAGE_TYPES)[number])) {
    return new AIInputImageError('unsupported-type', `unsupported type: ${file.type}`)
  }
  if (file.size > MAX_IMAGE_BYTES) {
    return new AIInputImageError('too-large', `${file.name} > ${MAX_IMAGE_BYTES}`)
  }
  return null
}

function loadImage(file: File): Promise<HTMLImageElement> {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(file)
    const img = new Image()
    img.onload = () => {
      URL.revokeObjectURL(url)
      resolve(img)
    }
    img.onerror = () => {
      URL.revokeObjectURL(url)
      reject(new AIInputImageError('decode-failed', file.name))
    }
    img.src = url
  })
}

function canvasToBlob(canvas: HTMLCanvasElement, type: string, quality: number): Promise<Blob | null> {
  return new Promise((resolve) => canvas.toBlob(resolve, type, quality))
}

/** 把 File 压成交付上传的 Blob（长边 2048、WebP q82，失败回落 JPEG）。 */
export async function compressImageFile(file: File): Promise<Blob> {
  const invalid = validateImageFile(file)
  if (invalid) throw invalid

  const img = await loadImage(file)
  const scale = Math.min(1, IMAGE_MAX_EDGE / Math.max(img.naturalWidth, img.naturalHeight))
  const width = Math.max(1, Math.round(img.naturalWidth * scale))
  const height = Math.max(1, Math.round(img.naturalHeight * scale))
  const canvas = document.createElement('canvas')
  canvas.width = width
  canvas.height = height
  const ctx = canvas.getContext('2d')
  if (!ctx) throw new AIInputImageError('decode-failed', file.name)
  // JPEG 不支持透明：先铺白底，避免透明像素变黑
  ctx.fillStyle = '#ffffff'
  ctx.fillRect(0, 0, width, height)
  ctx.drawImage(img, 0, 0, width, height)

  const webp = await canvasToBlob(canvas, 'image/webp', WEBP_QUALITY)
  if (webp && webp.type === 'image/webp') return webp
  const jpeg = await canvasToBlob(canvas, 'image/jpeg', JPEG_QUALITY)
  if (jpeg) return jpeg
  throw new AIInputImageError('decode-failed', file.name)
}
