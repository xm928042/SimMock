import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'

const css = await readFile(new URL('../src/styles/theme.css', import.meta.url), 'utf8')
const root = css.match(/:root\s*\{([\s\S]*?)\n\}/)?.[1] ?? ''
assert.ok(root.length > 0, 'theme.css must retain the root token block')

let assertions = 0

const requiredTokens = [
  '--mp-color-primary',
  '--mp-color-primary-hover',
  '--mp-color-primary-active',
  '--mp-color-text-primary',
  '--mp-color-text-regular',
  '--mp-color-text-secondary',
  '--mp-color-border',
  '--mp-color-bg-page',
  '--mp-color-bg-card',
  '--mp-radius-sm',
  '--mp-radius-md',
  '--mp-radius-lg',
  '--mp-shadow-sm',
  '--mp-shadow-md',
  '--mp-shadow-lg',
]
for (const token of requiredTokens) {
  assert.ok(root.split('\n').some((line) => line.trimStart().startsWith(`${token}:`)), `root token ${token} must remain declared`)
  assertions += 1
}

for (const alias of [
  '--el-color-primary: var(--mp-color-primary)',
  '--el-text-color-primary: var(--mp-color-text-primary)',
  '--el-border-color: var(--mp-color-border)',
  '--el-border-radius-base: var(--mp-radius-sm)',
]) {
  assert.ok(root.includes(alias), `Element Plus alias must stay tied to design tokens: ${alias}`)
}
console.log(`token-drift: ${requiredTokens.length + 4} assertions passed`)
