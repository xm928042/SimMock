/**
 * 操作编辑弹窗的「变量表」↔ `capture_rules` 双向映射（纯函数，可单测）。
 *
 * ============================ 改这个文件后必须重跑 ============================
 *   cd frontend && node --experimental-strip-types scripts/op-capture-rules.test.mts
 *   # 或整组一起跑（CI 的 `npm test` 跑的就是这条）：
 *   cd frontend && npm test
 * ===========================================================================
 *
 * ### 为什么必须独立成文件（而不是留在 BankOpDialog 里）
 * 2026-09-29 加可选 `regex` 时，弹窗里的 `fillForm` 是**逐字段手抄**
 * （`{var, path, scope}`），`onSaveOp` 同理。两处都没加 `regex` →
 * **编辑任一已有操作再保存，所有正则规则静默消失**，且没有任何报错：
 * 规则还在库里（前端根本没把它们发回去，等于用空数组整体覆盖）。
 * 这个缺陷在 UI 上完全不可见 —— 只有把往返写成纯函数 + 断言才钉得住。
 *
 * ### 两条方向的口径
 * - `toFormCaptureRules`：后端 → 表单行。`scope==='global'` 置 `global: true`
 *   （不勾即 interface，见 `buildCaptureRules`）；**`regex` 原样带过来**。
 * - `buildCaptureRules`：表单行 → 后端。按 `global` 布尔定 scope、校验裸名、丢空行。
 *
 * ⚠️ 2026-10-14（与后端 `schemas/bank.py::CaptureRule.scope` 同步）：scope 的两个
 * 值从 `'bank' | 'project'` 硬切成 `'interface' | 'global'`，**无别名**。两处都要改：
 * 写方向（`scope: isProject ? 'global' : 'interface'`）与**读方向**
 * （`global: r.scope === 'global'`）。只改写方向的话，已存 global 规则打开时复选框
 * 会变成**未勾选**，用户「打开再保存」就把 global **静默降级成 interface** ——
 * 界面上零报错，变量却从此不再跨接口共享。
 *
 * ### 2026-10-12：作用域从「`global.` 前缀」改为「复选框」
 * 老口径靠手输前缀表达"写回全局"，实测读不出来：模板手册里到处是
 * `${vars.global.x}`，用户顺手下抄成 `vars.global.latest_user_id`，被
 * `VAR_NAME_RE` 打回，而报错只说"字母开头，仅字母数字下划线"——既不告诉用户
 * 正确写法，也不说 `vars.global.` 是引用形态。于是换成独立布尔字段 + 复选框。
 * 前缀那套**仍然认**（见 `buildCaptureRules` 的自愈分支）：改造前存下的规则
 * 和手输习惯都不该让人改一遍才能保存。
 */

import { i18n } from '../locales/index.ts'

/** 目录取值：调用时取，切语言后立即生效。 */
const tr = (key: string, named?: Record<string, unknown>): string =>
  i18n.global.t(key, named ?? {}) as string

/** 变量名后端约束：与后端 `_VAR_NAME_PATTERN`（`schemas/bank.py`）逐字一致。 */
const VAR_NAME_RE = /^[a-zA-Z_][a-zA-Z0-9_]*$/

/**
 * 表单里的「全局」前缀。**2026-10-12 起只用于兼容**：作用域的正主是
 * `FormCaptureRule.global` 布尔（复选框），此前缀仅在手输老写法时被识别并自愈。
 */
export const GLOBAL_PREFIX = 'global.'

/**
 * 表单里的「接口级」前缀。与 `GLOBAL_PREFIX` 对称，同样**只用于兼容**并给出指路：
 * 用户从模板手册顺手抄下 `${vars.interface.token}` 时会带着它。
 */
export const INTERFACE_PREFIX = 'interface.'

/** 表单里的一行变量（比后端多两个纯前端的展示态字段）。 */
export interface FormCaptureRule {
  /** 用户看到的名字：**裸名**（不含 `global.` 前缀，也不含 `vars.global.`） */
  var: string
  /**
   * JSONPath。**可空**（2026-09-30 起，规格 §2.1）：与 `regex` 至少填一个。
   * 两者都空的行在 `buildCaptureRules` 里被丢掉（多半是没填完的新行）。
   */
  path: string
  /** 可选子串捕获；空串 = 纯 JSONPath（与后端 `regex: null` 等价） */
  regex: string
  /** true = 写回全局（scope=global）；false/缺省 = 接口级（scope=interface，本接口可见） */
  global?: boolean
  scope?: 'interface' | 'global'
}

