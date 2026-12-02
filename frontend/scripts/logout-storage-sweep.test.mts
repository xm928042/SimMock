/**
 * 换号残留守卫（2026-11-13 用户实测：A 账号看过 API 112 → 退出换 B 账号登录，
 * 侧栏「工作台」还原出 A 留下的 apiId → 404 → 黄 toast「上次看的接口已不存在」
 * + 红 toast「API 112 不存在」双弹）。
 *
 * 根因与裁决（用户选「清所有 simmock 前缀键」）：
 *
 *   缺陷 A（主因）：logout / 401 拦截 / AI 流式 401 三个换号入口都只清 token，
 *   `simmock.workbench.sel.*`、`simmock.rail.lastProject` 等 UI 状态键跨账号存活。
 *   → 三个入口必须统一走一个「清 UI 状态」函数（无参 = 全量前缀）；且旧代
 *   token 键 `mockplant:token` 不带 simmock 前缀，迁移逻辑（auth.loadToken）
 *   会把旧 token 捞回来冒充登录态，所以它也必须清。
 *   登录入口（setToken）只清「导航记忆」——语言/记住用户名是设备级偏好，
 *   同账号重登不该丢（2026-11-13 审计 P1-1）。
 *
 *   缺陷 B（红 toast 的直接原因）：ApiDetailView.load 的 Promise.all 里
 *   getApi 传了 silent=true，listExamples 没传 —— examples 404 时 axios
 *   拦截器照样弹「API 112 不存在」。且 catch 里 clearSelection(form.project_id)
 *   清了个寂寞（form.project_id 只在 load 成功后才被填，失败时是 undefined）。
 *
 * 为什么用「行为断言（真 localStorage stub）+ 源码形状断言」两层：
 *   行为断言钉清理函数的语义（前缀过滤、两个 storage、受限存储容错、
 *   非 simmock 键不误伤）；源码形状断言钉四个入口**调在正确的位置、
 *   正确的参数、正确的顺序** —— store 本体依赖 Pinia/axios 运行时，
 *   node 里 activate 不了（同 code-theme-store.test.mts 的取舍）。
 *
 * ⚠️ 2026-11-13 审计 P1-2：源码断言曾只查函数名存在，三种回归能带着绿
 *   回来（传窄前缀 / 调用移出 401 分支 / setToken 里清晚一步把新 token 删了）。
 *   现在一律块级截取（brace 匹配）+ 无参/带常量参数 + 先后顺序断言。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/logout-storage-sweep.test.mts
 */
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string, detail = ''): void {
  if (cond) { pass += 1; console.log(`✓ ${label}`) }
  else { fails += 1; console.error(`✗ ${label}${detail ? `\n    ${detail}` : ''}`) }
}

const read = (p: string): string =>
  readFileSync(new URL(`../src/${p}`, import.meta.url), 'utf8')

/**
 * 从 `from` 之后第一个 `{` 起做 brace 匹配，返回整段块（含花括号）。
 * 跳过单/双/模板字符串与行/块注释里的括号 —— 否则 `'login?reason=...'`
 * 或注释里的 `{` 会让截取提前结束。
 */
function blockAfter(src: string, from: number): string {
  const open = src.indexOf('{', from)
  if (open < 0) return ''
  let depth = 0
  let mode: 'code' | 'single' | 'double' | 'template' | 'line' | 'block' = 'code'
  for (let i = open; i < src.length; i++) {
    const c = src[i]
    const n = src[i + 1]
    if (mode === 'code') {
      if (c === "'") mode = 'single'
      else if (c === '"') mode = 'double'
      else if (c === '`') mode = 'template'
      else if (c === '/' && n === '/') { mode = 'line'; i++ }
      else if (c === '/' && n === '*') { mode = 'block'; i++ }
      else if (c === '{') depth++
      else if (c === '}') { depth--; if (depth === 0) return src.slice(open, i + 1) }
    } else if (mode === 'single') {
      if (c === '\\') i++
      else if (c === "'") mode = 'code'
    } else if (mode === 'double') {
      if (c === '\\') i++
      else if (c === '"') mode = 'code'
    } else if (mode === 'template') {
      if (c === '\\') i++
      else if (c === '`') mode = 'code'
    } else if (mode === 'line') {
      if (c === '\n') mode = 'code'
    } else if (mode === 'block') {
      if (c === '*' && n === '/') { mode = 'code'; i++ }
    }
  }
  return ''
}

