/**
 * SQL 格式化（纯前端文本变换，不调后端）。
 *
 * cd frontend && node --experimental-strip-types scripts/sql-format.test.mts
 * # 或整组一起跑（CI 的 `npm test` 跑的就是这条）：
 * cd frontend && npm test
 * 预期末行「N 条断言全部通过」，退出码 0。红了先判断是实现错还是断言错
 * **不要改断言去迁就实现**。
 * ===========================================================================
 *
 * ### 做什么
 * 旧版只做「保留用户换行 + 关键字大写 + 按括号深度缩进」——写一整行点格式化还是
 * 一整行，没有可读性改善。新版**主动在子句处拆行**：
 *
 * SELECT
 * p.id AS project_id,
 * u.username AS owner_name
 * FROM
 * projects p
 * INNER JOIN users u ON u.id = p.owner_id
 * WHERE
 * p.status = 'active'
 * AND u.is_disabled = 0
 * LIMIT 100
 *
 * ### 顶行子句 vs 缩进子句
 * 顶行（各自独占一行，内容另起一行缩进两格）：
 * SELECT / FROM / WHERE / GROUP BY / HAVING / ORDER BY / LIMIT / OFFSET
 * / UNION / UNION ALL / VALUES / SET / RETURNING
 * 以及**所有 JOIN**（INNER/LEFT/RIGHT/FULL/CROSS/JOIN —— 与 Navicat 一致顶行）。
 * 只缩进不顶行：AND / OR / ON（跟在所属 JOIN 同一行）/ CASE-WHEN-THEN-ELSE-END。
 *
 * 顶行子句用一个**显式小集合**（TOP_LEVEL），不复用下面那张大而全的 KEYWORDS 表：
 * 大表里有 CASE/WHEN/THEN/ELSE/END/FOR 等**不该顶行**的词，宁可漏拆也不错拆。
 *
 * ### 关键字表为什么自带
 * 规格初版断言「关键字表复用后端 `step_runner.py`」是错的：后端那几处
 * （`bind_sql_params` 的替换词、拒绝词正则、动词头白名单）都不是关键字表，
 * 仓库里根本不存在这张表。本模块自带一张常用表。
 *
 * ### 为什么必须剥掉字面量与注释再改
 * 不剥就会把 `SELECT 'it''s a select'` 里的 select 改成 SELECT、
 * 把 `-- select 1` 注释里的字改成大写 —— 前者改坏了**数据**，
 * 后者改坏了**注释文本**（用户可能正拿注释写待办）。
 * 本模块自带一个扫描器标出「代码区 / 字面量区 / 注释区」，只在代码区动手。
 *
 * ### 模板变量 `${...}` 也是非代码区
 * 变量名里可能出现与 SQL 关键字同名的片段（`${vars.global.delete}`）；不剥掉
 * 就会被大写成 `${vars.global.DELETE}` —— 变量名被改坏，运行时「变量未定义」。
 * `${` 起按配对 `}` 整段跳过（表达式内允许嵌套 `{}`，引号内的 `}` 不计数），
 * `$${` 是转义字面量，从第二个 `$` 起同样处理；未闭合视为结构坏了 → ok:false。
 * 这个分支必须排在字面量/注释判定之后：引号里的 `${` 仍是字面量内容。
 * 注意「整段跳过」不等于「多行也逐字保留」：**单行**引用逐字保留；多行占位符
 * 或含换行的字符串字面量，其内部换行仍会按格式化后的新缩进重排 —— 这是父提交
 * 既有行为，不是新引入的回归。
 *
 * 宿主（BankOpDialog）还会传 Monaco `sql` tokenizer 的判定做二次确认
 * 那是「更准」，不是「唯一能对」：没有它本模块也必须是对的，否则一次
 *
 * ### 「失败不动内容」是可达判据，不是空承诺
 * 判据只有一条：**括号或引号未闭合**。结构坏了的时候任何重排都可能把 SQL
 * 改成另一条语句，此时正确行为是**一个字都不动**并报错。
 * 结构可判定，就不需要「纯正则几乎永不失败」那种空保证（规格初版那句是空话，已修）。
 */

/** SQL 关键字（大小写无关比较；产出统一大写）。够用即止，不是全量关键字表。 */
import { i18n } from '../locales/index.ts'

/** 取译文。**调用时**取：模块级常量在 import 时求值，会把语言冻住。 */
const tr = (key: string, named?: Record<string, unknown>): string =>
  i18n.global.t(key, named ?? {}) as string

