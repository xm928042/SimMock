/**
 * 任务卡表单化守卫（2026-11-07；Ruling 13/14）。
 *
 * 用户裁决：审批卡的「查看 / 编辑计划 JSON」不是给普通用户看的——改为按
 * 执行该步骤所需字段生成业务表单，默认不展开，只有新增类步骤在「批准步骤」
 * 旁出现「修改」。本守卫钉四件事：
 *   1. JSON 编辑器与其状态彻底移除（不是隐藏）；
 *   2. 关键值（项目名/编码等）以 key_values 标签突出显示；
 *   3. 字段清单来自后端 step.form（前端不手写第二份字段表）；
 *   4. 七种控件、跨端一致与中英文案齐全。
 *
 * Ruling 13：这里仍是源码静态守卫（无 SFC 挂载设施），但数据源 id 类型
 * 保留、代码块折叠与单字段脏判定抽到 utils/stepInputValue.ts 后在本文件
 * 直接 import 真跑；模板接线用源码断言钉住。变异必须落在实现上再复跑。
 */
import { existsSync, readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import zhAssistant from '../src/locales/zh-CN/aiAssistant.ts'
import enAssistant from '../src/locales/en/aiAssistant.ts'
import {
  CODE_FOLD_CHARS, CODE_FOLD_LINES, codeLineCount, foldCode, isCodeCollapsible,
  isStepFieldChanged, optionLabel, optionValue, selectRawValue,
} from '../src/utils/stepInputValue.ts'
import { bodyOf, countOf, stripComments } from './guard-source.mts'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

const root = fileURLToPath(new URL('..', import.meta.url))
const read = (p: string) => readFileSync(`${root}${p}`, 'utf8')

console.log('\n== stepInputValue：select 保留 number 与代码块折叠（纯函数真跑）==')
const utilPath = 'src/utils/stepInputValue.ts'
yes(existsSync(`${root}${utilPath}`), 'stepInputValue.ts 存在')
const util = existsSync(`${root}${utilPath}`) ? stripComments(read(utilPath)) : ''
yes(optionValue('x') === 'x', "optionValue('x') 字符串选项原样")
const numericOption = optionValue({ value: 4, label: '库' })
yes(numericOption === 4 && typeof numericOption === 'number',
  'optionValue 数字 value=4 仍是 number（不是 "4"）')
yes(optionValue({ value: '4', label: '库' }) === '4',
  'optionValue 字符串 value="4" 原样')
yes(optionLabel('x') === 'x', "optionLabel('x') 字符串选项原样")
yes(optionLabel({ value: 4, label: '本地开发库' }) === '本地开发库',
  'optionLabel 对象选项取 label')
const rawNumber = selectRawValue({ datasource_id: 4 }, 'datasource_id')
yes(rawNumber === 4 && typeof rawNumber === 'number',
  'selectRawValue number 4 原样（关键：不得 String 化为 "4"）')
yes(selectRawValue({ datasource_id: '4' }, 'datasource_id') === '4',
  'selectRawValue 字符串 "4" 原样')
for (const [label, value] of [
  ['缺失', {}],
  ['null', { datasource_id: null }],
  ['undefined', { datasource_id: undefined }],
  ['boolean', { datasource_id: true }],
  ['对象', { datasource_id: { id: 4 } }],
] as const) {
  yes(selectRawValue(value as Record<string, unknown>, 'datasource_id') === undefined,
    `selectRawValue ${label} → undefined（非标量防御性兜底）`)
}

/* 测试数据写死 12 行/2000 字符，不从实现常量派生：常量被改大时，
 * 若测试样本跟着变，折叠断言会跟着实现一起变绿（自我确认）。 */
const EXPECTED_FOLD_LINES = 12
const EXPECTED_FOLD_CHARS = 2000
const twelveLines = Array.from({ length: EXPECTED_FOLD_LINES }, (_, i) => `L${i}`).join('\n')
const thirteenLines = `${twelveLines}\nL12`
yes(CODE_FOLD_LINES === EXPECTED_FOLD_LINES, 'CODE_FOLD_LINES 固定为 12 行')
yes(CODE_FOLD_CHARS === EXPECTED_FOLD_CHARS, 'CODE_FOLD_CHARS 固定为 2000 字符')
yes(codeLineCount(`${twelveLines}\n`) === 12, '12 行+尾换行按 12 行算（末尾空串不计）')
yes(!isCodeCollapsible(`${twelveLines}\n`), '12 行+尾换行不折叠（C：尾换行不算第 13 行）')
yes(isCodeCollapsible(thirteenLines), '13 行代码可折叠')
yes(isCodeCollapsible('a\n'.repeat(12) + 'x'), "isCodeCollapsible('a\\n'.repeat(12)+'x') 为 true（13 行）")
const crThirteen = Array.from({ length: 13 }, (_, i) => `行${i}`).join('\r')
yes(codeLineCount(crThirteen) === 13 && isCodeCollapsible(crThirteen),
  '\\r 分隔 13 行/CJK 文本可折叠（C：统一换行 token 化）')
const crlfThirteen = Array.from({ length: 13 }, (_, i) => `行${i}`).join('\r\n')
yes(codeLineCount(crlfThirteen) === 13 && isCodeCollapsible(crlfThirteen),
  '\\r\\n 分隔 13 行按同一行数口径（C）')
const singleLine20k = 'x'.repeat(20_000)
yes(isCodeCollapsible(singleLine20k), '单行 20k 字符可折叠（C：字符数阈值）')
yes(foldCode(singleLine20k) === singleLine20k.slice(0, EXPECTED_FOLD_CHARS)
  && foldCode(singleLine20k).length === EXPECTED_FOLD_CHARS,
  '单行 20k 折叠为前 2000 个原文字符（C）')
yes(foldCode(thirteenLines) === twelveLines,
  'foldCode 只保留前 12 行且内容逐字一致')
yes(foldCode(twelveLines) === twelveLines, 'foldCode 短代码原样返回')
yes(/codeLineCount\(text\) > CODE_FOLD_LINES \|\| text\.length > CODE_FOLD_CHARS/.test(util)
  && /slice\(0, CODE_FOLD_CHARS\)/.test(util)
  && /slice\(0, CODE_FOLD_LINES\)/.test(util),
  'isCodeCollapsible/foldCode 共用两个阈值，不手写 12/2000 的第二份实现')

console.log('\n== stepInputValue：isStepFieldChanged 类型敏感（纯函数真跑）==')
yes(isStepFieldChanged(4, '4') === true, '4 vs "4" 必须判脏（L：不得 String 化）')
yes(isStepFieldChanged(null, undefined) === false
  && isStepFieldChanged(undefined, '') === false
  && isStepFieldChanged(null, '') === false,
  'null/undefined/空串三者之间等价（L）')
yes(isStepFieldChanged('SELECT 1', 'SELECT 2') === true,
  "'SELECT 1' vs 'SELECT 2' 判脏（L）")
yes(isStepFieldChanged({ a: 1, b: 2 }, { b: 2, a: 1 }) === false,
  '对象顺序不同但内容相同 → 不判脏（L）')
yes(isStepFieldChanged([1, 2], [1, 2]) === false
  && isStepFieldChanged([1, 2], [2, 1]) === true,
  '数组按内容/顺序比较（L）')
const changeBody = bodyOf(util, 'export function isStepFieldChanged(')
yes(/Object\.is\(/.test(changeBody) && !/String\(/.test(changeBody),
  'isStepFieldChanged 实现不含 String(（变异改回 String 比较必红）')

console.log('== TaskStepCard：JSON 编辑器已移除 ==')
const cardPath = 'src/components/assistant/TaskStepCard.vue'
yes(existsSync(`${root}${cardPath}`), 'TaskStepCard.vue 存在')
const card = existsSync(`${root}${cardPath}`) ? stripComments(read(cardPath)) : ''
yes(!/planDraft/.test(card), 'planDraft 状态已移除（空 textarea 的根因）')
yes(!/updateV2TaskPlan/.test(card), 'updateV2TaskPlan 导入/调用已移除')
yes(!/v2EditPlan/.test(card), '「查看 / 编辑计划 JSON」入口已移除')
yes(!/tsc-plan-edit/.test(card), '计划编辑区样式与节点已移除')

console.log('\n== TaskStepCard：关键值标签 ==')
yes(/step\.form\?\.key_values/.test(card), '渲染 step.form.key_values 关键值标签')

console.log('\n== TaskStepCard：按后端字段生成表单 ==')
yes(/<StepInputForm\b/.test(card), '步骤卡使用 StepInputForm')
yes(/from '@\/components\/assistant\/StepInputForm\.vue'/.test(card),
  'StepInputForm 从同目录组件导入')
yes(/step\.form\?\.fields/.test(card), '字段清单来自后端 step.form.fields（前端不手写第二份）')
const canEdit = card.match(/function canEditStep[\s\S]*?\n\}/)?.[0] ?? ''
yes(
  /awaiting_approval/.test(canEdit) && /step\.form\?\.fields/.test(canEdit),
  '「修改」只出现在可保存且带表单的步骤（待审批/阻塞/失败；删除类/笼统步骤没有）',
)
// 2026-11-23：查看入口从动作行移到步骤标题行（图标按钮）——420px 停靠宽度下
// 「说明问题 + 查看 + 批准」三个按钮放不下，批准会被折到第二行。
// 断言必须钉住**位置**：只匹配 v-if 邻近会漏掉「整块搬回动作行」（审计 P2）。
// 步骤头内部没有嵌套 div，可用首个 </div> 提取整块；同时全组件只允许这一处
// 模板调用点，若有人又在动作行加回第二个入口（数量变 2）也会红。
const stepHead = card.match(/<div class="tsc-step-head">[\s\S]*?<\/div>/)?.[0] ?? ''
yes(
  /v-if="step\.step_key === focusedStepKey && step\.form\?\.fields\?\.length"[\s\S]{0,640}toggleDetail\(step\)/.test(stepHead)
    && (card.match(/toggleDetail\(step\)/g) ?? []).length === 1,
  '「查看」入口固定在步骤标题行（全组件唯一调用点），点击只切换只读面板',
)
yes(/v-if="canEditStep\(step\) && !editMode\[step\.step_key\]"[\s\S]{0,200}startEdit\(step\)/.test(card),
  '「修改」只在只读面板内出现，且与 canEditStep 同条件')
yes(/:view-only="!editMode\[step\.step_key\]"/.test(card),
  '只有编辑态把 StepInputForm 切到可输入模式（默认只读查看）')
yes(/isStepModified\(step\)[\s\S]{0,160}form\.modified/.test(card),
  '修改后保留 preview 并标注「AI 原描述，已修改」')
yes(/!task\.steps\.length/.test(card) && /form\.continueChat/.test(card),
  '0 步任务给出「继续对话 / 补充上下文」入口')
const modifiedBody = bodyOf(card, 'function isStepModified(')
const dirtyBody = bodyOf(card, 'function dirtyStepPatch(')
yes(/isStepFieldChanged\(/.test(modifiedBody) && !/String\(/.test(modifiedBody),
  'isStepModified 调用单一真源、不再 String 比较（L）')
yes(/isStepFieldChanged\(/.test(dirtyBody) && !/String\(/.test(dirtyBody),
  'dirtyStepPatch 调用单一真源、不再 String 比较（L）')
// Task 8：import 改为多行（新增 foldCode/optionLabel 等），判据只钉真源模块。
yes(/import \{[\s\S]*?isStepFieldChanged[\s\S]*?\} from '@\/utils\/stepInputValue'/.test(card),
  'TaskStepCard import isStepFieldChanged（L）')

console.log('\n== TaskStepCard：task-updated 回写缓存 ==')
yes(/emit\('task-updated'/.test(card), 'TaskStepCard emit task-updated')
const dock = stripComments(read('src/components/assistant/AiAssistantDock.vue'))
yes(/@task-updated="onTaskUpdated"/.test(dock), 'Dock 监听 task-updated')
const onUpdated = dock.match(/function onTaskUpdated[\s\S]*?\n\}/)?.[0] ?? ''
yes(/taskCards\.value\.findIndex/.test(onUpdated) && /taskCards\.value\.splice/.test(onUpdated),
  'Dock 用最新任务替换 taskCards 缓存（重新挂载不回退旧快照）')

console.log('\n== StepInputForm：七种控件 ==')
const formPath = 'src/components/assistant/StepInputForm.vue'
yes(existsSync(`${root}${formPath}`), 'StepInputForm.vue 存在')
const form = existsSync(`${root}${formPath}`) ? stripComments(read(formPath)) : ''
yes(/fields\s*:/.test(form) && /modelValue\s*:/.test(form), 'props：fields + modelValue')
yes(/viewOnly\?: boolean/.test(form), 'props：viewOnly（只读查看）')
yes(/v-if="viewOnly"/.test(form) && /sif-view-text/.test(form),
  '只读模式渲染文本而不是可输入控件')
yes(/codeView = computed/.test(form) && /viewOnly === true && field\.control === 'code'/.test(form),
  '只读模式下 code 字段复用同一套折叠视图')
yes(/update:modelValue/.test(form), 'emit update:modelValue')
const controls = ['text', 'textarea', 'number', 'select', 'switch', 'code', 'readonly_code']
for (const control of controls) {
  yes(new RegExp(`control === '${control}'`).test(form), `支持 control='${control}'`)
}
const backendForms = readFileSync(fileURLToPath(new URL('../../backend/app/services/ai_assistant/v2/tool_forms.py', import.meta.url)), 'utf8')
const backendLiteral = backendForms.match(/Control = Literal\[([\s\S]*?)\]/)?.[1] ?? ''
const backendControls = [...backendLiteral.matchAll(/"([a-z_]+)"/g)].map((m) => m[1])
const api = read('src/api/aiAssistantV2.ts')
const unionLine = api.match(/control:\s*([^\n]+)/)?.[1] ?? ''
const unionControls = [...unionLine.matchAll(/'([a-z_]+)'/g)].map((m) => m[1])
yes(JSON.stringify([...unionControls].sort()) === JSON.stringify([...backendControls].sort()),
  '前端 V2FormField.control union 与后端 Control Literal 集合相等（A/不修项）')
yes(/field\.options/.test(form), 'select 选项来自后端 options（不写死）')
yes(/field\.readonly/.test(form), '引用字段按 readonly 渲染（只读回显）')
yes(/field\.secret/.test(form), 'secret 字段掩码显示')

/* 切出真正渲染的 select 分支（从 v-else-if 到 </el-select>）：分支内若还
 * 用 textValue 把 number 转成 string，下面的「无 textValue」断言必红。 */
const selectBranch = form.match(/v-else-if="field\.control === 'select'"[\s\S]*?<\/el-select>/)?.[0] ?? ''
yes(selectBranch.length > 0, '能定位 select 分支（源码断言不能为空串假绿）')
yes(/:model-value="selectRawValue\(modelValue, field\.name\)"/.test(selectBranch),
  'select :model-value 用 selectRawValue（保留 number 数据源 id）')
yes(/@update:model-value="\(value: string \| number \| undefined\) => patch\(field, value\)"/.test(selectBranch),
  'select patch 接受 string|number|undefined，不做 String 转换')
yes(!/textValue\(/.test(selectBranch), 'select 分支内无 textValue(（不得把 4 变成 "4"）')
yes(!/\bclearable\b/.test(selectBranch), 'select 分支无 clearable（E：不引入清空入口/空 patch）')
yes(!/el-select 清空时回传 undefined/.test(util),
  'stepInputValue 注释不再声称 clearable 回传 undefined（E）')
const optionTag = selectBranch.match(/<el-option[\s\S]*?\/>/)?.[0] ?? ''
yes(optionTag.length > 0 && /v-for="\(option, index\) in field\.options"/.test(optionTag),
  'el-option 仍遍历后端 options 并取 index（I）')
yes(/:key="`\$\{optionValue\(option\)\}:\$\{index\}`"/.test(optionTag)
  && /:label="optionLabel\(option\)"/.test(optionTag)
  && /:value="optionValue\(option\)"/.test(optionTag),
  'el-option key 带 index 防重复 value 复用 DOM；label/value 走单一真源（I）')
const patchBody = bodyOf(form, 'function patch(')
yes(/emit\('update:modelValue'/.test(patchBody) && !/String\(/.test(patchBody),
  'patch 原样回传 value，不做 String 转换')

const readonlyCodeBranch = form.match(/v-else-if="field\.control === 'readonly_code'"[\s\S]*?<\/div>/)?.[0] ?? ''
yes(readonlyCodeBranch.length > 0, 'readonly_code 分支存在（折叠按钮与 pre 同一个容器）')
yes(/<pre>/.test(readonlyCodeBranch), 'readonly_code 用只读 <pre>（不是可编辑输入框）')
yes(/class="sif-readonly-code"/.test(readonlyCodeBranch), 'readonly_code 容器带专用样式类')
yes(/v-if="field\.readonly && field\.control !== 'readonly_code'"/.test(form),
  'B：引用字段 readonly 短路不抢走 readonly_code 分支')
yes(/function readonlyDisplayText\(/.test(form)
  && countOf(form, 'return readonlyDisplayText(field)') >= 2
  && /function readonlyText\(/.test(form)
  && /function readonlyCodeText\(/.test(form),
  'G：readonlyText/readonlyCodeText/viewText 共用 readonlyDisplayText（secret/display_value 同源）')
yes(/codeView\[field\.name\]/.test(readonlyCodeBranch)
  && /view\.text/.test(readonlyCodeBranch)
  && /view\.collapsible/.test(readonlyCodeBranch),
  'K：模板消费一次 codeView 的 {text,collapsible}（不重复 textValue/split）')
yes(/const codeView = computed/.test(form)
  && /const collapsible = isCodeCollapsible\(raw\)/.test(form)
  && /const folded = collapsible \? foldCode\(raw\) : raw/.test(form),
  'K：codeView 由 computed 一次算出 isCodeCollapsible/foldCode')
yes(/CODE_FOLD_LINES/.test(form) && /CODE_FOLD_CHARS/.test(form)
  && /isCodeCollapsible\(/.test(form) && /foldCode\(/.test(form),
  'F：组件显式 import 两个阈值并真调用 isCodeCollapsible/foldCode（恒真守卫不可绕过）')
yes(!/reactive<Record<string, boolean>>\(\{\}\)[\s\S]*expanded\[field\.name\]/.test(form)
  && /\$\{name\}:\$\{raw\}/.test(form) && /\$\{field\.name\}:\$\{raw\}/.test(form),
  'H：展开态按字段名+文本指纹，文本变短/变化后自动失效（无 watch 副作用）')
yes(/toggleCode\(field\.name, view\.raw\)/.test(readonlyCodeBranch)
  && /form\.expandCode/.test(readonlyCodeBranch)
  && /form\.collapseCode/.test(readonlyCodeBranch),
  '折叠按钮翻转 expanded 并使用中英双语文案')
const readonlyStyle = form.match(/\.sif-readonly-code pre \{[^}]*\}/)?.[0] ?? ''
yes(readonlyStyle.length > 0 && /white-space:pre-wrap/.test(readonlyStyle)
  && /overflow-wrap:anywhere/.test(readonlyStyle),
  '只读 pre 样式含 white-space:pre-wrap 与 overflow-wrap:anywhere')
yes(/max-height:320px/.test(readonlyStyle) && /overflow:auto/.test(readonlyStyle),
  'D：只读 pre 有 max-height:320px 与 overflow:auto，超长内容不推出视口')
const codeBranch = form.match(/<el-input\s+v-else-if="field\.control === 'code'"[\s\S]*?\/>/)?.[0] ?? ''
yes(/<el-input/.test(codeBranch) && /type="textarea"/.test(codeBranch)
  && /@update:model-value/.test(codeBranch),
  "code 分支仍是 el-input + type=\"textarea\"（可编辑未丢）")
yes(!/collapsible_code/.test(form) && !/collapsible_code/.test(api)
  && !/collapsible_code/.test(backendForms),
  '不修项：不引入 collapsible_code 第二别名')

console.log('\n== 文档化只读/编辑面板（2026-11-16） ==')
yes(/<span class="sif-title">/.test(form) && /<div class="sif-body">/.test(form),
  '字段名做小标题、值/控件缩进成正文（只读与编辑同一文档节奏）')
yes(/\.sif-body \{[^}]*padding-left:9px[^}]*border-left:2px solid var\(--mp-color-border-light\)/.test(form),
  '正文缩进走左侧竖线（与卡片「将执行」块同口径）')
yes(/\.sif-title \{[^}]*font-size:10px[^}]*font-weight:700/.test(form),
  '字段小标题与卡片块标题同字号/字重')
const viewMdBranch = form.match(/v-else-if="field\.control === 'textarea'"[\s\S]*?<\/div>/)?.[0] ?? ''
yes(/class="sif-view-md"/.test(viewMdBranch)
  && /v-html="renderAssistantMarkdown\(viewText\(field\)\)"/.test(viewMdBranch),
  '只读 textarea 按安全 markdown 渲染（不再压成纯文本）')
yes(/\.sif-view-md :deep\(p \+ p\) \{ margin-top:6px; \}/.test(form),
  '面板 markdown 段落间距与卡片正文同口径')
// 2026-11-16 用户实拍：破折号「—」在中文语境里像数字「一」，空值改用明确文案。
yes(/viewText\(field\) \|\| t\('aiAssistant\.form\.emptyValue'\)/.test(form)
  && /class="sif-view-text is-empty">\{\{ t\('aiAssistant\.form\.emptyValue'\) \}\}/.test(form)
  && /sif-view-text\.is-empty/.test(form)
  && !/\|\| '—'/.test(form) && !/>—<\/span>/.test(form),
  '空字段显示「未填写」文案（不再用像「一」的破折号）')
yes(/isCodeField\(field\) && codeViewOf\(field\)\.text/.test(form),
  '空代码字段不渲染空代码框，回落空值文案')
// 变异实证（审计 P2-5）：只数 return readonlyDisplayText( 次数时，把 raw 来源
// 改成 textValue 仍全绿——只读查看会明文回显 secret/display_value。钉分流表达式。
yes(/const raw = field\.control === 'readonly_code'\s*\? readonlyCodeText\(field\)\s*: textValue\(field\)/.test(form),
  'codeView 的 raw 来源按控件分流：readonly_code 必须走掩码函数')
// 二轮审计 G1：只钉分流表达式时，把 readonlyCodeText 函数体改成 textValue
// 仍全绿（readonlyDisplayText 还有两处调用）。函数体也必须钉住。
const readonlyDisplayBody = bodyOf(form, 'function readonlyDisplayText(field: V2FormField): string')
const readonlyCodeBody = bodyOf(form, 'function readonlyCodeText(field: V2FormField): string')
yes(/field\.secret/.test(readonlyDisplayBody) && /field\.display_value/.test(readonlyDisplayBody),
  '只读展示先判 secret 与 display_value（目标对象只回显名称/掩码）')
yes(/return readonlyDisplayText\(field\)/.test(readonlyCodeBody),
  'readonly_code 复用只读掩码函数（不能绕过 secret/display_value）')
yes(/unresolvedOption/.test(form) && !/return hit \? optionLabel\(hit\) : raw/.test(form),
  'select 找不到 option 时显示占位文案，绝不回显内部 id（审计 P2-4）')
// 二轮审计 P2：只读态有兜底，编辑态 el-select 仍把裸 id 当选中标签。
const selectFallbackBody = bodyOf(form, 'function selectFallbackValue(field: V2FormField): string | number | null')
yes(/selectRawValue\(props\.modelValue, field\.name\)/.test(selectFallbackBody)
  && /field\.options\.some/.test(selectFallbackBody)
  && /String\(optionValue\(option\)\) === String\(raw\)/.test(selectFallbackBody)
  && /v-for="fallback in \[selectFallbackValue\(field\)\]"/.test(form)
  && /:label="t\('aiAssistant\.form\.unresolvedOption'\)"/.test(form)
  && /:value="fallback \?\? ''"/.test(form) && /disabled/.test(form),
  '编辑态下拉对未命中值渲染禁用的「不可用」选项，不露裸 id')

console.log('\n== 双语文案 ==')
function leaves(obj: Record<string, unknown>, prefix = ''): Map<string, string> {
  const out = new Map<string, string>()
  for (const [key, value] of Object.entries(obj)) {
    const path = prefix ? `${prefix}.${key}` : key
    if (typeof value === 'string') out.set(path, value)
    else if (value && typeof value === 'object') {
      for (const [k, v] of leaves(value as Record<string, unknown>, path)) out.set(k, v)
    }
  }
  return out
}
const zh = leaves(zhAssistant as Record<string, unknown>)
const en = leaves(enAssistant as Record<string, unknown>)
const required = [
  'form.project.code', 'form.project.name',
  'form.project.description', 'form.project.visibility',
  'form.api.method', 'form.api.path', 'form.api.name', 'form.api.description',
  'form.api.matchType',
  'form.example.name', 'form.example.statusCode', 'form.example.format',
  'form.example.body', 'form.example.upstreamApiId',
  'form.example.upstreamResponseField', 'form.example.outputField',
  'form.asset.name', 'form.asset.url', 'form.asset.delivery', 'form.asset.id',
  'form.edit', 'form.done', 'form.modified', 'form.continueChat',
  'form.continueChatHint', 'form.expandCode', 'form.collapseCode',
]
for (const key of required) {
  yes(zh.has(key) && en.has(key), `中英都有 ${key}`)
}
yes(zh.get('form.expandCode') === '展开全部'
  && zh.get('form.collapseCode') === '收起'
  && en.get('form.expandCode') === 'Show all'
  && en.get('form.collapseCode') === 'Collapse',
  '代码块折叠按钮中英文案按裁决钉住')
const cjk = /[一-鿿]/
const translated = required.filter((key) => en.has(key) && cjk.test(en.get(key) ?? ''))
yes(translated.length === 0,
  translated.length === 0 ? '英文表单文案无中文残留' : `英文缺译：${translated.join(', ')}`)

console.log('\n== api_example.create：HTML 上游正文字段 ==')
const forms = read('../backend/app/services/ai_assistant/v2/tool_forms.py')
const createForm = forms.match(/"api_example\.create":\s*ToolForm\([\s\S]*?\n    \),/)?.[0] ?? ''
const upstreamFields = [
  'response_format', 'response_body', 'upstream_api_id',
  'upstream_response_field', 'output_field',
]
for (const name of upstreamFields) {
  yes(new RegExp(`FormField\\(\\s*["']${name}["']`).test(createForm),
    `后端表单声明 ${name}`)
}
yes(new RegExp(`FormField\\(\\s*["']upstream_api_id["'][\\s\\S]{0,160}readonly\\s*=\\s*True`).test(createForm),
  'upstream_api_id 按只读引用回显，不暴露裸数字 id')
// 范围必须只覆盖 fields= 块：options=(...) 里现在合法地出现 "asset"。
// 旧写法 `createForm.split('fields=(')[1]` 会越过 fields 块把 options 也算进来，
// 加入 asset 格式选项后必然假红。
const createFieldNames = [...createForm.matchAll(
  /FormField\(\s*["']([^"']+)["']/g,
)].map((match) => match[1])
// 用前缀匹配而不是精确 `asset`：将来的 asset_id / asset_delivery 字段漂移
// 也必须被这条守卫抓住（只允许 asset 作为 response_format 的选项值）。
yes(!createFieldNames.some((name) => name.startsWith('asset')),
  '没有 asset/asset_id 等字段混进 api_example.create 表单')
const formatField = createForm.match(
  /FormField\(\s*["']response_format["'][\s\S]*?\)/,
)?.[0] ?? ''
yes(/options=\([^)]*["']asset["']/.test(formatField),
  'api_example.create 的 response_format 选项包含 asset')
const router = read('../backend/app/routers/ai_assistant.py')
const stepForm = router.match(/async def _step_form\([\s\S]*?\n\nasync def _v2_step_read/)?.[0] ?? ''
yes(
  /\$ref.*step_output/.test(stepForm)
  && /ref_labels\[name\]/.test(stepForm)
  && /ref_labels=ref_labels/.test(stepForm),
  'router 把 typed $ref 交给 build_step_form 的 ref_labels 只读回显',
)

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) { console.log('有断言失败'); process.exit(1) }
console.log('全部通过')
