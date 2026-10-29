<!--
  资源引用串单元格（2026-10-09）

  ## 为什么抽成组件

  「资源 ID」这一列在**两个地方**都要出现：资源库页的列表、响应编辑器里的
  「选择资源」弹窗。原先它连同 `REF_HINT` / `onCopyRef` / `.al-ref` 样式
  全部内联在 `AssetLibraryView.vue` 里 —— 要在弹窗里显示同样的东西，
  抄第二份就等于给自己埋一个「文案改了一处、另一处没改」的坑。

  ## 显示的是 `asset:<id>` 而不是裸数字

  用户往响应模板「资源」格式正文里要粘的就是这一整串（后端严格口径见
  `services/asset_refs.py::_STRICT_RE`）。只给个 `12`，他还得自己拼语法，
  等于没解决问题。

  ## 点一下复制，且成功要说清复制的是哪一串

  页面上不止一个资源，只弹「已复制」用户不知道复制了谁。
  失败也必须提示 —— 非安全上下文（http 局域网）下 `copyToClipboard` 会抛，
  不提示等于「点了没反应」。

  ## 刻意不做的事

  - **不进权限 gate**：只读用户（viewer / 公开项目访客）同样要在
    响应模板里引用资源，复制不是「操作」。
  - **不用 el-tooltip**：title 属性在窄屏与键盘焦点下都能出提示，
    而这一格本来就窄，塞不下 tooltip 的定位层还容易挡住隔壁列。
-->
<template>
  <button type="button" class="ar-ref" :title="refHint" @click.stop="onCopy">
    {{ refText }}
  </button>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { ElMessage } from 'element-plus'
import { copyToClipboard } from '@/utils/clipboard'

const { t } = useI18n()

const props = defineProps<{ id: number }>()

/** 与 AssetLibraryView 原口径逐字一致（那是它已上线、被用户看着用的文案）；
 *  用 computed 而非模块级常量：切语言时提示要跟着变 */
const refHint = computed(() => t('assets.refHint'))

/**
 * ⚠️ 必须是 `computed`，不能是 `const refText = \`asset:${props.id}\``（2026-10-09 修）
 *
 * ## 缺陷本体：筛选列表后显示与复制都停在**上一行**的 id
 *
 * `const` 的一次性求值是**快照**。`props` 是响应式的，但从这个快照派生出来的
 * 常量不会跟着更新 —— 模板里 `{{ refText }}` 渲染的永远是**实例创建那一刻**的 id。
 *
 * 而 `el-table` 的行默认按**下标**复用（没配 `row-key`）：筛选后行数变、
 * 但位置 0 上的组件实例是被 **patch**（props 更新）而不是重建的。于是
 *
 *   1. 先打开列表，第一行是 `asset:8`
 *   2. 在「资源 ID」框输入 `4` 筛选，后端正确返回 `asset:4`（名字 `180aaf…`）
 *   3. 界面上**名字变成 `180aaf…`（那是 `prop="name"`，响应式，所以对），
 *      而「资源 ID」那一格仍是 `asset:8`** —— 错位的行
 *
 * ## 为什么这不只是显示问题
 *
 * `onCopy` 复制的也是 `refText`。所以**点复制会拿到另一个资源的引用串**，
 * 粘进响应模板就返回了错的图 —— 比显示错更坏，且更难察觉（用户不会怀疑
 * 复制框里的内容）。这是本组件存在的**全部理由**被推翻。
 *
 * 2026-10-09 实测（B 的资源库页 + 「选择资源」弹窗都走这一个组件）：
 * 名字 `180aaf8c03c96ec97cc268589026befa` 的资源后端 id 是 4，界面显示 `asset:8`。
 */
const refText = computed(() => `asset:${props.id}`)

async function onCopy() {
  try {
    // 读 `.value` 取**当下**的 id：这里若写成模块级常量，复制的就是上一行的
    await copyToClipboard(refText.value)
    ElMessage.success(t('assets.refCopied', { ref: refText.value }))
  } catch {
    // 非安全上下文/旧浏览器下 copyToClipboard 会抛；不提示等于点了没反应
    ElMessage.error(t('common.copy.failed'))
  }
}
</script>

<style scoped>
/* 等宽显示：它是一段代码，不是一串数字。
   仓里没有全局等宽类（`.mono` 是 ProjectListView 的 scoped），
   所以按各组件既有口径就地写一条（与 TemplateEditor/MatchCondRow 同一份
   font-family）；原生 button 的边框/背景全抹掉。 */
.ar-ref {
  padding: 0;
  border: none;
  background: none;
  cursor: pointer;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12px;
  line-height: 1.4;
  color: var(--mp-color-primary);
}
.ar-ref:hover {
  text-decoration: underline;
}
</style>