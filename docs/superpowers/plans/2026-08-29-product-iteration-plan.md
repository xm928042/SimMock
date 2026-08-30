# MockPlatfrom 产品迭代规划（多角色评审 + 质疑综合）

- 日期：2026-08-29
- 状态：待产品负责人复核（本规划为多 Agent 评审产物，关键断言已经三级验证，见附录 B）
- 修订记录：2026-08-30 v1.4——第四轮评审后显式裁决：**后置步骤（post-steps）明确 defer 至 R3**（门控+纯本地操作先行，外部写操作仍需三项基建），此前无裁决记录（评审 open_question）；AI 助手四轮质疑评审循环完成（R1→R4：32→19→14→若干问题递减，score 6.0→6.5→7.0），报告见 docs/superpowers/reports/
- 修订记录：2026-08-29 v1.3（实施状态）——本会话已落地并双库验证（SQLite 309 / MySQL 310 全绿）：R0 的手册语法急救+一致性守卫测试+CI 门禁+repeat 上限+影子迁移退役；R1 的日志 MEDIUMTEXT+截断+best-effort、审计解耦（0010）、导入导出 v2；R2 重点的数据银行 MVP（0011：数据源/操作/变量 + pre_steps + JSONPath 捕获 + 银行变量注入，端到端真查库验证）+ AI 模板助手（生成→本地试运行→失败回喂闭环）；前端数据银行抽屉/前置步骤卡/AI 抽屉已交付，DOM 级样式审计 15/15 通过，截图存 aitest-output/ui-shots/。安全项按产品指示延后（SSRF 重构/限流/权限读写分离仍按 R0 清单待做）
- 修订记录：2026-08-29 v1.2——产品负责人连续澄清：v1.1 域②原始意图（数据银行托管查询操作+前置执行+JSONPath 取值+银行变量引用）；v1.2 三点补充——①操作不限于查询，含更新/删除等写操作（按 B1 第二层门控至 R3）；②数据银行不止存数据，还可托管**接口请求操作**；③前置/后置交互形态对齐 Postman（独立 tab 页 + set 全局变量等操作块），**数据银行定位 = Postman 变量管理器的增强版**（可执行数据库查询、接口请求等操作产出变量）。详见裁决 B11/B12、第 7 节矩阵、R2/R3 条目；同日完成竞品情报联网校验（附录 E）
- 评审对象：MockPlatfrom（企业级 Mock 数据平台）后续迭代：bug 审查、功能迭代、新增功能、产品化建议
- 必须覆盖的特性域（产品负责人点名 8 域）：①数据库连接 ②数据库查询 ③数据库依赖 ④用户手册 ⑤接口前置(pre-request) ⑥自定义脚本 ⑦后置接口(post-response) ⑧数据银行（对标阿里云效）

## 0. 评审方法（为什么这份规划可信）

**执行编排**：11 个 Agent（10 角色并行评审 + 1 首席规划师质疑综合），全部强制遵守 SuperPower 6.0 实证守则，并各自加载 SuperPower 6.3.0 方法论技能（brainstorming / writing-plans / systematic-debugging / verification-before-completion / test-driven-development）。

| 角色 | 职责 | 使用技能 |
|---|---|---|
| 用户代表（一线测试工程师） | 全流程走查找摩擦点 | brainstorming |
| 需求设计师 | 8 域→用户故事+验收标准+MVP 切片 | brainstorming |
| 产品经理 | 路线图裁决、产品化路径 | writing-plans |
| 产品工程师 | 实现方案、工作量、技术债 | writing-plans + verification |
| 代码审查员 | 真 bug 审查（带代码证据） | systematic-debugging + verification |
| 测试专家 | 质量盲区、可测性、E2E 策略 | verification + TDD |
| 架构师 | 数据源架构、沙箱选型、钩子管线 | writing-plans |
| 安全专家 | 免认证策略/SSRF/沙箱/凭据审计 | systematic-debugging |
| 竞品分析师 | 云效数据银行/Apifox/YAPI 对标 | brainstorming |
| 数据与运营专家 | 数据银行设计、北极星指标 | brainstorming |
| 首席规划师（质疑者） | 交叉核对、抽查证据、冲突裁决、成稿 | writing-plans + verification |

**证据标准**（三级验证）：
1. 角色级：每条现状/bug 断言必须给出 `文件:行号` + 关键代码摘录，查不到就标"未验证"
2. 综合级：孤证且属 P0/P1 的断言，由首席规划师亲自 Read/Grep/实测复现（含真实跑 render、跑 268 个测试、git 考古）
3. 主会话级：规划成稿前，对 4 个最关键断言再抽查（结果：全部属实，见附录 B）

**总开销**：11 Agent，909,631 token，559 次工具调用，约 38.5 分钟。

---

## 1. 执行摘要

**现状判断**：MockPlatfrom 经 M1→M19 已完成「声明式 Mock 核心」闭环——三层结构（目录/接口/Stub）、特异性匹配排序、Jinja2 沙箱模板引擎、调用日志、审计快照、导入导出、在线手册抽屉。实测基线：268 个后端测试全绿（54.5s，本机复跑）、vue-tsc 通过。8 个目标特性域中除④用户手册外均为绿地（grep 实证无数据源/钩子/脚本/数据集代码）。

**三类系统性缺口**（多角色交叉查证）：
1. **免认证 mock 端点资源近乎裸奔**——渲染同步阻塞事件循环、无总超时、`$repeat` 无上限、请求体无上限、零调用限流、日志无 TTL，且 SSRF 黑名单存在可实测复现的 mapped-IPv6/0.0.0.0 绕过与 DNS rebinding 窗口；
2. **双库差异已埋雷**——request_logs 用裸 Text 列（MySQL 64KB 上限，大响应把成功的 mock 变成 500）、SQLite 测试结构性测不出、Alembic 与启动影子迁移双轨并存；
3. **文档-实现-校验器三源漂移已成模式**——手册 `$repeat/$switch` 语法与引擎完全不符（实测按手册写必渲染失败）、五处手册漂移逐一亲证、函数元数据与错误码归因漂移各已发生一次。

**规划主线**：R0 堵住会炸的洞（SSRF/资源护栏/日志可靠性/权限读写分离/审计留存/手册急救/CI 门禁）→ R1 建立质量与采纳地基（一致性回归机制、管线阶段化重构、变量体系、OpenAPI 导入、日志体验）→ R2 开辟两条依赖链主战场（凭据基座→①数据库连接→统一 step-runner→②数据库查询前置操作——数据库/接口请求操作资产入数据银行、JSONPath 取值存银行变量、模板/其他位置引用；管线切点→⑤前置步骤→③有状态 Mock→⑦异步回调）→ R3 资产化与生态（⑧数据银行、⑥脚本沙箱主体、开放 API/配额/市场）。8 域全部覆盖，每个域先 spec 后 plan，安全边界设计先行。

---

## 2. 现状基线（全部实测）

- 后端测试：268 passed in 54.5s（本机复跑；此前多处文档写 215+，已按实测口径修正）
- 前端类型检查：vue-tsc 通过
- 迁移轨迹：alembic 0001(M1) → 0009(M19 example sort_order)；另有 main.py 启动影子迁移与之双轨并存（见缺陷 #14）
- 8 域现状：仅④用户手册有既有基础（docs/user-manual.md 14 章 + 前端手册抽屉 + 手册测试先例 523b4ac），其余 7 域 grep 实证零实现，属绿地
- 免认证公开策略为既有产品决策（近期提交引入），本规划不推翻它，只做资源护栏与可选收紧（见裁决 #3）

---

## 3. 已验证缺陷清单（19 条，全部带代码证据与验证说明）

