/**
 * 应用层凭证加密：用服务端 RSA 公钥（RSA-OAEP + SHA-256）加密敏感字段。
 *
 * 目的：即使 TLS 关闭（HTTP 非 localhost，crypto.subtle 不可用），登录 / 改密等
 * 敏感字段过线也是密文。安全上下文优先用原生 Web Crypto RSA-OAEP + SHA-256，
 * 仅不可用时按需动态加载 node-forge 纯 JS 实现，避免阻塞首屏主包体积。
 *
 * 说明：这是纵深防御，不替代 TLS（无法防主动 MITM 替换公钥），但能消除"明文过线"。
 */
import api from './client'
import { loadForge } from '../utils/loadForge.ts'

export interface EncryptedField {
  cipher: string
  key_id: string
}

interface PubKeyInfo {
  key_id: string
  public_key: string
  alg: string
  hash: string
}

let _pubkeyCache: PubKeyInfo | null = null
let _importedKey: { keyId: string; key: CryptoKey } | null = null

async function getPubkey(): Promise<PubKeyInfo> {
  if (_pubkeyCache) return _pubkeyCache
  const { data } = await api.get<PubKeyInfo>('/api/v1/auth/pubkey', { silent: true })
  _pubkeyCache = data
  _importedKey = null
  return data
}

function spkiB64ToPem(b64: string): string {
  const lines = (b64.match(/.{1,64}/g) || []).join('\n')
  return `-----BEGIN PUBLIC KEY-----\n${lines}\n-----END PUBLIC KEY-----`
}

function base64ToBytes(b64: string): Uint8Array<ArrayBuffer> {
  if (typeof globalThis.atob === 'function') {
    const bin = globalThis.atob(b64)
    const out = new Uint8Array(new ArrayBuffer(bin.length))
    for (let i = 0; i < bin.length; i += 1) {
      out[i] = bin.charCodeAt(i)
    }
    return out
  }
  const buf = Buffer.from(b64, 'base64')
  const ab = new ArrayBuffer(buf.length)
  new Uint8Array(ab).set(buf)
  return new Uint8Array(ab)
}

function bytesToBase64(bytes: Uint8Array): string {
  if (typeof globalThis.btoa === 'function') {
    const chunkSize = 8192
    let bin = ''
    for (let i = 0; i < bytes.length; i += chunkSize) {
      const sub = bytes.subarray(i, Math.min(i + chunkSize, bytes.length))
      bin += String.fromCharCode(...sub)
    }
    return globalThis.btoa(bin)
  }
  return Buffer.from(bytes).toString('base64')
}

export async function encryptWithSpki(
  plain: string,
  spkiB64: string,
  preferWebCrypto = true,
  keyId?: string,
): Promise<string> {
  if (
    preferWebCrypto
    && typeof globalThis.crypto?.subtle?.importKey === 'function'
    && typeof globalThis.crypto?.subtle?.encrypt === 'function'
  ) {
    let key: CryptoKey
    if (keyId && _importedKey && _importedKey.keyId === keyId) {
      key = _importedKey.key
    } else {
      key = await globalThis.crypto.subtle.importKey(
        'spki',
        base64ToBytes(spkiB64),
        { name: 'RSA-OAEP', hash: 'SHA-256' },
        false,
        ['encrypt'],
      )
      if (keyId) {
        _importedKey = { keyId, key }
      }
    }
    const ctBuf = await globalThis.crypto.subtle.encrypt(
      { name: 'RSA-OAEP' },
      key,
      new TextEncoder().encode(plain),
    )
    return bytesToBase64(new Uint8Array(ctBuf))
  }

  const forge = await loadForge()
  const pub = forge.pki.publicKeyFromPem(spkiB64ToPem(spkiB64))
  const md = forge.md.sha256.create()
  const ct = pub.encrypt(forge.util.encodeUtf8(plain), 'RSA-OAEP', { md, mgf1: { md } })
  return forge.util.encode64(ct)
}

/**
 * 加密单个敏感字段，返回 { cipher, key_id } 供接口提交。
 * plain 为空时返回 null（表示该字段未提供）。
 */
export async function encryptField(
  plain: string | null | undefined,
): Promise<EncryptedField | null> {
  if (plain == null || plain === '') return null
  const { key_id, public_key } = await getPubkey()
  const cipher = await encryptWithSpki(plain, public_key, true, key_id)
  return { cipher, key_id }
}

/** 公钥失效（服务端重启 / key_id 不匹配）时清缓存，下次重新获取。 */
export function resetPubkeyCache(): void {
  _pubkeyCache = null
  _importedKey = null
}

/** 422 且 detail 里提到 key_id → 服务端重启轮换了内存公钥，缓存的已过期。 */
export function isStaleKeyError(err: any): boolean {
  if (err?.response?.status !== 422) return false
  try {
    return JSON.stringify(err?.response?.data?.detail ?? '').includes('key_id')
  } catch {
    return false
  }
}

/**
 * 包一层：公钥过期自动清缓存重取后重试一次。
 * 后端密钥在内存里（重启即换）+ dev 热重载频繁重启，不重试的话登录/改密会
 * 随机 422。今天 zxw 登录失败就是这个原因，不是账号问题。
 */
export async function withFreshPubkey<T>(fn: () => Promise<T>): Promise<T> {
  try {
    return await fn()
  } catch (e) {
    if (!isStaleKeyError(e)) throw e
    resetPubkeyCache()
    return await fn()
  }
}
