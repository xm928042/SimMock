/**
 * 试一试请求卡改版：视觉 + UI + **发送链路**断言（真实 TryRunner 组件）。
 *
 * 为什么带一个本地 echo server：2026-10-12 对抗审计用它三分钟复现了「只把方法
 * 从 GET 改成 POST，测试发送发出去的还是 GET」（方法 <select> 漏 @change）。
 * 纯函数测试和源码断言都看不见这类接线错误，只有真点一次发送、看服务端收到什么
 * 才能抓住。所以这里起了个 127.0.0.1 上的临时 server，把 harness 的 Mock 端点
 * 指过去，逐条断言 method / path / query。
 *
 * 环境：vite dev（127.0.0.1:15173）+ harness.html（不需要 MySQL/后端）。
 *   npx vite --config vite.uitest.config.ts &
 *   node e2e/try-request-card.spec.cjs
 */
const { chromium } = require('playwright')
const http = require('node:http')

const SHOTS = '/tmp/try-ui-shots'
const FRONT = 'http://127.0.0.1:15173/harness.html'

/* 本地 echo server：记录每个请求的 method/url，统一放行 CORS（页面在 15173，
   这里是另一个端口，跨源；带 JSON body 的 POST 会走预检，所以要答 OPTIONS）。 */
const received = []
const echoServer = http.createServer((req, res) => {
  received.push({ method: req.method, url: req.url })
  const h = {
    'Access-Control-Allow-Origin': '*',
    'Access-Control-Allow-Methods': 'GET,POST,PUT,PATCH,DELETE,HEAD,OPTIONS',
    'Access-Control-Allow-Headers': '*',
    'Content-Type': 'application/json',
  }
  if (req.method === 'OPTIONS') { res.writeHead(204, h); res.end(); return }
  res.writeHead(200, h)
  res.end('{"echo":true}')
})
let pass = 0, fail = 0
const ok = (n, c, extra = '') => { c ? (pass++, console.log('PASS  ' + n)) : (fail++, console.log('FAIL  ' + n + '  ' + extra)) }

