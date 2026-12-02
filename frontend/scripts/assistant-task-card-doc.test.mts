/**
 * 任务卡文档化摘要 + 状态图标纯函数测试（2026-11-16）。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/assistant-task-card-doc.test.mts
 *
 * 断言两个方向：
 * - 该拆的形态必须拆（旧内联块、括号/粗体/标题、英文别名）；
 * - 不该拆的正文不能误伤（正文里的「计划」二字、无标记纯文本）。
 */
import {
  renderPlanSummaryDoc,
  splitPlanSummary,
} from '../src/components/assistant/planSummary.ts'
import { statusSpins, statusVisual } from '../src/components/assistant/taskStatus.ts'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { fails++; console.error(`✗ ${label}`) }
}
function eq(actual: unknown, expected: unknown, label: string) {
  const ok = JSON.stringify(actual) === JSON.stringify(expected)
  if (ok) { pass++; console.log(`✓ ${label}`) }
  else {
    fails++
    console.error(`✗ ${label}`)
    console.error(`  实际=${JSON.stringify(actual)} 期望=${JSON.stringify(expected)}`)
  }
}

console.log('\n== 计划摘要：旧内联格式 ==')
const legacy = '「计划」当前预览为空，我准备补上示例内容。 「将执行」1. 更新响应模板：返回成功提示与随机用户名。 「注意」默认按 JSON 格式、状态码 200 生成。'
eq(splitPlanSummary(legacy), [
  { kind: 'plan', body: '当前预览为空，我准备补上示例内容。' },
  { kind: 'steps', body: '1. 更新响应模板：返回成功提示与随机用户名。' },
  { kind: 'note', body: '默认按 JSON 格式、状态码 200 生成。' },
], '旧内联三块：按「计划」「将执行」「注意」切开且去掉标记')

const truncated = splitPlanSummary(legacy.slice(0, 60))
eq(truncated.map((section) => section.kind), ['plan', 'steps', 'note'],
  '截断摘要（120 字上限）不丢已闭合的小节')
yes(truncated.every((section) => !/[「」【】]/.test(section.body)),
  '截断摘要的小节正文不残留标记符号')

console.log('\n== 计划摘要：兼容形态 ==')
eq(splitPlanSummary('【计划】先建接口\n【注意】不可回滚'), [
  { kind: 'plan', body: '先建接口' },
  { kind: 'note', body: '不可回滚' },
], '全角方括号【】')
eq(splitPlanSummary('**计划** 先查数据\n**将执行** 1. 建模板'), [
  { kind: 'plan', body: '先查数据' },
  { kind: 'steps', body: '1. 建模板' },
], '粗体标记 **计划**')
eq(splitPlanSummary('### 计划\n先建接口\n### 将执行\n1. 建模板\n### 注意\n不可回滚'), [
  { kind: 'plan', body: '先建接口' },
  { kind: 'steps', body: '1. 建模板' },
  { kind: 'note', body: '不可回滚' },
], 'Markdown 标题形态（新任务可平滑升级）')
eq(splitPlanSummary('**Plan** Build it.\n**What I will do** 1. Create the API.\n**Note** Keep JSON.'), [
  { kind: 'plan', body: 'Build it.' },
  { kind: 'steps', body: '1. Create the API.' },
  { kind: 'note', body: 'Keep JSON.' },
], '英文别名（Plan / What I will do / Note）')
eq(splitPlanSummary('前言一句。\n「计划」先建接口'), [
  { kind: 'other', body: '前言一句。' },
  { kind: 'plan', body: '先建接口' },
], '首个标记前的前言归 other，不被丢弃')
eq(splitPlanSummary('﻿### 计划\n先建接口'), [
  { kind: 'plan', body: '先建接口' },
], '行首 BOM 不影响标题分节')
eq(splitPlanSummary(' ### 将执行\n1. 建模板'), [
  { kind: 'steps', body: '1. 建模板' },
], '行首 NBSP 不影响标题分节')
eq(splitPlanSummary('　### 注意\n不可回滚'), [
  { kind: 'note', body: '不可回滚' },
], '行首全角空格不影响标题分节')
eq(splitPlanSummary('### **计划**\n先建接口'), [
  { kind: 'plan', body: '先建接口' },
], '标题 + 粗体混合：### 不残留到正文')
eq(splitPlanSummary('**计划：**先建接口'), [
  { kind: 'plan', body: '先建接口' },
], '冒号写进粗体标记也能识别')
eq(splitPlanSummary('「将执行」：\n1. 建模板'), [
  { kind: 'steps', body: '1. 建模板' },
], '标记外的冒号归分隔符，不留在正文')
const fenced = splitPlanSummary('「计划」\n```\n「注意」这是代码，不分节\n```\n「注意」尾部')
eq(fenced.map((section) => section.kind), ['plan', 'note'],
  '围栏代码块里的「注意」不触发分节')
