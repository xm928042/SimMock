/**
 * 个人 AI 配置内容组件守卫（原拆分守卫；弹窗外壳已于 2026-11-25 删除）。
 *
 * 列表/表单逻辑只有 PersonalAiSettingsContent.vue 一份，入口只有
 * 个人中心 →「AI 配置」Tab。任何地方重抄一份列表/表单逻辑、或重新挂一个
 * dialog 外壳，都会让两边开始漂移 —— 这里钉「逻辑只有一份、入口只有一个」。
 */
import { existsSync, readFileSync, readdirSync, statSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

const root = fileURLToPath(new URL('..', import.meta.url))
let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

const CONTENT = `${root}src/components/assistant/PersonalAiSettingsContent.vue`

if (!existsSync(CONTENT)) {
  console.error('✗ PersonalAiSettingsContent.vue 不存在')
  process.exit(1)
}

const content = readFileSync(CONTENT, 'utf8')
const cTpl = content.slice(0, content.indexOf('<script setup'))
const cScript = content.slice(content.indexOf('<script setup'))

console.log('\n== 0) 入口唯一 ==')
{
  yes(!existsSync(`${root}src/components/assistant/PersonalAiSettings.vue`), '弹窗外壳不存在')
  const importers: string[] = []
  const walk = (dir: string) => {
    for (const name of readdirSync(dir)) {
      const p = `${dir}/${name}`
      if (statSync(p).isDirectory()) walk(p)
      else if (p.endsWith('.vue') && readFileSync(p, 'utf8').includes('PersonalAiSettingsContent'))
        importers.push(p.replace(`${root}`, ''))
    }
  }
  walk(`${root}src`)
  yes(importers.length === 1 && importers[0] === 'src/views/PersonalCenterView.vue',
    `★内容组件只有个人中心一个入口（实际 ${importers.join(',') || 'none'}）`)
}

console.log('\n== 1) Content：无外层 dialog，保留列表与表单 ==')
{
  yes(!/v-model="dialogVisible"/.test(cTpl), 'Content 没有外层 dialog 的 v-model')
  yes(!/<el-dialog\s+v-model="dialogVisible"/.test(cTpl), 'Content 不以 dialog 为根')
  yes(/v-model="formVisible"/.test(cTpl), 'Content 保留新建/编辑子 dialog')
  /* 2026-11-17：卡片列表改为与系统设置/项目设置共用 theme.css 的 .mp-cfg-*，
     静态 class 里同时保留 pa-list（个人 AI 列表自己的滚动约束）。
     逐 token 判，避免 \bpa-list\b 命中 pa-list-granted 造成假绿。 */
  const classTokens = [...cTpl.matchAll(/class="([^"]*)"/g)]
    .flatMap((m) => m[1].split(/\s+/))
  yes(classTokens.includes('pa-list'), 'Content 渲染配置列表')
  yes(classTokens.includes('mp-cfg-list') && classTokens.includes('mp-cfg-card'),
    'Content 的卡片复用 theme.css 的 .mp-cfg-*（与系统设置/数据源同一套）')
  yes(/el-skeleton/.test(cTpl) && /el-empty/.test(cTpl), 'Content 保留骨架屏与空态')
  yes(!/t\('common\.action\.close'\)/.test(cTpl), 'Content 不渲染「关闭」按钮（footer 属于已删除的弹窗外壳）')
}

console.log('\n== 2) Content：挂载即加载 ==')
{
  yes(/autoload/.test(cScript), 'Content 接受 autoload 开关（默认 true）')
  yes(/defineExpose\(\s*\{\s*load\s*\}\s*\)/.test(cScript), 'Content 暴露 load（既有接口）')
  yes(/listMyAIConfigs/.test(cScript), 'Content 是列表数据的唯一来源')
  yes(/onMounted\(/.test(cScript), 'Content 挂载时按 autoload 自行加载（个人中心 Tab 形态）')
}

console.log('\n== 5) 个人配置与系统授权配置合并为一个列表（2026-11-17） ==')
{
  yes(/listMyGrantedAIConfigs/.test(cScript), 'Content 拉取系统授权配置')
  /* 2026-11-17：两组都加了 .slice().sort(byIdDesc)（点设为默认不重排），
     断言跟着链式调用走 —— 只写 ...granted.value.map 会在排序后失配。 */
  yes(/const merged = computed/.test(cScript) &&
      /\.\.\.granted\.value\.slice\(\)\.sort\(byIdDesc\)\.map\(/.test(cScript),
    '个人配置与系统授权配置合并进 merged 计算属性')
  yes(/v-for="row in merged"/.test(cTpl), '两者共用同一个列表渲染')
  yes(/const byIdDesc/.test(cScript) &&
      (cScript.match(/\.slice\(\)\.sort\(byIdDesc\)/g) ?? []).length === 2,
    '两组都按 id 倒序（点设为默认不重排卡片）')
  yes(/personalSourcePersonal/.test(cTpl) && /personalSourceSystem/.test(cTpl),
    '每张卡片用「个人 / 系统」标签标注来源')
  yes(!/pa-granted/.test(cTpl), '★不再有独立的系统授权分区（取消上下分层）')
  yes(/const merged = computed/.test(cScript) && /available: c\.has_key && c\.user_enabled/.test(cScript),
    '系统行的可用性 = Key 可解 且 本人未停用')

  const actionsAt = cTpl.indexOf('class="mp-cfg-actions"')
  const actions = cTpl.slice(actionsAt, cTpl.indexOf('</span>', actionsAt))
  yes(actionsAt > 0 && actions.length > 0, '动作区在模板中可定位（防空切片让否定断言假绿）')
  yes(/<template v-if="row\.personal">/.test(actions) &&
      actions.indexOf('v-if="row.personal"') < actions.indexOf('openForm('),
    '★测试/编辑/删除只在个人行渲染（系统授权只读）')
  yes(/:disabled="!row\.available \|\| row\.is_default"/.test(actions),
    '设为默认始终渲染，不可用或已是默认时置灰')
  yes(!/v-if="row\.available && !row\.is_default"/.test(actions),
    '★不再用 v-if 隐藏设为默认（默认切换时按钮不会左右跳）')
  yes(/<label class="mp-cfg-switch">[\s\S]{0,300}<el-switch/.test(cTpl),
    '所有行都有启停开关（系统行只影响本人）')
  yes(!/<label v-if="row\.personal" class="mp-cfg-switch">/.test(cTpl),
    '★开关不再只限个人行（系统行也缺启停）')
  yes(/setMyGrantedAIConfigEnabled/.test(cScript),
    '系统行开关调用本人启停接口')
  yes(/setMyGrantedAIConfigEnabled\(row\.id, value\)/.test(cScript),
    '★onToggleGranted 里有真实调用（只留 import/标识符不算）')
  yes(/onToggleRow[\s\S]{0,400}onToggleGranted\(row\.granted, value\)/.test(cScript),
    '系统行开关实际分发到 onToggleGranted（防止只 import 不调用）')
  yes(/enabled: c\.user_enabled/.test(cScript),
    '系统行开关值取本人偏好 user_enabled（不是管理员 is_enabled）')
  yes(/:model-value="row\.enabled"/.test(cTpl), '开关绑定合并行的 enabled')
  yes(/const seq = \+\+loadSeq/.test(cScript) &&
      /seq !== loadSeq\) return/.test(cScript),
    'load() 用序号丢弃陈旧响应（并发启停不闪回旧值）')
  yes(/loading\.value = !hasLoaded\.value/.test(cScript),
    '只有首次加载显示骨架，刷新时不闪整块列表')
  /* 只查 busyKeys 这个名字存在太弱：改成单槽 ref<string|null> 也能过。
     钉住「Set + 复制后增删」的形状，才能兜住两行并发切换。 */
  yes(/busyKeys = ref<Set<string>>\(new Set\(\)\)/.test(cScript) &&
      /const next = new Set\(busyKeys\.value\)/.test(cScript) &&
      /next\.add\(key\)[\s\S]{0,80}next\.delete\(key\)/.test(cScript),
    '开关 loading 用集合，两行并发切换时互不抹掉 loading')
  yes(/:loading="busyKeys\.has\(row\.key\)"/.test(cTpl),
    '★模板的 loading 真的接 busyKeys（防换回单槽 busyId 仍全绿）')
  yes(/if \(grantedRes\) granted\.value = grantedRes\.data/.test(cScript) &&
      !/grantedRes\?\.data \?\? \[\]/.test(cScript),
    '★granted 单侧失败时保留旧列表（一次抖动不清空全部系统行）')

  const api = readFileSync(`${root}src/api/aiProviders.ts`, 'utf8')
  yes(/export function listMyGrantedAIConfigs/.test(api), 'API 导出 listMyGrantedAIConfigs')
  yes(/\/api\/v1\/users\/me\/granted-ai-configs/.test(api), '只读接口路径正确')
  yes(/export function setMyGrantedAIConfigEnabled/.test(api) &&
      /granted-ai-configs\/\$\{configId\}/.test(api) &&
      /user_enabled/.test(api),
    'API 导出本人启停函数（PUT + user_enabled）')
}

console.log(`\n${pass} 条通过 / ${fails} 条失败`)
process.exit(fails === 0 ? 0 : 1)
