/**
 * BodyKvRows 栅格守卫（2026-11-18）：form-data 行有 5 格，不能沿用 4 列栅格。
 *
 * 背景（实测）：`.bkr-row > :nth-child(4)` 是为「params/urlencoded 的删除按钮」
 * 写的 26px。0047 给 form-data 加了 Type 列后，行内格子变成
 * checkbox / Key / Type / Value / 删除，Value 正好落在第 4 格被压成 26px，
 * 截图里 Value 列只剩一个几像素的小方块。BankOpDialog 与 TryRequestCard
 * 共用本组件，两处同时受影响。
 *
 * 本守卫钉三件事（防再次按 4 列数格子）：
 *   1. 模板顺序：Type 列在 Key 之后、Value 之前（form-data 独有）；
 *   2. 根元素按 mode 挂 `bkr--form_data`，5 列覆盖规则只在 form-data 生效；
 *   3. 覆盖规则：第 3 格固定、第 4 格弹性（不是 26px）、第 5 格才是删除位。
 *
 * 跑法：cd frontend && node --experimental-strip-types scripts/body-kv-rows-grid.test.mts
 */
import { readFileSync } from 'node:fs'

const SRC = readFileSync(
  new URL('../src/components/workbench/BodyKvRows.vue', import.meta.url), 'utf8',
)

let pass = 0, fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

const tpl = SRC.slice(SRC.indexOf('<template>'), SRC.indexOf('</template>'))
const css = SRC.slice(SRC.indexOf('<style scoped>')).replace(/\/\*[\s\S]*?\*\//g, '')

function ruleOf(selector: string): string {
  const at = css.indexOf(selector)
  if (at < 0) return ''
  const open = css.indexOf('{', at)
  const close = css.indexOf('}', open)
  return css.slice(open + 1, close)
}

/* 1. 模板顺序：Key input → Type select → Value 分支。
   ⚠️ 不能只断言「有 select」：把它挪到 Value 之后时，栅格会重新错位。 */
const keyAt = tpl.indexOf('class="bkr-in" type="text" :value="r.key"')
const typeAt = tpl.indexOf('class="bkr-in bkr-type"')
const valueAt = tpl.indexOf('class="bkr-var-value"')
yes(keyAt > 0, '模板里有 Key 输入框')
yes(typeAt > keyAt, 'Type 列在 Key 之后')
yes(valueAt > typeAt, 'Value 分支在 Type 之后')

/* 2. form-data 才启用 5 列覆盖。 */
yes(/:class="\{ 'bkr--form_data': mode === 'form_data' \}"/.test(tpl),
  '根元素按 mode 挂 bkr--form_data')
yes(/class="bkr bkr--form_data"/.test(tpl) === false,
  'bkr--form_data 是条件类，不常驻（否则 params/urlencoded 也会错位）')

/* 3. 5 列覆盖规则。第 4 格必须是弹性宽度；26px 是删除按钮的尺寸。 */
const typeCol = ruleOf('.bkr--form_data .bkr-row > :nth-child(3)')
yes(/flex:\s*0\s+0\s+\d/.test(typeCol), '第 3 格（Type）固定宽度')

const valueCol = ruleOf('.bkr--form_data .bkr-row > :nth-child(4)')
/* ⚠️ 先钉存在性：ruleOf 查不到时返回 ''，下一条否定式断言会永真（假绿）。 */
yes(valueCol.trim().length > 0, '存在第 4 格（Value）覆盖规则')
yes(/flex:\s*[1-9]/.test(valueCol), '第 4 格（Value）是可伸长/收缩的弹性列')
yes(!/flex:\s*0\s+0\s+26px/.test(valueCol),
  '第 4 格不再套用删除按钮的 26px（本次缺陷的行为）')

const delCol = ruleOf('.bkr--form_data .bkr-row > :nth-child(5)')
yes(/flex:\s*0\s+0\s+26px/.test(delCol), '第 5 格（删除按钮）固定 26px')

/* 四点五：params/urlencoded 的四列口径不能被覆盖规则带歪。
   这两条旧规则是 4 格模式（checkbox/Key/Value/删除）的正确行为。 */
const fourValueCol = ruleOf('.bkr-row > :nth-child(3)')
yes(/flex:\s*1/.test(fourValueCol), '4 格模式第 3 格（Value）仍是弹性列')
const fourDelCol = ruleOf('.bkr-row > :nth-child(4)')
yes(/flex:\s*0\s+0\s+26px/.test(fourDelCol), '4 格模式第 4 格（删除）仍是 26px')

if (fails > 0) {
  console.error(`\n${fails} 条断言失败`)
  process.exitCode = 1
} else {
  console.log(`\n${pass} 条断言全部通过`)
}
