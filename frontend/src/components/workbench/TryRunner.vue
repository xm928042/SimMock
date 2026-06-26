<!--
  「试一试」抽屉：用模拟请求上下文测一发请求，看本 example 会不会命中。

  设计取舍（2026-06）：
    - 原先这里既能跑「单表达式调试」又能「测命中」，两个动作语义差很多，
      把按钮挤在一起反而让用户分不清。
    - 现在职责拆开：单表达式的运行/调试移到「函数库」抽屉里（那里本来就是
      查可用函数 + 试运行的场景，承上启下）；本抽屉只负责"模拟请求看命中"。
    - 模拟请求上下文（method/path/headers/query/body）依旧是双向同步回
      父组件 ExampleEditor 的 requestCtx，所以编辑器的「实时预览」也会
      使用同一份模拟数据。
-->
<template>
  <el-drawer v-model="open" title="试一试 / 测试请求" direction="rtl" size="40%">
    <div class="ctx-hint">
      在此填入模拟请求字段（与「实时预览」共享），点击底部「测试请求」即可看到
      该请求是否会命中本 Stub、最终会路由到哪个 Stub。
    </div>

    <!-- 模拟请求上下文：本抽屉是唯一编辑入口；默认展开 -->
    <request-context-form
      v-model="localCtx"
      v-model:open="ctxOpen"
    />

    <div class="action-bar">
      <el-tooltip
        :content="exampleId ? '用当前模拟请求测试本 Stub 是否会命中' : '本 Stub 尚未保存，先保存再测试'"
        placement="top"
      >
        <el-button
          type="primary"
          plain
          :loading="matchTesting"
          :disabled="!exampleId"
          @click="onMatchTest"
        >测试请求</el-button>
      </el-tooltip>
    </div>

    <!-- 命中测试结果：抽屉里就近渲染一份；同时通过 @match-result 事件
         回写到父组件，路由匹配卡下方的 alert 也会同步更新 -->
    <el-alert
      v-if="matchResult"
      :type="matchResult.would_be_selected ? 'success' : 'warning'"
      show-icon
      :closable="true"
      class="match-alert"
      @close="matchResult = null"
    >
      <template #title>{{ matchResult.would_be_selected ? '会命中本 Stub' : '不会命中本 Stub' }}</template>
      <div>{{ matchResult.reason }}</div>
      <div v-if="matchResult.selected_example_name && !matchResult.would_be_selected">
        实际将路由到：{{ matchResult.selected_example_name }}
      </div>
    </el-alert>
  </el-drawer>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'

// 命中测试 API：和模板试一试是两件事，单表达式调试已经搬到 FunctionLibrary
import { matchTestExample, type MatchTestResult } from '@/api/examples'
import type { RequestCtx } from '@/api/template'
import { ElMessage } from 'element-plus'
import RequestContextForm from './RequestContextForm.vue'

const props = defineProps<{
  visible: boolean
  requestCtx?: RequestCtx
  /** 当前 example 的 id；为 null 表示用户还没保存过本 example，无法测命中 */
  exampleId?: number | null
  /** 父组件是否有未保存改动；测命中要基于已保存的匹配条件，否则误导 */
  isDirty?: boolean
}>()
const emit = defineEmits<{
  (e: 'update:visible', v: boolean): void
  (e: 'update:requestCtx', v: RequestCtx): void
  /** 把命中测试结果抛回父组件，父组件会在路由匹配卡下方渲染 alert */
  (e: 'match-result', v: MatchTestResult): void
}>()

const open = computed({
  get: () => props.visible,
  set: (v) => emit('update:visible', v),
})

// 抽屉内维护一份 ctx 副本，避免直接改父组件的预览上下文；
// 抽屉每次打开时同步一次父组件最新值
const localCtx = ref<RequestCtx>(cloneCtx(props.requestCtx))
const ctxOpen = ref(true)

watch(
  () => props.visible,
  (v) => {
    if (v) localCtx.value = cloneCtx(props.requestCtx)
  },
)
// 任何变化都回写父组件，让「实时预览」也用同一份数据
watch(
  localCtx,
  (v) => {
    emit('update:requestCtx', v)
  },
  { deep: true },
)

// 切换 example 时清掉旧结论，避免误导
watch(
  () => props.exampleId,
  () => {
    matchResult.value = null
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

const matchTesting = ref(false)
const matchResult = ref<MatchTestResult | null>(null)

async function onMatchTest() {
  if (!props.exampleId) return
  // 有未保存改动时拦截：否则测试用的是上次保存的匹配条件，结论会和
  // 用户当前编辑器里看到的不一致，反而误导
  if (props.isDirty) {
    ElMessage.warning('请先保存当前修改，否则测试基于的是上次保存的匹配条件')
    return
  }
  matchTesting.value = true
  try {
    const { data } = await matchTestExample(props.exampleId, {
      headers: localCtx.value.headers || {},
      query: localCtx.value.query || {},
    })
    matchResult.value = data
    emit('match-result', data)
  } finally {
    matchTesting.value = false
  }
}
</script>

<style scoped>
.ctx-hint {
  font-size: 12px;
  color: #606266;
  background: #f5f7fa;
  border: 1px solid #ebeef5;
  border-radius: 4px;
  padding: 8px 10px;
  margin-bottom: 10px;
  line-height: 1.5;
}

/* 测试请求按钮独立成一行 action-bar：和列表 / 表单留出呼吸空间 */
.action-bar {
  margin: 14px 0 8px;
  display: flex;
  justify-content: flex-end;
}

.match-alert {
  margin-top: 8px;
}
</style>
