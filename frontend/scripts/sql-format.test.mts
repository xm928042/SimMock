/**
 * sqlFormat 的断言（Navicat 风格子句换行 + 字面量/注释不许动 + 结构不闭合时不动内容）。
 *
 * 跑法（与 scripts/ 下另几个脚本同款，本目录无测试运行器，见 scripts/README.md）：
 *   cd frontend && node --experimental-strip-types scripts/sql-format.test.mts
 * 预期末行「N 条断言全部通过」，退出码 0。整组跑：cd frontend && npm test
 *
 * ============================ 为什么单开一个文件 ============================
 * 格式化是**改用户 SQL 文本**的函数，两类改坏都是静默的：
 *   1) 把字符串字面量里的 select 改成 SELECT —— 数据被改写，试运行照过、结果错了
 *   2) 结构不闭合时照样重排 —— 把一条 SQL 改成另一条，试运行才报错
 * 两类都不会让界面变红（除了第 2 类本文件已钉死「必须报 ok:false」）。
 * 所以断言的重点是「哪些字符不许动」与「什么时候必须整体放弃」。
 *
 * ================== 2026-09-30 规格变更：改为 Navicat 风格子句换行 ==================
 * 旧行为「保留用户换行 + 只重算缩进」已下线（用户写一整行点格式化还是一整行，
 * 没有可读性改善）。新行为**主动在子句处拆行**。因此：
 *   - 大量单行输入的期望值从 `SELECT id FROM t` 变成 `SELECT\n  id\nFROM\n  t`
 *   - 旧的「行数守恒」不变量（格式化不增删行）**与新规格直接矛盾**，已替换为
 *     「子句顶行形态」+「幂等」两组新不变量（见第 8 组）
 *   - 字面量 / 注释 / 结构闭合 / 退化守卫这几组**一条都没改** ——
 *     它们才是这次真正要保护的东西
 *
 * ============================ 断言清单（9 组）============================
 * 逐组条数是**实跑数出来的**（每条 `ok(` 只计一次，`{ }` 块里的也算），
 * 不是估的 —— 估出来的清单和实跑对不上时，清单就成了骗自己的注释。
 *   1) 关键字大写（5）           2) 字面量与注释不许动（11）
 *   3) 括号缩进（7）             4) 结构不闭合一律 ok:false（8）
 *   5) 外部 keyword 谓词（3）    6) 鲁棒性与不变量（7）
 *   7) 宿主 tokenizer 退化流守卫（15）
 *   8) Navicat 子句换行形态（新，24）
 *   9) 新的不变量：顶行形态 + 幂等（新，2）
 * ===========================================================================
 */
import { formatSql, type SqlFormatOutcome } from '../src/utils/sqlFormat.ts'
import { isDegradedTokenDocument, isUsableTokenStream } from '../src/utils/sqlTokens.ts'

let fails = 0
let pass = 0

function ok(actual: unknown, expected: unknown, label: string) {
  const a = JSON.stringify(actual), e = JSON.stringify(expected)
  if (a !== e) {
    console.error(`✗ ${label}\n    实际 ${a}\n    期望 ${e}`)
    fails++
  } else {
    pass++
    console.log(`✓ ${label}`)
  }
}
/** 格式化成功时取 text；失败时把错误串带出来（失败信息本身就是被断言的内容） */
function fmt(sql: string, kw?: (line: number, col: number) => boolean): string {
  const r: SqlFormatOutcome = formatSql(sql, kw)
  return r.ok ? r.text : `[未格式化:${r.error}]`
}
function failsSafe(sql: string): SqlFormatOutcome {
  return formatSql(sql)
}

/** 把多行期望值写成数组，比 \n 字面量可读（失败信息里能看清换行位置）。 */
function lines(...ls: string[]): string {
  return ls.join('\n')
}