const KEYWORDS = new Set([
  'ADD', 'ALL', 'ALTER', 'AND', 'AS', 'ASC', 'BEGIN', 'BETWEEN', 'BY',
  'CASE', 'CAST', 'COLUMN', 'COMMIT', 'CONSTRAINT', 'CREATE', 'CROSS',
  'DATABASE', 'DEFAULT', 'DELETE', 'DESC', 'DISTINCT', 'DROP', 'ELSE',
  'END', 'EXCEPT', 'EXISTS', 'EXPLAIN', 'FALSE', 'FOR', 'FOREIGN', 'FROM',
  'FULL', 'GROUP', 'HAVING', 'IF', 'IN', 'INDEX', 'INNER', 'INSERT',
  'INTERSECT', 'INTO', 'IS', 'JOIN', 'KEY', 'LEFT', 'LIKE', 'LIMIT',
  'NOT', 'NULL', 'OFFSET', 'ON', 'OR', 'ORDER', 'OUTER', 'PRIMARY',
  'REFERENCES', 'RIGHT', 'ROLLBACK', 'SELECT', 'SET', 'TABLE', 'THEN',
  'TRANSACTION', 'TRUE', 'TRUNCATE', 'UNION', 'UNIQUE', 'UPDATE', 'USING',
  'VALUES', 'VIEW', 'WHEN', 'WHERE', 'WITH',
])

/**
 * 顶行子句集合。
 *
 * 与 KEYWORDS 分开维护是刻意的：KEYWORDS 里有 CASE / WHEN / THEN / ELSE / END /
 * FOR / DESC / ASC 这些**不能顶行**的词（`CASE` 顶行会把 WHEN/THEN 甩到外面，
 * `ORDER BY x DESC` 里的 DESC 顶行更是直接把语句改坏）。
 *
 * JOIN 全部顶行（与 Navicat 一致）：INNER / LEFT / RIGHT / FULL / CROSS / JOIN。
 * CROSS 单独在 KEYWORDS 里但没列进常用 JOIN 词，这里显式收进来。
 */
/**
 * 顶行子句（大小写无关）。
 *
 * 语句开头的动词也在这里：INSERT / UPDATE / DELETE 与 SELECT 同级，
 * 「INSERT 顶行、内容缩进」才是 Navicat 的排版。UPDATE 的 SET 是它的子句，
 * 故 SET 也在集合里。
 */
const TOP_LEVEL = new Set([
  'SELECT', 'FROM', 'WHERE', 'GROUP', 'HAVING', 'ORDER', 'LIMIT', 'OFFSET',
  'UNION', 'VALUES', 'SET', 'RETURNING',
  'INSERT', 'UPDATE', 'DELETE', 'REPLACE',
  'JOIN', 'INNER', 'LEFT', 'RIGHT', 'FULL', 'CROSS',
])

/**
 * 缩进子句：顶行子句内部再遇到这些词，各自另起一行缩进（Navicat 对
 * `WHERE a AND b` 就是这么排的）。**不进 TOP_LEVEL**，否则会被顶到与
 * WHERE 平级。
 *
 * ON 单独列：它跟在 JOIN 的表名之后，缩进层级与 JOIN 的内容一致。
 */
const INLINE_CLAUSE = new Set(['AND', 'OR'])

/**
 * 多词顶行子句：首词 → 必跟的次词（大小写无关）。
 *
 * 次词（BY / ALL）本身不在 TOP_LEVEL 里，因此不会被二次识别成独立子句。
 */
const TOP_LEVEL_PAIRS: Record<string, string> = {
  GROUP: 'BY',
  ORDER: 'BY',
  UNION: 'ALL',   // UNION 单独用是顶行；UNION ALL 也要整体顶行（ALL 不能被甩下去）
  INSERT: 'INTO', // `INSERT INTO t (...)` 是一个子句头，不拆成 INSERT / INTO 两行
  DELETE: 'FROM', // `DELETE FROM t` 同理
}

/**
 * JOIN 的限定词：INNER/LEFT/RIGHT/FULL/CROSS 后面必须跟 JOIN，
 * 两者作为**一个**子句头顶行（`INNER JOIN` 一起，不拆成两行）。
 *
 * 与 TOP_LEVEL_PAIRS 分开是因为语义不同：这里的首词本身不是子句头，
 * 真正的子句头是 JOIN，限定词只是它的前缀。
 */
