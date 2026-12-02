/**
 * 响应模板「格式草稿」纯函数的断言 + ExampleEditor 接线形状检查。
 *
 * 跑法：
 *   cd frontend && node --experimental-strip-types scripts/example-format-draft.test.mts
 * 预期末行「N 条断言：N 通过 / 0 失败」，退出码 0。
 *
 * ⚠️ 行为断言只测 utils/assetLibrary.ts 的真函数（不重抄实现）；
 *    ExampleEditor.vue 无法 import，那部分只能是源码形状断言。
 */
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import {
  countOtherFormatDrafts,
  switchFormatDraft,
} from '../src/utils/assetLibrary.ts'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

/* ============ 1) switchFormatDraft：切走存档 ============ */
{
  const r = switchFormatDraft({}, 'json', '{"a":1}', 'asset')
  yes(r.body === '', 'JSON → asset：新正文为空字符串')
  yes(r.drafts.json === '{"a":1}', 'JSON → asset：原正文存进 json 草稿')
}

/* ============ 2) 原文还原 ============ */
{
  const r1 = switchFormatDraft({}, 'json', '{"a":1}', 'asset')
  const r2 = switchFormatDraft(r1.drafts, 'asset', r1.body, 'json')
  yes(r2.body === '{"a":1}', 'asset → JSON：原文逐字还原')
}

/* ============ 3) 空白正文不建草稿键 ============ */
{
  const r = switchFormatDraft({}, 'json', '   \n  ', 'asset')
  yes(r.drafts.json === undefined, '空白正文（含换行）不写入草稿键，避免伪「有草稿」')
  yes(r.body === '', '空白正文切走后新正文仍为空')
}

/* ============ 3b) 正文被清空后切走：旧草稿必须一起删掉 ============ */
{
  // 评审实测出的缺陷：只在「正文非空」时更新草稿，正文清空时旧键原样保留 ——
  // 用户删掉的文本在切格式后又回来了，删除等于没生效。
  const r1 = switchFormatDraft({}, 'json', '{"a":1}', 'asset')   // JSON → asset
  const r2 = switchFormatDraft(r1.drafts, 'asset', r1.body, 'json') // 再切回 JSON
  yes(r2.body === '{"a":1}', '前置：往返一次草稿确实存下来了')

  // 用户此刻把正文清空，再切去 text（切走的那一格是 json）
  const cleared = switchFormatDraft(r2.drafts, 'json', '', 'text')
  yes(cleared.drafts.json === undefined,
    '★正文被清空后切走：json 草稿键必须删除（否则删掉的文本会复活）')
  const back = switchFormatDraft(cleared.drafts, 'text', cleared.body, 'json')
  yes(back.body === '', '★清空后切走再切回：正文为空而不是复活旧文本')

  const ws = switchFormatDraft({ json: '旧草稿' }, 'json', '   ', 'asset')
  yes(ws.drafts.json === undefined, '★纯空白正文同样删除旧草稿键')
}

/* ============ 4) 同格式切换是 no-op ============ */
{
  const r = switchFormatDraft({ json: '旧草稿' }, 'json', '当前正文', 'json')
  yes(r.body === '当前正文', '同格式切换：正文保持不动')
  yes(r.drafts.json === '旧草稿', '同格式切换：不覆盖已有草稿')
}

/* ============ 5) 多草稿并存 ============ */
{
  const r = switchFormatDraft({ json: 'J', xml: 'X' }, 'html', '<h1/>', 'text')
  yes(r.body === '', 'text 无草稿 → 正文为空')
  yes(r.drafts.html === '<h1/>', 'html 正文进草稿')
  yes(r.drafts.json === 'J' && r.drafts.xml === 'X', '其它格式草稿原样保留')
}

