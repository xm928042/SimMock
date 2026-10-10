# Faker 手册语言表合并 + 方法全表 + 函数库补全 设计

日期：2026-10-10

## 背景与目标

手册 §8.5「Faker 假数据」目前有三处问题：

1. **两张语言表并存**：「语言标记写法（`${faker_xx}`）」56 行 + 「可用假数据语言全表」93 行，
   内容大量重叠，且 56 行那张的「实际语言」列是全表没有的信息。
2. **「常用方法」只有 15 行手写**，而函数库面板已有 288 条自动生成的 faker 方法。
   手册与面板脱节，用户在手册里看到的只是面板的 5%。
3. **函数库缺模板全量语法**：只有函数条目，没有上下文变量（`request.*` / `path.*` /
   `vars.*`）和控制指令（`$set` / `$if` / `$repeat` 等）。这些语法手册 §7 讲了，
   函数库里一条都没有，没法一键插入。

附带修掉一个实测出来的文档错误：`docs/user-manual.md:496` 写的裸 `client_ip`
渲染会报「变量未定义」，实际是 `request.client_ip`。

## 不做的事（范围边界）

- 不改 §8.1–8.4 / §8.6 / §8.7 的手写函数表（用户已确认范围仅 faker）。
- 不改 `_LABELS` / `_NOTES` / `_EXAMPLES` / `_RETURNS` 的内容。
- 不动 `app/template/functions/faker_fns.py` 的任何实现。
- 不改模板引擎行为，本次是纯文档 + 面板元数据的改动。

## 数据流（现状）

```
faker.config.AVAILABLE_LOCALES (93)
        │
        ├─→ faker_locales.ALL_LOCALES ─→ faker_doc.locale_markdown_table()      → 手册 93 行表
        │                              └─→ faker_doc.marked_writing_...()       → 手册 56 行表【删除】
        │                              └─→ faker_locales.by_short()             → ★ 列判定
        │                              └─→ faker_locale_entries()               → 函数库 faker_lang(58)
        │                              └─→ GET /template/faker/locales          → 项目设置下拉
        │
        └─→ faker_doc.faker_method_entries()  (反射 Faker(en) + 自研方法)       → 函数库 faker(288)
```

`docs/user-manual.md` 的这一段是脚本注入的，标记 `<!-- faker-locales:begin -->` /
`<!-- faker-locales:end -->`，由 `backend/scripts/gen_manual_locales.py` 写入，
`--check` 退出码非 0 表示漂移。

## 设计

### 1. 语言表合并为一张 93 行表

**改 `app/template/faker_locales.py`：无。** `by_short()` 已是唯一的
「标记 → 默认 locale」判定源，直接用。

**改 `app/template/faker_doc.py`：**

- `locale_markdown_table()` 的表头从 6 列变 7 列，插入 `★ 默认` 列：

  ```
  | 代码 | 中文名 | 自称 | 语言标记 | 模板写法 | ★ 默认 | 备注 |
  |------|--------|------|----------|----------|--------|------|
  | `en` | 英语 | English | `en` | `${faker_en.name()}` | ★ | |
  | `en_US` | 英语（美国） | English | `en` | `${faker_en.name()}` | | |
  ```

  ★ 只打在 `faker_locales.by_short(loc.short).code == loc.code` 的那一行。
  「模板写法」列仍然每行都写全（可搜索、可复制），★ 补充「实际指向」这一维。
  同一标记的多行在 `ALL_LOCALES` 里本就相邻（`_sort_key` 保证），视觉上成组。

- **删除** `marked_writing_markdown_table()`。

**改 `backend/scripts/gen_manual_locales.py`：** `build_block()` 去掉 marks 段，
区块内只剩一张表。

**改 `docs/user-manual.md`：**

- `<!-- faker-locales:begin -->` 区块内的「#### 语言标记写法」小节整个消失，
  只留「#### 可用假数据语言全表（93 个）」。
- 区块前导语改为：

  > 标记取 locale 代码的语言段（`en_US` → `en`）。93 个 locale 共 56 个唯一标记，
  > 同一标记下有多个 locale 时，`${faker_xx}` 固定解析到**带 ★ 的那一行**；
  > 要精确到某个国家，用 `${faker("xx_XX")}` 显式指定。

- **删除** `user-manual.md:1575-1581` 的 ⚠️ 提示块。它手抄了 13 个 en locale 的
  清单，这正是脚本要消灭的手抄内容，且新表已用 ★ 表达了同样的信息。

### 2. 「常用方法」→「faker 方法全表（288 个）」

**新增 `app/template/faker_doc.py::faker_method_markdown_tables()`**
→ `(常用行 list[str], 其余行 list[str])`，数据源就是已有的
`faker_method_entries()`（288 条），不重复反射。

