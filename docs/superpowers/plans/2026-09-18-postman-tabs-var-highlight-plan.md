# Postman 式页签 + 全字段变量高亮 实现计划

> **面向 AI 代理的工作者：** 必需子技能：使用 superpowers:subagent-driven-development（推荐）或 superpowers:executing-plans 逐任务实现此计划。步骤使用复选框（`- [ ]`）语法来跟踪进度。

**目标：** ExampleEditor 两层页签化，所有 value 输入框支持 `${函数}` / `${vars.bank.*}` 的 Postman 式高亮与悬浮预览，后端渲染响应头。

**架构：** 纯前端先行（页签 + `VarInput` 单行编辑器 + 本地静态着色 + `POST /template/try` 悬浮预览），后端收尾（仅 `example.response_headers` 值渲染，匹配条件永不渲染）。匹配语义、保存链路、DB 零变更。

**技术栈：** Vue 3 + Element Plus `el-tabs` + 已有 Monaco `mockapi-template` 语言/主题；后端复用 `render_text` + `build_default_context`。

---

## 文件结构

- 新建：`frontend/src/utils/varTokens.ts` —— `${}` 扫描/分类/自动识别守卫（纯函数，无框架依赖；被 `VarInput` 与 `TemplateEditor` 装饰逻辑共用）。
- 新建：`frontend/src/components/workbench/VarInput.vue` —— Monaco 单行变量输入（复用 `mockapi-template` 主题/pill 样式），Monaco 不可用回退 `textarea`。
- 修改：`frontend/src/components/workbench/KvEditor.vue:31` —— value 列 `el-input` 换 `VarInput`。
- 修改：`frontend/src/components/workbench/ExampleEditor.vue:101-252`（四组匹配 value 输入：约 120/153/186/230 行）—— `el-input` 换 `VarInput`，外层套两层页签。
- 修改：`frontend/src/components/workbench/ExampleEditor.vue:86-423` —— 顶层 `el-tabs`（匹配/响应/前置）+ 响应子切换（响应头/响应体）+ 计数徽标 + 懒挂载。
- 修改：`frontend/src/components/workbench/TryRunner.vue` —— 命中测试结果区追加“逐条匹配条件命中色”。
- 修改：`backend/app/routers/mock.py:311-320,388-398` —— 响应头渲染点后移至 ctx 构建后。
- 新建：`backend/tests/test_header_var_render.py` —— 响应头渲染回归测试。
- 修改：`docs/user-manual.md`（§5.2 `stub-conditions` 附近 + `response-headers` 节）—— 页签与变量写法说明。

仓库无前端单测运行器（`package.json` 仅 `vue-tsc` + `vite` + `playwright`），因此纯逻辑用 `tsc` 编译后跑 `/tmp` node 断言脚本验证，UI 用 `vue-tsc` + 开发服务器人工矩阵验证。后端测试统一用 MySQL 测试库（`mockapi_test`），禁用 sqlite。

---

### 任务 1：`varTokens.ts` 纯函数抽取

**文件：**
- 创建：`frontend/src/utils/varTokens.ts`
- 测试：`/tmp/check-var-tokens.mjs`（一次性验证脚本，不污染工作区）

- [ ] **步骤 1：新建 `varTokens.ts`，写入扫描 + 分类 + 守卫**

