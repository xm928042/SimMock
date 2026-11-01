import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'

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
console.log('login-reflow: scroll-safe layout and narrow/short viewport breakpoints passed')