function blockFrom(src: string, marker: string): string {
  const at = src.indexOf(marker)
  if (at < 0) return ''
  return blockAfter(src, at + marker.length)
}

/**
 * 截取「第 n 个 marker 起的块中、真正包含 mustContain 的那一个」。
 * 文件里 `} catch (e) {` 有多处，indexOf 只取第一个会审到别的 catch
 * （2026-11-13 首跑实测：断言审的是更早的 catch 块，绿得没有意义）。
 */
function blockContaining(src: string, marker: string, mustContain: string): string {
  let at = -1
  while ((at = src.indexOf(marker, at + 1)) >= 0) {
    const block = blockAfter(src, at + marker.length)
    if (block.includes(mustContain)) return block
    if (!block) break
    at += block.length
  }
  return ''
}

/* ============ 1) 清理函数：行为断言（stub localStorage + sessionStorage） ============ */
function memStorage() {
  const store = new Map<string, string>()
  return {
    store,
    api: {
      getItem: (k: string) => store.get(k) ?? null,
      setItem: (k: string, v: string) => void store.set(k, String(v)),
      removeItem: (k: string) => void store.delete(k),
      key: (i: number) => [...store.keys()][i] ?? null,
      get length() { return store.size },
      clear: () => store.clear(),
    },
  }
}

