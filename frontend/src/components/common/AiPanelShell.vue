<!--
  AiPanelShell —— AI 面板的**共享壳**（规格 §3.1/§3.2）。

  宿主：前后置步骤的 SQL 面板（BankOpDialog，任务 1 接线）与响应模板的 AI 助手
  （AiAssistDrawer，任务 2 接线）。两边各自的数据加载、消息解析、动作编排**全
  不进这里** —— 壳只管「长什么样」，父组件管「是什么」（规格 §3.3）。

  三条不可越界的规矩（都在 scripts/ai-panel-shell.test.mts 里钉着）：

  1. **壳里不许有业务块。** 消息内部（SQL / 样例 / 解释 / 捕获建议 / 思考过程 /
     模板输出…）一律走 `#assistant`，输入区走 `#composer`，横跨两栏的状态条走
     `#top`。理由是 scoped：
     插槽内容在**父组件的模板里**编译、带父组件的 scope id，壳的 scoped 规则
     碰不到它们；反过来，壳自己模板里的元素带壳的 data-v，父组件的 scoped
     规则也碰不到壳。
  2. **壳用到的外部类名必须自带规则。** 本壳模板里原本借用宿主的两个类名，
     搬进独立组件后对它们失效（不报错，只是掉样式）：`db*hint` → `aip-hint`、
     `cc*err-alert` → `aip-err`，见样式块末两条。规格 §5.1。
  3. **类名前缀是 `aip-*`（AI Panel）**，不是从 A 剪切时带来的 `op-ai*`
     （那里的 op 指 operation，壳被抽成共享组件后这个前缀是误导，规格 §5.5）。
     本组件尚未被任何宿主引用，故仓库里两种前缀暂时并存 —— 任务 1/2 接线后消失。
-->
<template>
  <!-- top=6vh：面板比表单弹窗高一截，Element Plus 默认的 15vh 会把页脚
       （回填按钮）顶出视口外，得滚动才够得着。消息区高度用 clamp 跟着视口走，
       见 .aip-stream。 -->
  <el-dialog
    :model-value="modelValue" :title="title" width="min(900px, 94vw)" top="6vh"
    append-to-body :close-on-click-modal="false" class="aip-dialog"
    @update:model-value="emit('update:modelValue', $event)"
  >
    <!-- top：横跨两栏的全宽内容，位置在 .aip-body 之上。
         为什么需要它：A 改造前的「AI 未启用」提示条、B 的「AI 已启用 + 当前生效」
         banner 原本都挂在弹窗 body 顶部、横跨左右两栏；没有这一格的话它们只能塞进
         #composer（右侧输入区之上），宽度被压到右栏 —— A 是**视觉基准**，不能位移。
         不传就整格消失（<slot> 无内容不渲染任何节点），不影响任何一个宿主。 -->
    <slot name="top" />

    <div class="aip-body">
      <!-- 左：历史列（只列宿主认定的那些会话；筛选/未读这类真功能走 #side-actions） -->
      <aside class="aip-side">
        <el-button size="small" :icon="Plus" :disabled="loading" @click="emit('new-conv')">新开窗口</el-button>
        <slot name="side-actions" />
        <p v-if="historyHint" class="aip-hint aip-side-hint">{{ historyHint }}</p>
        <div v-if="convsLoading" class="aip-hint aip-side-hint">载入历史…</div>
        <ul v-else class="aip-conv-list">
          <li v-for="c in safeConvs" :key="c.id">
            <button
              type="button" class="aip-conv" :class="{ 'is-active': c.id === activeConvId }"
              :aria-current="c.id === activeConvId ? 'true' : undefined"
              :disabled="loading" :title="loading ? '生成中，先等这一轮出来' : undefined"
              @click="emit('select-conv', c.id)"
            >
              <span class="aip-conv-title">{{ convTitle(c) }}</span>
              <!-- 轮数只给**打开的那条**：列表接口不返回消息数 -->
              <span class="aip-conv-meta">
                {{ formatConvTime(c.updated_at) || '时间未知' }}<template v-if="c.id === activeConvId"> · {{ activeTurnCount }} 轮</template>
              </span>
            </button>
          </li>
        </ul>
      </aside>

      <!-- 右：会话区 -->
      <section class="aip-main">
        <div class="aip-head">
          <el-tag size="small" :type="MODE_TAG[mode]">{{ MODE_LABEL[mode] }}</el-tag>
          <span class="aip-head-title">{{ headTitle }}</span>
          <el-button v-if="mode === 'browse'" size="small" :disabled="loading"
            :title="loading ? '生成中，先等这一轮出来' : undefined"
            @click="emit('resume-conv')">继续编辑</el-button>
        </div>
        <el-alert v-if="streamError" type="error" :closable="false" :title="streamError" class="aip-err" />

        <div ref="streamEl" class="aip-stream">
          <!-- 空态要**有文案才渲染**：emptyHint 默认 ''，漏传时 `{{ emptyHint }}` 渲出的是
               一个全白的 <p> —— 那是个盒子不是提示，比没有更像页面坏了。A/B 都传了，所以这不
               是当前的 bug，是契约太松：一个新宿主漏传就会静默拿到空白。 -->
          <p v-if="!safeMessages.length && emptyHint" class="aip-hint aip-empty">{{ emptyHint }}</p>
          <div v-for="(m, i) in safeMessages" :key="m.key" class="aip-msg" :class="`is-${m.role}`">
            <div class="aip-msg-role">{{ m.role === 'user' ? '我' : 'AI' }}</div>
            <div class="aip-msg-body">
              <!-- user：原文留在壳里渲染（两侧没有业务差异）；
                   assistant：整块交给宿主，它才知道这条消息「是什么」。 -->
              <div v-if="m.role === 'user'" class="aip-user-text">{{ m.userText }}</div>
              <slot v-else name="assistant" :msg="m" :index="i" />
            </div>
          </div>
          <p v-if="loading && loadingHint" class="aip-hint aip-empty">{{ loadingHint }}</p>
        </div>

        <slot name="composer" />
      </section>
    </div>
    <template v-if="$slots.footer" #footer>
      <slot name="footer" />
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import { Plus } from '@element-plus/icons-vue'
import {
  convTitle, formatConvTime,
  type AiPanelMode, type ConvBriefLike,
} from '@/utils/aiSqlPanel'

