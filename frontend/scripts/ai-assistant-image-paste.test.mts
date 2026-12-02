/**
 * AI 助手图片输入守卫（Task 12）。
 *
 * 钉住规格里的四件事，任何一件被后续改动碰掉都必须红：
 *   1. 三个入口都在：粘贴（clipboardData.files）、拖拽（dataTransfer.files）、
 *      隐藏 file input（accept 只含 PNG/JPEG/WebP，multiple）。
 *   2. 上传的是**压缩后**的流：ingestImages 必须调用 compressImageFile；
 *      压缩参数（长边 2048、WebP q82、原图 >10MB 拒绝）钉在 aiImage.ts。
 *   3. /stream 与 /v2/plan 都携带 image_ids（缺一条，图片只在本机可见）。
 *   4. 上传中不得发送：canSend 含 uploading，按钮 disabled 绑 !canSend。
 */
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

const root = fileURLToPath(new URL('..', import.meta.url))
const read = (p: string) => readFileSync(`${root}${p}`, 'utf8')
/** 只看代码行：注释里提到这些函数名是说明文字，不是实现。 */
const codeOnly = (src: string) =>
  src
    .split('\n')
    .filter((line) => !/^\s*(\*|\/\/|<!--|--)/.test(line))
    .join('\n')

const dock = codeOnly(read('src/components/assistant/AiAssistantDock.vue'))
const api = codeOnly(read('src/api/aiAssistant.ts'))
const apiV2 = codeOnly(read('src/api/aiAssistantV2.ts'))
const msg = codeOnly(read('src/components/assistant/AssistantMessage.vue'))
const imgUtil = codeOnly(read('src/utils/aiImage.ts'))
const store = codeOnly(read('src/stores/assistant.ts'))

console.log('\n== 三个入口 ==')
yes(/@paste="onPaste"/.test(dock), '输入区绑定 @paste="onPaste"')
yes(/@dragover\.prevent/.test(dock), '输入区 dragover 阻止浏览器默认打开图片')
yes(/@drop\.prevent="onDrop"/.test(dock), '输入区绑定 @drop="onDrop"')
yes(/clipboardData\?\.files/.test(dock), 'onPaste 读取剪贴板文件而不是纯文本')
yes(/dataTransfer\?\.files/.test(dock), 'onDrop 读取拖拽文件')
yes(/type="file"[\s\S]{0,120}accept="image\/png,image\/jpeg,image\/webp"[\s\S]{0,60}multiple/.test(dock),
  '隐藏 file input 限定 PNG/JPEG/WebP 且 multiple')
yes(/@change="onFilePicked"/.test(dock), 'file input 的 change 接 onFilePicked')
yes(/input\.value = ''/.test(dock), '选择后清空 value（同一张图删掉后可重选）')

console.log('\n== 客户端压缩 ==')
yes(/prepared\.push\(await compressImageFile\(file\)\)/.test(dock),
  'ingestImages 上传前逐张调用 compressImageFile')
yes(/uploadAssistantImages\(prepared\)/.test(dock), '上传的是压缩后的 Blob 数组')
yes(/MAX_IMAGE_BYTES\s*=\s*10 \* 1024 \* 1024/.test(imgUtil), '原图 >10MB 的阈值（10MB）')
yes(/IMAGE_MAX_EDGE\s*=\s*2048/.test(imgUtil), '压缩长边 2048')
yes(/WEBP_QUALITY\s*=\s*0\.82/.test(imgUtil), 'WebP 质量 0.82')
yes(/image\/jpeg/.test(imgUtil) && /image\/webp/.test(imgUtil), 'WebP 编码失败回落 JPEG')
yes(/too-large/.test(imgUtil), '超限返回 too-large 错误码供 UI 提示')

console.log('\n== 发送携带 image_ids ==')
yes(/image_ids\?:\s*number\[\]/.test(api), 'AssistantStreamPayload 声明 image_ids')
yes(/image_ids:\s*payload\.image_ids/.test(api), '/stream 请求体透传 image_ids')
yes(/image_ids\?:\s*number\[\]/.test(apiV2), 'planV2Task 入参声明 image_ids')
yes(/image_ids:\s*imageIds\.length \? imageIds : undefined/.test(dock),
  '/v2/plan 调用携带本次图片 id')
yes(/imageIds\?:\s*number\[\]/.test(store), 'store.send 入参声明 imageIds')
yes(/image_ids:\s*opts\.imageIds/.test(store),
  'store.send 的 SSE 回落仍携带 image_ids')

