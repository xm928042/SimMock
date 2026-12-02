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
import { Marked, marked, type Token } from 'marked'
import hljs from 'highlight.js/lib/core'
import bash from 'highlight.js/lib/languages/bash'
import css from 'highlight.js/lib/languages/css'
import javascript from 'highlight.js/lib/languages/javascript'
import json from 'highlight.js/lib/languages/json'
import python from 'highlight.js/lib/languages/python'
import sql from 'highlight.js/lib/languages/sql'
import typescript from 'highlight.js/lib/languages/typescript'
import xml from 'highlight.js/lib/languages/xml'
import yaml from 'highlight.js/lib/languages/yaml'

/* 只注册助手实际会产出的语言：全量 highlight.js 会把所有语言打进包。
   xml 语言自带 html/svg/xsd… 别名，`html` 标签会被识别为 xml。 */
hljs.registerLanguage('bash', bash)
hljs.registerLanguage('css', css)
hljs.registerLanguage('javascript', javascript)
hljs.registerLanguage('json', json)
hljs.registerLanguage('python', python)
hljs.registerLanguage('sql', sql)
hljs.registerLanguage('typescript', typescript)
hljs.registerLanguage('xml', xml)
hljs.registerLanguage('yaml', yaml)

/** 行内 markdown → HTML 片段。`null`/`undefined` 一律当空串（卡片容错）。 */
export function renderInlineMarkdown(text: string | null | undefined): string {
  return marked.parseInline(text ?? '') as string
}

/**
 * 助手回答的块级 markdown → HTML。
 *
 * 与 `renderInlineMarkdown` 的信任边界不同：助手回答来自模型（不可信），
 * 因此这里用独立 Marked 实例做了三道收口，**不能**直接换成全局 `marked`：
 * - 原始 HTML token 一律转义成可见文本（模型输出 `<img onerror=...>` 不会执行）；
 * - 链接只允许 http(s)/mailto；`javascript:` 等协议降级为纯文本标签。
 * 图片不自动加载（改为外链文本），避免模型输出远程图片造成请求/追踪。
 * - 代码块按语言标签查 highlight.js 注册表：命中才高亮，未命中按纯文本
 *   转义；语言标签只用于查表，绝不拼进 class（防属性注入）。
 *
 * 单独实例是为了不影响 ManualDrawer / 函数库对全局 marked 的使用。
 */
const escapeHtml = (value: string): string =>
  value.replace(/[&<>"']/g, (ch) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[ch] as string))

const safeHref = (href: string | null | undefined): string | null => {
  const trimmed = (href ?? '').trim()
  return /^(https?:|mailto:)/i.test(trimmed) ? trimmed : null
}

/* 嵌套在其它列表项里的 list token：不能压平成段落，否则会丢一层列表语义
   （`- 父项\n  1. 子项` 的子项会变成父项段落里的一个 <p>）。token 对象按
   解析轮次重建，故每轮由 processAllTokens 重新标注。 */
let nestedListTokens = new WeakSet<object>()

function collectNestedLists(tokens: Token[], depth: number): void {
  for (const token of tokens) {
    if (token.type === 'list') {
      if (depth > 0) nestedListTokens.add(token)
      for (const item of token.items) collectNestedLists(item.tokens, depth + 1)
      continue
    }
    if ('tokens' in token && Array.isArray(token.tokens)) {
      collectNestedLists(token.tokens, depth)
    }
  }
}

const assistantMarked = new Marked()
// 助手摘要/步骤说明常按单换行分块；只影响这个独立安全实例，
// 全局 marked（ManualDrawer / renderInlineMarkdown）保持原口径。
assistantMarked.setOptions({ breaks: true })
assistantMarked.use({
  hooks: {
    processAllTokens(tokens) {
      nestedListTokens = new WeakSet<object>()
      collectNestedLists(tokens, 0)
      return tokens
    },
  },
  renderer: {
    html({ text, block }) {
      const safe = escapeHtml(text)
      return block ? `<p>${safe}</p>` : safe
    },
    link({ href, title, tokens }) {
      const label = this.parser.parseInline(tokens)
      const safe = safeHref(href)
      if (!safe) return label
      const titleAttr = title ? ` title="${escapeHtml(title)}"` : ''
      return `<a href="${escapeHtml(safe)}"${titleAttr} target="_blank" rel="noopener noreferrer">${label}</a>`
    },
    image({ href, text }) {
      const label = escapeHtml(text || href || '')
      const safe = safeHref(href)
      if (!safe) return label
      return `<a href="${escapeHtml(safe)}" target="_blank" rel="noopener noreferrer">${label}</a>`
    },
    list(token) {
      /*
       * 只有一条的有序列表就是一段普通正文：序号「1.」对读者没有信息量
       * 。转成 <p> 后由正文样式统一做首行缩进。
       * 保留列表的边界：多项、嵌套列表、start 非 1（序号有语义）、含
       * 代码块/子列表等多块项——压平会丢失结构。
       */
      const { ordered, start, items } = token
      if (!ordered || items.length !== 1 || nestedListTokens.has(token)) return false
      if (start !== undefined && start !== 1) return false
      const tokens = items[0].tokens.filter((item) => item.type !== 'space')
      if (!tokens.length) return false
      if (tokens.every((item) => item.type === 'text' || item.type === 'paragraph')) {
        return tokens
          .map((item) => `<p>${this.parser.parseInline('tokens' in item ? item.tokens ?? [] : [])}</p>`)
          .join('')
      }
      return false
    },
    code({ text, lang }) {
      /* 语言标签来自模型输出，**只用于查表**：命中已注册语言才写进
         class；未命中（含带引号/空格的恶意标签）一律按纯文本转义，
         标签本身绝不拼进属性。highlight.js 的 value 已 HTML 转义。 */
      const language = (lang ?? '').trim().toLowerCase().split(/\s+/)[0] ?? ''
      const known = language !== '' && hljs.getLanguage(language) !== undefined
      const body = known
        ? hljs.highlight(text, { language, ignoreIllegals: true }).value
        : escapeHtml(text)
      const cls = known ? `hljs language-${language}` : 'hljs'
      return `<pre><code class="${cls}">${body}</code></pre>\n`
    },
  },
})

/** 块级 markdown → HTML（含 `<p>` 等块元素；只给助手回答用）。 */
export function renderAssistantMarkdown(text: string | null | undefined): string {
  return assistantMarked.parse(text ?? '', { async: false }) as string
}
