# AI 助手统一入口 P2/P3 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:executing-plans。逐项 RED→GREEN→commit；不得绕过既有业务接口直改数据库。

**目标：** 完成 spec 的 C4–C8，并补齐真实模型和浏览器验收。

**架构：** 全局助手的能力路由产出确定性 action，action 只能指向既有项目/接口/示例/数据银行业务端点。服务端统一校验会话归属、RBAC、AI 授权、确认票据、执行前后 ID 清单；写操作在同一业务事务内记录 AI 元数据与审计。前端用确认卡展示 diff、影响范围、接受和撤销，不靠自然语言承诺写入。

**技术栈：** FastAPI、SQLAlchemy async、Alembic、现有 confirm_token/audit_writer、Vue3/Pinia/Element Plus、pytest、node .mts 守卫、Playwright。

**Spec：** `docs/superpowers/specs/2026-10-29-ai-assistant-unified-entry-design.md`

## 全局约束

- 所有写操作只经既有业务接口/服务，RBAC 不可被助手绕开；审计标注 on_behalf_of=AI。
- 确认票据绑定规范化的最终载荷、会话、用户与动作；载荷或对象变化、过期、重放均拒绝。
- 删除不落长期授权，每次确认；展示 ID/类型/名称/影响范围，执行后逐项对账。
- 变量值、连接串、密钥、令牌、日志正文默认不进入提示词；测试报告不得泄露 Magpie 凭据。
- 每轮修复必须有先红后绿测试、变异验证和独立提交；最终必须跑真实模型及真实界面。

## 任务

### Task 1: P1 收尾与模型测试配置
- 未配置时仍允许确定性导航；配置按钮改为提示而非替用户执行。
- 普通用户个人设置、IME、跨页上下文、未登录隐藏由真实浏览器覆盖。
- 将用户授权的 DeepSeek V4.1 Flash、GLM 5.3 Flash、MiniMax M3.1 Flash 各作为单独配置验证；只存加密 Key，输出仅模型名、状态与延迟。
- 测试：`ai-assistant-dock.test.mts` 先红；Playwright 实测无配置导航；三模型 `/chat/completions` 最小请求与助手问答。

### Task 2: 写操作数据模型与统一 action 契约
- 0070 新增 AI capability grants（user/conversation/project/capability/action）、assistant actions（状态、目标、载荷摘要、before/after、撤销消费）、审计 AI 元数据。
- 迁移、schema、模型同步；项目/用户删除级联明确。
- action 类型：grant、proposal、confirm_request、applied、undone、error；所有 action 仅含白名单字段。
- 测试：未授权/跨会话/跨项目/跨用户不可读或执行；0069↔0070 临时库往返。

### Task 3: C4 响应模板生成、预览、接受和撤销
- 意图识别「生成/修复响应模板」，从上下文 api_id 解析目标示例；缺目标给候选，不猜。
- 复用 `ai/template-assist` 的生成与模板校验，得到 before/after diff；只发送接口定义、变量名和模板骨架。
- update 授权按会话+项目；接受前确认规范化 ExampleUpdate 载荷；通过现有 `PUT /examples/{id}` 服务更新并记录 AI 审计。
- 一次性撤销恢复 before，仍经同一接口/RBAC/审计；原数据之后被人改过则拒绝撤销。
- 测试：无 grant 不能生成、无 token 不能写、改载荷/重放/跨项目/过期失败、diff 与实际写入相同、撤销一次有效。

### Task 4: C5 前置步骤与 C8 数据银行 SQL
- 对目标示例生成/修复 pre_steps，采用同一 proposal/confirm/apply 流程。
- SQL 生成复用 `/ai/sql-assist`，只给表结构；可更新既有 BankOperation 或创建只读操作。SQL 写入开关不默认开启；真实执行继续走原试运行确认流程。
- 新操作需绑定到示例 pre_steps 时在一个确定性载荷里明确两者，不能只创建未挂接的孤儿资产。
- 测试：结构白名单不含行数据/连接串；只读约束；C5 diff、C8 create/update、关联完整与一次性撤销。

### Task 5: C6 创建项目
- 创建意图先收集 code/name，缺项返回明确表单状态，不调用模型猜值。
- 首次要求 create 授权；确认卡展示最终表单，票据绑定表单摘要。
- 执行复用 `create_project` 业务逻辑和审计，成功返回项目路由。
- 测试：缺字段、拒绝授权、重复 code、无确认、同会话第二次只确认不再授权、跨会话不能复用。

### Task 6: C7 删除项目/接口/变量与影响范围
- 按 ID 精确定位；名称模糊则返回候选。
- 预览计算目标对象、所属项目、关联示例/变量/前置步骤引用及可恢复性；删除必须每次确认。
- 执行复用现有删除业务函数；执行前重读并比较 ID/类型/项目/名称；批量同事务；执行后 ID 集合逐项相等。
- 测试：确认 A 执行 B 被拒、票据重放、跨项目、影响范围、级联留痕、部分失败回滚。

### Task 7: 全局面板确认卡与交互
- 消息渲染 action，而非把模型 JSON 直接当指令。
- diff 预览、授权卡、删除影响卡、确认/取消、应用结果、一次性撤销、导航结果；全部 i18n。
- 失败不清空草稿，长输入/IME/无配置导航不回归。
- 测试：静态守卫带变异验证 + build + Playwright 真实点击全流程。

### Task 8: 最终验收
- P1/P2/P3 后端与前端全量测试；对并行会话失败按文件归属复验，不伪称全绿。
- 三模型分别实测手册问答、多轮指代、生成预览；报告成功率、延迟、错误类型，不用一次成功推断质量。
- 真实浏览器完成无配置导航、个人设置、C4 diff→确认→撤销、C6 创建、C7 删除与审计检查；仅用专用临时项目。
- 派 fresh reviewer 审 C4–C8 安全链，Critical/Important 一轮修复；明确未解决项。

## Review Focus

1. 伪造/篡改确认载荷、重放票据或跨项目 ID：必须拒绝且业务零写入。
2. 用户手工改变目标后再接受/撤销：必须要求重新预览，不能覆盖新内容。
3. 提示词中出现变量值、密钥、连接串或要求直接执行 SQL：只能按白名单处理，不能执行。
4. 多对象删除的中途失败与名称变化：全有或全无，实际清单与确认清单完全相等。
5. 模型超时、空响应、格式错误或配置缺失：给出手动路径，不假装已生成/写入。