// ---- 1) 关键字大写（5）----
ok(fmt('select 1'), lines('SELECT', '  1'), '单行小写 select → 大写并拆行')
ok(fmt('SELECT 1'), lines('SELECT', '  1'), '本来就是大写 → 仍拆行（幂等）')
ok(fmt('SeLeCt 1'), lines('SELECT', '  1'), '混合大小写 → 统一大写')
ok(fmt('select id from users where id = 1'),
  lines('SELECT', '  id', 'FROM', '  users', 'WHERE', '  id = 1'),
  '整句 where/from 子句各自顶行')
ok(fmt('select count(*) from t'), lines('SELECT', '  count(*)', 'FROM', '  t'),
  '函数名 count 不是关键字，不该被大写')

// ---- 2) 字面量与注释不许动（11）----
// 这组的期望值全部带上新形态的换行与缩进，但**断言的实质不变**：
// 字面量与注释的字节必须逐字出现在输出里。
ok(fmt("select 'select 1' from t"), lines('SELECT', "  'select 1'", 'FROM', '  t'),
  '单引号字面量里的 select 原样保留')
ok(fmt("select 'it''s a select' from t"),
  lines('SELECT', "  'it''s a select'", 'FROM', '  t'),
  '双写转义的引号内不误伤（引号配对必须先判对）')
ok(fmt('select "select" from t'), lines('SELECT', '  "select"', 'FROM', '  t'),
  '双引号标识符内不误伤')
ok(fmt('select `from` from t'), lines('SELECT', '  `from`', 'FROM', '  t'),
  '反引号标识符内不误伤')
ok(fmt('select 1 -- where id = 1'), lines('SELECT', '  1 -- where id = 1'),
  '行注释里的关键字原样保留')
ok(fmt('select 1 # from t'), lines('SELECT', '  1 # from t'),
  '# 行注释（MySQL）里的关键字原样保留')
ok(fmt('select /* from where */ 1'), lines('SELECT', '  /* from where */ 1'),
  '块注释里的关键字原样保留')
ok(fmt('select 1 from t where b = "a" and c = 1'),
  lines('SELECT', '  1', 'FROM', '  t', 'WHERE', '  b = "a"', '  AND c = 1'),
  '引号之后仍恢复大写（掩码边界正确）')
ok(fmt('update `db`.`users` set a=1'),
  lines('UPDATE', '  `db`.`users`', 'SET', '  a=1'),
  '引号标识符之间的普通关键字照常大写（不顺便改等号间距）')
ok(fmt("insert into t (a) values ('from')"),
  lines('INSERT INTO', '  t (a)', 'VALUES', "  ('from')"),
  'values 里的字面量不受影响')
ok(fmt("select 'unclosed"), '[未格式化:引号未闭合（\' 没有配对），已保留原文不动]',
  '引号未闭合：整条放弃并给可读原因（不静默）')

// ---- 3) 括号缩进（7）----
// 括号缩进的实质（层数正确、右括号回退一级）不变，只是现在叠在子句拆行之上。
ok(fmt('select (1)'), lines('SELECT', '  (1)'), '单行括号不产生换行缩进')
ok(fmt('select (\n1\n) from t'),
  lines('SELECT', '  (', '    1', '  )', 'FROM', '  t'), '一层缩进（叠加子句拆行）')
ok(fmt('select (\n(\n1\n)\n)'),
  lines('SELECT', '  (', '    (', '      1', '    )', '  )'), '两层缩进')
ok(fmt('  select 1  '), lines('SELECT', '  1'), '行首行尾空白被规整')
ok(fmt('select 1\n\nselect 2'), lines('SELECT', '  1', '', 'SELECT', '  2'),
  '空行保留（不吞）')
ok(fmt('select\n1\nfrom t'), lines('SELECT', '  1', 'FROM', '  t'),
  '关键字与 FROM 换行分离也能认')
ok(fmt('select 1 -- 尾注释\nfrom t'), lines('SELECT', '  1 -- 尾注释', 'FROM', '  t'),
  '注释行之后的行仍能大写（掩码不跨行泄漏）')

