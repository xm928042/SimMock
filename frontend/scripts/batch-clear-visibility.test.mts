/**
 * 列表页「清空（已选）」按钮可见性守卫（2026-11-18 用户要求）。
 *
 * 四个带批量选择的列表页，主操作栏的「清空」按钮以前常驻且 disabled；
 * 用户认为未选中时它没有作用、还挤占「删除选中 / 新建」的位置，
 * 改成 `v-if="selectedXxx > 0"`：未选中不渲染，选中后才出现。
 * 「已选弹窗」页脚保留清空按钮（那里作用于弹窗内选中列表，仍有用）。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/batch-clear-visibility.test.mts
 */
import { readFileSync } from 'node:fs'

const ROOT = new URL('../src/views/', import.meta.url)
const CASES = [
  ['ProjectVarsView.vue', 'selectedIds.length'],
  ['AssetLibraryView.vue', 'selectedIds.length'],
  ['LogListView.vue', 'selectedCount'],
  ['UserManagementView.vue', 'selectedCount'],
] as const

let pass = 0, fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

for (const [file, countExpr] of CASES) {
  const src = readFileSync(new URL(file, ROOT), 'utf8')
  const firstFooterAt = src.indexOf('<template #footer>')
  const main = firstFooterAt >= 0 ? src.slice(0, firstFooterAt) : src
  // 主操作栏的清空按钮：@click="clearSelection" 所在 el-button，取最近一个开标签
  const trigger = main.indexOf('@click="clearSelection"')
  const openAt = main.lastIndexOf('<el-button', trigger)
  const tag = main.slice(openAt, trigger)
  yes(openAt >= 0 && new RegExp(`v-if="${countExpr} > 0"`).test(tag),
      `${file}：主操作栏清空按钮仅在有选中时渲染`)
  yes(!/:disabled=/.test(tag),
      `${file}：清空按钮不再用 disabled 占位`)

  const footers = [...src.matchAll(/<template #footer>([\s\S]*?)<\/template>/g)].map((m) => m[1])
  yes(footers.some((f) => /@click="clearSelection"/.test(f)),
      `${file}：已选弹窗页脚保留清空按钮`)
}

if (fails > 0) { console.error(`\n${fails} 条断言失败`); process.exitCode = 1 }
else console.log(`\n${pass} 条断言全部通过`)