/**
 * 壳认识的消息：一行 = 一条，**不含任何业务字段**。
 *
 * 两侧各自的解析函数不同（SQL 侧一个、模板侧另一个），解析结果在**宿主侧**
 * 归一化成这个形状再传进来（规格 §4.3）—— 壳不认识 `SqlTurnView`，
 * 也不认识模板侧的线程消息类型，更不该认识任何一个解析函数。
 */
export interface ShellMessage {
  key: string
  role: 'user' | 'assistant'
  /** 仅 user 侧用：用户原文 */
  userText?: string
}

/**
 * 四态的标签与配色。`last` 刻意写「最近会话」而不是「上次记录」：面板有两种
 * 进入 last 的方式 —— 再点一次入口（确实是「上一次」），或**刚点发送**（会话
 * 编号一落定状态就从 new 翻成 last，这一秒之前根本没有「上次」）。
 * 「上次记录」会让用户以为看到的是别人/上一轮的记录。
 */
const MODE_LABEL = { closed: '已关闭', new: '新会话', last: '最近会话', browse: '历史浏览' } as const
const MODE_TAG = { closed: 'info', new: 'primary', last: 'success', browse: 'warning' } as const

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
  'new-conv': []
  'select-conv': [id: number]
  'resume-conv': []
}>()

// 全部是展示态与导航态，**不含任何数据加载**（规格 §3.2）。默认值给的是
// 「宿主什么都不传」的最小可渲染形态：壳要能被单独打开看骨架，不能炸。
//
// 落成 `props` 变量（而不是裸调）：两个数组 prop 必须走同一个安全取值。`withDefaults`
// 的默认值**只在「宿主不传」时生效** —— 宿主写成 `:messages="maybeNull"` 而 maybeNull
// 是 null 时默认值不接管，于是空态判据直接读 messages.length 会抛 `Cannot read properties of null`
// （抛在渲染期，整块白屏），而 `v-for="c in convs"` 走 renderList 的 else 分支给 `[]`
// **不抛**。同一个 prop 的两种读法一个炸一个不炸，是最难查的那类。
const props = withDefaults(defineProps<{
  /** 开关（v-model） */
  modelValue: boolean
  /** 弹窗标题 */
  title?: string
  /** 四态：closed / new / last / browse（判定在 utils/aiSqlPanel，本壳只显示） */
  mode?: AiPanelMode
  /** 顶栏标题（首条意图 / 数据源说明，各家自己算） */
  headTitle?: string
  /** 消息区空态提示 */
  emptyHint?: string
  /** 左列顶部提示 */
  historyHint?: string
  /**
   * 生成在飞时消息区底部那行提示。**文案归宿主**（A 那边是「AI 正在生成并在本
   * 数据源真实试运行…（期间历史与「继续编辑」锁住）」，与它自己的数据源有关）。
   * 忘了传就不渲染这一行 —— 接线时务必对上，否则提示会静默消失。
   */
  loadingHint?: string
  /** 流上方错误条；空串不渲染 */
  streamError?: string
  /** 生成在飞：锁左列与「继续编辑」 */
  loading?: boolean
  /** 左列会话列表 */
  convs?: ConvBriefLike[]
  /** 左列载入中 */
  convsLoading?: boolean
  /** 高亮的会话（0 = 新窗口） */
  activeConvId?: number
  /** 左列副标题里的「· N 轮」，只对打开的那条有意义 */
  activeTurnCount?: number
  /** 归一化后的消息流 */
  messages?: ShellMessage[]
}>(), {
  title: 'AI 助手',
  mode: 'closed',
  headTitle: '',
  emptyHint: '',
  historyHint: '',
  loadingHint: '',
  streamError: '',
  loading: false,
  convs: () => [],
  convsLoading: false,
  activeConvId: 0,
  activeTurnCount: 0,
  messages: () => [],
})

