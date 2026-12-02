/**
 * 编辑已有接口请求操作时，Header 必须走**未脱敏**的那个读接口。
 *
 * 背景（这个 bug 从 2026-08-29 躺到现在）：后端 `OperationRead` 把
 * `http_headers` 的每个值掩码成 `"***"`（公开项目里任何登录用户都能读列表），
 * 而列表是唯一读出口、编辑器直接拿列表行回填 —— 结果是「打开一个带
 * Authorization 的操作，保存后所有 Header 值被静默写成 ***」，操作从此 401，
 * 而用户以为自己只是改了个名字。
 *
 * 修法：后端新增 `GET /bank-operations/{id}` 返回不脱敏的 `OperationEditRead`
 * 并挂在写权限上；前端打开弹窗时按 id 拉它。本文件钉住前端这一侧的三件事：
 *   ① api 层有这个函数，且打的是**单条**路径（不是列表）
 *   ② 弹窗打开时真的调它，而不是直接 fillForm(props.op)
 *   ③ 「重置表单」也读未脱敏那一份 —— 否则点一下重置就把密钥打回掩码值
 *
 * ⚠️ 本文件是源码形状断言，只管字符串不管运行时（仓库没有 jsdom / SFC 编译链）。
 *    运行时兜底是 `npm run build`（vue-tsc）与浏览器实测。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/bank-op-edit-read.test.mts
 * 预期末行「N 条断言全部通过」，退出码 0。整组跑：cd frontend && npm test
 *
 * ============================= 断言清单（4 组 / 25 条）============================
 *   1) api 层：getOperation 存在且打单条路径（5）
 *   2) 弹窗打开时调它、不直接回填列表行（6）
 *   3) 重置表单也走未脱敏那一份（4）
 *   4) 详情拉取失败/加载中禁用保存 + 迟到响应不覆盖新表单（10）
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

const BANK_API = readFileSync(new URL('../src/api/bank.ts', import.meta.url), 'utf8')
const DIALOG = readFileSync(
  new URL('../src/components/workbench/BankOpDialog.vue', import.meta.url), 'utf8')

/** 剥掉块注释，避免断言被注释里的同名字符串骗绿。 */
const strip = (s: string) => s.replace(/\/\*[\s\S]*?\*\//g, '')

const api = strip(BANK_API)
const dlg = strip(DIALOG)

console.log('== 1) api 层：getOperation 存在且打单条路径（5 条）==')
{
  yes(/export function getOperation\(/.test(api), '1.1 导出了 getOperation')
  yes(
    /getOperation\(projectId: number, id: number\)/.test(api),
    '1.2 签名收 (projectId, id) —— 单条读取才需要 id')
  const body = api.slice(api.indexOf('export function getOperation'))
  const fn = body.slice(0, body.indexOf('\n}'))
  yes(/api\.get</.test(fn), '1.3 用 GET（不是 PUT/POST）')
  yes(
    /\/bank-operations\/\$\{id\}/.test(fn),
    '1.4 路径带 /{id}（单条），不是列表那个 /bank-operations')
  yes(
    !/\/bank-operations`/.test(fn),
    '1.5 没有打列表路径 —— 列表的 Header 值是掩码的，拿它回填就是那个 bug')
}

console.log('== 2) 弹窗打开时调它、不直接回填列表行（6 条）==')
{
  yes(/^\s*getOperation,$/m.test(dlg), '2.1 弹窗 import 了 getOperation')
  const watch = dlg.slice(dlg.indexOf('watch(() => props.modelValue'))
  // 锚点必须真实存在：indexOf=-1 会让 slice 退化成「扫到文件尾」，断言面被
  // 静默放大（Task 8 review G3）。钉住 editRow.value = row 这一句。
  const anchor = watch.indexOf('editRow.value = row')
  yes(anchor > 0, '2.0 打开分支锚点 editRow.value = row 存在（防 indexOf(-1) 扩大扫描面）')
  const openBlk = anchor > 0 ? watch.slice(0, anchor) : ''
  yes(/await getOperation\(props\.projectId, row\.id\)/.test(openBlk),
    '2.2 打开时 await getOperation(projectId, row.id)')
  yes(/let row: BankOperation \| null = props\.op \?\? null/.test(openBlk),
    '2.3 以列表行为起点（props.op），再尝试覆盖成未脱敏原文')
  yes(/catch\s*\{/.test(openBlk),
    '2.4 拉失败有 catch 回退 —— 弹窗不该因为拉不到而打不开')
  yes(!/opForm\.value = props\.op \? fillForm\(props\.op\)/.test(openBlk),
    '2.5 打开路径不再直接 fillForm(props.op)')
}

console.log('== 3) 重置表单也走未脱敏那一份（4 条）==')
{
  yes(/const editRow = ref<BankOperation \| null>\(null\)/.test(dlg),
    '3.1 声明了 editRow（打开时拉到的那份）')
  yes(/editRow\.value = row/.test(dlg), '3.2 打开时把拉到的结果存进 editRow')
  const reset = dlg.slice(dlg.indexOf('function onResetForm'))
  const resetBlk = reset.slice(0, reset.indexOf('clearRun()'))
  yes(/editRow\.value \? fillForm\(editRow\.value\)/.test(resetBlk),
    '3.3 重置优先用 editRow')
  yes(/props\.op \? fillForm\(props\.op\)/.test(resetBlk),
    '3.4 仍有 props.op 兜底（拉不到时的降级路径）')
}

console.log('== 4) 详情拉取失败禁用保存 + 迟到响应不覆盖新表单（5 条）==')
{
  yes(/const detailLoadFailed = ref\(false\)/.test(dlg), '4.1 声明 detailLoadFailed')
  const openBlk = dlg.slice(dlg.indexOf('watch(() => props.modelValue'))
  const failAnchor = openBlk.indexOf('editRow.value = row')
  yes(failAnchor > 0 && /detailLoadFailed\.value = true/.test(openBlk.slice(0, failAnchor)),
    '4.2 详情拉取失败置 true')
  yes(/props\.readonly \|\| detailLoadFailed\.value/.test(dlg),
    '4.3 onSaveOp 首行拒绝保存')
  yes(/:disabled="readonly \|\| detailLoadFailed/.test(dlg),
    '4.4 保存按钮 disabled 含 detailLoadFailed')
  yes(/!openDraftGate\.isCurrent\(myDetailEpoch\)/.test(dlg),
    '4.5 迟到响应按代次丢弃')
  yes(/const detailLoading = ref\(false\)/.test(dlg), '4.6 声明 detailLoading')
  yes(/detailLoading\.value = !!row\?\.id/.test(dlg), '4.7 有 id 时进入加载态')
  yes(/props\.readonly \|\| detailLoadFailed\.value \|\| detailLoading\.value/.test(dlg),
    '4.8 onSaveOp 加载中也拒绝保存')
  yes(/:disabled="readonly \|\| detailLoadFailed \|\| detailLoading"/.test(dlg),
    '4.9 保存按钮加载中禁用')
  yes(/if \(openDraftGate\.isCurrent\(myDetailEpoch\)\) detailLoading\.value = false/.test(dlg),
    '4.10 仅同代次收尾 loading')
}

console.log(fails ? `\n${pass} 条断言：${pass} 通过, ${fails} 失败` : `\n${pass} 条断言全部通过`)
process.exit(fails ? 1 : 0)
