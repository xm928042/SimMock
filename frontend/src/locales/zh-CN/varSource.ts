/**
 * 变量来源（source）—— 后端受控枚举的显示文案。
 *
 * ⚠️ 这些键的值必须与后端 `app/models/bank_variable.py::VARIABLE_SOURCES`
 * 的中文原值**逐字一致**：判定（排序哨兵、筛选参数）走中文原值，渲染走这里。
 * 两边一旦漂移，英文界面下判定失配 → 排序与「自动写入」标注静默失效。
 */
export default {
  manual: '手动',
  auto: '自动写入',
}
