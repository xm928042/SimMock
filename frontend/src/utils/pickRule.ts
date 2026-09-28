/** 拾取规则推导：结构化路径 → JSONPath、渲染坐标 → 原值坐标、选段 → 字符类。
 *
 * 这里的类型是**组件与推导逻辑之间的契约**：`JsonTreeView` 负责产出
 * `JsonPathSeg[]`，`PickableBodyBox`（任务 11）负责消费，中间不经过任何
 * 字符串反解析。
 *
 * 审计实测（jsonpath_ng）：
 *   `$.rows[0].user_id` -> 命中 [29]   ✅
 *   `$.rows.0.user_id`  -> 解析成功、零命中、无报错 ⚠️
 *   `$[0]` vs `$['0']` 必须可区分，否则数组下标与数字对象键互相串扰 ⚠️
 * 根因是「哪一段是数组下标」在字符串里**不可推断**，所以逐段携带 isArr。
 */

/** 合法标识符：可安全写成 `.name` 的键名。其余一律 bracket-quoted。 */
const IDENT = /^[A-Za-z_][A-Za-z0-9_]*$/

/** 路径的一段。`isArr` 标记的是**本段所属容器**是否为数组。 */
export type JsonPathSeg = { seg: string; isArr: boolean }

/** 逐段路径 → JSONPath。 */
export function toJsonPath(segments: JsonPathSeg[]): string {
  if (!segments.length) return '$'
  let out = '$'
  for (const { seg, isArr } of segments) {
    if (isArr) {
      out += `[${seg}]`
    } else if (IDENT.test(seg)) {
      out += `.${seg}`
    } else {
      // 一律 bracket-quoted：含 . / 空格 / CJK / 数字开头的键
      out += `['${seg.replace(/\\/g, '\\\\').replace(/'/g, "\\'")}']`
    }
  }
  return out
}

/** 渲染文本（`JSON.stringify` 的结果）→ 每个渲染索引对应的原值索引。
 *
 *  字符串叶子渲染的是 `JSON.stringify(v)` —— **首尾带引号**，内部有转义
 *  （`\"` `\\` `\n` `\uXXXX`）。所以渲染坐标与原值坐标不是常量偏移：
 *  含有转义时是**非线性的一对多**，必须逐单元映射，不能用 `r - 1`。
 *
 *  ### 约定（任务 11 消费本表时按此约定）
 *
 *  `map[r]` = **原值里那个「渲染位置 r 所显示的字符」的下标**。
 *  同一个原值字符展开出的全部渲染单元（`\n` 占 2 个、`\uXXXX` 占 6 个）
 *  **一律映射到该字符的起始下标** —— 半个转义在语义上不可拆分。
 *
 *  边界：`map[0] === 0`（开引号），`map[rendered.length - 1] === original.length`
 *  （收引号之后 = 原值末尾）。
 *
 *  于是一次渲染选区 `[start, end)`（含完整单元时）对应原值区间
 *  `[map[start], map[end - 1] + 1)`。选区切在转义中间是**不可逆的**，
 *  调用方需自行规避 —— 本函数不做猜测。
 *
 *  四条不变式（`pick-rule.test.mts` 对 14 个用例逐条校验）：
 *  1. `map.length === rendered.length` —— 可直接用渲染索引取值
 *  2. 单调不减
 *  3. `map[rendered.length - 1] === original.length`
 *  4. 每个值落在 `[0, original.length]`
 *
 *  **长度一律按 UTF-16 code unit 计**（JS 语义）：`JSON.stringify("😀")`
 *  长度是 4（开引号 + 代理对 2 + 收引号），原值长度是 2；
 *  代理对的高低位各算一个单元。**不要按 Unicode 码点数算。**
 */
export function renderedToSourceOffsets(rendered: string, original: string): number[] {
  const hasQuotes = rendered.startsWith('"') && rendered.endsWith('"') && rendered.length >= 2
  const body = hasQuotes ? rendered.slice(1, -1) : rendered
  const map: number[] = [0]            // 渲染索引 0 是开引号 → 原值起点
  let o = 0                           // 已消费的**原值**字符数
  let r = 0
  const n = body.length
  while (r < n) {
    if (body[r] === '\\' && r + 1 < n) {
      // \uXXXX：渲染 6 个单元（\ u X X X X）对应原值 1 个字符
      if (body[r + 1] === 'u') {
        for (let k = 0; k < 6; k++) map.push(o)
        o += 1
        r += 6
        continue
      }
      // \" \\ \/ \n \t \r \b \f …：渲染 2 个单元对应原值 1 个字符
      map.push(o)
      map.push(o)
      o += 1
      r += 2
      continue
    }
    // 普通字符（含代理对的单个 code unit、以及落单的尾随反斜杠）
    map.push(o)
    o += 1
    r += 1
  }
  // 收引号及任何兜底位一律指向原值末尾
  while (map.length < rendered.length) map.push(o)
  return map.slice(0, rendered.length)
}

/** 选中的片段 → 最小字符类正则片段。认不出来就 escape 原样（不瞎猜）。
 *
 *  返回的是**正则片段**，不是完整的字符类：前两个分支产出字符类
 *  （`[A-Za-z0-9]+` / `[\w\-\.=]+`），最后一个分支产出**字面量转义**后的串。
 *  调用方若要把它塞进 `[...]` 里，需要自己再补字符类内的转义。
 *
 *  > 注意：转义空格产出 `\ `，在**非 `u` 标志**的正则里合法；
 *  > `new RegExp('a\\ b', 'u')` 会抛 `Invalid escape`。
 *  > 任务 11 拼正则时不要加 `u` 标志。
 */
export function charClassFor(sel: string): string {
  if (!sel) return ''
  if (/^[A-Za-z0-9]+$/.test(sel)) return '[A-Za-z0-9]+'
  if (/^[\w\-=.]+$/.test(sel)) return '[\\w\\-\\.=]+'
  return sel.replace(/[.*+?^${}()|[\]\\ ]/g, '\\$&')
}
