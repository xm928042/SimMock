<!--
  全局变量页：项目级手动变量的独立管理页，复用 bank-variables 接口。

  约定：
  - 值列默认调 masked=true，显示掩码；“查看”拉明文（成员权限，403 则 toast）。
  - 新建/编辑/删除走既有 bank-variables 接口；来源列只读展示，不可编辑。
  - 编辑时若值尚未明文，先拉明文再开弹窗，避免把掩码串当真值存回去。
-->
<template>
  <div class="vars-page">
    <header class="vars-head">
      <div class="vars-title-row">
        <span class="vars-title">全局变量</span>
        <span class="vars-hint">模板用 ${vars.project.名} 引用，值掩码显示</span>
      </div>
      <div class="vars-actions">
        <el-button size="small" :loading="loading" @click="reload()">
          <el-icon><refresh /></el-icon><span>刷新</span>
        </el-button>
        <el-button v-if="canEdit" size="small" type="primary" @click="openDialog()">
          <el-icon><plus /></el-icon><span>新建变量</span>
        </el-button>
      </div>
    </header>

    <el-table :data="rows" v-loading="loading" size="small" border row-key="id">
      <el-table-column prop="name" label="变量名" min-width="140" />
      <el-table-column label="值" min-width="220" show-overflow-tooltip>
        <template #default="{ row }">
          <span class="vars-value">{{ displayValue(row) }}</span>
          <el-button
            link
            type="primary"
            size="small"
            :loading="revealingId === row.id"
            @click="toggleReveal(row)"
          >
            {{ revealedIds.has(row.id) ? '隐藏' : '查看' }}
          </el-button>
        </template>
      </el-table-column>
      <el-table-column label="来源" width="110">
        <template #default="{ row }">
          <span>{{ row.source || '手动' }}</span>
        </template>
      </el-table-column>
      <el-table-column label="更新时间" width="170">
        <template #default="{ row }">
          <span v-if="row.updated_at" :title="row.updated_at">{{ formatTime(row.updated_at) }}</span>
          <span v-else class="vars-empty">—</span>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="130" fixed="right" align="center">
        <template #default="{ row }">
          <div class="vars-ops">
            <el-tooltip v-if="canEdit" content="编辑" placement="top">
              <button type="button" class="vars-op" @click="openDialog(row)">
                <el-icon :size="18"><edit /></el-icon>
              </button>
            </el-tooltip>
            <el-tooltip v-if="canEdit" content="删除" placement="top">
              <button type="button" class="vars-op is-danger" @click="onDelete(row)">
                <el-icon :size="18"><delete /></el-icon>
              </button>
            </el-tooltip>
            <span v-if="!canEdit" class="vars-empty">只读</span>
          </div>
        </template>
      </el-table-column>
    </el-table>

    <!-- 新建/编辑对话框：三字段 + 来源只读行（照抄 DataBankDrawer 变量弹窗） -->
    <el-dialog
      v-model="dialogVisible"
      :title="form.id ? '编辑变量' : '新建变量'"
      width="480px"
      :close-on-click-modal="false"
    >
      <el-form ref="formRef" :model="form" :rules="rules" label-width="80px" size="small">
        <el-form-item label="变量名" prop="name">
          <el-input v-model="form.name" placeholder="字母开头，含字母/数字/下划线" maxlength="100" :disabled="!!form.id" />
        </el-form-item>
        <el-form-item label="值" prop="value">
          <el-input v-model="form.value" type="textarea" :rows="3" />
        </el-form-item>
        <el-form-item label="备注" prop="description">
          <el-input v-model="form.description" type="textarea" :rows="2" maxlength="500" />
        </el-form-item>
        <el-form-item v-if="form.id" label="来源">
          <span class="vars-hint">{{ editingSource || '手动' }}（只读）</span>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button size="small" @click="dialogVisible = false">取消</el-button>
        <el-button size="small" type="primary" :loading="saving" @click="onSave">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { inject, onMounted, ref, watch, type Ref } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage, type FormInstance, type FormRules } from 'element-plus'
import { Delete, Edit, Plus, Refresh } from '@element-plus/icons-vue'
import {
  createVariable,
  deleteVariable,
  listVariables,
  updateVariable,
  type BankVariable,
} from '@/api/bank'
import { confirmAction } from '@/utils/confirm'
import { formatTime } from '@/utils/datetime'

const route = useRoute()
const projectId = ref(Number(route.params.id))
/** 写权限沿用工作台注入：viewer 与公开访客只读，后端写接口另有 403 兜底 */
const canEdit = inject<Ref<boolean>>('canEditProject', ref(true))

const rows = ref<BankVariable[]>([])
const loading = ref(false)
const saving = ref(false)
/** 已明文展示的行 id；掩码行不在此集合 */
const revealedIds = ref<Set<number>>(new Set())
/** 明文缓存（id → 明文值），只在内存里放，不落盘 */
const plainCache = ref<Record<number, string>>({})
const revealingId = ref<number | null>(null)

