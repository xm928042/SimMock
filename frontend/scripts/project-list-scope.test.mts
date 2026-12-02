/**
 * 项目列表「范围」筛选控件形态与查询触发守卫。
 *
 * 背景：
 *   - 2026-11-18：范围（全部/我创建的/我加入的/公开）由 el-tabs 改为查询栏下拉。
 *   - 2026-12-02：用户要求范围选中不再默认/自动查询，需点击「查询」按钮（或表单回车）
 *     才更新列表，与其余列表页查询栏一致；草稿态与已生效态分离，避免翻页/空态提前跳变。
 *
 * 判据（读源码形状，配合 test:audit-adaptive 的运行时验收）：
 *   1. 查询栏（.mp-query）里存在 label + el-select 的范围字段，且选项覆盖 4 个 scope；
 *   2. 范围下拉与 script 不得自动触发查询（无 @change/@update:model-value，无 watch(scope)）；
 *   3. 查询栏保留 form @submit.prevent="onQuery" 与查询按钮 native-type="submit"，仅查询/重置提交筛选；
 *   4. loadProjects 与 #empty 读取 appliedScope/appliedKeyword（非未提交草稿），value 仍与后端 view 同名。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/project-list-scope.test.mts
 */
import { readFileSync } from 'node:fs'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

