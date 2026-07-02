<!--
  用户手册抽屉。

  - 打开时从后端 GET /template/manual 拉 markdown，前端用 marked 渲染成 HTML
  - 支持通过 `anchor` prop 定位到指定小节（例如 `match-type` / `response-headers`）
  - marked 渲染出的 h1/h2/h3 会自动挂上 id（从标题文本转成 slug），点击 ? 图标时
    根据传入的 anchor 滚动过去
-->
<template>
  <el-drawer
    v-model="open"
    title="手册"
    direction="rtl"
    size="60%"
    :destroy-on-close="false"
  >
    <div v-loading="loading" class="manual-body" ref="bodyRef">
      <div v-if="content" class="markdown-body" v-html="rendered" />
      <el-empty v-else description="手册暂未加载" />
    </div>
  </el-drawer>
</template>

<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { marked } from 'marked'

import { getManual } from '@/api/template'

const props = defineProps<{
  visible: boolean
  /** 打开后要滚动到的锚点 id（heading slug），传空字符串表示滚到顶部。 */
  anchor?: string
}>()
const emit = defineEmits<{ (e: 'update:visible', v: boolean): void }>()

const open = computed({
  get: () => props.visible,
  set: (v) => emit('update:visible', v),
})

const content = ref<string>('')
const loading = ref(false)
const bodyRef = ref<HTMLElement | null>(null)

/**
 * 把标题文本转成 URL / DOM 安全的 slug：
 *   "匹配类型（match-type）" -> "match-type"
 *   "Header 条件"           -> "header-条件"（保留中文，供中文标题使用）
 * 中英混排都能命中：优先取括号里的英文短语，否则用小写空格转 -
 */
function slugify(text: string): string {
  const raw = text.trim()
  // 命中括号里的英文关键字，优先使用
  const kw = raw.match(/[\(（]([a-zA-Z0-9_-]+)[\)）]/)
  if (kw) return kw[1].toLowerCase()
  return raw
    .toLowerCase()
    .replace(/[\s]+/g, '-')
    .replace(/[^\w\u4e00-\u9fa5-]/g, '')
    .replace(/-+/g, '-')
    .replace(/^-|-$/g, '')
}

/** 递归把 heading 的 tokens 摊平成纯文本，用于生成 slug id */
function tokensToText(tokens: any[]): string {
  if (!tokens) return ''
  return tokens
    .map((t) => {
      if (t.tokens) return tokensToText(t.tokens)
      if (typeof t.text === 'string') return t.text
      if (typeof t.raw === 'string') return t.raw
      return ''
    })
    .join('')
}

// 自定义 marked renderer 给 heading 加 id，方便锚点跳转。
// marked v18: renderer.heading 的入参是 { tokens, depth }，函数内可通过
// this.parser.parseInline(tokens) 把内部 tokens 渲染成 HTML，保留粗体/代码等。
marked.use({
  renderer: {
    heading(this: any, { tokens, depth }: any) {
      const inner = this.parser.parseInline(tokens)
      const id = slugify(tokensToText(tokens))
      return `<h${depth} id="${id}">${inner}</h${depth}>`
    },
  },
})

const rendered = computed(() =>
  content.value ? marked.parse(content.value) : '',
)

async function scrollToAnchor(anchor?: string) {
  await nextTick()
  const container = bodyRef.value
  if (!container) return
  if (!anchor) {
    container.scrollTo({ top: 0, behavior: 'smooth' })
    return
  }
  const target = container.querySelector<HTMLElement>(`#${CSS.escape(anchor)}`)
  if (target) {
    const top = target.offsetTop - 12
    container.scrollTo({ top, behavior: 'smooth' })
  }
}

watch(
  () => props.visible,
  async (v) => {
    if (!v) return
    if (!content.value) {
      loading.value = true
      try {
        const { data } = await getManual()
        content.value = data.content
      } finally {
        loading.value = false
      }
    }
    await scrollToAnchor(props.anchor)
  },
)

// 已经打开的情况下换 anchor 也要滚过去
watch(
  () => props.anchor,
  async (a) => {
    if (props.visible && content.value) await scrollToAnchor(a)
  },
)
</script>

<style scoped>
.manual-body {
  padding: 0 8px 24px;
  font-size: 14px;
  line-height: 1.7;
  color: #303133;
  height: 100%;
  overflow-y: auto;
}

.markdown-body :deep(h1) { font-size: 22px; margin: 12px 0 8px; scroll-margin-top: 12px; }
.markdown-body :deep(h2) { font-size: 18px; margin: 20px 0 8px; border-bottom: 1px solid #ebeef5; padding-bottom: 4px; scroll-margin-top: 12px; }
.markdown-body :deep(h3) { font-size: 16px; margin: 16px 0 6px; scroll-margin-top: 12px; }
.markdown-body :deep(p)  { margin: 6px 0; }
.markdown-body :deep(table) { border-collapse: collapse; margin: 8px 0; width: 100%; }
.markdown-body :deep(th), .markdown-body :deep(td) {
  border: 1px solid #ebeef5;
  padding: 6px 10px;
  font-size: 13px;
}
.markdown-body :deep(th) { background: #fafafa; }
.markdown-body :deep(code) {
  background: #f5f7fa;
  padding: 2px 4px;
  border-radius: 3px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12.5px;
}
.markdown-body :deep(pre) {
  background: #1e1e1e;
  color: #d4d4d4;
  padding: 12px 14px;
  border-radius: 4px;
  overflow: auto;
}
.markdown-body :deep(pre code) {
  background: transparent;
  color: inherit;
  padding: 0;
}
</style>
