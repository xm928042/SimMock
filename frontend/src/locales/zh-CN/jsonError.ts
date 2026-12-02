/**
 * 浏览器 JSON.parse 异常（utils/jsonErrorText.ts）。
 *
 * ⚠️ 文案里的 `}` 必须写成 `{'}'}`：vue-i18n 把裸花括号当占位符解析。
 */
export default {
  title: 'JSON 格式不正确',
  location: '第 {line} 行第 {column} 列',
  inline: '{location}，{detail}',
  propertyNameUnquoted: '属性名必须用双引号包裹',
  propertyNameOrBrace: "这里应当是属性名（用双引号包裹）或结束大括号 {'}'}",
  trailingComma: '最后一项后面多了一个逗号',
  unexpectedToken: '出现了无法解析的字符「{token}」',
  unexpectedEnd: '内容不完整，JSON 在结束前就断掉了',
  expectedCommaOrClose: "属性值之后缺少逗号 , 或结束大括号 {'}'}",
  expectedCommaOrArrayClose: '数组元素之后缺少逗号 , 或结束方括号 ]',
  expectedColon: '属性名之后缺少冒号 :',
  expectedValue: '这里应当是一个 JSON 值（字符串、数字、对象、数组、true/false/null）',
  trailingContent: 'JSON 已经结束，后面还有多余内容',
  unknown: '请检查引号、括号与逗号是否配对',
}
