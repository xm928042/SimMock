<!--
  个人 AI 配置：从用户菜单打开，选择「全局助手」这类个人动作默认用哪份系统配置。

  权限口径（spec M8）：管理员用 allow_personal_use 决定哪些系统配置可被个人选，
  这里只能看到那部分；项目内动作不受影响，仍按项目自己的配置走。
-->
<template>
  <el-dialog
    v-model="dialogVisible"
    :title="t('aiAssistant.settingsTitle')"
    width="520px"
    append-to-body
    @open="load"
  >
    <p class="pa-hint">{{ t('aiAssistant.settingsHint') }}</p>

    <el-skeleton v-if="loading" :rows="3" animated />

    <el-empty
      v-else-if="!options.length"
      :description="t('aiAssistant.settingsEmpty')"
      :image-size="72"
    />

    <el-radio-group v-else v-model="selected" class="pa-list">
      <el-radio :value="0" class="pa-option">
        {{ t('aiAssistant.settingsDefault') }}
      </el-radio>
      <el-radio v-for="c in options" :key="c.id" :value="c.id" class="pa-option">
        {{ c.name }}
        <span class="pa-model">{{ c.model }}</span>
      </el-radio>
    </el-radio-group>

    <template #footer>
      <el-button @click="dialogVisible = false">{{ t('common.action.cancel') }}</el-button>
      <el-button
        type="primary"
        :loading="saving"
        :disabled="loading || !options.length"
        @click="save"
      >
        {{ t('common.action.save') }}
      </el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { ElMessage } from 'element-plus'

import { listMyAIConfigs, setMyAIConfig, type PersonalAIConfig } from '@/api/aiProviders'
import { useAssistantStore } from '@/stores/assistant'

const props = defineProps<{ visible: boolean }>()
const emit = defineEmits<{ (e: 'update:visible', v: boolean): void }>()

const { t } = useI18n()
const assistant = useAssistantStore()

const loading = ref(false)
const saving = ref(false)
const options = ref<PersonalAIConfig[]>([])
/** 0 = 不指定，交回「按优先级取第一份」；配置 id 从 1 起，不会撞。 */
const selected = ref(0)

const dialogVisible = computed({
  get: () => props.visible,
  set: (v: boolean) => emit('update:visible', v),
})

async function load() {
  loading.value = true
  try {
    options.value = (await listMyAIConfigs()).data
    const current = options.value.find((c) => c.is_default)
    selected.value = current?.id ?? 0
  } catch {
    // 错误提示由 axios 拦截器统一弹；这里只保证对话框不卡在 loading
    options.value = []
  } finally {
    loading.value = false
  }
}

async function save() {
  saving.value = true
  try {
    await setMyAIConfig(selected.value || null)
    // 面板头部的模型名要立刻跟着变，否则用户以为没生效
    await assistant.refreshConfig()
    ElMessage.success(t('aiAssistant.settingsSaved'))
    dialogVisible.value = false
  } catch {
    // 同上：拦截器已提示，保持对话框打开让用户重试
  } finally {
    saving.value = false
  }
}
</script>

<style scoped>
.pa-hint {
  margin: 0 0 12px;
  color: var(--mp-color-text-secondary);
  font-size: 12px;
  line-height: 1.6;
}
.pa-list {
  display: flex;
  flex-direction: column;
  align-items: stretch;
  gap: 6px;
  width: 100%;
}
.pa-option {
  height: auto;
  padding: 6px 8px;
  margin: 0;
  border: 1px solid var(--mp-color-border-light);
  border-radius: var(--mp-radius-sm);
}
.pa-option.is-checked {
  border-color: var(--mp-color-primary);
  background: var(--mp-color-primary-soft);
}
.pa-model {
  margin-left: 6px;
  color: var(--mp-color-text-secondary);
  font-size: 11px;
}
</style>
