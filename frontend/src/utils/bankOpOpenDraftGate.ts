/**
 * BankOpDialog 打开代次门控。
 *
 * 只解决一件事：**draft 只能在这一次打开的详情回填完成后消费**。
 *
 * 背景：`watch(() => props.modelValue, async ...)` 会 await `getOperation`，而
 * draft watcher 与它在同一批 flush 里触发时，详情还没回来、`opForm` 还是空表单。
 * 此时消费 draft 会让 `needsOverwriteConfirm` 把「已有 SQL」误判成「空表单」，
 * 跳过覆盖确认；详情回填后再把刚加的草稿行冲掉。
 *
 * 用法：
 * 打开：`begin()` 拿代次；详情请求期间 `canConsume` 为 false；
 * 表单重置为详情内容后：`markReady(epoch)`；
 * 关闭/重开：`close()` / `begin()` 让旧代次立刻失效；
 * 消费前：`isCurrent(epoch) && canConsume(loading, failed)`。
 *
 * 详情加载失败时调用方**不要** markReady（fail-closed）：列表行里是掩码值，
 * 不能拿它当真去判断「是否需要覆盖确认」。
 */
export interface BankOpOpenDraftGate {
  /** 开始一次打开，返回本次代次（同时让上一次代次失效）。 */
  begin: () => number
  /** 关闭弹窗：作废当前代次与 ready 标记。 */
  close: () => void
  /** 该代次是否仍是当前打开（未关闭、未重开）。 */
  isCurrent: (epoch: number) => boolean
  /** 表单已按本次打开的真实内容重置完成，允许消费 draft。 */
  markReady: (epoch: number) => void
  /** 当前是否允许消费：打开中 + 本次已 ready + 不在详情加载 + 详情未失败。 */
  canConsume: (loading: boolean, failed: boolean) => boolean
  /** 当前代次（供 watcher 不显式带参时取用）。 */
  currentEpoch: () => number
}

export function createBankOpOpenDraftGate(): BankOpOpenDraftGate {
  let epoch = 0
  let readyEpoch = -1
  let open = false
  return {
    begin() {
      open = true
      readyEpoch = -1
      epoch += 1
      return epoch
    },
    close() {
      open = false
      readyEpoch = -1
      epoch += 1
    },
    isCurrent(myEpoch) {
      return open && myEpoch === epoch
    },
    markReady(myEpoch) {
      if (open && myEpoch === epoch) readyEpoch = myEpoch
    },
    canConsume(loading, failed) {
      return open && !loading && !failed && readyEpoch === epoch
    },
    currentEpoch() {
      return epoch
    },
  }
}
