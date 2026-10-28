# 2026-10-28 页面审核修复 + 搜索项目名：实测记录

分支 `m1-foundation`。本文件是**证据归档**，所有结论附命令与输出。

## 提交

| commit | 内容 |
|---|---|
| `dc33628` | fix(ui): 页面审核五项修复（搜索可达性/芯片对比度/页头遮挡/端点可见） |
| `1551c30` | fix(search): 全局搜索结果补 project_names，接口行能显示所属项目名 |
| `b7afdf6` | test(ui): 补两个守卫（搜索项目名回退链 / 侧栏 Mock 端点按钮） |

## 1. 页面审核五项修复的状态

| 项 | 状态 | 守卫 |
|---|---|---|
| P0 #1 搜索可达性 + 接口行项目名 | 完成 | `chip-contrast.test.mts` 第 5 组（9 条） |
| P0 #2 方法/匹配芯片对比度 | 完成 | `chip-contrast.test.mts` 第 1–2 组 |
| P1 #3 ApiDetailView 页头遮挡 | 完成 | `header-grid-overflow.test.mts`（17 条） |
| P2 #4 Mock 端点地址可见 + 一键复制 | 完成 | `mock-endpoint-button.test.mts`（14 条，本轮补） |
| P2 #5 11px 以下功能性文字 | 完成 | `chip-contrast.test.mts` 第 3 组 |

### 浏览器实测（非静态推断）

- 搜索 `order`：接口行渲染为 `IoT 设备 · /orders/{id}/cancel`、`开放平台 · /orders/{id}`（此前是裸 id 或 `· /path` 残行）。
- 真实按键：`aria-activedescendant` 始终指向与 `.gs-item.is-active` 同一 DOM 节点；首项按 ArrowUp 不回环；Enter 跳到 `/projects/11/workbench/apis/82`；鼠标点 `#gs-opt-1` 跳到 `/projects/10/workbench/apis/76`。

## 2. 后端 project_names 的正确性

### 可见性（最优先）

`names` 查询复用 `_scope`，两层 `.where()` 在 SQLAlchemy 里是 AND。编译层证据：

```
SELECT mockplat_projects.id, mockplat_projects.name FROM mockplat_projects
WHERE mockplat_projects.id IN (1, 2, 3) AND mockplat_projects.id IN (2, 5, 7)
```

不可见项目的名字不会泄漏。但**它不是唯一防线**：`apis`/`examples` 已被 `_scope` 过滤，`logs` 分支有 `log.project_id in pids`，所以 `needed` 里本来就只剩可见 id。`_scope` 是纵深防御。

### 边界（7 条实测，脚本复刻 `projName`/`apiSub`）

| 输入 | 渲染 |
|---|---|
| 正常命中 | `IoT 设备 · /orders` |
| 键缺失但 `projects` 有 | `老项目 · /orders` |
| 两处都缺 | `#11 · /orders` |
| 孤儿接口 `project_id: null` | `/orders` |
| 旧响应（无 `project_names` 字段） | `老项目 · /orders` |
| 后端给了空项目名 `""` | `/orders` |
| `project_id: undefined` | `/orders` |

7/7 无残留分隔符、无 `undefined`。

## 3. 变异验证（逐条列「变异 → 哪个测试红」）

### 前端守卫

| 变异 | 结果 |
|---|---|
| `id == null` → `=== null` | 104→**103 失败** |
| `??` → `\|\|` | 104→**103 失败** |
| 回退链顺序调换 | 104→**103 失败** |
| apiSub 三元 → 直接拼接 | 104→**103 失败** |
| 按钮塞进 `el-tooltip` | 14→**13 失败** |
| `.proj-endpoint` width 写死 300px | 14→**12 失败** |
| 裸调 `navigator.clipboard` | 14→**13 失败** |

### 后端

| 变异 | 结果 |
|---|---|
| 删掉 `project_names=names` | `test_global_search_returns_project_names` 红 |
| 键从 `str(pid)` 改成 `pid` | 同一条红 |
| 去掉 `names` 查询的 `_scope` | **不红**（见下） |

## 4. 诚实记录：三个假绿与一个"测不到的变异"

### 假绿 1：顺序判据的锚点命中注释

判据 `gs.indexOf('project_names') < gs.indexOf('projects.find')`。变异把函数体里顺序整个调换，断言依然全绿——因为 `indexOf('project_names')` 命中的是函数**上方注释**里的同名字符串（比任何代码都靠前）。

