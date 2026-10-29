<!--
  PasswordStrength - 密码强度实时提示

  紧凑展示 5 条规则（长度 / 大写 / 小写 / 数字 / 不含空格），随输入实时切换"满足/未满足"状态。
  设计取舍：
    - 不强行禁用提交按钮（让 ElForm rule 走 validator 报错即可），UI 只做提示
    - 颜色用主题变量，无 emoji；满足时换上 check 图标 + 主色

  典型用法：
    <el-input v-model="form.password" type="password" show-password />
    <password-strength :value="form.password" />
-->
<template>
  <ul class="pw-strength" v-if="value && value.length > 0">
    <li
      v-for="r in rules"
      :key="r.key"
      :class="{ ok: r.passed }"
    >
      <el-icon class="pw-icon">
        <Check v-if="r.passed" />
        <CircleClose v-else />
      </el-icon>
      <span>{{ t(r.labelKey) }}</span>
    </li>
  </ul>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { Check, CircleClose } from '@element-plus/icons-vue'
import { PASSWORD_RULES } from '@/utils/passwordRules'

const props = defineProps<{ value: string }>()
const { t } = useI18n()

/** 把规则跑一遍当前 value，给模板用 passed 状态 */
const rules = computed(() =>
  PASSWORD_RULES.map((r) => ({
    key: r.key,
    labelKey: r.labelKey,
    passed: r.test(props.value || ''),
  })),
)
</script>

<style scoped>
.pw-strength {
  list-style: none;
  margin: 6px 0 0;
  padding: 0;
  display: flex;
  flex-wrap: wrap;
  gap: 6px 14px;
  font-size: 12px;
  color: var(--mp-color-text-secondary);
}
.pw-strength li {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}
.pw-strength li.ok {
  color: var(--mp-color-success, #16a34a);
}
.pw-icon {
  font-size: 12px;
}
</style>
