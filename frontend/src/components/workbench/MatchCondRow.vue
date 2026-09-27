<!-- 匹配条件的一行（表格的一行）。四组（Header/Query/Path/Body）共用。

     为什么要抽出来：ExampleEditor.vue 里四组的行模板高度重复共 111 行
     （该文件已 2383 行），且本次改造要同时改这四份。本组件**不认识分组**——
     分组差异（key 是联想框还是普通框、联想源、placeholder）全部由 props 传入，
     父级也不必知道行内部的判定逻辑。

     样式归属见规格 §3.2：<tr>/<td> 的样式在这里（.mcr-*），
     而 <table>/<th> 的框线在父级——那些元素渲染在父级模板里，
     本组件的 scoped 规则够不到。 -->
<template>
  <tr class="mcr-row">
    <!-- key：联想框或普通输入框，由 keyMode 决定 -->
    <td class="mcr-td mcr-td-key">
      <el-autocomplete
        v-if="keyMode === 'autocomplete'"
        v-model="item.key"
        :disabled="readonly"
        :fetch-suggestions="suggestions"
        :placeholder="keyPlaceholder"
        size="small"
        clearable
        @select="(v: any) => { item.key = v.value }"
      />
      <el-input
        v-else
        v-model="item.key"
        :disabled="readonly"
        :placeholder="keyPlaceholder"
        :title="keyTitle || undefined"
        size="small"
      />
    </td>

    <!-- 运算符 -->
    <td class="mcr-td mcr-td-op">
      <el-select v-model="item.operator" size="small" :disabled="readonly">
        <el-option
          v-for="o in resolvedOptions"
          :key="o.value"
          :label="o.label"
          :value="o.value"
        />
      </el-select>
    </td>

    <!-- 值：存在/不存在不比对值，整格留空 -->
    <td class="mcr-td mcr-td-val">
      <VarInput
        v-if="showsValueInput(item.operator)"
        v-model="item.value"
        plain
        :readonly="readonly"
        :placeholder="matchValuePlaceholder(item.operator)"
        :bank-vars="bankVars"
        :bank-var-sources="bankVarSources"
        :request-ctx="requestCtx"
      />
    </td>

    <!-- 操作：Aa/测 在左，删除在右 -->
    <td class="mcr-td mcr-td-act">
      <div class="mcr-acts">
        <el-tooltip v-if="showsCaseToggle(item.operator)" content="忽略大小写" placement="top">
          <button
            type="button"
            class="ci-toggle"
            :class="{ active: item.caseInsensitive }"
            :disabled="readonly"
            @click="item.caseInsensitive = !item.caseInsensitive"
          >Aa</button>
        </el-tooltip>
        <el-tooltip v-if="showsRegexTest(item.operator)" content="测试正则（浏览器端校验，仅供参考）" placement="top">
          <el-button size="small" link type="primary" @click="testMatchRegex">测</el-button>
        </el-tooltip>
        <!-- 没有辅助控件时撑开左侧，把删除键顶到右边 -->
        <span v-if="!showsCaseToggle(item.operator) && !showsRegexTest(item.operator)" class="mcr-act-gap" />
        <el-button
          v-if="!readonly"
          size="small"
          class="mp-icon-danger"
          link
          aria-label="删除该条件"
          @click="emit('remove')"
        >
          <el-icon><delete /></el-icon>
        </el-button>
      </div>
    </td>
  </tr>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Delete } from '@element-plus/icons-vue'
import VarInput from './VarInput.vue'
import type { RequestCtx } from '@/api/template'
import {
  MATCH_OPERATOR_OPTIONS,
  resolveOperatorOptions,
  matchValuePlaceholder,
  showsCaseToggle,
  showsRegexTest,
  showsValueInput,
  type MatchCond,
} from '@/utils/matchOps'

const props = withDefaults(defineProps<{
  item: MatchCond
  readonly?: boolean
  operatorOptions?: { label: string; value: string }[]
  keyMode?: 'autocomplete' | 'input'
  keyPlaceholder?: string
  keyTitle?: string
  suggestions?: (q: string, cb: (r: { value: string }[]) => void) => void
  bankVars?: string[]
  bankVarSources?: Record<string, string>
  // 必须与 VarInput 的同名 prop 保持同一个 union：TypeScript 里 interface 没有
  // 隐式索引签名，RequestCtx 不能赋值给 Record<string, any>，只标后者会报类型错。
  requestCtx?: RequestCtx | Record<string, any>
}>(), {
  readonly: false,
  // 复制一份，避免调用方就地 mutate 共享的选项集常量
  operatorOptions: () => [...MATCH_OPERATOR_OPTIONS],
  keyMode: 'input',
  keyPlaceholder: '',
  keyTitle: '',
})