export type BuildCaptureOutcome =
  | { ok: true; rules: { var: string; path?: string; regex?: string; scope: 'interface' | 'global' }[] }
  | { ok: false; error: string }

/** 后端 → 表单行。`capture_rules` 缺失/非数组时按空表处理（脏数据不炸）。 */
export function toFormCaptureRules(
  rules: { var: string; path?: string | null; scope?: 'interface' | 'global'; regex?: string | null }[] | null | undefined,
): FormCaptureRule[] {
  if (!Array.isArray(rules)) return []
  return rules.map((r) => ({
    // 展开：后端将来加的字段自动带过来（显式手抄漏字段就是本文件头那个缺陷）
    ...r,
    // 2026-10-12：作用域落在独立布尔上，`var` 保持**裸名**。老口径在这里拼
    // `global.` 前缀，于是变量名输入框里出现一个点——那正是 `VAR_NAME_RE`
    // 会拒、而用户从模板里顺手下抄就会填出来的东西。布尔字段没这个坑。
    // ⚠️ 读方向**承重**：判 'global'（不是旧字面量 'project'）。写错这一处不会报任何错，
    // 只会让已存 global 规则回显成「未勾选」→ 用户打开再保存就静默降级成 interface。
    global: r.scope === 'global',
    var: r.var,
    // null → ''：表单里空串表示「不填」，提交时再还原成不传。
    // 2026-09-30：后端 `path` 已变**可选**（只填正则的规则库里就是 null），
    // 不归一的话 el-input 会拿到 null（显示空白但 v-model 写回 null，
    // `buildCaptureRules` 之外的任何读 `r.path` 的地方都要多判一次 null）。
    path: r.path ?? '',
    regex: r.regex || '',
  }))
}

/**
 * 表单行 → 后端。丢弃不完整的行（变量名为空，或**路径与正则都空**）——那多半是
 * 用户刚点的「＋新增变量」还没填完，**不该**让整个保存失败。
 *
 * 2026-09-30：`path` 变可选（规格 §2.1），所以「只填正则」的行（path 空、regex 有）
 * **必须原样发出去**。沿用旧的「path 空就丢」会把这种行静默吃掉 —— 界面上
 * 明明有一条规则，保存后凭空消失，且没有任何报错。
 *
 * 作用域（2026-10-12）以 `global` 布尔为准。**仍认手输的 `global.` 前缀**并
 * 自愈（剥掉前缀、视为勾选）：改造前存量的输入习惯不该让人改一遍才能保存。
 *
 * 返回 `ok:false` 的两种情形都是**必须提示用户**的（不能静默跳过）：
 * - 变量名不合法（含点、含空格、以数字开头）
 * 两条都对应后端会 422 的输入，前端拦下来是为了给出能看懂的话。
 */
export function buildCaptureRules(rules: FormCaptureRule[] | null | undefined): BuildCaptureOutcome {
  const out: { var: string; path?: string; regex?: string; scope: 'interface' | 'global' }[] = []
  for (const r of rules || []) {
    const raw = (r.var || '').trim()
    const path = (r.path || '').trim()
    const regex = (r.regex || '').trim()
    if (!raw || (!path && !regex)) continue
    // 复选框是正主；手输 `global.` 前缀时自愈（视为同时勾了选）。
    let isProject = !!r.global
    let bare = raw
    if (raw.startsWith(GLOBAL_PREFIX)) {
      isProject = true
      bare = raw.slice(GLOBAL_PREFIX.length).trim()
    }
    if (!VAR_NAME_RE.test(bare)) {
      return { ok: false, error: varNameError(raw, bare, isProject) }
    }
    // 键序固定成 var → path → scope → regex：断言与 payload 快照都是
    // `JSON.stringify` 逐字比，键序漂移会让它们无缘无故变红。
    const rule: { var: string; path?: string; regex?: string; scope: 'interface' | 'global' } = {
      var: bare,
      ...(path ? { path } : {}),
      scope: isProject ? 'global' : 'interface',
    }
    // 空串 = 不传（不传才走「纯 JSONPath」的存量行为；传空串等价但多一个字段）
    if (regex) rule.regex = regex
    out.push(rule)
  }
  return { ok: true, rules: out }
}

