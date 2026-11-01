import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'

const source = readFileSync(new URL('../src/composables/useDrawerSize.ts', import.meta.url), 'utf8')
assert.match(source, /computed\(/)
assert.match(source, /ref\(0\)/)
assert.match(source, /window\.innerWidth/)
assert.match(source, /addEventListener\('resize'/)
assert.match(source, /removeEventListener\('resize'/)
assert.match(source, /onMounted\(/)
assert.match(source, /onUnmounted\(/)
assert.match(source, /viewportWidth\.value < breakpoint/)

const consumers = [
  ['../src/components/workbench/DataBankDrawer.vue', "'64%', '95%'"],
  ['../src/components/workbench/ExampleEditor.vue', "'420px', '92%'"],
  ['../src/components/workbench/FunctionLibrary.vue', "'40%', '95%'"],
  ['../src/components/workbench/LogDetailDrawer.vue', "'55%', '95%'"],
  ['../src/components/workbench/ManualDrawer.vue', "'62%', '95%'"],
  ['../src/components/workbench/TryRunner.vue', "'40%', '95%'"],
]
for (const [path, sizes] of consumers) {
  const component = readFileSync(new URL(path, import.meta.url), 'utf8')
  assert.match(component, /useDrawerSize/)
  assert.ok(component.includes(sizes), `${path} must keep its documented desktop/mobile sizes`)
}
console.log('drawer-size: responsive lifecycle and 6 consumers passed')