/**
 * 两个数组 prop 的**唯一**读入口。模板里不再出现裸 prop 名。
 *
 * `?? []` 而不是靠默认值：默认值只管「不传」，管不了「传了 null」。`safeConvs` 与
 * `safeMessages` 刻意写成同款 —— convs 原本不炸是 renderList 恰好兜住的，不是设计。
 */
const safeMessages = computed(() => props.messages ?? [])
const safeConvs = computed(() => props.convs ?? [])

/**
 * 消息区（滚动容器）的元素引用 + 「滚到底」这件事，**归壳**。
 *
 * 为什么不是宿主自己做：容器搬进壳的模板之后，宿主拿不到这个 ref 了。剩下的两条路
 * 都更差 —— 宿主 `document.querySelector('.aip-stream')`（脆：类名一改就静默失效）
 * 或按 `messages.length` 在壳里自动滚（把「什么时候该滚」也收进壳：宿主是**在响应
 * 回来之后**才滚的，自动滚会在用户手动往上翻历史时把他拽回底部）。
 *
 * 所以壳只提供**能力**，触发时机仍由宿主决定（规格 §3.2「壳不含数据加载与时机编排」）。
 */
const streamEl = ref<HTMLElement | null>(null)

async function scrollToEnd() {
  // 等一次 nextTick：调用方几乎都是在「刚改完 messages」的同一段代码里调它，
  // DOM 还没更新，此刻量 scrollHeight 量到的是上一轮的。
  await nextTick()
  const el = streamEl.value
  if (el) el.scrollTop = el.scrollHeight
}

defineExpose({ scrollToEnd })
</script>

<style scoped>
/* ---- 壳的骨架（从前后置步骤的 AI 面板逐字搬来，前缀 op-ai* → aip*）---- */
.aip-body {
  display: flex;
  align-items: stretch;
  gap: 12px;
  min-height: 280px;
}
.aip-side {
  width: 200px;
  flex: none;
  display: flex;
  flex-direction: column;
  gap: 6px;
  border-right: 1px solid var(--el-border-color-lighter);
  padding-right: 10px;
}
.aip-side-hint {
  line-height: 1.5;
}
.aip-conv-list {
  list-style: none;
  margin: 0;
  padding: 0;
  overflow-y: auto;
  /* 与消息区同一条 clamp：历史项多了内部滚，不把面板撑高 */
  max-height: clamp(160px, 30vh, 340px);
  display: flex;
  flex-direction: column;
  gap: 4px;
}
/* 历史项用 button 而不是 div：它可聚焦、可回车 —— 「历史浏览」态才有键盘路径 */
.aip-conv {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 2px;
  width: 100%;
  text-align: left;
  background: none;
  border: 1px solid transparent;
  border-radius: 6px;
  padding: 5px 7px;
  cursor: pointer;
}
.aip-conv:hover {
  background: var(--el-fill-color-light);
}
.aip-conv.is-active {
  border-color: var(--mp-color-primary, #2563eb);
  background: var(--el-color-primary-light-9);
}
.aip-conv-title {
  font-size: 12px;
  color: var(--el-text-color-primary);
  line-height: 1.4;
  word-break: break-all;
}
.aip-conv-meta {
  font-size: 11px;
  color: var(--el-text-color-secondary);
}
.aip-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.aip-head {
  display: flex;
  align-items: center;
  gap: 8px;
  min-height: 24px;
}
.aip-head-title {
  font-size: 12px;
  color: var(--el-text-color-secondary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.aip-stream {
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 6px;
  padding: 8px;
  /* 高度跟着视口走：固定 300px 时，矮屏上「回填并试运行」会被顶出视口 */
  height: clamp(160px, 30vh, 340px);
  overflow-y: auto;
  background: var(--el-fill-color-blank);
}
.aip-empty {
  margin: 4px 0;
}
.aip-msg {
  display: flex;
  gap: 8px;
  padding: 6px 0;
}
.aip-msg + .aip-msg {
  border-top: 1px dashed var(--el-border-color-lighter);
}
.aip-msg-role {
  flex: none;
  width: 28px;
  font-size: 11px;
  color: var(--el-text-color-secondary);
  padding-top: 2px;
}
.aip-msg-body {
  flex: 1;
  min-width: 0;
}
.aip-user-text {
  font-size: 12.5px;
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-word;
}

/* ---- 两条本壳自带、外部借来的类名（规格 §5.1）----
   壳搬进独立组件后，壳自己模板里的元素带壳的 data-v，原先在宿主 scoped 块里的
   这两条对它们**不再生效**（不报错，只是掉样式），所以各自改名 + 在这里补一份，
   值照抄宿主现状，别顺手调 —— 视觉基准是改造前的 A 面板。 */
.aip-hint {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
.aip-err {
  margin-top: 6px;
}
</style>