修法：先 `gs.indexOf('const projName =')` 切出函数体，再在切片内比下标。改后变异真实变红。

### 假绿 2：CSS 正则抓到别的规则

判据 `/\.proj-endpoint\s*\{[^}]*width:\s*([^;}]+)/` 报出 `实得 "0"`——`[^}]*` 一路贪吃，抓到的是别处的 `width: 0`。于是「width 写死 300px」这种坏变异也测不出来。

修法：先 `s.indexOf('.proj-endpoint {')` 切出规则体，再在体内取 width。改后抓到真的 `calc(100% - 24px)`。

### 假绿 3：perl 替换改错了地方

变异脚本用 `perl -0pi -e 's/width: calc\(100% - 24px\)/width: 300px/'`，命中的是 `.proj-card`（两条规则宽度写法完全一样）。`grep -n` 显示改在 760 行而非 817 行。改用 Python + `assert s.count(old) == 1` + 打印变异行号。

同理 `await copyToClipboard(...)` 的缩进写成 6 空格（实际 4），perl 匹配不上，什么都没改。

### "测不到的变异"：去掉 `_scope` 不红

最初我以为这是测试缺口，加了非 admin 安全断言，变异**仍然不红**。查清原因：alice 搜不到 bob 的接口时 `apis` 为空 → `needed` 为空集 → `if needed:` 直接跳过，names 查询根本不执行，去不去 `_scope` 无差别。

进一步推理确认：`needed` 里的 id 已被上游三类查询过滤，本来就只剩可见 id。**`_scope` 是纵深防御，不是唯一防线**，所以对它做变异本来就测不出差异。这是测试设计的正确结论，已在测试注释里写明，避免后人误当一条防线写断言。

## 5. 后端全量测试归因

`11 failed, 5161 passed, 7 skipped, 1 xfailed in 749.75s`

| 失败 | 归因 |
|---|---|
| `benchmark/tests/test_variants.py` 7 条 | 既有。AI prompt 快照漂移，与 search 无关（该文件 0 处引用 search，只测 `app.services.ai_assist.build_system_prompt`） |
| `benchmark/tests/test_body_field_priority.py` 1 条 | 既有。`git stash` 撤掉本改动后同样失败 |
| `benchmark/tests/test_false_negatives.py` 1 条 | 既有。同上 |
| `tests/test_ai_assist.py::test_sql_assist_repairs_write_sql_with_real_run` | 既有。同上（需真实 MySQL） |
| `tests/test_bank.py::test_pre_steps_real_mysql_injects_bank_vars` | 既有。同上 |

方法：`git stash push -- backend/app/routers/search.py backend/tests/test_search.py` → 重跑 5 条代表 → 5/5 同样失败 → `git stash pop`。search 相关失败 0 条。

前端 `npm test`：`EXIT=0`，0 个 `✗`。日志中 62 处「失败」字样全部是 `PASS`/`✓` 行的用例描述（如「JSON 解析失败」）或 `0 失败` 汇总，无真失败。

## 6. defer 项

| 项 | 原因 |
|---|---|
| ⌘K 命令面板 | 用户已同意推迟到单独一轮；已确认当前代码无命令面板实现（`meta+k` 命中均为 Monaco 编辑器快捷键），15 条路由可供下轮直接使用 |
| i18n 实施 | 用户明确「先留着设计，先把页面审核完成后一起设计实施」。设计文档 `docs/superpowers/specs/2026-10-28-i18n-design.md` §10.1 已列本轮新增文案 |
| subagent 对抗审计 | 见下 |

### subagent 审计状态

- 第一轮派出的两个审计 agent 跑 40+ 分钟无任何输出，已 `TaskStop`，**该轮审计未完成**，相关验证由我本人执行（见上文各节）。
- 随后重新派了一个只读 agent（明确禁止跑 pytest / 连 MySQL / 改文件，避免与正在跑的后端全量抢 `mockapi_test`）。结论回来后在此补记。

### 后续提交（首轮报告之后的追加）

| commit | 内容 |
|---|---|
| `5f6d999` | 把漏注册的 `asset-id-filter` 守卫接进 `npm test`（41 条断言，单独跑全过，却从没在门禁上跑） |
| `d66ee8a` | 加「守卫注册」元守卫 `guards-registered.test.mts`：扫 `scripts/` 下所有 `.test.mts` 是否都注册进某个 npm script，反向查幽灵引用 |

