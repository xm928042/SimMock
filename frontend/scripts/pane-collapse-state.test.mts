/**
 * usePaneCollapse 状态机回归守卫（2026-11-16 侧栏竖线把手改造）。
 *
 * 三个缺陷都是「定时器/浮层状态残留」，肉眼正常路径看不出来，但在窄容器
 * 或操作快一点时就会复现。每条断言都对应一次实测变异验证：
 *
 * ① panelLeave 早退：头部收起后，面板塌缩动画会把指针「甩出」面板，再触发
 *    一次 panelLeave。若它照样排 240ms 定时器，会把 close() 的 360ms 悬停
 *    抑制推到 ~600ms —— 用户点完收起立刻去悬停竖线，看起来像「hover 不回显」。
 *    变异：删掉 `if (!open.value) return` → 本文件第 1 组红。
 *
 * ② dismiss 清固定：浮层里点竖线固定，再点遮罩/Esc 关闭。若 pinned 残留，
 *    指针扫过竖线时悬停预览会以「已固定」身份打开，移出也不收回，面板黏在
 *    编辑器上。变异：删掉 dismiss 里的 `pinned.value = false` → 第 2 组红。
 *
 * ③ restore 浮层分支：窄窗口从目录浮层点另一个接口，restore 按持久化偏好
 *    直接 open，模板列表以 280px 浮层弹出并带遮罩。变异：恢复旧的
 *    「restore 无条件 open」→ 第 3 组红。
 *
 * 2026-11-16 第二轮审计后补第 6–13 组（ghost 宽限期、固定态 leave、悬停抑制、
 * dismiss 不写盘、浮层记忆只认显式展开、两条挂载路径一致、togglePin）。
 *
 * 跑法：node --experimental-strip-types scripts/pane-collapse-state.test.mts
 */
import { effectScope } from 'vue'
import { usePaneCollapse, setPanesOverlay } from '../src/composables/usePaneCollapse.ts'

/* 组合式函数在 Node 里没有组件实例，onBeforeUnmount 会打一条已知 Vue 警告；
   只过滤这一条，其它警告照常输出。 */
const origWarn = console.warn
console.warn = (...args: unknown[]) => {
  if (String(args[0]).includes('onBeforeUnmount is called')) return
  origWarn(...args)
}

let pass = 0
let fails = 0
function yes(cond: boolean, label: string, detail = ''): void {
  if (cond) { pass += 1; console.log(`✓ ${label}`) }
  else { fails += 1; console.error(`✗ ${label}${detail ? `\n    ${detail}` : ''}`) }
}
const wait = (ms: number) => new Promise((r) => setTimeout(r, ms))

/** 每个场景独立 scope + 独立面板名，避免模块级 registry 串状态。 */
function makePane(
  name: string,
  collapsed = false,
  persist: (collapsed: boolean) => void = () => {},
  openDelay = 120,
) {
  const scope = effectScope()
  const pane = scope.run(() => usePaneCollapse(name, {
    initialCollapsed: collapsed,
    persist,
    openDelay,
    closeDelay: 240,
  }))!
  return { ...pane, scope, persist }
}

console.log('\n== 1) 收起后 panelLeave 不得二次延长悬停抑制 ==')
{
  const p = makePane('t-panelLeave')
  setPanesOverlay(false)
  p.close()                 // 头部收起：open=false，抑制 360ms
  p.panelLeave()            // 塌缩动画把指针甩出面板 → 也会触发 leave
  await wait(400)           // 360ms 抑制已过；若 panelLeave 二次抑制，则到 ~600ms
  p.handleEnter()
  await wait(200)
  yes(p.open.value, '收起 400ms 后悬停仍能预览展开',
    '若这里仍关闭：panelLeave 在已关闭状态又排了定时器，把抑制推到 ~600ms')
  p.scope.stop()
}

