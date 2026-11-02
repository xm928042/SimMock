/**
 * 操作列图标按钮 + 表头居中 + 审计日志默认 3 条件 + 调用统计去接口列表。
 *
 * 2026-10-29 一轮改动的守卫。每条断言对应一个「改坏了用户会再提一次」的点。
 *
 * ⚠️ 这些判据全部是**形状判据**（正则扫源码），它们守不住"看起来对不对"——
 *    「按钮居中了吗」「图标认得出吗」只能靠浏览器实测（本轮已实测：
 *    1424/1440/1920 三档截图 + 七个页面 DOM 读数）。形状判据守的是
 *    「别在下一轮被顺手改回文字按钮 / 改回左对齐」。
 */
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import zhCN from '../src/locales/zh-CN.ts'

/* ⚠️ 2026-10-29：i18n 迁移（提交 284cd3e）把页面文案从字面量换成了
   `:label="t('projects.columns.actions')"` —— 一切「源码里有这句话」的字面量
   判据会当场误报成"列/按钮不存在"。所以这里做两件事：
     ① 结构定位（找 .mp-ops 容器再回退到列开标签），不靠 label 文本；
     ② 需要比中文文案的地方用语言包把 t('key') 解析回中文再比。
   判据的本意（"这一列宽 96 且有 2 枚图标按钮"）不变，只是不再绑死写法。 */
const zhText = (key: string): string => {
  const v = key.split('.').reduce<unknown>(
    (o, k) => (o && typeof o === 'object' ? (o as Record<string, unknown>)[k] : undefined),
    zhCN as unknown,
  )
  return typeof v === 'string' ? v : ''
}
/** 模板里 `<span>` 包住的文案位置：字面量或 t('key') 两种写法都认。找不到返回 -1。 */
const spanTextAt = (src: string, text: string): number => {
  const lit = src.indexOf(`<span>${text}</span>`)
  if (lit >= 0) return lit
  const re = /<span>\{\{\s*t\('([\w.]+)'\)\s*\}\}<\/span>/g
  let m: RegExpExecArray | null
  while ((m = re.exec(src))) {
    if (zhText(m[1]) === text) return m.index
  }
  return -1
}

let pass = 0
let fails = 0
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