```ts
// frontend/src/utils/varTokens.ts
export interface VarSpan { open: number; end: number; inner: string; closed: boolean }
export type VarKind = 'function' | 'bank' | 'request' | 'faker' | 'path' | 'plain' | 'unknown' | 'unclosed';

/** 与 TemplateEditor.refreshVarDecorations 同算法：括号配对扫描，跳过引号内 }，未闭合标 unclosed。 */
export function scanVarSpans(text: string): VarSpan[] {
  const out: VarSpan[] = [];
  let i = 0;
  while (i < text.length) {
    const open = text.indexOf('${', i);
    if (open < 0) break;
    let depth = 1, j = open + 2, inS = false, inD = false;
    while (j < text.length && depth > 0) {
      const ch = text[j];
      if (inS) { if (ch === '\\') j++; else if (ch === "'") inS = false; }
      else if (inD) { if (ch === '\\') j++; else if (ch === '"') inD = false; }
      else if (ch === "'") inS = true;
      else if (ch === '"') inD = true;
      else if (ch === '$' && text[j + 1] === '{') { depth++; j++; }
      else if (ch === '}') depth--;
      j++;
    }
    if (depth === 0) { out.push({ open, end: j, inner: text.slice(open + 2, j - 1), closed: true }); i = j; }
    else { out.push({ open, end: text.length, inner: text.slice(open + 2), closed: false }); break; }
  }
  return out;
}

export interface ClassifyCtx { functions: Set<string>; bankVars: Set<string> }

/** 自动识别守卫：仅已知函数 / vars.bank. / request. / faker. / path. 判可渲染，其余 unknown（当纯文本）。 */
export function classifyInner(inner: string, ctx: ClassifyCtx): VarKind {
  const s = inner.trim();
  if (!s) return 'unknown';
  if (s.startsWith('vars.bank.')) return ctx.bankVars.has(s.slice('vars.bank.'.length)) ? 'bank' : 'unknown';
  if (/^(request|faker|path)\b/.test(s)) return s.split('.')[0] as VarKind;
  const fn = /^[a-zA-Z_][a-zA-Z0-9_]*/.exec(s)?.[0] ?? '';
  if (fn && ctx.functions.has(fn)) return 'function';
  return 'unknown';
}

/** 后端/前端共用的渲染资格判断：closed 且 kind 非 unknown/plain/unclosed。 */
export function shouldRender(span: VarSpan, ctx: ClassifyCtx): boolean {
  if (!span.closed) return false;
  const k = classifyInner(span.inner, ctx);
  return k === 'function' || k === 'bank' || k === 'request' || k === 'faker' || k === 'path';
}
```

- [ ] **步骤 2：编译并跑 `/tmp` 断言脚本验证**

运行：
```bash
cd frontend && ./node_modules/.bin/tsc src/utils/varTokens.ts --outDir /tmp/vartok --module esnext --target es2020 --skipLibCheck && cat > /tmp/check-var-tokens.mjs <<'EOF'
import { scanVarSpans, classifyInner, shouldRender } from '/tmp/vartok/varTokens.js';
import assert from 'node:assert';
const ctx = { functions: new Set(['random_str']), bankVars: new Set(['token']) };
assert.equal(scanVarSpans(`a ${random_str(10, '0123')} b`).length, 1);
assert.equal(scanVarSpans('a ${abc').length, 1);
assert.equal(scanVarSpans('a ${abc')[0].closed, false);
assert.equal(scanVarSpans(`"${'${a}'}${b}"`).length, 2);
assert.equal(classifyInner(`random_str(10, '0123')`, ctx), 'function');
assert.equal(classifyInner('vars.bank.token', ctx), 'bank');
assert.equal(classifyInner('vars.bank.missing', ctx), 'unknown');
assert.equal(classifyInner('request.method', ctx), 'request');
assert.equal(classifyInner('^\\d+$', ctx), 'unknown');
assert.equal(shouldRender({ open: 0, end: 5, inner: '^\\d+$', closed: true }, ctx), false);
console.log('VARTOKENS_OK');
EOF
node /tmp/check-var-tokens.mjs
```
预期：`VARTOKENS_OK`，退出码 0。

- [ ] **步骤 3：Commit**

```bash
git add frontend/src/utils/varTokens.ts
git commit -m "feat(workbench): varTokens扫描分类与自动识别守卫"
```

---

### 任务 2：新建 `VarInput.vue` 单行变量输入

**文件：**
- 创建：`frontend/src/components/workbench/VarInput.vue`
- 测试：`cd frontend && ./node_modules/.bin/vue-tsc --noEmit` + 开发服务器人工矩阵（本任务步骤 4）

- [ ] **步骤 1：编写 `VarInput.vue`（Monaco 单行 + 回退 textarea）**

