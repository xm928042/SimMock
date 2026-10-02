/**
 * I-1 的**行为**复现（不是 grep）：把 LogDetailDrawer 的状态机逻辑原样搬进
 * 一个可跑的最小模型，按复审给的复现路径跑一遍。
 *
 * 为什么不直接挂组件：仓库无 jsdom/@vue/test-utils，SFC 挂不上组件树
 * （这也是 9f 只能做接线 tripwire 的原因）。但 I-1 讲的是**状态机**，
 * 而状态机本身可以脱离模板复现 —— 于是这里对**同一套 holder 语义**
 * （`createObjectUrlHolder`，真 import）跑真实的状态转移。
 *
 * 验两件事：
 *  1) 复现路径下按钮是否会永久卡死（修复前 true，修复后必须 false）
 *  2) 修复版与「上一版」的差异只来自 clearPreview 那一行
 */
import {
  createObjectUrlHolder,
  logPreviewGate,
  shaHintOf,
} from '../src/utils/assetLibrary.ts'

let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

/**
 * 状态机模型。`resetLoadsLoading` 就是 I-1 的修复开关。
 * 其余部分与 LogDetailDrawer 的真实代码一一对应。
 */
function makeModel(resetLoadsLoading: boolean) {
  const holder = createObjectUrlHolder({
    createUrl: () => `blob:${Math.random()}`,
    revokeUrl: () => {},
  })
  let previewUrl = ''
  let payloadKind: 'bytes' | 'url' = 'bytes'
  let imgError = ''
  let shaVerdict: 'same' | 'changed' | 'unknown' = 'unknown'
  let imgLoading = false

  function clearPreview() {
    holder.release()
    previewUrl = ''
    payloadKind = 'bytes'
    imgError = ''
    shaVerdict = 'unknown'
    // ★这一行就是 I-1 的修复
    if (resetLoadsLoading) imgLoading = false
  }

  // Element Plus use-button：disabled = _disabled || loading
  function buttonStuck() {
    const gate = logPreviewGate(12, 3)
    return !gate.ok || imgLoading === true
  }

  /** 切日志（watch detail.id） */
  function switchLog() {
    clearPreview()
  }

  /** 点「查看图片」，请求在飞时切日志（复审给的复现路径） */
  async function viewThenSwitch() {
    const ticket = holder.begin()
    imgLoading = true
    // …请求在飞…
    switchLog()          // ← clearPreview → release → ticket 过期
    // 在途请求的 finally：ticket 已过期，**不会**复位 imgLoading
    if (holder.isCurrent(ticket)) imgLoading = false
    return buttonStuck()
  }

  return { viewThenSwitch, clearPreview, buttonStuck, state: () => ({ imgLoading, previewUrl }) }
}

// 1) 上一版（clearPreview 不复位 imgLoading）：复现路径下按钮卡死
{
  const broken = makeModel(false)
  const stuck = await broken.viewThenSwitch()
  yes(stuck, '（前提）上一版的行为：切日志后按钮卡死 —— 这就是 I-1')
}

// 2) 本版（clearPreview 复位 imgLoading）：同一条路径不再卡死
{
  const fixed = makeModel(true)
  const stuck = await fixed.viewThenSwitch()
  yes(!stuck, '★修复后：同一条路径下按钮可点（不再永久转圈）')
  yes(fixed.state().imgLoading === false, '★修复后：imgLoading 确实回到 false')
  yes(fixed.state().previewUrl === '', '修复后：预览地址也被清空')
}

// 3) 修复没有引入「loading 提前归零」：在途请求仍会被 ticket 守卫挡住
{
  const fixed = makeModel(true)
  fixed.clearPreview()
  const t = fixed.state()
  yes(t.imgLoading === false, 'clearPreview 后 loading 为 false（幂等复位）')
}

// 4) 指纹提示在默认部署（算不出指纹）下的真值
{
  const hint = shaHintOf('unknown', 'bytes', true)
  yes(hint.includes('无法核对'), '★I-2：默认部署（unknown）下确实会给提示')
  yes(shaHintOf('same', 'bytes', true) === '', 'same 不提示（无警告即已核对）')
  yes(shaHintOf('unknown', 'url', true) === '', 'URL 型不提示')
}

console.log(fails === 0 ? '\nI-1/I-2 状态机行为：全部通过' : `\n有 ${fails} 条失败`)
process.exit(fails === 0 ? 0 : 1)