/**
 * 全局助手 dock 守卫（Task 11）。
 *
 * 钉三件事：
 *   1. 面板确实挂在 App.vue，且只在「已登录 + 非登录页」出现 —— 挂错层会让
 *      登录页也冒出一个悬浮球，或者页面切走后助手消失。
 *   2. 中英文案键集合逐字相同（缺键在运行期只会渲染出原始 key，不会报错）。
 *   3. 两个新组件没有中文硬编码 —— 判据复用 CJK 守卫的基线机制：基线里
 *      **没有**这两个文件，就意味着它们的中文字符串数必须为 0（加基线等于
 *      给自己开后门，本守卫直接把它判红）。
 */
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

import enAssistant from '../src/locales/en/aiAssistant.ts'
import zhAssistant from '../src/locales/zh-CN/aiAssistant.ts'

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

const root = fileURLToPath(new URL('..', import.meta.url))
const read = (p: string) => readFileSync(`${root}${p}`, 'utf8')
/** 只看代码行：注释里出现 `provide(...)` / 组件名是说明文字，不是实现。 */
const codeOnly = (src: string) =>
  src
    .split('\n')
    .filter((line) => !/^\s*(\*|\/\/|<!--|--)/.test(line))
    .join('\n')

const appCode = codeOnly(read('src/App.vue'))
const dock = read('src/components/assistant/AiAssistantDock.vue')
const bubble = read('src/components/assistant/AssistantMessage.vue')
const dockCode = codeOnly(dock)
const bubbleCode = codeOnly(bubble)

