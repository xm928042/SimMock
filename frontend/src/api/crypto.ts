/**
 * 应用层凭证加密：用服务端 RSA 公钥（RSA-OAEP + SHA-256）加密敏感字段。
 *
 * 目的：即使 TLS 关闭（HTTP 非 localhost，crypto.subtle 不可用），登录 / 改密等
 * 敏感字段过线也是密文。采用 node-forge 纯 JS 实现，不依赖 secure context。
 *
 * 说明：这是纵深防御，不替代 TLS（无法防主动 MITM 替换公钥），但能消除"明文过线"。
 */
import forge from 'node-forge'
import api from './client'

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

async function getPubkey(): Promise<PubKeyInfo> {
  if (_pubkeyCache) return _pubkeyCache
  const { data } = await api.get<PubKeyInfo>('/api/v1/auth/pubkey', { silent: true })
  _pubkeyCache = data
  return data
}

function spkiB64ToPem(b64: string): string {
  const lines = (b64.match(/.{1,64}/g) || []).join('\n')
  return `-----BEGIN PUBLIC KEY-----\n${lines}\n-----END PUBLIC KEY-----`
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
  const pub = forge.pki.publicKeyFromPem(spkiB64ToPem(public_key))
  const md = forge.md.sha256.create()
  const ct = pub.encrypt(plain, 'RSA-OAEP', { md, mgf1: { md } })
  return { cipher: forge.util.encode64(ct), key_id }
}

/** 公钥失效（服务端重启 / key_id 不匹配）时清缓存，下次重新获取。 */
export function resetPubkeyCache(): void {
  _pubkeyCache = null
}
