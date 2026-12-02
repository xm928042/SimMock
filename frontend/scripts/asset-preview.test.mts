/**
 * 资源库预览与下载的纯逻辑守卫（2026-11-16）。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/asset-preview.test.mts
 * 预期末行「全部通过」，退出码 0。
 */
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import {
  TABLE_PREVIEW_COLS,
  TABLE_PREVIEW_ROWS,
  TEXT_PREVIEW_BYTES,
  assetPreviewKindOf,
  csvDelimiterOf,
  decodeTextPreview,
  downloadFilenameOf,
  fileExtensionOf,
  normalizeSpreadsheetRows,
  parseCsvPreview,
  spreadsheetCellText,
} from '../src/utils/assetPreview.ts'
import { blobErrorTextOf } from '../src/utils/assetLibrary.ts'

// 锁时区：read-excel-file 的日期单元格返回 UTC+0 的 Date，若实现误用本地 getter，
// 负时区会退一天。CI 若正好在 UTC 跑，两种实现同值 —— 不锁时区这条断言会假绿
// （2026-11-17 三轮审计 P1-2 的假绿）。
process.env.TZ = 'America/Los_Angeles'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}
function eq(actual: unknown, expected: unknown, label: string) {
  yes(Object.is(actual, expected), `${label}（期望 ${String(expected)}，实测 ${String(actual)}）`)
}
/** 数组/对象用 JSON 比：Object.is 比的是引用，写数组期望会恒假。 */
function eqJson(actual: unknown, expected: unknown, label: string) {
  const a = JSON.stringify(actual), e = JSON.stringify(expected)
  yes(a === e, `${label}（期望 ${e}，实测 ${a}）`)
}

/* ---- 1) 预览类型判定矩阵 ---- */
console.log('\n== 1) 预览类型判定 ==')
eq(assetPreviewKindOf('image/png'), 'image', 'png → image')
eq(assetPreviewKindOf('image/PNG; charset=utf-8'), 'image', '大小写 + 参数仍命中')
eq(assetPreviewKindOf('image/x-icon'), 'image', '白名单成员 ico → image')
eq(assetPreviewKindOf('image/svg+xml'), 'none', '★svg 不在位图白名单 → none')
eq(assetPreviewKindOf('application/pdf'), 'pdf', 'pdf → pdf')
eq(assetPreviewKindOf('Application/PDF; charset=binary'), 'pdf', 'pdf 大小写 + 参数')
eq(assetPreviewKindOf('text/plain'), 'text', 'text/plain → text')
eq(assetPreviewKindOf('text/plain; charset=utf-8'), 'text', 'text 带参数')
eq(assetPreviewKindOf('application/zip'), 'none', '无文件名时 docx/xlsx（zip）→ none')
eq(assetPreviewKindOf('application/zip', '销售明细.xlsx'), 'spreadsheet', '★zip + .xlsx → spreadsheet')
eq(assetPreviewKindOf('application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'),
  'spreadsheet', '标准 xlsx mime（无文件名）也命中')