console.log('\n== 2) 遮罩/Esc 关闭后 pinned 必须清掉 ==')
{
  const p = makePane('t-dismiss')
  setPanesOverlay(true)
  await wait(20)
  p.pin()                   // 浮层里点竖线固定
  yes(p.open.value && p.pinned.value, '固定后 open+pinned')
  p.dismiss()               // 遮罩 / Esc
  yes(!p.open.value && !p.pinned.value, 'dismiss 后 open=false 且 pinned=false',
    'pinned 残留会让下一次悬停以固定态打开、移出不收回')
  await wait(400)
  p.handleEnter()
  await wait(200)
  yes(p.open.value, 'dismiss 后悬停仍是预览（能打开）')
  p.panelLeave()
  await wait(350)
  yes(!p.open.value, '预览移出后自动收回（未固定）', '仍展开=黏住了')
  setPanesOverlay(false)
  p.scope.stop()
}

console.log('\n== 3) 浮层里 restore 不自动弹面板，退出浮层按记忆还原 ==')
{
  const p = makePane('t-restore')
  setPanesOverlay(true)
  await wait(20)          // 等 overlay 的 watch 先跑完，再模拟路由 restore
  p.restore(false)          // 切接口：持久化偏好是「展开」
  yes(!p.open.value, '浮层里 restore 后保持收起（不自动弹）',
    '自动弹=窄窗口换接口时浮层盖住编辑器')
  setPanesOverlay(false)    // 退出浮层
  await wait(20)
  yes(p.open.value, '退出浮层后按偏好还原展开')
  p.scope.stop()
}

console.log('\n== 4) 浮层态首次挂载（不经过 restore）也不自动弹 ==')
{
  setPanesOverlay(true)
  await wait(20)
  const p = makePane('t-mount')   // 模拟窄窗口从调用日志返回接口页
  yes(!p.open.value && !p.pinned.value, '浮层态挂载后保持收起',
    '自弹=返回接口页时模板面板盖住编辑器、遮罩拦截点击')
  setPanesOverlay(false)
  await wait(20)
  yes(p.open.value, '退出浮层后按偏好还原展开')
  p.scope.stop()
}

console.log('\n== 5) 已关闭时 dismiss 不制造悬停死区 ==')
{
  setPanesOverlay(false)
  const p = makePane('t-noopdismiss', true)  // 初始就收起
  p.dismiss()                                // 浮层里按 Esc 关弹窗会走到这里
  p.handleEnter()
  await wait(200)
  yes(p.open.value, '无操作 dismiss 后 200ms 内悬停仍能展开',
    '不展开=dismiss 无条件写了 360ms 抑制')
  p.scope.stop()
}

console.log('\n== 6) 预览展开后有 ghost 宽限期，固定即清 ==')
{
  setPanesOverlay(false)
  const p = makePane('t-ghost', true)
  p.handleEnter()
  await wait(60)
  yes(!p.open.value && !p.ghostHit.value, '悬停 60ms 内还未展开、无 ghost',
    '立即展开=openDelay 失效，点击会落进面板')
  await wait(110)
  yes(p.open.value && p.ghostHit.value, '120ms 后预览展开且保留 ghost 命中区',
    '无 ghost=展开瞬间把手卸载，紧接着的点击会误选面板内容')
  p.pin()
  yes(p.open.value && p.pinned.value && !p.ghostHit.value, '固定后立即清 ghost（把手卸载）')
  await wait(450)
  yes(p.open.value, '固定态移出/等待后仍展开')
  p.scope.stop()
}

console.log('\n== 7) ghost 宽限期结束自动释放面板左缘 ==')
{
  setPanesOverlay(false)
  const p = makePane('t-ghost-expire', true)
  p.handleEnter()
  await wait(200)
  yes(p.ghostHit.value, '预览刚展开时 ghost 在')
  await wait(400)
  yes(!p.ghostHit.value && p.open.value, '400ms 后 ghost 消失、面板仍预览展开',
    'ghost 常驻会一直挡住面板左缘的点击')
  p.panelLeave()
  await wait(350)
  p.scope.stop()
}

