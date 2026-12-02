/**
 * 提交类 action 的在途门。
 *
 * 每个用户触发、会改动服务端状态的 action 各用一个实例：连续点击（含回车）
 * 只有第一次会执行；失败/成功都在 finally 复位；切换任务时 clear 立即复位，
 * 免得旧任务的在途状态把新任务的按钮锁住。
 *
 * 判据只在这里实现一次，TaskStepCard 的三个提交 action 共用；不要在组件里
 * 再手写一份（两份判据必然漂移）。
 */
import { ref, type Ref } from 'vue'

export interface ActionPendingGate {
  pending: Ref<boolean>
  /** 在途时直接忽略新调用（返回 undefined）；否则执行并返回结果。 */
  run: <T>(fn: () => Promise<T>) => Promise<T | undefined>
  /** 切换任务等场景立即复位；旧 run 的 finally 只在代次未变时清，代次已变则不动新门。 */
  clear: () => void
}

export function createActionPendingGate(): ActionPendingGate {
  const pending = ref(false)
  // clear() 递增代次：切换任务后旧请求的 finally 只允许清它自己那一代，
  // 不能把新任务刚启动的 run 清掉（否则旧响应结束会重新打开提交按钮）。
  let epoch = 0
  return {
    pending,
    async run(fn) {
      if (pending.value) return undefined
      const myEpoch = epoch
      pending.value = true
      try {
        return await fn()
      } finally {
        if (myEpoch === epoch) pending.value = false
      }
    },
    clear() {
      epoch += 1
      pending.value = false
    },
  }
}
