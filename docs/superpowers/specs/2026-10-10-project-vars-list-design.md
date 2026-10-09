# 全局变量页列表化改版 — 设计规格

日期：2026-10-10
状态：待实现
关联：`frontend/src/views/ProjectVarsView.vue`（326 行）
前序：`2026-10-10-asset-library-filters-ops-design.md`（资源库页改版）
**共享同一套排版约定**，见 §2。

## 1. 背景与问题

用户对全局变量页提：也需要一个列表页，要设计合理的查询及样式布局。

现状（`ProjectVarsView.vue`）的问题比资源库页更多：

| 问题 | 现状 |
|---|---|
| **没有查询** | 完全没有筛选框，靠肉眼看全量表格 |
| **没有分页** | `list_variables` 一次性返回项目全部变量 |
| 标题排版 | `.vars-title` 16px/700 —— 与资源库同款孤儿规格 |
| 有「刷新」按钮 | 与资源库页同一个毛病 |
| 副标题挤成一行 | `${vars.project.名}` 提示与标题 baseline 并排 |

变量是**人工维护**的项目级数据，一个项目通常几十条、上百条就到头了。
但「没有查询 + 没有分页」意味着：变量一多，用户既筛不出来、也不知道总共多少条。

## 2. 排版约定（**直接用资源库页那轮抽到全局的类，本页不新增任何样式约定**）

排版的全部来源是 `styles/theme.css` 里新增的 `.page-header` / `.page-title` /
`.page-subtitle` / `.page-filters` / `.page-filter-input`
（见 `2026-10-10-asset-library-filters-ops-design.md` §3.1）。

**本页不写一行自己的 `.page-header { … }`** —— 各页各抄一份正是"标题规格
分叉"的成因，本轮就是要消灭它。

```vue
<header class="page-header">
  <div>
    <h1 class="page-title">全局变量</h1>
    <p class="page-subtitle">模板用 ${vars.project.名} 引用，值掩码显示</p>
  </div>
  <div class="vars-actions">…新建变量…</div>
</header>
```

- 标题 + 副标题改**上下堆叠**（现状 `.vars-title-row` 是同一行 baseline 并排）
- 删除 `vars-head` / `vars-title-row` / `vars-title` / `vars-hint` 四个类
- **不写 `font-family`**（`theme.css:69-79` 已给）
- 本页副标题色**保持** `--mp-color-text-secondary`（现状已经是对的；
  资源库那边是从 `placeholder` 提上来的）

筛选行：

```vue
<el-form :inline="true" class="page-filters" @submit.prevent>
  <el-form-item>
    <el-input v-model="keyword" placeholder="搜索变量名" clearable
              class="page-filter-input" @keyup.enter="onQuery()" />
  </el-form-item>
  <el-form-item>
    <el-button type="primary" :loading="loading" @click="onQuery()">
      <el-icon><search /></el-icon><span>查询</span>
    </el-button>
    <el-button @click="onResetFilters">
      <el-icon><refresh-left /></el-icon><span>重置</span>
    </el-button>
  </el-form-item>
</el-form>
```

**不用 `label`**：只有一个筛选项，`placeholder` 已说明。

## 3. 后端改动

### 3.1 `GET /projects/{id}/bank-variables` 加分页与筛选

**响应形状变更（破坏性）**：`list[VariableRead]` → `VariablePage`

```python
class VariablePage(BaseModel):
    """分页信封。与 `schemas/asset.py::AssetList` 同形。"""
    items: list[VariableRead]
    total: int
```

新增查询参数：

| 参数 | 类型 | 约束 | 说明 |
|---|---|---|---|
| `page` | int | `ge=1, le=MAX_PAGE` | 页码，从 1 开始 |
| `page_size` | int | `ge=1, le=200` | 默认 20 |
| `keyword` | str? | — | 按变量名模糊搜索 |
| `masked` | bool | — | 保持原样 |

实现照 `routers/assets.py:347-380` 的 `list_assets`：

- **`page` 用 `Query(ge=1)` 而不是 `max(page-1, 0)`**：后者让 `page=0` 静默返回
  第一页，是「答非所问」而不是报错
- **offset 必须过 `page_offset()`**（`app/utils/pagination.py`）：MySQL 的
  `LIMIT` offset 是**无符号** BIGINT，越界不是空集而是 **1064 语法错**，
  且该异常不在 `IntegrityError` 里 → 没有 handler 接 → **500**。
  触发只需一个 query 参数，两道防线互不依赖
- **先 `count` 再 `offset/limit`**：服务端分页必须这样，前端过滤只能筛当前这页、
  `total` 还是未筛前的数，翻页漏项
- **`keyword` 转义后 LIKE**：复用项目里既有的 LIKE 转义助手（`list_assets`
  同一写法），**不自己拼 `%`**，否则用户搜 `%` / `_` 会命中全部

### 3.2 兼容性

`list_variables` 只有 `ProjectVarsView.vue` 一个前端消费者
（`api/bank.ts:275`）。后端侧断言会受影响的**已定位到 4 处**：

| 位置 | 断点 |
|---|---|
| `tests/test_bank.py:369` | `got = {v["name"]: v for v in rl.json()}` |
| `tests/test_bank.py:1555` | 同上（`for qs in ("", "?masked=true")`） |
| `tests/test_bank.py:1564` | `for v in rm.json()` |
| `tests/test_bank_variable_size.py:186/224/228` | 建/删后回列表校验 |

