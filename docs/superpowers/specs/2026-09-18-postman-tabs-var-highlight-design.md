# Postman 式页签 + 全字段变量高亮 — 设计规格

日期：2026-09-18
状态：草稿（用户说“先写，有问题再说”）
范围：`frontend/src/components/workbench/ExampleEditor.vue` 重构 + 新增 `VarInput`；后端 C 阶段仅渲染响应头。匹配条件后端语义不动。

## 1. 背景与目标

当前 `ExampleEditor` 是长滚动单页：路由匹配（Header/Query/Path/Body）+ 响应头（`KvEditor` 纯文本）+ 前置步骤（数据银行）+ 响应模板（`TemplateEditor` Monaco，已有 `${}` 橙色药丸 + 未闭合红色虚线 + 函数补全/hover）。匹配 value 与响应头 value 不支持函数/银行变量、无高亮。

目标：Postman 式两层页签管理；全部 value 字段支持 `${random_str(10,'0123456789')}` 与 `${vars.bank.*}`；对标 Postman 的已解析/未解析配色；悬浮预览运行结果。

## 2. 已锁定决策（澄清结论）

1. 两层页签：顶层 `匹配条件 / 响应 / 前置步骤`；`响应`内含 `响应头 + 响应体（含实时预览+校验）`。
2. 高亮两者都要：编辑态静态校验色 + 试一试运行时命中色；悬浮预览函数/变量运行结果（对标 Postman）。
3. 范围：Header/Query/Path/Body 匹配 value + 响应头 value + 响应模板 body，全部支持函数与银行变量。
4. 兼容：自动识别 — 仅 `已知函数名 / vars.bank. / request. / faker. / path.` 才渲染染色，其余当纯文本（`^\d+$` 等零误伤）。

## 3. 架构：两层页签

- 顶栏 `名称 / 状态码 / 延迟` 不动（保存链路不碰）。
- 下方 `el-tabs` 顶层三页：`匹配条件`、`响应`、`前置步骤（数据银行）`。默认落 `响应 / 响应体`（最高频编辑区）。
- `匹配`页内 `segmented` 子切换 `Header(n) / Query(n) / Path(n) / Body(n)`，沿用现有四组条件行组件，仅外层包裹；`matchMode`（全部/任一满足）与 hint 移入匹配页眉；子页签显示计数徽标（对标 Postman `Headers (6)`）；Path/Body 按现有 `hasPathParams / canHaveBody` 条件显隐 + 存量警告保留。
- `响应`页内子切换 `响应头 / 响应体`；响应体 pane 保留现有 toolbar（片段/试一试/AI/格式化/函数库/历史）+ `TemplateEditor` + 实时预览 + 校验结果。
- 页签懒挂载，避免 Monaco 在隐藏容器初始化；tab 状态本地 `ref`（不持久化，不进保存快照）。
- 无后端/API/DB 变更（A 阶段）；C 阶段见 §5。

## 4. 组件：新增 `VarInput`（单行变量输入）

- 位置：`frontend/src/components/workbench/VarInput.vue`；替换所有匹配 value `el-input` 与 `KvEditor` value 列 `el-input`（key 列不动）。
- 实现：Monaco 单行模式（`lineNumbers off / minimap off / 高 28px`，`language: mockapi-template`），复用 `TemplateEditor.registerLanguageAndTheme` 的主题与 pill 样式：
  - 已解析：浅橙底 `rgba(249,115,22,.16)` + 圆角；函数名 `#c18401`，变量 `#0184bc`（现有 token 色）。
  - 未知函数：红色字 + 浅红底 + hover“未知函数，点函数库查看”。
  - `vars.bank.*` 缺失（不在 `captureVarNames` 中）：琥珀色 + “前置步骤未产出该变量”。
  - 未闭合 `${`：复用 `mpt-var-unclosed` 红色虚线底 + Monaco error marker“`${}` 未闭合”。
