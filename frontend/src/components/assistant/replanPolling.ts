/**
 * 重排轮询判据。
 *
 * `replanning` 是客户端驱动：正常时 pollTick 必须 POST `/replan/run` 推进；
 * 一旦失败（replan_busy / 网络 / 结构化失败信号），再自动 POST 会重复调
 * 模型，必须降级为只读 GET 轮询，等用户显式「重试」才 POST。
 */
export type ReplanPollAction = 'refresh' | 'drive' | 'idle'

export interface SyncPollingInput {
  hasTask: boolean
  isCurrent: boolean
  pollEnabled: boolean
  status: string
  activeStatuses: readonly string[]
}

/**
 * 是否保留 3s 轮询 timer。
 *
 * 刻意不接受 `replanFailed`：失败后仍需 GET 轮询（#3），把失败位塞进
 * timer 判据就会退回「失败即停」的旧行为。判据只在这里实现一次。
 */
export function shouldSyncPolling(input: SyncPollingInput): boolean {
  return input.hasTask
    && input.isCurrent
    && input.pollEnabled
    && input.activeStatuses.includes(input.status)
}

export function replanPollAction(
  status: string,
  replanFailed: boolean,
  hidden = false,
): ReplanPollAction {
  if (hidden) return 'idle'
  if (status !== 'replanning') return 'refresh'
  return replanFailed ? 'refresh' : 'drive'
}