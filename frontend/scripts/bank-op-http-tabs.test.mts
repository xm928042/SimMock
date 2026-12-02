/**
 * 接口请求区改版（0047）的源码形状断言：页签结构 + 两条会打红既有测试的钉子。
 *
 * ## 为什么值得单开一个文件
 * 这次把 URL/Headers/Body 三张卡改成一张卡 + 三个页签，同时动了两个**会被既有
 * 源码形状测试打红**的位置：
 *   - `capture-targets.test.mts` 取 BankOpDialog 里**第一条** `grid-template-columns`，
 *     并断言 `role="columnheader"` 恰好 5 个（变量表的；2026-10-12 起 4 → 5，
 *     加了「全局」复选框列）。新 UI 只要在 BankOpDialog 里用了 CSS grid 或
 *     columnheader，那条立刻红。
 *   - `page-style.test.mts` 钉死全仓恰有 2 个文件用 `class="op-code-input"`。
 *     URL 改成单行输入时若顺手复用那个全局类，使用点变成 3 个，同样红。
 * 这两条是「改完之后才发现」的类型，所以在改动处就地钉住。
 *
 * ⚠️ 源码形状断言，不管运行时。运行时兜底是 `npm run build`（vue-tsc + vite build）
 *    与浏览器实测（S6）。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/bank-op-http-tabs.test.mts
 * 预期末行「N 条断言全部通过」，退出码 0。整组跑：cd frontend && npm test
 *
 * ============================= 断言清单（7 组 / 35 条）============================
 *   1) 三张卡没了，一张卡 + 页签条（5）
 *   2) 页签条的 ARIA 与键盘路径（5）
 *   3) 面板用 v-show 而非 hidden 属性（3）
 *   4) 两条钉子：grid / columnheader / op-code-input（6）
 *   5) 五格式与资产选择接进去了（5）
 *
 * 各组条数与下面的 `// ---- N) …（条数）----` 一律对得上，改断言时同步改这两处。
 * ===========================================================================
 */
import { readFileSync } from 'node:fs'

let fails = 0
let pass = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

const DIALOG = readFileSync(
  new URL('../src/components/workbench/BankOpDialog.vue', import.meta.url), 'utf8')
