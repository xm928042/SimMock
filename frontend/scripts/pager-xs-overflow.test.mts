import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'

const css = await readFile(new URL('../src/styles/theme.css', import.meta.url), 'utf8')
const pager = css.match(/\.mp-pager\s*\{([^}]*)\}/)?.[1] ?? ''
assert.ok(pager.includes('flex-wrap: wrap;'), 'pager controls may wrap instead of forcing page overflow')
assert.ok(css.includes('@container mp-page (max-width: 559px)'), 'extra-small container query must exist')
assert.ok(css.includes('.mp-head, .mp-query, .mp-bar, .mp-pager { padding-left: 14px; padding-right: 14px; }'), 'pager side padding must shrink on extra-small layouts')
assert.ok(css.includes('.mp-total { display: none; }'), 'redundant total count must be hidden on extra-small layouts')

for (const name of [
  'ProjectListView.vue',
  'AssetLibraryView.vue',
  'AuditLogsView.vue',
  'LogListView.vue',
  'ProjectVarsView.vue',
  'UserManagementView.vue',
]) {
  const view = await readFile(new URL(`../src/views/${name}`, import.meta.url), 'utf8')
  assert.ok(view.includes('class="mp-sec mp-pager"'), `${name} uses the shared pager section`)
}
console.log('pager-xs-overflow: 10 assertions passed')
