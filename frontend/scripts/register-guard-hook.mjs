/**
 * `--import` 入口：注册本目录的解析钩子。
 *
 * 存在的理由：`--import` 只接受一个 URL/路径，而钩子注册写在 data: URL 里时
 * **无法再解析相对路径**（ERR_UNSUPPORTED_RESOLVE_REQUEST）。所以这里用
 * import.meta.url 定位同目录的钩子文件，跑法就能写成一句干净的命令：
 *
 *   cd frontend && node --experimental-strip-types \
 *     --import ./scripts/register-guard-hook.mjs \
 *     scripts/bank-write-guard.placeholder.test.mts
 */
import { register } from 'node:module'

register(new URL('./bank-write-guard-alias-hook.mjs', import.meta.url))