eq(assetPreviewKindOf('application/zip', '说明.docx'), 'none', 'docx 仍不内联渲染')
eq(assetPreviewKindOf('application/octet-stream'), 'none', 'octet → none')
eq(assetPreviewKindOf('application/json'), 'json', 'application/json → json')
eq(assetPreviewKindOf('text/plain', '订单.csv'), 'csv', '★text/plain + .csv → csv（sniff 产不出 text/csv）')
eq(assetPreviewKindOf('text/plain', '数据.tsv'), 'csv', '.tsv 也走表格')
eq(csvDelimiterOf('text/plain', '数据.tsv'), '\t', '★.tsv 的分隔符是制表符')
eq(csvDelimiterOf('text/tab-separated-values', '无扩展名'), '\t', 'mime 也能判定 TSV')
eq(csvDelimiterOf('text/plain', '数据.csv'), ',', '★CSV 的分隔符是逗号')
eq(assetPreviewKindOf('text/csv'), 'csv', 'text/csv 直接命中')
eq(assetPreviewKindOf('text/plain', '响应.json'), 'json', '★text/plain + .json → json')
eq(assetPreviewKindOf('text/plain', '接口说明.txt'), 'text', '.txt 走文本')
eq(assetPreviewKindOf('text/html', 'x.html'), 'text', 'text/* 一律按纯文本渲染（Vue 转义）')
eq(assetPreviewKindOf(''), 'none', '空串 → none')
eq(assetPreviewKindOf(null), 'none', 'null → none')
eq(assetPreviewKindOf(undefined), 'none', 'undefined → none')
eq(fileExtensionOf('a/b/c.XLSX'), 'xlsx', '扩展名取最后一段并小写')
eq(fileExtensionOf('.gitignore'), '', '点开头的隐藏文件不算扩展名')
eq(fileExtensionOf(''), '', '空文件名无扩展名')
eq(TEXT_PREVIEW_BYTES, 256 * 1024, '文本预览上限 = 256 KiB')
eq(TABLE_PREVIEW_ROWS, 200, '表格行上限 = 200')
eq(TABLE_PREVIEW_COLS, 30, '表格列上限 = 30')

/* ---- 2) 文本截断与解码 ---- */
console.log('\n== 2) 文本截断与解码 ==')
const enc = new TextEncoder()
eq(decodeTextPreview(enc.encode('hello'), 5).text, 'hello', 'ASCII 解码')
eq(decodeTextPreview(enc.encode('hello'), 5).truncated, false, '未超限不标记截断')
const exact = decodeTextPreview(enc.encode('abc'), 3, 3)
eq(exact.shownBytes, 3, '恰好上限：shownBytes = cap')
eq(exact.truncated, false, '恰好上限：不算截断')
const capped = decodeTextPreview(enc.encode('abcdef'), 10, 3)
eq(capped.text, 'abc', '★超出 cap：只解前 cap 字节')
eq(capped.shownBytes, 3, '超出 cap：shownBytes = cap')
eq(capped.truncated, true, '超出 cap：truncated = true')
eq(decodeTextPreview(new Uint8Array(0), 0).text, '', '空文件解码为空串')
const split = new Uint8Array([0x61, 0xe4, 0xb8]) // 'a' + 半个汉字
const splitOut = decodeTextPreview(split, split.length)
yes(splitOut.text.startsWith('a'), '★多字节字符被截断时不抛，保留前面字符')
yes(splitOut.text.includes('�'), '★不完整序列解码成替换符（不静默丢字节）')

/* ---- 2b) CSV 解析 ---- */
console.log('\n== 2b) CSV 解析 ==')
eqJson(parseCsvPreview('a,b\n1,2').rows, [['a', 'b'], ['1', '2']], '基本两行')
eqJson(parseCsvPreview('a,b\r\n1,2\r\n').rows, [['a', 'b'], ['1', '2']], 'CRLF + 末尾换行不造空行')
eqJson(parseCsvPreview('\uFEFFa,b').rows, [['a', 'b']], '★剥 BOM')
eqJson(parseCsvPreview('"a,b",c').rows, [['a,b', 'c']], '★引号内的逗号不切列')
eqJson(parseCsvPreview('"say ""hi""",x').rows, [['say "hi"', 'x']], '★双引号转义')
eqJson(parseCsvPreview('"line1\nline2",x').rows, [['line1\nline2', 'x']], '★引号内的换行不切行')
eqJson(parseCsvPreview('a\tb\n1\t2', { delimiter: '\t' }).rows, [['a', 'b'], ['1', '2']], 'TSV 分隔符')
eqJson(parseCsvPreview('a,b,', { maxCols: 2 }).rows, [['a', 'b']], '超列只留前 maxCols')
eq(parseCsvPreview('a,b,', { maxCols: 2 }).truncated, true, '★超列标记截断')
eqJson(parseCsvPreview('a\nb\nc', { maxRows: 2 }).rows, [['a'], ['b']], '超行只留前 maxRows')
eq(parseCsvPreview('a\nb\nc', { maxRows: 2 }).truncated, true, '★超行标记截断')
eq(parseCsvPreview('a\nb\n', { maxRows: 2 }).truncated, false,
  '★恰好 maxRows 行（带末尾换行）不算截断')
