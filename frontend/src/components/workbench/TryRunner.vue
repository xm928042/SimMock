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

      <!--
        把"模拟请求上下文"也带进试一试：父组件（ExampleEditor）注入了同一份
        requestCtx，这样表达式里写 request.headers['X-User-Id'] 等也能被求值。
        如果父组件没传，就用空默认。
      -->
      <request-context-form
        v-if="requestCtx"
        v-model="localCtx"
        v-model:open="ctxOpen"
      />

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
import { computed, ref, watch } from 'vue'

import { tryExpression, type RequestCtx, type TryResult } from '@/api/template'
import RequestContextForm from './RequestContextForm.vue'

const props = defineProps<{
  visible: boolean
  requestCtx?: RequestCtx
}>()
const emit = defineEmits<{ (e: 'update:visible', v: boolean): void }>()

const open = computed({
  get: () => props.visible,
  set: (v) => emit('update:visible', v),
})

// 试一试抽屉里可以独立编辑一份 ctx 副本，避免直接改父组件的预览上下文。
// 抽屉每次打开时同步一次父组件最新值，关闭后保留用户在抽屉里改过的状态。
const localCtx = ref<RequestCtx>(cloneCtx(props.requestCtx))
const ctxOpen = ref(false)
watch(
  () => props.visible,
  (v) => {
    if (v) localCtx.value = cloneCtx(props.requestCtx)
  },
)

function cloneCtx(src: RequestCtx | undefined): RequestCtx {
  if (!src) {
    return {
      method: 'GET', path: '/', headers: {}, query: {},
      path_params: {}, body: '', client_ip: '',
    }
  }
  return {
    method: src.method ?? 'GET',
    path: src.path ?? '/',
    headers: { ...(src.headers || {}) },
    query: { ...(src.query || {}) },
    path_params: { ...(src.path_params || {}) },
    body: src.body ?? '',
    client_ip: src.client_ip ?? '',
  }
}

const expr = ref('random_int(1, 100)')
const running = ref(false)
const result = ref<TryResult | null>(null)

async function onRun() {
  running.value = true
  try {
    const { data } = await tryExpression({
      expression: expr.value,
      request: localCtx.value,
    })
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
