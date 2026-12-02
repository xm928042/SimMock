/**
 * 浏览器端文件 SHA-256 计算工具（资源库秒传预检用）。
 *
 * 优先走原生 Web Crypto `crypto.subtle.digest`；在非安全上下文（如局域网纯 HTTP）
 * 不可用时降级到 `node-forge` 纯 JS 实现。任意异常由调用方按 null 回退普通上传。
 */
import { loadForge } from './loadForge.ts'

function toHex(buf: ArrayBuffer): string {
  const bytes = new Uint8Array(buf)
  let out = ''
  for (let i = 0; i < bytes.length; i += 1) {
    out += bytes[i].toString(16).padStart(2, '0')
  }
  return out
}

export async function computeBytesSha256(
  bytes: Uint8Array,
  preferWebCrypto = true,
): Promise<string> {
  if (
    preferWebCrypto
    && typeof globalThis.crypto?.subtle?.digest === 'function'
  ) {
    const copy = bytes.slice()
    const digest = await globalThis.crypto.subtle.digest('SHA-256', copy.buffer)
    return toHex(digest)
  }

  const forge = await loadForge()
  const md = forge.md.sha256.create()
  const chunkSize = 16 * 1024
  for (let offset = 0; offset < bytes.length; offset += chunkSize) {
    const end = Math.min(offset + chunkSize, bytes.length)
    let raw = ''
    for (let i = offset; i < end; i += 1) {
      raw += String.fromCharCode(bytes[i])
    }
    md.update(raw, 'raw')
  }
  return md.digest().toHex()
}

/**
 * 计算 File / Blob 的 SHA-256（小写 64 位十六进制）。
 * 空文件或读取失败返回 null，由调用方安全回退到常规 multipart 上传。
 */
export async function computeFileSha256(file: Blob): Promise<string | null> {
  if (!file || file.size <= 0) return null
  try {
    const buf = await file.arrayBuffer()
    return await computeBytesSha256(new Uint8Array(buf))
  } catch {
    return null
  }
}
