# 手册抽屉全文检索实现计划

> **面向 AI 代理的工作者：** 必需子技能：使用 superpowers:subagent-driven-development（推荐）或 superpowers:executing-plans 逐任务实现此计划。步骤使用复选框（`- [ ]`）语法来跟踪进度。

**目标：** 抽屉过滤框升级为全文检索：标题命中优先、正文命中带摘要，点跳对应节。

**架构：** 纯前端，`ManualDrawer.vue` 单文件。按 `toc` 顺序把 `content.value` 切节（heading 行正则切分，与 walkTokens 同序 zip）；检索走计算属性，零后端、零依赖。

**技术栈：** Vue 3 computed、marked v18（只读复用，不改渲染器）。

---

## 文件结构

- 改：`frontend/src/components/workbench/ManualDrawer.vue` —— 加 `sections` 切分 + `searchResults` 检索 + 结果列表模板（复用目录区样式）；`shownToc` 的标题匹配改为大小写不敏感（与检索一致）。
- 不碰：后端、`ai_knowledge.py`、`ANCHOR_ALIASES`、`scrollToAnchor`（复用）、其他 vue 文件。

---

### 任务 1：全文检索（唯一任务）

**文件：**
- 修改：`frontend/src/components/workbench/ManualDrawer.vue:20-30`（模板结果区）、`:126-131`（shownToc）、新增 `sections`/`searchResults`（紧随 toc 定义后）
- 测试：`cd frontend && ./node_modules/.bin/vue-tsc --noEmit` + 真实浏览器三截图（/tmp，不污染工作区）

- [ ] **步骤 1：加 sections 切分与 searchResults（紧随 toc 定义后插入）**

```ts
interface ManualSection { id: string; title: string; body: string }
const sections = computed<ManualSection[]>(() => {
  const parts = content.value.split(/^(?=#{2,3} )/m)
  return parts
    .map((p) => {
      const m = p.match(/^#{2,3} (.+?)(?:\n|$)/)
      const title = (m ? m[1] : '').trim()
      const id = slugify(title)
      const body = p.slice(m ? m[0].length : 0)
      return { id, title: title.replace(/[（(][a-zA-Z0-9_-]+[）)]$/, '').trim(), body }
    })
    .filter((s) => s.id)
})
interface SearchHit { id: string; title: string; snippet: string; titleHit: boolean }
const searchResults = computed<SearchHit[]>(() => {
  const kw = navFilter.value.trim().toLowerCase()
  if (!kw) return []
  const hits: SearchHit[] = []
  for (const s of sections.value) {
    if (s.title.toLowerCase().includes(kw)) {
      hits.push({ id: s.id, title: s.title, snippet: '', titleHit: true })
      continue
    }
    const idx = s.body.toLowerCase().indexOf(kw)
    if (idx !== -1) {
      const start = Math.max(0, idx - 20)
      const end = Math.min(s.body.length, idx + kw.length + 20)
      const raw = s.body.slice(start, end).replace(/\s+/g, ' ')
      hits.push({ id: s.id, title: s.title, snippet: (start > 0 ? '…' : '') + raw + (end < s.body.length ? '…' : ''), titleHit: false })
    }
  }
  return hits
})
```

- [ ] **步骤 2：shownToc 改大小写不敏感 + 模板切检索模式**

```ts
const shownToc = computed(() => {
  const kw = navFilter.value.trim().toLowerCase()
  if (!kw) return toc.value
  return toc.value.filter((t) => t.text.toLowerCase().includes(kw))
})
```

模板：`navFilter` 非空时渲染 `searchResults` 列表（标题 + 摘要行，无摘要只显示标题），`v-for` 的点击走 `scrollToAnchor(resolveAnchor(item.id))`；为空时保持现有目录渲染。无结果显示"无匹配"。

- [ ] **步骤 3：跑类型检查**

运行：`cd frontend && ./node_modules/.bin/vue-tsc --noEmit`
预期：PASS（零输出，exit 0）

- [ ] **步骤 4：真实浏览器三截图（/tmp）**

dev 环境打开抽屉：①输"授权"（多节命中+摘要可见）②点某节跳转到位 ③清空恢复目录。三张截图存 /tmp，路径记入 commit message。

- [ ] **步骤 5：Commit（只提交本文件）**

```bash
git add frontend/src/components/workbench/ManualDrawer.vue
git commit -m "feat(manual): 抽屉全文检索（标题优先+正文摘要+点跳）"
```

---

## 自检

- 规格覆盖：空→目录/有字→检索/标题优先/摘要±20字/大小写不敏感/零命中"无匹配"/点跳/清空恢复——全在任务 1 步骤 1/2/4。无遗漏。
- 占位符扫描：无；每步含真实代码与真实命令。
- 类型一致：`SearchHit.id` 即 slug，与 `scrollToAnchor`/`resolveAnchor` 的 string 入参一致；`sections` 与 `toc` 同序同源（同一 `content.value`）。
