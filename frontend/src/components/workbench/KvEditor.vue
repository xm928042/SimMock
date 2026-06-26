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
            <el-autocomplete
              v-model="row.k"
              :fetch-suggestions="responseHeaderSuggestions"
              size="small"
              placeholder="字段名（支持联想）"
              clearable
              @select="(v: any) => { row.k = v.value; emitUp() }"
              @change="emitUp"
            />
          </td>
          <td>
            <el-input v-model="row.v" size="small" placeholder="值" @change="emitUp" />
          </td>
          <td>
            <el-button link size="small" type="danger" @click="removeRow(idx)">×</el-button>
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

function entriesFromModel(v: Record<string, string>): { k: string; v: string }[] {
  const entries = Object.entries(v || {}).map(([k, v]) => ({
    k,
    v: String(v ?? ''),
  }))
  // 初始至少有一行空行，方便用户直接输入
  if (entries.length === 0) entries.push({ k: '', v: '' })
  return entries
}

const rows = ref<{ k: string; v: string }[]>(entriesFromModel(props.modelValue))

watch(
  () => props.modelValue,
  (next) => {
    rows.value = entriesFromModel(next)
  },
)

function addRow() {
  rows.value.push({ k: '', v: '' })
}
function removeRow(idx: number) {
  rows.value.splice(idx, 1)
  // 不要变成空行列表，留一行空行方便继续输入
  if (rows.value.length === 0) rows.value.push({ k: '', v: '' })
  emitUp()
}
const RESPONSE_HEADER_SUGGESTIONS = [
  { value: 'Content-Type' },
  { value: 'Content-Length' },
  { value: 'Cache-Control' },
  { value: 'Set-Cookie' },
  { value: 'Access-Control-Allow-Origin' },
  { value: 'Access-Control-Allow-Methods' },
  { value: 'Access-Control-Allow-Headers' },
  { value: 'X-Request-Id' },
  { value: 'X-Trace-Id' },
  { value: 'Location' },
  { value: 'Retry-After' },
  { value: 'WWW-Authenticate' },
]

function responseHeaderSuggestions(query: string, cb: (results: { value: string }[]) => void) {
  const q = query.toLowerCase()
  const filtered = RESPONSE_HEADER_SUGGESTIONS.filter(h => h.value.toLowerCase().includes(q))
  cb(filtered.length > 0 ? filtered : RESPONSE_HEADER_SUGGESTIONS)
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
