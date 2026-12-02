/**
 * 全局变量页：查询栏、批量操作条、变量表、已选弹窗与新建/编辑弹窗。
 */
export default {
  // ---- 页头 / 查询栏 ----
  pageTitle: '全局变量',
  fieldVarName: '变量名',
  searchVarPH: '搜索变量名',
  fieldSource: '来源',
  sourceAll: '全部',
  reset: '重置',

  // ---- 操作条 ----
  countTotal: '共 {n} 条',
  selectedCount: '已选 {n} 条',
  clear: '清空',
  deleteSelected: '删除选中',
  newVar: '新建变量',

  // ---- 表格 ----
  colVarName: '变量名',
  colValue: '值',
  colSource: '来源',
  colUpdatedAt: '更新时间',
  colActions: '操作',
  cellClickExpand: '点击放大查看',
  readonly: '只读',

  // ---- 已选弹窗 ----
  selectedTitle: '已选变量',
  emptySelected: '暂无已选',
  remove: '移除',
  close: '关闭',

  // ---- 编辑弹窗 ----
  dlgEdit: '编辑变量',
  dlgNew: '新建变量',
  namePH: '字母开头，含字母/数字/下划线',
  colNotes: '备注',
  readonlySuffix: '（只读）',

  // ---- 脚本消息 ----
  expandTitle: '变量值：{name}',
  expandNotesTitle: '备注：{name}',
  nameRequired: '请输入变量名',
  saved: '变量已保存',
  deleteConfirm: '删除变量「{name}」？模板里引用它的位置将取不到值。',
  deleteConfirmTitle: '删除确认',
  deleted: '已删除',
  batchConfirm: '删除选中的 {n} 个变量？模板里引用它们的位置将取不到值。',
  batchConfirmTitle: '批量删除确认',
  batchDeleted: '已删除 {n} 个变量',
  batchNoneDeleted: '一个都没删掉：{list}',
  batchPartial: '已删除 {del} 个，{fail} 个失败：{list}',
}
