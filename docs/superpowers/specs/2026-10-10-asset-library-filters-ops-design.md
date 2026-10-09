# 资源库页筛选区、页头排版与操作列改版 — 设计规格

日期：2026-10-10
状态：待实现
关联：`frontend/src/views/AssetLibraryView.vue`（949 行）
同批：`2026-10-10-project-vars-list-design.md`（全局变量页，共用 §3.5 的排版约定）

## 1. 背景与问题

用户对资源库页提了三条，并在第二轮追加了一条排版要求：

1. 页面设计参考**调用日志**（`LogListView.vue`），要有「查询」按钮；
   「上传文件」「添加外部链接」保留，**去掉「刷新」按钮**。
2. 筛选**必须点按钮才查**，而不是按 Enter。
3. 「预览」与「展示」考虑合二为一 —— 操作栏看着很奇怪。
4. 追加：**样式及文字字体要选一个适配项目的样式及合理的布局**。

第 3 条查证后，根因比"看着奇怪"更具体：

- 「展示」列（`label="展示"`, width 86）是**纯展示 tag**
- 「操作」列（width 200）里的 `el-switch` **显示同样的信息**
  （`inline-prompt` + `active-text="预览"` / `inactive-text="下载"`），且**能改它**

即同一信息显示两遍。200px 的格子里挤「编辑 + 40px 滑块 + 删除」，
这个页面根本不需要那么宽。

第 4 条查证后发现：**全项目有三套标题规格并存**，资源库那套是个孤儿：

| 页面 | 类名 | font-size | font-weight | color |
|---|---|---|---|---|
| 项目列表 / 审计日志 | `.page-title` | 22px | 600 | `--mp-color-text-primary` |
| **资源库** | `.al-title` | **16px** | **700** | `--mp-color-text-primary` |
| 调用日志 | `.lg-title` | **14px** | 600 | **#303133（硬编码）** |

且前两套的 CSS 在两个文件里**逐字重复**（各一份副本）。

## 2. 目标与非目标

### 目标

- 筛选区与调用日志同构：`el-form :inline` + 「查询」「重置」两个按钮
- 筛选**只由「查询」触发**（Enter 保留为快捷键，但不是唯一入口）
- 去掉「刷新」；它的作用被「查询」完全覆盖
- 删掉「展示」列，档位由操作列的滑块独占呈现，操作列收窄
- **排版并入项目既有约定**：页头抽成全局类，资源库删掉自己的四份副本

### 非目标

- 不改后端任何接口、字段、语义（`delivery` 仍是 `inline`/`attachment`）
- 不动 `AssetPicker.vue`（「选择资源」弹窗）—— 用户确认"引用列表页"指的就是
  资源库页本身，弹窗那一排 Enter 查询**保持原样**
- 不改 `AssetPicker` / `LogListView` / `AuditLogsView` 等其它页面的**筛选写法**
- 不引入重置按钮之外的第三个按钮
- **不改调用日志那套 `lg-title`** —— 它是既有事实，本轮只是不让资源库
  继续分叉。调用日志页的标题统一是另一次改动（含视觉回归），不在本轮
- 不写 `font-family`（全局已给）

## 3. 设计

### 3.1 排版约定抽到全局（**本轮的前置改动**）

`page-header` / `page-title` / `page-subtitle` 现在在 `ProjectListView.vue`
与 `AuditLogsView.vue` 里**各有一份逐字相同的副本**。资源库与全局变量页再各抄
一份，就是四份可以各自漂移的副本 —— 而"标题规格不统一"正是当前问题的成因。

**改为抽到 `src/styles/theme.css`**（该文件已是全局 token + 通用类的落点，
现有 `.el-button` 统一、`--mp-*` token、`.mp-sysicon--*` 都在里面）：