元守卫的判据必须扫**所有** script 而不只是 `test`：`canonical-fixed-point` 与 `pick-rule-dom-roundtrip` 有独立的 `test:canonical-gate` / `test:dom-roundtrip`，只扫 `test` 会误报（第一版就这么错的）。

变异验证：
- 从 `test` 摘掉一个守卫 → 1/2 失败（漏注册被抓）
- 注册项改成不存在的文件 → 0/2 失败（幽灵引用被抓）

最终状态：50 个守卫文件 ↔ 50 个注册项，双向对齐；`npm test` EXIT=0；四个新守卫单独跑 104+14+17+2 = 137 条全过。

---

## 9. 第三轮审计：4 个问题的独立复核与处理

### 问题 1（死变量误导）→ 已修，commit `2f56021`

keyspace 修复后 `api_projects` 没有任何读取点。AST 级复核：

```
grep -n "api_projects" app/routers/search.py
103:    api_projects = {a.id: a.project_id for a in apis}     ← 唯一出现
Store(赋值): [103]
Load(读取):  []
→ 死变量
```

问题不在死代码本身，而在它上方紧邻的注释还在说"不要并进上面的 api_projects"，
读起来像它仍在服役。已删变量本体，注释改成纯事实陈述；测试 docstring 补上
"现在靠 [(example, project_id), ...] 配对防，不经过任何以 id 为键的 dict"。

`tests/test_search.py` 改后仍 **3 passed / EXIT=0**。全仓 grep `api_projects`
代码部分归零，剩余 1 处在 `backend/tests/test_search.py:111` 的 docstring
（历史叙述），其余只在本文档里。

### 问题 2（commit message 结论强度超过事实）→ 已核实并修正，commit `2f56021` 后续

`f2201d4` 写的是"只影响 danger 语义（按钮/tag），不会碰到 error 语义的组件"。
后半句对，前半句**低估**。EP 编译产物实测：

```
$ grep -o "var(--el-color-danger[a-z0-9-]*)" node_modules/element-plus/dist/index.css | sort | uniq -c
  36 var(--el-color-danger)          ← 36 条规则引用，不是只有按钮/tag
  ...
```

其中包含 `.el-form-item__error`（本站 107 个 `el-form-item`，其中 **25 个带 `prop=`**，
即真正会渲染校验红字的；其余无 prop 的收不到 rules）与
`.el-form-item.is-error …validateIcon`（必填星号 / 校验图标）。

浏览器实测（/users 页留空用户名提交，读 `.el-form-item__error` 计算色）：

```
校验错误元素: 2
   rgb(220, 38, 38) | 请输入用户名
   rgb(220, 38, 38) | 请输入初始密码
CSS 变量: { d: '#dc2626', e: '#f56c6c' }
```

连带影响的方向是**改善**，不是回归：

| | 白底对比度 | 判定 |
|---|---|---|
| 改前 `#f56c6c` | 2.90:1 | FAIL |
| 改后 `#dc2626` | 4.83:1 | PASS |

已在 theme.css 注释里改写为"受影响的是所有消费 danger 变量的 EP 组件"，
并补 5 条守卫（组 8）钉住这个事实，防止将来有人把 danger 改回浅红时
107 处校验红字静默退化。

### 问题 3（`??` 与 `||` 的概念张力）→ 记录，不改代码

`projName` 用 `??`（后端给了空项目名时保留空串），模板/日志行用 `||`
（空项目名时升级成 `#id` 兜底）。两者在"后端给了空项目名"上处置相反，
且 chip-contrast 已有守卫在保护 `??` 不能改成 `||`。

裁决：**当前不可达**，两层职责不同所以不是矛盾。
`projName` 是取数层，职责是保真（后端说什么就是什么）；
模板行/日志行是渲染层，职责是不出现残行（空串就换兜底文案）。
已在 chip-contrast.test.mts 的注释里把这两层职责写清，避免后人以为是疏漏。
后端写入路径全部有 `or code` 兜底（recycle.py:300、audit.py 两处），
`ProjectCreate`/`ProjectUpdate` 都有 `min_length=1`，空串写不进去。

### 问题 4（`.el-alert .el-button--small` 零守卫 + 选择器过宽）→ 已修

**这一步我做错了，而且错的方式值得完整记录。**