eq(parseCsvPreview('a\nb', { maxRows: 2 }).truncated, false, '★恰好 maxRows 行（无末尾换行）不算截断')
eq(parseCsvPreview('a,b\n1,2').truncated, false, '未超限不标记截断')
eqJson(parseCsvPreview('').rows, [], '空文本无行')
eqJson(parseCsvPreview('a,"b').rows, [['a', 'b']], '未闭合引号收下剩余文本（不抛）')

/* ---- 2c) 工作表单元格归一 ---- */
console.log('\n== 2c) 工作表单元格归一 ==')
eq(spreadsheetCellText(null), '', 'null → 空串')
eq(spreadsheetCellText(undefined), '', 'undefined → 空串')
eq(spreadsheetCellText(12.5), '12.5', '数字转字符串')
eq(spreadsheetCellText(true), 'true', '布尔转字符串')
eq(spreadsheetCellText(new Date(Date.UTC(2026, 0, 2))), '2026-01-02',
  '★零点日期只显示日期（库给的是 UTC+0 Date，本地 getter 在负时区会退一天）')
eq(spreadsheetCellText(new Date(Date.UTC(2026, 0, 2, 9, 5))), '2026-01-02 09:05',
  '非零点带时分（非 UTC 时区不得错位）')
eq(spreadsheetCellText(new Date('x')), '', '非法日期 → 空串')
eqJson(normalizeSpreadsheetRows([['a', 'b'], [1, 2]]).rows, [['a', 'b'], ['1', '2']], '行列转文本')
eqJson(normalizeSpreadsheetRows([['a', 'b', 'c']], 5, 2).rows, [['a', 'b']], '超列截断')
eq(normalizeSpreadsheetRows([['a', 'b', 'c']], 5, 2).truncated, true, '★超列标记截断')
eqJson(normalizeSpreadsheetRows([['a'], ['b'], ['c']], 2, 5).rows, [['a'], ['b']], '超行截断')
eq(normalizeSpreadsheetRows([['a'], ['b'], ['c']], 2, 5).truncated, true, '★超行标记截断')

/* ---- 3) 下载文件名 ---- */
console.log('\n== 3) 下载文件名 ==')
eq(downloadFilenameOf({ id: 7, name: '报告', filename: '报告.docx' }), '报告.docx', '优先 filename')
eq(downloadFilenameOf({ id: 7, name: '报告', filename: '' }), '报告', 'filename 为空回退 name')
eq(downloadFilenameOf({ id: 7, name: '  ', filename: '   ' }), 'asset-7', '都为空回退 asset-<id>')
eq(downloadFilenameOf({ id: 7, name: 'report', filename: '../../etc/passwd' }), 'passwd',
  '★去掉路径分隔符（防目录穿越）')
eq(downloadFilenameOf({ id: 7, name: 'report', filename: 'a\\b.pdf' }), 'b.pdf',
  '★反斜杠同样按路径分隔处理')
eq(downloadFilenameOf({ id: 7, name: 'report', filename: 'a\u0000b.pdf' }), 'ab.pdf',
  '★去掉控制字符')
eq(downloadFilenameOf({ id: 7, name: 'retry', filename: '  spaced name.pdf  ' }), 'spaced name.pdf',
  '两端空白去掉')
eq(downloadFilenameOf({ id: 7, name: 'retry', filename: '..' }), 'retry',
  '★「..」不是合法文件名，回退 name')

