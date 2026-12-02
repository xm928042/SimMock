<!--
  字段级异常提示：软底语义色 + 12px + 图标，与全站 el-alert 同一套皮肤。

  ## 为什么封一层而不是各页写 <p class="xxx-err">

  「试一试」Headers、新建操作的 SQL/Body/Headers 原先各写一条普通红字
  （12px、无底色、raw 英文 message），和系统里改版后的紧凑 alert 不是一种东西。
  三条各写一遍样式，改皮肤时必然漏一条 —— 这里只做**结构**（标题 + 行列 + 原因），
  颜色/字号/圆角全部交给 theme.css / dark.css 里的 `.el-alert` 规则，
  不出现第二份色值实现（两份手写实现必漂移）。

  ## 用法

    <inline-error-hint
      :title="'Headers 不是合法 JSON'"
      :location="'第 1 行第 3 列'"
      :detail="'属性名必须用双引号包裹'"
    />

  文案由调用方传入（通常来自 utils/jsonErrorText.ts），本组件不碰 i18n。
-->
<template>
  <el-alert class="mp-inline-hint" :type="tone" :closable="false" show-icon>
    <template #title>
      <span>{{ title }}</span>
      <span v-if="location" class="mp-inline-hint__loc">{{ location }}</span>
    </template>
    <p v-if="detail" class="mp-inline-hint__detail">{{ detail }}</p>
    <slot />
  </el-alert>
</template>

<script setup lang="ts">
withDefaults(defineProps<{
  /** 一句话说清"是什么错"，如「Headers 不是合法 JSON」 */
  title: string
  /** 具体原因（当前语言），可不传 */
  detail?: string
  /** 「第 2 行第 1 列」这类定位，可不传 */
  location?: string
  tone?: 'error' | 'warning'
}>(), {
  detail: '',
  location: '',
  tone: 'error',
})
</script>

<style scoped>
/* 只补布局；字号/底色/图标色由全局 .el-alert 皮肤决定 */
.mp-inline-hint {
  margin-top: 6px;
}

/* 行列是辅助信息：同处标题行，但弱一档，别和结论抢注意力。
   ⚠️ 不要用 opacity 弱化：11px + 0.85 透明度实测把对比度打到 3.95:1（浅）/
   4.34:1（深），低于正文 AA。靠 11px + 400 字重已经足够弱。 */
.mp-inline-hint__loc {
  margin-left: 6px;
  font-size: 11px;
  font-weight: 400;
}

.mp-inline-hint__detail {
  margin: 2px 0 0;
}
</style>
