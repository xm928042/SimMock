/**
 * AI 助手上下文托盘——默认空 + 实体条目（Task 5 守卫）。
 *
 * 读 dock 源码断言新契约：items 默认空、菜单只列当前可加实体、
 * 路由 watcher 不再自动改写条目、切项目清空。与 ai-assistant-dock.test.mts
 * 同风格（源码断言，非组件挂载——托盘交互由 Playwright 侧覆盖）。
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
const storeSrc = read('src/stores/assistant.ts')
const apiSrc = read('src/api/aiAssistant.ts')
const pageCtx = read('src/utils/assistantPageContext.ts')

// ---- 1. 类型契约：AssistantContext 有 items、顶层 page/overlay 删除 ----
yes(
  /items:\s*AssistantContextItem\[\]/.test(apiSrc),
  'AssistantContext 含 items: AssistantContextItem[]',
)
yes(
  /export interface AssistantContextItem\s*\{/.test(apiSrc)
    && /client_id:\s*string/.test(apiSrc)
    && /kind:\s*'api'\s*\|\s*'page'\s*\|\s*'overlay'/.test(apiSrc),
  'AssistantContextItem 形状（client_id/kind/id/key/label）',
)
// 顶层 page/overlay 键从发送契约删除（Task 6 后端白名单同步）。
// 锚点必须带 `\b` 且取 AssistantContext 之后第一个 `}`：不带词边界会先命中
// AssistantContextItem（前缀重叠），切错块 →「0 处命中」与「真没问题」同输出。
const ctxStart = apiSrc.search(/\bexport interface AssistantContext\s*\{/)
const ctxBlock = apiSrc.slice(ctxStart, apiSrc.indexOf('}', ctxStart))
yes(
  !/\bpage\??:/.test(ctxBlock) && !/\boverlay\??:/.test(ctxBlock),
  'AssistantContext 顶层不再有 page/overlay 键',
)

// ---- 2. items 初始为空；client_id 生成器存在 ----
yes(
  /const contextItems\s*=\s*ref<[^>]*>\(\[\]\)/.test(dock)
    || /contextItems\s*=\s*ref.*\[\]/.test(dock),
  '托盘条目初始为空数组',
)
yes(
  /nextClientId|_clientIdSeq|clientIdSeq/.test(dock),
  'client_id 生成器存在（会话内唯一）',
)

// ---- 3. 路由 watcher 不再自动附页/重置条目 ----
// 旧行为：fullPath watcher 里 selectedPageKey.value = pageKeyForRoute(...)
// 新契约：切页不自动增删 items（用户显式添加才进托盘）；唯一允许的条目
// 写入是「切项目清空」（清空分支有 guard 条件与 toast，另一断言覆盖）。
// 提取锚点：watch( 后允许换行缩进；终止于独立一行的 `)`（本文件该 watcher
// 以 `,\n)` 结尾，无尾逗号——终止符用 `\n\)` 即可，勿写成 `\n\),`）。
const fullPathWatcher = dock.match(
  /watch\(\s*\(\)\s*=>\s*route\.fullPath,([\s\S]*?)\n\)/,
)?.[1] ?? ''

yes(
  fullPathWatcher.length > 0
    && !/selectedPageKey\.value\s*=/.test(fullPathWatcher)
    && !/selectedOverlayKey\.value\s*=/.test(fullPathWatcher),
  '路由 fullPath watcher 不自动附 page/overlay（切页不改写条目）',
)
yes(
  fullPathWatcher.length > 0
    && /if\s*\([\s\S]*contextItems\.value\.length[\s\S]*\)\s*\{[\s\S]*contextItems\.value\s*=\s*\[\]/.test(fullPathWatcher),
  'watcher 里的条目清空只出现在切项目守卫分支内',
)

// ---- 4. 旧的 overlay 自动附加 watcher 删除 ----
yes(
  !/watch\(activeOverlayKey,\s*\(key\)\s*=>\s*\{\s*selectedOverlayKey\.value\s*=\s*key/.test(dock),
  '浮层开合不再自动改写托盘（旧 overlay watcher 已删）',
)

// ---- 5. 切项目清空 + toast ----
yes(
  /contextItems\.value\s*=\s*\[\]/.test(dock) || /contextItems\.value\.length\s*=\s*0/.test(dock),
  '存在清空条目的语句',
)
yes(
  /contextClearedByProjectSwitch/.test(dock) || /contextClearedByProjectSwitch/.test(storeSrc),
  '切项目清空提示的 i18n 键被引用',
)

// ---- 6. 菜单只列当前可加实体；已加条目打勾且禁用 ----
yes(
  /currentApiOption/.test(dock),
  '菜单含「当前接口」实体选项（method+path 标签来源）',
)
yes(
  /:disabled="isApiAdded\(currentApiOption\.id\)"/.test(dock)
    && /:disabled="isItemAdded\('page', key\)"/.test(dock)
    && /:disabled="isItemAdded\('overlay', activeOverlayKey\)"/.test(dock),
  '已加条目在菜单中禁用（api/page/overlay 三处）',
)

// ---- 7. 标签常量保留（托盘展示用）但顶层发送已删 ----
yes(
  /PAGE_LABEL_KEYS/.test(dock) && /OVERLAY_LABEL_KEYS/.test(dock),
  'PAGE_LABEL_KEYS/OVERLAY_LABEL_KEYS 仍被托盘引用（标签展示）',
)
yes(
  /PAGE_LABEL_KEYS/.test(pageCtx) && /OVERLAY_LABEL_KEYS/.test(pageCtx),
  'assistantPageContext.ts 两张标签表保留（守卫对账依赖）',
)

// ---- 8. currentContext 产新结构（items 注入 + route/project_id 照旧） ----
yes(
  /function currentContext\(\)[\s\S]*?items:/.test(dock),
  'currentContext() 产 items 字段',
)
yes(
  /function currentContext\(\)[\s\S]*?route:\s*route\.path/.test(dock)
    && /function currentContext\(\)[\s\S]*?project_id:/.test(dock),
  'currentContext() 保留 route 与 project_id 发送',
)

if (failed) {
  console.error(`\n${failed} 项失败`)
  process.exit(1)
}
console.log('\n全部通过')
