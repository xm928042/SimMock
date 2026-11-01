import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'

const css = readFileSync(new URL('../src/styles/theme.css', import.meta.url), 'utf8')
const pager = css.match(/\.mp-pager\s*\{([^}]+)\}/)
assert.ok(pager, 'shared pager rule must exist')
assert.match(pager[1], /display:\s*flex;/)
assert.match(pager[1], /flex-wrap:\s*wrap;/)
assert.match(pager[1], /gap:\s*8px;/)
const phone = css.match(/@container mp-page \(max-width:\s*559px\)\s*\{([\s\S]*?)\n\}/)
assert.ok(phone, 'extra-small container rules must exist')
assert.match(phone[1], /\.mp-pager[^}]*padding-left:\s*14px;/)
assert.match(phone[1], /\.mp-total\s*\{\s*display:\s*none;/)
console.log('pager-xs-overflow: wrapping and extra-small count suppression passed')