> 严重级：P0 阻塞级 / P1 高 / P2 中 / P3 低。来源角色为独立报告该问题的 Agent；"验证"列为首席规划师的复核方式。

### P0（3 条）

| # | 缺陷 | 关键证据 | 来源角色 | 验证 |
|---|---|---|---|---|
| 1 | **SSRF 黑名单可被 IPv4-mapped IPv6 / 0.0.0.0 等绕过，且校验与建连两次 DNS 解析构成 rebinding 窗口** | http_fns.py:24-32 黑名单缺 0.0.0.0/8、::ffff:0:0/96、fe80::/10、100.64.0.0/10；:42 gethostbyname 校验 vs :92 httpx 建连二次解析（TOCTOU） | security, architect, qa-testing | 亲读代码 + ipaddress 库推理验证 4 个绕过地址；security 宣称实测复现，代码结构完全支持 |
| 2 | **手册 $repeat/$switch 语法与引擎完全不符，校验器还用第三种语法，按手册写模板必然渲染失败** | 手册 :372/382 教对象形式、:390-419 教 $cases 写法；json_ast.py:161-166 要求 $switch 必须是数组；template_tools.py:396-404 校验器又要求 case/then | bug-hunter, user-voice | **实测复现**：手册 7.5 对象形式报 "变量未定义：index"，7.6 $cases 报 "$switch 必须是数组"，引擎数组形式正常 |
| 3 | **零 CI 门禁：268 个测试与 vue-tsc 无任何自动化强制执行点** | .github 目录不存在；frontend/package.json scripts 仅 dev/build/preview | qa-testing | 亲自 ls 证实 |

### P1（9 条）

| # | 缺陷 | 关键证据 | 来源角色 | 验证 |
|---|---|---|---|---|
| 4 | **public 项目对任何登录用户全量可写**（可增删改 API/Example/目录、导入数据、还原审计快照） | deps.py:115-116 `if project.is_public: return project`，注释自认"V1 简化…应改用 require_member_strict"；:153-156 assert_member 同样放行 | bug-hunter, security | 亲读两处放行逻辑；models/project.py 注释声明"可读不可改"与之矛盾；git 323c419 修复被 20c5cde revert 证实边界反复 |
| 5 | **mock 渲染同步阻塞事件循环且无总超时、$repeat 无上限、请求体无上限、mock 端点零限流**——单请求可长时间卡死整个服务 | mock.py:239-247 async 内同步调用 render；http_fns.py:92 同步 httpx.Client；engine.py:12-14 自认无总超时；json_ast.py:88-95 $repeat 无上限；mock.py:89 body 无限制；ratelimit 仅被 auth.py 引用 | product-engineer, architect, bug-hunter, competitive-analyst, security | 亲证全部四个代码位置；免认证 mock_entry（:69-79 无鉴权）放大为全平台 DoS 面。4 角色独立报告 |
| 6 | **删除项目把该项目全部审计日志一并删除，包括刚写入的"删除项目"审计记录本身** | cascade.py:51-53 删 AuditLog；projects.py:190-201 先 write_audit 再 cascade；alembic 0007 ondelete=CASCADE | bug-hunter, security | 亲读执行顺序（审计先写、级联后删、同一事务）；bug-hunter 用内存 SQLite 复现 audit rows=0；users.py:200 删用户同款问题 |
| 7 | **调用日志表裸 Text 列 + 写库与主链路强耦合：MySQL 生产下大响应 mock 必 500，日志失败也打断请求** | request_log.py:60/64 裸 Text（对比 example.py:58 有 MEDIUMTEXT variant）；log_writer.py:64-66 无异常保护，docstring 自认瓶颈；影子迁移 main.py:198-213 漏掉 request_logs | product-manager, product-engineer, architect, data-planner | 亲证列定义差异与无 try/except；SQLite TEXT 无上限解释了为何 268 测试全绿测不出 |
| 8 | **项目导入导出遗漏 M18 response_format 与 M19 sort_order（roundtrip 静默丢数据），导入接口绕过全部 Pydantic 校验** | port.py:47-76 字段清单 grep 两字段零命中；EXPORT_SCHEMA_VERSION=1；导入 :382-393 直通 ORM，status_code=int() 可 500 | requirements-designer, bug-hunter, data-planner, security | 亲证两处代码；3 角色独立报告；schema_version 恒为 1 证实无版本演进 |
| 9 | **手册与实现系统性漂移（5 处）**：试一试语义写反（"不发真实 HTTP" vs TryRunner.vue:195 真实 fetch）、troubleshooting 无 not_found_api(404) 行、Stub 排序语义过期（实现为 sort_order+精确度评分）、global_headers 承诺 UI 不存在、延迟策略（M17）零文档、curl 硬编码 5173 | user-manual.md:549/587-591/60-601/277 + ExampleEditor 完整延迟选择器 + mockUrl.ts | user-voice | 对 6 处全部逐条亲证（读手册原文、grep 前端、对照后端），无一夸大；"无条件非 default Stub 永不命中"是 mock_router.py 修复注释记载的真实事故场景 |
| 10 | **未命中日志（project_id=NULL）任何登录用户可读完整请求报文，且无主日志渗透进各项目视图与清理范围** | logs.py:57 `or_(project_id == x, project_id.is_(None))`；:149-154 详情仅要求已登录；mock.py 未命中也写日志 | bug-hunter, security | 亲证两处代码路径；跨项目报文可读+清理互踩，与免认证策略叠加放大 |
| 11 | **mock 调用日志全量明文记录请求头（含调用方 Authorization/Cookie），client_ip 无条件信任 X-Forwarded-For 可伪造** | mock.py:50-53 xff 首段信任；:300-303 全量头入库 | security, bug-hunter | 亲证；项目成员可见调用方真实 token 属横向凭据暴露 |
| 12 | **regex 匹配与 matches 算子使用带回溯的 re 模块且无复杂度校验，免认证调用者可触发 ReDoS** | mock_router.py:108-111 每请求每候选 re.compile+fullmatch；:239 re.search；schemas/api.py:115-120 仅验可编译 | security | 亲证；标准库 re 回溯型引擎 + 恶意输入 + 免认证入口构成阻塞面 |

### P2（5 条）

