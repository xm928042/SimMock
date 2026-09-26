/**
 * 匹配条件（Header/Query/Path/Body 共用）的纯逻辑。
 *
 * 为什么要单独成文件：这段判断被四组模板共用，而 ExampleEditor.vue 已 2383 行；
 * 且这些函数不依赖 Vue，可以直接用 esbuild 打包后由 node 跑真测试
 * （本仓库前端没有测试框架）。
 */

/** 一条匹配条件。父级 ExampleEditor 与子组件 MatchCondRow 共用此类型，不要各写一份。 */
export interface MatchCond {
  _key: string
  key: string
  operator: string
  value: string
  caseInsensitive?: boolean
}

/** 运算符选项集。7 项，与后端 mock_router._check_condition 实现的算子一一对应。 */
export const MATCH_OPERATOR_OPTIONS: { label: string; value: string }[] = [
  { label: '等于', value: 'equalTo' },
  { label: '不等于', value: 'notEqual' },
  { label: '包含', value: 'contains' },
  { label: '不包含', value: 'notContains' },
  { label: '正则', value: 'matches' },
  { label: '存在', value: 'exists' },
  { label: '不存在', value: 'absent' },
]

/**
 * 未知运算符自愈：存量/导入数据里的 operator 若不在选项集内，下拉会显示空白，
 * 用户看不出这条条件到底在算什么。补一个原值选项，至少不隐藏现状。
 *
 * 刻意**不**把未知值变成可选入口：后端对未知算子一律按 equalTo 处理
 * （mock_router._check_condition 末尾 return actual_str == expected_str），
 * 提供可选项等于允许用户创建会被静默算错的条件。
 */
export function resolveOperatorOptions(
  options: { label: string; value: string }[],
  current: string,
): { label: string; value: string }[] {
  if (!current || options.some(o => o.value === current)) return options
  return [...options, { label: `${current}（未知）`, value: current }]
}

export function matchValuePlaceholder(op: string): string {
  if (op === 'matches') return '输入正则表达式，如 ^\\d+$'
  return '输入匹配值'
}

/** Aa（忽略大小写）只对字面比较算子有意义：存在性判断与它无关 */
export function showsCaseToggle(op: string): boolean {
  return ['equalTo', 'notEqual', 'contains', 'notContains'].includes(op)
}

/** 「测」按钮只在正则算子下出现 */
export function showsRegexTest(op: string): boolean {
  return op === 'matches'
}

/** 存在/不存在不比对值，此时不渲染值输入框 */
export function showsValueInput(op: string): boolean {
  return !['absent', 'exists'].includes(op)
}
