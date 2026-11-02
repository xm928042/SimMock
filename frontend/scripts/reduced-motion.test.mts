import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'

const theme = readFileSync(new URL('../src/styles/theme.css', import.meta.url), 'utf8')
const login = readFileSync(new URL('../src/views/LoginView.vue', import.meta.url), 'utf8')
assert.match(theme, /@media\s*\(prefers-reduced-motion:\s*reduce\)/)
const reducedBlock = theme.match(/@media\s*\(prefers-reduced-motion:\s*reduce\)\s*\{([\s\S]*?)\n\}/)
assert.ok(reducedBlock)
assert.match(reducedBlock[1], /transition:\s*none\s*!important/)
assert.match(login, /matchMedia\('\(prefers-reduced-motion: reduce\)'\)/)
assert.match(login, /netReducedMq\.addEventListener\('change', onNetReducedChange\)/)
assert.match(login, /netReducedMq\?\.removeEventListener\('change', onNetReducedChange\)/)
assert.match(login, /if \(netReducedMq\?\.matches\) stopNetBg\(\)/)
assert.match(login, /else startNetBg\(\)/)
console.log('reduced-motion: CSS and live login preference handling passed')