const root = fileURLToPath(new URL('..', import.meta.url))
const read = (p: string) => readFileSync(`${root}${p}`, 'utf8')
const theme = read('src/styles/theme.css')
/** 剥掉 CSS 注释：注释里出现的类名/声明不算数（本项目踩过多次假绿）。 */
const stripCss = (s: string) => s.replace(/\/\*[\s\S]*?\*\//g, '')
const css = stripCss(theme)

/* ===========================================================================
 * 1) 通用图标按钮 .mp-ops / .mp-op 的规格在 theme.css
 * ========================================================================= */
console.log('\n== 1) 通用图标操作按钮（.mp-ops/.mp-op）==')
{
  const block = (sel: string) => {
    const m = new RegExp(`\\${sel}\\s*\\{([^}]*)\\}`).exec(css)
    return m?.[1] ?? ''
  }
  const ops = block('.mp-ops')
  const op = block('.mp-op')
  yes(ops !== '', '（前提）theme.css 有 .mp-ops 定义')
  yes(/display:\s*flex/.test(ops) && /justify-content:\s*center/.test(ops),
     '★.mp-ops 是 flex + 居中（操作列里成组居中，不靠 td 的 text-align）')
  yes(/gap:\s*4px/.test(ops), '.mp-ops 间距 4px（图标方块之间比文字按钮更紧）')
  yes(/width:\s*30px/.test(op) && /height:\s*30px/.test(op),
     '★.mp-op 是 30×30 方块（与全局变量页 .vars-op 同规格）')
  yes(/border:\s*none/.test(op) && /background:\s*transparent/.test(op),
     '.mp-op 无边框、透明底（hover 才出底色）')
  yes(/\.mp-op:hover\s*\{[^}]*color:\s*var\(--mp-color-primary\)/.test(css),
     '.mp-op hover 变主色')
  yes(/\.mp-op\.is-danger:hover\s*\{[^}]*color:\s*var\(--mp-color-danger\)/.test(css),
     '★.mp-op.is-danger hover 变危险色（删除类动作与普通动作区分开）')
  yes(/\.mp-op\.is-disabled\s*\{[^}]*cursor:\s*not-allowed/.test(css),
     '★.mp-op.is-disabled 用类而不是 disabled 属性（disabled 不派发 mouseenter，tooltip 弹不出）')
  yes(/\.mp-op-wrap\s*\{[^}]*display:\s*inline-flex/.test(css),
     '.mp-op-wrap 是 inline-flex（裸 inline 会让 tooltip 贴着窄缝弹）')
  yes(/@container mp-page \(max-width:\s*1199px\)[\s\S]*?\.um-ops-cell \.cell\s*\{[^}]*white-space:\s*normal\s*!important/.test(css),
     '用户管理窄容器下解除操作单元格 nowrap 限制')
  yes(/@container mp-page \(max-width:\s*1199px\)[\s\S]*?\.um-ops-cell \.mp-ops\s*\{[^}]*flex-wrap:\s*wrap/.test(css),
     '用户管理窄容器下图标操作允许换行')

  /* 反向：`.vars-op` 的定义必须仍在 ProjectVarsView（project-vars.test.mts
     钉着它）。这条是提醒：**别为了"统一"把 .vars-op 删掉搬进全局**。 */
  const vars = read('src/views/ProjectVarsView.vue')
  yes(/\.vars-op\s*\{/.test(vars), '（防误伤）页面专属 .vars-op 定义仍在 ProjectVarsView（守卫要求）')
}

/* ===========================================================================
 * 2) 四页操作列真的换成了图标按钮
 * ========================================================================= */
console.log('\n== 2) 项目列表 / 资源库 / 审计日志 / 用户管理 操作列图标化 ==')
{
  const CASES: Array<[string, string, number]> = [
    // [文件, 操作列宽度, 该列应有的 .mp-op 个数]
    ['src/views/ProjectListView.vue', '96', 2],
    ['src/views/AssetLibraryView.vue', '96', 2],
    ['src/views/AuditLogsView.vue', '96', 1],
    ['src/views/UserManagementView.vue', '160', 4],
  ]
  for (const [file, expectWidth, expectOps] of CASES) {
    const src = read(file)
    /* 结构定位：先找 .mp-ops 容器，再回退到包住它的那个 el-table-column 开标签。
       不靠 label 文案 —— 它可能是字面量，也可能是 t('...')。 */
    /* ⚠️ 容器 tag 上可能挂 v-if（审计日志 `v-if="canRestore(row)"`、资源库
       `v-if="canEdit"`），所以匹配的是 `class="mp-ops"` 而不是整个 `<div ...>`。 */
    const opsAt = src.indexOf('class="mp-ops"')
    yes(opsAt > -1, `${file}:（前提）找得到 .mp-ops 容器`)
    const colStart = opsAt > -1 ? src.lastIndexOf('<el-table-column', opsAt) : -1
    const openTag = colStart > -1 ? src.slice(colStart, src.indexOf('>', colStart)) : ''
    const gotW = /width="(\d+)"/.exec(openTag)?.[1] ?? '无'
    yes(gotW === expectWidth, `${file}: 操作列宽度是约定值 ${expectWidth}（实测 ${gotW}）`)
    const at = colStart
    const col = at > -1 ? src.slice(at, src.indexOf('</el-table-column>', opsAt)) : ''
    yes(/class="mp-ops"/.test(col), `${file}: 操作列用全局 .mp-ops 容器`)
    const ops = (col.match(/class="mp-op(?:\s|\")/g) ?? []).length
    // ⚠️ 数 `class="mp-op` 开头：`.mp-op is-danger` 也算一枚，别按精确 class 数
    yes(ops >= expectOps, `${file}: 操作列有 ${expectOps} 枚 .mp-op 图标按钮（实测 ${ops}）`)
    yes(/aria-label="/.test(col), `${file}: ★图标按钮带 aria-label（无可见文字时这是唯一的可读名）`)
    yes(/<el-tooltip\b/.test(col), `${file}: ★图标按钮带 tooltip（鼠标用户也得知道点了会发生什么）`)
    // 反向：操作列里不许再有文字动作按钮（图标化之前的形态）
    const textBtn = /<el-button[^>]*>\s*(编辑|删除|设置|还原|重置密码|启用|禁用|工作台)\s*<\/el-button>/.test(col)
    yes(!textBtn, `${file}: ★操作列里不再有文字动作按钮（图标化的本体）`)
  }
}

/* ===========================================================================
 * 2b) 资源库：滑块独立成「交付方式」列
 *   2026-10-29 用户：「下载开关和编辑按钮换个位置，或单独一列」。
 *   ⚠️ 列名**不能**叫「展示」——asset-library-edit.test.mts 里有一条
 *      `!/label="展示"/` 的反向断言（防旧只读 tag 列复活），叫「展示方式」
 *      会把它打成恒假。这里也顺手钉住这一点，免得下一个人踩。
 * ========================================================================= */
console.log('\n== 2b) 资源库「交付方式」独立列 ==')
{
  const src = read('src/views/AssetLibraryView.vue')
  // ⚠️ 必须剥 HTML 注释：341 行有一段说明注释里原样写着旧列名 `label="展示"`，
  //   不剥的话下面那条反向断言恒红（而删掉注释等于丢掉「为什么删」的来龙去脉）。
  //   2026-10-30：列名已 i18n 化（9bb9c15），label 识别挂 i18n 键
  //   （label="交付方式" 字面断言随 i18n 化腐化成假红）。
  const tpl = src.slice(0, src.indexOf('<script')).replace(/<!--[\s\S]*?-->/g, '')
  yes(/label="交付方式"|:label="t\('assets\.colDelivery'\)"/.test(tpl), '★有独立的「交付方式」列')
  yes(!/label="展示"/.test(tpl),
     '★列名不是「展示」（会撞上 asset-library-edit 的反向断言，那条守的是旧只读 tag 列）')
  const opsAt = tpl.search(/label="操作" width="96"|:label="t\('common\.actions'\)"[^>]*width="96"/)
  const opsCol = tpl.slice(opsAt, tpl.indexOf('</el-table-column>', opsAt))
  yes(opsAt > -1 && !/<el-switch/.test(opsCol),
     '★滑块不在操作列里了（编辑/删除两枚图标独占一格）')
  const delivAt = tpl.search(/label="交付方式"|:label="t\('assets\.colDelivery'\)"/)
  const delivCol = tpl.slice(delivAt, tpl.indexOf('</el-table-column>', delivAt))
  yes(/<el-switch/.test(delivCol), '滑块在「交付方式」列里')
  yes(/:disabled="!canEdit"/.test(delivCol),
     '★只读用户能看见滑块但置灰（拆列前整格被 canEdit 挡住只显示「只读」，信息丢失）')
  // 列序：滑块在「引用」之后、「操作」之前（引用列 label 同样已 i18n 化）
  const refsAt = tpl.search(/label="引用"|:label="t\('assets\.colRefs'\)"/)
  yes(refsAt > -1 && refsAt < delivAt && delivAt < opsAt,
     '★列序是 …引用 → 交付方式 → 操作')
}

/* ===========================================================================
 * 3) 表头统一居中
 * ========================================================================= */
console.log('\n== 3) 表头统一居中 ==')
{
  // 取那条规则的选择器（不是声明），逐项必须在
  const m = /((?:[^{}]*?th\.el-table__cell > \.cell[^{}]*?))\s*\{\s*text-align:\s*center/.exec(css)
  const sel = m?.[1] ?? ''
  yes(sel !== '', '（前提）theme.css 有「表头 .cell 居中」规则')
  yes(/\.mp-tbl-scroll/.test(sel), '★覆盖 .mp-tbl-scroll（六页主表）')
  yes(/\.mp-page/.test(sel),
     '★覆盖 .mp-page（调用统计等页的表格不在 .mp-tbl-scroll 里，2026-10-29 补）')
  yes(/\.el-drawer/.test(sel), '覆盖 .el-drawer（抽屉挂在 body 下，不在 .mp-page 内）')
  // ⚠️ 特异性：必须带 `th.el-table__cell`，否则压不过 EP 的 .is-right 规则
  yes(/th\.el-table__cell/.test(sel),
     '★选择器带 th.el-table__cell（特异性 0,3,1 > EP 的 .is-right 0,3,0）')
  // 反向：别去改单元格对齐（数值右对齐、操作列居中是刻意保留的）
  yes(!/\.mp-page \.el-table__body[^{]*\{[^}]*text-align/.test(css),
     '没有连带改单元格对齐（只动表头）')
}

/* ===========================================================================
 * 4) 审计日志默认 3 个条件 + 展开态按钮跨满行
 * ========================================================================= */
console.log('\n== 4) 审计日志：默认 3 个条件 ==')
{
  const v = read('src/views/AuditLogsView.vue')
  const tpl = v.slice(0, v.indexOf('<script'))
  const flds = tpl.match(/<div class="mp-fld"[^>]*>/g) ?? []
  yes(flds.length === 4, `（前提）审计日志共 4 个筛选项（实测 ${flds.length}）`)
  const hidden = flds.filter((f) => /v-show="filterExpanded"/.test(f))
  yes(hidden.length === 1, '★其中恰好 1 个挂在 v-show="filterExpanded" 上（收起时只看 3 个）')
  // 2026-10-30：文案 i18n 化后识别挂 audit.resourceType 键
  yes(/audit\.resourceType[\s\S]{0,200}?v-show="filterExpanded"|v-show="filterExpanded"[\s\S]{0,200}?audit\.resourceType/.test(tpl),
     '★被收起的是「资源类型」（项目/操作/关键字是常驻的三个）')
  yes(/au-filter-toggle/.test(tpl), '页头有「展开筛选」开关（否则隐藏的条件用户无法展开）')
  // 2026-10-29：查询栏统一到 --4（4 列上限）后，收起态是 3 项 + 按钮 = 4 格
  // 正好一行 —— 按钮**不能再挂 --wide（span2）**，否则 3+2=5 格会顶到第二行。
  yes(!/mp-acts--wide/.test(tpl),
     '★收起态按钮组不带 --wide（--4 下 3 项 + span1 = 4 格满行；span2 会换行）')
  /* 2026-10-29 第二轮（用户：「审计日志展开后查询按钮没有和查询条件保持在
     同一栏」）：--solo（跨满整行）会让按钮强制另起一行，已删除。默认
     `-2 / -1` 钉最后一列，3 列档下 4 项 + 按钮 = 5 格自然落成「关键字 + 按钮」
     同一行 —— 与调用日志页一致。 */
  yes(/<div class="mp-acts">/.test(tpl),
     '★按钮组用默认 .mp-acts（不挂 --solo：跨满整行会把按钮推到单独一行）')

  // 2026-10-29：--solo 规则已随上面那条改动一并删除（它正是"按钮另起一行"
  // 的成因），这里反过来钉住：theme.css 里不许再有 --solo 的选择器。
  yes(!/\.mp-acts--solo/.test(css),
     '★theme.css 里已无 .mp-acts--solo 规则（跨满整行会让按钮脱离条件行）')
}

/* ===========================================================================
 * 5) 调用统计不再展示接口维度列表
 * ========================================================================= */
console.log('\n== 5) 调用统计：去掉接口列表 ==')
{
  const raw = read('src/views/LogStatsView.vue')
  /* ⚠️ 必须先剥 HTML 注释再断「已删」：本轮删除处留了一段说明注释，里面
     原样写着「最慢接口 Top 10」「僵尸 Stub」—— 不剥就恒红，而被逼着把
     注释删掉又会丢掉「为什么删」的来龙去脉。 */
  const v = raw.replace(/<!--[\s\S]*?-->/g, '')
  yes(!/最慢接口/.test(v), '★「最慢接口 Top 10」已删（接口明细去调用日志页看）')
  yes(!/僵尸 Stub/.test(v), '★「僵尸 Stub」已删')
  yes(!/stats\.top_slow/.test(v) && !/stats\.never_hit_stubs/.test(v),
     '★两张表的数据源也不再绑定（留着一半等于留了个空壳）')
  // 保留的聚合段一个都不能少（2026-10-30：文案 i18n 化，挂 logs.trend /
  // logs.statusDist / logs.unmatched 键；unmatched 同时是指标卡 label，钉 h2 行）
  for (const [key, label] of [['logs.trend', '请求趋势'], ['logs.statusDist', '状态码分布'], ['logs.unmatched', '未命中路径']] as const) {
    yes(new RegExp(`t\\('${key}'\\)`).test(v), `（防误伤）保留「${label}」（${key}）`)
  }
  yes(/stats-body stats-scroll/.test(v), '（防误伤）.stats-body.stats-scroll 仍在（一屏滚动区守卫依赖它）')
}

console.log('\n== 6) 六页查询栏统一：4 列上限 + 默认不超过 3 项 ==')
{
  /* 2026-10-29（用户：「将项目列表、全局变量、资源库、审计日志和用户管理
     几个页面都按刚才调用日志的查询栏规则来统一」）。
     统一的规则只有三条，全部钉住：
       ① 栅格带 .mp-grid--4 —— 列数上限 4（默认 5 列会让 7 个条件排成 5+2，
          第二行缺两块；4 列则是 4+3+按钮，两行都满）；
       ② 查询栏按钮组不带 --wide —— --4 下 3 项 + span1 = 4 格满行，
          span2 会把按钮顶到第二行（这正是用户截图里那个"换行"）；
       ③ 收起态可见筛选项 ≤ 3 —— 3 项 + 按钮正好一行；超过就又换行了。
     ⚠️ 第 ③ 条数的是**没有 v-show="filterExpanded" 的** .mp-fld：v-show 的
     那些收起时 display:none、不占格，不算在内。 */
  const PAGES = [
    'ProjectListView', 'ProjectVarsView', 'AssetLibraryView',
    'AuditLogsView', 'UserManagementView', 'LogListView',
  ]
  for (const name of PAGES) {
    const v = read(`src/views/${name}.vue`)
    const tpl = v.slice(0, v.indexOf('<script'))
    const query = /<div class="mp-sec mp-query">([\s\S]*?)<\/form>/.exec(tpl)?.[1] ?? ''
    yes(/class="mp-grid mp-grid-fixed mp-grid--4"/.test(query),
       `${name}：查询栏栅格带 --4（4 列上限）`)
    yes(!/mp-acts--wide/.test(query),
       `${name}：查询栏按钮组不带 --wide（--4 下会顶到第二行）`)
    const flds = query.match(/<div class="mp-fld"[^>]*>/g) ?? []
    const alwaysOn = flds.filter((f) => !/v-show="filterExpanded"/.test(f)).length
    yes(alwaysOn <= 3, `${name}：收起态可见 ${alwaysOn} 项 ≤ 3（3 项 + 按钮 = 一行 ${alwaysOn + 1} ≤ 4 格）`)
  }
}

console.log('\n== 7) 新增类按钮归操作栏左侧（.mp-bar-l）==')
{
  /* 2026-10-29（用户两次强调）：
     ①「之前让你改的几个页面新增功能都有问题，应该放在左侧，和批量重置等
        功能一样放在同一个背景里」—— 曾把「新建」放到 .mp-bar-r（右组），
        窄屏下它和左侧批量按钮抢宽度，用户截图里「新建用户」直接压在
        「批量禁用」上。
     ② 所以规则是：新增属于列表级写入入口，与计数 / 批量操作同组同背景，
        右侧 .mp-bar-r 只留"对整表导出"这类动作（当前只有调用日志页在用）。
     ⚠️ 判据用**标签出现位置**而不是 grep 字符串：这几页的注释里都还会
     提到 .mp-bar-r（解释为什么搬走），抓着字符串会误报。 */
  const CASES: Array<[string, string]> = [
    ['ProjectListView', '新建项目'],
    ['ProjectVarsView', '新建变量'],
    ['AssetLibraryView', '新增'],
    ['UserManagementView', '新建用户'],
  ]
  for (const [name, label] of CASES) {
    const v = read(`src/views/${name}.vue`)
    const tpl = v.slice(0, v.indexOf('<script'))
    const barAt = tpl.indexOf('class="mp-sec mp-bar"')
    const bar = barAt >= 0 ? tpl.slice(barAt, tpl.indexOf('mp-tbl-scroll', barAt)) : ''
    yes(bar !== '', `${name}：（前提）能定位到 .mp-bar 区块`)
    yes(!/<div class="mp-bar-r">/.test(bar),
       `${name}：操作栏已无右侧 .mp-bar-r（新增不单挂在右边）`)
    const lAt = bar.indexOf('<div class="mp-bar-l">')
    const btnAt = spanTextAt(bar, label)
    yes(lAt >= 0 && btnAt > lAt,
       `★${name}：「${label}」在 .mp-bar-l 内（与批量操作同组同背景）`)
  }
}

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) { console.log('有断言失败'); process.exit(1) }
console.log('全部通过')
