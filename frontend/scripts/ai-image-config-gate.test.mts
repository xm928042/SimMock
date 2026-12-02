/**
 * AI 图片总开关的跨端接线守卫（最终分支评审 P1）。
 *
 * 后端 /assistant/config 下发 image_enabled；前端三入口、待发送区都受它
 * 控制；上传的唯一入口 ingestImages 必须二次拦截，避免 DOM 隐藏被绕过或
 * 配置在上传途中变为 false 时仍把字节发给后端。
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
const codeOnly = (src: string) =>
  src
    .split('\n')
    .filter((line) => !/^\s*(\*|\/\/|#|<!--|--)/.test(line))
    .join('\n')

const router = codeOnly(read('../backend/app/routers/ai_assistant.py'))
const api = codeOnly(read('src/api/aiAssistant.ts'))
const dock = codeOnly(read('src/components/assistant/AiAssistantDock.vue'))

console.log('\n== 后端配置契约 ==')
yes(/class AssistantConfigRead[\s\S]{0,500}image_enabled:\s*bool\s*=\s*True/.test(router),
  '响应模型声明 image_enabled，默认 true')
yes(/reject_current_images_if_disabled\(session, payload\.image_ids\)/.test(router)
  && /reject_current_images_if_disabled\(session, image_ids\)/.test(codeOnly(read('../backend/app/services/ai_assistant/runner.py'))),
  'V1 runner 与 V2 plan 都在建会话/绑图前拒绝带图请求')
const gate = codeOnly(read('../backend/app/services/ai_image_gate.py'))
const uploadRouter = codeOnly(read('../backend/app/routers/ai_images.py'))
yes(/await image_enabled\(session\)/.test(router)
  && /if not await image_enabled\(session\)/.test(uploadRouter)
  && /reject_current_images_if_disabled[\s\S]{0,400}?await image_enabled\(session\)/.test(gate),
  'config / 上传 / V1-V2 三面共用 ai_image_gate 单一判据')
yes(/SETTING_KEY\s*=\s*["']ai_image_enabled["']/.test(gate)
  && (router.match(/["']ai_image_enabled["']/g) ?? []).length === 0
  && (uploadRouter.match(/["']ai_image_enabled["']/g) ?? []).length === 0,
  '开关键名只在 ai_image_gate 定义一次，调用方不手写第二份')
const returnBodies = [...router.matchAll(/return AssistantConfigRead\(([\s\S]*?)\n\s*\)/g)].map(m => m[1])
yes(returnBodies.length === 2 && returnBodies.every(body => /image_enabled=image_enabled/.test(body)),
  '已配置与未配置两个 return 分支都下发开关（不是只覆盖一条）')

console.log('\n== 前端类型与唯一判据 ==')
yes(/interface AssistantConfig[\s\S]{0,300}image_enabled\?:\s*boolean/.test(api),
  'AssistantConfig 声明 image_enabled')
yes(/const imageEnabled = computed\(\(\) => store\.config\?\.image_enabled !== false\)/.test(dock),
  '组件用单一 computed 判据，配置未加载时保持默认可用')

console.log('\n== 三入口与待发送区均隐藏 ==')
const submitBody = dock.match(/async function submit\(\) \{([\s\S]*?)\n  const imageIds = images\.map/)
yes(submitBody !== null
  && /if \(!imageEnabled\.value\) clearPendingImages\(\)/.test(submitBody[1])
  && !/if \(!imageEnabled\.value\) \{[\s\S]{0,160}?return/.test(submitBody[1]),
  'submit 只丢弃待发送图片：开关 false 时纯文本仍继续发送，不能整条消息 return')
const ingestBody = dock.match(/async function ingestImages\(files: File\[\]\) \{([\s\S]*?)\n\}/)
yes(ingestBody !== null && /await uploadAssistantImages\(prepared\)[\s\S]{0,300}?if \(!imageEnabled\.value\) \{[\s\S]{0,100}?return\s*\}/.test(ingestBody[1]),
  '上传 await 后、push 前重判开关，阻止在途结果落地')
const composerImages = dock.match(/<template v-if="imageEnabled">([\s\S]*?)<\/template>/)
yes(composerImages !== null && /class="ai-composer-thumb"/.test(composerImages[1]),
  '待发送缩略图区受 imageEnabled 控制')
yes(/<p v-if="[^"]*imageEnabled[^"]*" class="ai-image-notice"/.test(dock),
  '保留天数提示受 imageEnabled 控制')
const fileInput = dock.match(/<input[\s\S]{0,250}?class="ai-image-input"[\s\S]{0,250}?\/>/)
yes(fileInput !== null && /v-if="[^"]*imageEnabled[^"]*"/.test(fileInput[0]),
  '隐藏 file input 受 imageEnabled 控制')
yes(composerImages !== null && /class="ai-composer-icon"/.test(composerImages[1]),
  '图片选择按钮受 imageEnabled 控制')
yes(/@paste="onPaste"/.test(dock) && /@drop\.prevent="onDrop"/.test(dock),
  '粘贴/拖拽入口仍绑定统一处理函数')
for (const handler of ['onPaste', 'onDrop', 'onFilePicked']) {
  const body = dock.match(new RegExp(`function ${handler}\\([^)]*\\) \\{([\\s\\S]*?)\\n\\}`))
  yes(body !== null && /void ingestImages\(files\)/.test(body[1])
      && !/pendingImages\.value\.(push|splice)\(/.test(body[1]),
    `${handler} 只经 ingestImages 写入待发送区，没有直写绕过`)
}
yes(/async function ingestImages\([\s\S]{0,400}?if \(!imageEnabled\.value\) return/.test(dock),
  'ingestImages 在读取文件前按开关拒绝（三入口共用的硬门）')
yes(/watch\(imageEnabled,[\s\S]{0,180}?clearPendingImages\(\)/.test(dock),
  '开关变 false 时清空待发送图片，避免下一条消息误带')

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) { console.log('有断言失败'); process.exit(1) }
console.log('全部通过')
