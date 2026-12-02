/**
 * 有效默认（effective default）纯函数守卫。
 *
 * 产品规则（2026-11-08）：没有显式默认时，id 最小的响应模板接替默认；
 * 显式默认始终优先。后端 `mock_router.effective_default` 与
 * `select_example` 是同一口径，前端列表标签/初始选中/删除回落都依赖它。
 *
 * 这里直接 import 真实现跑，不在测试里重写一份判据（两份手写实现必漂移）。
 */
import { clearOtherDefaults, effectiveDefaultId } from '../src/utils/effectiveDefault.ts'

let pass = 0
let fails = 0
function eq(actual: unknown, expected: unknown, label: string) {
  if (actual === expected) { pass++; console.log(`✓ ${label}`) }
  else { fails++; console.error(`✗ ${label}：期望 ${expected}，实得 ${actual}`) }
}

type Cand = { id: number; is_default: boolean }
const c = (id: number, is_default = false): Cand => ({ id, is_default })

eq(effectiveDefaultId([]), null, '空列表没有默认')

eq(effectiveDefaultId([c(5), c(3), c(9)]), 3,
  '无显式默认时取 id 最小者（与输入顺序无关：5,3,9 → 3）')
eq(effectiveDefaultId([c(9), c(3), c(5)]), 3,
  '无显式默认时取 id 最小者（与输入顺序无关：9,3,5 → 3）')
eq(effectiveDefaultId([c(42)]), 42, '只有一条模板时它就是默认')

eq(effectiveDefaultId([c(9, true), c(3)]), 9,
  '显式默认优先于更小的 id（9 default vs 3）')
eq(effectiveDefaultId([c(3), c(5, true), c(9)]), 5,
  '显式默认优先于更小的 id（5 default vs 3）')
eq(effectiveDefaultId([c(9, true), c(3, true)]), 9,
  '脏数据多显式默认时取找到的第一条（与后端 any(is_default) 不虚拟化一致）')

eq(effectiveDefaultId([c(1, false), c(2, false), c(3, false)]), 1,
  '无显式默认时忽略非最小值以外的候选')

// ---------------------------------------------------------------------------
// 2026-11-24：AI 新建模板后，后端恒把新模板设为默认并清掉其它默认；
// 本地列表只 push 会出现两个「默认」标签，需原地同步标记。
// ---------------------------------------------------------------------------
const list = [c(1, true), c(2, true), c(3, false)]
clearOtherDefaults(list, 2)
eq(list[0].is_default, false, 'keepId 之外的显式默认被清掉')
eq(list[1].is_default, true, 'keepId 自己的默认保留')
eq(list[2].is_default, false, '原本非默认的项保持 false')

const listKeepAbsent = [c(1, true), c(2, false)]
clearOtherDefaults(listKeepAbsent, 99)
eq(listKeepAbsent[0].is_default, false, 'keepId 不在列表 → 清掉全部显式默认')
eq(listKeepAbsent[1].is_default, false, 'keepId 不在列表 → 非默认项不变')

const shared = c(5, true)
const listRef = [shared, c(6, false)]
clearOtherDefaults(listRef, 6)
eq(listRef[0] === shared, true,
  '原地修改、保留对象引用（编辑器 modelValue watcher 不会因换引用丢草稿）')

const emptyList: Cand[] = []
clearOtherDefaults(emptyList, 1)
eq(emptyList.length, 0, '空列表不抛错')

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) { console.log('有断言失败'); process.exit(1) }
console.log('全部通过')