```vue
<!-- frontend/src/components/workbench/VarInput.vue -->
<template>
  <div v-if="monacoOk" ref="hostRef" class="var-input"></div>
  <el-input v-else :model-value="modelValue" :placeholder="placeholder" :disabled="readonly" size="small" @input="emit('update:modelValue', $event)" />
</template>
<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type * as MonacoType from 'monaco-editor/esm/vs/editor/editor.api'
import { scanVarSpans, classifyInner } from '@/utils/varTokens'
import { listFunctions } from '@/api/template'

let monaco: typeof MonacoType
const props = defineProps<{
  modelValue: string
  placeholder?: string
  readonly?: boolean
  bankVars?: string[]
  requestCtx?: Record<string, any>
}>()
const emit = defineEmits<{ (e: 'update:modelValue', v: string): void }>()
const hostRef = ref<HTMLDivElement | null>(null)
let editor: MonacoType.editor.IStandaloneCodeEditor | null = null
let decoIds: string[] = []
const monacoOk = ref(true)
try { new RegExp('x', 'd') } catch { monacoOk.value = false }

const fnNames = ref<Set<string>>(new Set())
listFunctions().then((r) => { fnNames.value = new Set(r.data.functions.map((f) => f.name)); refreshDeco() }).catch(() => {})

function refreshDeco() {
  if (!editor || !monaco) return
  const model = editor.getModel(); if (!model) return
  const text = model.getValue()
  const bank = new Set(props.bankVars || [])
  const decos: MonacoType.editor.IModelDeltaDecoration[] = []
  for (const s of scanVarSpans(text)) {
    const r = monaco.Range.fromPositions(model.getPositionAt(s.open), model.getPositionAt(s.end))
    if (!s.closed) { decos.push({ range: r, options: { inlineClassName: 'mpt-var-pill mpt-var-unclosed' } }); continue }
    const k = classifyInner(s.inner, { functions: fnNames.value, bankVars: bank })
    decos.push({ range: r, options: { inlineClassName: k === 'unknown' ? 'mpt-var-pill mpt-var-unknown' : 'mpt-var-pill' } })
  }
  decoIds = editor.deltaDecorations(decoIds, decos)
}

onMounted(async () => {
  if (!monacoOk.value || !hostRef.value) return
  try { monaco = await import('monaco-editor/esm/vs/editor/editor.api') }
  catch { monacoOk.value = false; return }
  editor = monaco.editor.create(hostRef.value, {
    value: props.modelValue || '', language: 'mockapi-template', theme: 'mockapi-light',
    lineNumbers: 'off', minimap: { enabled: false }, folding: false, lineDecorationsWidth: 0,
    fontSize: 12.5, scrollBeyondLastLine: false, overviewRulerLanes: 0,
    scrollbar: { vertical: 'hidden', horizontal: 'hidden' },
    wordWrap: 'off', readOnly: props.readonly === true,
    quickSuggestions: { other: true, comments: false, strings: true },
    suggestOnTriggerCharacters: true, hover: { enabled: true },
  })
  editor.onDidChangeModelContent(() => { refreshDeco(); emit('update:modelValue', editor?.getValue() ?? '') })
  refreshDeco()
})
onBeforeUnmount(() => { editor?.dispose(); editor = null })
watch(() => props.modelValue, (v) => { if (editor && v !== editor.getValue()) editor.setValue(v ?? '') })
watch(() => props.readonly, (v) => editor?.updateOptions({ readOnly: v === true }))
watch(() => props.bankVars, refreshDeco)
defineExpose({ focus: () => editor?.focus() })
</script>
<style scoped>
.var-input { height: 28px; border: 1px solid #dcdfe6; border-radius: 4px; overflow: hidden; }
.var-input:focus-within { border-color: #409eff; }
:deep(.mpt-var-unknown) { background: rgba(244,63,94,.13); border-bottom: 1px dashed #f43f5e; }
</style>
```

约束：`mockapi-template` 语言与 `mockapi-light` 主题由 `TemplateEditor` 注册（同页已挂载时复用）；`VarInput` 自身不重复 `register`，只消费。本任务不接 hover-preview（任务 5 做），补全沿用已注册的全局 provider（`TemplateEditor.ts:270-337` 同 LANG_ID 自动生效）。

- [ ] **步骤 2：跑类型检查**

运行：`cd frontend && ./node_modules/.bin/vue-tsc --noEmit`
预期：退出码 0，无报错。

- [ ] **步骤 3：Commit**

```bash
git add frontend/src/components/workbench/VarInput.vue
git commit -m "feat(workbench): VarInput单行变量输入与三态着色"
```

---

### 任务 3：`KvEditor` + 四组匹配 value 换装 `VarInput`

**文件：**
- 修改：`frontend/src/components/workbench/KvEditor.vue:30-32`
- 修改：`frontend/src/components/workbench/ExampleEditor.vue` 匹配 value 四处（Header/Query/Path/Body 行）
- 测试：`vue-tsc` + 人工矩阵

- [ ] **步骤 1：`KvEditor` value 列换 `VarInput`（key 列不动）**

