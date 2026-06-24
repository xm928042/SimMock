<!-- 简单的键值对编辑组件，给响应头/匹配条件这种 dict 字段用 -->
<template>
  <div class="kv-editor">
    <div v-if="label" class="kv-label">{{ label }}</div>
    <table class="kv-table">
      <thead>
        <tr>
          <th style="width: 36%">key</th>
          <th>value</th>
          <th style="width: 32px"></th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="(row, idx) in rows" :key="idx">
          <td>
            <el-input v-model="row.k" size="small" placeholder="字段名" @change="emitUp" />
          </td>
          <td>
            <el-input v-model="row.v" size="small" placeholder="值" @change="emitUp" />
          </td>
          <td>
            <el-button link size="small" @click="removeRow(idx)">×</el-button>
          </td>
        </tr>
      </tbody>
    </table>
    <el-button size="small" plain @click="addRow">+ 新增</el-button>
  </div>
</template>

<script setup lang="ts">
import { ref, watch } from 'vue'

const props = defineProps<{
  label: string
  modelValue: Record<string, string>
}>()
const emit = defineEmits<{
  (e: 'update:modelValue', v: Record<string, string>): void
}>()

const rows = ref<{ k: string; v: string }[]>(
  Object.entries(props.modelValue || {}).map(([k, v]) => ({
    k,
    v: String(v ?? ''),
  })),
)

watch(
  () => props.modelValue,
  (next) => {
    rows.value = Object.entries(next || {}).map(([k, v]) => ({
      k,
      v: String(v ?? ''),
    }))
  },
)

function addRow() {
  rows.value.push({ k: '', v: '' })
}
function removeRow(idx: number) {
  rows.value.splice(idx, 1)
  emitUp()
}
function emitUp() {
  const out: Record<string, string> = {}
  for (const r of rows.value) {
    if (r.k.trim()) out[r.k.trim()] = r.v
  }
  emit('update:modelValue', out)
}
</script>

<style scoped>
.kv-editor { margin: 8px 0 12px; }
.kv-label {
  font-size: 12px;
  color: #606266;
  margin-bottom: 4px;
  font-weight: 500;
}
.kv-table {
  width: 100%;
  border-collapse: collapse;
  margin-bottom: 6px;
  font-size: 12.5px;
}
.kv-table th, .kv-table td {
  border: 1px solid #ebeef5;
  padding: 3px 4px;
}
.kv-table th {
  background: #fafafa;
  font-weight: 500;
  color: #909399;
}
</style>
