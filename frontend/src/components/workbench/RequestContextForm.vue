<!--
  模拟请求上下文表单。

  作用：给"预览模板 / 试一试" 提供 request.method / path / headers /
  query / path_params / body / client_ip 几样输入。后端的 build_default_context
  接收的就是这些字段。

  设计取舍：
  - 用 KvEditor 显示 headers / query / path_params，键值都按字符串处理；
    后端在表达式求值阶段不强类型，所以这里也不必区分整型字符串。
  - body 用 textarea，鼓励 JSON；后端 build_default_context 里 body 是原始
    字符串，模板里如果要取字段需要先 ${json_parse(request.body).x}。
  - 折叠默认开，但用户可以收起；折叠态由父组件用 v-model:open 控制。

  发出的 update:modelValue 是 RequestCtx 结构，可直接喂给后端的 preview / try
  接口。
-->
<template>
  <details class="rc-form" :open="open" @toggle="onToggle">
    <summary>
      模拟请求上下文
      <span class="rc-hint">
        预览 / 试一试 会用以下值填充 ${request.*} 表达式
      </span>
    </summary>

    <el-form :inline="true" :model="local" size="small" class="rc-inline">
      <el-form-item label="方法">
        <el-select v-model="local.method" style="width: 110px">
          <el-option v-for="m in METHODS" :key="m" :label="m" :value="m" />
        </el-select>
      </el-form-item>
      <el-form-item label="路径">
        <el-input
          v-model="local.path"
          placeholder="例如 /orders/123"
          style="width: 240px"
        />
      </el-form-item>
      <el-form-item label="客户端 IP">
        <el-input v-model="local.client_ip" placeholder="可选" style="width: 160px" />
      </el-form-item>
    </el-form>

    <kv-editor
      label="请求 headers"
      :model-value="(local.headers as Record<string, string>) || {}"
      @update:model-value="local.headers = $event"
    />
    <kv-editor
      label="请求 query"
      :model-value="(local.query as Record<string, string>) || {}"
      @update:model-value="local.query = $event"
    />
    <kv-editor
      label="路径参数 path_params"
      :model-value="(local.path_params as Record<string, string>) || {}"
      @update:model-value="local.path_params = $event"
    />

    <div class="rc-body">
      <div class="rc-label">请求 body（原始字符串）</div>
      <el-input
        v-model="local.body"
        type="textarea"
        :rows="4"
        placeholder="例如 JSON 字符串；模板里用 ${json_parse(request.body).x} 取字段"
      />
    </div>
  </details>
</template>

<script setup lang="ts">
import { reactive, watch } from 'vue'

import type { RequestCtx } from '@/api/template'
import KvEditor from './KvEditor.vue'
import { applyCtx, ctxSnapshot, normalizeCtx } from '@/utils/requestCtxSync'

const METHODS = ['GET', 'POST', 'PUT', 'DELETE', 'PATCH', 'HEAD', 'OPTIONS']

const props = defineProps<{
  modelValue: RequestCtx
  open?: boolean
}>()
const emit = defineEmits<{
  (e: 'update:modelValue', v: RequestCtx): void
  (e: 'update:open', v: boolean): void
}>()

// 把 props 复制成本地 reactive 以便细粒度编辑；任何字段变化都向上 emit。
// 用 reactive 而不是 ref/computed 主要为了让 KvEditor 这种"v-model 替代"
// 写法更直观（直接给 local.headers 赋值就行）。
const local = reactive<RequestCtx>(normalizeCtx(props.modelValue))

/**
 * 本表单最近一次向上 emit 的快照。
 *
 * 双向同步的护栏：父组件把我们的 emit 回灌成新对象时会再触发下面的
 * props 监听，若不比对就会和 local 的 deep watch 互相触发成环。
 * 同时留一份引用做快路径：父级通常原样回传同一个对象，逐键回灌时不必再
 * JSON.stringify 一遍（大 body 下这是每次击键两次序列化的开销）。
 */
let lastEmittedRef: RequestCtx | null = null
let lastEmitted = ctxSnapshot(local)

// 子→父：local 的任何变更整体同步给父组件。
// 注意：normalizeCtx 会换掉容器字段的引用，顺带断开与 local 的别名。
watch(
  local,
  () => {
    const payload = normalizeCtx(local)
    lastEmittedRef = payload
    lastEmitted = ctxSnapshot(payload)
    emit('update:modelValue', payload)
  },
  { deep: true },
)

// 父→子：父级整对象替换（打开抽屉的 cloneCtx / 智能预填 / 补缺重填 /
// 覆盖重填 / 粘贴导入 / 历史回填 / 日志复现）后把新值灌回表单。
//
// 这条是修「请求体丢失」的关键：早先只有子→父单向镜像，父级换新上下文后
// 表单仍显示旧值，而「测试发送」用的是父级新值；用户此时改任意一个字段，
// deep watch 会把整份旧值（含 body）回灌，请求体被静默丢掉，
// 浏览器发出 content-length: 0，调用日志里请求体为空。
watch(
  () => props.modelValue,
  (v) => {
    // 自己发出的回声：同一个对象，或内容相同（父级克隆过）就别动，
    // 避免与上面的 deep watch 互触发
    if (v === lastEmittedRef) return
    if (ctxSnapshot(v) === lastEmitted) return
    applyCtx(local, v)
  },
  { deep: true },
)

function onToggle(e: Event) {
  const t = e.target as HTMLDetailsElement
  emit('update:open', t.open)
}
</script>

<style scoped>
.rc-form {
  border: 1px dashed #ebeef5;
  padding: 6px 10px;
  border-radius: 4px;
  margin-bottom: 10px;
}

.rc-form > summary {
  cursor: pointer;
  font-size: 13px;
  font-weight: 600;
  color: #606266;
  user-select: none;
}

.rc-hint {
  margin-left: 8px;
  font-weight: normal;
  color: #909399;
  font-size: 12px;
}

.rc-inline :deep(.el-form-item) {
  margin-bottom: 6px;
  margin-top: 6px;
}

.rc-body {
  margin-top: 8px;
}

.rc-label {
  font-size: 12px;
  color: #606266;
  margin-bottom: 4px;
}
</style>
