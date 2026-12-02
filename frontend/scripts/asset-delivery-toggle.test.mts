/**
 * 模板级「预览/下载」覆盖（asset_delivery）的守卫 —— 2026-11-17 之后。
 *
 * 用户在这版重设计里明确要求：**下发方式控件整块移除**，固定跟随资源库 /
 * 资源类型。所以本文件从「钉住三段控件的存在」改成钉住三件事：
 *
 *   1. 界面上真的没有下发控件（卡片、编辑器都不许复活它）；
 *   2. 字段本身没被删（后端契约仍在，存量模板仍要能读）；
 *   3. 换资源 / 改正文 / 移除引用 / 切离资源格式时，覆盖被**显式清成 null**
 *      （= 继承），且永远不是 delete / undefined —— 后端 `exclude_unset`
 *      下「省略」等于「没改」，旧覆盖会隐形地跟着新资源复活。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/asset-delivery-toggle.test.mts
 * 预期末行「N 条断言：N 通过 / 0 失败」，退出码 0。
 */
import { readFileSync } from 'node:fs'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

const root = new URL('../', import.meta.url)
const read = (p: string) => readFileSync(new URL(p, root), 'utf8')

/** 去掉注释：本仓注释里大量出现「被禁写法」，否定式断言必须只看可执行代码。 */
function codeOnly(src: string): string {
  return src
    .replace(/<!--[\s\S]*?-->/g, '')
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replace(/^[ \t]*\/\/.*$/gm, '')
}

const ed = codeOnly(read('src/components/workbench/ExampleEditor.vue'))
const card = codeOnly(read('src/components/workbench/AssetResponseCard.vue'))
const api = read('src/api/examples.ts')

console.log('\n== 1) 后端字段契约仍在（4） ==')
{
  yes(/\basset_delivery\??\s*:\s*'inline'\s*\|\s*'attachment'\s*\|\s*null\b/.test(api),
    "ApiExample 声明 asset_delivery?: 'inline' | 'attachment' | null（联合类型含 null）")
  yes(/\basset_delivery\?:/.test(api), 'asset_delivery 仍是可选字段（存量行没有这个键）')
  yes((api.match(/asset_delivery/g) || []).length >= 1, '字段名没有拼错')
  yes(/asset_delivery/.test(ed), '编辑器仍读写 form.asset_delivery（保存 payload 会带上它）')
}

console.log('\n== 2) 界面上的下发控件已移除（5） ==')
{
  yes(!/el-radio-group|tpl-delivery-group|assetDelivery/.test(card),
    '★资源卡里没有三段控件 / 可写 computed 绑定')
  yes(!/inheritFollow|deliveryPreview|deliveryDownload/.test(ed),
    '★编辑器模板不再渲染「跟随/预览/下载」三段')
  yes(!/t\('exampleEditor\.assetDeliveryLabel'\)/.test(ed + card),
    '★卡片与编辑器都不再使用下发方式标签')
  yes(!/noteRefLoading|noteRefError|noteRefIdle|noteRefMissing|noteNotBitmap|noteUrlKind/.test(card),
    '★禁用原因文案随控件一起移除（卡片不该有第二套解释文本）')
  yes(!/\.tpl-delivery-group/.test(codeOnly(read('src/components/workbench/ExampleEditor.vue'))),
    '编辑器样式里没有遗留的下发控件规则')
}

console.log('\n== 3) 换资源 / 改正文 / 移除都清覆盖，且写显式 null（9） ==')
{
  const picked = ed.match(/(?:async )?function onAssetPicked\([\s\S]*?\n\}/)?.[0] ?? ''
  const remove = ed.match(/(?:async )?function onRemoveAsset\([\s\S]*?\n\}/)?.[0] ?? ''
  const bodyChange = ed.match(/(?:async )?function onResponseBodyChange\([\s\S]*?\n\}/)?.[0] ?? ''
  const fmt = ed.match(/(?:async )?function onFormatChange\([\s\S]*?\n\}/)?.[0] ?? ''
  const reset = ed.match(/(?:async )?function resetAssetDelivery\([\s\S]*?\n\}/)?.[0] ?? ''

  yes(picked.length > 0 && remove.length > 0 && bodyChange.length > 0 && fmt.length > 0,
    '四个相关函数体都能切出来（切空会让后面的断言永假）')
  yes(reset.length > 0, 'resetAssetDelivery 可定位')
  yes(/asset_delivery\s*=\s*null/.test(reset), '★重置写的是显式 null（不是 delete / undefined）')
  yes(/!=\s*null/.test(reset), '重置只在当前非 null 时写，避免给无关模板塞垃圾字段')
  yes(/resetAssetDelivery\(\)/.test(picked), '★选资源后清覆盖（旧资源的决策不能跟到新资源）')
  yes(/resetAssetDelivery\(\)/.test(remove), '★移除引用后清覆盖')
  yes(/resetAssetDelivery\(\)/.test(bodyChange), '★正文变化后清覆盖（手改 ID / AI 回填同一条路径）')
  yes(/asset_delivery\s*=\s*null/.test(fmt) && /fmt !== 'asset'/.test(fmt),
    '★切离资源格式时清覆盖（与旧版同一口径）')
  yes(/asset_delivery === undefined/.test(ed) && /asset_delivery = null/.test(ed),
    '切换 example 时缺键归位成 null（Object.assign 不会删键）')
}

console.log('\n== 4) 不引入第二个真源 / 不偷偷发请求（3） ==')
{
  yes(/toRaw\(form\)/.test(ed), '保存 payload 仍来自 toRaw(form)（asset_delivery 单源）')
  const fmt = ed.match(/(?:async )?function onFormatChange\([\s\S]*?\n\}/)?.[0] ?? ''
  yes(!/updateAsset|api\.put|api\.post/.test(fmt), '★切格式只改前端 state，不发写请求')
  yes(!/delete\s+\(?form[^\n]*asset_delivery|delete\s+form\.asset_delivery/.test(ed),
    '★不出现 delete form.asset_delivery（省略键 ≠ 设为继承）')
}

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) {
  console.error('有断言失败')
  process.exit(1)
}
console.log('全部通过')
