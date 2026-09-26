# 预览区统一形态 测试报告（2026-09-27）

**范围**：把 14 处「预览正文」统一成响应模板响应预览那一套形态（行号 + 三角折叠 +
JSON/XML/HTML/纯文本自适应）。渲染内核 `JsonTreeView` 不重写，只给 text 分支补行号；
新增薄壳 `BodyPreviewBox`（样式照抄响应模板原 `.preview-box`），14 处调用点统一。

**分支**：`feat/prestep-poststep-redesign`（worktree `.worktrees/prestep`）

**改动文件**（10 个）

| 文件 | 改动 |
|---|---|
| `frontend/src/utils/highlight.ts` | 新增 `splitHighlightedLines` / `textLinesForPreview` / `PREVIEW_TEXT_LINES_MAX` |
| `frontend/src/components/common/JsonTreeView.vue` | text 分支加行号（复用树分支行结构）、5000 行上限提示 |
| `frontend/src/components/common/BodyPreviewBox.vue` | **新增**：统一深底盒子 |
| `frontend/src/components/workbench/ApiStepsPane.vue` | B1 步骤预览；删 9 条重复配色 |
| `frontend/src/components/workbench/DataBankDrawer.vue` | B2 试运行弹窗接 `stepTestFormat`、B3 样例数据、B5 生成 SQL |
| `frontend/src/components/workbench/FunctionLibrary.vue` | B4 运行结果 |
| `frontend/src/components/workbench/TryRunner.vue` | A2 试一试响应体 |
| `frontend/src/components/workbench/LogDetailDrawer.vue` | A3 日志 Body、B11 原始 JSON |
| `frontend/src/components/workbench/AiAssistDrawer.vue` | B10 五处草稿 |
| `frontend/src/components/workbench/ExampleEditor.vue` | A1 响应预览四分支、B7 历史版本、B8 AI 覆盖对比改 `el-dialog` |
| `frontend/src/components/AuditDiff.vue` | B9 变更前后 + 完整 JSON |
| `docs/user-manual.md` | 新增 §7.10 预览区，原 7.10/7.11 顺延为 7.11/7.12，7 处章节指向 |

---

## 1. 命令级证据

### 1.1 类型门槛（前端唯一强制门槛）

```
$ cd frontend && ./node_modules/.bin/vue-tsc --noEmit; echo "exit=$?"
exit=0
```

每次任务收尾各跑一次，7 次全部 `exit=0`。

### 1.2 切行算法边界测试（12 例）

```
$ cd frontend && HL_SRC="$PWD/src/utils/highlight.ts" node --experimental-strip-types /tmp/preview_split_test.mts
PASS 空串 → empty
PASS 全空白 → empty
PASS 单行无 span
PASS 多行注释：每行配平
PASS 多行注释：行数 = 着色后 HTML 行数
PASS 多行注释：文本内容不丢
PASS 未闭合 span 不抛且配平
PASS 字面 </span> 不误判
PASS 5001 行 → too-many
PASS 5000 行 → lines
PASS CRLF 不留 \r
PASS JSON 文本保留 key 着色

12 passed, 0 failed
exit=0
```

**关键用例说明**：`highlightXml` 的注释正则是 `<!--[\s\S]*?-->`，多行 XML 注释会产出**跨行**
的 `<span>`，直接按 `\n` 切会切出未闭合标签。这是 `splitHighlightedLines` 存在的原因，
「每行配平」断言直接守这个不变量。

### 1.3 响应体分形与摘要边界测试（26 例）

```
$ cd frontend && node --experimental-strip-types /tmp/step_kind_test.mts
26 passed, 0 failed
exit=0
```

覆盖 `detectBodyKind` / `buildStepTestResult` / `buildStepTestFailure`，含两条最重要的不变量：

- **内容嗅探压过 Content-Type**：CT 说 `text/html` 但正文是 `{"a":1}` → 判 `json`；
  CT 说 `application/json` 但正文是标签 → 判 `xml`。