// ---- 4) 结构不闭合一律 ok:false（6）----
ok(failsSafe("select 'abc").ok, false, '单引号未闭合 → ok:false')
ok(failsSafe('select "abc').ok, false, '双引号未闭合 → ok:false')
ok(failsSafe('select `abc').ok, false, '反引号未闭合 → ok:false')
ok(failsSafe('select /* abc').ok, false, '块注释未闭合 → ok:false')
ok(failsSafe('select (1').ok, false, '左括号多 → ok:false')
ok(failsSafe('select 1)').ok, false, '右括号多 → ok:false')
{
  // 错误文案必须自解释：给出「不动」这个动作，且不是英文/框架串
  const r = formatSql("select 'x")
  const e = r.ok ? '' : r.error
  ok(e.includes('引号未闭合') && e.includes('不动'), true, '结构错误文案含「引号未闭合」与「不动」')
  ok(!/[<>{}]/.test(e), true, '结构错误文案不倾倒 HTML/堆栈')
}

// ---- 5) 外部 keyword 谓词（3）----
ok(fmt('select select', () => true), lines('SELECT', 'SELECT'),
  '谓词说全是关键字 → 照办（含字符串里的）')
ok(fmt('select from', (_l, col) => col === 0), lines('SELECT', 'from'),
  '谓词只认第 0 列的词首 → 按谓词大写（宿主 tokenizer 口径）')
ok(fmt('select from', () => false), lines('select', 'from'),
  '谓词全否 → 一个字都不改（宿主可完全接管；但子句拆行仍发生，见第 7 组的守卫）')

// ---- 6) 鲁棒性与不变量（7）----
ok(fmt(''), '', '空串 → 空串')
ok(fmt('   \n  '), '', '纯空白 → 空串')
ok(formatSql(null as unknown as string).ok, true, 'null 不抛（契约：任何入参不抛）')
ok(formatSql(undefined as unknown as string).ok, true, 'undefined 不抛')
ok(fmt(';'), ';', '只有分号：不凭空改写')
{
  // 字面量内容守恒：把格式化结果里的字面量抽回来，必须与原文逐字相同
  const lit = "select 'where from' from t -- update"
  const out = fmt(lit)
  ok(out.includes("'where from'") && out.includes('-- update'), true, '字面量与注释逐字守恒')
}
{
  // 大小写无关：同一批关键字无论原样怎么写，判出来的结果必须一样
  ok(fmt('SeLeCt FrOm WhErE'), lines('SELECT', 'FROM', 'WHERE'), '关键字判定大小写无关')
}