| # | 缺陷 | 关键证据 | 来源角色 | 验证 |
|---|---|---|---|---|
| 13 | **用户管理全操作无审计**（创建用户、删除用户、管理员重置密码均不落 audit_log） | users.py 全文件 grep write_audit 零命中（对照 projects.py 3 处、apis.py 4 处） | product-manager | 亲自 grep 证实 |
| 14 | **启动影子迁移与 Alembic 双轨并存，异常全部静默吞掉** | main.py:198-213 七条 MySQL 方言 ALTER 后 except Exception: pass | architect, bug-hunter, product-engineer, data-planner | 亲读；SQLite 下必然失败被吞，schema 演进无单一真相 |
| 15 | **项目 code 可与系统保留路径段冲突：创建成功但 /mock/{code}/* 永远 404** | projects.py 无保留段校验；mock.py:82-83 保留段直接 404；reserved_paths.py 含 api/docs/login 等 | bug-hunter | 亲证冲突链路完整成立 |
| 16 | **http_get 函数元数据声明 params 参数但实现不存在，照文档调用即报 expression_error** | manual.py:70 声明 vs http_fns.py:105-110 实现签名 | requirements-designer | 亲读两处；同类漂移（uuid_v4）已发生过一次（bfd134e） |
| 17 | **crypto.py 只有进程内易失 RSA 传输加密，无静态落库加密能力——数据源凭据存储（域①）的前置基座缺失** | crypto.py:7-8 "密钥对进程内生成，重启即换"，单次仅约 190 字节；config.py 无主密钥字段 | architect, security, requirements-designer | 亲读 docstring；3 角色独立得出同一结论 |

### P3（2 条）

| # | 缺陷 | 关键证据 | 来源角色 | 验证 |
|---|---|---|---|---|
| 18 | models/api.py 死常量 ALLOWED_MATCH_TYPES 缺 contains，与 schemas/引擎/手册三方不一致 | models/api.py:30 vs schemas/api.py:13；models 侧常量零引用 | requirements-designer, product-manager, product-engineer, architect | 4 角色独立报告；零风险清理项 |
| 19 | main.py docstring 声称保留不带 /mock 前缀的兼容路由，该功能已被整体回滚 | main.py:10 注释 vs git 考古（c82a449 引入后 55 分钟内被 c806dbf 整体删除） | product-engineer, architect | product-engineer 诚实存疑，architect git 定案"已回滚" |

---

## 4. 取舍记录 A：被驳回的断言（不修什么、不信什么）

> 以下断言在评审中被提出，但经首席规划师查证后**驳回**。列出理由是为了让团队知道"为什么不修"，避免后续重复排查。

| # | 被驳回的断言 | 驳回理由 |
|---|---|---|
| A1 | select_example 预排序键 `(e.sort_order or 0, e.created_at or 0)` 在 created_at 为 NULL 时会与 datetime 混合比较抛 TypeError（bug-hunter 提出） | 代码已用 `or 0` 防御：`None or 0 = 0`，不会产生 None 与 datetime 的混合比较；bug-hunter 自己也承认"现有模型 default 约束下未复现" |
| A2 | context-digest 第 4.10 条"支持不带 /mock 前缀的请求并记录日志"是已有能力 | architect git 考古证实：该功能由 c82a449 引入后 55 分钟内被 c806dbf（回滚 trae 垃圾代码）整体删除，当前 mock.py 仅注册 /mock/ 前缀路由。**digest 描述失效需修正**；产品若仍需此能力须先解决与保留路径/SPA fallback 的冲突矩阵 |
| A3 | 竞品功能对照（Apifox 智能Mock/AI 一键生成、云效数据银行 2026 最新形态、YAPI/EasyMock 停更状态等）可作事实依据 | competitive-analyst 自认 WebSearch/WebFetch 全程不可用，全部对照基于训练知识（截至 2026-01）未联网验证。仅可作方向参考，**不作为排期事实依据**；落地前需人工复核竞品官网。→ 已于 2026-08-29 主会话 curl 联网复核（见附录 E）：YAPI/EasyMock 停更属实、Apifox 能力对照成立、云效数据银行对标口径修正 |
| A4 | 函数元数据与注册表已经不一致（qa-testing 从 manual 46 vs 注册 39 推断漂移） | 对账验证：差异全部是 faker.* 前缀函数（7 个）——faker 族通过命名空间对象注册而非平铺 export，验证脚本未展开命名空间所致。除 faker 外两侧集合完全相等，**当前无实际漂移**（uuid_v4 已由 bfd134e 修复）；但"无守卫测试"的缺口本身成立并已采纳（R1 一致性机制） |
| A5 | LogListView.vue 注释称筛选"含 since/until"意味着前端已支持时间筛选 | 确认 filter reactive 对象无 since/until 字段、无 el-date-picker 控件，:327 仅为注释与实现不符（又一处注释漂移）。后端 logs.py:48-67 支持、前端未暴露——user-voice 的原始断言（前端缺口）成立，**注释不能作为已实现证据** |

## 5. 取舍记录 B：冲突与裁决（方案之争怎么定的）

> 多角色对同一问题给出不同方案时，由首席规划师裁决并记录理由。共 10 项，此处按重要性排列。

| # | 议题 | 各方观点 | 裁决 | 理由 |
|---|---|---|---|---|
| B1 | **域③「数据库依赖」的实现路径**（4 种方案竞争） | user-voice：$store+db.load 进程内键值；requirements-designer：example 级前置数据操作（数据源+SQL 写入）；product-manager：${state.get/set}+WireMock scenarios、DB-backed 后置；competitive-analyst：先状态机后真库；product-engineer：pre_steps JSON 列与⑤共用；architect：setup_calls（HTTP+受限 db.exec） | **分两层交付**：第一层（R2）做不依赖真库的有状态 Mock——进程内 $store/state 函数 + 示例级场景状态机（对标 WireMock scenario）；第二层（R3）才做接数据源的写型数据准备，写连接默认禁用、owner 显式开启、独立审计 | 用户场景「POST /orders → GET /orders/{id}」用状态存储即可满足且零凭据/SSRF/写库风险；真库写入是全平台最高风险面，需凭据加密、权限模型、审计三项基建全部就位后再上，避免在未加固地基上加盖 |
| B2 | 域⑤与域③是否共用执行框架 | requirements-designer：共享执行器但分立配置模型；product-engineer：共用 pre_steps 执行框架（域③即域⑤的实现载体）；architect：⑤声明式先行、管线 pre_hooks 阶段执行 | **单一 pre-steps 执行框架 + 统一 step-runner**（⑤⑦③共用执行器），配置模型上区分步骤类型（http_step / db_query / 变量捕获）；执行位置固定在匹配之后、渲染之前（不触碰 select_example 排序） | 三角色趋同；执行器统一是⑦异步基建复用的前提；配置类型分立保住语义清晰 |
| B3 | mock 免认证策略与访问控制 | product-manager：R0 三件套（访问开关+限流+TTL）；security：token 开关列为开放问题、限流按 IP+project；architect：按 project_code+IP 限流 | **限流（project+IP 滑动窗口）、日志 TTL、日志解耦三项 R0 必做**；项目级访问开关（public/token/仅成员三档）做 R1，默认保持 public 免认证不变、token 为可选项 | 不推翻免认证公开策略这一既有产品决策，同时给企业部署提供收紧选项；限流/TTL 是资源保护，不改变语义，可先行 |
| B4 | 日志异步化时机 | product-manager：R0 best-effort+截断、队列化 R1；product-engineer/architect：直接落地 docstring 里的 asyncio.Queue+批量 flush 方案；requirements-designer：队列是⑤⑦前置基建宜同期 | **R0 做截断+MEDIUMTEXT+best-effort**（小改动消除 500 风险）；**R1 做 asyncio.Queue 批量 flush**，作为⑦异步回调与⑤步骤执行的公共基建 | 风险分层：500 是正确性问题必须立即修；队列是性能与扩展性投资，与依赖它的特性同期交付 |
| B5 | $cases 对象语法是否保留 | bug-hunter：以 json_ast.py 为唯一真相，若产品想要 $cases 对象语法则在 json_ast 增加并向下兼容；手册与校验器均已漂移 | **以引擎 json_ast.py 数组语法为唯一真相**：立即改手册 7.5/7.6 + 改校验器分支规则（$if/$then/$else）；$cases 对象语法糖作为 R1 可选增强（若做必须引擎+校验器+手册三处同步 + golden 测试锁定两种语法） | 消除三源不一致是第一目标；对象语法确实更友好但增强必须三处同步交付，否则重演漂移 |
| B6 | OpenAPI 导入排期 | product-manager：R1 最大 table stakes 欠账；competitive-analyst：P0 入口级缺口；requirements-designer/bug-hunter：先修导入导出字段债 | **R1 先修 port.py 字段债与导入校验**（一周内量级），随后同波交付 OpenAPI 3 导入（Postman 次之），两者共用同一校验底座 | 导出格式是数据银行与录制固化（R2/R3）的交换契约，必须先打牢；导入是采纳分水岭，两者天然同底座 |
| B7 | 手册-实现一致性测试的断言粒度 | user-voice：提出粒度问题；bug-hunter：手册每个 JSON 示例逐条 render 断言；qa-testing：manual 元数据结构守卫；requirements-designer：inspect.signature 对拍元数据 | **三层断言体系**：(1) 指令 JSON 示例逐条 render 断言（P0）；(2) 函数签名/注册名元数据对账 + 手册函数章节自动生成（P1）；(3) 错误码—troubleshooting 对应 + 排序行为快照断言（P1-P2） | 本次五处漂移恰好分布在这三层；只做文案存在性断言已被证明拦不住语义漂移 |
| B8 | 数据源私网策略与 http_fns SSRF 黑名单的正面冲突 | architect：部署级私网白名单开关 MOCKAPI_DS_ALLOW_PRIVATE_NETS、统一两处校验；security：连接目标强制走 SSRF 同款私网策略白名单；data-planner：管理员配置+显式 host 白名单 | **按对象类型分治**：http 函数族出口保持私网黑名单（修完绕过漏洞）；数据源连接与测试走独立可配置策略（MOCKAPI_DS_ALLOW_PRIVATE_NETS 默认 false，内网部署由管理员显式开启+host 白名单），两处校验共享同一代码模块但策略分立 | 既保住既有 SSRF 安全承诺，又满足企业内网查库核心诉求；单一开关避免实现者被迫二选一（放黑名单破坏安全/绕过黑名单埋雷） |
| B9 | 自定义脚本（域⑥）沙箱选型与节奏 | product-engineer：表达式宏先行+QuickJS defer 单独立项；architect：QuickJS 主线、Python 受限执行明确 defer；security：进程级隔离是唯一可信边界；competitive-analyst：函数插件包优先于 JS 沙箱 | **分三档**：过渡档（R2）命名表达式宏/组合函数（跑在现有 Jinja2 沙箱内）；主档（R3）QuickJS 进程级隔离执行器，动工前必须独立安全评审（逃逸 payload 回归库+资源限额测试先行为验收门）；**进程内 Python 沙箱（RestrictedPython 类）明确拒绝** | ⑤⑦③声明式能力未验证覆盖度前不碰沙箱难题；进程内 Python 沙箱历史上多次被逃逸，不可作为安全边界；JS 是对标产品用户心智 |
| B10 | 测试基线口径 | context-digest 声称 215+ passed；qa-testing/product-engineer 实测 268 passed | **以实测 268 passed 为唯一口径**，同步更新相关文档；一并修正 digest 第 6 节"不带 /mock 前缀请求支持"的失效描述 | 口径漂移会误导后续所有评审与汇报；共享输入必须与实况一致 |
| B11 | **域②「数据库查询」的实现载体**（产品负责人 2026-08-29 澄清原始意图后新增裁决） | 综合规划原主张：模板内 ${db.query/query_one} 函数族；产品负责人澄清：本意是**前置操作**——在数据银行中登记数据库查询操作，查询结果 JSON 以 JSONPath 灵活取值存入银行变量，在模板或其余地方引用 | **以前置操作 + 银行变量为主线**（域② = 数据银行"查询操作"资产 + ⑤统一 step-runner 的 db_query 步骤 + JSONPath 捕获进 ${vars.bank.*}）；内联 ${db.query} 模板函数族降级为可选增强，默认不做、有真实诉求再立项 | 符合产品负责人原始意图；与已裁决的统一 step-runner 架构天然一致（B2 的步骤类型已含 db_query）；对齐行业语义（Apifox 的数据库操作同样是前置处理器形态，见附录 E）；查询进资产化托管后天然获得审计/复用/权限收口，而模板内联 SQL 会绕过这层治理 |
| B12 | **数据银行定位与前置/后置交互形态**（产品负责人 2026-08-29 三点补充澄清） | 综合规划原定位：数据银行 = Dataset 数据资产库（R3）；前置/后置 = 管线内步骤配置，未定义 UI 形态。产品负责人澄清：数据银行类似 **Postman 变量管理器的增强版**——既存变量又托管可复用"操作"（数据库查询/更新/删除、接口请求），操作产出经 JSONPath 存入银行变量；前置/后置类似 Postman 的 tab 页形态（独立前置 tab、后置 tab），操作含 set 全局变量等 | **数据银行重新定位为"变量与操作管理中心"**（四类资产：变量、数据库操作、接口请求操作、Dataset 数据集）；前置/后置 = 执行层（可内联操作或引用银行操作资产），交互形态对齐 Postman 独立 tab + 操作块（set 变量/发请求/执行 DB 操作/JSONPath 提取），**保持声明式操作块**（与 B9 一致，JS 脚本沙箱仍按 R3 主档节奏不提前）；写操作（UPDATE/DELETE/INSERT）按 B1 第二层门控：MVP（R2）只读查询，写操作 R3 交付——写连接默认禁用、owner 显式开启、独立审计、行数上限 | 变量管理器是测试工程师既有心智（附录 E 已证 Postman/Apifox 均有变量体系，本产品差异=操作可产出变量）；操作资产化统一解决复用/审计/权限三个问题；写操作风险门控沿用 B1 第二层裁决不变；声明式先行避免提前踩脚本沙箱难题 |

---

## 6. 迭代计划

### R0 · 安全与稳定急救：堵住会炸的洞，恢复文档可信（第 1-2 周，10 项）

| 条目 | 域 | 优先级 | 依赖 | 验收标准 | 来源角色 |
|---|---|---|---|---|---|
| SSRF 防护重构：补黑名单段 + 消除 DNS rebinding + 显式禁重定向 + 白名单开关预研 | ②(前置门禁) | P0 | 无 | url=http://[::ffff:169.254.169.254]/ 与 http://0.0.0.0/ 返回 None；解析为私网的域名被拦；白名单 host 正常可用；新增单测全绿且既有 http_get/post 用例不回归 | security, architect, qa-testing |
| mock 渲染资源护栏：to_thread 异步化 + 渲染总超时 + repeat 上限 + 请求体上限 | 渲染资源护栏 | P0 | 无 | repeat(100000) 2 秒内被拒；10MB 请求体返回 413；并发慢外呼期间 health P99 不退化（前后实测对比数据入 PR）；268 测试全绿 | product-engineer, architect, bug-hunter, security |
| mock 网关三件套：调用限流（project+IP 滑动窗口）+ 日志 TTL + 日志写入解耦 | mock 网关治理 | P0 | 无 | mock 端点超限返回 429 且日志可见；日志按保留天数自动清理且双库回归通过；渲染 >64KB 响应时 mock 仍返回 200；DB 注入故障时响应正常 | product-manager, architect, bug-hunter, data-planner |
| 权限读写分离（require_member_strict 收口全部写路径）+ 项目/用户删除审计留存 | 权限与审计 | P0 | 先与产品确认目标权限矩阵，避免第三次 fix/revert | 非成员对 public 项目任何写接口 403 且前端隐藏编辑入口；删除项目/用户后审计聚合接口仍返回删除记录；双库迁移（project_id 置 NULL + ondelete 调整）通过；权限矩阵测试固化 | bug-hunter, security, product-manager |
| 手册指令语法急救：$repeat/$switch 三源统一（以 json_ast 引擎为唯一真相） | ④用户手册 | P0 | 无 | 手册 7.5/7.6 每个示例跑 render_json 输出与文档一致；校验器不再误报合法引擎语法；新增"手册指令示例逐条 render 快照测试" | bug-hunter, user-voice |
| 手册五处漂移修复：试一试双轨说明 / troubleshooting 404-406 拆分 / 排序语义重写+无条件 Stub 警示框 / global_headers 入口或改口径 / 延迟模拟新章节 / curl 地址参数化 | ④用户手册 | P1 | 语法急救确立的对照方法 | 六处文档与实现一致；troubleshooting 补 404/406/500 三态对应；新增"延迟模拟"章节；一致性回归脚本可重复执行 | user-voice |
| 导入导出还债：补 M18/M19 字段 + schema v2 + 导入复用 Pydantic 校验 + 冲突策略扩展 | ⑧(前置通道) | P1 | 无 | 非法导入返回 400 且定位行号/字段；roundtrip 后 response_format/sort_order 保真；v1 文件导入兼容；test_port.py 往返断言通过 | requirements-designer, bug-hunter, data-planner, security |
| GitHub Actions 最小 CI 流水线（backend pytest+ruff / frontend vue-tsc） | 质量基建 | P0 | 无 | 空 PR 上 CI 全绿且总时长 <5 分钟；人为引入错误能红 | qa-testing |
| 日志安全收紧：敏感头写入侧脱敏 + client_ip 策略统一 + 无主日志权限收口 | 日志安全 | P1 | 与手册"复制 curl"回放说明联动 | 日志页不再出现明文 Authorization/Cookie；伪造 XFF 的 client_ip 与直连一致；非成员无法读取无主日志详情 | security, bug-hunter |
| ReDoS 加固：regex 匹配与 matches 算子换 re2 或加复杂度闸门 + 编译缓存 | ReDoS 加固 | P1 | 无 | path=^(a+)+$ 配 a*30 输入 1 秒内返回；现有匹配/排序测试零回归；存量 regex path 扫描报告产出 | security |

### R1 · 质量门禁与采纳分水岭：一致性机制、管线重构、变量地基、OpenAPI 导入（第 3-8 周，14 项）

| 条目 | 域 | 优先级 | 依赖 | 验收标准 | 来源角色 |
|---|---|---|---|---|---|
| 手册-实现一致性回归机制：函数元数据对账测试 + 手册函数参考自动生成 + 指令示例快照测试 | ④用户手册 | P1 | R0 CI | 修改任一函数元数据/手册示例后 CI 捕获不一致；前端函数库面板与手册第 8 章来自同一数据源；金路径示例快照测试通过 | 7 角色一致 |
| MockPipeline 阶段化纯重构（match→pre_hooks→render→delay→post_hooks→log），为钩子/查询预留切点 | ⑤(地基) | P1 | 无 | 重构后 268 测试不改动一行通过；管线各阶段可独立单测；⑤⑦可各加 hook 点而不改 mock_entry 本体 | architect, requirements-designer, product-engineer |
| 项目级/环境级变量体系（${vars.*} 命名空间），域⑤③的公共地基 | ⑤(地基) | P1 | 管线阶段化 | 项目级/环境级变量在 Workbench 可维护；${vars.xxx} 渲染正确；与 $set 的遮蔽优先级写入手册并有测试锁定 | product-manager, architect, requirements-designer |
| log_writer 异步批量 flush（asyncio.Queue + 后台 worker），⑦⑤的异步基建 | ⑦(地基) | P1 | R0 日志截断+best-effort | 1MB 响应 mock 返回 200 且日志可查（截断标注）；压测下 mock P99 不受日志写入拖累；批量 flush 单测（条数/时间双触发）通过 | product-engineer, architect, requirements-designer, product-manager |
| 日志排查体验包：时间范围筛选（后端已有前端未暴露）+ 试一试命中结论条 + 自动刷新开关 + 接口/模板下拉筛选 | 日志体验 | P1 | 无 | 选时间范围后列表与清理均按时间生效；试一试顶部显示命中结论与日志详情一致；每 5s 自动刷新可开关；双库回归通过 | user-voice |
| OpenAPI 3 / Swagger 导入（采纳分水岭） | ⑧(进料口) | P1 | R0 导入导出还债 | 路径参数自动转 template 匹配、示例落为 example、目录按 tags 映射、冲突走既有 rename 策略；导入结果可在 Workbench 完整编辑 | product-manager, competitive-analyst |
| 权限模型收敛第一步：启用预留的 member.role 三档 + 用户管理审计补全 + 权限矩阵文档化 | 权限治理 | P1 | R0 读写分离 | viewer 对写接口 403；用户管理操作出现在审计页可按用户过滤；权限矩阵文档发布 | product-manager, bug-hunter, requirements-designer |
| 迁移单轨治理：退役启动影子迁移 + MySQL 8 进 CI（service 容器）+ 双库回归门禁 | 迁移治理 | P2 | CI 流水线 | fresh 库仅靠 alembic upgrade head 启动成功；CI MySQL job 可红可绿；test_migrations 参数化双引擎通过 | architect, bug-hunter, product-engineer, data-planner, qa-testing |
| 手册抽屉全文搜索 + HelpIcon 锚点深链普及 | ④用户手册 | P2 | 无 | 输入关键词 300ms 内过滤出含该词小节并可跳转；从函数库/报错文案点入直达小节 | user-voice, requirements-designer, product-engineer, competitive-analyst |
| mock HTML 执行面安全姿态：分域建议 / CSP sandbox 兜底 / 风险声明三选一 | 部署安全姿态 | P2 | 无 | 给出三种配置位的部署文档；选择后对应测试通过；手册补"不在 mock 放敏感数据"条款 | security |
| 试一试抽屉升级为前置/后置步骤调试器（TryRequest 协议扩展 step 场景） | ⑤ | P2 | 管线阶段化 | 试一试可选步骤场景，结果出现在上下文面板并影响渲染；所有步骤类型可独立试运行 | product-engineer |
| 审计覆盖补全：tree 批量操作与 port 导入纳入审计 + 审计链哈希（可选 SIEM 外发） | ⑧(搬运通道) | P2 | R0 导入校验收口 | 删除/删除+重命名/跳过三策略可用；批量删除/排序与导入操作在审计页可见；防篡改字段校验通过 | bug-hunter, data-planner, security |
| 凭据静态加密基座：MOCKAPI_ENC_MASTER_KEY + AES-GCM + key 轮换 | ①(前置) | P2 | 无（须先于 R2 数据源合入） | master key 缺失启动失败且报错明确；DBA 视角不可读密文；轮换测试通过 | architect, security, requirements-designer, product-manager |
| ExampleEditor 拆分（1441 行→按职责子组件）+ mock 未命中路径去重复 project 查询 | 前端可维护性 | P3 | 无 | 未命中场景日志数量与字段不变；vue-tsc 通过；页面行为回归不变 | product-engineer |

### R2 · 数据能力与钩子管线：两条依赖链的第一批域落地（第 9-16 周，8 项）

> 两条依赖链：**①连接→⑤统一 step-runner→②查询前置操作→③依赖**（数据链）与 **管线切点→⑤前置→⑦后置（+③状态机）**（管线链）。

| 条目 | 域 | 优先级 | 依赖 | 验收标准 | 来源角色 |
|---|---|---|---|---|---|
| ①数据库连接：项目级数据源管理（CRUD + 连接测试 + 独立连接池注册表 + 部署级私网开关） | ①数据库连接 | P0 | R1 凭据加密基座 + R0 SSRF/限流收口 | 数据源 CRUD/测试连接/加密落库/权限四项可用；密码不出现在任何日志/导出/错误信息；迁移双库回归通过；连接池有总量上限与淘汰 | 7 角色一致 |
| ②数据库查询（按产品负责人澄清的原始意图修订，见裁决 B11）：**数据银行数据库操作资产（MVP 只读查询）**——在数据银行登记"查询操作"（数据源 + 参数化 SQL + 只读白名单 + 超时 + 行数上限）；写操作（UPDATE/DELETE/INSERT）按 B1 第二层与 B12 门控至 R3：写连接默认禁用、owner 显式开启、独立审计、行数上限，作为⑤前置步骤（db_query）执行，查询结果 JSON 用 **JSONPath 灵活取值**存入**银行变量**（执行期 ${vars.bank.*} 命名空间），在响应模板、后续步骤、断言中引用 | ②数据库查询 | P0 | 强依赖①；R1 变量体系与 R2 域⑤ step-runner 为执行载体；渲染异步化（R0）为硬前置 | 数据银行可增删改查"查询操作"并试运行；前置步骤执行后银行变量可在模板以 ${vars.bank.*} 引用且 JSONPath 取值正确（含数组/嵌套/缺省路径用例）；注入/超时/行数上限三重防护有攻击用例覆盖；错误信息不回显目标库 schema；并发含 db 步骤请求不互相阻塞；查询操作纳入审计；元数据+手册+测试三件套同步交付 | 产品负责人澄清 + 9 角色一致（差异化共识） |
| ⑤接口前置：声明式 pre-steps（HTTP 取数/db_query/变量捕获 → 注入 ${vars}），与③共用 step-runner——交互形态按 B12 对齐 Postman：前置/后置独立 tab + 操作块（set 变量/发请求/执行银行操作/JSONPath 提取），可内联或引用数据银行操作资产 | ⑤接口前置 | P1 | R1 管线阶段化 + 变量体系 + R0 SSRF 修复 | 取 token 场景端到端可用（前置步骤→捕获→响应引用）；前置/后置 tab 内操作块可 set 变量、发请求、执行银行操作、JSONPath 提取；步骤失败有明确错误码与日志；管线重构回归全绿；与③的边界裁决写入 spec | 7 角色提出 |
| ③数据库依赖第一层：有状态 Mock（$store/state 函数 + 进程内 TTL 存储 + 示例级场景状态机对标 WireMock scenario） | ③数据库依赖 | P1 | R2 域⑤的 step-runner；不依赖真库 | "先 POST 建单写状态 → GET 查单返回该单"可全程平台内配置完成；依赖环检测/失败传播/总超时有测试；写入/读取记录进调用日志 | user-voice, product-manager, competitive-analyst, requirements-designer |
| ⑦后置接口：post-response 异步回调（example 级配置 + fire-and-forget + 执行结果落日志 + 重试上限） | ⑦后置接口 | P2 | R1 log_writer 异步 worker + 管线 post_hooks 挂点 | 回调发出且日志可见、不影响响应时延与状态码；回调目标复用 SSRF 防护矩阵；含回调的渲染主路径回归不变；进程重启丢失 MVP 接受并文档化 | 8 角色提出，方案高度趋同 |
| ⑦薄切片先行：请求录制回查（verify）认证 API——开放现有 request_logs 按筛选查询供 pytest 断言 | ⑦后置接口 | P1 | R0 日志脱敏 | pytest 经认证 API 取到指定时间窗的请求报文并完成断言；敏感头已脱敏；非成员 403 | user-voice |
| 安全边界 spec 先行：数据源凭据/只读闸门/沙箱威胁模型/免认证×真查库×外呼组合暴露面与项目级能力开关 | 安全边界 | P0 | R0/R1 已完成的安全收口 | 数据源/数据集/脚本/回调的权限矩阵发布；SSRF 重构、凭据加密、沙箱威胁模型、组合暴露面逐条落档；安全回归套件接入 CI | requirements-designer, security, architect, product-engineer |
| 可观测性基线：health 增强（db 连通/alembic 版本/加密就绪）+ 慢渲染指标 + 日志统计升级为运营视图 | 可观测性 | P2 | R1 异步批量 flush | 压测下 mock P99 不受日志拖累；聚合指标可查；双库回归通过 | architect, data-planner |

### R3 · 资产化与开放生态：数据银行、脚本沙箱主体、平台化基础（第 17-24 周及以后，7 项）

| 条目 | 域 | 优先级 | 依赖 | 验收标准 | 来源角色 |
|---|---|---|---|---|---|
| ⑧数据银行 MVP：Dataset 资产模型（项目级命名数据集 + 模板 ${dataset()} 引用 + Example 绑定 + pin 版本快照） | ⑧数据银行 | P1 | R0/R1 导入导出 v2 打牢 + 权限模型收敛 | 数据集建改绑用全链路可演示；纳入导入导出 v2；双库迁移通过；删除/变更引用语义有测试锁定；跨项目共享 defer 到权限收敛后 | 8 角色提出 |
| ⑥自定义脚本：命名表达式宏/组合函数 MVP → QuickJS 进程级隔离主体（独立安全评审后） | ⑥自定义脚本 | P2 | R2 安全 spec；沙箱选型需先独立安全评审 | 可定义组合函数并在试一试/渲染/手册三处可见；逃逸 payload 回归库与资源限额测试全绿（先 RED 后 GREEN） | 7 角色提出，方案趋同（宏先行、QuickJS 主档、进程内 Python 沙箱拒绝） |
| 开放 API + API Token（可撤销、只读/读写分权、全操作审计），融入 CI/CD 的入场券 | 开放生态 | P2 | R1 权限三档收敛 + 日志脱敏 | CI 中用 token 完成"建接口+切 example"闭环；写操作审计落库；viewer 不可通过开放 API 写入 | product-manager |
| 配额与计量（QPS+日志量项目级配额）+ 多实例部署就绪（限流/队列状态迁共享存储） | 平台治理 | P2 | R0 限流 + R1 异步队列的存储选型一次定对 | 项目级 QPS+日志量配额生效；计数器落共享存储；多实例文档+测试通过 | product-manager, security, data-planner |
| 统计 Dashboard（调用趋势/命中率/延迟分布）+ 模板市场雏形（公开只读项目 + 一键复制）+ AI 辅助生成数据集（LLM 只生成不执行） | ⑧(生态) | P3 | R2 运营视图 + R3 数据集 + R1 OpenAPI 导入 | 仪表盘数据全部来自现有表聚合零新增埋点；公开项目复制 round-trip 通过；生成内容经沙箱渲染校验后才入库 | product-manager, data-planner, competitive-analyst |
| request_logs 冷热分层与日汇总表（mockplat_daily_stats）+ 数据敏感字段入库扫描（数据银行联动） | 数据治理 | P3 | R2 运营视图与 TTL | 保留期内数据可查、过期可清；统计查询切汇总表后响应达标；双库行为一致 | data-planner |
| 竞品迁移指南（YAPI/Apifox 语法对照）+ SSO/LDAP 对接调研 + 场景回放共享包 | ⑧(生态) | P3 | R1 OpenAPI 导入 + R3 数据集/权限 | 迁移指南覆盖主流字段映射；SSO 方案调研报告产出；场景回放包导入导出 round-trip 通过 | competitive-analyst, product-manager, requirements-designer |

---

## 7. 八域覆盖矩阵（点名特性域逐一对账，不得遗漏）

| 特性域 | 现状 | R0 | R1 | R2 | R3 | MVP 边界说明 |
|---|---|---|---|---|---|---|
| ①数据库连接 | 绿地（grep 零实现） | SSRF 修复是其安全前置 | 凭据静态加密基座（AES-GCM+主密钥） | **主体交付 P0**（CRUD+测试连接+独立连接池+私网开关） | — | MVP 仅项目级只读数据源；私网访问默认关、管理员显式开；目标库类型范围见开放问题 #3 |
| ②数据库查询 | 绿地（模板函数 7 族无查库） | SSRF/资源护栏/限流是其前置门禁 | — | **主体交付 P0**（按 B11 修订）：数据银行"查询操作"资产 + ⑤前置步骤执行 + JSONPath 取值存银行变量；内联 ${db.query} 模板函数族降级为可选增强（默认不做） | — | 查询结果 JSON 经 JSONPath 进银行变量，模板/其他位置引用；SELECT 白名单+参数化+超时+行数上限；禁 DDL/DML；竞品无同类（附录 E），差异化主攻 |
| ③数据库依赖 | 绿地（Stub 无状态；incr() 是唯一跨请求状态） | — | — | **第一层 P1**（有状态 Mock：$store/state+场景状态机，不依赖真库） | 第二层：接数据源的写型数据准备（写连接默认禁用） | 裁决 B1 分两层；状态机先覆盖"建单→查单"最高频场景，真库写入待三项基建就位 |
| ④用户手册 | 已有 14 章手册+抽屉+测试先例，但漂移严重 | **语法急救 P0 + 五处漂移修复 P1** | 一致性回归机制 P1（三层断言）+ 全文搜索 P2 | 元数据条目+手册章节+手册测试"三件套"成为每个新域交付定义 | — | 手册第 8 章函数参考由元数据自动生成，人工只写引言 |
| ⑤接口前置 | 绿地（仅 $set 局部变量） | — | MockPipeline 阶段化重构 P1 + 变量体系 P1 + 步骤调试器 P2 | **主体交付 P1**（声明式 pre-steps：HTTP 取数/db_query/变量捕获；前置/后置交互形态按 B12 对齐 Postman 独立 tab + 操作块） | — | 声明式 DSL 零沙箱风险先行，覆盖大部分联调场景（裁决 B9 过渡档思想） |
| ⑥自定义脚本 | 绿地 | — | — | 命名表达式宏/组合函数 MVP（跑在 Jinja2 沙箱内） | **QuickJS 进程级隔离主体 P2**（独立安全评审为验收门） | 进程内 Python 沙箱明确拒绝（裁决 B9）；QuickJS 动工前逃逸 payload 回归库必须先 RED |
| ⑦后置接口 | 近似物：http_fns（模板内同步 HTTP 调用，SSRF 防护） | — | 异步批量 flush 基建 P1 | 薄切片 verify API P1 + 异步回调主体 P2 | — | 回调 fire-and-forget、进程重启丢失 MVP 接受并文档化；回调目标复用 SSRF 矩阵 |
| ⑧数据银行（v1.2 重定位：**变量与操作管理中心**，类 Postman 变量管理器增强版，见 B12） | Example 体系是雏形；导入导出有静默丢数据缺陷 | 导入导出还债 P1（schema v2+校验） | OpenAPI 导入 P1（进料口）+ 审计搬运通道 P2 + 变量体系 P1（银行变量的命名空间地基） | **首批资产上线**：变量（全局/项目/环境）+ 数据库查询操作（只读，域②载体）+ 接口请求操作（复用 SSRF 矩阵）；操作产出经 JSONPath 存银行变量 | **Dataset 资产模型 MVP P1**（${dataset()} 引用+pin 快照）+ **写操作门控开放**（B1 第二层：写连接默认禁用、owner 显式开启、独立审计）+ 操作共享 | MVP 项目级数据集；跨项目共享 defer 到权限收敛后；对标口径已修正：云效官方无"数据银行"功能（见附录 E 联网校验），本域差异化叙事=可执行操作产出变量的资产中心（Postman 变量管理器不会做，见 B12） |

---

## 8. 产品化路线图（10 项）

| 阶段 | 条目 | 要点 |
|---|---|---|
| R1 启动时（先于 R2 动工） | 8 域总路线图 spec | 两条依赖链与里程碑排序先于任何特性动工；每个 M 单独 spec→plan→实现循环 |
| R1 末-R2 初 | 安全边界前置设计 spec | AES-GCM 静态加密（明确现有 RSA-OAEP 仅传输）、db 只读白名单/超时/行数上限、QuickJS 威胁模型与逃逸回归库、免认证×真查库×外呼组合的项目级能力开关；SSRF 出口统一模块供 http/pre/post/db 共享 |
| R0-R1 持续机制 | 手册-实现一致性回归机制 | 三层断言（示例 render 快照/元数据对账+自动生成/错误码-排序快照）；新域交付强制"元数据+手册章节+手册测试"三件套 |
| R0-R1 | CI 质量门禁常态化 | 双 job 流水线 → MySQL 8 service 容器（可先 nightly）→ Playwright 金路径冒烟（每新域追加 1 条 E2E）；conftest 数据工厂消灭 _bearer 10 份复制 |
| R0-R1 | 权限治理主线 | 读写分离→member.role 三档收敛→权限矩阵文档化；新对象权限预先归位：数据源=owner+管理员管理/成员引用，数据集=常规，脚本=owner+管理员，回调=owner+管理员 |
| R2-R3 | 北极星指标与运营仪表盘 | 北极星=周活跃 Mock 调用量（request_logs 全量埋点零成本）；护栏=渲染成功率；可选 X-Mock-Consumer 归因头；管理员仪表盘（项目排行/7 日趋势/失败 Top/僵尸项目） |
| R3 | 开放 API + 配额计量（平台化入场券） | 项目级 API Token + QPS/日志量配额 + 聚合 API；是所有重资源特性的安全阀——没有计量就无法安全放开 |
| R3（R1 选型预留） | 多实例部署就绪与密钥管理体系 | 限流/队列/配额计数器迁共享存储（优先 MySQL 避免 Redis 运维负担）；统一 SecretProvider 抽象（jwt_secret 文件/DB_URL_FILE/主密钥三源归一）；docker-entrypoint 自检扩展 |
| R3+ | 模板/资产市场演进 | 公开项目一键复制（复用 port.py 80% 价值）→ 资产包 → 市场（引用制+数据 owner 授权+审批审计）；竞品迁移指南配合 OpenAPI 导入降低转化摩擦 |
| R2-R3 | 部署安全姿态与运维文档矩阵 | 部署文档声明单 worker 边界与 Redis 演进接口；手册第 13 章扩为安全须知（mock 免认证=project_code 即凭据、试一试会真实外呼、MOCKAPI_HTTP_ALLOWLIST）；WorkbenchHome 空态三分钟上手卡 |

---

## 9. 开放问题（12 项，需产品负责人拍板）

1. 免认证 mock 调用允许命中含 db.query/dataset/自定义脚本的模板吗？匿名流量触发真查库与外呼的暴露面需产品与安全共同裁决——建议项目级能力开关（db/脚本/回调分别可关），默认对公开项目关闭重资源能力
2. mock 访问策略三档（public/token/仅成员）中 token 的具体形态与放置位置（Header/Query）未定，影响限流维度与数据银行暴露提示措辞
3. 数据源支持的目标数据库类型范围：MVP 仅 MySQL（aiomysql 已在依赖）还是必须含 PostgreSQL/Oracle？决定驱动依赖与方言层工作量（M 与 L 的分界线）
4. 数据源配置放项目级（测试工程师自助）还是先建全局数据源再授权项目使用？结合成员权限 fix+revert 前科，建议权限矩阵 spec 中一并定案
5. 域③「数据库依赖」的确切用户语义待与需求方最终确认：接口依赖真实库数据（归入域①②场景）还是接口间跨请求状态（有状态 Mock）？本规划按分层裁决处理，但需用户代表验证状态机方案能否覆盖其点名场景
6. 自定义脚本域的用户心智：测试工程师（表达式宏/函数包够用）还是前端联调自助（必须 JS 沙箱）？决定 R3 QuickJS 投入的优先级与选型（python-quickjs 绑定库维护活跃度需立项时评估）
7. 生产 MySQL 环境是否可长期用于 CI（service 容器或真实实例）？当前双库兼容主张仅靠 SQLite 侧验证，TEXT 64KB、严格模式等差异在真 MySQL 才暴露（request_log 64KB 问题即此类），若无法提供需明确接受为已知风险
8. 部署形态：单容器单实例是否为长期形态（ratelimit/log_writer 的架构假设）？若半年内有集群需求，R1 配额/队列的存储选型（进程内 vs MySQL 共享）要一次定对
9. ⑦请求录制回查 API 是否需要「录制会话」概念（按测试用例圈定范围）还是按筛选查询现有日志即可？建议 MVP 用筛选查询、有真实反馈后再评估会话
10. 是否需满足等保/ISO27001 等合规？直接决定审计哈希链强度、日志保留期限、数据银行入库扫描深度与 SIEM 外发投入
11. qa-testing 报告的 uv run pytest 首跑挂起（环境相关，原因未查明）需团队在各自环境复现确认；CI 固定用 .venv 直跑可规避
12. 数据银行的数据来源是否包含生产库直采（走①②连接）？决定敏感字段扫描是强制门禁还是提示性能力
13. 银行变量 MVP 为请求期执行（前置步骤查询→当次渲染引用）；是否需要"数据预热/定时刷新"的跨请求持久化银行变量（查询结果缓存为数据银行资产），建议观察 R2 真实使用后再评估（关联 #12）
14. 数据银行写操作（UPDATE/DELETE/INSERT，R3 开放）的治理细节：是否需要 SQL 审批流/影响行数上限/误操作防护（事务包裹/备份快照）？写操作资产允许哪些角色创建（建议仅 owner+管理员）？（关联 B1/B12）

---

## 10. 附录

### A. 评审过程记录

- 10 个角色 Agent 并行评审（每人独立读共享摘要 + SuperPower 6.3.0 技能 + 查证代码），输出结构化 JSON（bugs/iteration/new_features/productization/open_questions 五类，每类最多 8 条、逐条带证据）
- 首席规划师综合：交叉核对（多角色一致的断言置信高）→ 孤证 P0/P1 亲自查证（含实测 render、跑 268 测试、git 考古、逐条核对手册原文）→ 冲突裁决 10 项 → 分波次成稿
- 主会话终审抽查 4 项关键断言（见 B），全部属实
- 总开销：11 Agent / 909,631 token / 559 次工具调用 / 38.5 分钟

### B. 主会话终审抽查记录（4/4 通过）

| 抽查项 | 结果 |
|---|---|
| deps.py:115-116 public 项目放行写操作（自认 V1 简化注释） | ✅ 属实（亲读） |
| .github 目录不存在（零 CI） | ✅ 属实（亲查） |
| json_ast.py:161-166 "$switch 必须是数组" vs 手册对象写法 | ✅ 属实（亲读） |
| http_fns.py:24-32 黑名单缺 0.0.0.0/8、::ffff:0:0/96、fe80::/10、100.64.0.0/10 | ✅ 属实（亲读） |

### C. 本规划的已知局限（诚实 defer）

1. **~~竞品情报未联网验证~~ → 已关闭（2026-08-29 当日补验）**：主会话 WebSearch/WebFetch 服务不可用（与评审时 competitive-analyst 相同限制），改用 curl 直抓官方页面与 GitHub API 完成校验，6 项判断 5 项属实、1 项修正口径，详见附录 E。仅 Postman 官方文档站因反爬未复核
2. **uv 首跑挂起未查明**：qa-testing 环境中 `uv run pytest` 首次执行挂起（后用 .venv 直跑成功），原因未查明，列为开放问题 #11
3. **~~前端组件规模未全部亲测~~ → 已复核（2026-08-29）**：主会话 wc -l 实测 TryRunner.vue=338 行、ExampleEditor.vue=1441 行，与角色报告完全一致，该局限关闭
4. **生产 MySQL 行为未实测**：TEXT 64KB、严格模式 1406 等结论由代码与 MySQL 方言语义推理得出，修复项的验收均含真 MySQL 环境验证步骤
5. **工作量未逐条估算**：本规划给出优先级与依赖，未给逐条人日估算；建议每个 M 启动时按 writing-plans 方法做单独 plan 时补齐

### D. 与既有文档的关系

- 本文档取代此前口头讨论的迭代方向，成为 8 域的顶层规划；每个 M 启动时在 docs/superpowers/specs/ 建独立 spec、docs/superpowers/plans/ 建独立 plan（沿用现有里程碑文档惯例）
- 修正既有文档口径：测试基线 215+ → 268（实测）；"支持不带 /mock 前缀的请求"描述已失效（功能被 c806dbf 回滚）

### E. 竞品情报联网校验（2026-08-29 补充，回应局限 C-1）

校验方式：主会话 WebSearch/WebFetch 服务不可用（与评审时 competitive-analyst 遇到相同的基础设施限制），改用 **curl 直抓官方页面 + GitHub API**，以下全部为当日实测抓取结果。

| 竞品 | 当日实测校验结果 | 对本规划的影响 |
|---|---|---|
| YAPI（YMFE/yapi） | GitHub API：未归档，最后 push **2024-08-12**（距今约 2 年），1627 个 open issue | "事实停更"判断**属实**；R3 竞品迁移指南的目标人群成立 |
| EasyMock（easy-mock/easy-mock） | 最后 push **2023-01-09**（距今约 3.5 年），未归档 | "停更"判断**属实**；同上 |
| WireMock | 活跃（最后 push 2026-08-28）；官方文档确认 Scenarios = 状态机（初始 STARTED、stub 按状态切换、可读取/重置/强制设置状态） | R2 域③第一层"对标 WireMock scenario"的**设计依据成立** |
| Hoppscotch | 活跃（最后 push 2026-08-28） | 无影响 |
| Apifox | 官网 + 帮助文档（453 页 sitemap）确认：①**智能Mock**：按属性名称/类型自动匹配规则生成数据（通配符/正则自定义规则）+ JSON Schema 约束生成；②**Mock 自定义脚本**；③**数据库操作**=前后置处理器（支持 MySQL/MongoDB/Redis/Oracle），语义为"读库数据作为 API 请求参数 / 校验断言"；④**定时导入（绑定数据源）**；⑤环境变量四级体系（全局/环境/模块/临时）+ Vault 密钥库；⑥AI 功能 + MCP 协议调试。**关键反证**：其"动态值表达式"中的"数据库"模块是 faker 式假数据生成器（随机列名/类型/ObjectId），**无真实数据库查询** | a) 域② ${db.query}：**Apifox 无同类能力，差异化主张加强**——其数据库操作仅限测试参数/断言处理器，Mock 模板内查真库是本产品独有；b) R1 ${vars} 变量体系为 table stakes 判断**成立**（Apifox 有四级变量）；c) ⑥自定义脚本为 Apifox 既有能力，table stakes 判断**成立**，QuickJS 主档方向不变；d) "AI 是竞品主流方向"判断**成立**；e) **新发现差距**：智能Mock（schema 驱动自动生成 Mock 数据）本平台没有，建议 R2 各域 spec 阶段评估是否补入后续波次 |
| 阿里云效 | 产品页与帮助站均**无"数据银行"功能**（关键词 0 命中；其"测试管理"为标准化用例管理）；阿里体系内"数据银行"知名于阿里妈妈品牌数据银行（营销数据资产域，非研发工具） | **修正对标口径**：⑧域不再声称"对标云效既有功能"，改为"产品负责人点名的测试数据资产库概念"；R3 排期不变 |
| Postman Mock Servers | 官方文档站反爬拦截（响应 15 字节），未复核 | 维持诚实标注；其 Mock examples/动态响应属公知 table stakes，不影响排期 |

**校验结论**：原规划中受"未联网验证"影响的判断，6 项中 5 项属实、1 项（云效数据银行对标口径）修正措辞但排期不变；新增 1 项候选差距（Apifox 智能Mock）留待 spec 阶段决策。域②查库能力由"对标竞品"升级为"竞品无同类、差异化核心"。