const emit = defineEmits<{ (e: 'remove'): void }>()

/** 未知运算符补原值选项，避免下拉空白（见 matchOps.resolveOperatorOptions） */
const resolvedOptions = computed(() =>
  resolveOperatorOptions(props.operatorOptions, props.item.operator),
)

/** 「测」按钮：浏览器端拿样例值试一次正则，仅供参考，不落库 */
async function testMatchRegex() {
  try {
    const { value } = await ElMessageBox.prompt(
      '输入样例值试匹配（浏览器端校验，仅供参考）',
      '正则测试',
      { confirmButtonText: '测试', cancelButtonText: '取消' },
    )
    let hit = false
    try {
      hit = new RegExp(props.item.value || '', props.item.caseInsensitive ? 'i' : '').test(value || '')
    } catch (e: any) {
      ElMessage.error(`正则非法：${e?.message || e}`)
      return
    }
    if (hit) ElMessage.success('命中：样例符合该正则')
    else ElMessage.warning('未命中：样例不符合该正则')
  } catch { /* 用户取消 */ }
}
</script>

<style scoped>
.mcr-td { padding: 3px 4px; vertical-align: middle; }
/* 操作列横向 padding 比别列少 2px，宽度预算见下方 .mcr-acts 的注释 */
.mcr-td-act { padding: 3px 2px; }
.mcr-td :deep(.el-input),
.mcr-td :deep(.el-select),
.mcr-td :deep(.el-autocomplete) { width: 100%; }
/* key 字段名用等宽：header/query/body 的 key 常含 . - _ 等，等宽更好对齐 */
.mcr-td-key :deep(input) {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12.5px;
}
.mcr-acts {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 2px;
}
/* 操作列宽度预算（改这一列前先读）：
 * <col style="width:66px"> 由 ExampleEditor.vue 里 .ee-match-tbl 的四个 colgroup 写死，
 * 配 table-layout: fixed → 列宽不从内容走，单元格内容盒 = 66 - 左右 padding = 58px。
 * 最挤的一行是「正则」：Aa 与「测」同时在场（后端 honor caseInsensitive，故 matches
 * 也要给 Aa 入口，见 matchOps.showsCaseToggle），再加删除键 = **三个**控件：
 *   24(Aa) + 2(gap) + 14(测) + 2(gap) + 14(🗑) = 56px ≤ 62px（66 - 左右 padding 4）
 * 为此把 .mcr-td-act 的 padding 收到 2px、Aa 收到 24px（与设计稿「Aa 24px 方块按钮」一致）、
 * gap 收到 2px、两个 link 按钮去掉边框并收紧 padding（去的是 Element Plus
 * `.el-button.is-link` 那条 1px **透明**边框，视觉无变化，白赚 2px）。
 * **要往这一列再加控件，先把那个 66px 加宽**（四个 colgroup 一起改）：固定列宽下 flex
 * 不会溢出报警，而是把没有文字的 Aa/🗑 压成 0 宽——按钮还在，点不动。 */
.mcr-acts :deep(.el-button.is-link) { padding: 2px 1px; border-width: 0; }
.mcr-act-gap { flex: 1 1 auto; }

/* .ci-toggle 从 ExampleEditor.vue 搬来：scoped 样式只作用于本组件的模板元素，
   按钮渲染在本组件里，留在父级不会命中。
   尺寸由 28px 收到 24px（不是随手改的）：「正则」行现在要同列放下 Aa+测+🗑 三件，
   而操作列 66px 是父级 colgroup 写死的，见 .mcr-acts 上方的宽度预算。24px 与设计稿一致。 */
.ci-toggle {
  width: 24px;
  height: 24px;
  box-sizing: border-box;
  border: 1px solid #dcdfe6;
  border-radius: 4px;
  background: #fff;
  color: #c0c4cc;
  font-size: 12px;
  font-weight: 700;
  font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
  cursor: pointer;
  flex-shrink: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  transition: all .15s;
}
.ci-toggle:hover {
  border-color: #c0c4cc;
  color: #909399;
}
.ci-toggle.active {
  background: #ecf5ff;
  border-color: #409eff;
  color: #409eff;
}
</style>
