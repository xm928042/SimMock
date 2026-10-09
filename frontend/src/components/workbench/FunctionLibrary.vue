<!--
  函数库抽屉：分类 tab + 函数卡片，点「插入」把示例片段抛回编辑器并自动收起抽屉。

  2026-06 调整：原先「运行表达式」放在 TryRunner（试一试抽屉）里，与
  「测试请求」按钮挤一起；语义割裂，用户分不清哪个按钮做什么。
  现在把「运行表达式」搬到本抽屉底部 —— 上面是函数列表，下面就近试运行，
  形成「查函数 → 复制示例 → 当场试一下」的闭环。
  同一次调整里，「插入」也改成插入即关抽屉：动作链「查函数 → 插入 → 接着
  改模板」不该被留在原地挡着的抽屉截断（「试运行」不关，结果还在输出区看）。
-->
<template>
  <el-drawer
    v-model="open"
    title="内置函数库"
    direction="rtl"
    size="40%"
    @closed="emit('closed')"
  >
    <div class="fn-search">
      <el-input
        v-model="keyword"
        placeholder="搜索函数名或说明，如 zipcode / 身份证 / iban"
        clearable
      />
      <div class="fn-search-count">
        {{ functionsOf(activeCat).length }} / {{ totalOf(activeCat) }} 条
      </div>
    </div>

    <el-tabs v-model="activeCat" v-loading="loading">
      <el-tab-pane
        v-for="cat in categories"
        :key="cat.key"
        :label="cat.label"
        :name="cat.key"
      >
        <div class="fn-list">
          <div
            v-for="fn in functionsOf(cat.key)"
            :key="fn.name"
            class="fn-card"
          >
            <div class="fn-head">
              <span class="fn-name">{{ fn.name }}</span>
              <div class="fn-head-actions">
                <el-button size="small" plain @click="onTry(fn.example)">试运行</el-button>
                <el-button size="small" type="primary" plain @click="onInsert(fn.example)">插入</el-button>
              </div>
            </div>
            <div class="fn-sig">{{ fn.signature }}</div>
            <div class="fn-desc">{{ fn.description }}</div>
            <code class="fn-eg">{{ fn.example }}</code>
          </div>
        </div>
      </el-tab-pane>
    </el-tabs>

    <!--
      表达式即试：放到 el-drawer 的 #footer 插槽里。
      之前直接写在主体最下面会被超长函数列表顶到视口外，
      用户得反复滚动才能看到，不直观。footer 插槽是粘性底部，
      列表怎么滚都不会盖住它。
    -->
    <template #footer>
      <section class="expr-runner">
        <div class="expr-title">运行表达式</div>
        <div class="expr-hint">
          运行裸表达式，例如 <code>random_int(1,100)</code> 或
          <code>request.query.x</code>；也支持直接粘 <code>${'$'}{...}</code>
          模板片段（运行时会自动剥外壳）。在 JSON 响应模板里，表达式值需用引号
          包裹（如 <code>"${'$'}{random_int(1,100)}"</code>），整段表达式会自动还原为原始类型。
        </div>
        <el-input
          v-model="expr"
          type="textarea"
          :rows="2"
          placeholder="例如 random_int(1, 100) 或 request.query.x"
        />
        <div class="expr-actions">
          <el-button type="primary" plain :loading="running" @click="onRun">运行</el-button>
        </div>
        <template v-if="result">
          <el-divider class="expr-divider" />
          <div v-if="result.ok" class="expr-ok">
            <span class="expr-type">类型：<el-tag size="small">{{ result.type }}</el-tag></span>
            <body-preview-box :text="formatResult(result.value)" format="auto" max-height="180px" />
          </div>
          <el-alert v-else type="error" show-icon :closable="false">
            <template #title>{{ result.error?.code }}：{{ result.error?.message }}</template>
          </el-alert>
        </template>
      </section>
    </template>
  </el-drawer>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import {
  listFunctions,
  tryExpression,
  type FunctionMeta,
  type RequestCtx,
  type TryResult,
} from '@/api/template'
import BodyPreviewBox from '@/components/common/BodyPreviewBox.vue'

const props = defineProps<{
  visible: boolean
  /** 父组件 ExampleEditor 的模拟请求上下文：用作表达式里 ${request.*} 的取值来源 */
  requestCtx?: RequestCtx
}>()
const emit = defineEmits<{
  (e: 'update:visible', v: boolean): void
  (e: 'insert', snippet: string): void
  /**
   * 抽屉关闭动画已结束（透传 el-drawer 的 closed）。
   * 父组件监听它把焦点还给模板编辑器 —— 必须等 closed 而不是 visible 变 false：
   * 关闭瞬间 element-plus 的 focus-trap 才刚把焦点归还给触发按钮，
   * 那时抢焦点会被 trap 覆盖掉。
   */
  (e: 'closed'): void
}>()

const open = computed({
  get: () => props.visible,
  // 重新打开时清掉搜索词：上一次留下的 "zipcode" 会让这次打开的抽屉
  // 只剩一条，用户以为函数库坏了。
  set: (v) => {
    if (v && !props.visible) keyword.value = ''
    emit('update:visible', v)
  },
})

const categories = ref<{ key: string; label: string }[]>([])
const functions = ref<FunctionMeta[]>([])
const activeCat = ref('random')
const loading = ref(false)
/** 函数库搜索词。faker 分类有 288 条，没这个基本没法用 */
const keyword = ref('')

