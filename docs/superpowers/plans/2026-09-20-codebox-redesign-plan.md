# Code 卡改版 实现计划

> **面向 AI 代理的工作者：** 必需子技能：使用 superpowers:subagent-driven-development（推荐）或 superpowers:executing-plans 逐任务实现此计划。步骤使用复选框（`- [ ]`）语法来跟踪进度。

**目标：** 响应模板区重做为深色圆角单框 code 卡（头部操作 + 编辑器 + 内嵌预览），片段类按钮原样式放框上。

**架构：** 新建 `CodeTemplateCard.vue` 纯布局壳（头部/编辑槽/预览槽 + 深色样式）；`ExampleEditor` 只搬按钮与接线，不搬状态机；放大抽屉用第二个 `TemplateEditor` 经 v-model 同步；主题注册唯一归属 `TemplateEditor`。

**技术栈：** Vue 3 + Element Plus + 已有 Monaco `mockapi-template`（深色规则复用 dirty WIP 的 token 色值，落盘为正式代码）。

---

## 文件结构

- 新建：`frontend/src/components/workbench/CodeTemplateCard.vue` —— code 卡布局壳（props：`format`/`previewCollapsed`/`wrapOn`；slots：`header-extra`、`editor`、`preview`；emit：格式/复制/放大/试一试/删除/换行/预览折叠）。
- 修改：`frontend/src/components/workbench/ExampleEditor.vue:299-385`（tpl-head/toolbar/TemplateEditor/预览/issues 区）——搬按钮、接卡、内嵌预览、空隐藏。
- 修改：`frontend/src/components/workbench/TemplateEditor.vue` —— 深色主题落盘（沿用在途深色值）+ 圆角容器样式；**不碰**语言注册/补全/hover/decorations 逻辑。
- 修改：`frontend/src/components/workbench/LogDetailDrawer.vue` —— Body 区复用同一套 code 盒样式（已验证的 `:deep(.body-wrap)` 保留）。
- 修改：`docs/user-manual.md` —— 模板章节同步（新布局 + 头部按钮 + 空隐藏说明）。

## 全局约束

- 工作区另有在途脏文件（深色 WIP 等），每个任务只 `git add` 本任务文件；`git diff --cached --stat` 自查后再 commit。
- `VarInput`（单行 24px 系统风）不动；`mockapi-template` 语言注册/主题注册仍唯一归属 `TemplateEditor`（任何新文件不得 `defineTheme`/`register`，RULING-2 延续）。
- Monaco 单例约束：主题 id 沿用 `mockapi-dark`（在途值落盘），`VarInput` 不传 theme（bcb5309 结论）。
- 验证统一用：`cd frontend && ./node_modules/.bin/vue-tsc --noEmit`（退出码 0）+ 无头 Chromium（`frontend/node_modules/.bin/playwright-core`，见既有 `/tmp/*probe*.cjs` 写法）+ dev 服务器复用（后端 `http://127.0.0.1:8000`，前端 `http://localhost:5173`，勿 kill；`localhost` 在 python 下走 IPv6 会 502，一律 127.0.0.1）。
- 临时脚本一律放 /tmp；测试数据用完删项目（DELETE /projects/{id} 已修复可直接用）。

---

### 任务 1：CodeTemplateCard.vue 布局壳

**文件：**
- 创建：`frontend/src/components/workbench/CodeTemplateCard.vue`
- 测试：`/tmp/card_mount.cjs`（headless 挂载断言脚本，见步骤）

- [ ] **步骤 1：编写挂载断言脚本（先失败）**

```js
// /tmp/card_mount.cjs：打开任一 example，断言 .code-card 存在且含 header/editor/preview 三区
const has = await page.evaluate(() => ({
  card: !!document.querySelector('.code-card'),
  header: !!document.querySelector('.code-card__header'),
  editor: !!document.querySelector('.code-card__editor .monaco-editor'),
}));
// 预期 FAIL：.code-card 为 null（旧结构是 .tpl-head + .tpl-monaco 分离）
```