/* ============ 6) countOtherFormatDrafts ============ */
{
  yes(countOtherFormatDrafts({ json: 'J', xml: 'X' }, 'json') === 1,
    '计数排除当前格式')
  yes(countOtherFormatDrafts({ json: 'J', xml: 'X' }, 'text') === 2,
    '当前格式无草稿时计入全部非空草稿')
  yes(countOtherFormatDrafts({ xml: '   ' }, 'json') === 0,
    '空白草稿不计入')
  yes(countOtherFormatDrafts(null, 'json') === 0, 'null 草稿表容忍')
  yes(countOtherFormatDrafts(undefined, 'json') === 0, 'undefined 草稿表容忍')
  yes(countOtherFormatDrafts({ asset: 'asset:42' }, 'json') === 1,
    'asset 格式草稿也计入')
}

/* ============ 7) ExampleEditor 接线（形状断言，Task 2-5 完成后生效） ============ */
const root = fileURLToPath(new URL('..', import.meta.url))
const edRaw = readFileSync(`${root}src/components/workbench/ExampleEditor.vue`, 'utf8')
const cardRaw = readFileSync(`${root}src/components/workbench/AssetResponseCard.vue`, 'utf8')

/**
 * 剥掉 HTML 注释 / JS 块注释 / 整行 `//` 注释，只留可执行代码。
 *
 * 理由（评审实测）：本仓注释密度高，且注释里会出现「机制名字」与「被禁写法」——
 * 用原文匹配会被注释喂饱。实测案例：把 prevFmt 改回 responseFormat.value 后，
 * 「函数体里出现过 lastPrevFormat」这条断言靠注释里的字样仍然绿。
 *
 * 局限（如实记）：不解析字符串字面量；只剥「整行以 // 开头」的行注释，
 * 所以 `http://` 这类行内字面量不会被误截。
 */
function codeOnly(src: string): string {
  return src
    .replace(/<!--[\s\S]*?-->/g, '')
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replace(/^[ \t]*\/\/.*$/gm, '')
}
const ed = codeOnly(edRaw)
const card = codeOnly(cardRaw)

/**
 * 切出顶层 `function NAME(...)` 的函数体（到下一个**行首** `}` 为止）。
 *
 * 比「到下一个 function 或 /**」可靠：函数体内也可能出现块注释的开头，
 * 而嵌套块的 `}` 都有缩进，行首无缩进的 `}` 只可能是这个顶层函数的收尾。
 */
function sliceFn(src: string, name: string): string {
  const m = src.match(new RegExp(`(?:async )?function ${name}\\([\\s\\S]*?\\n\\}`))
  return m ? m[0] : ''
}

const fmtBody = sliceFn(ed, 'onFormatChange')
const hasUnsavedBody = sliceFn(ed, 'hasUnsavedChanges')
const saveBody = sliceFn(ed, 'onSave')
const rollbackBody = sliceFn(ed, 'onRollback')
const pickedBody = sliceFn(ed, 'onAssetPicked')
const removeBody = sliceFn(ed, 'onRemoveAsset')

yes(fmtBody.length > 0 && hasUnsavedBody.length > 0 && saveBody.length > 0
    && rollbackBody.length > 0 && pickedBody.length > 0,
  '五个函数体都能切出来（切空会让后面的断言永真/永假，先挡住这一层）')

/* --- 草稿机制 --- */
yes(/draftByFormat\s*=\s*ref/.test(ed), 'ExampleEditor 声明 draftByFormat 状态')
/* 实参钉死：只钉「调用存在」的话，把 prev 实参换回 responseFormat.value
   （= 重新放回浏览器实测抓到的 P0）仍然全绿。 */
/* 调用实参钉成 prevFmt，再由下一条钉住 prevFmt 的来源 —— 两条合起来才封住
   「把实参换回 responseFormat.value」这个变异（单钉「调用存在」挡不住）。 */
