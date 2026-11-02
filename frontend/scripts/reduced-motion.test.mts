import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'

const css = await readFile(new URL('../src/styles/theme.css', import.meta.url), 'utf8')
assert.ok(css.includes('@media (prefers-reduced-motion: reduce)'), 'global styles must honor reduced-motion preference')
assert.ok(css.includes('transition: none !important;'), 'reduced-motion block must disable dialog transitions')

const login = await readFile(new URL('../src/views/LoginView.vue', import.meta.url), 'utf8')
assert.ok(login.includes("window.matchMedia('(prefers-reduced-motion: reduce)')"), 'login animation must read reduced-motion preference')
assert.ok(login.includes('if (!cv || window.matchMedia'), 'canvas animation must return early for reduced motion')
console.log('reduced-motion: 4 assertions passed')
