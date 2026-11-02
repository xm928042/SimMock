import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'

const source = readFileSync(new URL('../src/composables/useScrollHint.ts', import.meta.url), 'utf8')
const css = readFileSync(new URL('../src/styles/theme.css', import.meta.url), 'utf8')
assert.match(source, /scrollWidth\s*-\s*el\.clientWidth/)
assert.match(source, /classList\.toggle\('mp-bar--scrollable'/)
assert.match(source, /dataset\.scrollLeft/)
assert.match(source, /dataset\.scrollRight/)
assert.match(source, /addEventListener\('scroll'/)
assert.match(source, /addEventListener\('resize'/)
assert.match(source, /new ResizeObserver/)
assert.match(source, /new MutationObserver/)
assert.match(source, /resizeObserver\?\.disconnect\(\)/)
assert.match(source, /mutationObserver\?\.disconnect\(\)/)
assert.match(source, /removeEventListener\('scroll'/)
assert.match(source, /removeEventListener\('resize'/)
assert.match(css, /\.mp-bar\.mp-bar--scrollable\[data-scroll-right="true"\]/)
assert.match(css, /mask-image:\s*linear-gradient/)
assert.match(css, /data-scroll-left="true"\]\[data-scroll-right="false"/)

const consumers = [
  '../src/views/AssetLibraryView.vue',
  '../src/views/AuditLogsView.vue',
  '../src/views/LogListView.vue',
  '../src/views/ProjectListView.vue',
  '../src/views/ProjectVarsView.vue',
  '../src/views/UserManagementView.vue',
]
for (const path of consumers) {
  const component = readFileSync(new URL(path, import.meta.url), 'utf8')
  assert.match(component, /useScrollHint\(barRef\)/, `${path} must wire the overflow hint`)
}
console.log('scroll-hint: overflow detection, observers, edge fades and 6 consumers passed')
