import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import postcss from 'postcss'
import type { Declaration } from 'postcss'

const login = readFileSync(new URL('../src/views/LoginView.vue', import.meta.url), 'utf8')
const style = login.slice(login.indexOf('<style scoped>'))
assert.match(style, /\.login-page\s*\{[\s\S]*?height:\s*100vh;[\s\S]*?height:\s*100dvh;/)
assert.match(style, /\.login-page\s*\{[\s\S]*?overflow-y:\s*auto;/)
assert.match(style, /\.login-page\s*\{[\s\S]*?align-items:\s*flex-start;/)
assert.match(style, /\.login-card\s*\{[\s\S]*?margin:\s*auto 0;/)
assert.match(style, /@media\s*\(max-width:\s*820px\)/)
assert.match(style, /\.login-card\s*\{\s*grid-template-columns:\s*1fr;/)
assert.match(style, /@media\s*\(max-height:\s*620px\),\s*\(max-width:\s*480px\)/)
assert.match(style, /\.login-left\s*\{\s*display:\s*none;/)
assert.match(style, /\.login-card\s*\{\s*grid-template-columns:\s*1fr;\s*width:\s*min\(420px, 100%\);/)
assert.match(style, /@media\s*\(min-width:\s*481px\) and \(max-width:\s*820px\) and \(max-height:\s*960px\)/)
assert.match(style, /\.login-left \.terminal\s*\{\s*display:\s*none;/)
// 终端 JSON 的缩进靠逐字符 span 里的空格；容器必须保留空白（pre-wrap），
// 否则默认 normal 会折叠掉每行开头的空格（实测行首空格 span 宽度为 0）。
// 高度必须跟随内容：英文 slogan 让 title 行折成两行（7 行 → 8 行），
// 写死 height 会把末尾的 "}" 裁掉（用户实测截图）。
// 用 PostCSS 真解析而不是手写正则：无分号、大小写、媒体查询内覆盖、
// min-height 后者覆盖等写法都能让 `{([^}]*)}` 静默失配/假绿。
const cssText = style.replace(/^<style scoped>/, '').replace(/<\/style>[\s\S]*$/, '')
const cssRoot = postcss.parse(cssText)
const targetDecls: Declaration[] = []
let targetRuleCount = 0
cssRoot.walkRules((rule) => {
  if (!rule.selectors.some((s) => s.trim() === '.type-target')) return
  targetRuleCount++
  rule.each((node) => {
    if (node.type === 'decl') targetDecls.push(node)
  })
})
assert.ok(targetRuleCount > 0, '.type-target rule missing')
const declValues = (prop: string) =>
  targetDecls.filter((d) => d.prop.toLowerCase() === prop).map((d) => d.value.trim())
const lastDecl = (prop: string) => declValues(prop).at(-1) ?? null

assert.equal(lastDecl('white-space'), 'pre-wrap')
assert.equal(lastDecl('height'), null)
assert.equal(lastDecl('min-height'), '12.8em')
// 上方 JSON 不被日志挤压
assert.ok(lastDecl('flex') === 'none' || lastDecl('flex-shrink') === '0', '.type-target must not shrink')
// 不允许再次引入裁切
assert.equal(lastDecl('overflow'), null)
console.log('login-reflow: scroll-safe layout and narrow/short viewport breakpoints passed')