我先扫了 9 条路由 + 接口详情页的真实 DOM，看到只有 ApiDetailView 一个 alert
内嵌 small 按钮，于是把规则收窄成 `.el-alert.sl-no-default .el-button--small`
（只想服务那一处，不替未来的 alert 做决定），并配了 7 条守卫。

**这个前提是错的。** 用"动态覆盖"反推"静态全集"漏掉了条件渲染的 3 处：

| 位置 | 按钮文案 | 为什么静态扫描扫不到 |
|---|---|---|
| `TryRunner.vue:161` | 查看调用日志 | `v-if="projectId"` |
| `ProjectSettingsView.vue:49` | 复制项目链接发给负责人 | `showApplyCard`，**访客身份**才渲染 |
| `ProjectSettingsView.vue:526` | 复制 | `newTokenRaw`，**刚创建完令牌**才渲染 |
| `ApiDetailView.vue:129` | 新建兜底响应 | 唯一有 `.sl-no-default` |

收窄后这 3 处的字号从 12px 掉到 12.5px（主题 `.el-button--small` 是 12.5px，
EP 出厂 12px，宽规则特异度 (0,2,0) 原本压住了主题档）。
**这是一次真实的 UI 回归，且是我自称"无影响"的改动引入的。**

正确做法是穷举静态源码，不是扫页面：

```
$ 穷举全仓 <el-alert> 块（非自闭合）内嵌 <el-button>
总计 4 处，全部带 size="small"
```

**修法：退回宽选择器** `.el-alert .el-button--small`。理由：
收窄的前提不成立；且 12px 与 12.5px 在"与正文同级"这个理由下没有区别
（正文 12–13px），所以这条规则的净效果不该是"让一个按钮比同族其他三个小 0.5px"。
守卫从"钉某一处细节"改成**枚举式**：4 处逐个验证"在 alert 块内 + 声明 size=small"，
外加一条元断言（4 处文案必须都还在源码里），这样将来任何一处被删/改都会红，
收窄也会红。

#### 变异验证（逐条列「变异 → 哪个测试红」）

| 变异 | 结果 |
|---|---|
| 选择器退回 `.el-alert .el-button--small` | 37→**34 失败**（3 红，同一原因的三种表现） |
| 删掉整条规则 | 37→**35 失败** |
| `font-size: 12px` → `14px` | 37→**36 失败** |
| 删掉 el-alert 上的 `sl-no-default` 类 | 37→**35 失败** |
| class 换成不相关的 `other-class` | 37→**34 失败** |
| 去掉按钮的 `size="small"` | 37→**36 失败** |

danger 连带影响（组 8，5 条）的变异：

| 变异 | 结果 |
|---|---|
| `--el-color-danger` 改回 `#f56c6c` | 42→**40 失败**（含组 6 那条 base 断言） |
| ~~删掉注释里的 `el-form-item__error` 说明~~ | ~~42→41 失败~~ | **虚报，见下** |
| 恢复"只影响 danger 语义（按钮/tag）"表述 | 42→**41 失败** |
| 加上 `--el-color-error: #dc2626` 定义 | 42→**40 失败**（组 3 反向约束 + 组 8 各一条） |

#### 过程中修掉的假绿（第 5 例，同族）

**M5 第一轮不红。** 断言窗口取的是"从 `sl-no-default` 往后 900 字符"，
而 ApiDetailView 那个 alert 之后紧接着还有另一个 small 按钮
（`<el-button size="small" type="primary" plain>`），窗口内数到 2 个 small 按钮 ——
把兜底按钮的 `size="small"` 删掉，断言被无关元素喂饱，依然全绿。

修法：先切出 `el-alert` 完整块（`class="…sl-no-default…"` 到 `</el-alert>`），
再在块内断言。重放 M5 立刻变红。

这是"锚点命中别处"假绿的第 5 例。前 4 例见 §4 与 §8，
共同点：**判据的搜索范围比目标大，范围里出现了同形态的无关内容**。

#### 过程中修掉的假红（1 例）

反向约束「不许退回宽选择器」第一版 3 条全红。原因是 theme.css 的注释里
就写着"不写成 `.el-alert .el-button--small`"这句说明，正则命中了**自己的注释**。
修法：判据先 `theme.replace(/\/\*[\s\S]*?\*\//g, '')` 剥掉 CSS 注释再查。

#### 一个操作失误（差点丢代码）

