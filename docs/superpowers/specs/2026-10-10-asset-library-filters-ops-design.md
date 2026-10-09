# 资源库页筛选区与操作列改版 — 设计规格

日期：2026-10-10
状态：待实现
关联：`frontend/src/views/AssetLibraryView.vue`（949 行）

## 1. 背景与问题

用户对资源库页提了三条：

1. 页面设计参考**调用日志**（`LogListView.vue`），要有「查询」按钮；
   「上传文件」「添加外部链接」保留，**去掉「刷新」按钮**（对这一块无用）。
2. 筛选**必须点按钮才查**，而不是按 Enter。
3. 「预览」与「展示」考虑合二为一 —— 操作栏看着很奇怪。

查证现状后，第 3 条的根因比"看着奇怪"更具体：

- 「展示」列（`label="展示"`, width 86）是一个**纯展示 tag**，写「预览」或「下载」
- 「操作」列（width 200）里的 `el-switch` **显示同样的信息**（`inline-prompt` +
  `active-text="预览"` / `inactive-text="下载"`），而且**能改它**

即同一信息显示两遍。操作列 200px 的格子里挤着「编辑 + 40px 滑块 + 删除」，
而这个页面根本不需要那么宽。

## 2. 目标与非目标

### 目标

- 筛选区与调用日志同构：`el-form :inline` + 「查询」「重置」两个按钮
- 筛选**只由「查询」触发**（Enter 保留为快捷键，但不是唯一入口）
- 去掉「刷新」；它的作用被「查询」完全覆盖
- 删掉「展示」列，档位由操作列的滑块独占呈现，操作列收窄

### 非目标

- 不改后端任何接口、字段、语义（`delivery` 仍是 `inline`/`attachment`）
- 不动 `AssetPicker.vue`（「选择资源」弹窗）—— 用户确认"引用列表页"指的就是
  资源库页本身，弹窗那一排 Enter 查询**保持原样**
- 不改 `AssetPicker` / `LogListView` / `AuditLogsView` 等其它页面的筛选写法
- 不引入重置按钮之外的第三个按钮

## 3. 设计

### 3.1 页头（`.al-head`）

```
资源库  上传一次，响应模板多处引用          [上传文件] [添加外部链接]
```

- **删除「刷新」按钮**及其 `@click="reload()"` 绑定
- 上传 / 添加外部链接**位置、样式、`canEdit` 门禁一律不动**
- 理由：`reload()` 仍作为「查询」「重置」的内部实现被调用，只是不再是独立按钮

### 3.2 筛选行 —— 改成与调用日志同构

```
已用 3.0MB / 上限 200.0MB（按原始字节计，实际入库约 ×1.33）

┌ 搜索资源名 ──┐ ┌ 请选择 ┐ ┌ 资源 ID ┐  [🔍 查询] [↺ 重置]
└─────────────┘ └────────┘ └────────┘
```

结构改造（照 `LogListView.vue:23-62` 的写法）：

```vue
<el-form :inline="true" class="al-filters" @submit.prevent>
  <el-form-item class="al-filters-item">
    <el-input v-model="keyword" placeholder="搜索资源名" clearable
              class="al-search" @keyup.enter="applyFilters()" />
  </el-form-item>
  <el-form-item class="al-filters-item">
    <el-select v-model="kindFilter" class="al-kind">…</el-select>
  </el-form-item>
  <el-form-item class="al-filters-item">
    <el-input v-model="assetIdRaw" placeholder="资源 ID" clearable
              class="al-id" @keyup.enter="applyFilters()" />
  </el-form-item>
  <el-form-item class="al-filters-item">
    <el-button type="primary" :loading="loading" @click="applyFilters()">
      <el-icon><search /></el-icon><span>查询</span>
    </el-button>
    <el-button @click="onResetFilters">
      <el-icon><refresh-left /></el-icon><span>重置</span>
    </el-button>
  </el-form-item>
</el-form>
```

**触发规则表**