```css
/* =========================================================================
 * 列表页页头：标题 + 副标题上下堆叠，右侧放主操作。
 *
 * 原本在 ProjectListView / AuditLogsView 各存一份逐字相同的副本；本轮起
 * 全局一份，资源库 / 全局变量页也走这套。
 * 「标题与副标题同一行并排」是 16px/700 那套旧写法，与本文件其余部分不一致。
 * ========================================================================= */
.page-header {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  margin-bottom: 20px;
}
.page-title {
  margin: 0 0 4px;
  font-size: 22px;
  font-weight: 600;
  color: var(--mp-color-text-primary);
  line-height: 1.2;
}
.page-subtitle {
  margin: 0;
  font-size: 13px;
  color: var(--mp-color-text-secondary);
}
```

同时新增两个筛选行工具类（照 `LogListView.vue:624-652` 那套已验证的写法）：

```css
/* 列表页筛选行：auto-fit 栅格，列数随容器自动换。
   用它而不是 flex + flex-wrap —— 后者给按钮组留不出确定的宽度基准，
   窄屏下按钮会掉到任意位置（LogListView 曾为此迭代过两轮）。 */
.page-filters {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(200px, 100%), 1fr));
  column-gap: 16px;
  row-gap: 4px;
  align-items: center;
}
.page-filters :deep(.el-form-item) { margin-bottom: 0; margin-right: 0; }
.page-filter-input { width: 100% !important; }
/* 统一控件内框几何：EP 默认 el-input(1px 11px) / el-select(4px 12px)
   各不相同，外框对齐但框内文字起始差 1~4px，同行扫过去明显参差。 */
.page-filter-input :deep(.el-input__wrapper),
.page-filter-input :deep(.el-select__wrapper) {
  padding: 1px 11px;
  min-height: 32px;
  box-sizing: border-box;
}
```

> `:deep()` 在**全局非 scoped 样式**里无效。`theme.css` 是普通 CSS（不 scoped），
> 这里的 `:deep()` 要写成裸后代选择器：
> `.page-filters .el-form-item { … }`。实现时按普通选择器写。

**同步动作**：`ProjectListView.vue` 与 `AuditLogsView.vue` 删掉各自的三段
副本，改用全局类。它们当前的渲染结果**逐像素不变**（值完全一致）。

### 3.2 页头（结构 + 排版）

**结构**

```
资源库                              [上传文件] [添加外部链接]
上传一次，响应模板多处引用
```

- **删除「刷新」按钮**及其 `@click="reload()"` 绑定
- 上传 / 添加外部链接**位置、样式、`canEdit` 门禁一律不动**
- `reload()` 仍作为「查询」「重置」的内部实现被调用，只是不再是独立按钮

**排版**

```vue
<header class="page-header">
  <div>
    <h1 class="page-title">资源库</h1>
    <p class="page-subtitle">上传一次，响应模板多处引用</p>
  </div>
  <div class="al-actions">…上传文件 / 添加外部链接…</div>
</header>
```

模板从「标题 + 副标题同一行 baseline 并排」（现状 `.al-title-row`，
`AssetLibraryView.vue:26-34`）改成**上下堆叠**。

**删除的样式**：`al-head` / `al-title-row` / `al-title` / `al-hint`
（四个类由全局 `page-header` / `page-title` / `page-subtitle` 取代）。
`.al-actions` 保留（上传/添加按钮那一组）。

副标题色从 `--mp-color-text-placeholder` 提为 `--mp-color-text-secondary`
（那个色值太浅，13px 下可读性差）；字号 12px → 13px。

**字体栈不设**：全局 `theme.css:69-79` 已在 `html/body/#app` 上给了
`-apple-system / BlinkMacSystemFont / PingFang SC / Microsoft YaHei / …`，
页面级再写就是多余的。

### 3.3 筛选行 —— 交互

```
┌ 搜索资源名 ────┐ ┌ 类型 ─┐ ┌ 资源 ID ─┐  [🔍 查询] [↺ 重置]
└───────────────┘ └────────┘ └──────────┘
```

结构改造（照 `LogListView.vue:23-62`，布局用 §3.1 的 `.page-filters`）：

