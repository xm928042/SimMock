/**
 * SQL 格式化用的 Monaco 关键字判定（宿主的「更准」那条腿）。
 *
 * ### 为什么单独一个文件
 * `sqlFormat.ts` 必须能被 node 的类型剥离直接跑断言（`npm test` 里的
 * `sql-format.test.mts`），所以它**不许** import monaco —— monaco 只能在
 * 浏览器里跑，node 一 import 就炸。本文件是唯一碰 monaco 的地方，
 * 且只在**点格式化时**动态 import，不进首屏。
 *
 * ### 为什么用 `editor.tokenize` 而不是 `model.getLineTokens`
 * 后者是 `IMonacoModel` 上的方法，不在 `editor.api` 的公开类型面里
 * （`vue-tsc --noEmit` 会报 TS2339，见本文件第一次实现的教训）；而且它需要
 * 造一个离屏 model 再 dispose —— 同内容 createModel 会**复用同一个实例**，
 * 并发两次格式化会互相改内容。
 * `editor.tokenize(text, 'sql')` 直接吃文本、内部自己串行状态
 * （`standaloneEditor.js:315` 起：逐行 `tokenize(line, true, state)` 并把
 * `endState` 传给下一行），返回 `Token[][]`，无 model、无 dispose、无并发问题。
 *
 * ### 为什么用它是「更准」而不是「唯一能对」
 * `sqlFormat` 自带的扫描器已经把字面量/注释标出来了，缺 tokenizer 时它照样对；
 * tokenizer 的增量价值是**关键字表更全**（方言词、`distinct` 之类）。
 *
 * ### 失败一律降级，不抛
 * 拿不到 tokenizer 就返回 null，调用方改用自带表。格式化是纯文本变换，
 * 不能因为一个可选增强项加载失败就让「✎格式化」按钮变红。
 *
 * ### ★「import 完成」不等于「tokenizer 就绪」——必须等并验（2026-09-29 实证）
 * `registerLanguage`（`basic-languages/_.contribution.js`）注册的是**异步**的
 * token provider factory：`create: async () => (await lazyLanguageLoader.load()).language`。
 * 所以 `await import(sql.contribution)` 返回的那一刻，`sql` 语言**已在列表里**
 * （`getLanguages()` 能看到），但它的 tokenizer 还在懒加载中。
 *
 * 此时调 `tokenize()` 会走 `standaloneEditor.js:304` 的 `nullTokenize` 兜底：
 * 每行返回一个 `type: ''` 的整行 token。**实测（headless Chromium，5173）**：
 * ```
 * import 完立刻 tokenize  -> [{offset:0, type:''}]           ← 退化
 * 等 300ms 再 tokenize    -> keyword.sql / white.sql / ...   ← 正常
 * ```
 * 后果不是报错而是**静默失效**：`isKeywordToken('')` 恒 false ⇒ 谓词对每一列都答
 * 「不是关键字」⇒ `formatSql` **一个字都不改**。而宿主拿到的是一个**非 null** 的
 * 谓词，于是连自带表那条降级腿都走不到 —— ✎ 按钮点了跟没点一样，
 * 且没有任何报错（实测：单行小写 `select id from users` 格式化后原样不变）。
 *
 * 所以这里做两件事，缺一不可：
 *  1. **轮询等就绪**（有预算上限，不无限等）；超时返回 null 走自带表。
 *  2. **验退化**：即便轮询到了，若 token 流仍是「整行一个空 type token」，
 *     同样判为不可用 —— 宁可少一条增强腿，也不能给出一条「恒答 false」的死腿。
 *
 * 判据是两个纯函数（都不 import monaco，故可被 node 的 `.mts` 断言直接跑）：
 *  - `isUsableTokenStream(line)`：**单行**能不能当关键字判据用
 *  - `isDegradedTokenDocument(lines)`：**整份**是不是退化流（空行不参与，
 *    理由见该函数注释 —— 这是 2026-09-29 修掉的真实缺陷）
 * 两条都由 `sql-format.test.mts` 的第 7 组钉住。
 */
import type * as MonacoType from 'monaco-editor/esm/vs/editor/editor.api'
import type { KeywordPredicate } from './sqlFormat'

/** `monaco.editor.tokenize` 的返回类型（`editor.api` 上是 `Token[][]`）。 */
type Token = { offset: number; type: string }

/** token 的 type 是否属于 keyword 族（`keyword` / `keyword.sql` / `keyword.control.sql`）。 */
function isKeywordToken(type: string): boolean {
  return type === 'keyword' || type.startsWith('keyword.')
}

/**
 * 这份 token 流能不能当关键字判据用。
 *
 * **必须验的理由**（见文件头「★」段）：tokenizer 没就绪时 `tokenize()` 走
 * `nullTokenize` 兜底，每行给**一个** `type: ''` 的整行 token。那条流不是
 * 「没有关键字」，而是「判定器坏了」——两者对调用方长得一模一样，
 * 区别只有「整行一个 token」这个形态特征。
 *
 * 判据（任一不满足即不可用）：
 *  - 该行至少被切成 2 个 token —— 退化流整行只有 1 个
 *  - 至少有一个 token 的 type 非空 —— 全空说明判定器整体失灵
 *
 * 取任意一行的 token 作样本即可：退化是**逐行**的（`nullTokenize` 对每行都
 * 只吐一个整行 token），一行判不出就说明这份流整体不可信。
 *
 * 纯函数、不 import monaco，故可被 node 的 `.mts` 断言直接跑。
 */