function displayValue(row: BankVariable): string {
  if (revealedIds.value.has(row.id)) return plainCache.value[row.id] ?? row.value ?? ''
  return row.value ?? ''
}

async function reload() {
  if (!projectId.value) return
  loading.value = true
  try {
    const { data } = await listVariables(projectId.value, true)
    rows.value = data
    // 刷新后掩码可能变化，已揭示的明文缓存一律作废并收回展示，避免脏明文
    revealedIds.value = new Set()
    plainCache.value = {}
  } finally {
    loading.value = false
  }
}

/** 取明文（成员权限；后端 403 则 toast，不依赖全局拦截器避免重复提示） */
async function ensurePlaintext(row: BankVariable): Promise<boolean> {
  if (plainCache.value[row.id] !== undefined) return true
  revealingId.value = row.id
  try {
    const { data } = await listVariables(projectId.value, false, true)
    for (const v of data) plainCache.value[v.id] = v.value ?? ''
    if (plainCache.value[row.id] === undefined) {
      ElMessage.error('未取到该变量的明文，请刷新后重试')
      return false
    }
    return true
  } catch (e: unknown) {
    const status = (e as { response?: { status?: number } })?.response?.status
    ElMessage.error(status === 403 ? '无权查看变量明文' : '加载明文失败，请稍后再试')
    return false
  } finally {
    revealingId.value = null
  }
}

async function revealValue(row: BankVariable) {
  if (await ensurePlaintext(row)) revealedIds.value.add(row.id)
}

function toggleReveal(row: BankVariable) {
  if (revealedIds.value.has(row.id)) revealedIds.value.delete(row.id)
  else void revealValue(row)
}

// ---- 新建/编辑 ----
const dialogVisible = ref(false)
const formRef = ref<FormInstance>()
const form = ref<{ id?: number; name: string; value: string; description: string }>({
  name: '',
  value: '',
  description: '',
})
const editingSource = ref('')
const rules: FormRules = {
  name: [{ required: true, message: '请输入变量名', trigger: 'blur' }],
}

async function openDialog(row?: BankVariable) {
  if (!canEdit.value) return
  if (row) {
    // 先拿明文再开弹窗：否则值框里是掩码串，保存会把掩码当真值写回去
    if (!(await ensurePlaintext(row))) return
    form.value = {
      id: row.id,
      name: row.name,
      value: plainCache.value[row.id] ?? '',
      description: row.description ?? '',
    }
    editingSource.value = row.source || ''
  } else {
    form.value = { name: '', value: '', description: '' }
    editingSource.value = ''
  }
  dialogVisible.value = true
}

async function onSave() {
  if (!formRef.value) return
  const valid = await formRef.value.validate().catch(() => false)
  if (!valid) return
  saving.value = true
  try {
    const f = form.value
    const payload = { name: f.name, value: f.value, description: f.description || undefined }
    if (f.id) await updateVariable(projectId.value, f.id, payload)
    else await createVariable(projectId.value, payload)
    ElMessage.success('变量已保存')
    dialogVisible.value = false
    if (f.id) {
      revealedIds.value.delete(f.id)
      delete plainCache.value[f.id]
    }
    await reload()
  } finally {
    saving.value = false
  }
}

async function onDelete(row: BankVariable) {
  if (!canEdit.value) return
  if (!(await confirmAction(`删除变量「${row.name}」？模板里引用它的位置将取不到值。`, '删除确认'))) return
  await deleteVariable(projectId.value, row.id)
  ElMessage.success('已删除')
  revealedIds.value.delete(row.id)
  delete plainCache.value[row.id]
  await reload()
}

onMounted(() => reload())
watch(
  () => route.params.id,
  (id) => {
    projectId.value = Number(id)
    reload()
  },
)
</script>

<style scoped>
.vars-page {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-height: 0;
}
.vars-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}
.vars-title-row {
  display: flex;
  align-items: baseline;
  gap: 10px;
  min-width: 0;
}
.vars-title {
  font-size: 16px;
  font-weight: 700;
  color: var(--mp-color-text-primary);
  white-space: nowrap;
}
.vars-hint {
  font-size: 12px;
  color: var(--mp-color-text-secondary);
}
.vars-actions {
  display: flex;
  gap: 8px;
  align-items: center;
}
.vars-value {
  margin-right: 8px;
  word-break: break-all;
}
.vars-empty {
  color: var(--mp-color-text-placeholder);
}
.vars-ops {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
}
.vars-op {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  border: none;
  border-radius: var(--mp-radius-md);
  background: transparent;
  color: var(--mp-color-text-secondary);
  cursor: pointer;
}
.vars-op:hover {
  background: var(--mp-color-bg-soft);
  color: var(--mp-color-primary);
}
/* 删除按钮：静止用中性色（原先误继承 .vars-op 的 primary 蓝，看着不像删除），
   红色留给悬停——与全站删除图标口径一致 */
.vars-op.is-danger {
  color: var(--mp-color-text-secondary);
}
.vars-op.is-danger:hover {
  background: #fef2f2;
  color: var(--mp-color-danger);
}
</style>
