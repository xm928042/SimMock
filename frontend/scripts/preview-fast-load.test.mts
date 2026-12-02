/**
 * 响应模板快速预览守卫（2026-11-24）：
 *
 * 1. 不依赖 request/path/path_params 的模板在首次打开/切例时以 0ms 并发起跑
 *    /preview + /validate，不被 400ms 防抖与串行 last-request 拖慢到 ~1s；
 * 2. 依赖 request 的模板在 last-request 返回后以 0ms 立即触发预览（不再额外等 400ms），
 *    同时在途未回前保留等待态以防闪烁「变量未定义」；
 * 3. 打字编辑（onResponseBodyChange）仍保留默认 400ms 防抖；
 * 4. listFunctions() 使用模块级 Promise 缓存去重（单会话只请求一次），失败时自动逐出以便重试；
 * 5. TemplateEditor 并发加载 folding 与 suggest contribution。
 */
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { bodyOf, stripComments } from './guard-source.mts'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

const root = fileURLToPath(new URL('..', import.meta.url))
const read = (p: string) => readFileSync(`${root}${p}`, 'utf8')

const example = stripComments(read('src/components/workbench/ExampleEditor.vue'))
const templateApi = stripComments(read('src/api/template.ts'))
const templateEditor = stripComments(read('src/components/workbench/TemplateEditor.vue'))

const scheduleFn = bodyOf(example, 'function schedulePreview(')
const loadLastFn = bodyOf(example, 'async function loadLastCallContext(')
const runPreviewFn = bodyOf(example, 'async function runPreview(')
const bodyChangeFn = bodyOf(example, 'function onResponseBodyChange(')
const listFnsBody = bodyOf(templateApi, 'export function listFunctions(')

console.log('\n== ExampleEditor 首屏快速预览与 request 门控 ==')
yes(/delayMs\s*=\s*400/.test(example) && /setTimeout\([\s\S]*?delayMs\s*\)/.test(scheduleFn),
  'schedulePreview 支持 0ms 立即调度并保留默认 400ms 打字防抖')