const JOIN_QUALIFIERS = new Map<string, string>([
  ['INNER', 'JOIN'],
  ['LEFT', 'JOIN'],
  ['RIGHT', 'JOIN'],
  ['FULL', 'JOIN'],
  ['CROSS', 'JOIN'],
])

/**
 * 关键字判定的外部注入点。`(line, col)` 是**词首**在该行内的 0 基列号。
 * 传了就以它为准（Monaco tokenizer 口径），不传就用本模块的 KEYWORDS 表。
 * 抽成注入点而不是直接 import monaco：本文件必须能被 node 类型剥离直接跑断言。
 */
export type KeywordPredicate = (line: number, col: number) => boolean

export type SqlFormatOutcome =
  | { ok: true; text: string }
  /** 结构坏了：调用方必须**不动原文**，只报错 */
  | { ok: false; error: string }

/** 每行缩进用 2 空格（不用 tab：编辑器默认宽度 4，混用更难看）。 */
const INDENT_UNIT = '  '

const IDENT_CHAR = /[A-Za-z0-9_$]/
const IDENT_START = /[A-Za-z_]/

interface Scan {
  /** code[i] = 第 i 个字符是否属于「代码区」（否则是字面量 / 标识符引文 / 注释） */
  code: boolean[]
  /** depth[ln] = 第 ln 行**开头时**的括号深度（缩进用） */
  depth: number[]
  error: string | null
}

/**
 * 从 `${` 的 `$` 下标起找配对 `}`，返回 `}` 的下标；未闭合返回 -1。
 *
 * 与后端 `_scan_placeholders_ex` 同语义：表达式内允许嵌套 `{}`，单/双引号
 * 字符串里的 `{}` 不计数（反斜杠转义），避免 `{'a'}` / `fn('}')` 里的 `}`
 * 提前结束整个占位符。
 */
function placeholderEnd(sql: string, dollar: number): number {
  let depth = 1
  let quote: string | null = null
  let escape = false
  for (let j = dollar + 2; j < sql.length; j++) {
    const ch = sql[j]
    if (quote) {
      if (escape) escape = false
      else if (ch === '\\') escape = true
      else if (ch === quote) quote = null
      continue
    }
    if (ch === "'" || ch === '"') { quote = ch; continue }
    if (ch === '{') { depth++; continue }
    if (ch === '}') {
      depth--
      if (depth === 0) return j
    }
  }
  return -1
}

/**
 * 扫一遍 SQL：标出代码区 + 校验结构（括号 / 引号 / 块注释闭合）。
 *
 * 方言覆盖：单引号字符串（`''` 与 `\'` 两种转义）、双引号与反引号标识符
 * （`""` / `` `` `` 转义）、`--` 与 `#` 行注释、`/* ... *\/` 块注释。
 * 三种支持的数据源方言（MySQL/PostgreSQL/SQLite）在这几处词法一致。
 * 覆盖不到的方言（如 Oracle 的 `q'[...]'`）不在本项目支持范围里。
 */