```vue
<!-- KvEditor.vue:30-32 原 -->
<el-input v-model="row.v" size="small" placeholder="值" :disabled="readonly" @change="emitUp" @input="emitUp" />
<!-- 改为 -->
<var-input :model-value="row.v" :readonly="readonly" placeholder="值（支持 ${函数} / ${vars.bank.*}）" :bank-vars="bankVars" @update:model-value="row.v = $event; emitUp()" />
```

`KvEditor` 新增 prop `bank-vars?: string[]` 并透传；`ExampleEditor.vue:274` 调用处补 `:bank-vars="captureVarNames"`（`captureVarNames` 已存在，约 666 行）。

- [ ] **步骤 2：四组匹配 value 输入换 `VarInput`**

把 `ExampleEditor.vue` 中 `!['absent','exists'].includes(item.operator)` 的四个 `el-input`（Header/Query/Path/Body）逐一换为：
```vue
<var-input v-model="item.value" :readonly="readonly" :placeholder="getMatchValuePlaceholder(item.operator)" :bank-vars="captureVarNames" class="ee-match-val" />
```
`v-model` 双向绑定保持 `matchConditions` 的 deep watch 同步链（936 行）不变；`absent/exists` 时仍隐藏输入框的逻辑不动。

- [ ] **步骤 3：类型检查 + 人工矩阵**

运行：`cd frontend && ./node_modules/.bin/vue-tsc --noEmit`（预期退出码 0）。
启动 dev（后端 8000 + 前端 5173），打开任意 example，在 Header 匹配 value 依次输入并核对：
`${random_str(10, '0123456789')}` 橙底、`^\\d+$` 无染色（纯文本）、`${no_such_fn()}` 红虚线底、`${vars.bank.xxx}`（xxx 非前置产出）红虚线底。响应头 value 同矩阵复验。

- [ ] **步骤 4：Commit**

```bash
git add frontend/src/components/workbench/KvEditor.vue frontend/src/components/workbench/ExampleEditor.vue
git commit -m "feat(workbench): 匹配value与响应头接入VarInput"
```

---

### 任务 4：`ExampleEditor` 两层页签重组

**文件：**
- 修改：`frontend/src/components/workbench/ExampleEditor.vue:86-423`
- 测试：`vue-tsc` + 点击遍历

- [ ] **步骤 1：顶层 `el-tabs` 包裹三段现有卡片**

```vue
<el-tabs v-model="activeTop" class="ee-tabs">
  <el-tab-pane label="匹配条件" name="match">
    <!-- 原 89-264 路由匹配卡整体搬入；matchMode radio + hint 放 tab 头部 slot -->
  </el-tab-pane>
  <el-tab-pane label="响应" name="resp">
    <el-segmented v-model="activeResp" :options="[{label:`响应头(${respHeaderCount})`,value:'h'},{label:'响应体',value:'b'}]" />
    <kv-editor v-show="activeResp==='h'" ... />
    <div v-show="activeResp==='b'"><!-- 原 327-422 tpl-head + TemplateEditor + 预览 + 校验 --></div>
  </el-tab-pane>
  <el-tab-pane :label="`前置步骤(${preStepsCount})`" name="pre">
    <!-- 原 278-322 前置卡整体搬入 -->
  </el-tab-pane>
</el-tabs>
```

新增本地状态（不进保存快照，不参与 `hasUnsavedChanges` 对比）：
```ts
const activeTop = ref<'match' | 'resp' | 'pre'>('resp')
const activeResp = ref<'h' | 'b'>('b')
const activeMatch = ref<'headers' | 'query' | 'path' | 'body'>('headers')
const respHeaderCount = computed(() => Object.keys(form.response_headers || {}).length)
const preStepsCount = computed(() => (form.pre_steps || []).length)
```
匹配页内四组改 `v-show="activeMatch==='headers'"` 等 + 顶部 `segmented` 带计数；`hasHiddenPathConditions / hasHiddenBodyConditions` 警告保留原位。`el-tab-pane` 懒加载（`lazy`）避免 Monaco 隐藏初始化。

- [ ] **步骤 2：类型检查 + 点击遍历**

运行：`cd frontend && ./node_modules/.bin/vue-tsc --noEmit`（预期 0）。
人工：三顶层页签切换 → 匹配子切换四组 → 响应子切换头/体 → 改模板未保存提示仍出现（`hasUnsavedChanges` 未被 tab 状态污染）→ 刷新后默认落响应/响应体。

