/**
 * 快照新鲜度标注（0042）—— 断言两条文案逐字。
 *
 * 为什么文案要逐字钉：这套标注是**唯一的**「这个值有多旧」线索
 * （见 BankOpDialog.applyPreview 的注释与本仓 AGENTS.md 里那条
 * 「让人相信一条测过但没测当前这一条的规则」）。文案一旦被"优化"成
 * 一个更含糊的说法，用户就又回到绿灯里静默的死路上，而没有任何测试会响。
 */
import assert from 'node:assert/strict'

import {
  opSnapshotLabel,
  snapshotAge,
  snapshotLabel,
} from '../src/utils/captureSnapshot.ts'

const NOW = 1_760_000_000_000  // 固定时刻，避免用例随真实时间漂移
const at = (secAgo: number) => Math.floor(NOW / 1000) - secAgo

function snap(ops: { id: number; at: number; stale?: boolean; vars?: string[] }[]) {
  return {
    used: true,
    stale: ops.some((o) => o.stale),
    ops: ops.map((o) => ({
      operation_id: o.id,
      op_name: `操作${o.id}`,
      captured_at: o.at,
      vars: o.vars ?? [],
      stale: !!o.stale,
    })),
  }
}

let n = 0
function ok(name: string, fn: () => void) {
  fn()
  n += 1
  console.log(`✓ ${name}`)
}

// ---------- snapshotAge ----------
ok('不到 1 分钟 → 刚刚', () => {
  assert.equal(snapshotAge(at(10), NOW), '刚刚')
  assert.equal(snapshotAge(at(59), NOW), '刚刚')
})
ok('1~60 分钟 → N 分钟前', () => {
  assert.equal(snapshotAge(at(60), NOW), '1 分钟前')
  assert.equal(snapshotAge(at(180), NOW), '3 分钟前')
})
ok('1~24 小时 → N 小时前', () => {
  assert.equal(snapshotAge(at(3600), NOW), '1 小时前')
  assert.equal(snapshotAge(at(3600 * 5), NOW), '5 小时前')
})
ok('超过 1 天 → N 天前', () => {
  assert.equal(snapshotAge(at(86400 * 3), NOW), '3 天前')
})
ok('时间戳为 0 → 明说「时间未知」，不编一个「刚刚」', () => {
  // 编造时间比没有时间更坏：用户会以为这个值是新鲜的
  assert.equal(snapshotAge(0, NOW), '时间未知')
})
ok('未来时刻（时钟回拨）夹到 0，不出现「-3 分钟前」', () => {
  assert.equal(snapshotAge(at(-120), NOW), '刚刚')
})

// ---------- snapshotLabel：正常态 ----------
ok('★ 正常态文案逐字：上次调用的值 · 3 分钟前', () => {
  const label = snapshotLabel(snap([{ id: 7, at: at(180) }]), NOW)
  assert.equal(label.text, '上次调用的值 · 3 分钟前')
  assert.equal(label.stale, false)
  assert.equal(label.detail, '来自操作「操作7」')
})

ok('★ 配置已改文案逐字：⚠ 配置已改，下面是改之前的值', () => {
  const label = snapshotLabel(snap([{ id: 7, at: at(180), stale: true }]), NOW)
  assert.equal(label.text, '⚠ 配置已改，下面是改之前的值')
  assert.equal(label.stale, true)
  // stale 时必须同时给出时间：只说「改之前的值」不足以判断它还值不值得参考
  assert.match(label.detail, /3 分钟前/)
  assert.match(label.detail, /操作7/)
})

ok('多条操作：stale 取决于**任一**命中操作配置已改', () => {
  const label = snapshotLabel(
    snap([{ id: 1, at: at(600) }, { id: 2, at: at(60), stale: true }]), NOW)
  assert.equal(label.stale, true)
  assert.equal(label.text, '⚠ 配置已改，下面是改之前的值')
  // 两条都列出来：同名变量由两条操作产出是真实存在的歧义，不能替他决定
  assert.match(label.detail, /操作1.*操作2/)
})

ok('时间取最新那条（标的是"这份值有多新"，不是最旧那条）', () => {
  const label = snapshotLabel(
    snap([{ id: 1, at: at(7200) }, { id: 2, at: at(120) }]), NOW)
  assert.equal(label.text, '上次调用的值 · 2 分钟前')
})

// ---------- snapshotLabel：什么都没有时必须完全不出声 ----------
ok('无快照（used=false）→ 空文案，界面与 0042 之前逐字一致', () => {
  const label = snapshotLabel({ used: false, stale: false, ops: [] }, NOW)
  assert.equal(label.text, '')
  assert.equal(label.stale, false)
})
ok('null / undefined → 空文案（不能抛异常打断预览）', () => {
  assert.equal(snapshotLabel(null, NOW).text, '')
  assert.equal(snapshotLabel(undefined, NOW).text, '')
})
ok('used=true 但 ops 为空（脏响应）→ 空文案', () => {
  assert.equal(snapshotLabel({ used: true, stale: true, ops: [] }, NOW).text, '')
})
// B 方案（2026-10-12）：ops 空但**有回退值** → 必须说明值来自变量表当前值。
// 用户实测「变量页明明有值，实时预览却说未定义」，回退后这份值与"上次捕获"
// 不是一回事，不说清就等于把变量页的旧值伪装成这次请求的值。
ok('ops 空但有 fallback（变量表回退）→ 标明来源', () => {
  const label = snapshotLabel(
    { used: true, stale: false, ops: [], fallback: ['bcd'] }, NOW)
  assert.equal(label.text, '变量页当前值')
  assert.equal(label.fallback?.length, 1)
})
ok('ops 空、fallback 也空（真脏响应）→ 仍然不出声', () => {
  assert.equal(
    snapshotLabel({ used: true, stale: false, ops: [], fallback: [] }, NOW).text, '')
})

// ---------- opSnapshotLabel：弹窗那一侧 ----------
ok('★ 弹窗正常态文案逐字一致', () => {
  const label = opSnapshotLabel(
    { found: true, captured_at: at(180), stale: false }, NOW)
  assert.equal(label.text, '上次调用的值 · 3 分钟前')
  assert.equal(label.stale, false)
})
ok('★ 弹窗配置已改文案逐字一致，且给出可执行的出路', () => {
  const label = opSnapshotLabel(
    { found: true, captured_at: at(180), stale: true }, NOW)
  assert.equal(label.text, '⚠ 配置已改，下面是改之前的值')
  assert.equal(label.stale, true)
  // 必须告诉用户怎么摆脱这个状态，否则他只能干看着
  assert.match(label.detail, /试运行/)
})
ok('弹窗：没有快照 → 空文案（新建操作没有 id，没有快照行）', () => {
  assert.equal(
    opSnapshotLabel({ found: false, captured_at: null, stale: false }, NOW).text, '')
})
ok('弹窗：null / undefined → 空文案', () => {
  assert.equal(opSnapshotLabel(null, NOW).text, '')
  assert.equal(opSnapshotLabel(undefined, NOW).text, '')
})
ok('弹窗：found=true 但时间戳缺失 → 空文案，不编时间', () => {
  assert.equal(
    opSnapshotLabel({ found: true, captured_at: null, stale: false }, NOW).text, '')
})

console.log(`\n${n} 条断言全部通过`)