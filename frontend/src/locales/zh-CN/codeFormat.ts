/**
 * 代码格式化（utils/codeFormat.ts）：只有三条结果提示。
 *
 * `done` 一条被七处分支复用 —— 用户点的动作是「格式化」，成功就该只有一个说法。
 */
export default {
  empty: '内容为空',
  done: '已格式化',
  failed: '格式化失败：{msg}',
}