yes(/switchFormatDraft\(\s*draftByFormat\.value,\s*prevFmt,/.test(fmtBody),
  '★onFormatChange 调用 switchFormatDraft 时 prev 传的是 prevFmt（实参钉死）')
yes(!/const prevFmt = responseFormat\.value/.test(fmtBody),
  '★prevFmt 不得取自 responseFormat.value（@change 触发时它已是新值）')
yes(/const prevFmt = lastPrevFormat\.value/.test(fmtBody),
  '★prevFmt 取自写入前记录（const prevFmt = lastPrevFormat.value）')
/* 判据钉死成 `... > 0`：只断言「调用了 countOtherFormatDrafts」的话，
   改成 `>= 0`（恒真）仍然绿 —— 宽语义等于没守住。 */
yes(/countOtherFormatDrafts\(\s*draftByFormat\.value,\s*responseFormat\.value as ResponseFormat\s*\)\s*>\s*0/.test(hasUnsavedBody),
  '★hasUnsavedChanges 的宽语义判据钉死（countOtherFormatDrafts(...) > 0）')
/* 草稿清空按**函数体**分别钉：全文计数会被注释或别的函数凑数。 */
yes(/draftByFormat\.value = \{\}/.test(saveBody), '★保存成功清空草稿（onSave 函数体内）')
yes(/draftByFormat\.value = \{\}/.test(rollbackBody), '★回滚清空草稿（onRollback 函数体内）')
yes(/if \(next\.id !== prev\?\.id\) \{\s*draftByFormat\.value = \{\}\s*\}/.test(ed),
  '★modelValue watcher：仅 id 变化才清草稿（同 id 元数据刷新不清，否则「设为默认」会吞掉用户草稿）')

/* --- 选择即落地（2026-11-17 去掉两步确认） --- */
yes(!/pendingAsset/.test(ed), '★ExampleEditor 不再有待应用候选状态')
yes(!/function onApplyAsset|function onCancelPendingAsset/.test(ed),
  '★父组件不再保留应用/取消处理器')
yes(pickedBody.length > 0 && /form\.response_body = `asset:\$\{a\.id\}`/.test(pickedBody),
  '★onAssetPicked 直接把 asset:<id> 写进正文（模板字符串钉死）')
/* 防御层：只在「资源格式 + 可编辑」下写。跨格式写入会把 asset:<id>
   写进 JSON/XML 正文（评审 P0），界面提示还会骗用户以为合法。 */
yes(/!isBinaryFormat\.value/.test(pickedBody) && /props\.readonly/.test(pickedBody),
  '★onAssetPicked 防御：非资源格式或只读时不得写入')
yes(/form\.response_body = ''/.test(removeBody)
    && /resetAssetDelivery\(\)/.test(removeBody),
  '★移除引用同时清正文与下发覆盖')
yes(/data-testid="tpl-asset-ref-input"/.test(card) && !/tpl-pending-asset/.test(card),
  '★资源卡只有引用输入框，没有待应用确认条')
yes(!/:pending="pendingAsset"/.test(ed) && !/@apply="onApplyAsset"/.test(ed),
  '★父组件不再向卡片传候选 / 接应用事件')

/* --- 告警降级与三段控件 --- */
yes(!/class="tpl-b64-warn"/.test(ed), '黄色告警条 class 已从模板移除')
/* 2026-11-17 用户：「1 个格式有草稿，切回即可恢复 这个提示不要，占位置」。
   这行常驻在编辑器下方吃掉高度，已彻底移除；宽语义仍由 hasUnsavedChanges 兜住。 */
yes(!/ee-editor-footnote|tpl-editor-footnote|formatDraftHint/.test(ed),
  '编辑器下方草稿脚注已移除（不再占高度）')
yes(!/tpl-delivery-switch/.test(ed), '深色三段控件 class 已移除')

/* --- 资源预览读的是当前正文（不再是库里那份） --- */
/* 旧版 ImagePreviewCard 的 /examples/{id}/image 读库内正文，未保存时只能置灰；
   新版预览直接按 body 里的 asset:<id> 取资源字节，草稿也能看。 */
const previewSites = ed.match(/<asset-response-preview/g) || []
yes(previewSites.length === 2, `★内嵌与放大两处都用新资源预览（实测 ${previewSites.length} 处，应为 2）`)
yes(/:body="form\.response_body \|\| ''"/.test(ed),
  '★预览读当前正文，不读库内快照（草稿同样能看）')
yes(!/ImagePreviewCard|image-preview-card|:dirty=/.test(ed),
  '★旧的图片预览卡与 dirty 置灰判据已移除')

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
process.exit(fails === 0 ? 0 : 1)
