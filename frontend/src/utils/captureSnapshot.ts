/**
 * 捕获快照的新鲜度标注（2026-10-02）
 *
 * 后端把「前置步骤上次捕获到的结构」落一行（见
 * `backend/app/services/capture_cache.py`），响应模板的实时预览拿它喂
 * `${vars.global.*}` —— 这样不必每次点「试一试」编辑器里也能看到变量。
 *
 * **标注是硬要求，不是装饰。** 本项目已经吃过两次「绿灯 + 静默死」的亏
 * （见 BankOpDialog.vue 里 applyPreview 的注释：「让人相信一条**测过但没测
 * 当前这一条**的规则」）。一个不标新鲜度的快照就是同一个陷阱的新形态：
 * 用户看不出预览里那个值是**什么时候**、**哪条配置**跑出来的。配置改过还
 * 照旧显示一份能渲染的旧值，比直接报错更危险 —— 它看起来完全正常。
 */

import type { PreviewSnapshot } from '../api/template'

/** 相对时间：与 utils/aiSqlPanel.ts 的 formatConvTime 同款分档口径。 */
export function snapshotAge(epochSeconds: number, now: number = Date.now()): string {
  if (!epochSeconds) return '时间未知'
  const diff = Math.max(0, now - epochSeconds * 1000)
  if (diff < 60_000) return '刚刚'
  if (diff < 3_600_000) return `${Math.floor(diff / 60_000)} 分钟前`
  if (diff < 86_400_000) return `${Math.floor(diff / 3_600_000)} 小时前`
  return `${Math.floor(diff / 86_400_000)} 天前`
}

export interface SnapshotLabel {
  text: string
  /** true = 配置已改，文案必须带警告号且不能让人当成新鲜值 */
  stale: boolean
  /** 展示用提示（说明这个值来自哪条操作 / 什么都不是） */
  detail: string
  /** B 方案回退的变量名（值来自变量表当前值，不是上次捕获）。可选举善：
   *  只有模板预览的回退路径会产生它，数据银行那边的快照标注用不到 */
  fallback?: string[]
}

/**
 * 生成标注文案。
 *
 * - 没有快照 → `''`（调用方不渲染任何东西，保持 0042 之前的界面原样）
 * - 配置已改 → `⚠ 配置已改，下面是改之前的值`
 * - 正常 → `上次调用的值 · 3 分钟前`
 *
 * `op_names` 只用于 hover 提示；两条以上的操作产出同名变量时**全部列出**
 * —— 那种歧义必须让用户看见，不能替他决定（真实运行时是按步骤顺序合并，
 * 与"最近一次捕获胜出"未必一致）。
 */
export function snapshotLabel(
  snapshot: PreviewSnapshot | null | undefined,
  now: number = Date.now(),
): SnapshotLabel {
  const fallback = snapshot?.fallback ?? []
  const empty: SnapshotLabel = { text: '', stale: false, detail: '', fallback: [] }
  if (!snapshot || !snapshot.used) {
    return empty
  }
  // 没有 ops 但有回退值：整份预览全靠变量表当前值撑着（可能从未跑过试运行）。
  // 必须说清来源，否则用户会把"变量页的值"当成"这次请求会拿到的值"。
  // ops 空且 fallback 也空 = 脏响应（used=true 却什么都没给），保持不出声。
  if (!snapshot.ops.length) {
    return fallback.length
      ? {
          text: '变量页当前值',
          stale: false,
          detail: '非上次捕获，跑一次「试一试 → 测试发送」后更准确',
          fallback,
        }
      : empty
  }
  const newest = snapshot.ops.reduce(
    (acc, op) => Math.max(acc, op.captured_at || 0), 0,
  )
  const names = snapshot.ops.map(op => op.op_name).filter(Boolean)
  const fbDetail = fallback.length ? ` · ${fallback.join('、')} 取变量页当前值` : ''
  const detail = names.length ? `来自操作「${names.join('」「')}」` : ''
  if (snapshot.stale) {
    return {
      text: '⚠ 配置已改，下面是改之前的值',
      stale: true,
      // stale 时把时间也说出来：用户需要知道这份"旧值"到底旧到什么程度，
      // 只说"改之前的值"不足以判断还值不值得参考
      detail: `${detail} · 那次调用是${snapshotAge(newest, now)}${fbDetail}`,
      fallback,
    }
  }
  return {
    text: `上次调用的值 · ${snapshotAge(newest, now)}`,
    stale: false,
    detail: `${detail}${fbDetail}`,
    fallback,
  }
}

/**
 * 操作编辑弹窗（BankOpDialog）那一侧的标注。
 *
 * 与预览侧 `snapshotLabel` 分开而不是复用：两边的**措辞必须各自成立** ——
 * 弹窗里读者是「正在配这条操作的人」，他关心的是「编辑器预览里会看到什么」；
 * 预览区读者是「正在写模板的人」，他关心的是「我眼前这个值是哪来的」。
 * 强行共用一句会有一边读着别扭，而别扭的标注等于没有标注。
 */
export function opSnapshotLabel(
  snap: { found: boolean; captured_at: number | null; stale: boolean } | null | undefined,
  now: number = Date.now(),
): SnapshotLabel {
  if (!snap?.found || !snap.captured_at) {
    return { text: '', stale: false, detail: '' }
  }
  const age = snapshotAge(snap.captured_at, now)
  if (snap.stale) {
    return {
      text: '⚠ 配置已改，下面是改之前的值',
      stale: true,
      // 弹窗里这句尤其要紧：用户刚改完 SQL，预览区的变量还渲染得好好的，
      // 不标出来就会以为新 SQL 也产出这些值。
      //
      // 「必定刷新」这个措辞是实测出来的，不是推测：弹窗的「试运行」走
      // force=True，总是写；**发一次真实调用只在捕获值变了、且距上次写入
      // 超过 1 分钟时才刷新** —— 值没变时那一行会被整体跳过，config_fp 不更新，
      // 这条 ⚠ 就还留着（方向偏保守：该消没消，不会让人误信没测过的值）。
      // 所以这里只让用户点本弹窗的「试运行」，别把真实调用说成也能刷新。
      //
      // 2026-10-12：把「点这个弹窗的『试运行』必定刷新」缩成「可刷新这里的预览」。
      // 原句只说刷新的**确定性**（对比真实调用），但用户读起来是"点了就生效"——
      // 实测有人据此以为全局变量也写进去了（它走的是另一条链路，本弹窗试运行
      // 是草稿预览，压根不写）。这里把范围限定在"预览"，全局变量的写入条件
      // 由变量表上方的静态说明负责讲，两处不混述。
      detail: `接口预览区里的变量用的是那次调用（${age}）的结果，点「试运行」可刷新这里的预览`,
    }
  }
  return {
    text: `上次调用的值 · ${age}`,
    stale: false,
    detail: '接口预览区里的 ${vars.global.*} 用的就是这次的值',
  }
}