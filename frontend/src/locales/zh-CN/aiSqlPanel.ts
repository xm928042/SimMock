/**
 * AI SQL 面板的纯逻辑文案（utils/aiSqlPanel.ts）。
 *
 * ⚠️ `itemSep` / `nameSep` 是**拼接标点**不是文案：英文用 `; ` 与 `, `（带空格）。
 * 实测本仓 vue-i18n（v11，legacy:false）**不 trim** 消息首尾空白 —— 用探针
 * `messages: { a: 'x; ' }` 渲染得到 `"x; "`。所以这里的尾随空格能保留。
 */
export default {
  justNow: '刚刚',
  minutesAgo: '{n} 分钟前',
  hoursAgo: '{n} 小时前',
  yesterdayAt: '昨天 {time}',
  untitledConv: '（无标题会话）',

  capturedAdded: '已回填 {n} 个变量',
  conflictNames: '同名未覆盖：{list}',
  invalidNames: '名字不合法已跳过：{list}',
  malformedSkipped: '{n} 条建议格式不合法已跳过',
  itemSep: '；',
  nameSep: '、',

  discarded: '这次生成属于别的会话，已丢弃；{tail}',
  discardedInHistory: '那一轮还在历史里',
  discardedAfterSave: '保存这次操作后可在历史里找到它',
}