- **200KB 截断边界**：`200001` 字符 → `truncated=true` 且 body 恰好 200000；
  正好 `200000` → `truncated=false`。

（该脚本把 `stepTestFormat.ts` 的 `from './highlight'` 改写为绝对路径后落到 `/tmp` 再 import，
因为 node 的 ESM 解析器不认无扩展名相对路径。被测代码逐字来自仓库，仅 import 路径被改写。）

---

## 2. 浏览器验收

端口说明：本次验收在 **worktree dev server `localhost:5174`**（`.worktrees/prestep/frontend`，
`vite` 自动分配，主工作区 5173 被占用）。已实测过的 5173 结论另注。

| 站点 | 结果 | 证据 |
|---|---|---|
| A1 响应预览 json | PASS | `#262626`/`#3e3e3e`/8px/12.5px、65 行、10 三角、49 个着色 key、旧 `.preview-box` 归零 |
| **B6 响应预览 text** | **PASS** | **65 个 `.jt-gutter` + 65 个 `.jt-text-line`、0 三角、无退化 pre、行内列宽 34px** —— 任务 2 新增路径的首次实地验证 |
| A2 试一试响应体 | 未验 | 需真实发送一次；组件与 A1 同构 |
| A3 日志 Body | PASS | 2 个盒子、7 行/1 三角与 65 行/10 三角、旧 `.raw-box` 归零 |
| B1 步骤预览 | PASS | 10 行/2 三角、头部 `第 1 步 测试 成功 JSON · 1 行 740ms`、折叠 10↔4 双向 |
| B2 数据银行试运行弹窗 | PASS | 摘要行 `测试 成功 JSON · 1 行 69ms`、捕获变量 tags 保留、旧 `.db-pre` 归零 |
| B3 样例数据 / B5 生成 SQL | 未验 | 需 AI 生成 SQL 产出样例行；同一组件、同一参数模式 |
| B4 函数库运行结果 | 未验 | 函数库只接受合法表达式，产不出多行纯文本（见 §4 遗留 1） |
| B7 历史版本正文 | 未验 | 该模板无历史版本；按手册「内容相同不重复记录」，造版本需真改模板内容（见 §4 遗留 2） |
| B8 AI 覆盖并排对比 | PASS（3/4 路径） | 见 §2.1 |
| B9 审计差异 | PASS | 「查看完整 JSON」两栏等宽 `flex: 1 1 0%`、各 24 行/1 三角、360px |
| B10 AI 草稿（5 处） | PASS | 4 个盒子：思考 26 行、输出 9 行（均 text 分支带行号）、模板树 4 行、试运行输出 4 行；旧 `.aa-pre`/`.aa-gen-node-preview` 归零 |
| B11 日志原始 JSON | 未验 | 抽屉内开关未定位到；与 A3 同一文件同一模式 |

### 2.1 B8：唯一改了控制流的地方

`confirmAiApply` 从 `ElMessageBox.confirm`（`dangerouslyUseHTMLString` 拼 HTML）改为
`el-dialog` + Promise 化，确认/取消/右上 ✕/ESC/点遮罩五条路径统一收口到 `resolveAiCompare`。
风险是**Promise 漏 resolve 会静默卡死所有 AI 应用**，因此专门验证。

实测（真实 AI 生成 DeepSeek 演示预设产出结果后触发）：

| 项 | 结果 |
|---|---|
| 弹窗渲染 | 标题「应用前确认」、提示「当前模板 4 行 → AI 生成 4 行，确认覆盖？」、两栏标签「当前模板 / AI 生成」、两栏 `flex: 1 1 0%` 等宽、两个 `#262626` 盒子各 4 行、页脚「取消 / 确认覆盖」 |
| 取消 | 弹窗关闭，**模板 67 的 DB 内容逐字未变**（仍是原 `E_MBLNR`） |
| 右上 ✕ | 弹窗关闭 |
| ESC（真实按键） | 弹窗关闭 |
| 收口后 | AI 抽屉仍可继续操作（说明 Promise 已 resolve、流程正常结束而非卡死） |
| 确认覆盖 | **未测**——该路径会写库，本次全程只走取消/✕/ESC |

