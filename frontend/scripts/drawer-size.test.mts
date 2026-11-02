import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import {
  DRAWER_NARROW_BREAKPOINT,
  drawerSizeForViewport,
} from '../src/composables/useDrawerSize.ts'

let assertions = 0
function equal(actual: unknown, expected: unknown, message: string) {
  assert.equal(actual, expected, message)
  assertions += 1
}

equal(DRAWER_NARROW_BREAKPOINT, 900, 'shared narrow breakpoint is 900px')
equal(drawerSizeForViewport(320, '40%', '95%'), '95%', '320px uses narrow size')
equal(drawerSizeForViewport(390, '40%', '95%'), '95%', '390px uses narrow size')
equal(drawerSizeForViewport(899, '40%', '95%'), '95%', '899px remains narrow')
equal(drawerSizeForViewport(900, '40%', '95%'), '40%', '900px switches to desktop')
equal(drawerSizeForViewport(1200, '64%', '95%'), '64%', 'desktop size is caller-specific')
equal(drawerSizeForViewport(899, '55%', '95%', 820), '55%', 'custom breakpoint is honored')
equal(drawerSizeForViewport(819, '55%', '95%', 820), '95%', 'custom breakpoint lower edge')

const source = await readFile(new URL('../src/composables/useDrawerSize.ts', import.meta.url), 'utf8')
for (const token of [
  "window.addEventListener('resize', updateViewportWidth",
  "window.removeEventListener('resize', updateViewportWidth)",
  'return computed(',
  'viewportWidth.value',
]) {
  assert.ok(source.includes(token), `useDrawerSize must contain ${token}`)
  assertions += 1
}

const callers = [
  'DataBankDrawer.vue',
  'FunctionLibrary.vue',
  'LogDetailDrawer.vue',
  'ManualDrawer.vue',
  'TryRunner.vue',
]
for (const name of callers) {
  const vue = await readFile(new URL(`../src/components/workbench/${name}`, import.meta.url), 'utf8')
  assert.ok(vue.includes("from '@/composables/useDrawerSize'"), `${name} imports useDrawerSize`)
  assert.ok(vue.includes(':size="drawerSize"'), `${name} passes drawerSize to el-drawer`)
  assertions += 2
}

const editor = await readFile(new URL('../src/components/workbench/ExampleEditor.vue', import.meta.url), 'utf8')
assert.ok(editor.includes("from '@/composables/useDrawerSize'"), 'ExampleEditor imports useDrawerSize')
assert.ok(editor.includes("const commentsDrawerSize = useDrawerSize('420px', '92%')"), 'comments drawer uses responsive desktop/mobile sizing')
assert.ok(editor.includes(':size="commentsDrawerSize"'), 'comments drawer binds the responsive size')
assertions += 3
console.log(`drawer-size: ${assertions} assertions passed`)
