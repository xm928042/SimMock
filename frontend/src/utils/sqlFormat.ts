/**
 * SQL 格式化（纯前端文本变换，不调后端）。
 *
 * ============================ 改这个文件后必须重跑 ============================
 *   cd frontend && node --experimental-strip-types scripts/sql-format.test.mts
 *   # 或整组一起跑（CI 的 `npm test` 跑的就是这条）：
 *   cd frontend && npm test
 * 预期末行「N 条断言全部通过」，退出码 0。红了先判断是实现错还是断言错
 * ——**不要改断言去迁就实现**。
 * ===========================================================================
 *
 * ### 做什么
 * 关键字大写 + 按括号层级缩进。**不引 SQL parser**（YAGNI，引了也不准）。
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
 * 宿主（BankOpDialog）还会传 Monaco `sql` tokenizer 的判定做二次确认 ——
 * 那是「更准」，不是「唯一能对」：没有它本模块也必须是对的，否则一次
 * Monaco 动态 import 失败就会让格式化退化成「改坏 SQL」，而用户看不出差别。
 *
 * ### 「失败不动内容」是可达判据，不是空承诺
 * 判据只有一条：**括号或引号未闭合**。结构坏了的时候任何重排都可能把 SQL
 * 改成另一条语句，此时正确行为是**一个字都不动**并报错。
 * 结构可判定，就不需要「纯正则几乎永不失败」那种空保证（规格初版那句是空话，已修）。
 */

/** SQL 关键字（大小写无关比较；产出统一大写）。够用即止，不是全量关键字表。 */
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
      if (end === -1) return { code, depth, error: '块注释未闭合（缺少 */），已保留原文不动' }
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
      if (!closed) return { code, depth, error: `引号未闭合（${c} 没有配对），已保留原文不动` }
      mark(i, j); i = j; continue
    }
    if (c === '(') { d++; i++; continue }
    if (c === ')') {
      d--
      if (d < 0) return { code, depth, error: '括号未闭合：出现了没有配对的右括号 )，已保留原文不动' }
      i++
      continue
    }
    i++
  }
  if (lineStart) depth.push(d)
  if (d !== 0) return { code, depth, error: '括号未闭合：左括号多于右括号，已保留原文不动' }
  return { code, depth, error: null }
}

/** 完整标识符的结束下标（含首字符）。 */
function identEnd(line: string, from: number): number {
  let j = from
  while (j < line.length && IDENT_CHAR.test(line[j])) j++
  return j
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
  let base = 0
  for (let ln = 0; ln < lines.length; ln++) {
    const raw = lines[ln]
    const trimmed = raw.trim()
    if (!trimmed) {
      out.push('')
      base += raw.length + 1
      continue
    }
    // 缩进 = 行首括号深度；**以右括号开头的行回退一级**（否则闭括号会挂在里层，
    // 视觉上比常见的 SQL 排版多两格）。行的第一个字符是字面量引号时不会误判。
    const pad = INDENT_UNIT.repeat(
      Math.max(0, (depth[ln] ?? 0) - (trimmed.startsWith(')') ? 1 : 0)),
    )
    let body = ''
    let k = 0
    while (k < raw.length) {
      const isWord = IDENT_START.test(raw[k])
        && (k === 0 || !IDENT_CHAR.test(raw[k - 1]))
      if (isWord && code[base + k]) {
        const end = identEnd(raw, k)
        const word = raw.slice(k, end)
        const isKw = keyword ? keyword(ln, k) : KEYWORDS.has(word.toUpperCase())
        body += isKw ? word.toUpperCase() : word
        k = end
        continue
      }
      body += raw[k]
      k++
    }
    // 行首行尾空白一律规整（用户自己敲的缩进由括号深度重新算）
    out.push(pad + body.trim())
    base += raw.length + 1
  }
  return { ok: true, text: out.join('\n') }
}
