/**
 * Task 10 守卫：plan 响应接线（targets 显示 / context_missing / target 回传）。
 *
 * 源码断言：V2 plan 响应类型带 context_missing；0 步分支读 context_missing
 * 推 notice 气泡再转 SSE；send 封装带 target 参数；AssistantMessage 渲染
 * 目标/参考/未用三个徽标键（经 meta.plan_targets 持久化）。
 */
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, join } from 'node:path'

const root = join(dirname(fileURLToPath(import.meta.url)), '..')
const read = (p: string) => readFileSync(join(root, p), 'utf8')

let failed = 0
function yes(cond: boolean, label: string): void {
  console.log(`${cond ? 'PASS' : 'FAIL'}  ${label}`)
  if (!cond) failed++
}

const dock = read('src/components/assistant/AiAssistantDock.vue')
const store = read('src/stores/assistant.ts')
const api = read('src/api/aiAssistant.ts')
const apiV2 = read('src/api/aiAssistantV2.ts')
const msg = read('src/components/assistant/AssistantMessage.vue')

// ---- 1. API 类型：V2 响应 context_missing；stream payload 带 target ----
yes(
  /context_missing\??:/.test(apiV2) || /context_missing/.test(apiV2),
  'planV2Task 响应类型含 context_missing',
)
yes(
  /target_client_id\??:/.test(api),
  'AssistantStreamPayload 含 target_client_id',
)
yes(
  /target_example_id\??:/.test(api),
  'AssistantStreamPayload 含 target_example_id',
)
yes(
  /target_client_id: payload\.target_client_id|target_client_id,/.test(api)
    || /target_client_id/.test(api.match(/body: JSON\.stringify\(\{[\s\S]*?\}\)/)?.[0] ?? ''),
  'streamAssistant body 透传 target_client_id',
)

// ---- 2. dock：0 步分支读 context_missing → notice 气泡 → 转 SSE ----
yes(
  /context_missing/.test(dock),
  'dock 0 步分支读取 context_missing',
)
yes(
  /notice:/.test(dock) || /notice\b/.test(dock),
  'dock 有 notice 气泡通道',
)
yes(
  /contextMissingHint/.test(dock),
  'dock 用 i18n contextMissingHint',
)

// ---- 3. store.send 支持 target 附加参数 ----
yes(
  /send\(\s*text:\s*string,\s*selectedConfigId\?:\s*number\s*\|\s*null,\s*opts\?:/.test(store),
  'store.send 签名带 opts（targetClientId/targetExampleId）',
)
yes(
  /target_client_id/.test(store) && /target_example_id/.test(store),
  'store.send 请求体透传 target 两键',
)

// ---- 4. AssistantMessage：目标/参考/未用徽标（meta.plan_targets） ----
yes(
  /planTargets/.test(msg),
  'AssistantMessage 渲染 message.planTargets 徽标',
)
yes(
  /aiAssistant\.planTarget/.test(msg),
  '徽标 i18n 键 aiAssistant.planTarget',
)
yes(
  /aiAssistant\.planRef/.test(msg),
  '徽标 i18n 键 aiAssistant.planRef',
)
yes(
  /aiAssistant\.planUnused/.test(msg),
  '徽标 i18n 键 aiAssistant.planUnused',
)

console.log(failed === 0 ? '\nALL PASS' : `\n${failed} FAILED`)
process.exit(failed === 0 ? 0 : 1)