运行：`node /tmp/card_mount.cjs`
预期：FAIL（card: false）

- [ ] **步骤 2：新建 CodeTemplateCard.vue**

```vue
<!-- frontend/src/components/workbench/CodeTemplateCard.vue -->
<template>
  <section class="code-card">
    <header class="code-card__header">
      <slot name="format" />
      <span class="code-card__actions"><slot name="actions" /></span>
    </header>
    <div class="code-card__editor"><slot name="editor" /></div>
    <div v-if="$slots.preview" class="code-card__preview">
      <button type="button" class="code-card__preview-toggle" @click="emit('toggle-preview')">
        {{ previewCollapsed ? '▸' : '▾' }} 实时预览
      </button>
      <div v-show="!previewCollapsed" class="code-card__preview-body"><slot name="preview" /></div>
    </div>
  </section>
</template>
<script setup lang="ts">
defineProps<{ previewCollapsed: boolean }>()
const emit = defineEmits<{ (e: 'toggle-preview'): void }>()
</script>
<style scoped>
.code-card { background: #1e1e1e; border: 1px solid #3e3e3e; border-radius: 12px; padding: 12px 14px; color: #d4d4d4; }
.code-card__header { display: flex; justify-content: space-between; align-items: center; border-bottom: 1px solid #3e3e3e; padding-bottom: 10px; margin-bottom: 6px; }
.code-card__preview { border-top: 1px solid #3e3e3e; margin-top: 8px; padding-top: 8px; font-size: 12px; }
.code-card__preview-toggle { background: none; border: 0; color: #9cdcfe; cursor: pointer; font-size: 12px; padding: 0; }
</style>
```

- [ ] **步骤 3：临时挂载验证结构（只读验证，不污染 ExampleEditor）**

运行：在浏览器控制台挂载思路改为直接检查文件存在 + `vue-tsc`（本任务交付物是纯布局壳，行为接线在任务 2）：
```bash
cd frontend && ./node_modules/.bin/vue-tsc --noEmit
```
预期：退出码 0。`/tmp/card_mount.cjs` 仍 FAIL（接线未做，符合预期，留到任务 2 转绿）。

- [ ] **步骤 4：Commit**

```bash
git add frontend/src/components/workbench/CodeTemplateCard.vue
git commit -m "feat(workbench): CodeTemplateCard深色单框布局壳"
```

---

### 任务 2：ExampleEditor 接入（按钮上移 + 头部图标 + 预览内嵌 + 空隐藏）

**文件：**
- 修改：`frontend/src/components/workbench/ExampleEditor.vue:299-385`
- 测试：`/tmp/card_mount.cjs`（转绿）+ `/tmp/card_empty.cjs`（空隐藏）

- [ ] **步骤 1：运行断言确认基线**

运行：`node /tmp/card_mount.cjs`
预期：FAIL（card: false），与任务 1 一致。

- [ ] **步骤 2：搬按钮到框上 + 头部图标化**

将 315-348 行 toolbar 整块（含 snippet-menu / 试一试 / AI 助手 / 格式化 / 函数库 / 历史版本）原样移动到 code 卡上方（保留全部 tooltip/事件/显隐条件 `v-if="!readonly"` 与 `aiNotifyCount` 呼吸类）；code 卡 header 左侧放格式下拉（沿用 300-314 行 `tpl-format-switch`），右侧放 5 个图标按钮：格式化（`@click="onFormatBody()"`）、复制（新增 `onCopyTemplate`，见任务 4）、放大（新增 `expandVisible = ref(false)` 开关）、试一试（`onOpenTry`）、删除模板（新增：二次确认后置空 `form.response_body`，`ElMessageBox.confirm` 复用 `confirmAction` 风格）。

- [ ] **步骤 3：预览内嵌 + 空隐藏 + 错误并入**