;(async () => {
  await new Promise((r) => echoServer.listen(0, '127.0.0.1', r))
  const mockUrl = `http://127.0.0.1:${echoServer.address().port}/mock/6`

  const browser = await chromium.launch()
  const page = await browser.newPage({ viewport: { width: 1440, height: 940 } })
  const errors = []
  page.on('pageerror', e => errors.push(String(e)))
  page.on('console', m => { if (m.type() === 'error') errors.push(m.text()) })
  await page.goto(`${FRONT}?mock=${encodeURIComponent(mockUrl)}`, { waitUntil: 'networkidle' })
  // vite 的错误浮层是 dev-only 产物， Transform 一失败它会留在 DOM 上并挡住点击
  await page.evaluate(() => document.querySelector('vite-error-overlay')?.remove())
  await page.waitForSelector('.trc-card', { timeout: 8000 })

  /** 点一次「测试发送」并关掉外呼风险确认框，返回服务端收到的最后一条 */
  async function sendOnce() {
    const before = received.length
    await page.click('.code-card__top .trc-run')
    // harness 传了 risks，onSend 会先弹确认框（安全设计）
    const confirm = page.locator('.el-message-box .el-button--primary')
    if (await confirm.count()) await confirm.last().click()
    await page.waitForTimeout(600)
    return received[received.length - 1] || null
  }

  /* ---- 1. 深色卡与第一行 ---- */
  const cardBg = await page.$eval('.trc-card', el => getComputedStyle(el).backgroundColor)
  ok('深色卡底色 #1e1e1e', cardBg === 'rgb(30, 30, 30)', cardBg)
  const sel = await page.$('.trc-card select.trc-method')
  ok('方法原生 select 在卡内', !!sel)
  ok('路径输入框有值', (await page.$eval('.trc-path-input', el => el.value)).includes('zmmznk'))
  const runInCard = await page.$('.code-card__top .trc-run')
  ok('测试发送在卡内第一行', !!runInCard)

  /* ---- 2. path_params 只读回显（贪婪口径同后端） ---- */
  const echo = await page.$eval('.trc-echo', el => el.textContent.trim())
  ok('回显 fm=zmmznk_fm_wms_tbpd · wms=re（与后端贪婪一致）',
     echo.includes('fm=zmmznk_fm_wms_tbpd') && echo.includes('wms=re'), echo)
  ok('回显标注只读', echo.includes('只读'))
  // 改路径 → 回显跟着变
  await page.fill('.trc-path-input', '/ERP_WMS/ps/a_b')
  await page.$eval('.trc-path-input', el => el.dispatchEvent(new Event('change', { bubbles: true })))
  const echo2 = await page.$eval('.trc-echo', el => el.textContent.trim())
  ok('改路径后回显变 fm=a · wms=b', echo2.includes('fm=a') && echo2.includes('wms=b'), echo2)
  // 对不上模板 → miss 态
  await page.fill('.trc-path-input', '/ERP_WMS/ps/other')
  await page.$eval('.trc-path-input', el => el.dispatchEvent(new Event('change', { bubbles: true })))
  ok('对不上模板时提示提不出', (await page.$eval('.trc-echo', el => el.textContent)).includes('提不出路径参数'))
  const warnColor = await page.$eval('.trc-echo', el => getComputedStyle(el).color)
  ok('miss 态用警示色', warnColor === 'rgb(217, 164, 74)', warnColor)
  await page.fill('.trc-path-input', '/ERP_WMS/ps/zmmznk_fm_wms_tbpd_re')
  await page.$eval('.trc-path-input', el => el.dispatchEvent(new Event('change', { bubbles: true })))

  /* ---- 3. 页签与徽标 ---- */
  const tabs = await page.$$eval('.trc-tab', els => els.map(e => e.textContent.trim()))
  ok('三个页签 Params/Headers/Body', JSON.stringify(tabs) === '["Params 1","Headers","Body"]', JSON.stringify(tabs))
  const paramsBadge = await page.$eval('.trc-tab.is-on .trc-tab-n', el => el.textContent)
  ok('Params 徽标 = 1（wsdl）', paramsBadge === '1', paramsBadge)
  await page.screenshot({ path: SHOTS + '/1-params.png' })

  /* ---- 4. Headers 页签：JSON 文本 + 徽标 + 错误态 ---- */
  await page.click('#trc-tab-headers')
  await page.waitForSelector('#trc-pane-headers textarea')
  const taBg = await page.$eval('#trc-pane-headers textarea', el => getComputedStyle(el).backgroundColor)
  ok('代码框底色 #262626', taBg === 'rgb(38, 38, 38)', taBg)
  await page.fill('#trc-pane-headers textarea', '{"Content-Type":"application/json"}')
  await page.waitForTimeout(120)
  const hBadge = await page.$$eval('.trc-tab-n', els => els.map(e => e.textContent))
  ok('Headers 徽标 = 1', hBadge.includes('1'), JSON.stringify(hBadge))
  await page.screenshot({ path: SHOTS + '/2-headers.png' })
  // 半截 JSON → 报错且不吞掉
  await page.fill('#trc-pane-headers textarea', '{"a":')
  await page.waitForTimeout(120)
  ok('半截 JSON 有中文错误提示', (await page.$eval('.trc-err', el => el.textContent)).includes('不是合法 JSON'))
  await page.fill('#trc-pane-headers textarea', '{"Content-Type":"application/json"}')
  await page.waitForTimeout(120)

  /* ---- 5. Body 页签 + 蓝点 ---- */
  await page.click('#trc-tab-body')
  await page.waitForSelector('#trc-pane-body textarea')
  ok('Body 空时没有蓝点', !(await page.$('.trc-body-dot')))
  await page.fill('#trc-pane-body textarea', '{"name":"a"}')
  await page.waitForTimeout(120)
  ok('Body 非空出蓝点', !!(await page.$('.trc-body-dot')))
  await page.screenshot({ path: SHOTS + '/3-body.png' })
  // 格式化按钮：合法 JSON 可点，非法禁用
  await page.click('.code-card__actions button[aria-label="格式化 JSON"]')
  await page.waitForTimeout(120)
  const pretty = await page.$eval('#trc-pane-body textarea', el => el.value)
  ok('格式化把 body 变成两行缩进', pretty.includes('\n  "name"'), JSON.stringify(pretty))
  await page.fill('#trc-pane-body textarea', 'not json')
  await page.waitForTimeout(120)
  const disabled = await page.$eval('.code-card__actions button[aria-label="格式化 JSON"]', el => el.disabled)
  ok('非 JSON 时格式化按钮禁用', disabled === true)

  /* ---- 6. Params 页签：行 → ctx.query 字典 ---- */
  await page.click('#trc-tab-params')
  await page.waitForSelector('#trc-pane-params .bkr-row')
  const rowCount = (await page.$$('#trc-pane-params .bkr-row:not(.bkr-head)')).length
  ok('Params 里有一行（wsdl）', rowCount === 1, String(rowCount))
  await page.click('#trc-pane-params .bkr-add')
  await page.waitForTimeout(120)
  const rows2 = await page.$$('#trc-pane-params .bkr-row:not(.bkr-head)')
  await rows2[1].$eval('input[type=text]', el => { el.value = 'tab'; el.dispatchEvent(new Event('input', { bubbles: true })) })
  await page.waitForTimeout(150)
  const badge2 = await page.$eval('.trc-tab.is-on .trc-tab-n', el => el.textContent)
  ok('新增一行后徽标变 2', badge2 === '2', badge2)
  await page.screenshot({ path: SHOTS + '/4-params-2rows.png' })

  /* ---- 7. 底部按钮条：测试发送已移走，只剩四个 ---- */
  const barText = await page.$eval('.action-bar', el => el.textContent.replace(/\s+/g, ''))
  ok('底部按钮条含粘贴导入/仅匹配/补缺重填/覆盖重填',
     barText.includes('粘贴导入') && barText.includes('仅匹配') && barText.includes('补缺重填') && barText.includes('覆盖重填'), barText)
  ok('底部按钮条不再有测试发送', !barText.includes('测试发送'), barText)

  /* ---- 8. 放大编辑弹窗 ---- */
  await page.click('#trc-tab-body')
  await page.click('.code-card__actions button[aria-label="放大编辑"]')
  await page.waitForSelector('.el-dialog textarea', { timeout: 4000 })
  ok('放大编辑弹窗打开', !!(await page.$('.el-dialog')))
  const big = await page.$eval('.el-dialog textarea', el => el.value)
  ok('弹窗里是当前 body 文本', big === 'not json', JSON.stringify(big))
  await page.screenshot({ path: SHOTS + '/5-expand.png' })
  await page.click('.el-dialog .el-button:has-text("保存")')
  await page.waitForTimeout(150)

  /* ---- 9. 窄屏：抽屉 95% ---- */
  await page.setViewportSize({ width: 820, height: 900 })
  await page.waitForTimeout(300)
  const w = await page.$eval('.el-drawer', el => el.getBoundingClientRect().width)
  ok('窄屏抽屉约 95% 宽', Math.abs(w - 820 * 0.95) < 30, String(w))
  await page.screenshot({ path: SHOTS + '/6-narrow.png' })

  /* ---- 11. 发送链路：服务端实际收到什么（抓接线错误的唯一手段） ---- */
  await page.setViewportSize({ width: 1440, height: 940 })
  await page.waitForTimeout(200)

  // 11.1 未改动直接发：GET + 路径
  let got = await sendOnce()
  ok('未改动时发送 GET', !!got && got.method === 'GET', JSON.stringify(got))
  ok('路径正确', !!got && got.url.startsWith('/mock/6/ERP_WMS/ps/zmmznk_fm_wms_tbpd_re'),
     got && got.url)

  // 11.2 ★只改方法（不碰任何其它字段）—— 2026-10-12 的 BLOCKER 就死在这一条上
  await page.selectOption('.trc-card select.trc-method', 'POST')
  await page.waitForTimeout(150)
  got = await sendOnce()
  ok('★只把方法改成 POST，服务端收到的就是 POST', !!got && got.method === 'POST', JSON.stringify(got))

  await page.selectOption('.trc-card select.trc-method', 'DELETE')
  await page.waitForTimeout(150)
  got = await sendOnce()
  ok('只把方法改成 DELETE，服务端收到的就是 DELETE', !!got && got.method === 'DELETE', JSON.stringify(got))
  await page.selectOption('.trc-card select.trc-method', 'GET')

  // 11.3 查询参数只发一份（Params 表加一行 → URL 里出现一次）
  await page.click('#trc-tab-params')
  await page.click('#trc-pane-params .bkr-add')
  const rows = await page.$$('#trc-pane-params .bkr-row:not(.bkr-head)')
  await rows[1].$eval('input[type=text]', el => { el.value = 'tab'; el.dispatchEvent(new Event('input', { bubbles: true })) })
  await page.waitForTimeout(200)
  got = await sendOnce()
  const tabHits = got ? (got.url.match(/tab=/g) || []).length : 0
  ok('新增的 query 参数在 URL 里只出现一次', tabHits === 1, got && got.url)
  ok('原有参数 wsdl 也在', !!got && got.url.includes('wsdl='), got && got.url)

  // 11.4 路径里手打 ?a=1&b=2 → 失焦后摘进 Params 表，且不重复发送
  await page.fill('.trc-path-input', '/ERP_WMS/ps/x?a=1&b=2')
  await page.$eval('.trc-path-input', el => el.dispatchEvent(new Event('change', { bubbles: true })))
  await page.waitForTimeout(200)
  const pathAfter = await page.$eval('.trc-path-input', el => el.value)
  ok('失焦后查询串从路径里摘掉', pathAfter === '/ERP_WMS/ps/x', pathAfter)
  const badgeAfter = await page.$eval('.trc-tab.is-on .trc-tab-n', el => el.textContent)
  // 徽标 = wsdl + tab（11.3 加的）+ a + b = 4：原来这里期望 2，是因为旧实现用
  // mergeQueryRows 会把不在新查询串里的启用行**删掉**（那就是 M2 数据丢失）。
  ok('★摘出的行进表且原有行不被删（wsdl+tab+a+b=4）', badgeAfter === '4', badgeAfter)
  got = await sendOnce()
  // 数子串个数，不用 (?<=^|&)：查询串第一个参数前面是 ? 不是 &
  const aHits = got ? got.url.split('a=1').length - 1 : 0
  ok('手打的 a=1 只发一次（不因路径残留重复）', aHits === 1, got && got.url)
  ok('整条 URL 只有一个 ?（路径段没把查询串再带一遍）',
     !!got && got.url.split('?').length === 2, got && got.url)

  // 11.5 Headers 非法时发送按钮禁用（不发旧值出去）
  await page.click('#trc-tab-headers')
  await page.fill('#trc-pane-headers textarea', '{"a":')
  await page.waitForTimeout(200)
  ok('Headers 非法时测试发送禁用', await page.$eval('.code-card__top .trc-run',
    el => el.disabled || el.classList.contains('is-disabled')))
  await page.fill('#trc-pane-headers textarea', '{"Content-Type":"application/json"}')
  await page.waitForTimeout(200)
  ok('修好后测试发送恢复可用', !(await page.$eval('.code-card__top .trc-run',
    el => el.disabled || el.classList.contains('is-disabled'))))

  /* ---- 12. 复审计抓到的两个 MAJOR ----
     M1 路径含 # 时回显/预判说 b#frag，而浏览器发送丢掉 fragment、后端按 b 提；
     M2 路径打 ? 会把其它已配参数整行删掉（mergeQueryRows 的"URL 即真相"语义） */
  await page.click('#trc-tab-params')
  await page.click('#trc-pane-params .bkr-add')
  let rws = await page.$$('#trc-pane-params .bkr-row:not(.bkr-head)')
  await rws[1].$eval('input[type=text]', el => { el.value = 'keepme'; el.dispatchEvent(new Event('input', { bubbles: true })) })
  await page.waitForTimeout(200)

  // M1：fragment 不参与推导，也不出现在发出的 URL 里
  await page.fill('.trc-path-input', '/ERP_WMS/ps/a_b#frag')
  await page.$eval('.trc-path-input', el => el.dispatchEvent(new Event('change', { bubbles: true })))
  await page.waitForTimeout(200)
  const echoHash = await page.$eval('.trc-echo', el => el.textContent)
  ok('M1 fragment 不算进 path param', echoHash.includes('fm=a') && echoHash.includes('wms=b')
     && !echoHash.includes('#frag'), echoHash.trim())
  got = await sendOnce()
  ok('M1 发出的 URL 不带 fragment', !!got && !got.url.includes('#'), got && got.url)

  // M2：路径里打 ? 只 upsert，不删别人已配的行
  await page.fill('.trc-path-input', '/ERP_WMS/ps/a_b?x=1')
  await page.$eval('.trc-path-input', el => el.dispatchEvent(new Event('change', { bubbles: true })))
  await page.waitForTimeout(200)
  rws = await page.$$('#trc-pane-params .bkr-row:not(.bkr-head)')
  const keys = []
  for (const r of rws) keys.push(await r.$eval('input[type=text]', el => el.value))
  ok('M2 手打 ?x=1 不删已配的 keepme 行', keys.includes('keepme'), JSON.stringify(keys))
  ok('M2 x=1 也进了表', keys.includes('x'), JSON.stringify(keys))
  got = await sendOnce()
  ok('M2 keepme 照样发出去', !!got && got.url.includes('keepme=bar') || !!got && got.url.includes('keepme='), got && got.url)

  // m3：同键行停用其一后警告必须消失（只数会发出去的行）
  await page.click('#trc-pane-params .bkr-add')
  rws = await page.$$('#trc-pane-params .bkr-row:not(.bkr-head)')
  await rws[rws.length - 1].$eval('input[type=text]', el => { el.value = 'wsdl'; el.dispatchEvent(new Event('input', { bubbles: true })) })
  await page.waitForTimeout(200)
  ok('两行同键 wsdl 时报重复', !!(await page.$('.trc-dup')))
  await rws[rws.length - 1].$eval('input[type=checkbox]', el => { el.checked = false; el.dispatchEvent(new Event('change', { bubbles: true })) })
  await page.waitForTimeout(200)
  ok('★停用其中一行后重复警告消失', !(await page.$('.trc-dup')))

  // m5：空路径的文案不能和"匹配方式不提参数"混
  await page.fill('.trc-path-input', '')
  await page.$eval('.trc-path-input', el => el.dispatchEvent(new Event('change', { bubbles: true })))
  await page.waitForTimeout(200)
  const echoEmpty = await page.$eval('.trc-echo', el => el.textContent)
  ok('空路径提示"路径为空"', echoEmpty.includes('路径为空'), echoEmpty.trim())

  /* ---- 13. 键盘导航 ---- */
  await page.click('#trc-tab-params')
  await page.keyboard.press('ArrowRight')
  await page.waitForTimeout(100)
  ok('方向键右键切到 Headers', !!(await page.$('#trc-tab-headers.is-on')))
  await page.keyboard.press('End')
  await page.waitForTimeout(100)
  ok('End 切到 Body', !!(await page.$('#trc-tab-body.is-on')))
  await page.keyboard.press('Home')
  await page.waitForTimeout(100)
  ok('Home 回到 Params', !!(await page.$('#trc-tab-params.is-on')))

  /* ---- 13. 无 JS 报错 ---- */
  ok('无 pageerror / console.error', errors.length === 0, errors.slice(0, 3).join(' | '))

  await browser.close()
  echoServer.close()
  console.log(`\n${fail === 0 ? '✅' : '❌'} UI 断言 ${pass} 通过 / ${fail} 失败`)
  process.exit(fail ? 1 : 0)
})()