```vue
<el-form :inline="true" class="page-filters" @submit.prevent>
  <el-form-item>
    <el-input v-model="keyword" placeholder="搜索资源名" clearable
              class="page-filter-input" @keyup.enter="applyFilters()" />
  </el-form-item>
  <el-form-item>
    <el-select v-model="kindFilter" class="page-filter-input">…</el-select>
  </el-form-item>
  <el-form-item>
    <el-input v-model="assetIdRaw" placeholder="资源 ID" clearable
              class="page-filter-input" @keyup.enter="applyFilters()" />
  </el-form-item>
  <el-form-item class="filter-actions">
    <el-button type="primary" :loading="loading" @click="applyFilters()">
      <el-icon><search /></el-icon><span>查询</span>
    </el-button>
    <el-button @click="onResetFilters">
      <el-icon><refresh-left /></el-icon><span>重置</span>
    </el-button>
  </el-form-item>
</el-form>
```

**不用 `label`**：三个字段的 `placeholder` 已说明，加 label 只会把 200px 的列
挤窄。调用日志那边要 label 是因为它有 7 个筛选字段、名字较长。

**按钮组与三个条件同排**（普通栅格项），不 `grid-column: 1 / -1` 独占整行
—— `LogListView.vue:633-641` 有整段踩坑注释：`1/-1` + `margin-left:auto`
在 600~1600px 区间会让按钮与条件同行、中间留 700~800px 空白。
本页 3 条件 + 2 按钮，1280px 容器下 `minmax(200px,1fr)` 恰好 4 列排满一行。

**触发规则**

| 动作 | 之前 | 之后 |
|---|---|---|
| 名称框按 Enter | 查 | **查**（保留，用户确认） |
| 名称框点 ✕ clear | 查 | **不查**（条件已空，等点查询） |
| 名称框改字 | 不查 | 不查 |
| 类型下拉改 | **查** | **不查** ← 与名称/ID 对齐 |
| ID 框按 Enter | 查 | 查 |
| ID 框点 ✕ clear | 查 | 不查 |
| 点「查询」 | — | **查** |
| 点「重置」 | — | 清空三条件 + 回第 1 页 + 查 |

> ⚠️ **类型下拉不再自动查**是这轮最反直觉的一点（用户已确认「点了才查」）。
> 不一致的行为（改文字不查、改下拉查）会让用户搞不清当前列表对应哪组条件。

**「重置」做什么**：清空 `keyword` / `kindFilter` / `assetIdRaw` / `idError`，
然后 `reload(1)`。与 `LogListView` 的 `onReset` 同义。

**ID 校验时机**：`assetIdRaw` 的数字校验从「输入时」改到**点查询时** ——
`applyFilters()` 入口先校验，不通过则不发请求并照旧显示 `idError`。
理由：填到一半（先输 `1` 再改 `12`）不该红着提示"不是数字"。

**按钮尺寸**：`size="small"`（项目全局 small = 12.5px / 纵5 横10），
与页头「上传文件」「添加外部链接」一致。

### 3.4 配额行的层级

现状 `已用 3.0MB / 上限 200.0MB（按原始字节计，实际入库约 ×1.33）` 是一行
正文色文字，视觉权重与页头标题同一档 —— 截图里能看出它在抢注意力，
可它只是常驻的状态说明。

定为**次级信息**：`font-size: 12px` + `--mp-color-text-secondary`，
并把括号里的口径说明拆成悬浮提示（`×1.33` 只在有人细究时才需要，
不该常驻占一行宽度）：

```vue
<p v-else class="al-quota-hint">
  {{ quotaText }}
  <el-tooltip content="按原始字节计；库里存的是 base64，实际入库约 ×1.33">
    <span class="al-quota-note"><el-icon><info-filled /></el-icon></span>
  </el-tooltip>
</p>
```

超限态（`overQuota`）走 `el-alert type="error"`，**不动** —— 那是要人处理的事。

> 这一条是我的判断（用户只提了"字体和布局要适配"），若觉得多此一举可砍掉。

### 3.5 表格 —— 删「展示」列

```
… │ 类型 │ 文件格式 │ 大小 │ 尺寸 │ 引用 │ 操作 │
                                  │  0   │ 编辑 [预览 ⬤] 删除 │
```

- **删除 `label="展示"` 整列**
- 「操作」列 `width` **200 → 130**
- 滑块**不动**：`active-value="inline"` / `inactive-value="attachment"` /
  `inline-prompt` / `active-text="预览"` / `inactive-text="下载"` /
  `@change="onDeliveryChange(row, $event)"` 全部保留
