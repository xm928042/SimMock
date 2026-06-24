<!--
  用户手册抽屉。

  打开时从后端 GET /template/manual 拉 markdown，前端用 marked 渲染成 HTML。
  这里没用第三方组件库，是为了减少依赖；marked 是个轻量 markdown 库。
-->
<template>
  <el-drawer
    v-model="open"
    title="模板用户手册"
    direction="rtl"
    size="60%"
    :destroy-on-close="false"
  >
    <div v-loading="loading" class="manual-body">
      <div v-if="content" class="markdown-body" v-html="rendered" />
      <el-empty v-else description="手册暂未加载" />
    </div>
  </el-drawer>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { marked } from 'marked'

import { getManual } from '@/api/template'

const props = defineProps<{ visible: boolean }>()
const emit = defineEmits<{ (e: 'update:visible', v: boolean): void }>()

const open = computed({
  get: () => props.visible,
  set: (v) => emit('update:visible', v),
})

const content = ref<string>('')
const loading = ref(false)

const rendered = computed(() => (content.value ? marked.parse(content.value) : ''))

watch(
  () => props.visible,
  async (v) => {
    if (v && !content.value) {
      loading.value = true
      try {
        const { data } = await getManual()
        content.value = data.content
      } finally {
        loading.value = false
      }
    }
  },
)
</script>

<style scoped>
.manual-body {
  padding: 0 8px 24px;
  font-size: 14px;
  line-height: 1.7;
  color: #303133;
}

.markdown-body :deep(h1) { font-size: 22px; margin: 12px 0 8px; }
.markdown-body :deep(h2) { font-size: 18px; margin: 20px 0 8px; border-bottom: 1px solid #ebeef5; padding-bottom: 4px; }
.markdown-body :deep(h3) { font-size: 16px; margin: 16px 0 6px; }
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