// ---- 7) 宿主 tokenizer 判据的退化流守卫（15）----
{
  // 这组钉的是 2026-09-29 浏览器实测出来的真缺陷：Monaco 的 sql token provider
  // 是**异步**注册的，`await import(sql.contribution)` 返回时 `tokenize()` 走
  // `nullTokenize` 兜底，整行只给一个 `type:''` 的 token（见 utils/sqlTokens.ts
  // 文件头「★」段）。用它造出来的谓词对每一列都答 false ⇒ ✎ 格式化**一个字都不改**，
  // 而且宿主拿到的是**非 null** 的谓词，连自带表那条降级腿都走不到 ——
  // 按钮点了跟没点一样，且零报错。
  //
  // 这些断言锁住「宿主必须能认出退化流」这件事：判据抽成纯函数
  // `isUsableTokenStream`，monaco 只在浏览器里 import 得到，故此处喂形态数据。
  const DEGENERATE = [{ offset: 0, type: '' }]
  const REAL = [
    { offset: 0, type: 'keyword.sql' },
    { offset: 6, type: 'white.sql' },
    { offset: 7, type: 'identifier.sql' },
  ]
  ok(isUsableTokenStream(DEGENERATE), false,
    '退化流（整行一个空 type token）必须判为不可用')
  ok(isUsableTokenStream(REAL), true, '真实 token 流判为可用')
  ok(isUsableTokenStream([]), false, '空流 → 不可用')
  ok(isUsableTokenStream(null), false, 'null → 不可用（不抛）')
  ok(isUsableTokenStream(undefined), false, 'undefined → 不可用（不抛）')
  ok(isUsableTokenStream([{ offset: 0, type: '' }, { offset: 5, type: '' }]),
    false, '多个但全空 type → 仍不可用（判定器整体失灵）')
  // 退化谓词的危害必须在这里被钉死：恒答 false 时**关键字一个字都不大写**
  // （2026-09-30 起子句拆行是本模块自己的行为，不受谓词影响，所以期望值
  // 仍有换行；退化危害的实质是「关键字没被大写」，由本条的 `select` 保留钉住）。
  ok(fmt('select id from users', () => false), lines('select', '  id', 'from', '  users'),
    '退化谓词让关键字全都不大写 —— 故宿主必须先判流是否退化')

  // ---- 7b) 整份文档的退化判据：空行**不**参与（2026-09-29 真实缺陷）----
  //
  // 上一版把 `isUsableTokenStream` 直接 `.some()` 到整份 `Token[][]` 上，
  // 而空行恒为 `[]`（`monarchLexer.js:717` 对空行不发 token），
  // `standaloneEditor.js:319` 的裸 `split(/\r\n|\r|\n/)` 又让尾随换行与
  // 子句间空行都产出空元素 ⇒ 几乎所有手写多行 SQL 被**必然**误判为退化，
  // 每次点 ✎ 空烧 600ms 轮询预算后退回自带表。下面复用上面那份 REAL 形态。
  // 形态取自 monaco 源码复现：`select id\n\nfrom users` → 3 行、中间空
  const OK_LINE = REAL
  ok(isDegradedTokenDocument([OK_LINE, [], OK_LINE]), false,
    '★子句间空行（[真, [], 真]）不算退化 —— 否则带空行的多行 SQL 永久走不到增强腿')
  // 尾随换行：裸 split 产出末尾空元素
  ok(isDegradedTokenDocument([OK_LINE, []]), false,
    '★尾随换行（[真, []]）不算退化 —— 否则每条以换行收尾的 SQL 都白等 600ms')
  // 退化流在**有内容的行**上仍必须被抓到（守卫没被削弱）
  ok(isDegradedTokenDocument([OK_LINE, DEGENERATE, OK_LINE]), true,
    '有内容的行退化 ⇒ 整份判退化（空行豁免不能顺带放过真退化）')
  ok(isDegradedTokenDocument([DEGENERATE]), true, '单行退化 ⇒ 整份判退化')
  ok(isDegradedTokenDocument([]), false, '空文档（无任何行）不判退化')
  ok(isDegradedTokenDocument(null), true, 'null ⇒ 判退化（不可信，走自带表）')
  ok(fmt('select id\n\nfrom users'),
    lines('SELECT', '  id', '', 'FROM', '  users'),
    '端到端：带空行的多行 SQL 仍被正常格式化（空行两侧原样保留）')
  ok(fmt('select id\n\nfrom users\n'),
    lines('SELECT', '  id', '', 'FROM', '  users', ''),
    '端到端：尾随换行不吞行、关键字照常大写')
}