{
  // Node 24 无原生两个 storage；auth.ts 顶层只在函数体内访问它们，
  // 所以这里先 stub 再 import 是安全的。
  const ls = memStorage()
  const ss = memStorage()
  const store = ls.store
  Object.defineProperty(globalThis, 'localStorage', { value: ls.api, configurable: true })
  Object.defineProperty(globalThis, 'sessionStorage', { value: ss.api, configurable: true })

  const mod = await import('../src/utils/logoutSweep.ts')
  const sweep = mod.sweepUiStateForLogout as (prefixes?: string[]) => string[]
  const has = (k: string) => store.has(k)
  const hasSs = (k: string) => ss.store.has(k)

  /* --- 1a) 登出全量口径（真实键面，2026-11-13 全仓 grep 盘点） --- */
  store.set('simmock.workbench.sel.14', '{"apiId":112,"exampleId":9}')
  store.set('simmock.workbench.sel.3', '{"apiId":7,"exampleId":null}')
  store.set('simmock.rail.lastProject', '14')
  store.set('simmock.rail.collapsed.v2', '1')
  store.set('simmock.rail.hover-peek.v2', '1')
  store.set('simmock:token', 'tok-a')
  store.set('simmock:lang', 'zh-CN')
  store.set('simmock:cred', '{"username":"a"}')
  store.set('simmock:seg-stub-on', '1')
  // 两个真实住在 sessionStorage 的键（ExampleEditor 日志回放槽 / 助手带问槽）
  ss.store.set('simmock:replay', '{"exampleId":1}')
  ss.store.set('simmock:ai-ask', '{"question":"q"}')
  ss.store.set('simmock:token', 'tok-a-sess')
  store.set('mockplant:token', 'old-a')          // V1 旧 token，不带 simmock 前缀
  store.set('mp.codeTheme', 'dark')              // 非账号 UI 状态（前缀不同）
  store.set('unrelated.app', 'keep-me')          // 同源第三方键，不得误伤
  ss.store.set('unrelated.ss', 'keep-me-too')    // sessionStorage 的非目标键同样不得误伤

  const expected = [
    'simmock.workbench.sel.14', 'simmock.workbench.sel.3', 'simmock.rail.lastProject',
    'simmock.rail.collapsed.v2', 'simmock.rail.hover-peek.v2',
    'simmock:token', 'simmock:lang', 'simmock:cred', 'simmock:seg-stub-on',
    'simmock:replay', 'simmock:ai-ask', 'simmock:token', 'mockplant:token',
  ].sort()

  const removed = sweep()   // 真实调用方不带参数（走默认前缀），测试同口径
  yes(!has('simmock.workbench.sel.14') && !has('simmock.workbench.sel.3'),
    'workbench.sel.* 两个项目键都清了')
  yes(!has('simmock.rail.lastProject'), 'rail.lastProject 清了')
  yes(!has('simmock.rail.collapsed.v2') && !has('simmock.rail.hover-peek.v2'),
    'rail 折叠/悬停态清了')
  yes(!has('simmock:token') && !has('mockplant:token') && !hasSs('simmock:token'),
    '新旧两代 token 键都清了（三个落地位置；mockplant:token 漏清会被 loadToken 迁移捞回）')
  yes(!has('simmock:lang') && !has('simmock:cred') && !has('simmock:seg-stub-on'),
    'localStorage 其余 simmock 键全清（裁决：清所有 simmock 前缀）')
  yes(!hasSs('simmock:replay') && !hasSs('simmock:ai-ask'),
    'sessionStorage 的 simmock 键也清（日志回放槽 / 助手带问槽）')
  yes(has('mp.codeTheme') && hasSs('unrelated.ss'),
    '非清理前缀键两个 storage 都保留（mp.codeTheme / unrelated.ss）')
  yes(has('unrelated.app'), '非清理前缀的第三方键不误伤')
  yes([...removed].sort().join('|') === expected.join('|'),
    '返回被删键名列表与预期键面完全一致（跨两个 storage，钉死具体键而非只数个数）',
    `实际：${[...removed].sort().join(', ')}`)

  // 幂等 + 默认前缀齐全（漏 mockplant: 会被 loadToken 迁移捞回旧 token）
  yes(sweep().length === 0, '重复跑幂等（空删返回空列表）')
  const DEFAULT_PREFIXES = mod.LOGOUT_SWEEP_PREFIXES as string[]
  for (const p of ['simmock.', 'simmock:', 'mockplant:']) {
    yes(DEFAULT_PREFIXES.includes(p), `默认前缀含 '${p}'`)
  }

  /* --- 1b) 登录口径：只清导航记忆，语言/记住用户名/token 保留（审计 P1-1） --- */
  store.set('simmock.workbench.sel.14', '{"apiId":112,"exampleId":null}')
  store.set('simmock.rail.lastProject', '14')
  store.set('simmock.rail.collapsed.v2', '1')
  store.set('simmock:token', 'tok-b')
  store.set('simmock:lang', 'en')
  store.set('simmock:cred', '{"username":"b"}')
  // 「试一试」历史含请求头/请求体/响应体（可能带 Authorization），属账号数据。
  // 无登出换号（remember=false 关浏览器）必须清，否则 B 能看到 A 的请求（审计 P1-2）
  store.set('simmock:try-history:http://localhost:8000/api/orders', '[{"headers":{"Authorization":"Bearer A-SECRET"}}]')
  ss.store.set('simmock:token', 'tok-b-sess')

  const navRemoved = sweep(mod.LOGIN_NAV_SWEEP_PREFIXES as string[])
  yes(!has('simmock.workbench.sel.14') && !has('simmock.rail.lastProject')
      && !has('simmock:try-history:http://localhost:8000/api/orders'),
    '登录口径清掉导航记忆（上次看的接口 / 最后项目 / 试一试历史）')
  yes(has('simmock.rail.collapsed.v2') && has('simmock:lang') && has('simmock:cred')
      && has('simmock:token') && hasSs('simmock:token'),
    '登录口径保留语言/记住用户名/token/纯 UI 偏好（审计 P1-1：同账号重登不丢）',
    `仍残留检查：lang=${has('simmock:lang')} cred=${has('simmock:cred')}`)
  yes(navRemoved.length === 3, '登录口径只删 3 个账号数据键', `实际 ${navRemoved.length} 个`)

  /* --- 1b-2) 单键删除失败不拖累其余键（审计 P2-1 补行为测试） --- */
  {
    const bad = memStorage()
    const rawRemove = bad.api.removeItem
    bad.api.removeItem = (k: string) => {
      if (k === 'simmock.bad') throw new Error('removeItem blocked')
      rawRemove(k)
    }
    const other = memStorage()
    Object.defineProperty(globalThis, 'localStorage', { value: bad.api, configurable: true })
    Object.defineProperty(globalThis, 'sessionStorage', { value: other.api, configurable: true })
    bad.store.set('simmock.bad', 'x')
    bad.store.set('simmock.good', 'y')
    let threw = false
    let out: string[] = []
    try { out = sweep() } catch { threw = true }
    yes(!threw && !bad.store.has('simmock.good'),
      '单键 removeItem 抛错时继续清其余键（内层 try 不能省）')
    yes(out.includes('simmock.good') && !out.includes('simmock.bad'),
      '删除失败的键不冒充已删（返回列表只含真删的）')
    // 恢复给 1c 用
    Object.defineProperty(globalThis, 'localStorage', { value: ls.api, configurable: true })
    Object.defineProperty(globalThis, 'sessionStorage', { value: ss.api, configurable: true })
  }

  /* --- 1c) 受限存储容错（审计 P0-1：getter 本身抛 SecurityError） --- */
  {
    // 两个 getter 都抛：sweep 不得抛出（否则 setToken 会让登录失败、401 不跳转）
    const throwing = {
      get() { throw new Error('SecurityError: access denied') },
      configurable: true,
    }
    Object.defineProperty(globalThis, 'localStorage', throwing)
    Object.defineProperty(globalThis, 'sessionStorage', throwing)
    let threw = false
    let out: string[] = []
    try { out = sweep() } catch { threw = true }
    yes(!threw, '两个 storage getter 都抛错时不抛异常（P0-1）',
      '旧实现在 try 外取 getter，会把登录/401 跳转整条打断')
    yes(Array.isArray(out) && out.length === 0, '受限存储下返回空列表')

    // 只有 localStorage getter 抛：sessionStorage 仍必须被清
    Object.defineProperty(globalThis, 'localStorage', throwing)
    Object.defineProperty(globalThis, 'sessionStorage', { value: ss.api, configurable: true })
    ss.store.set('simmock:token', 'tok-c-sess')
    const out2 = sweep()
    yes(!threw && !hasSs('simmock:token') && out2.includes('simmock:token'),
      '单侧 storage 不可用时另一侧照常清理（P0-1 的另一半）')
  }
}

