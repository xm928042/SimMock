<!--
  ApiExample 编辑器：响应头 / 状态码 / 模板 / 预览 / 校验 / 函数库。

  设计取舍：
  - 模板用 el-input textarea 而不是 Monaco；M4 先把链路打通，编辑器升级留 V2。
  - 预览实时（debounce 400ms）调用 POST /template/preview。
  - 格式化对 JSON 模板做 JSON.parse + JSON.stringify(2)；非 JSON 跳过。
  - 校验调用 /template/validate；问题列表显示在右下。
-->
<template>
  <div class="example-editor">
    <header class="ee-meta">
      <el-form :inline="true" :model="form" class="meta-form">
        <el-form-item label="名称">
          <el-input v-model="form.name" style="width: 200px" />
        </el-form-item>
        <el-form-item label="状态码">
          <el-input-number v-model="form.status_code" :min="100" :max="599" />
        </el-form-item>
        <el-form-item label="延迟(ms)">
          <el-input-number v-model="form.response_delay" :min="0" :max="60000" />
        </el-form-item>
        <el-form-item label="默认">
          <el-switch v-model="form.is_default" />
        </el-form-item>
      </el-form>

      <div class="meta-toolbar">
        <el-button-group>
          <el-tooltip content="格式化 JSON" placement="bottom">
            <el-button size="small" @click="onFormat">
              <el-icon><magic-stick /></el-icon>
            </el-button>
          </el-tooltip>
          <el-tooltip content="校验" placement="bottom">
            <el-button size="small" @click="onValidate">
              <el-icon><document-checked /></el-icon>
            </el-button>
          </el-tooltip>
          <el-tooltip content="函数库" placement="bottom">
            <el-button size="small" @click="functionVisible = true">
              <el-icon><collection /></el-icon>
            </el-button>
          </el-tooltip>
          <el-tooltip content="试一试" placement="bottom">
            <el-button size="small" @click="tryVisible = true">
              <el-icon><cpu /></el-icon>
            </el-button>
          </el-tooltip>
        </el-button-group>
        <el-button type="primary" :loading="saving" size="small" @click="onSave">
          保存
        </el-button>
        <el-popconfirm title="确认删除该 example？" @confirm="onDelete">
          <template #reference>
            <el-button type="danger" plain size="small">删除</el-button>
          </template>
        </el-popconfirm>
      </div>
    </header>

    <div class="ee-body">
      <section class="ee-left">
        <div class="ee-section-title">响应模板</div>
        <el-input
          v-model="form.response_body"
          type="textarea"
          :rows="20"
          spellcheck="false"
          class="tpl-area"
          @input="schedulePreview"
        />

        <details class="ee-extra">
          <summary>响应头 / 路由匹配条件</summary>
          <kv-editor
            label="响应头 response_headers"
            :model-value="(form.response_headers as any) || {}"
            @update:model-value="form.response_headers = $event"
          />
          <kv-editor
            label="匹配 headers (match_headers)"
            :model-value="(form.match_headers as any) || {}"
            @update:model-value="form.match_headers = $event"
          />
          <kv-editor
            label="匹配 query (match_query)"
            :model-value="(form.match_query as any) || {}"
            @update:model-value="form.match_query = $event"
          />
        </details>
      </section>

      <section class="ee-right">
        <div class="ee-section-title">
          实时预览
          <el-tag v-if="preview?.mode" size="small">模式：{{ preview.mode }}</el-tag>
        </div>

        <!--
          模拟请求上下文：用户在这里填的 method / path / headers / query 等
          会作为预览 / 试一试的 request.* 输入，方便调试 ${request.headers.x}
          这种依赖请求上下文的表达式。改动会自动触发 schedulePreview。
        -->
        <request-context-form
          v-model="requestCtx"
          v-model:open="ctxOpen"
          @update:model-value="schedulePreview"
        />

        <pre v-if="preview?.ok" class="preview-box">{{ formatPreview(preview.output) }}</pre>
        <div v-else-if="preview?.error" class="preview-error">
          <el-alert type="error" :closable="false" show-icon>
            <template #title>
              {{ preview.error.code }}：{{ preview.error.message }}
            </template>
            <p v-if="preview.error.path" class="err-path">
              位置：{{ preview.error.path }}
            </p>
          </el-alert>
        </div>
        <div v-else class="preview-empty">输入模板自动预览</div>

        <div v-if="issues.length" class="ee-issues">
          <div class="ee-section-title">校验结果</div>
          <ul>
            <li v-for="(i, idx) in issues" :key="idx" :class="i.level">
              <strong>[{{ i.code }}]</strong> {{ i.message }}
              <span v-if="i.path">@{{ i.path }}</span>
            </li>
          </ul>
        </div>
      </section>
    </div>

    <function-library
      v-model:visible="functionVisible"
      @insert="onInsertSnippet"
    />
    <try-runner v-model:visible="tryVisible" :request-ctx="requestCtx" />
  </div>
</template>

<script setup lang="ts">
import { reactive, ref, toRaw, watch } from 'vue'
import {
  Collection,
  Cpu,
  DocumentChecked,
  MagicStick,
} from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'

import {
  deleteExample,
  updateExample,
  type ApiExample,
} from '@/api/examples'
import {
  previewTemplate,
  validateTemplate,
  type PreviewResult,
  type RequestCtx,
  type ValidateIssue,
} from '@/api/template'
import FunctionLibrary from './FunctionLibrary.vue'
import TryRunner from './TryRunner.vue'
import KvEditor from './KvEditor.vue'
import RequestContextForm from './RequestContextForm.vue'

