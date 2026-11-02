import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'

const source = await readFile(new URL('../src/views/LoginView.vue', import.meta.url), 'utf8')
const required = [
  'height: 100vh;',
  'height: 100dvh;',
  'overflow-y: auto;',
  'overflow-x: hidden;',
  'align-items: flex-start;',
  '@media (max-width: 820px)',
  '@media (max-height: 620px), (max-width: 480px)',
  '@media (min-width: 481px) and (max-width: 820px) and (max-height: 960px)',
]
for (const marker of required) {
  assert.ok(source.includes(marker), `login reflow contract must include: ${marker}`)
}
assert.ok(source.includes('.login-card { grid-template-columns: 1fr; width: min(420px, 100%); }'), 'short screens must hide the brand pane and collapse the card to one column')
console.log(`login-reflow: ${required.length + 1} assertions passed`)