yes(fenced[0]?.body.includes('```') && fenced[0]?.body.includes('「注意」这是代码，不分节'),
  '围栏代码块原样保留在上一节正文里')

console.log('\n== 计划摘要：不该拆的形态 ==')
eq(splitPlanSummary('这个计划很好，注意不要回滚。'), [
  { kind: 'other', body: '这个计划很好，注意不要回滚。' },
], '正文里的「计划」「注意」二字不触发分节')
eq(splitPlanSummary('   '), [], '空白摘要返回空数组')
eq(splitPlanSummary(null), [], 'null 摘要返回空数组')

console.log('\n== 计划摘要：安全渲染 ==')
const labels = { plan: '计划', steps: '将执行', note: '注意' }
const html = renderPlanSummaryDoc(legacy, labels)
yes(html.includes('class="tsc-doc-sec"') && html.includes('class="tsc-doc-title"')
  && html.includes('class="tsc-doc-body"'), '渲染出小节/小标题/缩进正文结构')
yes(html.includes('>计划<') && html.includes('>将执行<') && html.includes('>注意<'),
  '三个小标题按 i18n 文案输出')
const injected = renderPlanSummaryDoc('「计划」<img src=x onerror=alert(1)>', labels)
yes(!injected.includes('<img') && injected.includes('&lt;img'), '模型正文里的原始 HTML 被转义')
const labelInjected = renderPlanSummaryDoc('「计划」正文', {
  plan: '<b>计划</b>', steps: 'S', note: 'N',
})
yes(!labelInjected.includes('<b>') && labelInjected.includes('&lt;b&gt;'), '小标题文案也走转义（i18n 被污染不执行）')
eq(renderPlanSummaryDoc('', labels), '', '空摘要不产生空文档壳')

console.log('\n== 计划摘要：内联编号列表归一 ==')
// 用户实拍：模型把 4 项编号压成一行；渲染后必须是 4 个列表项，且首项序号
// 不被「单项列表去序号」规则吃掉。
const inlineFour = '「将执行」1. 新建项目（默认名称“时间戳演示项目”）。2. 在项目中创建接口 GET /timestamp。3. 创建全局变量 current_timestamp。4. 创建“默认响应”模板。'
const inlineHtml = renderPlanSummaryDoc(inlineFour, labels)
eq((inlineHtml.match(/<li>/g) || []).length, 4, '内联 4 项编号拆成 4 个列表项')
yes(inlineHtml.includes('<ol>'), '编号列表使用 <ol>（序号由标签提供）')
yes(/<li>新建项目（默认名称/.test(inlineHtml), '首项序号由列表项承担，正文不残留 "1."')

// 模型写法不统一：分隔符、空白、括号都可能是全角/半角混用，但只要是
// 1→2→3 连续序列就应逐行。全角「）」不是 CommonMark 列表标记，归一成「)」。
const variants: Array<[string, string, number]> = [
  ['逗号分隔', '「将执行」1. 新建项目，2. 创建接口，3. 创建变量，4. 创建模板。', 4],
  ['分号分隔', '「将执行」1. 新建项目；2. 创建接口；3. 创建变量；4. 创建模板。', 4],
  ['全角空格', '「将执行」1.　新建项目。2.　创建接口。3.　创建变量。4.　创建模板。', 4],
  ['NBSP', '「将执行」1.\u00a0新建项目。2.\u00a0创建接口。3.\u00a0创建变量。4.\u00a0创建模板。', 4],
  ['全角右括号', '「将执行」1. 新建项目。2）创建接口。3）创建变量。4）创建模板。', 4],
  ['引导句后接列表', '「将执行」将按以下步骤执行：1. 新建项目。2. 创建接口。3. 创建变量。', 3],
]
for (const [name, text, count] of variants) {
  const html = renderPlanSummaryDoc(text, labels)
  eq((html.match(/<li>/g) || []).length, count, `${name}：${count} 项逐行`)
}

