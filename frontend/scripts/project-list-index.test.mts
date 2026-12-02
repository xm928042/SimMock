/**
 * 项目列表 # 序号列的源码形状守卫 + makeRowIndex 真函数行为断言。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/project-list-index.test.mts
 * 边界：scripts/ 下无 SFC 编译器，ProjectListView.vue 无法 import，模板断言
 *       只能读源码形状；它证明「源码里写对了」，不证明浏览器渲染。运行时
 *       由 build + 浏览器验收承担。
 */
import { readFileSync } from 'node:fs'
import { makeRowIndex } from '../src/utils/rowIndex.ts'

let fails = 0
let pass = 0

function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}
function eq(actual: unknown, expected: unknown, label: string) {
  const a = JSON.stringify(actual), e = JSON.stringify(expected)
  if (a !== e) {
    console.error(`✗ ${label}\n    实际 ${a}\n    期望 ${e}`)
    fails++
  } else { pass++; console.log(`✓ ${label}`) }
}

// 1) 跨页行号真函数行为
eq(makeRowIndex(() => 2, () => 20)(0), 21, 'page2 × 20 首行 = 21（跨页连续）')
eq(makeRowIndex(() => 2, () => 50)(0), 51, 'page2 × 50 首行 = 51（切 pageSize）')
eq(makeRowIndex(() => 1, () => 20)(0), 1, 'page1 首行 = 1')

const src = readFileSync(new URL('../src/views/ProjectListView.vue', import.meta.url), 'utf8')
const tpl = src.slice(0, src.indexOf('<script setup')).replace(/<!--[\s\S]*?-->/g, '')
const code = src.slice(src.indexOf('<script setup'))

// 把模板切成列数组（剥掉注释后按 <el-table-column 分段）
const columns = tpl.split('<el-table-column').slice(1).map((s) => s.slice(0, s.indexOf('>')))
const first = columns[0] || ''
const second = columns[1] || ''
const attrs = (s: string, name: string) =>
  s.match(new RegExp(`${name}="([^"]*)"`))?.[1]

// 2) 首列是 type=index，且绑定跨页 rowIndex
eq(attrs(first, 'type'), 'index', '表格首列 type="index"')
eq(attrs(first, 'label'), '#', '表头为 #（无需 i18n 键）')
yes(/:index="rowIndex"/.test(first), '首列绑定 :index="rowIndex"（跨页连续，不含每页从 1 重置）')

// 3) 宽度 / 不可拖拽 / 位置
eq(attrs(first, 'min-width'), '64', '首列 min-width=64（与其他列表页同口径）')
eq(attrs(first, ':resizable'), 'false', '首列 :resizable=false（不被拖动改宽）')
eq(attrs(second, 'prop'), 'code', '第二列是编码列（序号列紧邻其前）')

// 4) setup 接线
yes(/import\s*\{\s*makeRowIndex\s*\}\s*from\s*'@\/utils\/rowIndex'/.test(code),
    'script 引入 makeRowIndex')
yes(/const\s+rowIndex\s*=\s*makeRowIndex\(\s*\(\)\s*=>\s*page\.value\s*,\s*\(\)\s*=>\s*pageSize\.value\s*,?\s*\)/.test(code),
    'rowIndex 由 makeRowIndex(() => page.value, () => pageSize.value) 生成')

// 5) 不写死颜色（排除 label="#"）
const colors = tpl.match(/(?:#[0-9a-fA-F]{3,8}\b|rgb\(|rgba\(|hsl\()/g) || []
eq(colors, [], '模板未写死 hex/rgb/hsl 颜色（跟随主题变量）')

if (fails > 0) {
  console.error(`\n${fails} 条断言失败`)
  process.exitCode = 1
} else {
  console.log(`\n${pass} 条断言全部通过`)
}