const props = defineProps<{ modelValue: ApiExample }>()
const emit = defineEmits<{
  (e: 'saved', value: ApiExample): void
  (e: 'deleted', id: number): void
}>()

const form = reactive<ApiExample>({ ...props.modelValue })
const saving = ref(false)
const preview = ref<PreviewResult | null>(null)
const issues = ref<ValidateIssue[]>([])
const functionVisible = ref(false)
const tryVisible = ref(false)

// 模拟请求上下文：第一次进编辑器时默认 GET /demo + 空 headers/query/body
// 用 ref 而不是 reactive，方便整体替换；初始打开折叠态由 ctxOpen 控制
const requestCtx = ref<RequestCtx>({
  method: 'GET',
  path: '/demo',
  headers: {},
  query: {},
  path_params: {},
  body: '',
  client_ip: '',
})
const ctxOpen = ref(false)

let previewTimer: ReturnType<typeof setTimeout> | null = null

function schedulePreview() {
  if (previewTimer) clearTimeout(previewTimer)
  previewTimer = setTimeout(runPreview, 400)
}

async function runPreview() {
  const tpl = form.response_body ?? ''
  if (!tpl) {
    preview.value = { ok: true, mode: 'text', output: '' }
    return
  }
  try {
    const { data } = await previewTemplate({
      template: tpl,
      mode: 'auto',
      request: requestCtx.value,
    })
    preview.value = data
  } catch {
    preview.value = {
      ok: false,
      mode: 'auto',
      error: { code: 'request_failed', message: '预览接口请求失败' },
    }
  }
}

async function onValidate() {
  const { data } = await validateTemplate({
    template: form.response_body ?? '',
    mode: 'auto',
  })
  issues.value = data.issues
  if (data.ok) ElMessage.success('校验通过')
  else ElMessage.warning(`发现 ${data.issues.length} 个问题`)
}

function onFormat() {
  const tpl = form.response_body ?? ''
  const stripped = tpl.trim()
  if (!stripped.startsWith('{') && !stripped.startsWith('[')) {
    ElMessage.info('当前模板不是 JSON，已跳过格式化')
    return
  }
  try {
    const parsed = JSON.parse(stripped)
    form.response_body = JSON.stringify(parsed, null, 2)
    ElMessage.success('已格式化')
  } catch (e: any) {
    ElMessage.error(`JSON 解析失败：${e?.message || e}`)
  }
}

async function onSave() {
  saving.value = true
  try {
    const payload = toRaw(form)
    const { data } = await updateExample(payload.id, payload)
    ElMessage.success('已保存')
    emit('saved', data)
  } finally {
    saving.value = false
  }
}

async function onDelete() {
  await deleteExample(form.id)
  ElMessage.success('已删除')
  emit('deleted', form.id)
}

function onInsertSnippet(snippet: string) {
  form.response_body = (form.response_body || '') + snippet
  schedulePreview()
}

function formatPreview(out: string | null | undefined): string {
  if (!out) return ''
  const trimmed = out.trim()
  if (trimmed.startsWith('{') || trimmed.startsWith('[')) {
    try {
      return JSON.stringify(JSON.parse(trimmed), null, 2)
    } catch {
      return out
    }
  }
  return out
}

// 第一次进编辑器立刻预览一次
schedulePreview()

// 父组件切换 example 时重置本组件状态
watch(
  () => props.modelValue,
  (next) => {
    Object.assign(form, next)
    preview.value = null
    issues.value = []
    schedulePreview()
  },
)
</script>

<style scoped>
.example-editor {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-height: 0;
}

.ee-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 8px 12px;
  border-bottom: 1px solid #ebeef5;
  gap: 12px;
  flex-wrap: wrap;
}

.meta-form :deep(.el-form-item) { margin-bottom: 0; }
.meta-toolbar { display: flex; align-items: center; gap: 8px; }

.ee-body {
  flex: 1;
  display: flex;
  min-height: 0;
}

.ee-left, .ee-right {
  flex: 1;
  padding: 12px 14px;
  min-width: 0;
  display: flex;
  flex-direction: column;
  min-height: 0;
}

.ee-right { border-left: 1px solid #ebeef5; }

.ee-section-title {
  font-size: 13px;
  font-weight: 600;
  color: #606266;
  margin-bottom: 6px;
  display: inline-flex;
  gap: 6px;
  align-items: center;
}

.tpl-area :deep(textarea) {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12.5px;
}

.preview-box {
  flex: 1;
  margin: 0;
  background: #1e1e1e;
  color: #d4d4d4;
  padding: 10px 12px;
  border-radius: 4px;
  font-size: 12.5px;
  overflow: auto;
}

.preview-empty {
  flex: 1;
  color: #909399;
  font-size: 13px;
  border: 1px dashed #ebeef5;
  border-radius: 4px;
  display: flex;
  align-items: center;
  justify-content: center;
}

.preview-error { margin-bottom: 8px; }
.err-path { margin: 4px 0 0; font-size: 12px; color: #606266; }

.ee-extra {
  margin-top: 12px;
  border: 1px dashed #ebeef5;
  padding: 6px 10px;
  border-radius: 4px;
}

.ee-issues ul {
  list-style: none;
  margin: 0;
  padding: 0;
  font-size: 12.5px;
}
.ee-issues li.error { color: #f56c6c; }
.ee-issues li.warning { color: #e6a23c; }
</style>