const multiline = '「将执行」\n1. 甲。\n2. 乙。\n3. 丙。\n4. 丁。'
const multilineHtml = renderPlanSummaryDoc(multiline, labels)
eq((multilineHtml.match(/<li>/g) || []).length, 4, '已多行的列表保持 4 项')

// 不连续就不拆：小数/日期/版本号进了 <ol> 会被浏览器按顺序重新编号，
// 等于静默篡改原文数字（审计 P1-2 实拍：3.0 变 2.0、11.16 变第 2 项）。
const numerics: Array<[string, string, string]> = [
  ['版本号', '「将执行」1. 先备份当前配置。3. 0 版本将不再支持旧格式，需要迁移。', '3. 0 版本'],
  ['日期', '「将执行」1. 先检查配置。11. 16 是发布日，届时更新模板。', '11. 16 是发布日'],
  ['小数', '「将执行」1. 确认当前版本为 2. 0。3. 5 秒后自动重启。', '3. 5 秒后自动重启'],
]
for (const [name, text, kept] of numerics) {
  const html = renderPlanSummaryDoc(text, labels)
  yes(!html.includes('<ol>') && html.includes(kept), `${name}：不拆成列表且原文数字不变`)
}

// 四位年份不能被当成「26.」这类两位数标记（普通正文里更要逐字保留；
// 列表项内部的「2026. 11.」是 marked 自己的嵌套列表口径，不归这里管）。
const yearHtml = renderPlanSummaryDoc('「计划」会议定于 2026. 11. 16 发布。', labels)
yes(!yearHtml.includes('<ol>') && yearHtml.includes('2026. 11. 16 发布'),
  '四位数年份不被当成列表编号，原文逐字保留')

// 围栏代码块内的「。2. 3. 4.」不是列表分项：块内序列比块外长，屏蔽失败时
// 拆分器会选中块内那段（变异实证）。
const fenceHtml = renderPlanSummaryDoc(
  '「将执行」1. 先看示例。2. 再执行：\n```\n返回 1。2. 继续。3. 再继续。4. 结束\n```', labels,
)
yes(fenceHtml.includes('返回 1。2. 继续。3. 再继续。4. 结束'),
  '围栏代码块内的编号文本逐字保留')
eq((fenceHtml.match(/<li>/g) || []).length, 2, '围栏外的内联列表照常拆')

const prose = '「计划」当前版本 2. 0，预计 3. 5 秒完成。'
const proseHtml = renderPlanSummaryDoc(prose, labels)
// 序列必须从 1 开始：`3. 0 版本，4. 0 版本` 自身递增，但不是列表项；
// 一旦拆进 <ol>，浏览器重新编号会把 3.0 显示成 2.0（审计 P1-1）。
const versionSeqHtml = renderPlanSummaryDoc(
  '「将执行」1. 先备份当前配置。3. 0 版本将不再支持旧格式，4. 0 版本需要迁移。', labels,
)
yes(!versionSeqHtml.includes('<ol>') && versionSeqHtml.includes('4. 0 版本需要迁移'),
  '连续版本号不从 1 开始：不拆列表且数字不变')

const dateSeqHtml = renderPlanSummaryDoc(
  '「将执行」1. 更新文档。2. 备份配置。3. 通知团队。发布日期：11. 16，12. 17，13. 18，14. 19。', labels,
)
eq((dateSeqHtml.match(/<li>/g) || []).length, 3, '日期序列不压过真正的列表')
yes(dateSeqHtml.includes('发布日期：11. 16'), '日期数字不会被当成列表项重新编号')