console.log('\n== 8) 固定面板不因指针离开而关闭 ==')
{
  setPanesOverlay(false)
  const p = makePane('t-pinned-leave')
  p.pin()
  p.panelLeave()
  await wait(350)
  yes(p.open.value && p.pinned.value, 'panelLeave 后固定面板仍展开',
    '固定后被 240ms 收起=panelLeave 漏了 pinned 早退')
  p.scope.stop()
}

console.log('\n== 9) close() 的悬停抑制期内不展开，期满恢复 ==')
{
  setPanesOverlay(false)
  const p = makePane('t-suppress')
  p.close()                 // 抑制 360ms
  p.handleEnter()
  await wait(200)
  yes(!p.open.value, '收起后 200ms 内悬停不展开（抑制生效）',
    '展开=suppressHoverUntil 判断被删，把手落在指针下会反复弹')
  await wait(200)           // 总 400ms，抑制已过
  p.handleEnter()
  await wait(200)
  yes(p.open.value, '抑制期满后悬停恢复预览')
  p.scope.stop()
}

console.log('\n== 10) dismiss 只收视图，不写持久化偏好 ==')
{
  const calls: boolean[] = []
  const p = makePane('t-persist', false, (collapsed) => calls.push(collapsed))
  p.pin()                   // 显式固定 → persist(false)
  const afterPin = calls.length
  p.dismiss()
  yes(calls.length === afterPin, 'dismiss 不再写盘（遮罩/Esc 是临时收起）',
    `持久化调用多了 ${calls.length - afterPin} 次；偏好会被遮罩误改`)
  p.scope.stop()
}

console.log('\n== 11) 浮层记忆只认显式展开，预览态退出不粘住 ==')
{
  setPanesOverlay(false)
  {
    const p = makePane('t-overlay-explicit')
    yes(p.open.value && p.pinned.value, '非浮层初始按偏好展开并固定')
    setPanesOverlay(true)
    await wait(20)
    yes(!p.open.value && !p.pinned.value, '进入浮层后收起且取消固定')
    setPanesOverlay(false)
    await wait(20)
    yes(p.open.value && p.pinned.value, '退出浮层按显式状态还原（展开+固定）',
      '不还原=浮层 watch 进入分支丢了 remembered')
    p.scope.stop()
  }
  const q = makePane('t-overlay-preview', true)
  q.handleEnter()
  await wait(200)
  yes(q.open.value && !q.pinned.value, '收起态悬停产生预览（未固定）')
  setPanesOverlay(true)
  await wait(20)
  yes(!q.open.value, '预览态进入浮层后收起')
  setPanesOverlay(false)
  await wait(20)
  yes(!q.open.value && !q.pinned.value, '退出浮层回到持久偏好（收起），不把预览记成展开',
    '重新展开=remembered 照抄了悬停预览的 open，指针已不在面板上会永久展开')
  q.scope.stop()
}

console.log('\n== 12) 浮层内固定是临时态：两条挂载路径退出后都按偏好 ==')
{
  setPanesOverlay(true)     // 路径 B：直接浮层态挂载（偏好收起）
  await wait(20)
  const b = makePane('t-overlay-mount-closed', true)
  b.pin()
  yes(b.open.value && b.pinned.value, '浮层内固定生效')
  setPanesOverlay(false)
  await wait(20)
  yes(!b.open.value && !b.pinned.value, '退出浮层回到偏好（收起）',
    '浮层内固定被带出=与“先流内再入浮层”路径结果相反')
  b.scope.stop()
}

console.log('\n== 13) 取消固定后移出自动收起 ==')
{
  setPanesOverlay(false)
  const p = makePane('t-toggle')
  p.pin()
  p.togglePin()             // 取消固定，面板暂时还开着
  yes(p.open.value && !p.pinned.value, '取消固定后仍展开（等指针移出）')
  p.panelLeave()
  await wait(350)
  yes(!p.open.value, '移出后自动收起')
  p.scope.stop()
}

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails) process.exit(1)