yes(/templateNeedsRequestContext\(/.test(runPreviewFn) && /lastCallLoading\.value\s*&&\s*templateNeedsRequestContext\(/.test(runPreviewFn),
  'runPreview 仅在模板依赖 request 上下文时才因 lastCallLoading 挂起')
yes(/if \(abortExisting \|\| needsReqCtx\)/.test(loadLastFn)
  && /if \(needsReqCtx && previewTimer\)/.test(loadLastFn)
  && /schedulePreview\(0\)/.test(loadLastFn),
  'loadLastCallContext 不再盲目打断非 request 预览，且收尾以 0ms 立即调度')
yes(/schedulePreview\(\)/.test(bodyChangeFn),
  'onResponseBodyChange 打字编辑仍保留 400ms 防抖')
yes(/schedulePreview\(0\)/.test(bodyOf(example, 'function onFormatChange(')),
  '切格式等非打字触发走 0ms 调度')

console.log('\n== /template/functions 缓存去重 & Monaco contrib 并发加载 ==')
yes(/const _functionsCache = new Map</.test(templateApi)
  && /_functionsCache\.get\(key\)/.test(listFnsBody)
  && /_functionsCache\.delete\(key\)/.test(listFnsBody)
  && /_functionsCache\.set\(key,\s*pending\)/.test(listFnsBody),
  'listFunctions 使用模块级 Promise 缓存并在异常时清理槽位允许重试')
yes(/await Promise\.all\(\[foldingReady,\s*suggestReady,\s*hoverReady\]\)/.test(templateEditor),
  'TemplateEditor 并发加载 folding、suggest 与 hover contribution')

console.log('\n== Monaco ITextModel LRU 池 & last-request 预拉 & 工作台空闲预加载 ==')
const { createMonacoModelPool } = await import('../src/utils/monacoModelPool.ts')
{
  const disposed: string[] = []
  let seq = 0
  const makeModel = (val: string, lang: string) => {
    const id = `m-${++seq}`
    let isDisposed = false
    return {
      id,
      getValue: () => val,
      getLanguageId: () => lang,
      isDisposed: () => isDisposed,
      dispose: () => {
        if (!isDisposed) {
          isDisposed = true
          disposed.push(id)
        }
      },
    }
  }
  const pool = createMonacoModelPool<ReturnType<typeof makeModel>, { top: number }>(3)
  const a1 = pool.acquire('k1', 'v1', 'simmock-template', makeModel)
  yes(!a1.reused && a1.pooled, '首次 acquire 未命中池且标记为 pooled')
  pool.release('k1', a1.model, { top: 42 })

  const a2 = pool.acquire('k2', 'v2', 'simmock-template', makeModel)
  pool.release('k2', a2.model, { top: 10 })

  // 再次访问 k1 刷新 MRU 顺序并恢复 viewState
  const a1Again = pool.acquire('k1', 'v1', 'simmock-template', makeModel)
  yes(a1Again.reused && a1Again.model === a1.model && a1Again.viewState?.top === 42,
    '相同内容命中 LRU 复用同一 ITextModel 并恢复 viewState')
  pool.release('k1', a1Again.model, { top: 88 })

  const a3 = pool.acquire('k3', 'v3', 'simmock-template', makeModel)
  pool.release('k3', a3.model, null)
  yes(pool.stats().size === 3 && disposed.length === 0, '未超上限 3 时不淘汰模型')

  // 超限第 4 个：最旧的 k2 应被淘汰并 dispose（k1 因刚访问已刷新为 MRU）
  const a4 = pool.acquire('k4', 'v4', 'simmock-template', makeModel)
  yes(pool.stats().size === 3 && !pool.stats().keys.includes('k2') && disposed.includes(a2.model.id),
    '超过上限后淘汰最旧未 pinned 模型并调用 dispose()')

  // 仍在挂载中（pinned > 0）的 k4 不会被超限淘汰
  const a5 = pool.acquire('k5', 'v5', 'simmock-template', makeModel)
  yes(pool.stats().keys.includes('k4') && disposed.includes(a1.model.id),
    'pinned > 0 的当前模型不受淘汰影响，转而淘汰下一个最旧模型')
  pool.release('k5', a5.model, null)
  pool.release('k4', a4.model, null)

  // 同 key 内容变更（如放弃草稿重进）：旧模型立即 dispose 并新建
  const a4Changed = pool.acquire('k4', 'v4-fresh', 'simmock-template', makeModel)
  yes(!a4Changed.reused && disposed.includes(a4.model.id),
    '同 key 内容变化时销毁旧模型防 Ctrl+Z 复活已放弃草稿')

  // clear() 时保留 pinned 模型并在后续 release 时释放，其余立即释放
  pool.clear()
  yes(pool.stats().size === 0 && !a4Changed.model.isDisposed(),
    'clear() 立即清空池并暂不强杀仍 pinned 的在用模型')
  pool.release('k4', a4Changed.model, null)
  yes(a4Changed.model.isDisposed(), 'pinned 模型在 clear() 后归还时自动释放')
}

const apiDetail = stripComments(read('src/views/ApiDetailView.vue'))
const workbenchView = stripComments(read('src/views/WorkbenchView.vue'))
yes(!/:key="currentExample\.id"/.test(apiDetail),
  'ApiDetailView 移除示例级 :key="currentExample.id"，切示例保活 Monaco 实例')
yes(/editor\.setModel\(null\)[\s\S]{0,160}?sharedTemplateModelPool\.release\(/.test(templateEditor),
  'TemplateEditor 卸载时先 setModel(null) 再 release 回池，防 editor.dispose() 销毁池中模型')
yes(/editor\.setModel\(acquired\.model\)/.test(templateEditor),
  'TemplateEditor 切 modelKey 走 editor.setModel() 切换模型')
yes(/isStrictMember\.value === true[\s\S]{0,80}?prefetchLastRequestContext\(/.test(apiDetail),
  'ApiDetailView 仅在 isStrictMember === true 时并发预拉 last-request')
yes(/preloadMonacoModules\(\)/.test(workbenchView),
  'WorkbenchView 挂载后空闲预加载 Monaco 模块')

console.log('\n== 跨接口复用 Monaco + SWR 接口/预览内存缓存与隔离 ==')
const authStoreSrc = stripComments(read('src/stores/auth.ts'))
const {
  createApiDetailCache,
  createPreviewResultCache,
  buildPreviewCacheKey,
} = await import('../src/utils/apiDetailCache.ts')

{
  // 1) ApiDetailCache LRU / TTL / 克隆隔离 / 项目与接口维度失效
  const detailCache = createApiDetailCache<{ id: number; name: string }, { id: number; body: string }>(2, 1000)
  detailCache.set(10, 100, { api: { id: 100, name: 'a' }, examples: [{ id: 1, body: 'v1' }] }, 100)
  detailCache.set(10, 200, { api: { id: 200, name: 'b' }, examples: [{ id: 2, body: 'v2' }] }, 100)
  // 读取 10:100 刷新 MRU，再写入 10:300 应淘汰最旧的 10:200
  const hit100 = detailCache.get(10, 100, 200)
  yes(hit100?.api.name === 'a' && hit100.examples[0].body === 'v1', 'ApiDetailCache 命中并读取缓存数据')
  // 克隆隔离：修改返回值不能污染缓存内部副本
  if (hit100) {
    hit100.api.name = 'mutated'
    hit100.examples[0].body = 'mutated'
  }
  const hit100Clean = detailCache.get(10, 100, 300)
  yes(hit100Clean?.api.name === 'a' && hit100Clean.examples[0].body === 'v1',
    'ApiDetailCache 返回深克隆副本，外部修改不污染缓存')

  detailCache.set(10, 300, { api: { id: 300, name: 'c' }, examples: [] }, 400)
  yes(detailCache.get(10, 200, 500) === null && detailCache.get(10, 100, 500) !== null,
    'ApiDetailCache 超上限按 LRU 淘汰最久未访问项')
  // TTL 过期后视为 miss 并清理
  yes(detailCache.get(10, 100, 1600) === null, 'ApiDetailCache 超过 TTL 后自动失效')

  // 跨项目隔离与按项目/按接口精准失效
  detailCache.set(10, 100, { api: { id: 100, name: 'p10' }, examples: [] }, 2000)
  detailCache.set(20, 100, { api: { id: 100, name: 'p20' }, examples: [] }, 2000)
  detailCache.invalidateProject(10)
  yes(detailCache.get(10, 100, 2001) === null && detailCache.get(20, 100, 2001)?.api.name === 'p20',
    'ApiDetailCache 按 projectId:apiId 隔离，invalidateProject 不误伤其它项目')
  detailCache.invalidateApi(100)
  yes(detailCache.stats().size === 0, 'ApiDetailCache invalidateApi 精准清理对应接口')

  // 2) PreviewResultCache 键确定性（headers 顺序无关、正文变更必 miss）与定向失效
  const kOrderA = buildPreviewCacheKey({
    projectId: 10,
    apiId: 568,
    exampleId: 1028,
    format: 'json',
    responseBody: '{"ok":1}',
    responseHeaders: { 'X-B': '2', 'X-A': '1' },
  })
  const kOrderB = buildPreviewCacheKey({
    projectId: 10,
    apiId: 568,
    exampleId: 1028,
    format: 'json',
    responseBody: '{"ok":1}',
    responseHeaders: { 'X-A': '1', 'X-B': '2' },
  })
  const kBodyChanged = buildPreviewCacheKey({
    projectId: 10,
    apiId: 568,
    exampleId: 1028,
    format: 'json',
    responseBody: '{"ok":2}',
    responseHeaders: { 'X-A': '1', 'X-B': '2' },
  })
  yes(kOrderA === kOrderB && kOrderA !== kBodyChanged,
    'buildPreviewCacheKey 对 header 键序稳定且对正文变更敏感')

  const previewCache = createPreviewResultCache<{ ok: boolean; output: string }, { code: string }>(2, 1000)
  previewCache.set(kOrderA, { preview: { ok: true, output: 'out1' }, issues: [] }, { projectId: 10, apiId: 568, exampleId: 1028 }, 100)
  previewCache.set('k2', { preview: { ok: true, output: 'out2' }, issues: [] }, { projectId: 10, apiId: 569, exampleId: 990 }, 100)
  previewCache.invalidateExample(1028)
  yes(previewCache.get(kOrderA, 150) === null && previewCache.get('k2', 150)?.preview.output === 'out2',
    'PreviewResultCache invalidateExample 精准失效单条示例')
  previewCache.clear()
  yes(previewCache.stats().size === 0, 'PreviewResultCache clear 清空全部条目')
}

const dirTreeSrc = stripComments(read('src/components/workbench/DirectoryTree.vue'))
yes(/const workbenchChildKey = computed\(/.test(workbenchView)
  && /<router-view\s+:key="workbenchChildKey"/.test(workbenchView)
  && /`workbench-api:\$\{String\(route\.params\.id \?\? ''\)\}`/.test(workbenchView)
  && /onBankVarsInvalidated\(/.test(workbenchView),
  'WorkbenchView 同项目 workbench-api 复用 ApiDetailView 与 Monaco，跨项目按 id 重建并订阅变量失效')
yes(/v-loading="showLoadingMask"/.test(apiDetail)
  && /loading\.value = true/.test(apiDetail)
  && /const isApiSyncPending = computed\(\(\) => loading\.value && examplesForApiId\.value !== apiId\.value\)/.test(apiDetail)
  && /if \(updated\.api_id !== apiId\.value \|\| examplesForApiId\.value !== apiId\.value\) return/.test(apiDetail)
  && /if \(examplesForApiId\.value !== id\) return/.test(apiDetail)
  && /sharedApiDetailCache\.get\(/.test(apiDetail)
  && /sharedApiDetailCache\.set\(/.test(apiDetail),
  'ApiDetailView 使用 120ms 延迟遮罩、isApiSyncPending 写保护、writeSelection 防跨接口串写并接入 SWR 缓存')
yes(/next\.api_id === prev\?\.api_id[\s\S]{0,260}?resetRequestCtxToApi\(\)/.test(example)
  && /syncFormatFromHeaders\(next\.id !== prev\?\.id\)/.test(example)
  && /stepTestResults\.value = \{ pre: \[\], post: \[\] \}/.test(example)
  && /const capturedCacheKey = currentPreviewCacheKey\(\)/.test(example)
  && /previewData\.ok === true/.test(example)
  && /sharedPreviewCache\.set\(/.test(example),
  'ExampleEditor 跨接口重置 requestCtx/format/steps、await 前捕获预览缓存键且仅缓存 ok 结果')
yes(/invalidateApiDetailCache\(node\.id\)/.test(dirTreeSrc)
  && /invalidatePreviewCacheForApi\(node\.id\)/.test(dirTreeSrc)
  && /invalidateProjectApiDetailCache\(props\.projectId\)/.test(dirTreeSrc),
  'DirectoryTree 改名/删接口/删目录/批量删除后失效对应 SWR 缓存')

const apiWatchStmt = 'watch(apiId, load, { immediate: true })'
const apiWatchPos = apiDetail.indexOf(apiWatchStmt)
const apiScriptEnd = apiDetail.indexOf('</script>')
const requiredDeclsBeforeWatch = [
  'const examplesForApiId',
  'let loadingMaskTimer',
  'let savedBasicSnapshot',
  'const assistantRefreshSeq',
  'const prevMatchType',
  'const stubCtxMenu =',
  'const stubListCtxMenu =',
  'close: closeStubCtxMenu',
  'close: closeStubListCtxMenu',
  'const dragFromIdx',
  'const dragOverId',
]
yes(
  apiWatchPos > 0
    && apiScriptEnd > apiWatchPos
    && !apiDetail.slice(apiWatchPos + apiWatchStmt.length, apiScriptEnd).trim()
    && requiredDeclsBeforeWatch.every((decl) => {
      const pos = apiDetail.indexOf(decl)
      return pos > 0 && apiWatchPos > pos
    }),
  'ApiDetailView watch(apiId, load, { immediate: true }) 位于 <script setup> 末尾且晚于全部同步状态声明（防刷新 TDZ）')
yes(/clearApiDetailCache\(\)/.test(authStoreSrc)
  && /clearPreviewResultCache\(\)/.test(authStoreSrc),
  'auth.logout 清理接口详情与预览内存缓存')

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) process.exit(1)
console.log('全部通过')
