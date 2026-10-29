/**
 * 常用模板片段菜单（components/workbench/SnippetMenu.vue）。
 *
 * ⚠️ 只翻译**标签与描述**；片段正文（snippet，代码示例）保持原样 ——
 * 设计 §173：代码示例不翻译（示例值、示例消息体属于内容，不是界面文案）。
 */
export default {
  tooltip: '片段：把常用模板片段插到光标处',
  insertSnippet: '插入片段',

  list: {
    label: '列表对象',
    description: 'repeat(...) 循环 N 条带 id/name 的对象',
  },
  pagination: {
    label: '分页结构',
    description: '统一 code/data/page/total 包装',
  },
  branch: {
    label: '条件分支',
    description: '按 header.X-User-Role 分支返回',
  },
  switch: {
    label: '多分支',
    description: '按 query.type 选择分支',
  },
  set: {
    label: '局部变量',
    description: '$set 声明，后续字段引用',
  },
  echo: {
    label: '原样回显',
    description: '把请求 body 反射回响应',
  },
  xmlResp: {
    label: 'XML 响应',
    description: '标准 XML 体，带动态字段',
  },
  htmlPage: {
    label: 'HTML 页面',
    description: '最小可用 HTML 页，带动态标题',
  },
  error: {
    label: '错误响应',
    description: '标准错误体',
  },
}
