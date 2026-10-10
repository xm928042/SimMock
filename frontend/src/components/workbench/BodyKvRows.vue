<!--
  正文/查询串的键值行编辑器（0047）。Params、urlencoded、form-data 三个页签共用。

  ## 为什么不用现成的 KvEditor

  `KvEditor` 的 modelValue 是 `Record<string, string>` —— **dict 表达不了两件事**：
  ① 有序（表单字段的顺序有时是语义）；② 停用（关掉的参数不出现在 URL 里，但用户
  想让它留在表里，改个值再勾回来）。所以这里用有序数组 + enabled。

  ## 为什么这个组件必须是独立的 .vue

  两个源码形状钉子（capture-targets.test.mts）：
  - 它取 `BankOpDialog.vue` 里**第一条** `grid-template-columns`，并断言变量表恰好
    4 个 `role="columnheader"`。本组件的栅格与表头语义放进 BankOpDialog 会直接
    把那条测试打红。
  - `ai-panel-shell.test.mts` 要求 BankOpDialog 模板里每个 `.db-*` 类都有 CSS。
    本组件的类都是自己的，不掺和。
-->
<template>
  <div class="bkr">
    <div class="bkr-row bkr-head">
      <span />
      <span>Key</span>
      <span v-if="mode === 'form_data'">类型</span>
      <span>Value</span>
      <span />
    </div>
    <div v-for="(r, i) in rows" :key="i" class="bkr-row">
      <input
        type="checkbox" :checked="r.enabled" :disabled="readonly"
        :aria-label="`启用第 ${i + 1} 行`"
        @change="onToggle(i, ($event.target as HTMLInputElement).checked)"
      >
      <el-input
        :model-value="r.key" size="small" :disabled="readonly" placeholder="Key"
        :aria-label="`第 ${i + 1} 行字段名`"
        @update:model-value="onKey(i, $event)"
      />
      <el-select
        v-if="mode === 'form_data'" :model-value="r.type ?? 'text'" size="small"
        :disabled="readonly" :aria-label="`第 ${i + 1} 行类型`" class="bkr-type"
        @update:model-value="onType(i, $event)"
      >
        <el-option label="文本" value="text" />
        <el-option label="文件" value="file" />
      </el-select>
      <!-- 文件行：Value 位放资产选择，不放文本输入 -->
      <div v-if="mode === 'form_data' && (r.type ?? 'text') === 'file'" class="bkr-file">
        <span v-if="r.assetName" class="bkr-file-name" :title="r.assetName">{{ r.assetName }}</span>
        <button type="button" class="bkr-file-btn" :disabled="readonly" @click="pickAsset(i)">
          {{ r.assetId ? '更换' : '选择文件' }}
        </button>
      </div>
      <el-input
        v-else :model-value="r.value" size="small" :disabled="readonly" placeholder="Value"
        :aria-label="`第 ${i + 1} 行字段值`"
        @update:model-value="onValue(i, $event)"
      />
      <button
        type="button" class="bkr-del" :disabled="readonly" :aria-label="`删除第 ${i + 1} 行`"
        @click="onRemove(i)"
      >
        <el-icon><delete /></el-icon>
      </button>
    </div>
    <button v-if="!readonly" type="button" class="bkr-add" @click="onAdd">
      <el-icon><plus /></el-icon>{{ mode === 'form_data' ? '新增字段' : '新增参数' }}
    </button>

    <asset-picker v-model="pickerVisible" :project-id="projectId" @pick="onPicked" />
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
// ElMessage 不随 app.use(ElementPlus) 全局注册，必须显式导入（与 BankOpDialog 同）
import { ElMessage } from 'element-plus'
import { Delete, Plus } from '@element-plus/icons-vue'
import AssetPicker from './AssetPicker.vue'
import type { Asset } from '@/api/assets'
import type { BodyFormRow } from '@/utils/httpBodyFormat'

const props = defineProps<{
  modelValue: BodyFormRow[]
  /** params / urlencoded 只有文本列；form_data 多一列类型，文件行走资产库 */
  mode: 'params' | 'urlencoded' | 'form_data'
  projectId: number
  readonly?: boolean
}>()
const emit = defineEmits<{ (e: 'update:modelValue', v: BodyFormRow[]): void }>()

const rows = computed(() => props.modelValue)
const pickerVisible = ref(false)
/** 正在给哪一行选文件。null 表示选择器没开。 */
const pickingIndex = ref<number | null>(null)

function commit(next: BodyFormRow[]) {
  emit('update:modelValue', next)
}
function onToggle(i: number, on: boolean) {
  const next = rows.value.slice()
  next[i] = { ...next[i], enabled: on }
  commit(next)
}
function onKey(i: number, v: string) {
  const next = rows.value.slice()
  next[i] = { ...next[i], key: v }
  commit(next)
}
function onValue(i: number, v: string) {
  const next = rows.value.slice()
  next[i] = { ...next[i], value: v }
  commit(next)
}
function onType(i: number, v: 'text' | 'file') {
  const next = rows.value.slice()
  // 切成文件时先不指资产：让用户显式选一个。留着旧的 assetId 会让他以为
  // 已经配好了，而那个资产可能根本不是他想发的那个。
  next[i] = { ...next[i], type: v, assetId: null, assetName: null }
  commit(next)
}
function onRemove(i: number) {
  const next = rows.value.slice()
  next.splice(i, 1)
  commit(next)
}
function onAdd() {
  commit([...rows.value, { key: '', value: '', enabled: true, type: 'text' }])
}

