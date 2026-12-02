<!--
  品牌标记 · 响应栈。

  两张错位的暖纸白 mock 响应卡；前卡放大一对数据蓝 { } 和状态点。
  卡片是响应，括号是 JSON / 接口，状态点是返回。
  96 视图盒、圆角 22；内描边 rgba(251,250,246,.14) 保留：深色主题侧栏底
  #1d1e22 与墨底 #1b1c20 几乎同色，没有它方框会融进背景。
  favicon.svg 去掉后卡、保留一张卡和括号；侧栏 28px、登录页 54px
  都靠父级 width/height 缩放，不维护第二套组件。
-->
<template>
  <svg
    class="brand-mark"
    viewBox="0 0 96 96"
    aria-hidden="true"
    focusable="false"
  >
    <rect width="96" height="96" rx="22" fill="#1b1c20" />
    <rect
      x="1"
      y="1"
      width="94"
      height="94"
      rx="21"
      fill="none"
      stroke="rgba(251,250,246,.14)"
      stroke-width="2"
    />
    <rect x="18" y="26" width="56" height="36" rx="7" fill="#ece8df" opacity=".30" />
    <rect x="24" y="38" width="56" height="36" rx="7" fill="#ece8df" />
    <path
      d="M44 45C40 45 38 47 38 51C38 53 37 54 35 55C37 56 38 57 38 59C38 63 40 65 44 65"
      fill="none"
      stroke="#2f6690"
      stroke-width="3.2"
      stroke-linecap="round"
      stroke-linejoin="round"
    />
    <path
      d="M56 45C60 45 62 47 62 51C62 53 63 54 65 55C63 56 62 57 62 59C62 63 60 65 56 65"
      fill="none"
      stroke="#2f6690"
      stroke-width="3.2"
      stroke-linecap="round"
      stroke-linejoin="round"
    />
    <circle cx="72" cy="64" r="2.8" fill="#2f6690" />
  </svg>
</template>

<style scoped>
.brand-mark {
  display: block;
}
</style>
