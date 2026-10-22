<template>
  <section class="wh-sec">
    <div class="wh-head">
      <div>
        <h3 class="wh-title">Webhook 通知</h3>
        <p class="wh-hint">模板创建/更新/删除/回滚时 POST JSON；secret 写-only，发送带 HMAC-SHA256 签名。</p>
      </div>
      <el-button v-if="!readonly" type="primary" size="small" @click="openCreate">
        <el-icon><Plus /></el-icon>新建 Webhook
      </el-button>
    </div>
    <el-table :data="rows" size="small" v-loading="loading" empty-text="还没有 Webhook">
      <el-table-column prop="url" label="URL" min-width="260" show-overflow-tooltip />
      <el-table-column label="事件" min-width="180">
        <template #default="{ row }">
          <el-tag v-for="e in row.events" :key="e" size="small" class="wh-tag">{{ eventLabel(e) }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column label="签名" width="80">
        <template #default="{ row }">{{ row.has_secret ? '已配置' : '未配置' }}</template>
      </el-table-column>
      <el-table-column label="启用" width="72">
        <template #default="{ row }">
          <el-switch :model-value="row.is_enabled" :disabled="readonly" @change="(v: boolean) => onToggle(row, v)" />
        </template>
      </el-table-column>
      <el-table-column label="操作" width="120">
        <template #default="{ row }">
          <el-button v-if="!readonly" link size="small" type="primary" @click="openEdit(row)">编辑</el-button>
          <el-button v-if="!readonly" link size="small" type="danger" @click="onDelete(row)">删除</el-button>
        </template>
      </el-table-column>
    </el-table>

    <el-dialog v-model="dialogVisible" :title="editingId ? '编辑 Webhook' : '新建 Webhook'" width="560px" append-to-body>
      <el-form label-width="86px">
        <el-form-item label="URL">
          <el-input v-model="draft.url" placeholder="https://example.com/hooks/simmock" />
        </el-form-item>
        <el-form-item label="Secret">
          <el-input v-model="draft.secret" type="password" show-password :disabled="draft.clearSecret"
            :placeholder="editingId ? '留空=不修改；填写=覆盖' : '选填，用于 HMAC-SHA256 签名'" />
          <el-checkbox v-if="editingId" v-model="draft.clearSecret" class="wh-clear">清除已配置的签名密钥</el-checkbox>
        </el-form-item>
        <el-form-item label="事件">
          <el-checkbox-group v-model="draft.events">
            <el-checkbox v-for="e in WEBHOOK_EVENTS" :key="e.value" :value="e.value">{{ e.label }}</el-checkbox>
          </el-checkbox-group>
        </el-form-item>
        <el-form-item label="启用">
          <el-switch v-model="draft.is_enabled" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button size="small" @click="dialogVisible = false">取消</el-button>
        <el-button size="small" type="primary" :loading="saving" @click="onSave">保存</el-button>
      </template>
    </el-dialog>
  </section>
</template>

<script setup lang="ts">
import { onMounted, reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { confirmAction } from '@/utils/confirm'
import { Plus } from '@element-plus/icons-vue'
import {
  WEBHOOK_EVENTS, createWebhook, deleteWebhook, listWebhooks, updateWebhook,
  type ProjectWebhook, type WebhookPayload,
} from '@/api/webhooks'

const props = defineProps<{ projectId: number; readonly?: boolean }>()

const rows = ref<ProjectWebhook[]>([])
const loading = ref(false)
const saving = ref(false)
const dialogVisible = ref(false)
const editingId = ref<number | null>(null)
const draft = reactive({ url: '', secret: '', clearSecret: false, events: ['example.updated'] as string[], is_enabled: true })

function eventLabel(v: string) {
  return WEBHOOK_EVENTS.find((e) => e.value === v)?.label || v
}

async function reload() {
  if (!props.projectId) return
  loading.value = true
  try {
    rows.value = (await listWebhooks(props.projectId)).data
  } catch {
    rows.value = []
  } finally {
    loading.value = false
  }
}

function openCreate() {
  editingId.value = null
  Object.assign(draft, { url: '', secret: '', clearSecret: false, events: ['example.updated'], is_enabled: true })
  dialogVisible.value = true
}

function openEdit(row: ProjectWebhook) {
  editingId.value = row.id
  Object.assign(draft, { url: row.url, secret: '', clearSecret: false, events: [...row.events], is_enabled: row.is_enabled })
  dialogVisible.value = true
}

async function onSave() {
  if (!draft.url.trim()) {
    ElMessage.warning('请填写 Webhook URL')
    return
  }
  if (!draft.events.length) {
    ElMessage.warning('至少订阅一个事件')
    return
  }
  saving.value = true
  try {
    const payload: WebhookPayload = {
      url: draft.url.trim(), events: draft.events, is_enabled: draft.is_enabled,
    }
    if (draft.clearSecret) payload.secret = ''
    else if (draft.secret) payload.secret = draft.secret
    if (editingId.value) await updateWebhook(props.projectId, editingId.value, payload)
    else await createWebhook(props.projectId, payload)
    dialogVisible.value = false
    await reload()
    ElMessage.success('Webhook 已保存')
  } finally {
    saving.value = false
  }
}

async function onToggle(row: ProjectWebhook, v: boolean) {
  try {
    await updateWebhook(props.projectId, row.id, { is_enabled: v })
    row.is_enabled = v
  } catch {
    // 全局拦截器已提示；开关由 :model-value 回弹
  }
}

async function onDelete(row: ProjectWebhook) {
  if (!(await confirmAction(`删除 Webhook ${row.url}？`))) return
  await deleteWebhook(props.projectId, row.id)
  await reload()
}

watch(() => props.projectId, reload)
onMounted(reload)
</script>

<style scoped>
.wh-sec { margin-top: 28px; padding-top: 18px; border-top: 1px solid var(--el-border-color-lighter); max-width: 980px; }
.wh-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; margin-bottom: 12px; }
.wh-title { margin: 0; font-size: 15px; }
.wh-hint { margin: 4px 0 0; font-size: 12px; color: var(--el-text-color-secondary); }
.wh-tag { margin-right: 4px; }
.wh-clear { margin-top: 6px; }
</style>