变异验证用 `git checkout frontend/src/styles/theme.css` 恢复文件，把本轮
**尚未 commit** 的收窄改动一起冲掉了（HEAD 里没有它）。发现方式：恢复后
`grep -c 'sl-no-default .el-button--small'` 返回 0。已重打该改动与完整注释。

教训：变异验证的恢复步骤要用**文件备份**（`cp` 到 /tmp），不能用
`git checkout` —— 除非确认该文件在本轮已 commit。

---

## 7. subagent 审计结论与独立复核（第二轮）

第一轮派出的两个 agent 40+ 分钟无输出，已 TaskStop。第二轮派了一个只读 agent
（禁跑 pytest / 禁连 MySQL / 禁改文件），25 分钟后返回报告。

**它确认无问题的点**（我抽最重要的三条独立复核过）：
- `_scope` 被正确复用，编译出的 SQL 两个 IN 条件 AND 在一起 —— 与我 §2 的编译层证据一致。
- 键的字符串转换前后端一致，无精度丢失。
- `needed.discard(None)` 覆盖全部 None 来源（含 `RequestLog.project_id` 确可空）。
- 无 N+1：`global_search` 内 `session.execute` 共 5 次，新增的只占 1 次。

**它报的 2 个问题，我的独立复核结果：**

### 问题 1（P1）：`api_projects` 被两种实体的 id 空间共用 → 已修，commit `c207c73` 前的后端修复

它的分析：`search.py` 第 103 行写入的键是 `Api.id`，第 124 行 `api_projects.update({e.id: pid ...})`
写入的键是 **`ApiExample.id`**，而第 158 行读的是 `api_projects.get(e.api_id)`。
写用模板 id、读用接口 id，键类型相同所以不报错，只会静默串值。

我的独立复现（内存 SQLite，刻意让两个 id 空间交错，不依赖它的脚本）：

```
api_projects 合并后: {2: 1, 1: 2}
  ex_id=2 api_id=1  响应 project_id=2  正确=1  <<< 串了
  ex_id=1 api_id=2  响应 project_id=1  正确=2  <<< 串了
串项目行数 = 2/2
```

缺陷真实存在。`git blame` 确认 124 行来自 `f7a188d`（9 月的 P1 修复），
我的 diff 只新增了对它的**读取** —— 也就是说：缺陷是既有的，但我的
`project_names` 改动**扩大了它的影响面**（原本只有模板行的 `project_id` 字段串值，
现在连项目名也跟着串）。

修法：examples 分支单独存 `[(e, pid), ...]` 配对，不再并入 `api_projects`；
`needed` 与响应都读配对里的 pid。

**第三轮审计跟进（同轮）**：修完之后 `api_projects` 就没有任何读取点了
（AST 复核：`Store(赋值): [103]` / `Load(读取): []`）。留着它只会让上面那句
"别并进来"读起来像它还在用，误导下一个读代码的人。已删除变量本体与相关注释，
测试 docstring 补上"现在靠什么防"。删后 `tests/test_search.py` 仍 3 passed / EXIT=0。

新测试 `test_global_search_examples_do_not_share_api_keyspace`，变异验证：
把 `api_projects.update(...)` 加回去 → 该测试精确变红，另 2 条不受影响。

**我修测试时自己踩的一个坑**：第一版关键词只命中模板名，没命中接口 path/name，
于是 `api_ids` 为空、examples 分支整段跳过，测试**空跑却全绿**（`examples` 返回 `[]`）。
改成关键词同时命中接口后才真正跑到目标分支。

### 问题 2（低危）：日志行空项目名时渲染前导孤点 → 已修，commit `c207c73`

我的复现：正常 `"IoT · /o · 200"`、空串 `" · /o · 200"`、null `"/o · 200"`。

可达性我独立查了：`Project.name` nullable=False、`ProjectCreate`/`ProjectUpdate`
都有 `min_length=1`、`recycle.py:300` 用 `snapshot.get("name") or code`、
`audit.py` 两处同样有兜底。**代码路径上写不进去空串**，所以这是纵深防御缺口，
不是当前可触发的 bug。修法成本一行且让三行判据统一，故一并修（日志行抽出
`apiLogSub()`，与 `apiSub` 同构；模板行改 `projName(...) || '模板 #'+id`）。

变异验证：两行分别改回判 `project_id` → `chip-contrast` 各 107/108。

