/**
 * node 解析钩子：让 `--experimental-strip-types` 下的 .mts 脚本能 import
 * `frontend/src` 里的 .ts 源码（vite 的别名 + 无扩展名相对路径 node 不认）。
 *
 * 为什么需要：本仓前端没有测试运行器（无 vitest/jest），纯函数测试按既有约定
 * 用 node 的类型剥离直接 import **真实源文件**。src/utils/bankWriteGuard.ts
 * import 了 `element-plus` 与 `@/api/bank`，两者在 node 下都解析不了：
 *   - `@/…`         → vite 别名，需要映射到 <frontend>/src/…
 *   - `./client`    → 无扩展名相对路径，node ESM 严格模式不接受
 *   - `element-plus`→ 变异副本写在仓库外（如 /tmp）时，node_modules 找不到
 *
 * 用法见同目录 *.test.mts 的文件头（跑法抄在 bankWriteGuard.ts 的头部注释里）。
 * 环境变量（都有默认值，只在跑变异副本时才需要）：
 *   FE_ROOT  frontend 根目录，默认按本文件位置推算（scripts/ 的上一级）
 *   FE_SRC   <frontend>/src，默认 FE_ROOT/src
 *   FE_NM    <frontend>/node_modules，默认 FE_ROOT/node_modules
 */
import { existsSync } from 'node:fs'
import { createRequire } from 'node:module'
import { dirname, join, resolve as presolve } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

// scripts/ 的上一级 = frontend/
const HERE = dirname(fileURLToPath(import.meta.url))
const FE_ROOT = process.env.FE_ROOT || join(HERE, '..')
const ROOT = process.env.FE_SRC || join(FE_ROOT, 'src')
const NM = process.env.FE_NM || join(FE_ROOT, 'node_modules')

/** 依次试 原样 / .ts / .tsx / /index.ts，返回 file:// URL 或 null */
function tryExt(base) {
  for (const cand of [base, `${base}.ts`, `${base}.tsx`, `${base}/index.ts`]) {
    if (existsSync(cand)) return pathToFileURL(cand).href
  }
  return null
}

export function resolve(specifier, context, next) {
  // vite 别名 @/x → <frontend>/src/x
  if (specifier.startsWith('@/')) {
    const hit = tryExt(join(ROOT, specifier.slice(2)))
    if (hit) return next(hit, context)
  }
  // 裸 element-plus：源文件在仓库内时 node 自己能解析；变异副本在 /tmp 时不能，
  // 这里按 createRequire 定位包目录再指到 ESM 入口（不写死版本相关路径）
  if (specifier === 'element-plus' && context.parentURL?.startsWith('file:')
      && !context.parentURL.startsWith(pathToFileURL(join(FE_ROOT, '')).href)) {
    try {
      const pkgJson = createRequire(join(FE_ROOT, 'noop.js')).resolve('element-plus/package.json')
      const esm = join(dirname(pkgJson), 'es', 'index.mjs')
      if (existsSync(esm)) return next(pathToFileURL(esm).href, context)
    } catch { /* 落到默认解析 */ }
  }
  // 无扩展名相对路径 ./client → ./client.ts
  if (specifier.startsWith('.') && context.parentURL?.startsWith('file:')) {
    const base = presolve(dirname(fileURLToPath(context.parentURL)), specifier)
    if (!existsSync(base)) {
      const hit = tryExt(base)
      if (hit) return next(hit, context)
    }
  }
  return next(specifier, context)
}