- 宽度依据：编辑(link ≈32) + 滑块(40) + 删除(32) + gap(8×2) + 内边距(16) ≈ 130

**信息不丢失**：`inline-prompt` 让滑块本体直接画出「预览」/「下载」，
且它是可改控件，用户可发现性比只读 tag 更高。

### 3.6 明确保留不变的部分（防误伤）

- 「资源 ID」列**继续留在 `canEdit` 门禁之外**（只读用户也要能复制引用串）
- 「资源 ID」列宽 136、`row-key="id"`、配额提示、`overQuota` 告警
- `idError` 的 `data-testid="al-id-error"`（E2E 选择器）
- 编辑弹窗里的引用警告（`kind === 'url' && ref_count > 0`）
- 分页器现状（已有）

## 4. 测试

现有 `scripts/asset-library-edit.test.mts` §4「展示方式改两态滑块」断言的是
**操作列内的滑块**，不涉及「展示」列 —— 已核查全库无 `label="展示"` 相关断言，
删列不会撞现有测试。

新增（写进 `asset-library-edit.test.mts`，沿用现有 `readFileSync` + 形状钉的写法）：

| # | 断言 | 判据 |
|---|---|---|
| 1 | 「刷新」按钮已消失 | `<template>` 段无「刷新」文本 |
| 2 | 有「查询」按钮且调 `applyFilters` | `@click="applyFilters()"` |
| 3 | 有「重置」按钮且调 `onResetFilters` | 同上 |
| 4 | 类型下拉不再自动查 | 无 `<el-select…@change="applyFilters"` |
| 5 | 名称框仍保留 Enter 快捷键 | `@keyup.enter="applyFilters()"` 仍在 |
| 6 | 「展示」列已移除 | 无 `label="展示"` |
| 7 | 操作列收窄到 ≤140 | `width="1[0-4][0-9]"` |
| 8 | 滑块仍在操作列且两态文字齐全 | 沿用现有 §4 断言 |
| 9 | `onResetFilters` 清空三个 ref 并调 `reload(1)` | 函数体形状 |
| 10 | 四个旧类已删 | 无 `al-title` / `al-hint` 等 |
| 11 | 页头用全局类 | `class="page-header"` 存在 |

**全局抽取的守卫**（新建 `scripts/page-style.test.mts`）：

| # | 断言 |
|---|---|
| 1 | `theme.css` 里有 `.page-header` / `.page-title` / `.page-subtitle` |
| 2 | `ProjectListView.vue` / `AuditLogsView.vue` **不再**自带这三段副本 |
| 3 | 两个旧页面的渲染结果不变（值与抽走的那份逐字一致） |
| 4 | `theme.css` 里有 `.page-filters` / `.page-filter-input` |

第 2 条是本轮新增的**回归防线**：没有它，下次谁在某个 `.vue` 里又写一份
`.page-title` 出来，不会有任何东西变红。

> 形状钉只证明源码里写着这些字符串，管不到运行时。真值域仍由
> `vue-tsc`（模板表达式类型检查）与浏览器实测兜底。

## 5. 手册同步（AGENTS.md DoD 门禁）

`docs/user-manual.md` 资源库章节需同步：

- 筛选说明改为「点查询生效，Enter 是快捷键」
- 「刷新」按钮从界面描述里删除
- 「展示」列消失、档位改在操作列滑块上改

## 6. 已确认的决策

| 决策 | 选择 | 来源 |
|---|---|---|
| 「引用列表页」范围 | 资源库页本身（不动 AssetPicker） | 用户 |
| 预览/展示合并方式 | 删「展示」列，只留操作列滑块 | 用户未答，按推荐 |
| Enter 快捷键 | 保留（不再是唯一入口） | 用户 |
| 筛选触发 | 点了才查（下拉也不再自动查） | 用户 |
| 刷新按钮的替代 | 改成「重置」 | 用户 |
| 排版 | 跟随系统既有 `.page-title` 约定，**抽到全局**而非各页复制 | 用户「和系统其余列表页保持相同风格」 |