/**
 * 全局变量名册的数据通道：拉取 + 缓存 + 失效。
 *
 * 为什么单独一个文件而不是塞进 TemplateEditor：补全 provider 的闭包是**模块级**
 * 的（TemplateEditor.vue:282），拿不到 projectId 这类实例信息。数据必须有一条
 * 独立通道，provider 才能读到「当前项目」的变量名。
 *
 * 缓存语义刻意与 ensureFunctions（TemplateEditor.vue:206-220）不同，因为那个实现
 * 有两个实证缺陷，照抄会把问题放大——函数列表是静态的，变量名是用户实时维护的：
 *   1) 失败即毒化：.catch(() => []) 只兜住 Promise，_functionsPromise 一直是那个
 *      已 resolve 为 [] 的 Promise，此后所有调用返回同一个空数组，一次网络失败
 *      = 整个会话补全为空且无自愈。
 *   2) 无失效入口：后端变更直到整页刷新才可见。
 */
import type { BankVarMeta } from './tplCompletion'

type Fetcher = (projectId: number) => Promise<BankVarMeta[]>

/** 测试注入点：默认走真网络；测试里 setBankVarFetcher(fn) 换掉，用完传 null 还原。 */
let fetcher: Fetcher | null = null

export function setBankVarFetcher(fn: Fetcher | null): void {
  fetcher = fn
}

async function defaultFetcher(projectId: number): Promise<BankVarMeta[]> {
  // ⚠️ 动态 import 而不是顶部静态 import：api/bank.ts 顶部会拉 client.ts，
  //    而 client.ts 拉着 axios + element-plus（还有一堆 vite 才认的扩展名省略
  //    路径）。静态导入会让本文件在 node 里直接无法加载——scripts/bank-var-names
  //    .test.mts 正是靠 node 直接 import 本文件来守缓存语义的。放函数体内，
  //    只有真要发请求时才付这份代价（浏览器里由 vite 拆成懒加载 chunk）。
  const { listBankVarNames } = await import('../api/bank')
  // ⚠️ `.data`：api/get 系列返回的是 AxiosResponse，业务信封在 `.data` 里
  //    （对照 DataBankDrawer.vue 的 `vars.data.items`）。
  const { data } = await listBankVarNames(projectId)
  return (data.items ?? []).map((i) => ({
    name: i.name,
    description: i.description,
    source: i.source,
  }))
}

interface CacheEntry {
  projectId: number
  vars: BankVarMeta[]
}
let cache: CacheEntry | null = null

/** 同步读缓存。projectId 不匹配即视同没有（两个项目的变量 id 会撞车，
 *  ProjectVarsView.vue:747-763 正是为此清缓存）。 */
export function getCachedBankVars(projectId: number): BankVarMeta[] | null {
  if (!projectId) return null
  return cache && cache.projectId === projectId ? cache.vars : null
}

export async function loadBankVars(
  projectId: number,
  opts: { force?: boolean } = {},
): Promise<BankVarMeta[]> {
  if (!projectId) return []
  if (!opts.force) {
    const hit = getCachedBankVars(projectId)
    if (hit) return hit
  }
  try {
    const vars = await (fetcher ?? defaultFetcher)(projectId)
    cache = { projectId, vars }
    return vars
  } catch {
    // 刻意不写缓存：失败要可重试，不能毒化成永久空列表
    return []
  }
}

/** 显式失效。传 pid 只清该项目；不传清全部。
 *  调用时机：数据银行变量增删改成功后、项目切换时。 */
export function invalidateBankVars(projectId?: number): void {
  if (projectId === undefined || (cache && cache.projectId === projectId)) {
    cache = null
  }
}
