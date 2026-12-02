/**
 * 澄清草稿与提交纯逻辑守卫。
 *
 * 澄清区不再只有文本框：下拉/数字/开关的"有没有填"必须按值类型判断——
 * number 0 是有效答案，空串不是。这里是唯一判据，组件只做渲染。
 */
import {
  buildClarificationAnswers, canSubmitClarifications, isDraftFilled,
} from '../src/components/assistant/clarificationDrafts.ts'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

const q = (over: Record<string, unknown> = {}) => ({
  key: 's.project_id', required: true, step_id: 's', field_path: 'input.project_id', ...over,
})

console.log('\n== isDraftFilled：按值类型判断 ==')
yes(isDraftFilled(0), '数字 0 算已填（不是空值）')
yes(isDraftFilled(12), '数字 12 算已填')
yes(isDraftFilled('x'), '非空字符串算已填')
yes(!isDraftFilled(''), '空字符串不算已填')
yes(!isDraftFilled('   '), '纯空白不算已填')
yes(isDraftFilled(false), '布尔 false 也算已填（开关的"否"是有效答案）')
yes(!isDraftFilled(null), 'null 不算已填')
yes(!isDraftFilled(undefined), 'undefined 不算已填')
yes(!isDraftFilled(Number.NaN), 'NaN 不算已填')

console.log('\n== canSubmitClarifications：分批提交与契约完整性 ==')
yes(!canSubmitClarifications([], {}), '没有问题不可提交')
yes(
  !canSubmitClarifications([q()], { 's.project_id': '' }),
  '必填未填不可提交',
)
yes(
  canSubmitClarifications([q()], { 's.project_id': 3 }),
  '填了一项即可提交',
)
yes(
  canSubmitClarifications([q(), q({ key: 's.api_id', field_path: 'input.api_id', ready: false })], {
    's.project_id': 3,
  }),
  '部分可答时允许提交（目标项未就绪不影响已就绪项）',
)
yes(
  canSubmitClarifications([q()], { 's.project_id': 0 }),
  '数字 0 可作为答案提交',
)
yes(
  !canSubmitClarifications([q({ step_id: null })], { 's.project_id': 3 }),
  '只有缺 step_id 的 display-only 问题时没有可提交项',
)
yes(
  !canSubmitClarifications([q({ field_path: null })], { 's.project_id': 3 }),
  '只有缺 field_path 的 display-only 问题时没有可提交项',
)
yes(
  canSubmitClarifications(
    [q(), q({ key: 'display.only', step_id: null, field_path: null })],
    { 's.project_id': 3 },
  ),
  '可答项与 display-only required 并存时，可答项仍可提交',
)
yes(
  !canSubmitClarifications([q({ required: false, step_id: null })], {
    's.project_id': 3,
  }),
  '只有非必填 display-only 问题时没有可提交项',
)
yes(
  canSubmitClarifications(
    [q(), q({ key: 'optional.display', required: false, step_id: null })],
    { 's.project_id': 3 },
  ),
  '可答项与非必填 display-only 并存时，可答项仍可提交',
)

console.log('\n== buildClarificationAnswers：只收已就绪且已填 ==')
yes(
  JSON.stringify(buildClarificationAnswers(
    [q(), q({ key: 'display.only', step_id: null, field_path: null })],
    { 's.project_id': 3, 'display.only': 'ignored' },
  )) === JSON.stringify({ 's.project_id': 3 }),
  'display-only 草稿不进入提交体',
)
yes(
  JSON.stringify(buildClarificationAnswers([q()], { 's.project_id': '  3 ' })) ===
    JSON.stringify({ 's.project_id': '3' }),
  '字符串 trim 后提交',
)
yes(
  JSON.stringify(buildClarificationAnswers([q()], { 's.project_id': 0 })) ===
    JSON.stringify({ 's.project_id': 0 }),
  '数字保持 number，0 不被丢弃',
)
yes(
  JSON.stringify(
    buildClarificationAnswers([q(), q({ key: 's.api_id', ready: false })], {
      's.project_id': 3,
      's.api_id': 9,
    }),
  ) === JSON.stringify({ 's.project_id': 3 }),
  'ready=false 的草稿不进入 answers',
)
yes(
  JSON.stringify(
    buildClarificationAnswers([q(), q({ key: 's.api_id' })], {
      's.project_id': 3,
      's.api_id': '',
    }),
  ) === JSON.stringify({ 's.project_id': 3 }),
  '未填的空串不进入 answers',
)
yes(
  JSON.stringify(buildClarificationAnswers([q({ control: 'switch' })], {
    's.project_id': false,
  })) === JSON.stringify({ 's.project_id': false }),
  '开关 false 也要提交（不能被当成"没填"）',
)

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) {
  process.exitCode = 1
  console.error('存在失败断言')
} else {
  console.log('全部通过')
}
