/**
 * 资源库前端 SHA-256 秒传工具与接线断言（utils/fileSha256.ts + api/assets.ts + AssetLibraryView.vue）。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/asset-instant-upload.test.mts
 */
import { createHash } from 'node:crypto'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

import { computeBytesSha256, computeFileSha256 } from '../src/utils/fileSha256.ts'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string, detail = ''): void {
  if (cond) {
    pass += 1
    console.log(`✓ ${label}`)
  } else {
    fails += 1
    console.error(`✗ ${label}${detail ? `\n    ${detail}` : ''}`)
  }
}

const nodeSha = (buf: Uint8Array): string => createHash('sha256').update(buf).digest('hex')

const samples: Array<[string, Uint8Array]> = [
  ['empty', new Uint8Array(0)],
  ['ascii', new TextEncoder().encode('hello simmock')],
  ['utf8-cjk-emoji', new TextEncoder().encode('资源库秒传 🚀 test')],
  // 跨 16KB 分块且包含 0x80..0xFF 高位字节（防 UTF-8 重编码破坏原始字节）
  ['multi-chunk-binary', Uint8Array.from({ length: 40_000 }, (_, i) => (i * 131 + 17) & 0xff)],
]

for (const [label, bytes] of samples) {
  const expected = nodeSha(bytes)
  const viaWebCrypto = await computeBytesSha256(bytes, true)
  const viaForgeFallback = await computeBytesSha256(bytes, false)
  yes(
    viaWebCrypto === expected,
    `WebCrypto SHA-256 与标准一致：${label}`,
    `expected=${expected} actual=${viaWebCrypto}`,
  )
  yes(
    viaForgeFallback === expected,
    `node-forge 降级 SHA-256 与标准一致：${label}`,
    `expected=${expected} actual=${viaForgeFallback}`,
  )
}

const emptyBlob = new Blob([])
yes((await computeFileSha256(emptyBlob)) === null, '空 Blob 返回 null（安全回退常规上传）')

const nonEmptyBytes = new TextEncoder().encode('instant-upload-blob-payload')
const nonEmptyBlob = new Blob([nonEmptyBytes])
yes(
  (await computeFileSha256(nonEmptyBlob)) === nodeSha(nonEmptyBytes),
  '非空 Blob 计算得到标准小写 64 位 SHA-256',
)

const root = fileURLToPath(new URL('..', import.meta.url))
const apiSrc = readFileSync(`${root}src/api/assets.ts`, 'utf8')
const viewSrc = readFileSync(`${root}src/views/AssetLibraryView.vue`, 'utf8')

yes(
  apiSrc.includes('/assets/instant') && apiSrc.includes('export function instantUploadAsset'),
  'api/assets.ts 导出了 instantUploadAsset 并调用 /assets/instant',
)
yes(
  viewSrc.includes('computeFileSha256') && viewSrc.includes('instantUploadAsset'),
  'AssetLibraryView.vue 已接入 computeFileSha256 + instantUploadAsset 秒传预检',
)
yes(
  viewSrc.includes('if (!matched)') && viewSrc.includes('uploadAssets('),
  'AssetLibraryView.vue 仅在秒传未命中时回退 uploadAssets',
)

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) process.exit(1)
console.log('全部通过')