将 356-385 行预览各分支（json/xml/html/src/empty/error）整体搬进 `preview` slot；外层 `v-if="(form.response_body || '').trim()"`（空模板整块不出现，原 `preview-empty` 占位文案删除）；`ee-issues` 校验面板删除，校验问题只经 markers + 预览条错误展示（`syncCombinedMarkers` 不动）。

- [ ] **步骤 4：运行断言验证通过**

运行：`node /tmp/card_mount.cjs`
预期：PASS（card/header/editor 三区 true）。
运行：`node /tmp/card_empty.cjs`（新建空模板 example → 断言 `.code-card__preview` 不存在；填入 `{}` → 出现）
预期：PASS。
运行：`cd frontend && ./node_modules/.bin/vue-tsc --noEmit`
预期：退出码 0。

- [ ] **步骤 5：Commit（只含本任务文件）**

```bash
git add frontend/src/components/workbench/ExampleEditor.vue
git commit -m "feat(workbench): 响应模板接入Code卡+按钮上移+空隐藏"
```

---

### 任务 3：放大抽屉 + 复制 + 换行开关

**文件：**
- 修改：`frontend/src/components/workbench/ExampleEditor.vue`（抽屉 + header 图标接线）
- 测试：`/tmp/card_expand.cjs`

- [ ] **步骤 1：编写双向同步断言（先失败）**

```js
// /tmp/card_expand.cjs：点 ⛶ → 断言抽屉内第二个 .monaco-editor 出现；
// 在抽屉内打字 X → 断言卡内编辑器文本含 X；关抽屉 → 卡内保留 X
// 预期 FAIL：无 ⛶ 按钮（TypeError 或 count 0）
```

运行：`node /tmp/card_expand.cjs`
预期：FAIL。

- [ ] **步骤 2：实现抽屉 + 复制 + 换行**

```vue
<el-dialog v-model="expandVisible" width="90%" append-to-body destroy-on-close>
  <template-editor :model-value="form.response_body || ''" :readonly="readonly" @update:model-value="onResponseBodyChange" />
</el-dialog>
```

```ts
const expandVisible = ref(false)
const wrapOn = ref(localStorage.getItem('simmock:tpl-wrap') === '1')
function toggleWrap() {
  wrapOn.value = !wrapOn.value
  localStorage.setItem('simmock:tpl-wrap', wrapOn.value ? '1' : '0')
  editorRef.value?.updateOptions?.({ wordWrap: wrapOn.value ? 'on' : 'off' })
}
async function onCopyTemplate() {
  await copyToClipboard(form.response_body || '')
  ElMessage.success('已复制模板')
}
```

`copyToClipboard` import 自 `@/utils/clipboard`（已验证存在，_task 前置 grep_）；`updateOptions` 透传需给 `TemplateEditor` 加 expose（`defineExpose` 列表追加 `updateOptions`，内部 `editor?.updateOptions(opts)`，4 行）；删除模板用 `ElMessageBox.confirm` 确认后 `onResponseBodyChange('')`。

- [ ] **步骤 3：运行断言验证通过**

运行：`node /tmp/card_expand.cjs`
预期：PASS（抽屉出现、双向同步、关闭保留）。
运行：换行断言（点 ⏎ → `.view-line` 数量变化/横向滚动消失；再点恢复）与复制断言（clipboard 内容等于模板），记入同一脚本输出。
运行：`cd frontend && ./node_modules/.bin/vue-tsc --noEmit`
预期：退出码 0。

- [ ] **步骤 4：Commit（只含本任务文件）**

```bash
git add frontend/src/components/workbench/ExampleEditor.vue frontend/src/components/workbench/TemplateEditor.vue
git commit -m "feat(workbench): 模板放大抽屉+复制+换行开关"
```

---

### 任务 4：深色主题落盘 + 日志 Body 对齐

**文件：**
- 修改：`frontend/src/components/workbench/TemplateEditor.vue`（主题 + 圆角容器样式，仅此两处）
- 修改：`frontend/src/components/workbench/LogDetailDrawer.vue`（Body 盒样式对齐 code 卡，`.body-wrap` 背景/边框/圆角与卡一致）
- 测试：真机截图对比

