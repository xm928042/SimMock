/** 拾取规则推导：结构化路径 → JSONPath。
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
