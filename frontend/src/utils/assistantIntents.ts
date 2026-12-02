/**
 * 助手输入的确定性意图判定（前端侧）。
 *
 * 与后端 `app/services/ai_assistant/capabilities.py` 的 NAV_ROUTES / _NAV_VERBS
 * **逐字同源**（守卫 scripts/ai-assistant-dock.test.mts 直接对账两份源码）。
 * 两套各写各的必然漂移：漂移形态就是「前端放行了、后端路由不到」。
 *
 * 用途：无 AI 配置时，「打开」这类不调用模型的导航请求仍可发送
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

/**
 * 能力总览的**发送放行**判据（不是回答判据）。
 *
 * 与后端 capabilities.py 同源维护，但这里只决定「无模型配置时要不要禁用
 * 发送」。故意保持宽松：多放行一条最多得到后端一次明确错误；少放行一条
 * 会让本可确定性回答的问题根本发不出去。真正的路由与回答
 * 仍由后端决定。
 */
const CAPABILITY_ZH_HINT_RE =
  /(?:你|您)(?:都|还|到底)?(?:能|能够|可以|会)(?:帮我|给我|为我)?(?:做|干)(?:些|点|什么|哪些|啥|嘛)|(?:你|您)(?:都|还)?(?:有|具备)(?:些|哪些|什么)?(?:能力|功能|本领)|(?:你|您)(?:都|还)?会(?:些|点|什么|哪些|啥|嘛)|(?:你|您)擅长(?:什么|哪些|啥)|(?:你|您)的(?:能力|功能)(?:是)?(?:什么|哪些)/
const CAPABILITY_EN_HINT_RE =
  /what\s+(?:can|could)\s+you\s+(?:do|help)|how\s+can\s+you\s+help|what\s+you\s+can\s+do|what\s+are\s+your\s+(?:capabilities|functions)/i

export function mayBeCapabilityOverview(text: string): boolean {
  const t = (text || '').trim()
  if (!t) return false
  return CAPABILITY_ZH_HINT_RE.test(t) || CAPABILITY_EN_HINT_RE.test(t)
}

/**
 * 调用日志诊断的**发送放行**判据（不是路由判据）。
 *
 * 与 mayBeCapabilityOverview 同一思路：只决定「没有可用模型时要不要禁用
 * 发送」。故意宽松——后端对日志问题会走确定性事实回答，多放行一条最多
 * 得到一次明确错误；少放行一条会让「帮我排查接口调用异常」根本发不出去
 */
const CALL_LOG_HINT_RE =
  /(?:调用记录|调用日志|请求日志|访问日志|错误日志|异常日志|调用情况|调用量|接口调用|调用[^，。；\n]{0,8}(?:接口|请求|记录|次数|数量)|慢请求|最慢|响应慢|偏慢|延迟|未命中|没命中|超时|日志\s*(?:id|编号|#)|log\s*(?:id|#|no\.?)|5xx|4xx|(?:^|[^\d])[45]\d\d(?!\d)|(?:接口|请求)[^，。；\n]{0,6}(?:报错|异常|失败|超时|错误)|(?:排查|诊断)[^，。；\n]{0,8}(?:接口|请求|调用|日志|异常|错误|失败)|call\s*logs?|request\s*logs?|api\s*calls?|slow\s+requests?|failed\s+requests?|api\s+(?:failure|error)|request\s+failure|troubleshoot[^.\n]{0,32}(?:api|request|call|failure|error))/i

export function mayBeCallLogQuery(text: string): boolean {
  const t = (text || '').trim()
  if (!t) return false
  return CALL_LOG_HINT_RE.test(t)
}
