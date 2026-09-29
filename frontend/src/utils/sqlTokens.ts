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
 */
import type * as MonacoType from 'monaco-editor/esm/vs/editor/editor.api'
import type { KeywordPredicate } from './sqlFormat'

/** token 的 type 是否属于 keyword 族（`keyword` / `keyword.sql` / `keyword.control.sql`）。 */
function isKeywordToken(type: string): boolean {
  return type === 'keyword' || type.startsWith('keyword.')
}

/**
 * 为**这一段** SQL 建一个 Monaco 关键字判定。
 *
 * 判据：`tokenize` 返回的 `Token` 只有 `offset`（行内列号）与 `type`，
 * 覆盖整行。所以「某个列号是不是关键字」= 找到最后一个 `offset <= col`
 * 的 token 看它的 type —— 这与 `sqlFormat` 的入参口径（0 基列号）一致。
 */
export async function loadSqlKeywordSource(sql: string): Promise<KeywordPredicate | null> {
  try {
    const monaco: typeof MonacoType = await import('monaco-editor/esm/vs/editor/editor.api')
    // 内置 sql 语言挂在 basic-languages 的 sql.contribution 上；editor.api
    // 本身不含任何 language contrib（TemplateEditor 的注释里记着这条）。
    await import('monaco-editor/esm/vs/basic-languages/sql/sql.contribution')
    const lines = monaco.editor.tokenize(sql, 'sql')
    return (line, col) => {
      const tokens = lines[line]
      if (!tokens) return false
      // 逐个回溯找覆盖 col 的那个 token（行内 token 少，线性扫比二分更省事）
      for (let i = tokens.length - 1; i >= 0; i--) {
        const t = tokens[i]
        if (t.offset <= col) return isKeywordToken(t.type)
      }
      return false
    }
  } catch {
    // monaco 加载失败（chunk 404 / 环境不支持）→ 降级到 sqlFormat 自带表
    return null
  }
}