- Monaco 不可用（老内核）回退 `textarea` 纯文本（同 `TemplateEditor` 能力探测）。
- 补全/hover 复用现有 provider；新增银行变量 hover（来源 op 名 + 捕获规则），函数 hover 复用签名/描述/示例。
- 右侧 `fx` 按钮：打开 `FunctionLibrary` 插入到光标（复用 `insert` expose）。
- 接口：`{ modelValue, placeholder?, readonly?, requestCtx?, bankVars? }` + `update:modelValue`；内部切词用括号配对扫描（支持嵌套 `${}`，跳过引号内 `}`），与 `TemplateEditor.refreshVarDecorations` 同算法抽为 `frontend/src/utils/varTokens.ts` 共享。

## 5. 数据流

- 静态着色纯本地：函数清单模块级缓存（现有 `ensureFunctions`）+ `captureVarNames`（已有 computed）+ 自动识别守卫；击键不调后端。
- 悬浮预览：`POST /template/try`，`{ expression: 内层, request: requestCtx }`，debounce 300ms，按 `表达式+ctx` 缓存；浮层展示 `类型 + 值 + 复制`，失败显示 `code + message`（30s 负缓存防连击）。
- 运行时色：不污染编辑态；`TryRunner` 抽屉内每条匹配条件行显示 `命中绿 / 未命中红 + 实际值`（复用现有 `match-result` 事件数据）。
- C 阶段（响应头渲染，后端）：`mock` 发送前对 `response_headers` value 做模板渲染，复用 `previewTemplate` 渲染链 + 自动识别守卫（未知 `${}` 原样透出）；渲染失败保底原文 + warning 日志，绝不 500。匹配条件后端永不渲染（A/C 均保持字面比对，避免 `random_*` 非确定性）。

## 6. 错误处理

- 前端三态文案 vendor-neutral，不整页倾倒：未知函数 / 银行变量缺失 / 未闭合，各有 tooltip + 行内 marker。
- 响应头值禁 `\r\n`（防 HTTP 头注入），前端即时提示 + 后端复验拒绝。
- hover/try 失败只浮层提示，不阻断编辑；前置步骤缺失时银行变量判“缺失”而非“错误”。
- 无新增 SSRF 面：hover 走现有 `/template/try` 沙箱。

## 7. 测试计划

- 前端：`./node_modules/.bin/vue-tsc --noEmit` 干净；`varTokens` 单测（嵌套 `${}`、引号内 `}`、未闭合、自动识别正反例：`${random_str(10,'0123456789')}` 绿、`${nope_fn()}` 红、`${vars.bank.missing}` 琥珀、`^\d+$` 纯文本）。
- 后端（C 阶段）：`MOCKAPI_DB_URL=mysql+.../mockapi_test pytest test_mock_matching + 新增响应头渲染用例 -q` 全过；迁移无（不碰表结构）。
- DoD 三关：challenger 审计（协议/SSRF/存量兼容/前后端契约/文案）+ 实跑验证 + ≥5 边界用例（脏数据、空值、正则含 `${}`、SSRF 拦截、跨字段串扰）。

## 8. 非目标（YAGNI）

- 不照搬 Postman 的 Authorization/Cookies/Tests/Settings 页；不需要的不做。
- 不做匹配条件后端渲染（B 方案明确暂缓）；不做 tab 状态云端持久化；不做主题切换（沿用浅色 Postman 配色）。
- 不引入新编辑器依赖（Monaco 单行复用，不新增 bundle）。

## 9. 后续（writing-plans 输入）

1. `varTokens.ts` 抽取 + `VarInput.vue` 新建 + `KvEditor`/匹配行换装。
2. `ExampleEditor` 两层页签重组 + 计数徽标 + 懒挂载。
3. 银行变量 hover + `TryRunner` 行级命中色。
4. C 阶段响应头后端渲染 + 测试 + 手册同步（DoD 要求功能变更必改手册）。
