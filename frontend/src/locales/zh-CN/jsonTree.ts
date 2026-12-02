/**
 * 响应结构树（components/common/JsonTreeView.vue）。
 *
 * `truncatedDepth` 是行内摘要里那句 `// 深层已截断` —— 它渲染在代码语境的
 * 摘要里，英文保持小写短语，不首字母大写。
 */
export default {
  expandAll: '全部展开',
  collapseAll: '全部收起',
  expand: '展开',
  collapse: '收起',

  expandTipItems: '点击展开（{n} 项）',
  expandTipChildren: '点击展开（{n} 个子节点）',
  truncatedDepth: '深层已截断',

  noteTooLargeSlice: '内容过大（超过 1MB），仅显示前 200KB 原文',
  noteTooLargeRaw: '内容过大（超过 1MB），仅原文展示',
  noteDegraded: '结构过深或解析异常，仅原文展示',
  noteTooManyLines: '行数过多（{n} 行），仅原文展示',
  noteTooManyNodes: '节点过多（{n}），已自动收起，可逐层展开',
  noteTooManyNodesBare: '节点过多，已自动收起，可逐层展开',
}
