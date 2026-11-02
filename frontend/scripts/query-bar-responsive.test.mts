import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'

const css = await readFile(new URL('../src/styles/theme.css', import.meta.url), 'utf8')
const bar = css.match(/\.mp-bar\s*\{([^}]*)\}/)?.[1] ?? ''
assert.ok(bar.includes('flex-wrap: nowrap;'), '.mp-bar must remain a single row')
assert.ok(bar.includes('overflow-x: auto;'), '.mp-bar must scroll horizontally instead of clipping controls')
assert.ok(css.includes('.mp-bar-l > * { flex: none; }'), 'toolbar controls must not shrink into unreadable widths')
assert.ok(css.includes('@container mp-page (max-width: 859px)'), 'container query must define the narrow query-bar layout')
assert.ok(css.includes('.mp-query-body { flex-direction: column; align-items: stretch; }'), 'narrow query controls must stack')

for (const name of [
  'ProjectListView.vue',
  'AssetLibraryView.vue',
  'AuditLogsView.vue',
  'LogListView.vue',
  'ProjectVarsView.vue',
  'UserManagementView.vue',
]) {
  const view = await readFile(new URL(`../src/views/${name}`, import.meta.url), 'utf8')
  assert.ok(view.includes('class="mp-sec mp-query"'), `${name} uses the shared query section`)
  assert.ok(view.includes('class="mp-sec mp-bar"'), `${name} uses the shared toolbar section`)
}
console.log('query-bar-responsive: 17 assertions passed')
