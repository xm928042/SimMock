/**
 * 数据银行操作回填提示文案（utils/bankOpFormApply.ts::captureMergeNote）。
 *
 * 只保留仍被 `tr('aiSqlPanel.*')` 引用的 6 个键；旧 AI SQL 面板的其余文案已随
 * 面板删除。⚠️ `itemSep` / `nameSep` 是**拼接标点**不是文案：英文用 `; ` 与 `, `
 *（带空格）。实测本仓 vue-i18n（v11，legacy:false）**不 trim** 消息首尾空白。
 */
export default {
  capturedAdded: '已回填 {n} 个变量',
  conflictNames: '同名未覆盖：{list}',
  invalidNames: '名字不合法已跳过：{list}',
  malformedSkipped: '{n} 条建议格式不合法已跳过',
  itemSep: '；',
  nameSep: '、',
}
