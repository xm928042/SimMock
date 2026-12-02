/**
 * 换号 / 登出时的 UI 状态清理。
 *
 * ## 为什么需要它
 *
 * 三个换号入口 —— `stores/auth.ts` 的 logout()、`api/client.ts` 的 401 拦截、
 * `api/aiAssistant.ts` 的 fetch 401 分支 —— 原本都只清 token。而
 * `simmock.workbench.sel.*`（每个项目上次看的接口）、`simmock.rail.lastProject`
 * （最后项目）等 UI 状态键写的是 localStorage，跨账号存活：A 账号看过 API 112
 * → 退出换 B 登录 → 侧栏「工作台」还原出 A 的 apiId → 404 双 toast
 * （黄「上次看的接口已不存在」+ 红「API 112 不存在」，红的那条是
 * examples 请求未静音漏出来的，属另一处缺陷，见 ApiDetailView.load）。
 *
 * 还有一条不经 logout/401 的路径：remember=false 登录（token 在
 * sessionStorage）→ 关浏览器 → 重开时 token 没了、localStorage 的导航记忆
 * 还在 → 换 B 登录。所以 `setToken`（登录成功的唯一入口）也要清导航记忆。
 *
 * ## 两档清理口径
 *
 * 1. **登出 / 401：清所有 simmock 前缀键**（用户选定「换号彻底干净」）。
 * `simmock.` 与 `simmock:` 两种分隔符都要清（键面混用两种，见全仓 grep）：
 * workbench.sel.* / rail.* / varInput.* 是点号系，token/lang/cred/
 * seg-stub-on/replay/ai-ask 是冒号系。
 * **`mockplant:` 前缀也要清**：V1 旧 token 键 `mockplant:token` 不带
 * simmock 前缀，漏清会被 `auth.loadToken()` 的迁移逻辑捞回来冒充登录态。
 * 语言偏好（simmock:lang）与记住的用户名（simmock:cred）一并清是裁决的
 * 已知后果：语言回落浏览器默认、登录页不回填用户名（换号场景反而更干净）。
 * 2. **登录成功（setToken）：只清导航记忆**（LOGIN_NAV_SWEEP_PREFIXES）。
 * 只清「指向别的账号数据」的键：上次看的接口 / 最后项目 / 试一试历史。
 * `simmock:try-history:*` 里存着请求头、请求体与响应体（可能含
 * Authorization），无登出换号（remember=false 关浏览器）时必须清，
 * 否则 B 能直接看到 A 的请求内容。
 * 语言/用户名是设备级偏好，同账号重登不该丢。
 *
 * `mp.codeTheme` 等非 simmock 前缀的键**不在清理范围**。
 */

/** 登出/401 清理的键前缀。simmock 系全清 + V1 旧 token 前缀。 */
export const LOGOUT_SWEEP_PREFIXES = ['simmock.', 'simmock:', 'mockplant:']

/**
 * 登录成功时清理的键前缀：只清跨账号会指向别人数据的「导航记忆」。
 * `simmock.rail.*` 整体不在内 —— 折叠状态/悬停态是纯 UI 偏好，无害；
 * lastProject 单独列出，因为它决定进项目后的落点。
 * `simmock:try-history:*` 是「试一试」历史，含请求头/请求体/响应体，
 * 属于账号数据而非设备偏好。
 */
export const LOGIN_NAV_SWEEP_PREFIXES = [
  'simmock.workbench.',
  'simmock.rail.lastProject',
  'simmock:try-history:',
]

/**
 * 按前缀清掉两个 storage 里的 UI 状态键。
 *
 * 返回被删除的键名列表（localStorage + sessionStorage 合计），
 * 供测试与调用方日志对账。受限存储（隐私模式、沙箱 iframe）下静默返回已删列表：
 * **连 `globalThis.localStorage` 这个 getter 本身都可能抛 SecurityError**，
 * 所以下标方式的取用也必须在 try 内。
 */
export function sweepUiStateForLogout(prefixes: string[] = LOGOUT_SWEEP_PREFIXES): string[] {
  const removed: string[] = []
  // globalThis 而非 window：浏览器里两者等价；node（守卫测试 stub）没有 window
  for (const name of ['localStorage', 'sessionStorage'] as const) {
    let storage: Storage | undefined
    try {
      storage = globalThis[name]
    } catch {
      continue  // getter 本身抛错（受限模式）：跳过该 storage，不影响另一个
    }
    if (!storage) continue
    try {
      // 先快照键名再删：removeItem 会让 storage.length 收缩，边遍历边删会跳键
      const keys: string[] = []
      for (let i = 0; i < storage.length; i++) {
        const k = storage.key(i)
        if (k !== null) keys.push(k)
      }
      for (const k of keys) {
        if (!prefixes.some((p) => k.startsWith(p))) continue
        try {
          storage.removeItem(k)
          removed.push(k)
        } catch {
          /* 单键删除失败：继续清其余的，不整体放弃 */
        }
      }
    } catch {
      /* 该 storage 不可用（隐私/受限模式）：静默跳过，登录/登出不受影响 */
    }
  }
  return removed
}