### 我没能验证的部分（诚实记录）

- 生产库历史数据里是否存在空项目名（本地 `mockapi.db` 是空文件，`sqlite_master` 无表）。
- 真实库中 api/example id 空间是否已交错（无真实数据取样，只有蒙特卡洛估算：
  按 dev 种子规模 14 项目 / 115 api / 221 example 跑 5000 次错误率 0.0%，
  因为 top10 的 id 集合不相交；小库场景错误率 32.5%）。

## 8. EP 默认皮肤排查（用户问「还有没有类似问题」）

同一轮里系统扫了全站 EP 组件，发现三处同一个病（用了 EP 出厂语义色、
从未被主题覆盖、浅底上对比度全部低于 AA），已全部修完：

| 位置 | 处数 | 原状 | 现状 | commit |
|---|---|---|---|---|
| `el-alert` | 29 | 四色 2.04–2.61:1、标题 16px、无边框 | 四色 4.65–6.09:1、13px、8px 圆角 + 1px 淡边 | `42ce92d` |
| `ElMessage` | 239 | 四色 2.04–2.61:1、14px、**无投影** | 同一套 token、13px、8px、有投影 | `e30acbb` |
| danger 按钮/tag | 20+9 | 白字配 `#f56c6c` 底 2.90:1 | `#dc2626` 底 4.83:1，五态全 PASS | `f2201d4` |

用户通过 AskUserQuestion 批准修 danger（会影响全站删除按钮外观，会变深一档）。

**没动的**：`--el-color-error`（EP 里与 danger 是两个独立变量，值恰好相同）。
它被 62–67 个 EP 组件引用，改了会把 42 个 danger 按钮以外的语义色组件一起染色，
超出「提示样式」范围。error 语义在 alert/message 里已用定向覆盖解决。

### 三个踩坑（都已写进 theme.css 与测试注释）

1. **EP 对「有 default 插槽」的 alert 用 `.el-alert__title.with-description`**
   （特异度 (0,2,0)）。只写 `.el-alert__title`（(0,1,0)）会被静默压住 ——
   第一版颜色全生效、唯独字号停在 16px，查祖先链才发现整条链都是 body 继承的 16px。

2. **EP 的 message 文字色由 content 节点从 `--el-message-text-color` 取**。
   把 color 写在外层 `.el-message--success` 会被它盖掉 —— 第一版字号/圆角/投影/
   图标全生效，唯独文字色仍是 `#67c23a`。必须改那个中间变量。

3. **EP 的 `--el-color-danger-light-3/5/8/9` 是写死的常量，不随 base 变**。
   只改 base 的话 hover 仍落到浅红 `#f89898`（白字 3.01:1，比改前更差），
   is-plain 的边框/底色也停在旧色系。派生档必须一起改。

### 守卫踩坑（第四、五次假绿，同族）

- 派生档取值**全文件搜**，命中的是上一节注释里为说明 EP 出厂值而写的
  `--el-color-danger-light-9:#fef0f0` —— 假绿。
- 改用 `/:root\{([\s\S]*?)\n\}/` 切块，一条都切不出（theme.css 有多个 `:root`
  且内部嵌套）—— 6 条全红。
- 最终做法：从 `--el-color-danger:` **定义行**出发向后取 700 字符，
  该范围内只可能有同组派生档。

---

## 10. 第四轮审计：我上一轮的 P0 回归与一次虚报

第三轮审计处理后，我又派了一轮对抗审计。它报的问题按严重程度排，最重要的是：
**我在 §9 问题 4 里做的"收窄"本身是一次 UI 回归，而它的前提是错的。**

### P0：收窄把 3 处 alert 按钮从 12px 打到 12.5px → 已退回宽选择器

我的错误链条：

1. 扫了 9 条路由 + 详情页的**真实 DOM**，看到只有 1 个 alert 内嵌 small 按钮；
2. 据此判定"全站只有一处"，把规则收窄到 `.sl-no-default`；
3. 配了 7 条守卫，还写了变异验证表，6 条全红，看起来很扎实；
4. 实际漏了 3 处——全部是**条件渲染**，静态路由扫不到。

**根因：用动态覆盖（扫页面）反推静态全集。** 扫页面只能证明"这些路由上有这些"，
不能证明"没有别的"。反过来，穷举源码是廉价的（一个正则扫完），却是完备的。

