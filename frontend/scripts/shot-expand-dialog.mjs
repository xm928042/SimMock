import { chromium } from 'playwright'

const FE = 'http://127.0.0.1:5173'
const BE = 'http://127.0.0.1:8000'
const TOK = process.env.MOCK_TOKEN
const PID = 92

// 2026-10-12 用户报的 bug：23 位整数点格式化会变成科学计数法
//   （JSON.parse→JSON.stringify 按 IEEE 754 重排）。修法是纯数字走 text 档。
const BIG_NUM = '1231123123123123123123'
await fetch(`${BE}/api/v1/projects/${PID}/bank-variables`, {
  method: 'POST',
  headers: { Authorization: `Bearer ${TOK}`, 'Content-Type': 'application/json' },
  body: JSON.stringify({ name: 'pv_bignum', value: BIG_NUM }),
})

// 造一条超长 JSON 值（未美化的一行紧凑形态），好看格式化效果
const val = JSON.stringify({
  token: 'x'.repeat(40),
  user: { id: 12345, name: 'alice', roles: ['admin', 'dev'] },
  note: '这是一段很长的备注'.repeat(3),
})
await fetch(`${BE}/api/v1/projects/${PID}/bank-variables`, {
  method: 'POST',
  headers: { Authorization: `Bearer ${TOK}`, 'Content-Type': 'application/json' },
  body: JSON.stringify({ name: 'pv_shot_demo', value: val }),
})

const b = await chromium.launch()
const p = await b.newPage({ viewport: { width: 1440, height: 900 } })
await p.goto(`${FE}/#/`, { waitUntil: 'domcontentloaded' })
await p.evaluate((t) => { localStorage.setItem('mockapi:token', t) }, TOK)
await p.reload({ waitUntil: 'networkidle' })
await p.waitForSelector('tbody tr', { timeout: 15000 })
await p.locator('tbody tr', { hasText: 'databank' }).first()
  .getByRole('button', { name: '工作台' }).click({ timeout: 10000 })
await p.waitForTimeout(1500)
await p.getByRole('button', { name: '更多' }).first().click()
await p.waitForTimeout(400)
await p.locator('.el-dropdown-menu').getByText('数据银行', { exact: true }).first().click()
await p.waitForSelector('.db-ops-table tbody tr', { timeout: 10000 })

// 变量 tab → 筛出那条
await p.locator('.el-tabs__item', { hasText: '变量' }).first().click()
await p.waitForTimeout(400)
await p.locator('.el-tabs__item', { hasText: '全局变量' }).first().click()
await p.waitForTimeout(800)
await p.locator('.db-filter-vars .db-filter-kw input').fill('')
await p.locator('.db-filter-vars .db-filter-acts button', { hasText: '查询' }).click()
await p.waitForTimeout(1200)

// 视觉核对：每一行的操作列都有几枚按钮（短值行也必须有放大）
const rows = await p.locator('.db-vars-table tbody tr').all()
console.log('\n--- 每行操作列按钮数 ---')
for (const [i, r] of rows.entries()) {
  if (i >= 6) break
  const name = (await r.locator('td').first().innerText()).trim()
  const n = await r.locator('.ai-op').count()
  console.log(`  ${name.padEnd(16)} ${n} 枚`)
}
await p.screenshot({ path: '/tmp/shot-vars-list.png' })
console.log('已截：变量列表 → /tmp/shot-vars-list.png')

// 截一个**短值**行的放大弹窗（用户：内容较短的也要加这个放大）
const shortRow = p.locator('.db-vars-table tbody tr').first()
const shortName = (await shortRow.locator('td').first().innerText()).trim()
await shortRow.locator('.ai-op').first().click()
await p.waitForSelector('[data-testid="cex-textarea"]', { timeout: 8000 })
await p.waitForTimeout(700)
console.log(`\n短值行「${shortName}」点第一枚按钮 →`)
console.log('  弹窗标题:', await p.locator('.el-dialog__title').first().innerText())
console.log('  textarea 内容:', JSON.stringify(await p.getByTestId('cex-textarea').inputValue()))
await p.screenshot({ path: '/tmp/shot-short-expand.png' })
console.log('已截：短值放大弹窗 → /tmp/shot-short-expand.png')

// 点格式化后再截一张
await p.getByTestId('cex-format-btn').click()
await p.waitForTimeout(800)
await p.screenshot({ path: '/tmp/databank-expand-formatted.png' })
console.log('已截：格式化后 → /tmp/databank-expand-formatted.png')
await p.locator('.el-dialog').getByRole('button', { name: '关闭', exact: true }).click()
await p.waitForTimeout(600)

// ---- 纯数字：点格式化后必须**逐字不变**（用户报的科学计数法 bug）----
await p.locator('.db-filter-vars .db-filter-kw input').fill('pv_bignum')
await p.locator('.db-filter-vars .db-filter-acts button', { hasText: '查询' }).click()
await p.waitForTimeout(1000)
await p.locator('.db-vars-table tbody tr').first().locator('.ai-op').first().click()
await p.waitForSelector('[data-testid="cex-textarea"]', { timeout: 8000 })
const before = await p.getByTestId('cex-textarea').inputValue()
console.log('\n--- 纯数字格式化 ---')
console.log('  格式化前:', JSON.stringify(before))
await p.getByTestId('cex-format-btn').click()
await p.waitForTimeout(800)
const after = await p.getByTestId('cex-textarea').inputValue()
console.log('  格式化后:', JSON.stringify(after))
console.log('  ' + (after === BIG_NUM ? '✓ 逐字不变（没变科学计数法）' : '✗ 被改坏了'))
await p.screenshot({ path: '/tmp/shot-bignum.png' })
console.log('已截：纯数字 → /tmp/shot-bignum.png')
await b.close()
