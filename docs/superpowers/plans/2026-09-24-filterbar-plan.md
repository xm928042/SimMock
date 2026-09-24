# 筛选栏修复 + 对齐实现计划

> **面向 AI 代理的工作者：** 必需子技能：使用 superpowers:subagent-driven-development（推荐）或 superpowers:executing-plans 逐任务实现此计划。步骤使用复选框（`- [ ]`）语法来跟踪进度。

**目标：** 修日志页按钮组挤压变形，并把用户管理页筛选栏向日志基准对齐。

**架构：** 纯前端 CSS/模板微调。日志页只改弹性策略（定宽体系不动）；用户管理页只改尺寸字号间距（结构不动）。无后端、无依赖、无迁移。

**技术栈：** Vue 3 SFC scoped CSS、Element Plus、真实浏览器验证（Playwright + /tmp 截图）。

---

## 文件结构

- 改：`frontend/src/views/LogListView.vue` —— 仅 `.filter-actions` 一条规则（任务 1）。
- 改：`frontend/src/views/UserManagementView.vue` —— 筛选区尺寸字号间距（任务 2）。
- 不碰：后端、AppShell、其他视图、筛选逻辑与 API。

---

### 任务 1：日志页按钮组整组换行

**文件：**
- 修改：`frontend/src/views/LogListView.vue:600-604`（`.filter-actions` 规则）
- 测试：`cd frontend && ./node_modules/.bin/vue-tsc --noEmit` + 浏览器三视口截图（/tmp）

- [ ] **步骤 1：改弹性策略（保持拉伸、禁止压扁）**

```css
.filter-actions {
  margin-left: 0;
  flex: 1 0 296px;
}
```

即把 `flex: 1; min-width: 0;` 换成 `flex: 1 0 296px`（可拉伸、不可压缩、基准 296px = 115+12+115+12+展开约42px，与根因测量的 nowrap 内层需求一致）。宽屏仍撑满（展开按钮贴右边缘与现状一致）；空间不足时整组掉下一行，不再压成 48.5px。

- [ ] **步骤 2：跑类型检查**

运行：`cd frontend && ./node_modules/.bin/vue-tsc --noEmit`
预期：PASS（零输出，exit 0）

- [ ] **步骤 3：浏览器三视口验证（截图 /tmp）**

1500px+展开（原变形点：按钮组应整组换行、宽 296px 不压扁）、1700px+展开（单行，展开贴右）、1500px+收起（单行）。断言：无 `scrollWidth>clientWidth`、按钮宽 115px。

- [ ] **步骤 4：Commit（只提交本文件）**

```bash
git add frontend/src/views/LogListView.vue
git commit -m "fix(logs): 筛选按钮组空间不足整组换行，不再压扁"
```

---

### 任务 2：用户管理页向基准对齐

**文件：**
- 修改：`frontend/src/views/UserManagementView.vue`（筛选区 :25/26/36/45/50-51/847-857/862/843）
- 测试：同任务 1（vue-tsc + 两页对照截图）

- [ ] **步骤 1：尺寸对齐（5 处）**

```vue
<!-- :25 去 size="default"；:26 宽 220px→170px；:36 130px→170px；:45 110px→170px -->
<!-- :50-51 查询/重置加定宽 115px + icon（对标 LogListView :34-39/:613-621） -->
<!-- :862 actions 区 gap 8→12 -->
```

- [ ] **步骤 2：标题对齐**

```vue
<!-- :847-852 h2 18px/700 → 14px/600；副标题 :853-857 弱化或删；:843 margin-bottom:14px 与基准节奏对齐 -->
```

- [ ] **步骤 3：跑类型检查 + 对照截图**

运行：`cd frontend && ./node_modules/.bin/vue-tsc --noEmit`（PASS）；
两页同视口对照截图：控件同高 32px、同宽 170px、标题同级。

- [ ] **步骤 4：Commit（只提交本文件）**

```bash
git add frontend/src/views/UserManagementView.vue
git commit -m "style(users): 筛选栏向日志基准对齐（尺寸字号间距）"
```

---

## 自检

- 规格覆盖：§1→任务 1（弹性策略+三视口）；§2→任务 2（尺寸 5 处+标题）；§3→各任务步骤 2/3（vue-tsc+截图矩阵，含收起/悬浮跟随抽查）。无遗漏。
- 占位符扫描：无；每步含真实代码与真实命令；`296px` 与根因测量一致，`115/170/72` 与基准代码一致。
- 类型一致：只改 CSS/模板属性，无新类型与签名；两任务文件无交集，可独立提交回滚。
