import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'

const css = readFileSync(new URL('../src/styles/theme.css', import.meta.url), 'utf8')
const pager = css.match(/\.mp-pager\s*\{([^}]+)\}/)
assert.ok(pager, 'shared pager rule must exist')
assert.match(pager[1], /display:\s*flex;/)
assert.match(pager[1], /flex-wrap:\s*wrap;/)
assert.match(pager[1], /gap:\s*8px;/)
/* There are multiple 559px containers: one controls grids and another page
   controls. Strip comments before balancing so examples in comments do not count. */
const code = css.replace(/\/\*[\s\S]*?\*\//g, (comment) => ' '.repeat(comment.length))
const containers = [...code.matchAll(/@container mp-page \(max-width:\s*559px\)\s*\{/g)]
assert.ok(containers.length >= 1, 'extra-small container rules must exist')
const phoneBlocks: string[] = []
for (const container of containers) {
  const openBrace = code.indexOf('{', container.index)
  let depth = 0
  let closeBrace = -1
  for (let index = openBrace; index < code.length; index += 1) {
    if (code[index] === '{') depth += 1
    if (code[index] === '}') depth -= 1
    if (depth === 0) {
      closeBrace = index
      break
    }
  }
  assert.ok(closeBrace > openBrace, 'extra-small container block must be balanced')
  phoneBlocks.push(code.slice(openBrace + 1, closeBrace))
}
const phone = phoneBlocks.find((block) => block.includes('.mp-pager') && block.includes('.mp-total'))
assert.ok(phone, 'extra-small page container must contain pager and total rules')
const pagerPadding = phone.match(/\.mp-head,\s*\.mp-query,\s*\.mp-bar,\s*\.mp-pager\s*\{([^}]+)\}/)
assert.ok(pagerPadding, 'pager must share the 14px small-screen page inset')
assert.match(pagerPadding[1], /padding-left:\s*14px;/)
assert.match(pagerPadding[1], /padding-right:\s*14px;/)
assert.match(phone, /\.mp-total\s*\{\s*display:\s*none;/)
console.log('pager-xs-overflow: wrapping and extra-small count suppression passed')
