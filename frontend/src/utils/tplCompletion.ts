/**
 * 模板编辑器补全的**纯逻辑层**——不 import monaco、不 import api。
 *
 * 为什么必须抽出来：补全的判据（光标是否在 `${}` 内、是否该弹变量名、该替换
 * 哪一段）全是字符串运算，而 monaco 的 provider 注册 / Range / 编辑器实例都是
 * 副作用。混在一个 SFC 里就只能靠浏览器手测——本仓没有 jsdom、没有
 * @vue/test-utils，`scripts/*.test.mts` 的既有打法也碰不到 monaco 运行时。
 * 于是这一层独立成文件，判据由 node 单测守住，SFC 只做薄适配。
 */

/** 一条全局变量的补全元数据。**刻意不带 value**：变量常存 token/口令，
 *  列表页默认就是掩码口径（ProjectVarsView 头部约定），补全浮层更不该显示。 */
export interface BankVarMeta {
  name: string
  description?: string | null
  source?: string | null
}

/** 纯区间（不依赖 monaco.Range，适配层再转）。 */
export interface PlainRange {
  startLineNumber: number
  startColumn: number
  endLineNumber: number
  endColumn: number
}

export type SeedKind = 'Function' | 'Field' | 'Variable'

/** 一条补全种子。字段与 monaco CompletionItem 同名同义，适配层只做透传 + 补 range。 */
export interface CompletionSeed {
  label: string
  kind: SeedKind
  insertText: string
  detail?: string
  documentation?: string
  filterText?: string
  sortText?: string
}

/** `vars.global.` 字面前缀。后端口径见 `routers/mock.py::_load_project_vars`（按 project_id 全量读 bank_variables）：
 * `vars.global` 是它装载结果的迁移后规范名，`vars.project` 是 deprecated 别名，两者同值（2026-10-12 落地）。 */
export const GLOBAL_VAR_PREFIX = 'vars.global.'

export type VarsMatch =
  | { level: 'namespace'; typed: string }
  | { level: 'members'; typed: string }

/**
 * 取 `${` 之后到光标这段文本的**末尾 token**（可能带点）及其起始下标。
 * 与 TemplateEditor 里 request. 分支取词的正则同源，保证两条分支口径一致。
 * 下标用于排除「属性访问」：`json_parse(b).vars` 的末尾 token 也是 `vars`，
 * 但它取的是某个对象的 vars 属性，不是 vars 命名空间。
 */
function trailingTokenAt(inner: string): { token: string; start: number } {
  const m = /([a-zA-Z_][a-zA-Z0-9_.]*)$/.exec(inner)
  return m ? { token: m[1], start: m.index } : { token: '', start: -1 }
}

/** 标识符片段（可能为空串）。出现空格/引号/运算符即算「表达式已往下走」。 */
function isIdentFragment(s: string): boolean {
  return s === '' || /^[a-zA-Z0-9_]*$/.test(s)
}

/**
 * `vars.` 家族的分支判定。
 *
 * - `vars` / `vars.` / `vars.g` / `vars.global` → **namespace** 级：提示 `global`
 * - `vars.global.` / `vars.global.au` → **members** 级：提示变量名
 * - 其它（`myvars.` / `varsx` / 含空格运算符）→ null，交回通用分支
 *
 * 为什么 `vars.global`（无点）算 namespace 而不是 members：此刻用户还没打点，
 * 若直接给变量名，选中后会插入成 `vars.globalauth_token`。
 */