改法统一为 `r.json()["items"]`。**不改断言的语义**（掩码口径、来源字段、
`updated_at` 非空都继续验），只改取值路径 —— 否则「为了让测试过而放松断言」
正是这个仓反复吃过亏的地方。

## 4. 前端改动

### 4.1 筛选行

```
┌ 搜索变量名 ─────┐  [🔍 查询]
└────────────────┘
```

一个筛选项 + 按钮，所以 grid 在宽屏下是 2 列（输入框 1fr + 按钮 1fr）。

**触发规则**（与资源库页一致）

| 动作 | 之前 | 之后 |
|---|---|---|
| 变量名框按 Enter | — | **查**（快捷键保留） |
| 变量名框改字 | — | 不查 |
| 变量名框点 ✕ clear | — | 不查 |
| 点「查询」 | — | **查** |
| 点「重置」 | — | 清空 + 查 |
| 点「刷新」 | 拉全量 | **按钮删除** |

「重置」= 清空 `keyword` + 回第 1 页 + 重新请求。

### 4.2 页头按钮

- **删除「刷新」**（与资源库页同一处置）
- 「新建变量」保留在页头右侧，`canEdit` 门禁不动
- 按钮 `size="small"`，与项目全局 small 档（12.5px）一致

### 4.3 分页器

加在表格下方，照资源库页的 `el-pagination`：

```vue
<el-pagination
  class="vars-page-bar"
  layout="prev, pager, next, total"
  :total="total"
  :page-size="PAGE_SIZE"
  :current-page="page"
  @current-change="onPageChange"
/>
```

`layout` 与资源库页一致（`prev, pager, next, total`）—— 不加 `sizes`，
本页 page_size 固定 20（变量量级不需要改档）。

### 4.4 明文/掩码的跨页取舍

`plainCache` / `revealedIds` 是**按 id 存**的，切页后回来仍在（这是对的：
用户翻页是为了看别的变量，不是为了丢明文）。但要保证：

- 切页**不清空** `revealedIds`（否则用户在第 1 页点「查看」，去第 2 页再回来
  会被迫重新拉一次明文）
- 新建/编辑/删除后仍按现有逻辑 `revealedIds.delete(id)` +
  `delete plainCache[id]`（值变了，旧明文是脏的）

## 5. 测试

### 5.1 后端（`tests/test_bank.py` 新增）

| # | 断言 |
|---|---|
| 1 | 响应是 `{items,total}` 信封而非数组 |
| 2 | 默认第 1 页 20 条，`total` 是**未筛选**的全量数 |
| 3 | `keyword` 命中名字包含子串的条目 |
| 4 | `keyword` 无命中 → 空 items，`total=0`（不是 404、不是全量） |
| 5 | `page=0` / `page=-1` → **422**（不是静默回第一页） |
| 6 | `page=10**7` → **422**（`le=MAX_PAGE`） |
| 7 | `page_size=201` → **422** |
| 8 | `keyword` 含 `%` / `_` 按字面匹配，不命中全部 |
| 9 | `masked=true` 与分页叠加仍生效 |
| 10 | 排序仍按 id 升序 |

第 8 条要特别写：LIKE 未转义时 `keyword=%` 会返回全部行，而用户以为
「没有叫 % 的变量」。

### 5.2 前端

本仓没有组件测试运行器，沿用 `scripts/*.test.mts` 的**源码形状钉**写法
（`readFileSync` + 正则），写入 `scripts/project-vars.test.mts`：

| # | 断言 |
|---|---|
| 1 | 「刷新」按钮已消失 |
| 2 | 有「查询」按钮且调 `onQuery` |
| 3 | 变量名框仍有 `@keyup.enter` |
| 4 | 有「重置」按钮且调 `onResetFilters` |
| 5 | 用了 `el-pagination` 且 `:total="total"` |
| 6 | 标题用 `page-title` / `page-subtitle` |
| 7 | 旧类 `vars-title` / `vars-hint` 已删 |
| 8 | 筛选行用 grid（`grid-template-columns` 存在） |

### 5.3 与资源库页的一致性

因为两页用的是**全局类**，一致性由 `page-style.test.mts` 一处守住
（见资源库规格 §4）：`theme.css` 有这些类，且各 `.vue` 里**不再自带副本**。

本页的 `.vue` 里若出现 `class="page-filters"` 就说明确实在用全局约定；
若哪天有人为了「改一下这个页」在本页重写一份 `.page-filters { … }`，
由同一条「本页无自带副本」断言挡住。

## 6. 手册同步（AGENTS.md DoD 门禁）

`docs/user-manual.md` 的全局变量章节需同步：

- 新增「查询 / 重置」与分页的说明
- 「刷新」按钮从界面描述里删除
- 变量多了可以用变量名搜

## 7. 已确认的决策

| 决策 | 选择 | 来源 |
|---|---|---|
| 查询实现方式 | **后端加筛选 + 分页** | 用户 |
| 查哪些字段 | 只搜变量名 | 用户 |
| 响应形状 | 换成分页信封 `{items,total}` | 用户 |
| 刷新按钮 | 删除（同资源库页） | 推定，用户已认可该页处置 |
| 排版来源 | 抽到 `theme.css` 全局，本页不新增样式约定 | 用户「和系统其余列表页保持相同风格」 |