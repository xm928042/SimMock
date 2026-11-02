import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import {
  SCROLL_HINT_CLASS,
  hasHorizontalOverflow,
} from '../src/composables/useScrollHint.ts'

let assertions = 0
function equal(actual: unknown, expected: unknown, message: string) {
  assert.equal(actual, expected, message)
  assertions += 1
}
equal(SCROLL_HINT_CLASS, 'mp-bar--scrollable', 'class matches theme.css')
equal(hasHorizontalOverflow({ scrollWidth: 100, clientWidth: 100 }), false, 'equal widths do not overflow')
equal(hasHorizontalOverflow({ scrollWidth: 99, clientWidth: 100 }), false, 'narrower content does not overflow')
equal(hasHorizontalOverflow({ scrollWidth: 101, clientWidth: 100 }), true, 'one pixel overflow is visible')
equal(hasHorizontalOverflow({ scrollWidth: 482, clientWidth: 261 }), true, 'observed narrow-toolbar overflow is visible')

const source = await readFile(new URL('../src/composables/useScrollHint.ts', import.meta.url), 'utf8')
for (const token of [
  'new ResizeObserver(sync)',
  'new MutationObserver(',
  "window.addEventListener('resize', sync",
  "window.removeEventListener('resize', sync)",
  'resizeObserver?.disconnect()',
  'mutationObserver?.disconnect()',
  'onBeforeUnmount(',
  "flush: 'post'",
]) {
  assert.ok(source.includes(token), `useScrollHint must contain ${token}`)
  assertions += 1
}

const pages = [
  'ProjectListView.vue',
  'AssetLibraryView.vue',
  'AuditLogsView.vue',
  'LogListView.vue',
  'ProjectVarsView.vue',
  'UserManagementView.vue',
]
for (const name of pages) {
  const vue = await readFile(new URL(`../src/views/${name}`, import.meta.url), 'utf8')
  assert.ok(vue.includes("from '@/composables/useScrollHint'"), `${name} imports useScrollHint`)
  assert.ok(vue.includes('ref="barRef"'), `${name} attaches the toolbar template ref`)
  assertions += 2
}

const logList = await readFile(new URL('../src/views/LogListView.vue', import.meta.url), 'utf8')
assert.ok(logList.includes('watch(selectedCount, () => nextTick(syncBarHint))'), 'selection changes resync after DOM update')
assertions += 1
const css = await readFile(new URL('../src/styles/theme.css', import.meta.url), 'utf8')
assert.ok(css.includes('.mp-bar.mp-bar--scrollable'), 'theme.css styles the synchronized class')
assert.ok(css.includes('mask-image: linear-gradient(to right'), 'scroll hint fades the right edge only')
assertions += 2
console.log(`scroll-hint: ${assertions} assertions passed`)