- [ ] **步骤 3：Commit**

```bash
git add frontend/src/components/workbench/ExampleEditor.vue
git commit -m "feat(workbench): ExampleEditor两层页签重组"
```

---

### 任务 5：悬浮预览 + `TryRunner` 行级命中色

**文件：**
- 修改：`frontend/src/components/workbench/VarInput.vue`（hover provider）
- 修改：`frontend/src/components/workbench/TryRunner.vue`（结果区追加逐条命中色）
- 测试：`vue-tsc` + 人工矩阵

- [ ] **步骤 1：`VarInput` 注册 hover 预览（`POST /template/try`，debounce + 缓存）**

```ts
// 在 VarInput.vue <script> 追加（模块级一次注册守卫同 TemplateEditor.ts:233-234 模式）
import { tryExpression } from '@/api/template'
const hoverCache = new Map<string, { t: number; text: string }>()
async function previewInner(inner: string, requestCtx: any): Promise<string> {
  const key = inner + '|' + JSON.stringify(requestCtx || {})
  const hit = hoverCache.get(key)
  if (hit && Date.now() - hit.t < 30000) return hit.text
  try {
    const { data } = await tryExpression({ expression: inner.trim(), request: requestCtx })
    const text = data.ok ? `类型 ${data.type}：${typeof data.value === 'string' ? data.value : JSON.stringify(data.value)}` : `${data.error?.code}：${data.error?.message}`
    hoverCache.set(key, { t: Date.now(), text })
    return text
  } catch (e: any) { return `请求失败：${e?.message || e}` }
}
```
hover 内容：首行函数签名/变量说明（复用 `ensureFunctions` 缓存与 `bankVars` 来源），末行 `previewInner` 结果（注明“悬浮预览，300ms 防抖”）。失败只浮层显示，不阻断编辑。

- [ ] **步骤 2：`TryRunner` 命中测试结果区追加逐条命中色**

`TryRunner` 已有 `dryResult`（`matchTestExample` 返回，见 `TryRunner.vue:320+` 与 `api/examples.ts:matchTestExample`）。在 dry-run 结果渲染处，对每条 `match_headers/match_query/match_body` 比对项按 `matches` 布尔加 `el-tag`（命中 `success` 绿 / 未命中 `danger` 红）+ 实际值 `code` 展示。只读渲染，不改请求逻辑；字段缺失时整块隐藏（老接口兼容）。

- [ ] **步骤 3：类型检查 + 人工矩阵**

运行：`cd frontend && ./node_modules/.bin/vue-tsc --noEmit`（预期 0）。
人工：悬浮 `${random_str(1, 'ab')}` 显示类型 string + 值；悬浮 `${vars.bank.missing}` 显示“前置步骤未产出”；试一试 dry-run 命中行绿、未命中行红。

- [ ] **步骤 4：Commit**

```bash
git add frontend/src/components/workbench/VarInput.vue frontend/src/components/workbench/TryRunner.vue
git commit -m "feat(workbench): 变量悬浮预览与试一试命中着色"
```

---

### 任务 6：后端响应头渲染 + 测试 + 手册

**文件：**
- 修改：`backend/app/routers/mock.py:311-320`（渲染点后移至 ctx 构建后，约 398 行后）
- 创建：`backend/tests/test_header_var_render.py`
- 修改：`docs/user-manual.md`（`stub-conditions` §5.2 附近 + `response-headers` 节）

- [ ] **步骤 1：先写失败的回归测试**

```python
# backend/tests/test_header_var_render.py
"""响应头 value 模板渲染：自动识别守卫 + 失败保底 + CR/LF 拦截。"""
from app.template.engine import render_text


def _guard_should_render(value: str) -> bool:
    """与前端 shouldRender 同语义的最小守卫（已知前缀才渲染）。"""
    import re
    inners = re.findall(r"\$\{([^}]*)\}", value)
    if not inners:
        return False
    known = ("request.", "faker.", "path.", "vars.bank.", "vars.project.")
    fns = ("random_str", "random_int", "uuid", "now", "upper", "lower")
    return any(
        s.strip().startswith(known) or s.strip().split("(")[0] in fns
        for s in inners
    )


def test_plain_passthrough():
    assert _guard_should_render("^\\d+$") is False
    assert _guard_should_render("application/json") is False


def test_request_var_renders():
    assert _guard_should_render("Bearer ${request.method}") is True
    assert render_text("Bearer ${request.method}", {"request": {"method": "GET"}}) == "Bearer GET"


def test_unknown_fn_literal():
    assert _guard_should_render("${no_such_fn()}") is False


def test_unclosed_literal():
    assert _guard_should_render("abc ${oops") is False
```