/* ---- 4) 预览弹窗：复用响应模板的单一实现 ---- */
console.log('\n== 4) 预览弹窗复用响应模板组件 ==')
const root = fileURLToPath(new URL('..', import.meta.url))
const read = (p: string) => readFileSync(`${root}${p}`, 'utf8')
const dialog = read('src/components/workbench/AssetPreviewDialog.vue')
const dialogTpl = dialog.slice(0, dialog.indexOf('<script'))
const dialogScript = dialog.slice(dialog.indexOf('<script'))

yes(/import AssetResponsePreview from '\.\/AssetResponsePreview\.vue'/.test(dialogScript),
  '★弹窗复用 AssetResponsePreview（不手写第二套预览）')
yes(/<AssetResponsePreview/.test(dialogTpl), '模板渲染 AssetResponsePreview')
yes(/:project-id="projectId"/.test(dialogTpl) && /:asset="asset"/.test(dialogTpl),
  '项目 id 与资源行原样传入')
yes(/ref-state="ready"/.test(dialogTpl), '★资源库行数据已就绪，refState 直接给 ready')
yes(/\sexpanded\b/.test(dialogTpl), '弹窗按放大尺寸渲染（与响应模板放大浮层同档）')
yes(/destroy-on-close/.test(dialogTpl),
  '★destroy-on-close：关窗卸载预览组件，触发 objectURL 回收')
yes(/class="ap-preview-dialog"/.test(dialogTpl),
  '弹窗带独立类（一屏高度约束的锚点）')