const src = readFileSync(new URL('../src/views/ProjectListView.vue', import.meta.url), 'utf8')
const tpl = src.slice(0, src.indexOf('<script setup')).replace(/<!--[\s\S]*?-->/g, '')
const codeRaw = src.slice(src.indexOf('<script setup'))
const codeNoComments = codeRaw
  .replace(/\/\*[\s\S]*?\*\//g, '')
  .replace(/\/\/[^\n]*/g, '')
const query = /<div class="mp-sec mp-query">([\s\S]*?)<\/form>/.exec(tpl)?.[1] ?? ''
const emptySlot = /<template #empty>([\s\S]*?)<\/template>\s*<el-table-column/.exec(tpl)?.[1] ?? ''

yes(query.length > 0, '项目列表存在查询栏 .mp-query')

// 1) 关键字与下拉字段：label + el-input / el-select，且不自动触发查询
const keywordField = /<div class="mp-fld">\s*<span class="mp-fld-l">\{\{ t\('projects\.query\.keyword'\) \}\}<\/span>\s*<el-input([\s\S]*?)\/>/.exec(query)?.[1] ?? ''
yes(/v-model="keyword"/.test(keywordField), '关键字控件是 el-input 且绑定 keyword')
yes(
  !/(?:@input|@change|@clear|@update:model-value|@update:modelValue|v-on:input|v-on:change|v-on:clear|v-on:update:model-value)\s*=/.test(keywordField),
  '关键字输入框不绑定 input / change / clear 自动查询',
)
const scopeField = /<div class="mp-fld">\s*<span class="mp-fld-l">\{\{ t\('projects\.query\.scope'\) \}\}<\/span>\s*<el-select([\s\S]*?)<\/el-select>/.exec(query)?.[1] ?? ''
yes(/v-model="scope"/.test(scopeField), '范围控件是 el-select 且绑定 scope')
yes(
  !/(?:@change|@update:model-value|@update:modelValue|v-on:change|v-on:update:model-value|v-on:update:modelValue)\s*=/.test(scopeField),
  '范围下拉不绑定 change / update:model-value 自动查询（需点击查询按钮更新）',
)
yes(
  !/\bwatch(?:Effect)?\s*\([\s\S]{0,80}\b(?:scope|keyword)\b/.test(codeNoComments),
  '脚本不使用 watch 监听 scope / keyword 自动查询',
)
for (const s of ['all', 'mine', 'joined', 'public']) {
  yes(new RegExp(`value: '${s}' as const`).test(codeNoComments), `scopeOptions 含 ${s} 选项`)
  yes(new RegExp(`t\\('projects\\.scope\\.${s}'\\)`).test(codeNoComments), `${s} 选项 label 走 i18n`)
}

// 2) 查询栏触发入口（form 回车 + 原生 submit 查询按钮，避免 @click + submit 双触发）
const searchBtnMatch = /<el-button([^>]*)>[\s\S]*?t\('common\.action\.search'\)[\s\S]*?<\/el-button>/.exec(query)
const searchBtnAttrs = searchBtnMatch?.[1] ?? ''
yes(/<form class="mp-query-body" @submit\.prevent="onQuery">/.test(query), '查询栏表单绑定 @submit.prevent="onQuery"')
yes(
  /native-type="submit"/.test(searchBtnAttrs) && !/@click|v-on:click/.test(searchBtnAttrs),
  '查询按钮使用 native-type="submit"（确保多 input 表单内回车生效且点击只触发一次 onQuery）',
)

// 3) 旧形态彻底退场（模板 + 样式）
yes(!/el-tabs|scope-tabs|mp-scope|el-tab-pane/.test(tpl), '模板不再使用 tab 式范围切换')
yes(!/el-tabs|scope-tabs|mp-scope|el-tab-pane/.test(codeRaw), '脚本与样式不再残留 tab 式范围切换')

// 3b) 仅 2 个查询条件，直接常显，不再带「展开筛选」开关与收起状态。
yes(!/(?:au|lg)-filter-toggle|mp-filter-toggle--all-fit/.test(tpl),
    '页头不再带展开筛选开关（仅 2 个查询条件直接常显）')
yes(!/au-fld-extra|v-show="filterExpanded"/.test(query),
    '范围字段常显，不再挂 au-fld-extra 或 v-show="filterExpanded"')
yes(!/\bfilterExpanded\b/.test(codeNoComments), '脚本不再残留 filterExpanded 状态')

// 4) 查询 / 重置 / 已生效状态语义
const onQueryBody = /function onQuery\(\)\s*\{([\s\S]*?)\n\}/.exec(codeNoComments)?.[1] ?? ''
const onResetBody = /function onResetFilters\(\)\s*\{([\s\S]*?)\n\}/.exec(codeNoComments)?.[1] ?? ''
const loadBody = /async function loadProjects\(\)\s*\{([\s\S]*?)\n\}/.exec(codeNoComments)?.[1] ?? ''

yes(
  /appliedScope\.value\s*=\s*scope\.value/.test(onQueryBody)
    && /appliedKeyword\.value\s*=\s*keyword\.value\.trim\(\)/.test(onQueryBody)
    && /page\.value\s*=\s*1/.test(onQueryBody)
    && /loadProjects\(\)/.test(onQueryBody),
  'onQuery 提交 appliedScope / appliedKeyword 并回第一页后查询',
)
yes(
  /keyword\.value\s*=\s*''/.test(onResetBody)
    && /scope\.value\s*=\s*'all'/.test(onResetBody)
    && /appliedKeyword\.value\s*=\s*''/.test(onResetBody)
    && /appliedScope\.value\s*=\s*'all'/.test(onResetBody)
    && /page\.value\s*=\s*1/.test(onResetBody)
    && /loadProjects\(\)/.test(onResetBody),
  'onResetFilters 重置草稿与已生效筛选条件、回第一页并查询',
)
yes(
  /appliedScope\.value/.test(loadBody)
    && /appliedKeyword\.value/.test(loadBody)
    && /\.\.\.\(currentScope === 'all' \? \{\} : \{ view: currentScope \}\)/.test(loadBody)
    && /\.\.\.\(q \? \{ search: q \} : \{\}\)/.test(loadBody)
    && !/\bscope\.value\b/.test(loadBody)
    && !/\bkeyword\.value\b/.test(loadBody),
  'loadProjects 读取 appliedScope / appliedKeyword 拼 view 与 search 参数，不直接读未提交草稿',
)
yes(
  emptySlot.length > 0
    && /appliedKeyword/.test(emptySlot)
    && /appliedScope === 'joined'/.test(emptySlot)
    && /appliedScope === 'mine'/.test(emptySlot)
    && /appliedScope === 'public'/.test(emptySlot)
    && !/\bkeyword\b|\bscope\b/.test(emptySlot.replace(/appliedKeyword|appliedScope|\bkeyword\s*:/g, '')),
  '#empty 空态提示读取 appliedScope / appliedKeyword，不在未点查询前提前跳变',
)

if (fails > 0) {
  console.error(`\n${fails} 条断言失败`)
  process.exitCode = 1
} else {
  console.log(`\n${pass} 条断言全部通过`)
}