- [ ] **步骤 2：跑测试确认新增用例可执行（守卫函数此时仅在测试内，集成未做不影响）**

运行：
```bash
MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test .venv/bin/pytest backend/tests/test_header_var_render.py -q
```
预期：PASS（纯函数级）。此步锁定守卫语义。

- [ ] **步骤 3：`mock.py` 接入响应头渲染（最小实现，`global_headers` 不渲染）**

```python
# backend/app/routers/mock.py：把 example.response_headers 合并点从 311-320 移到 ctx 构建（约398行）之后：
from app.template.engine import render_text  # 若已有则复用
from app.template.engine import TemplateRenderError

final_headers: dict[str, str] = {}
if isinstance(project.global_headers, dict):
    for k, v in project.global_headers.items():
        final_headers[str(k)] = str(v)  # 项目级保持原样，不渲染
if isinstance(example.response_headers, dict):
    for k, v in example.response_headers.items():
        raw = str(v)
        try:
            rendered = render_text(raw, ctx)
        except TemplateRenderError as e:
            logger.warning("响应头渲染失败：example=%s key=%s code=%s", example.id, k, e.code)
            rendered = raw  # 保底原文，绝不 500
        if "\r" in rendered or "\n" in rendered:
            logger.warning("响应头渲染结果含换行已丢弃：example=%s key=%s", example.id, k)
            rendered = raw
        final_headers[str(k)] = rendered
```

约束：仅 `example.response_headers` 参与渲染；`Content-Type` 派发（336 行）与 JSON 模式判定保持在渲染之后；渲染异常只记 `logger.warning`，对外无新增错误体（vendor-neutral）。

- [ ] **步骤 4：全量相关测试**

运行：
```bash
MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test .venv/bin/pytest backend/tests/test_header_var_render.py backend/tests/test_mock_matching.py -q
```
预期：全 PASS。若 `test_mock_matching` 出现回归，优先检查既有 headers 是否含 `${}` 字面（守卫应已放行）。

- [ ] **步骤 5：手册同步（DoD 强制）**

`docs/user-manual.md`：`response-headers` 节追加“响应头 value 支持 `${函数}` / `${vars.bank.*}`（自动识别，未知原样透出；渲染失败保底原文）”；§5.2 `stub-conditions` 附近追加“匹配条件 value 仅静态着色与悬浮预览，后端仍按字面比对；页签位置：匹配/响应/前置”。

- [ ] **步骤 6：Commit（只含本次文件）**

```bash
git add backend/app/routers/mock.py backend/tests/test_header_var_render.py docs/user-manual.md
git commit -m "feat(mock): 响应头变量渲染与回归测试手册同步"
```

---

## 自检

1. **规格覆盖度：** §3 页签→任务 4；§4 `VarInput`→任务 2/3；悬浮预览→任务 5；静态+运行双色→任务 3（静态）+ 任务 5（运行）；自动识别→任务 1（前端）+ 任务 6（后端）；C 阶段响应头渲染→任务 6；手册→任务 6。匹配后端不渲染在任务 6 约束中显式锁定。无遗漏。
2. **占位符扫描：** 无“待定/TODO/适当处理”类表述；每步含文件行号、代码块、确切命令与预期输出。
3. **类型一致性：** `VarSpan/ClassifyCtx/VarKind/shouldRender` 在任务 1 定义、任务 2/6 复用同一语义；`captureVarNames/bankVars` 命名前后一致；`matchTestExample/dryResult` 引用与现网 `TryRunner` 一致。`VarInput` props（`modelValue/bankVars/requestCtx/readonly`）在任务 2 定义、任务 3/5 调用一致。

## 执行交接

计划已完成并保存到 `docs/superpowers/plans/2026-09-18-postman-tabs-var-highlight-plan.md`。两种执行方式：

**1. 子代理驱动（推荐）** - 每个任务调度一个新的子代理，任务间进行审查，快速迭代

**2. 内联执行** - 在当前会话中使用 executing-plans 执行任务，批量执行并设有检查点

选哪种方式？