function pickAsset(i: number) {
  pickingIndex.value = i
  pickerVisible.value = true
}

/**
 * 选中资产。**URL 型一律拒**：它只存地址不存字节，选了对请求体没有任何贡献，
 * 而执行端到那时才 400（用户白配一场）。这里当场拒掉并说清原因。
 */
function onPicked(asset: Asset) {
  const i = pickingIndex.value
  pickingIndex.value = null
  if (i === null) return
  if (asset.kind !== 'upload') {
    ElMessage.warning(`${asset.name} 是外部链接，不保存文件内容，不能作为请求体`)
    return
  }
  const next = rows.value.slice()
  next[i] = { ...next[i], assetId: asset.id, assetName: asset.name }
  commit(next)
}
</script>

<style scoped>
.bkr {
  display: flex; flex-direction: column; gap: 6px;
  /* 与 BankOpDialog 的 .op-fmt-row 同一条理由：喂 EP 的变量而不是压它的规则。
     input 的底色走 var(--el-input-bg-color, var(--el-fill-color-blank)（白），
     把变量在本容器内设成深色，EP 自己的规则生效出来也是深的。 */
  --el-fill-color-blank: #262626;
  --el-input-bg-color: #262626;
  --el-input-border-color: #3e3e3e;
  --el-input-text-color: #d4d4d4;
  --el-input-placeholder-color: #7a7a7a;
}
.bkr-row { display: flex; align-items: center; gap: 6px; }
/* 栅格活在本组件里，不进 BankOpDialog（capture-targets.test.mts 取那里的第一条） */
.bkr-row > :nth-child(1) { flex: 0 0 18px; display: flex; justify-content: center; }
.bkr-row > :nth-child(2) { flex: 1 1 40%; min-width: 0; }
.bkr-row > :nth-child(3) { flex: 1 1 60%; min-width: 0; }
.bkr-row > :nth-child(4) { flex: 0 0 26px; display: flex; justify-content: center; }
/* 键值输入框：与代码卡同配色。EP 的 el-input 默认白底，放在 #1e1e1e 上就是白块。
   box-shadow 用 !important：EP 自己那条 `.el-input__wrapper{box-shadow:0 0 0 1px
   var(--el-input-border-color) inset}` 在实测里赢过了普通特异性的覆盖（连同 background
   一起），浅色 1px 内描边留在深色面上就是一道亮边。 */
.bkr :deep(.el-input__wrapper.el-input__wrapper) {
  background: #262626 !important;
  box-shadow: none !important;
  border: 1px solid #3e3e3e;
  border-radius: 6px;
  padding: 1px 8px;
}
.bkr :deep(.el-input__inner) { color: #d4d4d4; }
.bkr :deep(.el-input__inner::placeholder) { color: #7a7a7a; }
.bkr :deep(.el-input__wrapper:hover) { border-color: #4a4a4a; }
.bkr :deep(.el-input__wrapper.is-focus) { border-color: var(--mp-color-primary, #2563eb); }
.bkr :deep(.el-select__wrapper.el-select__wrapper) {
  background: #262626 !important;
  box-shadow: none !important;
  border: 1px solid #3e3e3e;
  border-radius: 6px;
}
.bkr :deep(.el-select__selected-item) { color: #d4d4d4; font-size: 12px; }
.bkr :deep(.el-select__icon) { color: #9ca3af; }
/* 勾选框：accent-color 让原生 checkbox 跟着深色面走，不再是个白框 */
.bkr input[type="checkbox"] { accent-color: #4b5563; }

.bkr-head { font-size: 11px; color: var(--code-dim, #9ca3af); }
.bkr-head > span { padding-inline: 2px; }
.bkr-type { width: 100%; }
.bkr-file { display: flex; align-items: center; gap: 6px; min-width: 0; }
.bkr-file-name {
  font-size: 12px; color: #d4d4d4; overflow: hidden; text-overflow: ellipsis;
  white-space: nowrap; min-width: 0;
}
.bkr-file-btn {
  border: 1px dashed #3e3e3e; background: none; color: #9cdcfe; font: inherit;
  font-size: 12px; border-radius: 6px; padding: 4px 8px; cursor: pointer; white-space: nowrap;
}
.bkr-file-btn:hover { border-color: #9cdcfe; }
.bkr-del {
  border: 0; background: none; color: #9ca3af; cursor: pointer; padding: 3px;
  border-radius: 4px; display: grid; place-items: center;
}
.bkr-del:hover { color: #f0a0a0; background: rgba(255, 255, 255, 0.08); }
.bkr-add {
  align-self: flex-start; border: 0; background: none; color: #9cdcfe; font: inherit;
  font-size: 12px; cursor: pointer; padding: 4px 2px; display: inline-flex; align-items: center; gap: 4px;
}
</style>
