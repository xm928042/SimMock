<!-- 单表达式调试器：用户输入一个表达式，调用 POST /template/try 返回结果 -->
<template>
  <el-drawer v-model="open" title="试一试（单表达式）" direction="rtl" size="40%">
    <el-form @submit.prevent>
      <el-form-item label="表达式">
        <el-input
          v-model="expr"
          type="textarea"
          :rows="3"
          placeholder="例如 random_int(1, 100) 或 request.query.x"
        />
      </el-form-item>
      <el-form-item>
        <el-button type="primary" :loading="running" @click="onRun">运行</el-button>
      </el-form-item>
    </el-form>

    <template v-if="result">
      <el-divider />
      <div v-if="result.ok">
        <p>类型：<el-tag size="small">{{ result.type }}</el-tag></p>
        <pre class="try-out">{{ JSON.stringify(result.value, null, 2) }}</pre>
      </div>
      <el-alert v-else type="error" show-icon :closable="false">
        <template #title>
          {{ result.error?.code }}：{{ result.error?.message }}
        </template>
      </el-alert>
    </template>
  </el-drawer>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'

import { tryExpression, type TryResult } from '@/api/template'

const props = defineProps<{ visible: boolean }>()
const emit = defineEmits<{ (e: 'update:visible', v: boolean): void }>()

const open = computed({
  get: () => props.visible,
  set: (v) => emit('update:visible', v),
})

const expr = ref('random_int(1, 100)')
const running = ref(false)
const result = ref<TryResult | null>(null)

async function onRun() {
  running.value = true
  try {
    const { data } = await tryExpression({ expression: expr.value })
    result.value = data
  } finally {
    running.value = false
  }
}
</script>

<style scoped>
.try-out {
  background: #1e1e1e;
  color: #d4d4d4;
  padding: 10px 12px;
  border-radius: 4px;
  font-size: 12.5px;
  white-space: pre-wrap;
}
</style>