yes(/:global\(\.ap-preview-dialog\)\s*\{[\s\S]{0,240}?max-height:\s*92vh/.test(dialog),
  '★弹窗总高 ≤ 92vh：超长表格不再把底部顶出视口')
yes(/:global\(\.ap-preview-dialog \.el-dialog__body\)\s*\{[\s\S]{0,240}?overflow:\s*hidden/.test(dialog),
  '★弹窗 body 不滚（滚动交给预览组件内部的 .arp-table-scroll）')
yes(!/fetchAssetBlob/.test(dialogScript),
  '★弹窗不再自己取字节（取字节/objectURL 生命周期只在 AssetResponsePreview 一份）')
yes(!/assetPreviewKindOf/.test(dialogScript),
  '★弹窗不再自己判预览类型（旧实现把 xlsx 归成 none 的根因）')
yes(!/emit\('download'/.test(dialogScript),
  '★不再经父级注入第二份下载实现（下载按钮在预览组件头部）')

/* ---- 5) 资源库页接线 ---- */
console.log('\n== 5) 资源库页接线 ==')
const view = read('src/views/AssetLibraryView.vue')
const viewTpl = view.slice(0, view.indexOf('<script'))
const colOf = (label: string) => {
  const at = viewTpl.indexOf(label)
  return at < 0 ? '' : viewTpl.slice(at, viewTpl.indexOf('</el-table-column>', at))
}
const opsCol = colOf("t('common.actions')")

yes(!/assets\.colPreview/.test(viewTpl),
  '★主表不再有「预览」列（预览统一由名称入口承担）')
yes(/class="al-name-link"[\s\S]{0,160}?@click="openPreview\(row\)"/.test(viewTpl),
  '★资源名可点击打开预览')
yes((viewTpl.match(/@click="openPreview\(row\)"/g) ?? []).length === 1,
  '★列表只剩名称这一个预览入口（缩略图/外链图标已删）')
yes(/t\('assets\.downloadAsset'\)/.test(opsCol), '操作列有下载按钮')
yes(opsCol.indexOf("assets.downloadAsset") > -1 &&
   opsCol.indexOf("assets.downloadAsset") < opsCol.indexOf('v-if="canEdit"'),
  '★下载按钮在 canEdit 门禁之外（只读用户也能下载）')
yes(/v-if="row\.kind === 'upload'"/.test(opsCol), '★只有 upload 型显示下载（url 型不代抓）')
yes(/class="mp-ops al-ops"/.test(opsCol),
  '★操作列带 al-ops 类（位置与行高统一）')
yes(/\.mp-ops\.al-ops\s*\{[\s\S]{0,120}?justify-content:\s*flex-end/.test(view),
  '★操作组右对齐：编辑/删除不随下载按钮缺失而漂移')
yes(/\.mp-ops\.al-ops\s*\{[\s\S]{0,160}?min-height:\s*30px/.test(view),
  '★操作组最小高度 30px：只读行与有按钮行等高')
yes(/<AssetPreviewDialog[\s\S]*?v-model="previewVisible"[\s\S]*?:asset="previewAsset"/.test(viewTpl),
  '预览弹窗挂载')
yes(!/@download="onDownload"/.test(viewTpl),
  '★弹窗不再重复注入下载实现（预览组件头部已有下载）')
yes(/useAssistantOverlay\([\s\S]{0,200}?previewVisible/.test(view),
  '★预览弹窗打开时助手浮层让位')
yes(/downloadFilenameOf\(/.test(view), '下载文件名走 downloadFilenameOf（Task 1 已测）')
yes(/window\.open\(row\.url,\s*'_blank',\s*'noopener,noreferrer'\)/.test(view),
  '★url 型点名称新标签打开外链')
yes(/t\('assets\.previewNoUrl'\)/.test(view),
  '★url 型缺地址时给出提示（不静默失败）')
/* 列表等高（2026-11-17 用户要求）：这两列的值可能超出固定列宽，
   不加单行省略时会把个别行撑到 55px（实测 14 行里 2 行）。 */
const formatCol = colOf("t('assets.colFormat')")
const dimCol = colOf("t('assets.colDimensions')")
yes(/show-overflow-tooltip/.test(formatCol),
  '★文件格式列单行省略（application/octet-stream 不把行撑高）')
yes(/show-overflow-tooltip/.test(dimCol),
  '★尺寸列单行省略（1898×6618 不把行撑高）')
yes(!/prefetchThumbs|thumbUrlFor|createThumbCache/.test(view),
  '★缩略图预取随预览列一起退役（列表不再拉整页原图）')

/* ---- 6) Blob 错误体与 none 型短路 ---- */
console.log('\n== 6) Blob 错误体与 none 型短路 ==')
const blobErr = {
  response: { data: new Blob([JSON.stringify({ message: '资源内容已损坏，无法预览，请重新上传' })]) },
}
eq(await blobErrorTextOf(blobErr, '预览失败'), '资源内容已损坏，无法预览，请重新上传',
  '★Blob 错误体的后端文案不被丢掉（否则只剩一句笼统兜底）')
const htmlErr = { response: { data: new Blob(['<html>502 Bad Gateway</html>']) } }
eq(await blobErrorTextOf(htmlErr, '预览失败'), '<html>502 Bad Gateway</html>',
  '非 JSON 的 Blob 当纯文本兜底（反代 HTML 错误页）')
eq(await blobErrorTextOf({ response: { data: { message: '普通对象' } } }, '预览失败'), '普通对象',
  '普通对象照旧走同一条取值链')
const previewScript = read('src/components/workbench/AssetResponsePreview.vue')
yes(/blobErrorTextOf\(/.test(previewScript), '★预览失败用 blobErrorTextOf（否则 Blob 错误体被丢）')
yes(/blobErrorTextOf\(/.test(view), '★下载失败也用 blobErrorTextOf')
yes(/asset\.kind !== 'upload'[\s\S]{0,600}?!BYTE_KINDS\.has\(kind\.value\)[\s\S]{0,600}?fetchAssetBlob/.test(previewScript),
  '★none 型不发预览请求：元信息卡不被整段下载阻塞')

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) { console.log('有断言失败'); process.exit(1) }
console.log('全部通过')