/**
 * 变量名不合法时的那句话。**指路，别只判刑**。
 *
 * 2026-10-12 加 `vars.*` 分支的缘由：用户想"设为全局变量"，从模板手册里
 * `${vars.global.x}` 顺手下抄出 `vars.global.latest_user_id`，收到的却只有
 * 「字母开头，仅字母数字下划线」——既没说正确写法，也没说那串是**引用时**的
 * 命名空间而不是变量名。同一个坑今天还在（截图实证），所以这里直接给出该填的
 * 裸名和该点的复选框。
 *
 * `bare` 是剥掉 `global.` 之后剩下的（可能仍含 `vars.*`），拿它匹配而不是拿
 * `raw`：`vars.global.x` 这种带着命名空间前缀的也该被指路。
 *
 * 2026-10-14：命名空间改 `interface`/`global` 后，正则**同时认旧名** `bank`/`project`
 * ——对新旧名字都给指路，但按「接口级 / 项目级」分开劝：接口级（`interface`，及旧名
 * `bank`）**绝不能**劝勾「全局」，那会把变量写进项目级桶覆盖同名，与本意相反。
 */
function varNameError(raw: string, bare: string, isProject: boolean): string {
  const m = bare.match(/^vars\.(global|interface|project|bank)\.(.+)$/)
  if (m) {
    const [, ns, tail] = m
    // 建议裸名先过 VAR_NAME_RE：含点/中文/数字开头/空格的尾巴直接递出去，
    // 用户照填会二次挨打（那时只剩「字母开头…」，正是这次要消灭的体验）。
    if (VAR_NAME_RE.test(tail)) {
      // 接口级（interface，含旧名 bank）是**本接口**的变量，不写回项目级桶；
      // 劝它勾「全局」会写进 bank_variables 覆盖同名，与本意相反 —— 别劝。
      const iface = ns === 'interface' || ns === 'bank'
      const guide = iface
        ? tr('opCaptureRules.guideIface', { name: tail })
        : tr('opCaptureRules.guideGlobal', { name: tail })
      return tr('opCaptureRules.varsRef', { raw, ns, guide })
    }
    return tr('opCaptureRules.varsRefBare', { raw, ns })
  }
  // 2026-10-14：`interface.` 成了新命名空间后，用户同样可能顺手下抄成
  // `interface.token`（不带 `vars.`）——那时上面两支都不命中，只剩「字母开头…」
  // 这句判词，正是本函数存在要消灭的体验。单独指路：前缀是多余的。
  //
  // ⚠️ 这一支**必须排在 `if (isProject)` 之前**（2026-10-14 一期返工 P2）：
  // 排在后面时，勾着「全局」再手抄 `interface.token` 会命中 isProject 那支，
  // 拿到的是「`global.` 后须接裸名」——指的却是**另一个命名空间**。用户照着
  // 这句改，会以为"前缀写错了"，而真实错因是他点了「全局」：不改勾选的话，
  // 这个 token 会被写进项目级桶，下次请求它就不再是"只挂在本接口上"的值。
  // 前缀与勾选是两个**独立**的维度，指路必须同时说清，不能拿一个去解释另一个。
  if (bare.startsWith(INTERFACE_PREFIX)) {
    const tail = bare.slice(INTERFACE_PREFIX.length).trim()
    const guide = VAR_NAME_RE.test(tail)
      ? tr('opCaptureRules.ifaceGuide', { name: tail })
      : tr('opCaptureRules.ifaceGuideBare')
    // 两个前缀同写（`global.interface.x`）：GLOBAL_PREFIX 已被上面剥掉，
    // 所以这里的 `raw` 与 `bare` 不等 —— 额外点一句，别让用户以为只剩一个前缀问题。
    const both = isProject && raw !== bare
    return tr('opCaptureRules.ifaceRef', { raw, prefix: INTERFACE_PREFIX, guide })
      + (both ? tr('opCaptureRules.bothPrefix') : '')
  }
  if (isProject) {
    return tr('opCaptureRules.globalRef', { raw, prefix: GLOBAL_PREFIX })
  }
  return tr('opCaptureRules.plain', { raw })
}

/**
 * 拾取到的那条路径 → 真正该写进 capture_rules 的路径（**承重，判 `kind` 不判 `typeof`**）。
 *
 * 为什么要这一层（组件层做不了，弹窗必须做）：
 * - `kind:'json'` 的叶子 path 来自预览树；db 侧预览的就是整个 result，**直接可用**。
 *   http 侧规格 §4.7 裁决「预览只显示 body」，所以树里的 path 是**相对 body** 的
 *   （`$.data.token`），而 capture 是对整个 result（`{status, headers, body}`）
 *   求值的 —— 真路径必须补 `$.body` 前缀。漏了这一步 = **静默零命中**
 *   （`capture_values` 把零命中变成 `interface[var] = None`，界面上一点错都没有）。
 * - `kind:'text'` 是纯文本正文的虚拟叶子，path 恒为 `$.body`。对 http 合法
 *   （result 真的有 body 字段）；对 db **不合法**（db 的 result 是 `{rows,row_count}`），
 *   写进去是一条永远零命中的规则，用户会以为自己的 SQL 有问题 → 拒并给理由。
 *
 * 判 `kind` 而不是 `typeof value`：json 叶子也可能是字符串
 * （`{"token":"abc"}` 点出来是 `'abc'`），`typeof` 分不出「json 字符串叶子」与
 * 「纯文本整行」，而这两者要走的分派完全不同。
 */