// ---- 8) Navicat 子句换行形态（2026-09-30 新增）----
// 这一组钉的是**新规格本身**：主子句顶行、内容缩进两格。
// 之前没有对应断言，是因为旧行为「保留用户换行」不需要固定形态。
{
  // 完整联表：每个主子句顶行，字段列表缩进
  ok(fmt("select p.id as project_id, u.username as owner_name "
       + "from projects p inner join users u on u.id = p.owner_id "
       + "where p.status = 'active' order by p.created_at desc limit 100"),
    lines(
      'SELECT',
      '  p.id AS project_id, u.username AS owner_name',
      'FROM',
      '  projects p',
      'INNER JOIN',
      '  users u ON u.id = p.owner_id',
      'WHERE',
      "  p.status = 'active'",
      'ORDER BY',
      '  p.created_at DESC',
      'LIMIT',
      '  100',
    ),
    '联表全子句顶行（Navicat 形态）')
}
{
  // AND / OR 各自成行，但缩进（不与 WHERE 平级）
  ok(fmt('select id from t where a = 1 and b = 2 or c = 3'),
    lines('SELECT', '  id', 'FROM', '  t', 'WHERE', '  a = 1', '  AND b = 2', '  OR c = 3'),
    'AND / OR 各自缩进成行（不顶行）')
}
{
  // JOIN 限定词与 JOIN 是一个整体，不拆成两行
  for (const q of ['INNER', 'LEFT', 'RIGHT', 'FULL', 'CROSS']) {
    // 形态是 SELECT / a / FROM / t1 / <JOIN> / t2 on ...，故 JOIN 在第 5 行
    ok(fmt(`select a from t1 ${q.toLowerCase()} join t2 on t1.id = t2.id`).split('\n')[4],
      `${q} JOIN`, `${q} JOIN 整体顶行（限定词不拆行）`)
  }
  ok(fmt('select a from t1 join t2 on t1.id = t2.id').split('\n')[4], 'JOIN',
    '裸 JOIN 顶行')
}
{
  // 多词子句整体顶行，次词不被甩下去
  ok(fmt('select a from t group by a order by a'),
    lines('SELECT', '  a', 'FROM', '  t', 'GROUP BY', '  a', 'ORDER BY', '  a'),
    'GROUP BY / ORDER BY 整体顶行')
  ok(fmt('select a from t1 union all select b from t2').split('\n')[4], 'UNION ALL',
    'UNION ALL 整体顶行（ALL 不落单）')
}
{
  // 语句动词与 INSERT INTO / DELETE FROM 的形态
  ok(fmt('insert into t (a, b) values (1, 2)'),
    lines('INSERT INTO', '  t (a, b)', 'VALUES', '  (1, 2)'), 'INSERT INTO 是一个子句头')
  ok(fmt('delete from t where id = 1'),
    lines('DELETE FROM', '  t', 'WHERE', '  id = 1'), 'DELETE FROM 是一个子句头')
  ok(fmt('update t set a = 1 where id = 2'),
    lines('UPDATE', '  t', 'SET', '  a = 1', 'WHERE', '  id = 2'), 'UPDATE 的 SET 顶行')
}
{
  // 同名词不是子句：限定名 t.left 不顶行
  ok(fmt('select t.left from t'),
    lines('SELECT', '  t.LEFT', 'FROM', '  t'), '限定名 t.left 不被当成 LEFT JOIN')
  ok(fmt('select from_date from t'),
    lines('SELECT', '  from_date', 'FROM', '  t'), 'from_date 是一个词，不是子句')
}
{
  // 子查询：内层子句按「列位置处的括号深度」缩进，比外层深一级
  ok(fmt('select id from t where id in (select id from s)'),
    lines('SELECT', '  id', 'FROM', '  t', 'WHERE', '  id IN (', '  SELECT', '    id', '  FROM', '    s)'),
    '子查询顶行且缩进按括号深度加深')
}

// ---- 9) 新的不变量：顶行形态 + 幂等（2026-09-30 新增）----
// 旧的「行数守恒」被新规格推翻（主动拆行必然增行），换成两条新不变量：
{
  // 幂等：对输出再跑一次必须逐字相同（格式化不能来回漂）
  const a = 'select a,\nb from (\nselect c from d\n) e where f = 1'
  const once = fmt(a)
  ok(fmt(once), once, '幂等：格式化两次结果相同')
}
{
  // 顶行形态守恒：输出里每个顶行子句都在行首第 0 列，内容行都带缩进。
  // 这条替代了旧的「行数守恒」—— 形态对了，行数自然对。
  const out = fmt("select p.id, u.username from projects p inner join users u on u.id = p.owner_id "
                + "where p.status = 'active' group by p.id limit 100")
  const bad = out.split('\n').filter(l => {
    if (!l.trim()) return false
    const isClause = /^(SELECT|FROM|WHERE|GROUP BY|ORDER BY|HAVING|LIMIT|OFFSET|VALUES|INNER JOIN|LEFT JOIN|RIGHT JOIN|FULL JOIN|CROSS JOIN|JOIN|UNION)\b/
      .test(l)
    return isClause ? l !== l.trimStart() : !/^ {2}\S/.test(l)
  })
  ok(bad, [], '顶行形态守恒：子句顶格、内容行缩进两格')
}

