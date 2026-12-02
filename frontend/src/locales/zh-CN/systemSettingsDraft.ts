/**
 * 系统设置保存前的草稿校验提示（utils/systemSettingsDraft.ts）。
 *
 * 原因取自**草稿值**而不是库里的旧值：清空了一个本来有值的框，
 * 提示说「格式不对」就是答非所问。
 */
export default {
  ratePositiveInt: '{label}（次数需为正整数）',
  describeSkip: '{label}（{reason}）',
  empty: '不能为空',
  badFormat: '格式不对',
}
