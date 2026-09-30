/**
 * 表格行号（# 列）计算工具。
 *
 * 背景
 * ----
 * el-table-column 的 type="index" 不带 :index 时，返回的是**当前页 data 数组内的
 * 下标**（0,1,2...）。服务端分页时每页都重新从 1 开始，于是第 3 页的第 1 行又显示
 * 「1」——用户看到的行号不连贯，无法一眼定位"这是第几条"。
 *
 * 用法
 * ----
 *   <el-table-column type="index" label="#" width="96" :index="rowIndex(page, pageSize)" />
 *
 *   const rowIndex = makeRowIndex()
 *   // 或直接
 *   const idx = (i: number) => (page.value - 1) * pageSize.value + i + 1
 *
 * 为什么不放 utils 里做成自动的
 * ----------------------------
 * el-table 没有提供全局的「当前页/每页条数」注入点，必须由每个表格自己把分页状态
 * 传进来，所以只能提供这个纯函数，计算逻辑集中在一处，调用方各传自己的分页状态。
 */

/**
 * 生成一个行号计算函数。
 *
 * @param getPage    取当前页码（从 1 开始）。允许 number | undefined —— LogFilter 这类
 *                   接口把分页字段声明成可选，调用方直接透传即可，兜底在函数内部做
 * @param getSize    取每页条数，同上
 * @returns 传给 el-table-column :index 的函数：入参是页内下标，返回全局行号（从 1 开始）
 *
 * @example
 *   const rowIndex = makeRowIndex(
 *     () => page.value,
 *     () => pageSize.value,
 *   )
 */
export function makeRowIndex(
  getPage: () => number | undefined,
  getSize: () => number | undefined,
): (indexInPage: number) => number {
  return (indexInPage: number) => {
    const page = Math.max(1, getPage() || 1)
    const size = Math.max(1, getSize() || 1)
    return (page - 1) * size + indexInPage + 1
  }
}
