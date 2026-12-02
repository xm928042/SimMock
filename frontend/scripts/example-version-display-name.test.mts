/**
 * 历史版本操作人昵称 + 评论图片接线守卫（2026-11-24 合批）。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/example-version-display-name.test.mts
 */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

const root = fileURLToPath(new URL('..', import.meta.url))
const apiRaw = readFileSync(`${root}src/api/examples.ts`, 'utf8')
const editorRaw = readFileSync(`${root}src/components/workbench/ExampleEditor.vue`, 'utf8')
const commentsApiRaw = readFileSync(`${root}src/api/comments.ts`, 'utf8')

interface RawSource {
  api: string
  editor: string
}

function interfaceBlock(src: string, name: string): string {
  const start = src.indexOf(`export interface ${name} `)
  assert.ok(start >= 0, `缺少 interface ${name}`)
  const open = src.indexOf('{', start)
  const end = src.indexOf('\n}', open)
  assert.ok(open > start && end > open, `interface ${name} 缺闭合大括号`)
  return src.slice(open, end)
}

function versionDialogBlock(src: string): string {
  const start = src.indexOf('v-model="versionsVisible"')
  assert.ok(start >= 0, '缺少历史版本弹窗')
  const end = src.indexOf('</el-dialog>', start)
  assert.ok(end > start, '历史版本弹窗未闭合')
  return src.slice(start, end)
}

function assertGuards(src: RawSource): void {
  assert.match(
    interfaceBlock(src.api, 'ExampleVersionMeta'),
    /display_name:\s*string\s*\|\s*null/,
    '版本 API 类型必须声明 display_name: string | null',
  )
  const dialog = versionDialogBlock(src.editor)
  assert.match(
    dialog,
    /row\.display_name\s*\|\|\s*row\.created_by_name/,
    '版本列表操作人必须昵称优先、账号名回退',
  )
  assert.match(
    dialog,
    /versionDetail\.display_name\s*\|\|\s*versionDetail\.created_by_name/,
    '版本详情操作人必须昵称优先、账号名回退',
  )
  assert.doesNotMatch(
    dialog,
    /prop="created_by_name"/,
    '不能直接用 prop 显示账号名，否则昵称不生效',
  )
}

assertGuards({ api: apiRaw, editor: editorRaw })

// ---------------------------------------------------------------------------
// 评论图片接线（2026-11-24）：API 契约 + 编辑器入口。运行时 E2E（选图→发表→
// 缩略图→原图预览 → 删除级联）与后端 test_comment_images_api.py 覆盖真行为。
// ---------------------------------------------------------------------------
assert.match(commentsApiRaw, /image_ids\?: number\[\]/, 'ProjectComment 必须声明 image_ids')
assert.match(commentsApiRaw, /export function createCommentWithImages\(/,
  '必须导出带图评论创建（multipart 一次请求落图）')
assert.match(commentsApiRaw, /export function commentImagePath\(/,
  '必须导出受成员校验的图片读取路径')
assert.match(editorRaw, /<input[\s\S]{0,200}class="cmt-image-input"/,
  '评论输入区必须有隐藏文件输入')
assert.match(editorRaw, /class="cmt-image-btn"[\s\S]{0,400}pickCommentImages/,
  '评论输入区必须有添加图片按钮')
assert.match(editorRaw, /class="cmt-thumbs"[\s\S]{0,300}commentImages/,
  '待发送图片缩略图必须渲染')
assert.match(editorRaw, /class="cmt-images"[\s\S]{0,300}openCommentImage\(imageId\)/,
  '评论列表图片缩略图必须可点开原图')
assert.match(editorRaw, /AssistantImagePreview/, '原图预览复用助手预览层')
assert.match(editorRaw, /await createCommentWithImages\(/
  && /const blobs = commentImages\.value\.map/, '有图片时把待发送图片一并提交')
assert.match(editorRaw, /onBeforeUnmount[\s\S]{0,600}revokeObjectURL/,
  '卸载时必须回收图片 objectURL')

// ---------------------------------------------------------------------------
// 评论输入区与 AI 助手同构 + 粘贴图片（2026-11-25）
// ---------------------------------------------------------------------------
assert.match(editorRaw, /<div class="cmt-composer" @paste="onCommentPaste">/,
  '评论输入区必须监听粘贴，图片入口与助手一致')
assert.match(editorRaw, /function onCommentPaste\(event: ClipboardEvent\)\s*\{[\s\S]{0,300}clipboardData\?\.files/,
  '粘贴处理器必须读取剪贴板文件')
assert.match(editorRaw, /class="cmt-composer-send"[\s\S]{0,400}ArrowUpBold/,
  '评论发送按钮必须是圆形图标按钮（与助手一致）')
assert.match(editorRaw, /\.cmt-list\s*\{[^}]*scrollbar-gutter:\s*stable/,
  '评论列表必须常驻滚动条槽位，出现滚动条时行宽与删除按钮不能位移')
assert.match(editorRaw, /const commentSort = ref<'desc' \| 'asc'>\('desc'\)/,
  '评论默认必须时间倒序（最新在前）')
assert.match(editorRaw, /v-for="c in sortedComments"/,
  '评论列表必须渲染排序后的集合，而不是接口原始顺序')
assert.match(editorRaw, /@click="toggleCommentSort"/,
  '标题右侧必须有排序切换按钮')
assert.match(editorRaw, /async function toggleCommentSort\(\)[\s\S]{0,300}cmtListEl\.value\?\.scrollTo\(\{ top: 0 \}\)/,
  '切换排序后列表必须回到顶部')
assert.match(editorRaw, /\.cmt-composer :deep\(\.el-textarea__inner\)\s*\{[^}]*scrollbar-gutter:\s*stable/,
  '评论文本框必须常驻滚动条槽位，长文本出滚动条时不能挤压正文')
assert.match(editorRaw, /\.cmt-composer :deep\(\.el-textarea > textarea\[style\*="z-index: -1000"\]\)\s*\{[^}]*scrollbar-gutter:\s*stable/,
  'EP 隐藏测高克隆必须补同一槽位，否则换行边界提前出滚动条（闪跳）')

// 自证：旧写法（无 display_name、直接 prop 显示账号名）必须被守卫挡住。
const oldApi = apiRaw.replace(/^\s*display_name:\s*string\s*\|\s*null\n/m, '')
const oldEditor = editorRaw
  .replace(/row\.display_name\s*\|\|\s*row\.created_by_name/, 'row.created_by_name')
  .replace(/versionDetail\.display_name\s*\|\|\s*versionDetail\.created_by_name/, 'versionDetail.created_by_name')
assert.throws(
  () => assertGuards({ api: oldApi, editor: editorRaw }),
  /display_name/,
  '变异：删掉 API 类型字段应红',
)
assert.throws(
  () => assertGuards({ api: apiRaw, editor: oldEditor }),
  /昵称优先|不能直接用 prop/,
  '变异：模板改回账号名应红',
)
console.log('✓ 历史版本操作人昵称显示守卫通过（含 2 项自证）')
