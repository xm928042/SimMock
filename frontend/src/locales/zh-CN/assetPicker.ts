/**
 * 资源选择器弹窗（components/workbench/AssetPicker.vue）。
 *
 * 列名/类型/占位符复用 `assets` 目录（同一个"资源库"域里的同一批词，
 * 两处各写一份必然漂移）；这里只放弹窗独有文案。
 *
 * ⚠️ `hintPrefix` / `hintSuffix` 前后**不带空格**：间距统一由模板里 mustache
 * 两侧的空格文本节点提供。两处都写就会变成双空格。
 * （曾以为"vue-i18n 会 trim 消息"，2026-10-29 用探针实测 **不会**：
 *  `messages: { a: 'x; ' }` 渲染出 `"x; "`，尾随空格原样保留。）
 */
export default {
  title: '选择资源',
  total: '共 {n} 个',
  hintPrefix: '选中后插入',
  hintSuffix: '到响应模板；正文仍可直接编辑',
}
