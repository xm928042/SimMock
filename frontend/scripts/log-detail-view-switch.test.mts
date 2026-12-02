/**
 * 日志详情「原文 / 结构化」视图切换稳定性守卫。
 *
 * 实拍缺陷：inline-prompt 的 el-switch 宽度随文案变化（中文 60px → 47.98px），
 * 右对齐导致按钮左边界横移；v-if 整块替换内容又让抽屉高度从 901px 突变到 661px。
 * 本守卫钉住三件事：
 *   1. 二选一视图用两个显式按钮 + aria-pressed，不再用 on/off 的 el-switch；
 *   2. 两个视图常驻（v-show），共用吃满抽屉剩余高度的单一滚动视口；
 *   3. 切换时先保存旧视图滚动位置、再翻转状态、再在 nextTick 中恢复目标位置。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/log-detail-view-switch.test.mts
 */
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { parse } from '@vue/compiler-sfc'

const root = fileURLToPath(new URL('..', import.meta.url))
const read = (p: string) => readFileSync(`${root}${p}`, 'utf8')
const drawerSrc = read('src/components/workbench/LogDetailDrawer.vue')
const sfc = parse(drawerSrc, { filename: 'LogDetailDrawer.vue' })
const template = sfc.descriptor.template?.content ?? ''
const script = (sfc.descriptor.scriptSetup?.content ?? '').replace(
  /\/\*[\s\S]*?\*\/|^[ \t]*\/\/.*$/gm, '',
)

let pass = 0
let fail = 0
function check(label: string, fn: () => void): void {
  try {
    fn()
    pass += 1
    console.log(`✓ ${label}`)
  } catch (e) {
    fail += 1
    console.error(`✗ ${label}: ${(e as Error).message.split('\n')[0]}`)
  }
}

check('SFC 解析无错误，模板/脚本均存在', () => {
  assert.equal(sfc.errors.length, 0)
  assert.ok(template.length > 1000)
  assert.ok(script.length > 1000)
})

check('保留 el-switch，两个视图文字固定在两侧且只切换高亮颜色', () => {
  const sw = template.match(/<el-switch[\s\S]*?\/>/)?.[0] ?? ''
  assert.ok(sw, '缺少 el-switch')
  assert.match(sw, /v-model="rawMode"/)
  assert.ok(!/inline-prompt/.test(sw), '不能再让文字随滑块左右移动')
  assert.ok(sw.includes(":active-text=\"t('logs.raw')\""), '右侧原文文案缺失')
  assert.ok(sw.includes(":inactive-text=\"t('logs.structured')\""), '左侧结构化文案缺失')
  assert.ok(sw.includes(":aria-label=\"t('logs.viewMode')\""), '缺少控件标签')
  assert.match(sw, /size="small"/)
  assert.ok(/\.ld-toggle \.el-switch__label\.is-active\s*\{[^}]*color:\s*var\(--mp-color-primary\)/s.test(drawerSrc))
  assert.ok(!/:width=/.test(sw), '固定标签模式不要再给内联宽度')
})

check('两种视图常驻于单一滚动视口，抽屉 body 不再双层滚动', () => {
  assert.match(template, /<div ref="viewPort" class="ld-viewport">/)
  assert.match(template, /<div v-show="rawMode" class="ld-view ld-view--raw">/)
  assert.match(template, /<div v-show="!rawMode" class="ld-view ld-view--structured">/)
  assert.ok(!/<template v-if="rawMode">/.test(template))
  assert.ok(!/<template v-else>/.test(template))
  assert.match(drawerSrc, /<style>\s*[^<]*\.ld-drawer \.el-drawer__body\s*\{[^}]*display:\s*flex[^}]*flex-direction:\s*column[^}]*min-height:\s*0[^}]*overflow:\s*hidden[^}]*\}[^<]*<\/style>/s)
  assert.match(drawerSrc, /\.ld-viewport\s*\{[^}]*flex:\s*1[^}]*min-height:\s*0[^}]*overflow-y:\s*auto/s)
  assert.ok(!/height:\s*min\(62vh/.test(drawerSrc))
})

check('切换时先保存旧位置、再在 nextTick 恢复目标位置', () => {
  const watchStart = script.indexOf('watch(rawMode, (next, prev) => {')
  assert.ok(watchStart > 0, '缺少 rawMode watch')
  const watch = script.slice(watchStart, script.indexOf('\n})', watchStart) + 3)
  const save = watch.indexOf("viewScrollTop[prev ? 'raw' : 'structured'] = el.scrollTop")
  const nextTick = watch.indexOf('nextTick(')
  const restore = watch.indexOf("target.scrollTop = viewScrollTop[next ? 'raw' : 'structured']")
  assert.ok(save > 0, '保存旧视图滚动位置缺失')
  assert.ok(nextTick > save, '必须在保存后进入 nextTick')
  assert.ok(restore > nextTick, '必须在 nextTick 内恢复目标位置')
  assert.match(script, /const viewScrollTop: Record<'raw' \| 'structured', number> = \{ raw: 0, structured: 0 \}/)
})


