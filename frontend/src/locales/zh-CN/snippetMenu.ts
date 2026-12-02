/**
 * 常用模板片段菜单（components/workbench/SnippetMenu.vue）。
 *
 * ⚠️ 目录里只有**标签与描述**；片段正文（snippet）不进目录，因为 vue-i18n 会把
 * JSON 的 `{}` 当插值解析。但示例载荷里的**人类可读文案**（错误提示、HTML 页
 * 文字）跟界面语言走：需要英文的片段在 .vue 里并排写 `snippetEn`，选择逻辑在
 * `utils/snippetBody.ts`（2026-10-30 用户实测推翻了旧的「正文一律不翻译」）。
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