// 伪造围栏哨兵：NUL 在入口剥掉，模型文本无法命中 fenceToken（审计 P1-2）。
const forgedHtml = renderPlanSummaryDoc(
  '「计划」正文A\n\u0000FENCE0\u0000\n「注意」正文B\n```\n危险内容\n```', labels,
)
eq((forgedHtml.match(/危险内容/g) || []).length, 1, '伪造哨兵不能复制代码块')
const floodedHtml = renderPlanSummaryDoc('「计划」' + '\u0000FENCE0\u0000'.repeat(50), labels)
yes(floodedHtml.length < 1000 && !floodedHtml.includes('<pre>'),
  `伪造哨兵不能指数放大输出（实际 ${floodedHtml.length} 字符）`)

// 围栏闭合必须整行只有围栏：代码里的 ```js 不是闭合（审计 P2-2）。
const jsFenceHtml = renderPlanSummaryDoc(
  '「将执行」1. 先看示例。\n```\ncode\n```js\n1. 甲。2. 乙。3. 丙。', labels,
)
yes(jsFenceHtml.includes('```js\n1. 甲。2. 乙。3. 丙。') && !jsFenceHtml.includes('<ol>'),
  '伪闭合围栏后的编号仍在代码块内')

// 行内代码与表格单元格不是列表分项（审计 P2-3）。
const inlineCodeHtml = renderPlanSummaryDoc('「将执行」1. 看 `a。2. b` 的结果。', labels)
yes(!inlineCodeHtml.includes('<ol>') && inlineCodeHtml.includes('a。2. b'), '行内代码里的编号不拆')
const tableHtml = renderPlanSummaryDoc(
  '「将执行」\n| 说明 |\n| --- |\n| 步骤。1. 建接口。2. 建模板 |', labels,
)
yes(tableHtml.includes('<table>') && tableHtml.includes('步骤。1. 建接口。2. 建模板')
  && !tableHtml.includes('<ol>'), '表格行里的编号不拆')

yes(!proseHtml.includes('<ol>') && proseHtml.includes('2. 0'),
  '普通正文中的数字不触发拆分')

// 单个编号不构成序列：正文里的「。1.」可能是句子的一部分。
const proseMid = '「计划」先确认接口现状。1. 其后补充说明。'
const proseMidHtml = renderPlanSummaryDoc(proseMid, labels)
yes(proseMidHtml.includes('1. 其后补充说明'), '单项编号不拆行')

const inlineOne = '「将执行」1. 只建一个模板。'
const oneHtml = renderPlanSummaryDoc(inlineOne, labels)
yes(!oneHtml.includes('<ol>') && oneHtml.includes('只建一个模板'),
  '单项编号仍按段落展示（不出现 1. 噪声）')

console.log('\n== 状态图标语义 ==')
eq(statusVisual('completed'), { tone: 'success', icon: 'check' }, '完成 → 绿勾')
eq(statusVisual('blocked'), { tone: 'danger', icon: 'warning' }, '阻塞 → 红感叹号')
eq(statusVisual('failed'), { tone: 'danger', icon: 'close' }, '失败 → 红叉')
eq(statusVisual('cancelled'), { tone: 'warning', icon: 'close' }, '跳过（已取消）→ 黄叉')
eq(statusVisual('awaiting_approval'), { tone: 'warning', icon: 'clock' }, '等待审批 → 琥珀时钟')
eq(statusVisual('running'), { tone: 'primary', icon: 'loading' }, '执行中 → 蓝色旋转')
eq(statusVisual('pending'), { tone: 'muted', icon: 'clock' }, '待执行 → 灰色时钟')
eq(statusVisual('paused'), { tone: 'warning', icon: 'pause' }, '暂停 → 琥珀暂停')
eq(statusVisual('mystery'), { tone: 'muted', icon: 'help' }, '未知状态不猜，灰色问号兜底')
yes(statusSpins('running') && statusSpins('replanning') && !statusSpins('completed'),
  '只有运行类状态旋转')

console.log(`\n${fails === 0 ? 'PASS' : 'FAIL'} ${pass} passed, ${fails} failed`)
process.exitCode = fails === 0 ? 0 : 1
