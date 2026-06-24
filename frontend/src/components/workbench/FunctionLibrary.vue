<!--
  函数库抽屉：分类 tab + 函数卡片，点击"插入"把示例片段抛回编辑器。
-->
<template>
  <el-drawer
    v-model="open"
    title="内置函数库"
    direction="rtl"
    size="40%"
  >
    <el-tabs v-model="activeCat" v-loading="loading">
      <el-tab-pane
        v-for="cat in categories"
        :key="cat.key"
        :label="cat.label"
        :name="cat.key"
      >
        <div class="fn-list">
          <div
            v-for="fn in functionsOf(cat.key)"
            :key="fn.name"
            class="fn-card"
          >
            <div class="fn-head">
              <span class="fn-name">{{ fn.name }}</span>
              <el-button size="small" type="primary" plain @click="onInsert(fn.example)">
                插入
              </el-button>
            </div>
            <div class="fn-sig">{{ fn.signature }}</div>
            <div class="fn-desc">{{ fn.description }}</div>
            <code class="fn-eg">{{ fn.example }}</code>
          </div>
        </div>
      </el-tab-pane>
    </el-tabs>
  </el-drawer>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import {
  listFunctions,
  type FunctionMeta,
} from '@/api/template'

const props = defineProps<{ visible: boolean }>()
const emit = defineEmits<{
  (e: 'update:visible', v: boolean): void
  (e: 'insert', snippet: string): void
}>()

const open = computed({
  get: () => props.visible,
  set: (v) => emit('update:visible', v),
})

const categories = ref<{ key: string; label: string }[]>([])
const functions = ref<FunctionMeta[]>([])
const activeCat = ref('random')
const loading = ref(false)

onMounted(async () => {
  loading.value = true
  try {
    const { data } = await listFunctions()
    categories.value = data.categories
    functions.value = data.functions
  } finally {
    loading.value = false
  }
})

function functionsOf(cat: string) {
  return functions.value.filter((f) => f.category === cat)
}

function onInsert(snippet: string) {
  emit('insert', snippet)
}
</script>

<style scoped>
.fn-list { display: flex; flex-direction: column; gap: 10px; }
.fn-card {
  border: 1px solid #ebeef5;
  border-radius: 4px;
  padding: 8px 10px;
  background: #fff;
}
.fn-head {
  display: flex; justify-content: space-between; align-items: center;
  margin-bottom: 4px;
}
.fn-name { font-weight: 600; color: #303133; }
.fn-sig {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12.5px; color: #606266; margin-bottom: 2px;
}
.fn-desc { font-size: 12.5px; color: #606266; margin-bottom: 4px; }
.fn-eg {
  display: block;
  background: #f5f7fa;
  padding: 4px 6px;
  border-radius: 3px;
  font-size: 12px;
}
</style>