// ---- 10) 模板变量引用 `${...}`：整段按非代码区跳过（2026-11-12 新增）----
// 背景：`${vars.global.delete}` 里的 delete 是变量名的一部分，不是 SQL 关键字。
// scan() 若只把 `${` 当普通字符，delete 会被 KEYWORDS 大写 → 变量名被改坏，
// 运行时「变量未定义」。规则与后端 `_scan_placeholders_ex` 同口径：
//   - `${` 起找配对 `}`（表达式内允许嵌套 {}，引号内的 } 不计数），整段非代码区；
//   - `$${` 是转义字面量，从第二个 `$` 起同样整段跳过；
//   - 未闭合的 `${` 属于结构坏了 → 与未闭合引号/括号同一风格：ok:false、内容不动。
// ⚠️ 「逐字保留」只对**单行**引用成立：多行占位符/含换行字符串的内部换行仍会按
//    格式化后的新缩进重排（父提交既有行为，本 task 未改）。下面四条断言都是单行输入。
{
  // 普通引用：变量名里的 delete 不许被大写
  const out = formatSql('select * from t where x = ${vars.global.delete} and y = 1')
  ok(out.ok, true, '${...} 引用不影响格式化成功')
  const text = out.ok ? out.text : ''
  ok(text.includes('${vars.global.delete}'), true, '单行引用逐字保留')
  ok(!text.includes('${vars.global.DELETE}'), true, '引用里的 delete 不被当关键字大写')
}
{
  // $${...}：转义字面量，第一个 $ 不许丢、里面的关键字不许动
  const out = formatSql('select * from t where x = $${vars.global.delete} and y = 1')
  ok(out.ok, true, '$${...} 转义引用不影响格式化成功')
  const text = out.ok ? out.text : ''
  ok(text.includes('$${vars.global.delete}'), true, '$${...} 整体逐字保留（首个 $ 不丢）')
  ok(!text.includes('$${vars.global.DELETE}'), true, '$${...} 里的 delete 不被大写')
}
{
  // 未闭合：结构坏了，整条放弃（与未闭合引号/括号同一风格）
  const out = formatSql('select ${vars.global.x')
  ok(out.ok, false, '未闭合 ${ 引用 → ok:false')
  const e = out.ok ? '' : out.error
  ok(e.includes('未闭合') && e.includes('不动'), true,
    '未闭合引用的错误文案含「未闭合」与「不动」')
}
{
  // 引号内的 ${...} 属于字符串字面量：字面量分支先命中，仍按字面量处理
  const out = formatSql("select '${vars.global.delete}' from t")
  ok(out.ok, true, '字面量里的引用不影响格式化成功')
  const text = out.ok ? out.text : ''
  ok(text.includes("'${vars.global.delete}'"), true, '字面量里的引用逐字保留')
}
{
  // 表达式内的字符串可能含 } —— 配对时不能提前结束占位符
  const out = formatSql("select ${fn('}')} from t")
  ok(out.ok, true, '表达式字符串里的 } 不提前结束占位符')
  const text = out.ok ? out.text : ''
  ok(text.includes("${fn('}')}"), true, '含 } 的表达式逐字保留')
}

console.log(`\n${pass + fails} 条断言：${pass} 通过, ${fails} 失败`)
if (fails > 0) process.exit(1)