function scan(sql: string): Scan {
  const n = sql.length
  const code: boolean[] = new Array(n).fill(true)
  const depth: number[] = []
  let d = 0
  let i = 0
  let lineStart = true

  const mark = (from: number, to: number) => {
    for (let k = from; k < to && k < n; k++) code[k] = false
  }
  /** 换行：行首标记置回 true；连续换行产生的空行也要占一条，
   *  否则后面每一行的下标都会前移一位、缩进按错了行 */
  const endLine = () => {
    if (lineStart) depth.push(d)
    lineStart = true
  }
  /**
   * 推进 i 到 `to`（不含），只维护行首 / depth 簿记。
   *
   * 占位符可能跨行：跳过后不补记行首，后续每一行的 `depth[ln]` 都会前移一位、
   * 缩进按错行。括号不在这里处理 —— 占位符里的 `(` / `)` 不是 SQL 括号。
   */
  const skipSpan = (to: number) => {
    while (i < to) {
      if (sql[i] === '\n') { endLine(); i++; continue }
      if (lineStart) { depth.push(d); lineStart = false }
      i++
    }
  }

  while (i < n) {
    const c = sql[i]
    if (c === '\n') { endLine(); i++; continue }
    if (lineStart) { depth.push(d); lineStart = false }
    if (c === '-' && sql[i + 1] === '-') {
      const end = sql.indexOf('\n', i)
      const stop = end === -1 ? n : end
      mark(i, stop); i = stop; continue
    }
    if (c === '#') {
      const end = sql.indexOf('\n', i)
      const stop = end === -1 ? n : end
      mark(i, stop); i = stop; continue
    }
    if (c === '/' && sql[i + 1] === '*') {
      const end = sql.indexOf('*/', i + 2)
      if (end === -1) return { code, depth, error: tr('sqlFormat.unclosedComment') }
      mark(i, end + 2)
      i = end + 2
      if (sql[i] === '\n') { endLine(); i++ }
      continue
    }
    if (c === "'" || c === '"' || c === '`') {
      let j = i + 1
      let closed = false
      while (j < n) {
        if (sql[j] === '\\' && c === "'") { j += 2; continue }  // MySQL 反斜杠转义
        if (sql[j] === c) {
          if (sql[j + 1] === c) { j += 2; continue }              // 双写转义 '' / "" / ``
          j++
          closed = true
          break
        }
        j++
      }
      if (!closed) return { code, depth, error: tr('sqlFormat.unclosedQuote', { quote: c }) }
      mark(i, j); i = j; continue
    }
    // 模板变量引用：${...} 与 $${...}（后者从第二个 $ 起）整段标非代码区。
    // 放在引号 / 注释分支之后，引号里的 `${` 仍走上面的字面量分支。
    if (c === '$' && (sql[i + 1] === '{' || (sql[i + 1] === '$' && sql[i + 2] === '{'))) {
      const dollar = sql[i + 1] === '{' ? i : i + 1
      const end = placeholderEnd(sql, dollar)
      if (end === -1) return { code, depth, error: tr('sqlFormat.unclosedVar') }
      mark(dollar, end + 1)
      skipSpan(end + 1)
      continue
    }
    if (c === '(') { d++; i++; continue }
    if (c === ')') {
      d--
      if (d < 0) return { code, depth, error: tr('sqlFormat.unmatchedCloseParen') }
      i++
      continue
    }
    i++
  }
  if (lineStart) depth.push(d)
  if (d !== 0) return { code, depth, error: tr('sqlFormat.unbalancedParen') }
  return { code, depth, error: null }
}

/** 完整标识符的结束下标（含首字符）。 */
function identEnd(line: string, from: number): number {
  let j = from
  while (j < line.length && IDENT_CHAR.test(line[j])) j++
  return j
}

/** 一个代码词及其在原行中的位置。 */
interface Word {
  text: string
  upper: string
  start: number
  end: number
}

/**
 * 把一行切成「词 + 非词片段」序列（只收代码区里的词）。
 *
 * 为什么要词元序列而不是直接切字符串：顶行判定需要「词首 + 后续词」的信息
 * （`GROUP BY` 是一整个子句，`UNION ALL` 也是），切成词才能判断多词子句的边界；
 * 同时字面量/注释区的内容不参与切词（它们在 scan 里已标为非代码区）。
 */
function tokenize(line: string, offset: number, code: boolean[]): Word[] {
  const words: Word[] = []
  let k = 0
  while (k < line.length) {
    const isWord = IDENT_START.test(line[k]) && (k === 0 || !IDENT_CHAR.test(line[k - 1]))
    if (isWord && code[offset + k]) {
      const end = identEnd(line, k)
      const text = line.slice(k, end)
      words.push({ text, upper: text.toUpperCase(), start: k, end })
      k = end
      continue
    }
    k++
  }
  return words
}

/**
 * 格式化一条 SQL。结构不闭合时返回 `{ok:false}`，调用方**不要**写回任何内容。
 *
 * `keyword` 不传时用自带关键字表；传了以宿主（Monaco tokenizer）为准 ——
 * 见文件头「为什么必须剥掉字面量与注释再改」。
 */
