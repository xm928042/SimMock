<!--
  AI 模板助手抽屉（2026-08-29 重点功能）。

  用户用自然语言描述想要的 Mock 响应 → 后端生成模板并**本地试运行校验**，
  渲染失败会自动回喂修复。展示渲染状态与示例输出后，一键应用到模板编辑器。
-->
<template>
  <el-drawer
    :model-value="visible"
    title="AI 模板助手"
    size="48%"
    @update:model-value="$emit('update:visible', $event)"
  >
    <el-alert v-if="!aiEnabled" type="info" :closable="false" show-icon class="aa-banner"
      title="AI 助手未启用"
      description="请在后端环境变量配置 MOCKAPI_AI_BASE_URL / MOCKAPI_AI_API_KEY / MOCKAPI_AI_MODEL（OpenAI 兼容协议，支持 DeepSeek/通义/GLM/Kimi 等）。" />
    <template v-else>
      <el-form label-position="top" size="small">
        <el-form-item label="想要什么样的响应？（自然语言描述业务逻辑）" required>
          <el-input v-model="intent" type="textarea" :rows="4"
            placeholder="例如：返回订单列表，含 2-4 条订单；vip 用户返回折扣价 8 折，普通用户原价；订单号用 uuid；金额保留两位小数" />
        </el-form-item>
        <el-form-item label="示例请求体 JSON（可选，用于本地试运行校验）">
          <el-input v-model="bodyText" type="textarea" :rows="4"
            placeholder='例如：{"user": {"id": "u-1", "vip": true}, "amount": 99}' />
        </el-form-item>
        <el-form-item label="示例 Query 参数（可选，每行一个 k=v）">
          <el-input v-model="queryText" type="textarea" :rows="2" placeholder="plan=pro&#10;page=1" />
        </el-form-item>
        <el-form-item v-if="captureVars.length" label="前置步骤捕获的银行变量（生成时会引用，试运行用这些示例值）">
          <div class="aa-vars">
            <el-input v-for="v in captureVars" :key="v" v-model="sampleVars[v]"
              size="small" class="aa-var-input">
              <template #prepend>{{ v }}</template>
            </el-input>
          </div>
        </el-form-item>
      </el-form>

      <div class="aa-actions">
        <el-button type="primary" size="small" :loading="generating" :disabled="!intent.trim()"
          @click="onGenerate">
          <el-icon><magic-stick /></el-icon>生成模板
        </el-button>
        <span v-if="result" class="aa-attempts">
          <el-tag v-if="result.render_ok" type="success" size="small">已本地试运行通过</el-tag>
          <el-tag v-else type="danger" size="small">试运行未通过</el-tag>
          尝试 {{ result.attempts }} 轮
        </span>
      </div>

      <template v-if="result">
        <div v-if="result.error" class="aa-error">
          <el-alert type="error" :closable="false" show-icon :title="result.error" />
        </div>
        <div v-if="result.sample_output" class="aa-section-title">本地试运行输出</div>
        <pre v-if="result.sample_output" class="aa-pre">{{ formatOutput(result.sample_output) }}</pre>
        <div class="aa-section-title">生成的模板</div>
        <pre class="aa-pre aa-tpl">{{ result.template }}</pre>
        <div class="aa-actions">
          <el-button type="primary" size="small" :disabled="!result.render_ok" @click="onApply">
            应用到模板编辑器
          </el-button>
          <span v-if="result.explain" class="aa-explain">{{ result.explain }}</span>
        </div>
      </template>
    </template>
  </el-drawer>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { MagicStick } from '@element-plus/icons-vue'
import {
  aiStatus,
  aiTemplateAssist,
  type AiAssistResult,
} from '@/api/bank'

const props = defineProps<{
  visible: boolean
  projectId: number
  mode: 'json' | 'text'
  currentTemplate: string
  /** 前置步骤会捕获的银行变量名（用于生成时的引用提示与本地试运行） */
  captureVars?: string[]
}>()

const emit = defineEmits<{
  (e: 'update:visible', v: boolean): void
  (e: 'apply', template: string): void
}>()

const aiEnabled = ref(false)
const intent = ref('')
const bodyText = ref('')
const queryText = ref('')
const generating = ref(false)
const result = ref<AiAssistResult | null>(null)
const sampleVars = ref<Record<string, string>>({})

const captureVars = computed(() => props.captureVars || [])

async function loadStatus() {
  try {
    const { data } = await aiStatus(props.projectId)
    aiEnabled.value = data.enabled
  } catch {
    aiEnabled.value = false
  }
}
loadStatus()

function parseKv(text: string): Record<string, string> {
  const out: Record<string, string> = {}
  for (const line of text.split('\n')) {
    const idx = line.indexOf('=')
    if (idx > 0) out[line.slice(0, idx).trim()] = line.slice(idx + 1).trim()
  }
  return out
}

async function onGenerate() {
  generating.value = true
  result.value = null
  try {
    let body: unknown = undefined
    if (bodyText.value.trim()) {
      try {
        body = JSON.parse(bodyText.value)
      } catch {
        ElMessage.error('示例请求体不是合法 JSON')
        return
      }
    }
    const bank: Record<string, string> = {}
    for (const [k, v] of Object.entries(sampleVars.value)) bank[k] = v
    const { data } = await aiTemplateAssist(props.projectId, {
      intent: intent.value,
      mode: props.mode,
      context: {
        method: 'GET',
        path: '/',
        query: parseKv(queryText.value),
        body,
      },
      current_template: props.currentTemplate || undefined,
      sample_vars: { bank, project: {} },
    })
    result.value = data
  } finally {
    generating.value = false
  }
}

function onApply() {
  if (!result.value?.render_ok) return
  emit('apply', result.value.template)
  ElMessage.success('已应用到模板编辑器（记得保存）')
  emit('update:visible', false)
}

function formatOutput(out: string): string {
  try {
    return JSON.stringify(JSON.parse(out), null, 2)
  } catch {
    return out
  }
}
</script>

<style scoped>
.aa-banner {
  margin-bottom: 12px;
}
.aa-actions {
  display: flex;
  align-items: center;
  gap: 10px;
  margin: 10px 0;
}
.aa-attempts {
  font-size: 12px;
  color: var(--el-text-color-secondary);
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.aa-section-title {
  font-size: 13px;
  font-weight: 600;
  margin: 12px 0 6px;
}
.aa-pre {
  background: var(--el-fill-color-light);
  border-radius: 4px;
  padding: 10px;
  font-size: 12px;
  max-height: 260px;
  overflow: auto;
  margin: 0;
  white-space: pre-wrap;
  word-break: break-all;
}
.aa-tpl {
  border: 1px solid var(--el-color-primary-light-7);
}
.aa-error {
  margin-top: 10px;
}
.aa-explain {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
.aa-vars {
  display: flex;
  flex-direction: column;
  gap: 6px;
  width: 100%;
}
.aa-var-input {
  width: 320px;
}
</style>