export function matchVarsPrefix(inner: string): VarsMatch | null {
  const { token, start } = trailingTokenAt(inner)
  // 必须是独立的 vars 标识符：后面跟点或直接结束
  if (!/^vars(\.|$)/.test(token)) return null
  // 且前面不能是点：`json_parse(b).vars` 是属性访问，不是命名空间
  if (start > 0 && inner[start - 1] === '.') return null

  const rest = token.slice(4) // 去掉 'vars'

  // 已深入到 global 之后
  if (rest.startsWith('.global')) {
    const tail = rest.slice(7) // 去掉 '.global'
    if (tail === '') {
      // 'vars.global' —— 还没打点，仍是命名空间级
      return { level: 'namespace', typed: 'global' }
    }
    if (tail[0] !== '.') {
      // 'vars.globalX' —— 还在打命名空间。typed 必须是 `vars.` 之后的**整个**片段
      // （即 rest.slice(1)），不能只给 tail：那会把 'globalX' 截成 'X'，
      // 与下面命名空间那一支的口径不一致（那边给的就是整个片段）。
      return { level: 'namespace', typed: rest.slice(1) }
    }
    const typed = tail.slice(1) // 'vars.global.au' → 'au'
    if (!isIdentFragment(typed)) return null
    return { level: 'members', typed }
  }

  // 命名空间级：'vars' / 'vars.' / 'vars.g' / 'vars.gl'
  const typed = rest.startsWith('.') ? rest.slice(1) : rest
  if (!isIdentFragment(typed)) return null
  return { level: 'namespace', typed }
}

/**
 * namespace 级的种子：提示 `global`。
 *
 * `token === 'vars'` 时 insertText 必须自带点：此时光标紧跟在 `vars` 之后，
 * 区间是零宽的，插 `global` 会得到 `varsglobal`。
 */
export function buildVarsNamespaceSeeds(token: string): CompletionSeed[] {
  return [
    {
      label: 'global',
      kind: 'Field',
      insertText: token === 'vars' ? '.global' : 'global',
      detail: '全局变量 dict（数据银行 → 全局变量）',
      documentation: '本项目的数据银行全局变量。变量名由 `^[a-zA-Z_][a-zA-Z0-9_]*$` 约束。',
      filterText: 'global',
    },
  ]
}

/**
 * members 级的种子：由变量元数据造补全项。
 *
 * `filterText` 用全名而非 typed：monaco 的默认过滤是对「光标处单词」做前缀
 * 匹配，而我们算的区间只覆盖 typed 那一段，两者口径不一致时会出现「列表空了」。
 * 显式给 filterText 让匹配锚在全名上，typed 只当过滤条件。
 *
 * `sortText` 让「手动维护的」排在「接口写回的」前面：写回项是 mock 请求链路的
 * 运行时副产品，用户真正想引用的多是手动建的那批。**所以必须真的按 sortText
 * 排序**——sortText 只是给 monaco 的排序键，不排就等于没写，列表顺序会退化成
 * 后端返回顺序。
 */
export function buildGlobalVarSeeds(vars: BankVarMeta[], typed: string): CompletionSeed[] {
  const out: CompletionSeed[] = []
  for (const v of vars) {
    if (typed && !v.name.startsWith(typed)) continue
    const desc = v.description?.trim()
    out.push({
      label: v.name,
      kind: 'Variable',
      insertText: v.name,
      detail: desc || (v.source === '自动写入' ? '全局变量（来自接口写回）' : '全局变量'),
      documentation: desc || undefined,
      filterText: v.name,
      sortText: `${v.source === '自动写入' ? '1' : '0'}_${v.name}`,
    })
  }
  out.sort((a, b) => {
    const x = a.sortText ?? ''
    const y = b.sortText ?? ''
    return x < y ? -1 : x > y ? 1 : 0
  })
  return out
}

/**
 * 算「替换 typed 那段」的区间。
 *
 * monaco 列 1-based：光标在第 C 列时，前 L 个字符占 [C-L, C-1] 列，
 * 所以区间是 [C-L, C]。空 typed 得零宽区间（纯插入）。
 */
export function typedReplaceRange(
  lineNumber: number,
  column: number,
  typed: string,
): PlainRange {
  const startColumn = Math.max(1, column - typed.length)
  return {
    startLineNumber: lineNumber,
    startColumn,
    endLineNumber: lineNumber,
    endColumn: column,
  }
}
