/**
 * 模板编辑器补全（utils/tplCompletion.ts）的层级说明与变量来源回退文案。
 *
 * ⚠️ 只有 `detail`/`documentation` 是界面文案；`v.source === '自动写入'` 那个
 * 判断比对的是**后端数据值**，不翻译（数据契约，翻译了判断就永远不成立）。
 */
export default {
  nsInterfaceDetail: '接口级变量（本接口）',
  nsInterfaceDoc:
    '挂在**当前接口**下的变量：上次落库的持久值 + 本次请求期前置/后置步骤捕获出的值（本次优先）。换一个接口就看不到。还没值时用 `default()` 兜底。',
  nsGlobalDetail: '项目级变量（数据银行落库）',
  nsGlobalDoc:
    '数据银行里的项目级变量，跨接口共享。变量名由 `^[a-zA-Z_][a-zA-Z0-9_]*$` 约束。',

  ifaceVarDetail: '接口级变量（本接口：持久值 + 本次捕获）',
  globalFromWriteback: '全局变量（来自接口写回）',
  globalPlain: '全局变量',
}