export function capturePathForPick(
  opType: 'db_query' | 'http_request',
  kind: 'json' | 'text',
  path: string,
): { ok: true; path: string } | { ok: false; reason: string } {
  if (kind === 'text') {
    if (opType !== 'http_request') {
      return { ok: false, reason: tr('opCaptureRules.textNotJson') }
    }
    return { ok: true, path: '$.body' }
  }
  if (opType === 'http_request') {
    // 相对 body → 相对 result。**切的是 `$` 这一个字符，不是点号**：
    // `path.slice(1)` 把 `$` 摘掉，剩下 `.data.token` / `[0].id` / `['a.b']`
    // 原样接在 `$.body` 后面。若改成「切掉 `$.`」，`$[0]` 这种（`toJsonPath`
    // 对根数组就产出它，所以真的可达）会得到 `$.body[0].id` 被切坏成
    // `$.body0].id` —— 非法路径，后端静默零命中。
    if (path === '$') return { ok: true, path: '$.body' }
    return { ok: true, path: `$.body${path.slice(1)}` }
  }
  return { ok: true, path }
}

/**
 * 一次回填写到**哪一行**。
 *
 * `active` 是活动行下标，`-1` 是「还没有活动行」的哨兵（打开弹窗时的初值）。
 * `rowCount` 是当前变量行数。
 *
 * - 活动行**有效**（`0 <= active < rowCount`）⇒ 就写它。回填是「编辑这一行」，
 *   不是「挑一个空位」，所以绝不因为某行字段空就绕开它。
 * - 活动行**无效**（没有活动行，或活动行已被删掉）⇒ 返回 -1，**由调用方新建一行**。
 *   为什么不兜到第 0 行：打开一条已有 3 行变量的操作时活动行就是 -1，
 *   此时点一个值若写进第 0 行，会在用户毫无提示的情况下**覆盖掉别人配好的规则**。
 *   新建一行是可逆的（删掉即可），覆盖不是。
 *
 * 纯函数是为了让这条判定可被断言钉住 —— 它同时决定了「没有活动行时点值会新建
 * 一行」这件事对用户呈现的行为（BankOpDialog 的变量表提示、预览区的点值反馈），
 * 两边一旦漂移，用户看到的提示就会与实际落点对不上。
 */
export function pickTargetRow(active: number, rowCount: number): number {
  if (!Number.isInteger(active) || !Number.isInteger(rowCount)) return -1
  if (active < 0 || active >= rowCount) return -1
  return active
}

/** JSONPath 末段：bracket-quoted 键去掉引号，纯下标（`[0]`）不算字段名。 */
function lastSegment(path: string): string {
  const s = (path || '').trim()
  if (!s || s === '$') return ''
  if (s.endsWith(']')) {
    const i = s.lastIndexOf('[')
    if (i < 0) return ''
    const inner = s.slice(i + 1, -1).trim()
    const quoted = (inner.length >= 2
      && ((inner.startsWith("'") && inner.endsWith("'"))
        || (inner.startsWith('"') && inner.endsWith('"'))))
    if (!quoted) return ''
    return inner.slice(1, -1).replace(/\\(.)/g, '$1')
  }
  const i = s.lastIndexOf('.')
  // i<=0：`$` 本身没有点，或点紧跟 `$`（`.rows[0]` 这类非规范写法）→ 认不出
  if (i <= 0) return ''
  return s.slice(i + 1)
}

/**
 * 从 JSONPath 末段推导建议变量名（`$.rows[0].user_id` → `user_id`）。
 *
 * 推不出来（末段是数组下标、含非法字符）时返回空串 —— 表单里**不预填**，
 * 让用户自己想一个，比塞一个 `rows0` 然后被校验打回要好。
 */
export function suggestVarName(path: string): string {
  const seg = lastSegment(path)
  return VAR_NAME_RE.test(seg) ? seg : ''
}