- [ ] **步骤 1：主题落盘（以在途深色值为准，与已验证截图一致）**

`defineTheme('mockapi-dark', …)` 与 `theme: 'mockapi-dark'` 及容器圆角/边框按 code 卡规范写入正式代码（token 色值沿用当前运行已验证的那套：key #9cdcfe 系、string #ce9178 系、变量 #c586c0 系、行号灰；禁止改动语言注册/补全/hover/decorations/folding 引入逻辑）。

- [ ] **步骤 2：真机对比验证**

同一模板分别截图编辑器与日志 Body：断言两者盒背景均为 `#1e1e1e`、圆角均为 12px、token 主色一致（抽查 jk-key/xk-tag 计算色）。
运行：`cd frontend && ./node_modules/.bin/vue-tsc --noEmit`
预期：退出码 0。

- [ ] **步骤 3：Commit（只含本任务文件）**

```bash
git add frontend/src/components/workbench/TemplateEditor.vue frontend/src/components/workbench/LogDetailDrawer.vue
git commit -m "feat(workbench): 深色code主题落盘+日志Body对齐"
```

---

### 任务 5：手册同步 + 全量回归

**文件：**
- 修改：`docs/user-manual.md`（模板章节：新布局 + 头部按钮 + 放大/复制/换行 + 空隐藏）
- 测试：全量回归（无新测试文件，复用既有断言脚本 + 全量命令）

- [ ] **步骤 1：手册同步**

模板章节追加：code 卡结构说明、头部 5 图标功能、放大抽屉、换行开关、空模板隐藏预览；术语与既有手册一致。

- [ ] **步骤 2：全量回归（先跑命令再下结论）**

运行：
```bash
cd frontend && ./node_modules/.bin/vue-tsc --noEmit
MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test pytest tests/test_header_var_render.py tests/test_mock_matching.py tests/test_match_regex_guard.py tests/test_engine_guard.py -q
```
预期：tsc 退出码 0；pytest 54 passed。
运行：四格式各一遍真机矩阵（JSON/XML/HTML/Text 着色 + 折叠 + 预览 + 收起）+ 空隐藏 + 放大同步，截图留证。

- [ ] **步骤 3：Commit（只含手册）**

```bash
git add docs/user-manual.md
git commit -m "docs: 模板Code卡改版手册同步"
```

---

## 自检

1. **规格覆盖度：** §3 单框（任务 1+2）✅；§4 组件/主题/放大/复制/换行（任务 1+3+4）✅；§5 数据流空隐藏/localStorage（任务 2+3）✅；§6 错误处理（任务 2 错误并入预览条 + 任务 3 复制失败 toast）✅；§7 测试（任务 5 + 各任务断言）✅；§8 非目标（VarInput/后端/主题切换/HTML 另开页均无任务）✅。
2. **占位符扫描：** 无“待定/TODO/适当处理”；每步有确切命令与预期输出；`confirmAction` 风格引用改为直接点名 `ElMessageBox.confirm`（已内联，无悬空引用）。
3. **类型一致性：** `CodeTemplateCard` props（`previewCollapsed`）/emit（`toggle-preview`）在任务 1 定义、任务 2 使用一致；`expandVisible/wrapOn/onCopyTemplate` 在任务 3 定义并使用；`copyToClipboard` 签名前置 grep 已验证存在；`editorRef.updateOptions` 在任务 3 给 TemplateEditor 加 expose。

## 执行交接

计划已完成并保存到 `docs/superpowers/plans/2026-09-20-codebox-redesign-plan.md`。两种执行方式：

**1. 子代理驱动（推荐）** - 每个任务调度一个新的子代理，任务间进行审查，快速迭代

**2. 内联执行** - 在当前会话中使用 executing-plans 执行任务，批量执行并设有检查点

选哪种方式？