export function formatSql(sql: string, keyword?: KeywordPredicate): SqlFormatOutcome {
  if (typeof sql !== 'string') return { ok: true, text: '' }
  if (!sql.trim()) return { ok: true, text: '' }
  const { code, depth, error } = scan(sql)
  if (error) return { ok: false, error }

  const lines = sql.split('\n')
  const out: string[] = []
  /** 行首在整串里的全局偏移（scan 按整串算过，掩码要靠它定位）。 */
  let base = 0

  /** 括号深度 → 缩进层级。子句顶行时按「当前深度 + 1」缩进其内容。 */
  const padOf = (level: number) => INDENT_UNIT.repeat(Math.max(0, level))

  /**
   * 当前行内「列 col 处的括号深度」= 行首深度 + 该列之前净开的括号数。
   *
   * 为什么不能只用 depth[ln]（行首深度）：子查询的子句出现在**行中间**
   * （`where id in (select ...)` 的 select），拿行首深度会让它按外层缩进。
   */
  const depthAt = (col: number, lineDepth: number, lineBase: number, raw: string) => {
    let d = lineDepth
    for (let k = 0; k < col && k < raw.length; k++) {
      if (!code[lineBase + k]) continue
      if (raw[k] === '(') d++
      else if (raw[k] === ')') d--
    }
    return Math.max(0, d)
  }

  /**
   * 当前「语句片段」的起始括号深度 —— 顶行子句本身按它缩进，其内容再 +1。
   * 括号闭合回到更浅的深度时基准要跟着回退，否则子查询里的 FROM
   * 会按外层深度缩进（错位）。
   */
  let clauseDepth = depth[0] ?? 0
  /**
   * 是否已经输出过顶行子句。决定「没有子句的行」要不要 +1：
   * +1 的含义是「我是某个子句的内容」。语句开头的独立行（裸 `;`、
   * 前导括号行）不属于任何子句，就不该 +1。
   */
  let hasClause = false

  for (let ln = 0; ln < lines.length; ln++) {
    const raw = lines[ln]
    const lineDepth = depth[ln] ?? 0
    const lineBase = base
    base += raw.length + 1

    if (!raw.trim()) {
      out.push('')
      continue
    }

    const words = tokenize(raw, lineBase, code)
    if (!words.length) {
      // 整行没有可切分的词：纯数字、纯符号（`1` / `)` / `,`）或整行注释。
      // 原样保留，只算缩进 —— 层级算法与下面的顶行分支**必须一致**，
      // 否则 `select (\n1\n)` 的 `1` 会因为走了这条分支而缩进错一级。
      const trimmed = raw.trim()
      const closesParen = trimmed.startsWith(')')
      const level = hasClause ? lineDepth + (closesParen ? 0 : 1) : lineDepth
      out.push(padOf(level) + trimmed)
      continue
    }

    // ---- 找出这一行里的顶行子句（可能有多个：`select a from t` 有两个）----
    // 每个记「该子句头的起止列」，多词子句（GROUP BY / UNION ALL）取到次词末。
    const clauses: { from: number; to: number; level: number }[] = []

    for (let wi = 0; wi < words.length; wi++) {
      const w = words[wi]
      // JOIN 的限定词（INNER/LEFT/RIGHT/FULL/CROSS）自身不是子句头 ——
      // 真正的子句头是它后面那个 JOIN，两者要作为一个整体顶行。
      // 这里先把限定词跳到 JOIN 那一词，让下面按 JOIN 统一处理。
      const lead = JOIN_QUALIFIERS.get(w.upper)
      if (lead) {
        const jw = words[wi + 1]
        if (jw && jw.upper === lead && !(jw.start > 0 && raw[jw.start - 1] === '.')) {
          wi++
          clauses.push({ from: w.start, to: jw.end, level: depthAt(w.start, lineDepth, lineBase, raw) })
        }
        continue
      }
      if (!TOP_LEVEL.has(w.upper)) continue
      // ON 跟在 JOIN 的表名之后，同行即可（Navicat 不把 ON 单独拆行）。
      if (w.upper === 'ON') continue
      // 限定名里的子句同名词不是子句：`t.left`、`a.join`。
      // 词首紧跟 `.` 即命中（tokenizer 已保证 w.start 是完整词的起点，
      // 所以 `from_date` 不会被切开，它整体是一个非子句词）。
      if (w.start > 0 && raw[w.start - 1] === '.') continue

      // 多词子句整体顶行：GROUP BY / ORDER BY / UNION ALL 的次词跟着走，
      // 不能被甩到下一行变成两个子句。
      const pairNext = TOP_LEVEL_PAIRS[w.upper]
      const nextIsPair = !!pairNext && words[wi + 1]?.upper === pairNext
        && !(words[wi + 1].start > 0 && raw[words[wi + 1].start - 1] === '.')

      clauses.push({
        from: w.start,
        to: nextIsPair ? words[wi + 1].end : w.end,
        level: depthAt(w.start, lineDepth, lineBase, raw),
      })
      if (nextIsPair) wi++
    }

    /**
     * 取一段文本并大写其中的代码区词。
     *
     * `from`/`to` 是该段在 **raw 内**的列号。谓词（Monaco tokenizer）收到的是
     * **整行偏移**（与旧实现一致）。词的列号一律用 raw 内的**绝对**列号，
     * 段内相对位置靠减 `shift` 得到 —— 早期一版拿 `words[0].start` 当基准，
     * 段首不是词（`.`、`,`）时整体错位，输出被撕成逐词换行。
     */
    const emit = (from: number, to: number) => {
      const seg = raw.slice(from, to)
      const lead = seg.length - seg.trimStart().length
      const trimmed = seg.trim()
      if (!trimmed) return ''
      const shift = from + lead
      const inner = words.filter(w => w.start >= shift && w.end <= to)
      if (!inner.length) return trimmed
      let out = ''
      let cursor = 0
      for (const w of inner) {
        const rel = w.start - shift
        const relEnd = w.end - shift
        if (rel < cursor || relEnd > trimmed.length) continue
        out += trimmed.slice(cursor, rel)
        const isKw = keyword ? keyword(ln, w.start) : KEYWORDS.has(w.upper)
        out += isKw ? w.upper : trimmed.slice(rel, relEnd)
        cursor = relEnd
      }
      return out + trimmed.slice(cursor)
    }

    /**
     * 内容行：按 INLINE_CLAUSE（AND / OR）再拆一次，各自缩进成行。
     *
     * `WHERE a AND b OR c` 拆成三行，与 Navicat 一致。ON 不在其中 ——
     * 它跟 JOIN 的表名同行。
     */
    const emitContent = (from: number, to: number, level: number) => {
      const seg = raw.slice(from, to)
      const shift = from + (seg.length - seg.trimStart().length)
      const inner = words.filter(w => w.start >= shift && w.end <= to)
      const cuts: number[] = []
      for (let k = 1; k < inner.length; k++) {
        const w = inner[k]
        // 段首那个词不是 AND/OR（否则说明这段本来就是从 AND 开始的续行）
        if (INLINE_CLAUSE.has(w.upper) && w.start > 0 && raw[w.start - 1] !== '.') {
          cuts.push(w.start)
        }
      }
      if (!cuts.length) {
        const s = emit(from, to)
        return s ? [padOf(level) + s] : []
      }
      const rows: string[] = []
      let c = from
      for (const b of cuts) {
        const s = emit(c, b)
        if (s) rows.push(padOf(level) + s)
        c = b
      }
      const tailS = emit(c, to)
      if (tailS) rows.push(padOf(level) + tailS)
      return rows
    }

    /**
     * 「内容段」的缩进层级。
     *
     * 通常是 clauseDepth + 1（内容比它所属的子句头深一级）；
     * 但以 `)` 开头的段例外 —— 它在关闭括号，要**回退**到所闭合的那一层，
     * 否则 `) e where f = 1` 这种「闭括号 + 别名 + 下一个子句」的行会被缩进得
     * 比它闭合的括号还深，破坏幂等（第二遍就回不去了）。
     */
    const contentLevel = (from: number) => (
      raw.slice(from).trimStart().startsWith(')')
        ? depthAt(from, lineDepth, lineBase, raw)
        : clauseDepth + 1
    )

    if (!clauses.length) {
      // 没有顶行子句：这一行属于当前片段的内容。
      // 层级 = 行首括号深度 +1（内容比它所属的子句头深一级）；
      // 以右括号开头的行例外 —— 它要回到所闭合的那一层（不 +1）。
      const closesParen = raw.trimStart().startsWith(')')
      const level = hasClause ? lineDepth + (closesParen ? 0 : 1) : lineDepth
      out.push(...emitContent(0, raw.length, level))
      continue
    }

    // ---- 有顶行子句：拆成「子句顶行 + 内容缩进一行」----
    // 第一个子句之前的内容（正常 SQL 里几乎没有），以及子句之间的内容，
    // 各自作为上一子句的缩进内容输出。
    let cursor = 0
    for (const c of clauses) {
      if (c.from > cursor) {
        // 两个子句之间的内容：归给上一个子句
        out.push(...emitContent(cursor, c.from, contentLevel(cursor)))
      }
      out.push(padOf(c.level) + emit(c.from, c.to))
      clauseDepth = c.level
      hasClause = true
      cursor = c.to
    }

    // 最后一个子句的残余内容（字段列表 / 条件 / LIMIT 值）
    out.push(...emitContent(cursor, raw.length, contentLevel(cursor)))
  }

  return { ok: true, text: out.join('\n') }
}
