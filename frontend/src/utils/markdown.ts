/**
 * 行内 markdown → HTML（只出 `<strong>` / `<code>` / `<em>` 这类**行内**标签）。
 *
 * ## 为什么需要它
 *
 * 函数库卡片的 `description` 来自后端 `app/template/manual.py`，那 429 条里有
 * 102 条写了 markdown（`**粗体**`、`` `代码` ``）。改前卡片用 `{{ fn.description }}`
 * 纯文本插值，于是用户**直接看到星号和反引号**（例：`返回当前**本机时区**时间`）。
 *
 * ## 为什么不去后端剥掉 markdown（看起来更省事）
 *
 * 因为这些 description **同时是 LLM 的副本**：`ai_knowledge.select_functions()`
 * 会把它们原样拼进提示词（`f"- {signature} {description} 示例：{example}"`），
 * 粗体在那里是**要留的**（`**必须带 request. 前缀**` 对模型就是强调）。
 * 所以不能为了前端好看去改后端文本 —— 只能前端按 markdown 渲染。
 *
 * ## 为什么用 marked 而不是手写正则
 *
 * 手写一个「只认 `**` 和反引号」的副本，就是第二套渲染规则：与手册抽屉
 * （`ManualDrawer`，同样用 marked）迟早漂开，而两处渲染的差异**不会有任何测试
 * 发现**。marked 已是本仓依赖（`ManualDrawer` 在用），没有新增成本。
 *
 * ⚠️ 返回值要进 `v-html`，故**只喂仓库内的静态文案**（`manual.py` 的常量）。
 * 用户可控的文本一律不要走这里 —— 要高亮用户输入请看 `highlight.ts` 的转义写法
 * （`ProjectSettingsView` 里那句「v-html 是有风险的」）。
 * 这条约束有守卫兜着：`scripts/function-library-snippet.test.mts` 的第 6 组会拿
 * 真 `manual.py` 的每一条 description 渲染一遍，断言「渲染后的**可见文本** ==
 * 源文本去掉标记」—— 将来谁在描述里写了真 HTML 标签，可见文本立刻对不上。
 *
 * 用 `parseInline` 而不是 `parse`：`parse` 会包一层 `<p>`，塞进 `.fn-desc` 那个
 * 行内位置会撑出块级盒子（模板里那一处是 `<div class="fn-desc">`，但没有块级子元素
 * 的预期）。
 */
import { marked } from 'marked'

/** 行内 markdown → HTML 片段。`null`/`undefined` 一律当空串（卡片容错）。 */
export function renderInlineMarkdown(text: string | null | undefined): string {
  return marked.parseInline(text ?? '') as string
}