const strip = (s: string) => s.replace(/\/\*[\s\S]*?\*\//g, '').replace(/<!--[\s\S]*?-->/g, '')
/** 文案已迁到 locale 目录：模板断言「用了哪个 key」，目录断言「那个 key 说的还是这句话」 */
const bankOpZh = readFileSync(new URL('../src/locales/zh-CN/bankOp.ts', import.meta.url), 'utf8')
const dlg = strip(DIALOG)

/** 只看 http 分支（`<template v-else>` 到变量表注释之前）。
 *  ⚠️ 边界要在**剥注释之前**的原文上定位：标记本身是 HTML 注释，剥完就没了。 */
const httpBranch = strip(DIALOG.slice(
  DIALOG.indexOf('<template v-else>'), DIALOG.indexOf('<!-- 变量表：点值回填的落点')))

console.log('== 1) 三张卡没了，一张卡 + 页签条（5 条）==')
{
  yes((httpBranch.match(/<code-template-card/g) ?? []).length === 1,
    '1.1 http 分支恰有一个 code-template-card（原来是三张）')
  yes(!/label="Headers"/.test(httpBranch), '1.2 不再有独立的 Headers 表单项')
  yes(!/label="Body"/.test(httpBranch), '1.3 不再有独立的 Body 表单项')
  yes(/:label="t\('bankOp\.requestLabel'\)" required/.test(httpBranch)
      && bankOpZh.includes("requestLabel: '请求'"),
    '1.4 必填标记还在（label 用「请求」：这一行里有方法/URL/试运行三样）')
  yes(/op-method/.test(httpBranch) && /op-req-row/.test(httpBranch),
    '1.4b 方法与 URL 在同一行里（Postman 的 URL 行形态）')
  // 2026-11-14（P1-1）：URL 的 VarInput 不再传 class（fragment 根会丢弃），
  //   单行形态由外层 .op-url-field 承载；plain 分支是 el-autocomplete。
  yes(/op-url-field/.test(httpBranch) && /<var-input[\s\S]*?plain/.test(httpBranch),
    '1.5 URL 用单行输入（VarInput plain，外层 .op-url-field）')
}

console.log('== 2) 页签条的 ARIA 与键盘路径（5 条）==')
{
  const sharedForAria = readFileSync(new URL('../src/components/common/HttpTabs.vue', import.meta.url), 'utf8')
  yes(/role="tablist"/.test(sharedForAria), '2.1 共享组件提供 role="tablist"')
  yes(/role="tab"/.test(sharedForAria), '2.2 共享组件提供 role="tab"')
  yes(/role="tabpanel"/.test(httpBranch), '2.3 调用方 pane 有 role="tabpanel"')
  yes(/<HttpTabs[\s\S]*?id-prefix="op"/.test(DIALOG),
    '2.4 数据银行页签条接入共享 HttpTabs（op）')
  yes(/import\s+HttpTabs/.test(DIALOG), '2.5 数据银行从 common 引入 HttpTabs')
  const SHARED = readFileSync(new URL('../src/components/common/HttpTabs.vue', import.meta.url), 'utf8')
  const sharedCode = SHARED.slice(SHARED.indexOf('<script setup'), SHARED.indexOf('<style scoped>'))
  yes(/ArrowRight/.test(sharedCode) && /ArrowLeft/.test(sharedCode) && /Home/.test(sharedCode) && /End/.test(sharedCode),
    '2.6 共享组件处理 ←/→/Home/End 四键')
  yes(!/\.op-tab\.is-on::after/.test(DIALOG),
    '2.7 不再用 .op-tab.is-on::after 硬编码下划线')
}

console.log('== 3) 面板用 v-show 而非 hidden 属性（3 条）==')
{
  yes((httpBranch.match(/v-show="activeTab ===/g) ?? []).length === 3,
    '3.1 三个面板都用 v-show')
  yes(!/v-if="activeTab ===/.test(httpBranch),
    '3.2 没有用 v-if（会丢掉文本框的光标/滚动/撤销栈）')
  yes(/v-show 而不是 hidden 属性/.test(DIALOG),
    '3.3 留着「为什么不用 hidden」的说明（.pane 的 display:flex 会赢过 hidden）')
}

console.log('== 4) 两条钉子（6 条）==')
{
  // 4.1：BankOpDialog 里第一条 grid-template-columns 必须还是变量表那条
  const firstGrid = DIALOG.indexOf('grid-template-columns')
  const varTable = DIALOG.indexOf('变量表')
  yes(firstGrid > 0 && firstGrid > DIALOG.indexOf('op-var-table'),
    '4.1 ★第一条 grid-template-columns 仍属于变量表（capture-targets 取第一条）')
  const colHeaders = (DIALOG.match(/role="columnheader"/g) ?? []).length
  // 2026-10-12：4 → 5（变量名右侧插入「全局」复选框列）
  yes(colHeaders === 5, `4.2 ★role="columnheader" 仍恰 5 个（变量表），实际 ${colHeaders}`)
  // 判据与 page-style.test.mts 逐字一致：`class="op-code-input` **不带收尾引号** ——
  // CodeExpandDialog 那处是 `class="op-code-input cex-input"`，带了引号就匹配不上
  // 2026-10-12 二轮：ProjectVarsView 的放大弹窗搬进共享 CodeExpandDialog 了，
  //   所以名单里换成它。这条断的仍是「卡内编辑器还在用全局那一份」。
  // 2026-11-14（P1-1）：BankOpDialog 卡内编辑器换成 VarTextArea 后**不再**复用
  //   全局 .op-code-input —— 该类带 overflow-x:auto，挂在组件根 wrapper 上会把
  //   候选浮层裁掉。仍在用的只剩 CodeExpandDialog（放大弹窗的原生 textarea）。
  const users = [
    '../src/components/common/CodeExpandDialog.vue',
  ].filter((rel) => readFileSync(new URL(rel, import.meta.url), 'utf8')
    .includes('class="op-code-input'))
  yes(users.length === 1, `4.3 ★全局 .op-code-input 只剩 CodeExpandDialog 在用，实际 ${users.length}`)
  yes(!strip(DIALOG).includes('class="op-code-input'),
    '4.3b ★BankOpDialog 卡内编辑器不再挂 .op-code-input（会裁掉候选浮层）')
  yes(!/class="op-code-input"[^>]*v-model="opForm.http_url"/.test(httpBranch),
    '4.4 URL 输入框没有复用 op-code-input')
  // 新类一律 .op- 前缀（ai-panel-shell 要求 .db-* 必须有 CSS）
  const newClasses = ['op-req-row', 'op-method', 'op-run', 'op-url-field',
    'op-fmt-row', 'op-pane-note']
  // 词边界：`.op-tab` 是 `.op-tabs` 的子串，裸 includes 会让删掉 .op-tab 定义
  // 后仍绿（N7 变异实测）。负向断言必须 sound，否则守卫只是在念咒。
  const missingClasses = newClasses.filter((c) => !new RegExp(`\\.${c}\\s*\\{`).test(DIALOG))
  yes(missingClasses.length === 0,
    `4.5 八个新类在 BankOpDialog 里都有 CSS 定义（缺 ${missingClasses.join(',') || '无'}）`)
  const dbClasses = [...httpBranch.matchAll(/\.(db-[a-z-]+)\s*\{/g)].map((m) => m[1])
  yes(dbClasses.length === 0,
    `4.6 http 分支没有新增 .db-* 类（那套类受 ai-panel-shell 白名单管），实际 ${dbClasses.join(',') || '无'}`)
}

console.log('== 5) 打开已存操作必须把格式搬进 UI 态（4 条）==')
{
  // ★对抗审计召回的 BLOCKER：syncFormatStateFromForm 曾只有定义、从未被调用
  //  （补丁脚本中途 assert 失败没落盘）。症状：打开一条 form-data 操作显示
  //  raw·JSON 的空编辑器，一保存就把五列写回成 raw/[]/[]/null —— 配置被静默清空。
  //  Params 那一半侥幸不丢（URL watcher 会补），格式五列没人补。
  const defs = (dlg.match(/syncFormatStateFromForm/g) ?? []).length
  yes(defs >= 3, `5.0 syncFormatStateFromForm 出现 ${defs} 次（1 定义 + 打开 + 重置，少于 3 就是没接上）`)
  const openWatch = dlg.slice(dlg.indexOf('watch(() => props.modelValue'))
  const openBlk = openWatch.slice(0, openWatch.indexOf('resetAiPanelState()'))
  yes(/syncFormatStateFromForm\(\)/.test(openBlk),
    '5.1 打开弹窗时调用它（否则已有操作的格式配置被静默清空）')
  const resetFn = dlg.slice(dlg.indexOf('function onResetForm'))
  const resetBlk = resetFn.slice(0, resetFn.indexOf('clearRun()'))
  yes(/syncFormatStateFromForm\(\)/.test(resetBlk),
    '5.2 重置表单时也调用它（否则点一下重置就把格式打回初值）')
  yes(/fillForm\(row\)/.test(openBlk) && /editRow/.test(dlg),
    '5.3 仍走 editRow 那条未脱敏路径（与 Header 回读修复不冲突）')
}

console.log('== 6) 五格式与资产选择接进去了（5 条）==')
{
  yes(/BODY_FORMATS/.test(dlg) && /RAW_TYPES/.test(dlg), '5.1 五个格式 + raw 三子类型来自 utils')
  yes(/body-kv-rows/.test(httpBranch), '5.2 键值行用 BodyKvRows 组件（三处复用）')
  yes(!/asset-picker/.test(httpBranch), '5.3 binary 已移除，不再引 AssetPicker')
  yes(!/binaryAsset/.test(dlg), '5.4 binary 的选中态已移除')
  yes(/keypath="bankOp\.formDataHint"/.test(dlg)
      && /URL 型不存字节/.test(bankOpZh), '5.5 form-data 文件字段仍拒 URL 型资源')
}

console.log('== 7) 深色卡里不许再出现 EP 的控件（5 条）==')
{
  // 用户连着五轮反馈「白块没处理」。根因：EP 的 radio-button / select / input 在
  // #1e1e1e 上默认是白底，要靠一路覆盖才能变深，而覆盖一旦不生效（特异性、规则
  // 顺序、变量作用域，任一环不对）就静默退回一块白。最终解法是**把 EP 请出这张
  // 卡**：全换原生控件 + 自己的类，样式 100% 由我们的 CSS 决定。这组钉「不许回来」。
  const httpNoComment = httpBranch.replace(/<!--[\s\S]*?-->/g, '')
  yes(!/el-radio-button|el-radio-group/.test(httpNoComment),
    '7.1 请求卡里不再用 el-radio-button（格式单选换成原生按钮）')
  yes(!/<el-select[\s/>]/.test(httpNoComment),
    '7.2 请求卡里不再用 el-select（方法与子类型换成原生 select）')
  yes(!/<el-input[\s/>]/.test(httpNoComment),
    '7.3 请求卡里不再用 el-input（URL 换成原生 input）')
  const kv = readFileSync(
    new URL('../src/components/workbench/BodyKvRows.vue', import.meta.url), 'utf8')
  const kvNoComment = kv.replace(/<!--[\s\S]*?-->/g, '')
  yes(!/<el-input[\s/>]/.test(kvNoComment) && !/<el-select[\s/>]/.test(kvNoComment),
    '7.4 BodyKvRows 也不再用 EP 的 input/select')
  yes(!/op-ct-chip/.test(dlg), '7.5 Content-Type 提示 chip 已删（用户要求去掉）')
}

console.log(fails ? `\n${pass} 条断言：${pass} 通过, ${fails} 失败` : `\n${pass} 条断言全部通过`)
process.exit(fails ? 1 : 0)