实测确认回归（静态 probe 页，同一套 EP + theme.css，双态对照）：

```
窄选择器（当时的 HEAD）:  btnA=12px  btnB=12.5px  btnC=12.5px
宽选择器（改动前）:       btnA=12px  btnB=12px    btnC=12px
```
btnA = ApiDetailView 兜底按钮；btnB = TryRunner「查看调用日志」；
btnC = ProjectSettings「复制项目链接」。

已退回 `.el-alert .el-button--small`，守卫改成枚举式（见 §9 修正后的描述）。
重放"再次收窄"变异 → 3 红。**也就是说：如果当初的守卫是枚举式的，
这个 P0 在当场就会变红，根本不会发生。** 守卫的失败模式和代码的失败模式是同一个。

### P1：我在变异表里虚报了一条结果 → 已修守卫 + 修正文档

§9 表格里写「删掉注释里的 `el-form-item__error` 说明 → 42→41 失败」。
复现实测：**只删那行，42/42 全绿**。因为 theme.css 里有**两处**提到
`.el-form-item__error`（一处是"说明"、一处是"实测读数"），删一处另一处
继续喂饱断言 `yes(/el-form-item__error/.test(theme), ...)`。

这是第 5 例假绿（范围里有同形态替身）**在同一轮、同一文件、相隔 30 行的地方复发**，
只不过这次表现为虚报变异结果而不是测试假绿。

修法：锚点加长到唯一 —— 钉「`el-form-item__error`（本站 N 处表单校验红字）」这个
完整事实。改后三个变体全部变红：

| 变异 | 结果 |
|---|---|
| 只删"说明"那行（M8a） | 47→**46 失败** |
| 删掉全部两处（M8b） | 47→**46 失败** |
| 把"107"改成"若干"（M8c） | 47→**46 失败** |

M8c 是我原来没想到的形态：数字漂移。加长锚点顺带把它堵了。

### P2：反向断言会被自己的注释假红 → 已修

`yes(!/--el-color-error\s*:/.test(theme), ...)` 未剥 CSS 注释。theme.css 注释里
有 4 处提到 `--el-color-error`，恰好没有一处后面紧跟 `:`，所以**当前是绿的纯属运气**。
实测：只在注释里插一句 `/* 若想加 --el-color-error: #dc2626; 先读上一节 */`
→ 两条断言立刻假红，代码完全无辜。

修法：提取文件级 `codeOnly = theme.replace(/\/\*[\s\S]*?\*\//g, '')`，
组 3（4 条）、组 7（2 条）、组 8（1 条）全部改用它。对照实验：

| 变异 | 结果 |
|---|---|
| 注释里写带 `--el-color-error: #dc2626;` 的说明 | 47→**47 全绿**（假红消除） |
| 真的加 `--el-color-error: #dc2626;` 定义 | 47→**45 失败**（真问题仍被抓） |

**结论：假绿和假红是同一枚硬币。** 假绿让你以为有保护，假红让你以为改坏了，
两者都消耗判断力。"剥注释"应该成为 CSS 守卫的默认动作，不是补丁。

### P3：文档计数对不上 → 已改

写"剩余 8 处"，实际 1 处（`test_search.py:111` docstring）。已改。

### P4："107 处表单校验红字"口径偏宽约 4 倍 → 已改

```
$ grep -rho '<el-form-item' --include='*.vue' src/ | wc -l
107                     ← el-form-item 标签总数
$ grep -rhoE '<el-form-item[^>]*prop=' --include='*.vue' src/ | wc -l
25                      ← 真正会渲染校验红字的
```

无 `prop=` 的 form-item 收不到 rules（EP 的 validate 按 prop 查找），
永远不会渲染 `.el-form-item__error`。已改成"107 个 el-form-item，其中 25 个带 prop="，
守卫锚点同步钉住这个口径（数字漂移会红）。

### 本节的方法论收获（三条）

1. **扫页面 ≠ 穷举。** 动态覆盖只能证明"有"，不能证明"没有别的"。
   要证"全站只有 N 处"，必须穷举源码。
2. **守卫的范围选择器要和它的目标一样窄。** 一条守卫如果扫的范围比目标宽，
   它守的就是那个宽范围里最弱的替身，不是目标本身。
3. **虚报比假绿更危险。** 假绿至少还能被下一个审计抓到；写进文档的虚报
   会让后来的人（包括我自己）以为这个面已经被封住了。
