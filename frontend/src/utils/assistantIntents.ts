/**
 * 助手输入的确定性意图判定（前端侧）。
 *
 * 与后端 `app/services/ai_assistant/capabilities.py` 的 NAV_ROUTES / _NAV_VERBS
 * **逐字同源**（守卫 scripts/ai-assistant-dock.test.mts 直接对账两份源码）。
 * 两套各写各的必然漂移：漂移形态就是「前端放行了、后端路由不到」。
 *
 * 用途：无 AI 配置时，「打开审计」这类不调用模型的导航请求仍可发送
 * （spec C2 是读类能力，不该被模型可用性绑死）。
 */

/** 别名 → 前端路由名；与 capabilities.py 的 NAV_ROUTES 逐字一致。 */
export const NAV_ROUTES: Record<string, string> = {
  项目列表: 'projects',
  审计: 'audit',
  用户管理: 'users',
  设置: 'settings',
}

/** 导航动词；与 capabilities.py 的 _NAV_VERBS 逐字一致。 */
export const NAV_VERBS = ['打开', '跳到', '跳转', '去', '看看', '进入'] as const

/** 动词 + 别名同时出现 = 确定性导航意图（不需要模型）。 */
export function isNavigationIntent(text: string): boolean {
  const t = (text || '').trim()
  if (!t) return false
  if (!NAV_VERBS.some((verb) => t.includes(verb))) return false
  return Object.keys(NAV_ROUTES).some((alias) => t.includes(alias))
}

/** 当前输入命中的路由名；非导航意图返回 null。 */
export function navigationRouteOf(text: string): string | null {
  const t = (text || '').trim()
  if (!NAV_VERBS.some((verb) => t.includes(verb))) return null
  for (const [alias, route] of Object.entries(NAV_ROUTES)) {
    if (t.includes(alias)) return route
  }
  return null
}