onMounted(async () => {
  loading.value = true
  try {
    const { data } = await listFunctions()
    categories.value = data.categories
    functions.value = data.functions
  } finally {
    loading.value = false
  }
})

/**
 * 当前分类下的函数，按搜索词过滤。
 *
 * 搜索是 faker 放开到全集之后的必需品：那个分类有 288 条，不搜的话翻到
 * `zipcode_in_state` 要滚过 250 多张卡片。匹配函数名与说明两处 —— 用户
 * 找 `state` 时可能只记得「州」，找 `iban` 时只记得「银行账号」。
 */
function functionsOf(cat: string) {
  const list = functions.value.filter((f) => f.category === cat)
  const kw = keyword.value.trim().toLowerCase()
  if (!kw) return list
  return list.filter(
    (f) =>
      f.name.toLowerCase().includes(kw) ||
      f.description.toLowerCase().includes(kw),
  )
}

/** 该分类的条目总数（搜索前），给「N / M 条」用 */
function totalOf(cat: string) {
  return functions.value.filter((f) => f.category === cat).length
}

function onInsert(snippet: string) {
  // 插入即关抽屉：用户的动作链是「查函数 → 插入 → 接着改模板」。
  // 抽屉继续盖在编辑器前面就把这条链断了（还得再点一次关闭按钮）。
  // 只关「插入」；「试运行」留在原地，因为它的结果要看抽屉底部的输出区。
  emit('insert', snippet)
  open.value = false
}

// 表达式调试：抽屉底部独立区域 ---------------------------
const expr = ref('random_int(1, 100)')
const running = ref(false)
const result = ref<TryResult | null>(null)

/**
 * 后端 /template/try 接口要的是"裸表达式"（random_int(1, 100)），
 * 而函数库里展示的示例为了和"插入到模板"场景一致，全用 ${...} 包了
 * 一层模板字面量。如果原样把 ${...} 灌给后端，会被表达式解析器当成
 * 非法字符报 unexpected char '$' at 0。
 *
 * 这里做最小入口适配：运行前剥外层 ${...}（仅识别 "整段就是一个
 * ${...}" 的情况；用户故意把字面量当字符串混在里面的少见情况不动）。
 */
function unwrapTemplateExpr(raw: string): string {
  const s = (raw || '').trim()
  if (s.startsWith('${') && s.endsWith('}')) {
    // 简单平衡：去掉外层 ${ 和 }，内部允许嵌套花括号
    return s.slice(2, -1).trim()
  }
  return s
}

// 点击某个函数卡的「试运行」：把示例写到表达式框并立刻执行一次，
// 避免用户复制粘贴这一步
async function onTry(snippet: string) {
  expr.value = snippet
  await onRun()
}

async function onRun() {
  running.value = true
  try {
    const ctx: RequestCtx = props.requestCtx || {
      method: 'GET', path: '/', headers: {}, query: {},
      path_params: {}, body: '', client_ip: '',
    }
    const { data } = await tryExpression({
      expression: unwrapTemplateExpr(expr.value),
      request: ctx,
    })
    result.value = data
  } finally {
    running.value = false
  }
}

function formatResult(v: unknown): string {
  if (typeof v === 'string') return v
  try {
    return JSON.stringify(v, null, 2)
  } catch {
    return String(v)
  }
}
</script>

<style scoped>
/* 搜索框常驻在 tab 之上：切分类时不清空，换个分类接着找同一个词 */
.fn-search {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 10px;
}
.fn-search-count {
  flex: none;
  font-size: 12px;
  color: var(--el-text-color-secondary);
  white-space: nowrap;
}
.fn-list { display: flex; flex-direction: column; gap: 10px; }
.fn-card {
  border: 1px solid #ebeef5;
  border-radius: 4px;
  padding: 8px 10px;
  background: #fff;
}
.fn-head {
  display: flex; justify-content: space-between; align-items: center;
  margin-bottom: 4px;
  gap: 8px;
}
.fn-head-actions { display: flex; gap: 6px; }
.fn-name { font-weight: 600; color: #303133; }
.fn-sig {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12.5px; color: #606266; margin-bottom: 2px;
}
.fn-desc { font-size: 12.5px; color: #606266; margin-bottom: 4px; }
.fn-eg {
  display: block;
  background: #f5f7fa;
  padding: 4px 6px;
  border-radius: 3px;
  font-size: 12px;
}

/* 抽屉底部表达式区：和上面列表留出明显间隔，视觉上独立成块 */
.expr-runner {
  /* footer 插槽已经自带上边线和内边距，这里只要轻量背景区分 */
  background: #fafbfc;
  margin: -16px -20px;            /* 抵消 footer 默认 padding，让背景铺满 */
  padding: 12px 20px;
}
.expr-title {
  font-weight: 600;
  color: #303133;
  margin-bottom: 4px;
}
.expr-hint {
  font-size: 12px;
  color: #909399;
  margin-bottom: 6px;
  line-height: 1.5;
}
.expr-hint code {
  background: #ecf5ff;
  color: #409eff;
  padding: 0 4px;
  border-radius: 3px;
  font-size: 11.5px;
}
.expr-actions {
  margin-top: 8px;
  display: flex;
  justify-content: flex-end;
}
.expr-divider { margin: 12px 0 10px; }
.expr-ok { display: flex; flex-direction: column; gap: 6px; }
.expr-type { font-size: 12.5px; color: #606266; }
</style>