export function isUsableTokenStream(
  lineTokens: readonly { offset: number; type: string }[] | null | undefined,
): boolean {
  if (!Array.isArray(lineTokens) || lineTokens.length === 0) return false
  // 退化流：整行被一个 type:'' 的 token 吃掉（nullTokenize 兜底）
  if (lineTokens.length < 2) return false
  // 至少要有一个**认得出**的 token，否则「keyword 族」判定无从谈起
  return lineTokens.some((t) => typeof t?.type === 'string' && t.type !== '')
}

/**
 * 整份 `Token[][]` 是不是退化流（不可用作关键字判据）。
 *
 * 判据：**有内容的行**里有任何一行退化 ⇒ 整份不可信（退化是逐行的，
 * `nullTokenize` 对每行都只吐一个整行 token）。
 *
 * ★ 空行不参与判定（2026-09-29 修正的真实缺陷）
 * 上面 `isUsableTokenStream([])` 判 false 是**对的** —— 作为单行判据，
 * 「没切出 token」确实说明判定器没干活。但把它直接铺到整份文档上就是错的：
 *  - `monarchLexer.js:717` 对**空行一个 token 都不发** ⇒ 空行恒为 `[]`
 *  - `standaloneEditor.js:319` 的 `splitLines` 是裸 `split(/\r\n|\r|\n/)`
 *    ⇒ 尾随换行、子句间空行都会产出**空元素**
 * 实测（对着 monaco 源码在 node 里复现同一形态）：
 * ```
 * "select id\nfrom users"    usable=[true, true]    => 整份可用? true
 * "select id\n\nfrom users"  usable=[true, false, true] => 整份可用? false  ← 误判
 * "select id from users\n"   usable=[true, false]   => 整份可用? false  ← 误判
 * ```
 * 后果不是「保守降级」而是**必然降级**：几乎所有手写多行 SQL 都会踩中，
 * 每次点 ✎ 空烧满 600ms 轮询预算（7 × 100ms）后才永久退回自带表 ——
 * 增强腿等于不存在，还每次白等 0.6s。
 *
 * 所以这一层必须**单独**判：空行既不是退化证据，也不需要被修好。
 * 纯函数、不 import monaco，故可被 node 的 `.mts` 断言直接跑。
 */
export function isDegradedTokenDocument(
  lines: readonly (readonly { offset: number; type: string }[])[] | null | undefined,
): boolean {
  if (!Array.isArray(lines)) return true
  return lines.some((t) => Array.isArray(t) && t.length > 0 && !isUsableTokenStream(t))
}

/**
 * 等 tokenizer 就绪的轮询预算：7 次 × 100ms ≈ 最多 0.6s（第 1 次不等），
 * 之后返回 null 走自带表。给 0.6s 是因为实测冷启动第 2 次（~100ms）就好，
 * 预算是「万一更慢」的兜底而不是常态耗时 —— 超时的代价只是少一条增强腿。
 */
const READY_POLL_TIMES = 7
const READY_POLL_INTERVAL_MS = 100
const sleep = (ms: number) => new Promise<void>((r) => setTimeout(r, ms))

/**
 * 为**这一段** SQL 建一个 Monaco 关键字判定。
 *
 * 判据：`tokenize` 返回的 `Token` 只有 `offset`（行内列号）与 `type`，
 * 覆盖整行。所以「某个列号是不是关键字」= 找到最后一个 `offset <= col`
 * 的 token 看它的 type —— 这与 `sqlFormat` 的入参口径（0 基列号）一致。
 *
 * **必须等就绪并验退化**（见文件头「★」段）：`import` 完成时 tokenizer 还在
 * 懒加载，此刻 tokenize 给的是退化流，用它造的谓词恒答 false，
 * ✎ 格式化会**静默失效**。等不到就返回 null，交给 `sqlFormat` 自带表。
 */
export async function loadSqlKeywordSource(sql: string): Promise<KeywordPredicate | null> {
  let monaco: typeof MonacoType
  try {
    monaco = await import('monaco-editor/esm/vs/editor/editor.api')
    // 内置 sql 语言挂在 basic-languages 的 sql.contribution 上；editor.api
    // 本身不含任何 language contrib（TemplateEditor 的注释里记着这条）。
    await import('monaco-editor/esm/vs/basic-languages/sql/sql.contribution')
  } catch {
    // monaco 加载失败（chunk 404 / 环境不支持）→ 降级到 sqlFormat 自带表
    return null
  }

  let lines: Token[][] | null = null
  for (let i = 0; i < READY_POLL_TIMES; i++) {
    if (i > 0) await sleep(READY_POLL_INTERVAL_MS)
    const got = monaco.editor.tokenize(sql, 'sql')
    if (isDegradedTokenDocument(got)) continue
    lines = got
    break
  }
  if (!lines) return null   // 等不到就绪 → 自带表（宁可不加这条增强腿）

  return (line, col) => {
    const tokens = lines![line]
    if (!tokens) return false
    // 逐个回溯找覆盖 col 的那个 token（行内 token 少，线性扫比二分更省事）
    for (let i = tokens.length - 1; i >= 0; i--) {
      const t = tokens[i]
      if (t.offset <= col) return isKeywordToken(t.type)
    }
    return false
  }
}
