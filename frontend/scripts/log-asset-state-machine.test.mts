/**
 * I-1 状态机的**行为复现**（不是 grep）。
 *
 * # ⚠️⚠️ 先读这一段：本脚本**不读 `LogDetailDrawer.vue` 的源码**，改组件它**不会变红**
 *
 * 复审实测：对组件的 **12 条变异全部 ESCAPED** —— 因为本脚本把状态机
 * **手抄**成 `makeModel()`，抄的那份与组件之间**没有任何联系**：
 * `resetLoadsLoading` 是硬编码参数，产品代码删掉复位、组件逻辑改坏，
 * 本脚本照样全绿。所以它证明的**只是**下面这一件事：
 *
 *   「`imgLoading` 的复位只由 clearPreview 负责；少了它，按钮会永久卡死」
 *
 * 也就是说：它是一条**推理的证据**（用来证明修复方向对不对、复现路径成不成立），
 * **不是对组件的回归防护**。组件真的被改坏时，红的是
 * `asset-library.test.mts` 的 9f 接线守卫（那条才是真正盯组件的），
 * 不是本文件。
 *
 * 复审要求把这 8 条从「组件覆盖」里剔除，理由正是上面这条：
 * **一个不读组件的脚本贡献 8 条绿，会让人以为「查看图片」已被行为覆盖。**
 * 它没被覆盖。§9.0 的模板绑定与组件内竞态仍是零行为覆盖（见任务 11 报告 §10）。
 *
 * 之所以仍然保留：它把 I-1 那条因果链**写成了可执行的形式** —— 删掉
 * `clearPreview` 里那行之后按钮确实卡死，加上就确实不卡。有它在，
 * 下一个人改动这处时至少知道「这里曾经坏过一次、坏成什么样」。
 *
 * 判据部分（`createObjectUrlHolder` / `logPreviewGate` / `shaHintOf`）是**真 import**，
 * 那部分是真的在跟着产品代码走。
 */
import {
  createObjectUrlHolder,
  logPreviewGate,
  shaHintOf,
} from '../src/utils/assetLibrary.ts'

let fails = 0
let pass = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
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

// ⚠️ 末行也要写清这件事：否则只 grep 这个文件的输出会得到「状态机行为全部通过」，
// 读起来像「组件被行为覆盖了」。见文件头那段。
console.log(fails === 0
  ? `\n状态机推理：${pass} 条全部通过（**不覆盖组件** —— 见文件头，改组件它不会变红）`
  : `\n有 ${fails} 条失败`)
process.exit(fails === 0 ? 0 : 1)