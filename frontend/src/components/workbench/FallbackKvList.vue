<!--
  兜底变量编辑器（key/value 列表）。

  为什么是列表而不是一个「变量=值」多行文本框：
  - 变量名要和值分栏输入，否则 `${vars.bank.token}` 这种带点/带下划线的名字
    很容易被误解析
  - 后端 fallback 是 Record<string, any>，本来就按对键值存，列表与存储同构

  行为约定：
  - 恒定至少 1 行（删到最后一行会补回一个空行，不给「0 行」状态）
  - 某行 key 与 value 都为空 → 不写入 fallback（「为空就没有」）
  - key 重复 → 后出现的覆盖前面的（与 Record 语义一致）
-->
<template>
  <div class="fb-list">
    <div v-for="(row, i) in rows" :key="i" class="fb-list-row">
      <el-input
        :model-value="row.key"
        size="small"
        placeholder="变量名"
        class="fb-list-key"
        :disabled="disabled"
        @update:model-value="(v: string) => setCell(i, 'key', v)"
      />
      <el-input
        :model-value="row.value"
        size="small"
        placeholder="值"
        class="fb-list-val"
        :disabled="disabled"
        @update:model-value="(v: string) => setCell(i, 'value', v)"
      />
      <el-tooltip :content="rows.length > 1 ? '删除这一行' : '至少保留一行（清空即不生效）'" placement="top">
        <span>
          <button
            type="button"
            class="fb-list-del"
            :disabled="disabled"
            @click="removeRow(i)"
          ><el-icon><Delete /></el-icon></button>
        </span>
      </el-tooltip>
    </div>
    <el-button v-if="!disabled" size="small" text type="primary" @click="addRow">
      <el-icon><Plus /></el-icon>新增一行
    </el-button>
    <p v-if="!rows.some((r) => r.key.trim())" class="fb-list-hint">
      全为空则不生效：这一步失败时不会注入任何变量。
    </p>
  </div>
</template>

<script setup lang="ts">
import { ref, watch } from 'vue'
import { Delete, Plus } from '@element-plus/icons-vue'

interface Row { key: string; value: string }

const props = defineProps<{
  /** 兜底变量（与父级 step.fallback 同一引用语义：改了就 emit 回去） */
  modelValue?: Record<string, unknown> | null
  disabled?: boolean
}>()

const emit = defineEmits<{ (e: 'update:modelValue', v: Record<string, unknown> | undefined): void }>()

/** 至少 1 行；无内容时给一个空行 */
const rows = ref<Row[]>(toRows(props.modelValue))

function toRows(src: Record<string, unknown> | null | undefined): Row[] {
  const entries = src && typeof src === 'object' ? Object.entries(src) : []
  if (!entries.length) return [{ key: '', value: '' }]
  return entries.map(([key, value]) => ({ key, value: value == null ? '' : String(value) }))
}

/** 行变化 → 回写 Record：整行为空的不写；key 重复后者覆盖前者 */
function push() {
  const out: Record<string, unknown> = {}
  for (const r of rows.value) {
    const k = r.key.trim()
    if (!k) continue
    out[k] = r.value
  }
  emit('update:modelValue', Object.keys(out).length ? out : undefined)
}

function setCell(i: number, field: 'key' | 'value', v: string) {
  const row = rows.value[i]
  if (!row) return
  row[field] = v
  push()
}
function addRow() {
  rows.value.push({ key: '', value: '' })
}
function removeRow(i: number) {
  rows.value.splice(i, 1)
  // 最少 1 行：删光了就补一个空行，而不是留 0 行的空态
  if (!rows.value.length) rows.value.push({ key: '', value: '' })
  push()
}

// 外部换了一个 step（例如切了模板/接口）→ 重建行
watch(() => props.modelValue, (v) => { rows.value = toRows(v) })
</script>

<style scoped>
.fb-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  align-items: flex-start;
}
.fb-list-row {
  display: flex;
  align-items: center;
  gap: 6px;
  width: 100%;
}
.fb-list-key { flex: 0 1 40%; min-width: 90px; }
.fb-list-val { flex: 1 1 50%; min-width: 90px; }
.fb-list-del {
  border: 1px solid var(--mp-color-border-light, #eef0f3);
  background: #fff;
  border-radius: 4px;
  width: 26px;
  height: 26px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  color: #909399;
  cursor: pointer;
  flex: 0 0 auto;
}
.fb-list-del:not(:disabled):hover { color: #f56c6c; border-color: #f56c6c; }
.fb-list-del:disabled { cursor: not-allowed; opacity: 0.5; }
.fb-list-hint {
  margin: 0;
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
</style>