| 动作 | 之前 | 之后 |
|---|---|---|
| 名称框按 Enter | 查 | **查**（保留，用户确认） |
| 名称框点 ✕ clear | 查 | **不查**（条件已空，等点查询） |
| 名称框改字 | 不查 | 不查 |
| 类型下拉改 | **查** | **不查** ← 与名称/ID 对齐 |
| ID 框按 Enter | 查 | 查 |
| ID 框点 ✕ clear | 查 | 不查 |
| 点「查询」 | — | **查** |
| 点「重置」 | — | 清空三条件 + 查 |

> ⚠️ **类型下拉不再自动查**是这轮最容易被意外的一点：用户确认过「点了才查」。
> 理由：不一致的行为（改文字不查、改下拉查）会让用户搞不清当前列表对应哪组条件。

**「重置」做什么**：清空 `keyword` / `kindFilter` / `assetIdRaw` / `idError`，
然后 `reload()` 拉全量（回到第 1 页）。与 `LogListView` 的 `onReset` 同义。

**ID 校验的时机**：`assetIdRaw` 的数字校验目前挂在输入时。改为**点查询时才校验**
——`applyFilters()` 入口先跑校验，不通过则不发请求并照旧显示 `idError`。
理由：填到一半（比如先输 `1` 再改成 `12`）不该红着提示"不是数字"。

### 3.3 表格 —— 删「展示」列

```
… │ 类型 │ 文件格式 │ 大小 │ 尺寸 │ 引用 │ 操作 │
                                  │  0   │ 编辑 [预览 ⬤] 删除 │
```

- **删除 `label="展示"` 整列**（tag 与滑块信息重复）
- 「操作」列 `width` **200 → 130**
- 滑块**不动**：`active-value="inline"` / `inactive-value="attachment"` /
  `inline-prompt` / `active-text="预览"` / `inactive-text="下载"` /
  `@change="onDeliveryChange(row, $event)"` 全部保留
- 宽度依据：编辑(link 约 32) + 滑块(40) + 删除(32) + 两处 gap(8×2) + 格内边距(16) ≈ 130

**信息是否丢失**：不丢。`inline-prompt` 让滑块本体直接画出「预览」/「下载」，
且它是可改控件，用户的可发现性比只读 tag 更高。

### 3.4 保留不变的部分（明确列出，防误伤）

- 「资源 ID」列**继续留在 `canEdit` 门禁之外**（只读用户也要能复制引用串）
- 「资源 ID」列宽 136、`row-key="id"`、配额提示、`overQuota` 告警
- `idError` 的 `data-testid="al-id-error"`（E2E 选择器）
- 编辑弹窗里的引用警告（`kind === 'url' && ref_count > 0`）
- 窄屏布局：`.al-filters` 的 `flex-wrap: <900px 换行` 行为

## 4. 测试

现有 `scripts/asset-library-edit.test.mts` §4「展示方式改两态滑块」断言的是
**操作列内的滑块**，不涉及「展示」列 —— 删列不会撞它。已核查无 `label="展示"`
相关断言。

新增（写进 `asset-library-edit.test.mts`，沿用现有 `readFileSync` + 形状钉的写法，
因为该项目没有组件测试运行器）：

| # | 断言 | 判据 |
|---|---|---|
| 1 | 「刷新」按钮已消失 | `!/>刷新</` 或 `!/>\s*刷新\s*</` 匹配 `<template>` 段 |
| 2 | 有「查询」按钮且调 `applyFilters` | `tpl` 含 `@click="applyFilters()"` |
| 3 | 有「重置」按钮且调 `onResetFilters` | 同上 |
| 4 | 类型下拉不再自动查 | `!/<el-select[^>]*@change="applyFilters"/` |
| 5 | 名称框仍保留 Enter 快捷键 | `@keyup.enter="applyFilters()"` 仍在 |
| 6 | 「展示」列已移除 | `!tpl.includes('label="展示"')` |
| 7 | 操作列收窄到 ≤140 | `width="1[0-4][0-9]"` |
| 8 | 滑块仍在操作列且两态文字齐全 | 沿用现有 §4 断言 |
| 9 | `onResetFilters` 清空三个 ref 并调 `reload` | 函数体形状 |

> 形状钉只证明源码里写着这些字符串，管不到运行时。真值域仍由
> `vue-tsc`（模板表达式类型检查）与浏览器实测兜底。

## 5. 手册同步（AGENTS.md DoD 门禁）

`docs/user-manual.md` 的资源库章节需同步：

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