两个测试陷阱（记录以免后续误判）：

1. 点「仅填入」**不会**弹对比框——`mode === 'editor'` 按设计跳过确认（"只填进编辑器，不保存"）。
   弹窗只在「保存并试一试 / 填入并保存」这两条落库路径出现。
2. 用 `dispatchEvent(new KeyboardEvent('keydown', {key:'Escape'}))` **测不出** ESC 关闭，
   必须用真实按键——先前误报过一次「ESC 关不掉」。

---

## 3. 顺带清掉的死代码

| 文件 | 删除项 |
|---|---|
| `ApiStepsPane.vue` | `.ad-steps-preview-json` + 9 条 `:deep` 配色（配色已归内核） |
| `DataBankDrawer.vue` | `.db-pre` |
| `FunctionLibrary.vue` | `.expr-out` |
| `AiAssistDrawer.vue` | `.aa-pre`、`.aa-out`、**重复定义两遍的** `.aa-gen-node-preview` |
| `AuditDiff.vue` | `.ad-pre`、`.ad-raw-col .ad-pre` |
| `LogDetailDrawer.vue` | `.raw-box`、`:deep(.body-wrap)`、`:deep(.body-box)`（换盒子后无渲染点） |
| `ExampleEditor.vue` | `.preview-box`、`.preview-html-wrap`、`.preview-html-src-head`、`.ver-body`；失效 import `escapeHtml`/`formatPreview`/`JsonTreeView`/`ElMessageBox` |

每处删除前都 `grep` 确认该类名/符号在文件内再无第二处引用。

---

## 4. 缺陷与遗留

| 级别 | 项 | 说明与处置 |
|---|---|---|
| 阻塞 | 无 | — |
| 严重 | 无 | — |
| 一般 | 1. B4 无法产出多行纯文本 | 函数库只接受合法表达式（`$raw` 被表达式校验拒、多行片段报 `chunk after expression`），未能触发 text 分支。B6 已覆盖同一路径 |
| 一般 | 2. B7 未验 | 造历史版本需修改模板内容（真实写库），未做；该站点是一行替换，与 B9 同 `format="auto"` 路径 |
| 一般 | 3. A2 / B3 / B5 / B11 未验 | 均需真实发送 / AI 产出 / 定位抽屉开关；组件与已验站点同构 |
| 一般 | 3b. B8「确认覆盖」路径未测 | 该路径会写库；本次只验取消/✕/ESC 三条，三者共用同一收口函数 |
| 一般 | 4. 全库深色值从 3 套收敛为 1 套 | `#1e1e1e`（code 卡）/ `#262626`（响应预览内盒）/ `#161616`（步骤预览特例）→ 统一 `#262626`；A2/A3 圆角 `12px→8px`、A3 新增 320px 内部滚动。均为有意的视觉统一 |
| 一般 | 5. B2 展示口径变化 | 数据银行试运行弹窗从「全量 result JSON」改为「http 只看 body + 状态摘要、db 看整个 result」，并按 200KB 截断（与步骤预览同口径） |

**已修复的实现缺陷**：`AuditDiff.vue` 的 `prettyValue` 空值分支在一次编辑中被误删，
同一步内发现并恢复，未进入任何 commit（已核对函数完整）。

---

## 5. 与规格的偏离

1. **A1 的执行顺序**：计划把响应预览三分支放在任务 3、B6 text 分支放任务 6。实际因
   `ExampleEditor.vue` 被另一条并行流占用（152+/249− 未提交），两者合并到一次提交完成。
2. **测试断言修正**：计划里的切行测试断言按「原文行数」与 `join('')` 比较，是错的
   （`formatXml` 会重排行数；`join('')` 丢换行）。实现正确、断言错误，已修正并同步回计划文档。
3. **纯文本上限判据**：规格初稿按原文行数判 5000，自审时发现 `formatXml` 重排会漏，
   改为按**着色后**行数判——已回写规格。