- **分段依据**：`own`（`_FakerNamespace` 上的自研方法，实测 35 个，其中 `locale`
  因在 `_HIDDEN` 里不出条目，最终 34 条）排在前面，其余 254 条按字母序排在后面。
  与 `faker_method_entries()` 的排序逻辑保持一致——两处用同一个 `own` 集合。
- **表列**：`函数 | 说明 | 示例调用` 三列。函数列放 `signature`（带参数），
  示例列放 `example`。
- **不设「输出示例」列**：288 条随机值的输出无法自动生成，手写必然漂移
  ——这与 `gen_manual_locales.py` 存在的原因是同一个。

**手册排版：**

```
#### faker 方法全表（288 个）

自研中文方法（模板里最常用，34 个）：

| 函数 | 说明 | 示例调用 |
|---|---|---|
| ... |

<details>
<summary>其余 254 个 Faker 官方方法（点击展开）</summary>

| 函数 | 说明 | 示例调用 |
|---|---|---|
| ... |

</details>
```

`<details>` 能折叠的依据：`ManualDrawer.vue:60` 用 `marked` v18 默认配置（无
sanitizer）渲染后 `v-html` 透传，原始 HTML 标签不会被转义。

**保留** `user-manual.md:1772-1788`「三个必须知道的坑」原样。它讲的是
「某语言没这个概念会报错」「英语国家独有字段」「依赖可选库」——这些是全表
读不出来、脚本也生成不了的语义信息。

### 3. 顺带修 `client_ip`

`user-manual.md:496` 的 `| client_ip | 调用方 IP |` 改为
`| request.client_ip | 调用方 IP |`。

依据：`context.py:103-111` 的 `_RequestNs` 把 `client_ip` 挂在 `request` 命名空间下，
`build_function_namespace()` 从未注入裸 `client_ip`。实测：

```
${client_ip}          → TemplateRenderError: 变量未定义：client_ip
${request.client_ip}  → '1.2.3.4'
```

### 4. 函数库补全：两个新分类

**改 `app/template/manual.py`：**

- `FunctionMeta` 新增可选字段 `kind: Literal["expr", "snippet"]`（`total=False`
  TypedDict，默认缺失即 `expr`，存量条目不用改）。
- 新增 `_CATEGORY_LABELS`：`"context": "上下文变量"`、`"directive": "控制指令"`。
- 新增 `context_entries() -> list[FunctionMeta]`（约 13 条），
  逐条对应 `context.py:100-140` 真实注入的键：

  | 条目名 | 示例 |
  |---|---|
  | `request.method` | `${request.method}` |
  | `request.path` | `${request.path}` |
  | `request.client_ip` | `${request.client_ip}` |
  | `request.headers` | `${request.headers['X-User-Id']}` |
  | `request.query` | `${request.query.foo}` |
  | `request.body` | `${request.body}` |
  | `request.json` | `${request.json.user.id}` |
  | `request.body_json` | `${request.body_json.user.id}` |
  | `request.form` | `${request.form.username}` |
  | `path.x` | `${path.id}` |
  | `path_params.x` | `${path_params.id}` |
  | `vars.bank.x` | `${vars.bank.token}` |
  | `vars.project.x` | `${vars.project.base_url}` |
  | `vars.<自定义>.x` | `${vars.my_ns.k}` |

  全部 `kind="expr"`。

- 新增 `directive_entries() -> list[FunctionMeta]`（8 条），全部 `kind="snippet"`，
  `example` 放**可直接粘贴的完整 JSON 片段**而非单行表达式：

  | 条目名 | example（合法 JSON，已按 `json_ast.py` 实现核对） |
  |---|---|
  | `$set` | `{"$set": {"n": "${random_int(1, 5)}"}, "count": "${n}"}` |
  | `$if` / `$then` / `$else` | `{"$if": "request.headers['X-Vip'] == 'true'", "$then": {"tier": "vip"}, "$else": {"tier": "normal"}}` |
  | `$switch` | `{"$switch": [{"$if": "default(request.query.plan, '') == 'pro'", "$then": {"limit": 100}}, {"$else": {"limit": 0}}]}` |
  | `$raw` | `{"literal": {"$raw": "${not_rendered}"}}` |
  | `${repeat(n)}` | `{"items": ["${repeat(3)}", {"i": "${index}"}]}` |
  | `${repeat(arr, as='x')}` | `{"rows": ["${repeat(request.json.items, as='it')}", "${it.name}"]}` |
  | `${repeat(arr)}` | `{"rows": ["${repeat(request.json.items)}", "${index1}"]}` |
  | `$${` 转义 | `{"literal": "$${not_a_placeholder}"}` |

  **两个刻意的设计决定：**

  1. **`$then` / `$else` 不单独出条目**，只作为 `$if` 条目 description 里的一行。
     依据 `json_ast.py:243-247`：`_RESERVED_KEYS` 里的键在普通字段循环里被
     `continue` 跳过，所以**单独写 `{"$else": {...}}` 会静默渲染成 `{}`** ——
     不报错、什么都不出。作为可一键插入的条目教出去是制造 bug。
  2. **`$switch` 的值是数组，不是对象。** `json_ast.py:209-212` 明确要求
     `isinstance(branches, list)`，对象写法报 `switch_must_be_list`。
     手册 §7.6 已有同样的告警，条目示例必须与之对齐。

  `${repeat(...)}` 的循环体里可用变量：`_make_loop_ctx`（`json_ast.py:133-149`）
  注入 `index` / `index1` / `total` / `first` / `last`，`as='x'` 再加 `x`。两条
  repeat 条目的 description 里都写清这份清单。

  `_CATEGORY_LABELS` 里 `context` / `directive` 的 tab 排在 `utils` 之前
  （在 `_FUNCTIONS` 之前 extend）。