console.log('\n== 挂载位置与显示条件 ==')
yes(/AiAssistantDock\.vue'/.test(appCode), 'App.vue 引入 AiAssistantDock')
yes(/<AiAssistantDock\b/.test(appCode), 'App.vue 挂载 <AiAssistantDock>')
yes(/route\.name\s*!==\s*['"]login['"]/.test(appCode), '登录页不显示（按路由名判断）')
yes(/authStore\.token|useAuthStore\(\)/.test(appCode), '按 auth store 的 token 判断登录')

console.log('\n== 组件契约 ==')
yes(/useAssistantStore\(\)/.test(dockCode), 'dock 使用 assistant store')
yes(/inject\b[\s\S]{0,120}['"]openManual['"]/.test(dockCode), 'dock 通过 openManual 打开手册（Task 12 的注入键）')
yes(/t\(\s*['"]aiAssistant\.button['"]\s*\)/.test(dockCode), '悬浮球 aria-label 走 i18n 的 aiAssistant.button')
const navigateCode = /router\.push\(\{\s*name/.test(dockCode) || /router\.push\(\{\s*name/.test(bubbleCode)
yes(navigateCode, '跳转按钮走 router.push({ name })')
yes(/defineProps<\{\s*message:/.test(bubbleCode), 'AssistantMessage 通过 props 接收消息')
yes(/citations/.test(bubbleCode), 'AssistantMessage 渲染 citations')
yes(/navigate/.test(bubbleCode), 'AssistantMessage 渲染 navigate')

console.log('\n== 确认卡事件转发（2026-11-01 实测回归）==')
// 取消按钮此前只转发 card、没有把消息对象传下去，onActionCancel 收到 undefined
// 后什么也不做 —— 卡片留在会话里，用户以为取消了其实还能点「确认执行」。
yes(
  /@action-cancel="\(card\) => onActionCancel\(card, m\)"/.test(dockCode),
  '取消事件必须带上消息对象（否则卡片摘不掉）',
)
// C6 spec §9.4 第 5 步：确认执行后跳转到新项目。此前只摘卡不改路由。
yes(
  /applyProjectCard\(card\)[\s\S]{0,400}card\.project_id[\s\S]{0,300}router\.push\(\{\s*name:\s*['"]project-workbench['"]/.test(dockCode),
  'C6 执行成功后跳转到 project-workbench',
)
// 按钮文案是「同意并继续」：授权成功后要自动重发触发消息，否则用户得把
// 同一句话再打一遍，grant 卡看起来像没生效（spec §9.4「同意 → 收集/生成」）。
yes(
  /onActionGrant[\s\S]{0,900}store\.send\(/.test(dockCode),
  '授权成功后自动续跑触发授权卡的用户消息',
)

console.log('\n== 超长输入与草稿归还 ==')
// 后端已改成截断继续（不再 422），但用户粘一段长文时仍要看得见「被截了」，
// 否则他以为整段都发给了模型。maxlength + show-word-limit 是 el-input 里
// 唯一能让人当场看见的机制。
yes(/:maxlength="MESSAGE_LIMIT"/.test(dockCode), '输入框带上限（超出部分当场可见）')
yes(/show-word-limit/.test(dockCode), '输入框显示字数')
// 发送失败（网络断、后端拒）时正文必须还回输入框：用户刚粘进来的一大段，
// 不该因为一次失败就没了。
yes(/const ok = await store\.send\(text\)/.test(dockCode), 'submit 等发送结果再收尾')
yes(
  /if \(!ok && !draft\.value\) draft\.value = text/.test(dockCode),
  '发送失败把草稿还回输入框（且不覆盖用户在等待期间新打的字）',
)
// 前后端各有一个上限，漂移了就会「前端允许发、后端偷偷截」——用户发完
// 才发现模型没看到后半段。直接读后端源码对账，不让两个数字各写各的。
const feLimit = dockCode.match(/const MESSAGE_LIMIT = (\d+)/)?.[1]
const beLimit = read('../backend/app/services/ai_assistant/prompt.py')
  .match(/^MESSAGE_LIMIT = (\d+)/m)?.[1]
yes(
  !!feLimit && feLimit === beLimit,
  `前端上限与后端 prompt.MESSAGE_LIMIT 一致（前端 ${feLimit} / 后端 ${beLimit}）`,
)

console.log('\n== 「去设置」不能是死路 ==')
// /settings 是 requiresAdmin 路由：非管理员 router.push({name:'settings'})
// 会被 replace 回项目列表。而这条横幅的目标人群恰恰是没有个人配置的
// 普通用户——他们点进去只会闪一下设置页然后被弹走，页面上没有任何入口。
yes(/inject\b[\s\S]{0,160}['"]openPersonalAiSettings['"]/.test(dockCode),
  'dock 通过 openPersonalAiSettings 打开个人配置（非管理员可达）')
yes(/router\.push\(\{\s*name:\s*['"]settings['"]/.test(dockCode) === false,
  '不再跳到管理员路由 settings')
yes(/provide\(['"]openPersonalAiSettings['"]/.test(appCode),
  'App.vue 提供 openPersonalAiSettings')
yes(/<PersonalAiSettings\b/.test(appCode), 'App.vue 挂载个人配置对话框')

console.log('\n== 上下文随页面更新（spec D3）==')
// 面板是全局的、切页面不丢会话（D2），所以「打开时取一次上下文」不够：
// 在项目 A 打开面板，再导航到项目 B 的接口页，问「这个接口的入参」时必须
// 带 B 的 project_id / api_id，否则查询打向 A。
yes(/watch\(\s*\(\)\s*=>\s*route\.fullPath/.test(dockCode), 'watch 路由变化')
yes(/updateContext\(currentContext\(\)\)/.test(dockCode), '路由变化时更新 store 上下文')

// 面板是固定高度的纵向 flex 容器。内容很长或配置警告出现时，消息区必须
// 自己滚动，头部/警告/输入区不能被 flex-shrink 挤到容器外（下半区消失）。
yes(/\.ai-body\s*\{[^}]*flex:\s*1\s+1\s+auto;[^}]*min-height:\s*0;/s.test(dock),
  '消息区占用剩余高度并允许内部滚动')
for (const section of ['ai-head', 'ai-warn', 'ai-foot']) {
  const css = dock.match(new RegExp(\\`.\\${section}\\\\s*\\\\{([^}]*)\\\\}\\`, 's'))?.[1] ?? ''
  yes(/flex:\\s*0\\s+0\\s+auto;/.test(css), `${section} 不允许被 flex 压缩`)
}

console.log('\n== 无配置时确定性导航仍可用 ==')
// 页面导航不调用模型。无个人配置的普通用户说「打开审计」也必须能执行，
// 否则全局入口在最基础的 C2 能力上就是失效的。
yes(/canSend = computed\(\(\) => \{[\s\S]{0,200}isNavigationIntent/.test(dockCode),
  'canSend 放行确定性导航意图')
// 前端别名/动词与后端 capabilities.py 必须同源：两套各写各的必然漂移，
// 漂移的形态就是「前端放行了、后端路由不到」或反之。
const intentsCode = read('src/utils/assistantIntents.ts')
const beCap = read('../backend/app/services/ai_assistant/capabilities.py')
const sharedWords = ['项目列表', '审计', '用户管理', '设置', '打开', '跳到', '跳转', '看看', '进入']
const drifted = sharedWords.filter((w) => !intentsCode.includes(w) || !beCap.includes(w))
yes(drifted.length === 0, drifted.length === 0
  ? `导航别名/动词前后端逐字一致（${sharedWords.length} 词）`
  : `前后端导航词不一致：${drifted.join(', ')}`)

console.log('\n== 中文输入法回车不得误发 ==')
// 输入拼音时按回车是**选候选词**，不是发送。el-input 的 keydown 此时带着
// isComposing=true（部分浏览器是 keyCode 229）。不挡的话，半成品拼音会被
// 当成消息发出，草稿同时清空——中文用户每条消息都可能踩到。
yes(/@keydown\.enter\.exact\.prevent="onEnter"/.test(dockCode), '回车走 onEnter 包装')
yes(/e\.isComposing/.test(dockCode), 'onEnter 检查 isComposing')
yes(/keyCode\s*===\s*229/.test(dockCode), 'onEnter 兼容 keyCode 229')

console.log('\n== 双语文案 ==')
const zhKeys = Object.keys(zhAssistant).sort()
const enKeys = Object.keys(enAssistant).sort()
yes(zhKeys.join(',') === enKeys.join(','), `中英键集合相同（zh=${zhKeys.length} / en=${enKeys.length}）`)
const required = [
  'button', 'title', 'placeholder', 'send', 'stop', 'newChat', 'history',
  'config', 'notConfigured', 'citations', 'openManual', 'navigate', 'empty', 'error',
]
const missing = required.filter((k) => !zhKeys.includes(k))
yes(missing.length === 0, missing.length === 0 ? '必备键齐全' : `缺键：${missing.join(', ')}`)
const badZh = zhKeys.filter((k) => !(zhAssistant as Record<string, string>)[k]?.trim())
const badEn = enKeys.filter((k) => !(enAssistant as Record<string, string>)[k]?.trim())
yes(badZh.length === 0, badZh.length === 0 ? '中文文案均非空' : `中文空值：${badZh.join(', ')}`)
yes(badEn.length === 0, badEn.length === 0 ? '英文文案均非空' : `英文空值：${badEn.join(', ')}`)
const cjkInEn = enKeys.filter((k) => /[㐀-䶿一-鿿豈-﫿]/.test((enAssistant as Record<string, string>)[k] ?? ''))
yes(cjkInEn.length === 0, cjkInEn.length === 0 ? '英文文案无中文残留' : `英文里混了中文：${cjkInEn.join(', ')}`)

console.log('\n== 组件零中文硬编码 ==')
const baseline = JSON.parse(read('scripts/i18n-cjk-baseline.json')) as Record<string, number>
for (const p of [
  'src/components/assistant/AiAssistantDock.vue',
  'src/components/assistant/AssistantMessage.vue',
]) {
  yes(!(p in baseline), `${p} 不在 CJK 基线里（中文字符串数必须为 0）`)
}

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) { console.log('有断言失败'); process.exit(1) }
console.log('全部通过')
