<!--
  兜底变量编辑器（key/value 列表）。

  为什么是列表而不是一个「变量=值」多行文本框：
  - 变量名要和值分栏输入，否则 `${vars.global.token}` 这种带点/带下划线的名字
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
      <!-- 删除槽：只有多行时才显示垃圾桶，但 26px 的槽位始终占住。
           槽位常驻是为了让「新增一行」横条在 1 行 / 多行两种状态下右缘都与
           「值」输入框齐平（横条末尾的 .fb-list-add-gap 同宽）。 -->
      <span class="fb-list-del-slot">
        <el-tooltip v-if="rows.length > 1" content="删除这一行" placement="top">
          <span>
            <button
              type="button"
              class="fb-list-del"
              :disabled="disabled"
              @click="removeRow(i)"
            ><el-icon><Delete /></el-icon></button>
          </span>
        </el-tooltip>
      </span>
    </div>
    <!-- 「新增一行」做成通栏横条：放在与上面各行同一个 row 容器里，左缘与
         「变量名」齐；末尾补一个与删除按钮同宽的占位，右缘才和「值」输入框
         齐平（否则会多出删除按钮的宽度，看着没和上方框对齐）。
         注意必须待 .fb-list-row（横向 flex）里：放进纵向的 .fb-list 时
         flex-basis 管的是高度，宽度会塌成内容宽。 -->
    <div v-if="!disabled" class="fb-list-row">
      <div class="fb-list-add">
        <el-button size="small" class="fb-list-add-btn" @click="addRow">
          <el-icon><Plus /></el-icon>新增一行
        </el-button>
      </div>
      <span class="fb-list-add-gap" aria-hidden="true"></span>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, watch } from 'vue'
import { Delete, Plus } from '@/components/icons'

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
/* 「变量名」与上方操作下拉同宽：取父面板给的 --ad-col-key（cqi 定值，
   面板变宽时一起放大）。不用 40% —— 本容器比面板窄 28px（为对齐序号徽标
   而右移），按各自百分比算会恒定差一截，右缘对不齐。 */
.fb-list-key { flex: 0 0 var(--ad-col-key, 240px); min-width: 0; }
.fb-list-val { flex: 1 1 auto; min-width: 90px; }
/* 新增横条通栏：左缘与「变量名」齐（外层已统一缩进），右缘靠 .fb-list-add-gap
   让出删除按钮的宽度，与「值」输入框右缘齐平。 */
.fb-list-add { flex: 1 1 auto; display: flex; }
.fb-list-add-btn { width: 100%; border-style: dashed; }
.fb-list-add-gap { flex: 0 0 26px; }
/* 删除槽：宽度恒为 26px（与按钮同宽），单行时不放按钮但保留占位，
   保证「新增一行」横条右缘在 1 行 / 多行下都与「值」输入框齐平 */
.fb-list-del-slot {
  flex: 0 0 26px;
  display: flex;
  align-items: center;
  justify-content: flex-end;
}
.fb-list-del {
  border: 1px solid var(--mp-color-border-light, #eef0f3);
  background: var(--mp-color-bg-card);
  border-radius: 4px;
  width: 26px;
  height: 26px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  color: #909399;
  cursor: pointer;
}
.fb-list-del:not(:disabled):hover { color: var(--mp-color-danger); border-color: var(--mp-color-danger); }
.fb-list-del:disabled { cursor: not-allowed; opacity: 0.5; }
.fb-list-hint {
  margin: 0;
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
</style>