**改 `frontend/src/api/template.ts`：** `FunctionMeta` 加 `kind?: 'expr' | 'snippet'`。

**改 `frontend/src/components/workbench/FunctionLibrary.vue`：**

- `kind === 'snippet'` 的卡片隐藏「试运行」「插入」两个按钮 —— `$if` / `$set`
  插到光标处插进去就是 JSON 语法错，`/template/try` 也只接受裸表达式跑不了它们。
- `kind === 'snippet'` 的示例改用 `<pre class="fn-eg-multi">` 渲染（现有
  `<code class="fn-eg">` 是单行 `display:block` 样式，多行 JSON 会挤成一坨）。
- `kind` 缺失按 `'expr'` 处理，存量 358 条条目行为不变。

### 5. 守卫

`gen_manual_locales.py --check` 继续守住整个注入区块（含新的方法全表）。

`backend/tests/test_faker_doc.py`：

| 用例 | 断言 |
|---|---|
| `test_manual_has_the_locale_tables_injected`（改） | 补：288 条方法的签名都在区块内 |
| `test_manual_has_exactly_one_star_per_mark`（新） | 区块内 ★ 数量 === `len(by_short)` === 56 |
| `test_locale_tables_match_source`（改，:313） | 删 `marked_writing_markdown_table` 断言，改验 ★ 分布与 `by_short()` 一致 |
| `test_marked_writing_table_returns_list`（**删**，:323） | 函数已删，用例一并删 |
| `test_generated_tables_have_no_character_split_lines`（改，:337） | 断言对象改为「一张语言表 + 方法全表」 |
| `test_marked_writing_table_matches_by_short`（**删**，:355） | 同上 |
| `test_every_context_entry_renders`（新） | 每条 `context` 条目的示例用 `build_default_context()` 真实 `render_text` 通过 |
| `test_every_directive_example_is_valid_json`（新） | 每条 `directive` 示例 `json.loads` 通过 |

`test_every_context_entry_renders` 是 §3 那类错误的守门人：文档教了一个调不通的
写法，面板「试运行」直接报错，用户照抄模板就是坏的。

`scripts/audit_manual.py` 跑一遍确认手册整体结构没坏。

## 验证

后端：

```
cd backend
.venv/bin/python scripts/gen_manual_locales.py
.venv/bin/python scripts/gen_manual_locales.py --check   # 退出码 0
.venv/bin/pytest tests/test_faker_doc.py tests/test_manual_consistency.py -q
python ../scripts/audit_manual.py
```

前端：

```
cd frontend && ./node_modules/.bin/vue-tsc --noEmit
```

手工（浏览器 5173，唯一前端入口）：

1. 打开「用户手册」抽屉 → §8.5：确认只有一张 93 行语言表，★ 有 56 处
2. 确认「faker 方法全表」自研 34 条平铺，其余 254 条在可展开的 `<details>` 里
3. 打开「函数库」抽屉：新增「上下文变量」「控制指令」两个 tab
4. 控制指令卡片无「试运行」「插入」按钮，示例是多行 JSON 代码块
5. 上下文变量卡片点「试运行」，例如 `request.method` 返回 `GET`

## 影响面

| 文件 | 改动 |
|---|---|
| `backend/app/template/faker_doc.py` | 加 `faker_method_markdown_tables()`；`locale_markdown_table()` 加 ★ 列；删 `marked_writing_markdown_table()` |
| `backend/scripts/gen_manual_locales.py` | 区块内容改为「一张语言表 + 方法全表」 |
| `backend/app/template/manual.py` | 加 `kind` 字段、`context_entries()`、`directive_entries()`、两个分类标签 |
| `backend/tests/test_faker_doc.py` | 上述 5 处用例改动 |
| `docs/user-manual.md` | 删 56 行表 + ⚠️ 块 + 「常用方法」15 行；加方法全表；修 `client_ip` |
| `frontend/src/api/template.ts` | `FunctionMeta` 加 `kind?` |
| `frontend/src/components/workbench/FunctionLibrary.vue` | 按 `kind` 分流按钮与示例样式 |

不改：`faker_locales.py`、`faker_fns.py`、`json_ast.py`、`context.py`、`engine.py`。