/* ============ 2) 四个入口：调在正确位置、正确参数、正确顺序（块级源码断言） ============ */
{
  const auth = read('stores/auth.ts')
  yes(/import\s*\{[\s\S]{0,120}?sweepUiStateForLogout[\s\S]{0,120}?\}\s*from\s*'@\/utils\/logoutSweep'/.test(auth),
    'auth.ts 导入 sweepUiStateForLogout')

  const logoutBlock = blockFrom(auth, 'function logout()')
  yes(logoutBlock.length > 0, '能截取 logout() 函数体')
  // 行锚定的语句形态：注释/字符串里出现同名文本不算调用（审计 P2-1 假绿）
  yes(/^\s*sweepUiStateForLogout\(\)\s*;?\s*$/m.test(logoutBlock),
    'logout() 以无参（全量前缀）调用清理',
    '传自定义窄前缀会让 UI 键重新漏掉（审计 P1-2 变异）')
  const logoutSweepAt = logoutBlock.search(/^\s*sweepUiStateForLogout\(\)/m)
  const logoutRedirectAt = logoutBlock.indexOf("window.location.href")
  yes(logoutSweepAt >= 0 && logoutRedirectAt > logoutSweepAt,
    'logout() 先清后跳转（顺序错了跳走前清不完）')

  const setTokenBlock = blockFrom(auth, 'function setToken(')
  yes(setTokenBlock.length > 0, '能截取 setToken() 函数体')
  yes(/^\s*sweepUiStateForLogout\(LOGIN_NAV_SWEEP_PREFIXES\)\s*;?\s*$/m.test(setTokenBlock),
    'setToken() 用登录口径常量（只清导航记忆，审计 P1-1）')
  yes(/^\s*localStorage\.removeItem\(STORAGE_KEY\)/m.test(setTokenBlock)
      && /^\s*sessionStorage\.removeItem\(STORAGE_KEY\)/m.test(setTokenBlock),
    'setToken() 清两个 storage 的旧 token（remember 切换时不留另一份）')
  const tokenSweepAt = setTokenBlock.search(/^\s*sweepUiStateForLogout\(/m)
  const writeTokenAt = setTokenBlock.search(/setItem\(STORAGE_KEY/)
  yes(tokenSweepAt >= 0 && writeTokenAt > tokenSweepAt,
    'setToken() 先清后写（清晚一步会把刚写入的新 token 删掉，审计 P1-2 变异）')

  // fetchUser 的 catch 不能「任何错误都登出」：网络抖动/5xx 会清掉语言、
  // 记住用户名与导航记忆，还会覆盖拦截器的 ?reason=expired（审计 P1-1）
  const fetchUserCatch = blockContaining(auth, '} catch', 'logout()')
  yes(fetchUserCatch.length > 0, '能截取 fetchUser() 的 catch 块（含 logout 的那个）')
  // 条件里含 startsWith('...') 的内层右括号，不能用 [^)]* 截取 —— 直接按
  // 「401 判定在前、logout 在后、两者之间有分支花括号」断言
  const fetchStatusAt = fetchUserCatch.indexOf('status === 401')
  const fetchLogoutAt = fetchUserCatch.indexOf('logout()')
  yes(fetchStatusAt >= 0 && fetchLogoutAt > fetchStatusAt
      && fetchUserCatch.slice(fetchStatusAt, fetchLogoutAt).includes('{'),
    'fetchUser 的 logout 在 401 分支内（无条件登出会让网络抖动清空设备偏好）')
  yes(/pathname\.startsWith\('\/login'\)/.test(fetchUserCatch),
    'fetchUser 仅在登录页兜底登出（其余 401 由拦截器 sweep + 跳转）')

  const client = read('api/client.ts')
  const client401 = blockFrom(client, 'if (status === 401')
  yes(client401.length > 0, '能截取 client.ts 的 401 分支块')
  yes(/^\s*sweepUiStateForLogout\(\)\s*;?\s*$/m.test(client401),
    'client.ts 401 分支内以无参调用清理（调用在块外 = 误伤所有请求，审计 P1-2 变异）')
  yes(client401.search(/^\s*sweepUiStateForLogout\(\)/m) < client401.indexOf('window.location.href'),
    'client.ts 401 分支先清后跳转')

  const ai = read('api/aiAssistant.ts')
  const ai401 = blockFrom(ai, 'if (res.status === 401)')
  yes(ai401.length > 0, '能截取 aiAssistant.ts 的 fetch 401 分支块')
  yes(/^\s*sweepUiStateForLogout\(\)\s*;?\s*$/m.test(ai401),
    'aiAssistant.ts fetch 401 分支内以无参调用清理')
  yes(ai401.search(/^\s*sweepUiStateForLogout\(\)/m) < ai401.indexOf('window.location.href'),
    'aiAssistant.ts 401 分支先清后跳转')

  // 401 分支不允许再出现裸 removeItem token（那正是这次漏掉 UI 键的旧形状）
  yes(!/removeItem\('simmock:token'\)/.test(client401) && !/removeItem\('simmock:token'\)/.test(ai401),
    '401 分支不再裸 removeItem token（必须走统一清理）')
}

/* ============ 3) 缺陷 B：examples 404 也得静音（源码形状） ============ */
{
  const examples = read('api/examples.ts')
  yes(/export function listExamples\(apiId: number,\s*config\?:\s*AxiosRequestConfig\)/.test(examples),
    'listExamples 接受可选 config（与 getExample 同款）')

  const detail = read('views/ApiDetailView.vue')
  const loadBlock = blockFrom(detail, 'async function load()')
  yes(loadBlock.length > 0, '能截取 ApiDetailView.load 函数体')
  // Promise.all 里的两个请求都必须 silent，否则红 toast「API xxx 不存在」双弹
  yes(/listExamples\([^,]+,\s*\{[^}]*\bsilent:\s*true\b[^}]*\}\)/.test(loadBlock),
    'ApiDetailView.load 给 listExamples 传 silent:true')
  // catch 里的失效记录清理必须用路由的项目 id（form.project_id 此时必为 undefined）
  // marker 不带花括号：blockAfter 自己找块起始的 `{`
  const loadCatch = blockContaining(detail, '} catch (e)', 'apiGone')
  yes(loadCatch.length > 0, '能截取 ApiDetailView.load 的 catch 块（按 apiGone 定位，文件里 catch 有多处）')
  yes(/clearSelection\(Number\(route\.params\.id\)\)/.test(loadCatch),
    'catch 用 route.params.id 清失效记录（form.project_id 在失败路径上是 undefined）')
  yes(!/clearSelection\(form\.project_id\)/.test(loadCatch),
    'catch 不再用 form.project_id（失败路径上恒 undefined = 清了个寂寞）')
}

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails) process.exit(1)