console.log('\n== 上传中禁止发送 ==')
yes(/const canSend = computed\(\(\) => \{[\s\S]{0,200}uploading\.value[\s\S]{0,60}return false/.test(dock),
  'canSend 在上传中为 false')
yes(/:disabled="!canSend"/.test(dock), '发送按钮 disabled 绑 !canSend')
yes(/:disabled="uploading \|\| store\.sending \|\| planning \|\| pendingImages\.length >= imageLimit"/.test(dock),
  '上传按钮在上传中/发送中/规划中/已达上限时禁用，避免重复批次')
yes(/if \(!files\.length \|\| uploading\.value\) return/.test(dock), 'ingestImages 并发保护')

console.log('\n== 带图导航分支（修复轮 D）==')
yes(
  /if \(isNavigationIntent\(text\)\) \{[\s\S]{0,260}if \(imageIds\.length\) \{[\s\S]{0,220}clearPendingImages\(\)/.test(dock),
  '带图导航明确清空待发送区，不残留到下一轮',
)
yes(
  /imageNavigationUnsupported/.test(dock)
    && /imageNavigationUnsupported/.test(read('src/locales/zh-CN/aiAssistant.ts'))
    && /imageNavigationUnsupported/.test(read('src/locales/en/aiAssistant.ts')),
  '带图导航提示键 zh/en 齐备且被调用',
)

console.log('\n== 消息里的图片展示 ==')
yes(/assistantImagePath\(id, true\)/.test(msg), '缩略图走 /ai/images/{id}/thumb')
yes(/assistantImagePath\(id\)/.test(msg), '点击打开原图接口')
yes(/img\.expired/.test(msg), '过期图片渲染占位而不是破图')
yes(/loading="lazy"/.test(msg), '缩略图懒加载')

console.log('\n== i18n ==')
for (const loc of ['zh-CN', 'en']) {
  const text = read(`src/locales/${loc}/aiAssistant.ts`)
  yes(/imageSendNotice:/.test(text), `${loc} 有 imageSendNotice`)
  yes(/\{days\}/.test(text), `${loc} imageSendNotice 带 {days} 占位`)
  yes(/imageExpired:/.test(text), `${loc} 有 imageExpired`)
}

console.log('\n== 单条消息图片上限（前后端同源） ==')
yes(/image_per_message_max\?:\s*number/.test(api), 'AssistantConfig 声明 image_per_message_max')
yes(/store\.config\?\.image_per_message_max \?\? 6/.test(dock),
  '前端上限读后端配置，配置未加载时回落 6')
yes(/const available = Math\.max\(0, imageLimit\.value - pendingImages\.value\.length\)/.test(dock),
  '按「上限 - 已选」计算本次还能收几张')
yes(/const accepted = files\.slice\(0, available\)/.test(dock),
  '超出上限时截取前 N 张，不整批丢弃')
yes(/:disabled="uploading \|\| store\.sending \|\| planning \|\| pendingImages\.length >= imageLimit"/.test(dock),
  '达到上限后图片入口禁用')
yes(/imageLimitReached/.test(dock)
  && /imageLimitReached/.test(read('src/locales/zh-CN/aiAssistant.ts'))
  && /imageLimitReached/.test(read('src/locales/en/aiAssistant.ts')),
  '超限提示键 zh/en 齐备')
yes(/:disabled="!canSend"/.test(dock) && /imageLimit/.test(dock),
  '发送按钮仍只绑 canSend（图片上限不改变发送语义）')

console.log('\n== 图片点击预览 ==')
const preview = read('src/components/assistant/AssistantImagePreview.vue')
yes(/openPreview\(img\.id\)/.test(msg), '消息缩略图点击走应用内预览')
yes(!/window\.open/.test(codeOnly(msg)), '不再依赖会被浏览器拦截的 window.open')
yes(/AssistantImagePreview/.test(msg) && /AssistantImagePreview/.test(dock),
  '消息与待发送缩略图共用同一个预览层')
yes(/role="dialog"[\s\S]{0,160}aria-modal="true"/.test(preview),
  '预览层有 dialog 语义')
yes(/event\.key !== 'Escape'/.test(preview), 'Esc 可关闭预览')
yes(/addEventListener\('keydown', onKeydown, true\)/.test(preview),
  'Esc 监听在捕获阶段（先于助手面板的 @keydown.esc）')
yes(/event\.stopPropagation\(\)/.test(preview),
  'Esc 不冒泡到助手面板，关预览不会顺带关整个助手')
yes(/emit\('close'\)/.test(preview), 'Esc 真的发出 close（拦截但不关闭会被这条抓住）')
yes(/removeEventListener\('keydown', onKeydown, true\)/.test(preview),
  '关闭/卸载时移除捕获监听，避免重复触发')
yes(/@click\.self="emit\('close'\)"/.test(preview), '点遮罩可关闭预览')
yes(/z-index:\s*3200/.test(preview), '预览层压在助手面板（z-index 3000）之上')
yes(/ai-composer-thumb-open/.test(dock)
  && /@click="openPendingPreview\(img\)"/.test(dock),
  '待发送缩略图可点击打开预览')
yes(/@click\.stop="removeImage\(img\.id\)"/.test(dock),
  '删除按钮阻止冒泡，不会误触预览')

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) { console.log('有断言失败'); process.exit(1) }
console.log('全部通过')
