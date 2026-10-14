# 变量体系重设计规格：interface / global 双层持久变量（2026-10-13，v3.3 五轮审计收敛版）

> v1 → v2：三 agent 审计修正表名错误、_load_global_vars 假设错误、补 AI 自校验契约。
> v2 → v3：三 agent 终审补 fallback 契约初版、阻断级遗漏三处、修今天就红的 CI。
> v3 → v3.1：验收+盲扫，**把 fallback 契约简化为「writes 桶只收真实捕获」的结构性
> 保证**（签名不变，6 类拆包必崩点全部消解），订正五读端/VariableUpdate/两个事实错误。
> v3.2：清旧指令残留、修「明确不改」清单里的一条实质错误。
> v3.3：**五轮全量终审（断言全量核对/独立盲扫/关键路径落地验证）**——迁移号 0050
> 撞车改 0051；**SQLite 迁移处方被实证推翻（ALTER ADD STORED 只空表可行、batch
> 拷贝 generated 列被拒、fresh 库无约束），改为整表重建**；ORM __table_args__ 列入
> 改造锚点（不改=create_all 测试库永远旧约束=最危险静默失败路径）；VariableBase.scope
> 默认定死；§5.1「一行不改」矛盾消除；writes 同名跨 scope 裁决；只写变化值三态；
> None 滤除第三处；_write_project_vars write_global 开关+4 元组；approveOperationRun
> 最小改动；ExampleEditor:669 直挂点补 api-id；一期/二期倒置重划；并行会话归属提醒。
> 替代关系不变：废止 0037 以来的 bank(请求期捕获)+project(落库) 模型。
> 用户裁决（2026-10-13）：系统未正式上线，允许用户面硬切，不做存量兼容窗口。

## 1. 问题实证（改造前审计，全部有代码锚点）

### 1.1 三个用户可见 bug

1. **bank 联想/回显名单错误**：`ExampleEditor.vue:943-952` 的 `captureVarNames` 把当前接口
   引用的所有操作的 `capture_rules.var` **不分 scope** 全量收集。`scope=project` 的规则
   （真实运行时在 `vars.global.*`）混进 bank 名单，喂给 **11 处传入点、5 个组件**：
   ExampleEditor 126/157/189/226（→MatchCondRow:55）、272（→KvEditor:37/41）、
   451/512（→TemplateEditor→tplCompletionProvider 的 bankCaps=补全）、655（→AiAssistDrawer
   sample_vars）。消费形态三种：Monaco 补全 `vars.bank.<名>`、静态着色判定
   （varTokens.ts:48 bank/bank-missing）、hover 预览（VarInput）。
2. **接口级变量无管理面**：数据银行「接口变量」Tab 是空骨架（DataBankDrawer.vue:280-311
   + api/bank.ts:467-537 stub 恒返回空信封）。产品负责人 2026-10-12 已定口径
   （`scope='interface'`、绑定 api、与全局并列、引用不带前缀），后端零落地。
3. **预览快照喂错命名空间**：mock 链路 record_capture 只记 bank_part（step_runner.py:2728-2733），
   预览却把快照拼进 `vars.global`（template_tools.py:292、capture_cache.py:771-800 正则只
   匹配 `vars.global.`）。`${vars.bank.x}` 预览永远「变量未定义」，`${vars.global.x}` 预览
   反而有值。

### 1.2 一词三义（本设计的核心靶点）

`bank` 在 capture_rules.scope（请求期不落库）/ bank_variables.scope 列（恒 project 死列）/
模板命名空间 `vars.bank`（接口级请求期值）三个层三个含义；`project`（capture_rules 写入侧）
与 `global`（模板读取侧）是同一事物的两个名字。另有实证文档漂移：step_runner.py:2617/2750/2756、
mock.py:150-165（_resolve_and_run_steps 整段 docstring，含 :155 漂移句与
:279-281「顺手记快照」注释——后者随 §4.2 退役）/303/307/556/558/605/612 等
仍写「bank 进 `${vars.global.*}`」；
user-manual.md:1038/1093-1106 是 0037 前旧口径，与 :442-450/:537-542/:715-725 新口径
自相矛盾。

### 1.3 两个现存缺陷（顺带修）

1. `VarInput.vue:249-256` 的 hover 只特判 `k==='global'`，`varTokens` 返回 `'bank'` 时掉进
   else 的「未知变量（unknown），不参与渲染」——`${vars.bank.token}` 明明可渲染却被标成
   不渲染。
2. **CI frontend type-check 今天就是红的**：`varTokens.ts:3` 的 `VarKind` 联合缺
   `'bank'`/`'bank-missing'` 成员，而 `:48` 返回、`:70` 比较——`npx vue-tsc --noEmit`
   当前 3 条 TS error（varTokens.ts(48,91)/(48,100) TS2322、(70,30) TS2367）。§12 DoD
   要求「vue-tsc 干净」= 本次必修（§6.1 改为「VarKind 新增成员」而非「改枚举值」）。

## 2. 目标与非目标

**目标**：全链路词汇表只有 `interface`/`global` 两个词，一词一义（capture_rules.scope、
表 scope 列、模板命名空间、数据银行 Tab、UI 文案、手册、AI system prompt）。
`vars.interface.*` = 接口级持久变量（对标 Postman collection variables）：按 api 分组、
即时写入、读取兜底（本次 > 上次 > Undefined）、可管理。`vars.global.*` = 项目级持久
变量：维持现有语义（mock 即时写回 + 试运行显式写入），仅从 project 改名。联想/着色/
hover 名单与运行时真实内容一致；预览即真值；消灭 capture_cache 快照层。

**非目标（YAGNI，诚实记录）**：环境分组（dev/test/staging，R2+）；跨接口兜底；接口级
变量历史值/时间旅行；「手动值不被捕获覆盖」模式；ProjectVarsView 加接口 Tab；操作表
「引用」列；bank-usage 计数语义增强（只修正则不改口径）。

## 3. 语义契约（最终态，spec 地基）

### 3.1 `vars.interface.*` —— 接口级变量

- **分组**：`bank_variables.api_id` 非空、`scope='interface'`；数据银行「接口变量」Tab 管理。
- **写入（即时）**：mock 真实请求与带 api_id 上下文的试运行，`scope=interface` 捕获 →
  upsert 接口级变量表。只 upsert **值变了**的变量——判据是「值不同 **或** source 还不是
  自动写入」（仅比值会漏掉「手动行被捕获命中要转 source」）。
  step 的 `fallback`（可选步骤失败值）**不落库，且这是结构性保证而非过滤**：
  fallback 只进 bank 内存桶（`step_runner.py:2691/2706` 的 `bank.update(fb)`），
  落库桶 writes 只收真实捕获——fallback 从不进入 writes，无需任何过滤（§5.1）。
  **契约句：fallback 值仍必须进 `vars_ctx["interface"]` 内存桶供模板消费**
  （REQ-048 降级语义，承重墙 test_step_timeout.py:155-164、test_post_steps.py:885-889——
  实现时不得把 fallback 从 bank dict 里删掉）。
- **读取优先级**：本次请求期捕获 > 上次持久值 > Undefined。**「本次捕获」定义为捕到
  非空**：`capture_values` 零命中写 `None`（step_runner.py:1376），合并时滤掉值为 None
  的键——否则 None 击穿兜底，模板渲染出字符串 `None`。
- **手动管理**：可建/改/删（无 capture_rule 的补充变量 + 请求从未跑过时的初始值）。
  手动建的行被捕获 upsert 覆盖、source 转「自动写入」。
- **已知限制（接受）**：内存中无法区分「捕到」与「fallback 兜底」——fallback 会覆盖
  持久值、也会覆盖本请求先前步骤的真实捕获（step_顺序后写覆盖先写，
  step_runner.py:2691/2706 vs :2710），用户看到的值可能来自兜底；可见性依赖调用日志
  steps_detail 的 status=skipped 行。后置步骤的 fallback 今天被整体丢弃（mock.py:781），
  新设计保持。门失败（数据源无权）的 fallback（mock.py:283-286 skipped_fb）同样只进
  bank 不进 writes；它与真实捕获合流是反序（`{**skipped_fb, **bank}` 真实优先），
  与执行器内的正序合流在同名极端下有差异——既存不一致，记录在案不扩大。

### 3.2 `vars.global.*` —— 项目级变量

- `api_id` 为 NULL、`scope='global'`；项目级、跨接口共享；mock 请求 `scope=global`
  即时写回；试运行 `write_project_vars` 显式写入；读取即全量持久值。
- 唯一变化：`project` 这个词全链路改名为 `global`（模板 `${vars.global.*}` 写法不变）。

### 3.3 模板语法（用户面硬切）

- `${vars.interface.变量名}` / `${vars.global.变量名}`。`${vars.bank.*}`、`${vars.project.*}`
  不再识别；`errors.py` 的 legacy 指路**按 root 映射**（bank→interface、project→global，
  不是一句公共文案——见 §7），一版后删。
- 响应头白名单 `mock.py:_HEADER_KNOWN_NS` 同步为 `vars.interface.` / `vars.global.`。
- 同名跨 scope **允许共存**（global.token 与 api#5 的 interface.token 是两行两值）。

## 4. 数据模型

### 4.1 `mockplat_bank_variables` 扩展（不新建表）

- 新增 `api_id INTEGER NULL`——**无外键**（2026-10-13 执行期实证修订，原「FK →
  mockplat_apis.id ON DELETE CASCADE」作废）。理由链：MySQL 8.0 拒绝「STORED 生成列
  的基列上带 CASCADE 外键」（实测 `(1215, 'Cannot add foreign key constraint')`；
  裸 FK / RESTRICT 可通过，带 CASCADE 的不行），而 `conftest.py:119` 的
  `Base.metadata.create_all` 是 **SQLite 与 MySQL 两种测试模式**的建表路径
  （CI 的 MySQL 门禁 ci.yml:30 现 `if: false`、R1 启用）——声明该 FK 会让 MySQL 模式
  测试整条 error（实测 93 errors）、CI 门禁一开即红。两条出路（改 VIRTUAL 保 FK /
  去 FK 保 STORED）中**取后者**：`mockapi_schema.sql:3-4` 本就全项目不建外键，
  §5.4 的 `cascade.py` 应用层清理无论如何都要写（无 FK 部署路径唯一依赖它），
  去掉 FK 后模型/迁移/DDL 脚本三面一致、STORED 与 §4.1 既有实证（STORED 生成列在 SQLite 上的行为——该迁移路径已于执行期删除，实证仅存于历史）
  不变。**api 删除的变量清理因此从"FK 兜底 + 应用层"改为"唯一依赖 §5.4 应用层"，
  且必须是本计划的一部分（不得留成空头支票）。**
- `scope` 列做实：`'interface'`（api_id 非空）/ `'global'`（api_id NULL）。
- **三处 `"project"` 字面量必改**（漏改则半死）：`models/bank_variable.py:148`
  列 default→`'global'`；`schemas/bank.py:370` `VariableBase.scope` Literal→
  `["global","interface"]` 且**默认值定死 `'global'`**（C2 级：默认若填
  `'interface'`，所有不带 scope 的手工建变量（test_grants.py:1088 等）建成
  api_id=NULL 的 interface 行 → api_key=0 → 与 global 行撞新唯一约束 → 409 雪崩）；
  `services/project_var_writeback.py:133` insert 硬编码→按 item 的 scope 字段。
  §8 配守卫测试钉住该默认值（防与 `CaptureRule.scope` 默认 `'interface'` 混记——
  两者默认值故意不同：规则缺省进接口级，手工变量缺省是项目级）。**schema 硬校验必改**：`schemas/bank.py:33` `CaptureRule.scope`
  `Literal["bank","project"]`→`Literal["interface","global"]`（默认 `'interface'`），
  否则前端新值全部 422、存量 JSON 编辑即被拒。
- **唯一约束与 MySQL NULL 坑**：`(project_id, api_id, name)` 中 api_id NULL 行在 MySQL
  下不互斥。解法：generated column `api_key = COALESCE(api_id, 0)`（**api_id 必须先于
  api_key 声明**，MySQL 生成列表达式只能引用前列），唯一约束建
  `(project_id, api_key, name)` 替换 `uq_bank_variables_project_name`。
  模型声明：`Column("api_key", Integer, Computed("COALESCE(api_id, 0)", persisted=True),
  nullable=True)`——**`persisted=True` 必须显式**（STORED）。
  实证：SQLAlchemy 2.0.36 + SQLite 3.45.3：ALTER ADD STORED OK、唯一性四例全过
  （global 同名互斥 / global 与 api#5 同名共存）；
  MySQL DDL as_sql 合法；batch_alter_table 带 Computed 在 SQLite 可行。
  **执行期补验（2026-10-13，MySQL 8.0.44）**：STORED + 三元唯一约束在 MySQL 上
  create_all 与 ALTER 序列均通过（唯一性语义与 SQLite 一致）；失效组合只有
  「STORED + 带 CASCADE 的 FK」，而该 FK 已在上面按裁决去掉。
- **不变量（双库分叉防线）**：任何代码禁止显式写 `api_key` 或 `order_by(api_key)`——
  迁移路径它是 generated 不可写列，create_all 路径它是 STORED 物化列。
- **ORM 模型 `__table_args__` 同步换（C1 级，漏改 = 测试库静默失败）**：
  `models/bank_variable.py:158-160` 的 `UniqueConstraint("project_id","name",
  name="uq_bank_variables_project_name")` 换成
  `UniqueConstraint("project_id","api_key","name",
  name="uq_bank_variables_project_api_name")`。**SQLite 测试库走 create_all
  （conftest.py:119）——不改模型，测试库永远带旧约束 → global 与 interface 同名插入撞
  IntegrityError → upsert best-effort 吞成 warning →「已写入」但变量没进去、界面零
  提示**（§4.1 自己命名的最危险静默失败路径，唯一堵法是模型同步）。口径：**迁移只
  服务存量库，create_all 以模型为唯一真源**。
- **SQLite 侧迁移 = 整表重建（实证结论，v3.2 的 ALTER/batch 处方已推翻）**：
  内存库实测（SQLite 3.45.3 / alembic 1.13.3）：① `ADD COLUMN ... STORED` 只在
  **空表**成立，有 1 行即 `cannot add a STORED column`；② alembic batch_alter_table
  重建会显式拷贝 generated 列，SQLite 拒 `cannot INSERT into generated column`
  （upgrade 方向走不通）；③ fresh-SQLite-from-alembic 库从来没有任何唯一约束
  （0014 只 MySQL 建），inspect-存在性才换会让新约束也建不上。**唯一实证可行的
  是整表 raw rebuild**（实验往返正确）：反射旧表列集（`Table(autoload_with=conn)`，
  **勿手抄 DDL——当前形状 = 0011 建表 + 0037 加 source**）→ 建 `_new`（含 api_id +
  api_key STORED + 新唯一约束 + scope DEFAULT 'global'）→ `INSERT INTO _new（除
  api_key 外全列）SELECT ... FROM 旧` → DROP 旧 → RENAME → 重建二级索引。
  fresh 库与存量库跑同一段重建，**新约束无条件建上**（P0-3 的解药）。
- **MySQL 侧保留 ALTER 路径**：add_column(api_id) → add_column(api_key Computed
  persisted=True，api_id 先声明) → drop 旧约束 → create 新约束 → create_foreign_key
  （ondelete CASCADE，仅迁移建）→ alter_column(scope server_default='global')
  （0033 老坑：SQLite 无 ALTER COLUMN，必须 is_mysql guard；ORM insert 走 client-side
  default 不受影响）。
- `source` 受控枚举、`VALUE_MAX_BYTES` 65535 字节、`serialize_write_value`
  （datetime→本机时区、结构→JSON）沿用。
- `_coerce_var_value`（读取还原真结构）**从 template_tools.py:188 搬到 service 层**：
  mock 链路与预览链路两层命名空间都过 coercion（今天 mock 的 global 读是裸 `v.value`
  不过 coercion（mock.py:297）——本次拉平，`${vars.global.obj.x}` 与 interface 对称）。
  ⚠️ **这是用户可见的行为变更**：库里存 JSON 字符串的 dict/list，今天渲染成字符串、
  改造后渲染成结构——不是纯收益，实施报告必须验（既有夹具值多为标量
  "staging"/"old"/"trap"，大概率不红，但口径变化要留痕）。

### 4.2 capture_cache 整表退役（净简化）

**DROP `mockplat_bank_operation_capture_cache`**（ORM 类 `BankOperationCaptureCache`，
模型 bank_operation_capture.py:62，迁移 0042，mockapi_schema.sql:351）。
完整爆炸半径（逐项删/改）：
- 后端：`services/capture_cache.py` 整模块；`routers/bank.py:857-883`
  `GET /bank-operations/{op_id}/capture-snapshot` 端点 + `CaptureSnapshotRead` schema
  （bank.py:844）；`routers/template_tools.py:34-37,243,250` 的 load_snapshots/
  bank_vars_from_snapshots/referenced_bank_vars + **快照 schema 族**
  （PreviewSnapshotOp:90、PreviewSnapshot:102、PreviewResponse.snapshot:117、
  _build_ctx_with_snapshot:205 及其两个调用点 562/750）；`record_capture` 四个调用点
  （step_runner.py:2729、bank.py:781/971/1042）。
- 前端：`utils/captureSnapshot.ts` + `snapshotLabel` + BankOpDialog stale 提示 +
  ExampleEditor.vue:719/2069/491-493/816/2033/2252 的 preview-snapshot UI 与
  snapshotNote + `api/bank.ts:341-350`（getCaptureSnapshot/CaptureSnapshotResult）+
  **`api/template.ts:21-54` 快照类型链**（PreviewSnapshotOp:27/PreviewSnapshot:36/
  PreviewResult.snapshot:55）+ **`frontend/scripts/capture-snapshot.test.mts` 整文件
  必删**（import captureSnapshot.ts，npm test 套件成员，不删 = CI frontend job 红）。
- 快照 schema 字段族：`template_tools.py:109`（PreviewSnapshot.fallback 字段）、
  `:259-297`（fallback 名单构建 + persisted_newer 新鲜度判定 + 读表回退查询——
  即第五个 BankVariable 读端）+ 前端 `captureSnapshot.ts:53` 的 fallback 提示消费。
- 测试：`test_capture_snapshot.py`(801 行) + `test_capture_snapshot_api.py`(510 行)
  删除；`test_migrations.py:1098` 的 `upgrade("head")` 改 `upgrade("0042")`
  （**该测试是 MySQL-only 且 CI MySQL job `if:false`——本地默认 skip，这条改动
  本地验证不到，靠 MySQL 实跑时人工核对**）。
- 其他：`services/cascade.py:16,63-67` 的 BankOperationCaptureCache 清理行随删；
  `frontend/scripts/README.md` 的脚本数/断言数表同步（口径厘清：磁盘 39 个
  .mts、npm test 纳入 36 个、README 出现 31 次/16 个唯一文件名——「删 1 → 35」
  只对 npm test 口径成立；README :87-90 是整张逐脚本断言计数表，基线
  「31+30+51=112 / 1343 条」是 2026-10-10 量的已过期，9 个守卫的改动会动多条，
  整表重算）。
- **死代码同批清**（v3.2 漏）：`ExampleEditor.vue:2478-2491`（.preview-snapshot
  样式族）与 `BankOpDialog.vue:3687-3700`（.op-snapshot 样式族）+`3164-3175
  loadSnapshotNote()` 及调用点 1683/3147——删 snapshotNote 后成死代码；
  `tplCompletionProvider.ts:35` 的 tryExpression 是只 import 不调用的死 import，
  顺手删（改它签名不会红）。

## 5. 运行时链路

### 5.1 mock 渲染管线（routers/mock.py，改造后顺序）

1-2. **两个命名空间的持久值一次查询读入（最终形态，不分两步实施）**：
   `_load_bank_vars(session, project_id, api_id)`，select
   `where project_id AND (api_id IS NULL OR api_id == api_id)`，Python 侧分两桶：
   `vars_ctx["global"]`（api_id IS NULL 的行——今天 mock.py:290-297 全量读不过滤，
   接口行进表后会把接口级变量泄进 `${vars.global}`，同名时覆盖项目级值）与
   `vars_ctx["interface"]`（api_id == api_id 的行，兜底持久值）。两层都过 coercion
   （§4.1）。api 来源 = `result.api.id`（0037 起 Api 级、模板级回落同一 api，
   :508/523 已可用早于装载点）。前置 upsert 后的 global 重载（:613）仍只查
   global（interface 走内存合并不重载）。**两层都全量读、无 limit**（与 global
   今天全量读对称，显式决策——实现者不得自作主张加 limit 导致兜底不全）。
3. 前置步骤：`vars_ctx["interface"] = {**持久值, **{k:v for k,v in _localize_captures(pre_bank).items() if v is not None}}`
   （本次覆盖上次；None 不击穿兜底，§3.1）；`scope=global` 捕获 → upsert；`scope=interface`
   捕获 → upsert（writes 桶只收真实捕获，fallback 天然不在其中；只写变化值）。
4. `build_default_context(vars=vars_ctx)` —— 键 `"bank"`→`"interface"`；命名空间保证
   集合改 `("interface","global")`（context.py:143）；第三层自定义键保留规则不变；
   vars 非 dict 脏值降级规则不变。
5. 渲染 —— 不变。

6. 后置步骤：post 的 interface 捕获同样 upsert（本次无模板可消费，
   持久化让下次兜底可见）；**mock.py:791 后置重载 global 是死代码（渲染已结束无人
   消费），删除而非照抄**。

**落库源与 fallback 的边界（v2/v3 自相矛盾处的最终裁决，实施阻塞级）**：
- `execute_steps_detailed` 返回签名**不变**（三元组 `(bank, writes, out)`）——**没有
  fallback_keys 第四值**：落库桶 writes 只收真实捕获，fallback 结构上进不去
  （step_runner.py:2691/2706 只 update bank），「fallback 不落库」天然成立。
  因此 test_step_timeout.py:122/158、test_post_steps.py:885/1021、
  execute_pre_steps:2758 的三元组拆包**全部不用改**（v3 曾据四元组把它们列为
  必崩，作废）。
- **mock 落库源 = writes 桶（唯一真相）**：`vars_ctx["interface"]` 内存合并用 bank
  （含 fallback），upsert 用 pre_writes/post_writes（真实捕获）——两条路径分工明确，
  不存在「从 bank 滤 fallback」的空操作。
- **None 在持久路径的滤除点定死**：`execute_steps_detailed` 构建 writes 时丢
  （capture_values 零命中给两桶都写 None，step_runner.py:1376-1381——今天的 upsert
  会把 NULL 持久化，一并修）。

**`split_captures` 返回形状（最终裁决）**：二桶改**三桶裸值**
`(bank, interface_writes, global_writes)`——scope 标记由 `execute_steps_detailed`
在组 writes 时打（`{name: {"value": v, "scope": s}}`），split_captures 本身保持裸值。
下游：step_runner.py:2716 内部按三桶组 writes；bank.py:814 `_, proj_values = ...`
改 `_, iface_values, global_values = ...`，**global_values 仍是裸值 dict，
_write_project_vars 的下游 4 处（bank.py:820/823-827、step_runner.py:2711-2723）
形状全不变**。三处字面量：step_runner.py:1386 default `'bank'`→`'interface'` +
两侧比较改 interface/global（**default 漏改 = 缺 scope 的存量规则掉出所有桶 →
模板 200 + 静默 undefined，比报错更坏，配守卫测试**）。

**`upsert_project_writes` 泛化（三 agent 合并结论，19 调用点 0 红形态）**：
签名 `(session, project_id, writes, details=None, *, api_id: int | None = None)`；
scope **随 item 走**（`item.get("scope", "global")`——老调用方不传 scope 即 global，
向后兼容）；WHERE 谓词按 scope 分：interface → `project_id AND api_id == api_id AND
name`，global → `project_id AND api_id IS NULL AND name`（**谓词漏 api 维度 = 接口级
捕获覆盖同名 global 行并把 source 改「自动写入」，本次最隐蔽的数据错误**）；
insert 的 scope 按 item。**三处生产调用点都要补 api_id 关键字参**（v3「一行不改」
作废，与台账对齐）：mock.py:609/788 传 `api_id=result.api.id`（作用域内可见，
:508/523 已在用），bank.py:821 传 `api_id=api_id`（试运行，§5.2）；测试替身
test_post_steps.py:729/741/929 位置参不变（keyword-only 向后兼容）。
泛化后每次 upsert 各自 commit（前置一次、后置一次 = 每阶段一次事务，
§11 的「单事务」表述作废）。

**三个落地裁决（v3.3 补，E2/G2 实证缺口）**：
1. **writes 字典以 name 为键，同名跨 scope 后写覆盖先写**（内存 dict 容不下两行——
  DB 层两行两值只对不同写入路径成立：手动 CRUD 的 global 行 vs 请求写回的
  interface 行；**同一次 writes 桶内同名（同一步两条同名规则分属两 scope，或跨步骤
  累积同名）后写覆盖先写**，与 bank 内存桶语义一致，§3.3 的「两行两值」以此条为准）。
  捕获规则编辑器是否加「同操作内同名不同 scope」校验 = P2，本期不做。
2. **「只写变化值」写在 upsert 内部、两层通用**（判据：值不同 **或** source 还不是
  「自动写入」）；返回值 `skipped` **只有一种原因——值超限**，「值没变所以没写」
  绝不进 skipped list（否则 _write_project_vars 把它报成「因值过大未写回」）。
  副作用记录：跳过未变化写入 → `updated_at` 不刷新 → 数据银行新鲜度列显示旧时间
  ——**这是期望行为**（updated_at 语义 = 值最后变化时间，不是最后被看过的时间）。
3. **None 滤除有三处**（v3.2 只列了两处）：`execute_steps_detailed` 组 writes 时、
   mock.py 内存合并处（步骤 3 的 `if v is not None`）、**`bank.py::_write_project_vars`
   组 writes 时**（它直调 split_captures 不过执行器，漏滤 = 试运行链路照样持久化
   NULL）。

### 5.2 试运行（routers/bank.py::run_operation）

**调用点 × api_id 上下文矩阵**（覆盖全部 4 条实际路径；BankOpDialog 只有 2 个直接
挂载点 ExampleEditor.vue:671 / DataBankDrawer.vue:326，第三个是经 DataBankDrawer
间接；runOperation 生产调用 3 处 ExampleEditor:1031 / DataBankDrawer:669 /
BankOpDialog:1515）：

| 路径 | api_id | 写 interface | 写 global |
|---|---|---|---|
| ExampleEditor ✏️ 弹窗「试运行并写入全局变量」 | 有 | 写（自动） | 勾选才写 |
| ExampleEditor「测试这一步」(:1031) | 有 | 写 | 不写 |
| DataBankDrawer「运行」(:669)（两种挂载见下） | 透传 | 写 | 不写 |
| WorkbenchView(:220-226) 全局入口 | **无** | **不写**（降级预览） | 勾选才写 |

- **硬约束（防误读成两套分支）**：`DataBankDrawer` 新增可选 `apiId?: number|null`
  prop，`onRunOp` **无条件**把 apiId 往下传；ExampleEditor:659 挂载点传
  `:api-id="props.modelValue?.api_id"`，WorkbenchView:220 不传。**不得按挂载点写
  if 分支**（否则 ExampleEditor 里的抽屉运行漏写 interface）。BankOpDialog 新增
  `apiId?: number|null` prop（今天没有，是新增不是透传）。**两个挂载点都要传**
  （v3.2 漏了第二个）：ExampleEditor:659 的 DataBankDrawer **和** ExampleEditor:669
  直挂的 BankOpDialog（矩阵第 1 行「✏️ 弹窗试运行并写入」走的是这个直挂点，
  不传 = spec 自己警告的「ExampleEditor 里的弹窗运行漏写 interface」）。
  `WorkbenchView.vue:670-672` 已有 `selectedApiId`（路由参数）——**不许从那里取**，
  全局入口降级是产品裁决（§5.2 矩阵第 4 行），路由有 apiId 是别的功能在用。
- 请求体 `api_id` **顶层，与 request_ctx 并列**（`OpRunRequest` 定义在
  **routers/bank.py:685**，不是 schemas/bank.py——v3.2 文件路径错）；项目归属校验
  （api 必须属于该项目，否则 404）。
- **写 interface 的 if 条件定死**：`body.api_id is not None` 即写（无需额外开关——
  「带了 api 上下文」等价于「这个捕获有所属接口」）。
- **`_write_project_vars`（bank.py:798-832，v3.2 行号漂移已订正）改造**：签名
  `(session, project_id, op, result, *, api_id=None, write_global=False)`——
  **`write_global` 开关是必须的**（interface 写入与 write_project_vars 解耦：矩阵
  第 2/3 行 write_project_vars=false 也要写 interface）；接口级与 global 写入
  **同一次** `upsert_project_writes(session, project_id, writes, api_id=api_id)`
  调用（scope 随 item 分派）；组 writes 时滤 None（§5.1 裁决 3）；
  返回值 **4 元组** `(interface_written, interface_skipped, written, skipped_vars)`
  （不用 dict——键名与响应字段耦合；**拆桶靠从 `writes` 派生的 `scope_of` 映射**，不靠桶成员判定——2026-10-15 执行期修正：`writes` 以 name 为键、同名跨 scope 时后写覆盖先写，按桶成员判会**把值报进它实际没落的那个桶**（谎报）；且「桶里没写就不许报」，`scope_of` 同时满足这两点。不靠
  skipped 的 scope，因 skipped 不带 scope）。BankOpDialog.vue:1516-1517 与
  `api/bank.ts:95-106` 的 `OperationRunResult`（加两个可选字段，TS 下不加以
  `data.interface_written_vars` 编译错）各加 interface 半句展示分支。
- 响应字段**定名新增**：`interface_written_vars`/`interface_skipped_vars`；原
  `written_vars`/`skipped_vars` 归 global 不变。消费点 api/bank.ts:103-105 +
  BankOpDialog.vue:1516-1517。
- 前端 `runOperation` 签名一次定死（避免 3 个调用点各写各的）：
  `runOperation(projectId, opId, options?: { request_ctx?, write_project_vars?,
  api_id? })`；**`api_id` 为 null/undefined 时都不发这个键**（后端 `body.api_id
  is not None` 才写，两者等价，不发让排障时干净）。
- **闸门最小改动（E2 实证）**：`approveOperationRun`（bankWriteGuard.ts:319）**不
  透传 api_id**——闸门内部（COUNT + 红框）不用它，让 guard 收再吐是 3 调用点 +
  接口 + docstring 白改一圈。三个调用点各自把 api_id 放进 runOperation 的 options：
  BankOpDialog 用 `props.apiId`、DataBankDrawer 用 `props.apiId`、ExampleEditor
  用 `props.modelValue?.api_id`。`bank-write-guard.table-name.test.mts` 两条路线
  都不红。
- **UI 表达（不禁用按钮）**：有 apiId：「不勾 = 写入**当前接口**的接口级变量（立即
  落库）｜勾 = 写项目级」；无 apiId：只渲染 global 半句（**不渲染空的 interface
  区块**——否则用户以为接口变量也没写进去）。禁用会被读成「功能坏了」，而写 global
  始终合法。
- 试运行 `capture` 字段不分 scope（现状全量混装，bank.py:776/968/1034）——三期删快照
  后自然消解，本期记录不改。

### 5.3 预览与 AI 自校验（template_tools.py + ai_assist）

**预览**：
- **`api_id` 加在 `PreviewRequest`/`TryRequest` 顶层（与 project_id 并列）——不是
  `_RequestCtx`**（后端 `_RequestCtx` 是 template_tools.py:65-77 的请求上下文对象，
  里面**没有** project_id；v3.2 命名错位。前端 RequestCtx 类型 api/template.ts:10-18
  保持不动）；前端管道：`previewTemplate`(:110-123)、
  `tryExpression`(:134-149，另有 **VarInput.vue:165 hover 与 FunctionLibrary.vue:274-277
  两个调用方**也要带 api_id——后者今天连 projectId 都没传，一并补)、
  `ExampleEditor.vue:2049-2058`（runPreview）+ ExampleEditor props 加 apiId。
- **`referenced_bank_vars` 改造为按命名空间分组**：返回
  `dict[ns, set[name]]`（ns ∈ {interface, global}）——今天返回扁平 set[str] 且正则
  只匹配 `vars.global.`（capture_cache.py:771）；同名跨 scope 共存后必须知道每个名字
  属于哪个 ns。两条命名空间各自读表：global 查 `api_id IS NULL`，interface 查
  `api_id == ctx.api_id`，都过 coercion。成员闸沿用 `_may_read_snapshots` 同款
  （快照退役后该函数名已失义，随之改名 `_may_read_project_vars`）。
  **落点定死：`routers/template_tools.py` 内部私有函数**（唯一消费者就是 preview
  端点，不新建 services 模块、不搬进已删的 capture_cache.py）。
- 预览即真值；stale/freshness 逻辑整体删除（§4.2）。

**AI 自校验链路（双键契约 + 数据源裁决）**：
链路：`AiAssistDrawer.vue:246`（label）+`:1230 sample_vars` → `api/bank.ts:610` →
`routers/ai_assist.py:108/1045` → `services/ai_assist.py:2200/2356` →
`validate_template:1414` → `_build_validation_context:992-1008` →
`build_default_context(vars=sample_vars)`。
- **契约写死**：`sample_vars` 双键 `{interface: {...}, global: {...}}`——只发 global
  键时 AI 自校验把正确模板判 undefined 然后「修」坏（"教了却 undefined"平台缺陷的
  AI 版）。
- **interface 样例值数据源（C7 裁决）**：`prefillSampleVars`(AiAssistDrawer:823-843)
  改成两次 `listVariables`——global 键拉 `scope=global`，interface 键拉
  `scope=interface&api_id=当前api`（来自接口级变量表）。表里没有（从没跑过）时样例值
  为空 dict——那时真实运行确实 undefined，AI 判 undefined 是**正确**的。
- **前端数据模型要 namespace-aware**：`AiAssistDrawer.vue:865` 的 sampleVars 是扁平
  `Record<name,value>`、`:248` 的 `v-for="v in captureVars" v-model="sampleVars[v]"`
  与 :1215-1216 按名逐行渲染——双键化 = 先把扁平结构改成
  `{interface: Record, global: Record}`，模板消费点 :248 重写为**两个分组的
  while 翻页循环**（接口 Tab 分页语义，与 §6.2 服务端分页一致）；`captureVars`
  prop（:420 定义）随之拆两个名单；**AiAssistDrawer 新增 `apiId` prop**（今天没有，
  interface 样例值按当前 api 拉的入参来源）。否则同名跨 scope 撞值。
- **`services/ai_assist.py:765` system prompt「模板语法速查」第 5 条**是手写字符串
  （`5. 变量：${vars.global.xxx} 数据银行全局变量…`，不经 manual.py）——必须加
  interface 条，否则 AI 永远不知道 `vars.interface` 存在。
- §8 补用例：「interface 样例值参与 AI 校验渲染」。

### 5.4 其余联动

- **bank-usage 正则**（bank.py:541-551）：计数正则 `\$\{vars\.(?:global|bank)\.` 加
  `interface`；排除元组 `("global","bank")` 加 `interface`。不改 = `${vars.interface.X}`
  被计成「名为 interface 的变量的引用」（幽灵计数）、`${vars.bank.X}` 计数归零。
- **api 删除的应用层清理**：`mockapi_schema.sql:3-4` 无 FK、级联靠应用层；
  `cascade.py:22-80` 清理清单没有 BankVariable；apis.py:341 / tree.py:183,252 /
  directories.py:299 / port.py:611 都是裸 delete(Api)。**修正**：cascade.py 补
  `delete(BankVariable).where(api_id.in_(...))` + 审计日志。顺带记录：cascade 今天
  连删项目都不清 BankVariable（已存在孤立行问题），本项目不扩大范围只补 api 级。
- **port.py 不携带 capture_rules**（实证：导出只有 directories/apis/examples，
  port.py:90/185/830；导入只校验 op_id 形态与 timeout_ms）——无改造点。
- **并行会话归属提醒（实施第一步）**：工作区当前有 7 个 .mts 处于 M 状态
  （op-capture-rules/page-style/project-vars/bank-op-http-tabs/function-library-
  snippet/http-body-format/capture-snapshot）+ 未跟踪的 data-bank-drawer-filters/
  code-format/json-pretty/global-vars-source.spec.cjs/test_bank_variable_source.py/
  seed_databank_pagination.py + 未提交迁移 0049/0050——本 spec 的行号是在这个
  快照上数的，实施时先确认这些改动的归属分支（按文件归属派活，见项目 memory），
  合入后 §8 行号会再漂，以代码锚点为准。
- capture_rule 删除 → 变量行保留，UI 标注「无来源规则」。

## 6. 前端影响面

### 6.1 名单修复（§1.1 bug 1 的根因修复）

- `ExampleEditor.vue` `captureVarNames`(943-952) **与 `bankVarSources`(954-959)
  同权做 scope 拆分**：bankVarSources 今天也是不分 scope 全量收集的扁平 Record，
  同名跨 scope 互相覆盖、hover「来源」指错。拆分后：接口级名单只收
  `scope==='interface'`；`scope==='global'` 的规则名不进 interface 名单。
- 11 处传入点中 **8 处自动修正，3 处手工**：① `ExampleEditor.vue:451/512` 的
  `:capture-vars` prop（内容变；TemplateEditor.vue:61-65/:352 的 prop 注释随修 +
  provider 的 bankCaps 槽改名 interfaceCaps）；② `AiAssistDrawer.vue:655`（sample_vars 双键 + 扁平结构
  namespace-aware，§5.3）；③ `VarInput.vue` hover 新增 interface 分支（§1.3 现存
  缺陷），含来源显示。
- `varTokens.ts`：**VarKind 联合新增 `'interface'`/`'interface-missing'` 成员**
  （§1.3 的 CI 红根因是缺成员，不是改名）；`ClassifyCtx.bankVars` 改名
  `interfaceVars`；`shouldRender` 同步。生产消费者只有 VarInput（:21/237/300——
  实证 frontend/scripts 下 0 个 .mts 引用 varTokens，v2「4 个守卫」的说法作废）。
- 三个组件的 prop 随名：`VarInput.vue`/`KvEditor.vue:37/41`/`MatchCondRow.vue:55`
  的 `:bank-vars`→`:interface-vars`、`bankVarSources`→`interfaceVarSources`
  （prop 定义 KvEditor:72-74、MatchCondRow:118-119）。
- **裁决（审计 P1-12）：`vars.global.<名>` 保持无条件判 `global`，不改按表名单判
  missing。** 理由：表名单靠 `loadBankVars` 缓存，而两条失效路径强弱不均
  （ExampleEditor.onBankChanged:1000-1006 会 force 重拉 provider 槽；WorkbenchView:225
  抽屉 changed 只清缓存不重拉槽）——改查表会引入「变量已存在却着 missing」的假红。
  bank/interface 判 missing 保留（它的名单是 capture_rules 静态声明，不依赖缓存失效）。

### 6.2 数据银行「接口变量」Tab 落地

- `api/bank.ts::listInterfaceVariables` stub 换契约 A：
  `GET /bank-variables?scope=interface&api_id=&keyword=&page=`。
- **既有五个读端/查重点必须同步加 scope 过滤**（不加则 §1.1 的 bug 镜像复现）：
  `bank.py:1255` list_variables（**硬契约：不传 scope 默认 global**——ProjectVarsView:465/470、
  AiAssistDrawer:832、DataBankDrawer:528 与 e2e global-vars-source:138 都不传）、
  `bank.py:1318-1324` list_variable_names（补全名册只出 global）、
  `bank.py:1343-1348` create_variable 查重改 `where(project_id, api_id, name)`
  （今天按 project_id+name 会让 global "x" 假 409 挡掉 interface "x"）、
  **create_variable 的 scope↔api_id 一致性校验（bank.py:1355 今天裸
  `**payload.model_dump()`）：`scope='interface'` 必须带 api_id 且 api 属于本项目，
  `scope='global'` 必须 api_id 为空**——不校验则 interface+NULL 行落进
  api_key=0 的同一唯一槽与 global 同名行相撞、或 api_id 绑到别的项目）、
  **`bank.py:561`（bank-usage 变量清单，第四个读端——接口行进表后 used_by_count=0
  的接口变量会混进清单）**、**`template_tools.py:264-282`（预览回退查询，第五个
  读端——两把命名空间各自的查询都要带 api_id/IS NULL 谓词）**。
- **`list_variables` 收到 `scope=interface` 但不带 `api_id` → 400 必须显式传**
  （不定则实现者各自发明：空列表/全部 interface 都是错——接口 Tab 的查询永远带
  api_id，全局调用方永远不传 scope）；`update_variable`（bank.py:1391-1395）补
  **显式同 scope 查重**（今天没有显式查重、全靠 IntegrityError→409 且文案不区分
  api——改造后跨 scope 同名合法，409 文案必须说清是哪个 scope 撞了）。
- **`listBankVarNames` scope 默认值定死为 global**（补全名册只要项目级）；Fetcher
  签名不变 → `bankVarNames.ts` 缓存键（CacheEntry 只有 projectId）不用动、
  `bank-var-names.test.mts` 四条缓存语义守卫**不用改**（显式记录，防实现者自作
  主张改缓存键）。
- **查询架构一次定死（不留中间态）**：契约 A = 服务端筛选 + 分页。
  **事实订正（v3 写错）**：DataBankDrawer 的**全局变量 Tab 今天已经是服务端分页 +
  显式查询**（loadVariables:525-544 带 page/pageSize/keyword/source，:184-186 注释
  明确「不是前端筛」）——**全局 Tab 不动，只改接口变量 Tab**（今天拉全量 + 前端筛，
  reloadInterfaceVars:569-577 无分页器）。接口 Tab 改造 = 服务端分页 + el-pagination +
  显式「查询」按钮 + `data-bank-drawer-filters.test.mts:133-136` 守卫重写（它今天
  硬钉「★接口变量仍前端筛」）；**禁止「拉了服务端分页还留前端筛」**（分页下前端筛
  静默丢数据）。接口筛选下拉的数据源 = 项目 apis 列表（既有端点，无新端点）；
  `listInterfaceVariables`（bank.ts:518-536 stub）落地后与
  `listVariables(scope=interface)` **只保留后者**（契约 A 同形，删 stub 函数）。
- `DataBankDrawer.vue:280-311` 空骨架 → 真实列表：表格列（变量名/值/来源/新鲜度/
  更新时间/接口名——接口列需要 `api_id`+`api_name`，后端 join 带出）、行操作
  （改值/删除）；手动建/改变量开放。
- **schemas 与 update 规则**：`VariableBase`/`VariableRead` 加 `api_id`；
  **`VariableUpdate` 也必须加 `api_id`**（它是独立类不继承 VariableBase，schemas/bank.py
  ——不加则前端 updateVariable(pid, id, {api_id}) 传的字段被 pydantic 静默丢弃，
  「interface 改绑 api_id / global→interface 转换」整条路径**静默失效**）；
  `VariableRead` 与前端 `BankVariable`（bank.ts:108-116）加 `api_id`/`api_name`；
  **`api_name` 的产出路径定死**：`_variable_read`（routers/bank.py:1175-1188，三处
  出口的唯一构造点）签名加可选参 `api_name=None` 显式传入；`list_variables`
  （bank.py:1281-1289）对 interface scope 的查询 `.outerjoin(Api)` 批量带出
  （避免 N+1；VariableRead 的 `from_attributes` 直翻拿不到非列字段）；
  `routers/bank.py:1395` 的盲 setattr update（update_variable 定义在 1374）加约束：
  **允许集合定死**——global→interface 允许（须带合法 api_id）；interface→global
  允许（api_id 置空）；interface 改绑 api_id 允许（校验项目归属 + 唯一冲突 409）；
  改名沿用同 scope 查重。
- `ProjectVarsView` 不动（§2 非目标）。
- **前端类型/签名（四个全漏会落不了地）**：`api/bank.ts:57`（CaptureRule.scope
  `'bank'|'project'`→`'interface'|'global'`）、`:112`（BankVariable.scope
  `'project'`→`'global'`）、`:398-414` VariableListQuery 加 scope/api_id、
  `:422-436` listVariables 透传、`:444-447` listBankVarNames 加 scope 参数
  （补全名册不过滤 = §1.1 bug 反向复现）、`:222-231` runOperation 改 options 签名
  （§5.2）。

### 6.3 BankOpDialog 与 opCaptureRules

- `utils/opCaptureRules.ts` **全量 9 处**（v2 只点了 2 行，按字面改 = 保存/回显全坏）：
  `:53/:57/:62/:98/:116` 五处 `scope?: 'bank'|'project'` 类型联合 + `:71`
  `global: r.scope === 'project'` + `:119` `scope: isProject ? 'project' : 'bank'`
  功能转换 + `:141` 指路正则加 interface + `:149` `ns==='bank'` 分支文案重写
  （今天「它是请求期捕获变量，不写回，别勾全局」在新模型是错的）+ 文件头 docstring
  `:18-20` 与 `:51` 的 scope 说明（「不勾即进 bank」语义变假）。
- 「全局」复选框保留（scope=global）；变量行说明重写：**不勾 = 写「调用它的那个
  接口」的接口级变量（落库）**，勾 = 写项目级。⚠️ **产品语义变化**：今天「不勾 =
  请求期不落库」，新模型**没有「不落库」选项**——spec 显式记录，实现不得按逐字
  替换理解（fallback 只进内存是唯一例外，§3.1）。
- 试运行按钮区按 §5.2 矩阵两版；BankOpDialog.vue:1029-1031/1057-1060 注释随修。

### 6.4 改名完整清单（grep 实测：`vars.bank` = backend 16 行/5 文件 +
frontend 20 行/4 文件；`vars.project` 3 处全在注释；其余按符号列）

- **后端**：`schemas/bank.py:33`（CaptureRule Literal）、`models/bank_variable.py:148`
  （default）+`:5-6/:147` 注释、`services/project_var_writeback.py:133`（insert）+
  `:59-61` 注释、`routers/bank.py:541-551`（usage 正则+排除元组）+**:695/:702/:801**
  （write_project_vars 的 OpenAPI 描述与 docstring 写死「scope=project」）+`:541`
  注释、`routers/mock.py:322`（_HEADER_KNOWN_NS）+
  注释簇 `:283-286/:303/:307-308/:317/:556-558/:605-606/:612`、`template/context.py:143`
  （保证集合）+ docstring `:102-105` + 注释块 `:126-141`、`template/manual.py:156-166`
  （_CONTEXT_ENTRIES 的 `vars.bank.x` 条目——**经 list_functions() 同时喂 AI system
  prompt（ai_assist.py:1391、ai_knowledge.py:166/208）和前端函数面板**，漏改 = AI
  继续教 vars.bank；且其描述「接口级、不落库」语义变假）、`template/errors.py:176`
  （硬编码文案不从 _VARS_ROOTS 派生）+`:50/:160/:179-182`、`routers/template_tools.py`
  （§5.3 覆盖）、`services/capture_cache.py:771`（随 §4.2 删）、
  `services/ai_assist.py:765`（**system prompt 手写变量条，不经 manual.py——P0**）、
  `services/ai_knowledge.py:95-96`（知识条目语义重写）、`services/step_runner.py:2617`
  （漂移 docstring）+`:1385`（split_captures docstring 与 bank_rules/proj_rules 变量名）。
- **前端**：`AiAssistDrawer.vue:246`（label）+`:1230`（sample_vars）+`:865/:1215`
  （扁平结构）、`api/template.ts`（RequestCtx + previewTemplate + tryExpression）、
  `ExampleEditor.vue`（runPreview:2049-2058 + bankVarSources:954-959 + 注释）、
  `utils/opCaptureRules.ts`（§6.3 9 处）、`utils/tplCompletion.ts`（逐个符号：
  VARS_NAMESPACES:55、VarsNamespace:56、NS_DOC:125、BANK_VAR_PREFIX:44、
  sortText:155、buildBankVarSeeds 的 detail 文案:177 + docstring:159-166/41/81-87/
  104/108/113）、`utils/tplCompletionProvider.ts:309-319`（varsMatch.ns 分派）+
  bankCaps 槽改名 + `:306-312` 注释、`api/bank.ts`（§6.2 四个签名+两处 scope 类型）、
  `utils/varTokens.ts:3/33/40-44/48/70`、`TemplateEditor.vue:61-65/:352`、
  `BankOpDialog.vue`（§6.3）、`DataBankDrawer.vue:178-179`（Tab 说明注释）、
  `VarInput.vue`/`KvEditor.vue`/`MatchCondRow.vue` prop 名（§6.1）。
- **e2e**：`frontend/e2e/global-vars-source.spec.cjs` 不涉改名，但 §6.2 重写
  DataBankDrawer 后必须复跑（无人更新风险记录在案）。
- **原型**：`docs/ui-proto/unified-list-pages.html:580` 有 `${vars.project.名}`
  （原型 HTML，非交付物，记录在案不强制改）。

## 7. 错误提示与手册

- `template/errors.py`：`_VARS_ROOTS = ("interface","global")`；`_LEGACY_ROOTS =
  ("bank","project")`；**legacy 文案改为从 `_LEGACY_ROOTS → 新名` 映射表生成**（今天
  :170/:192 是手写公共文案，bank 进去会被指去 global——错方向）；`:176` 硬编码文案改为
  从 _VARS_ROOTS 派生；`:194-200` + `:179-182` 空命名空间归因文案更新（兜底读表后
  「去点试一试」不是唯一原因）。
- interface 变量未定义文案：「本接口从未捕到过它（也未手动建）」。
- `docs/user-manual.md`：v2 列的 6 处（442-450/530-542/715-725/789/1038/1093-1106）
  行号准确；**补 9 处**：`:219`（匹配条件着色契约）、`:1139`（错误文案原文）、`:1149`、
  `:1203`（scope 写回说明——v2 误写 :1205，:1205 实为 vars.global 行）、
  `:1279-1281`（命名对照表）、`:2123`（§8.8 上下文变量三级列表）、
  **`:1202`（捕获规则编辑器「写回」列：`scope=bank，默认：仅本次请求可见，进
  ${vars.bank.变量名}`——与 :1168-1169 是两个位置，v3.2 只点了后者）**、
  **`:1168-1169`（§7.9 后置步骤里 `scope=project`/`scope=bank` 旧语义正面教学——
  纯 vars.bank/vars.project 文本拦不住，forbidden 列表必须同时加
  `scope=bank`/`scope=project`）**；**快照 FAQ 整节（780-800 + 1125-1160）随 §4.2
  退役重写**。
- `test_manual_consistency.py`：`test_manual_forbids_legacy_syntax` forbidden 列表
  加 `vars.bank`/`vars.project`/`scope=bank`/`scope=project`（今天不会自己红：
  §7.2 表格无 vars.* 行、_REQUIRED_CONTEXT_VARS 不含 vars.*）；**`:50-54` 的 `_ctx()`
  vars 样本加 interface 键**（手册教 `${vars.interface.x}` 后用空 interface 命名空间
  渲染会假红）。

## 8. 测试策略

**后端新增/更新**：
- `test_template_vars_namespace.py` 五条：`:201-207`（bank 不是 legacy 的反向承重墙
  重写为 interface 版）、`:188-199`（补 bank→interface 指路）、`:223-232`（空命名空间
  归因更新）、`:61-70`（保证集合补 interface）、**`:311-324`
  test_reload_global_does_not_touch_bank（用 `vars_ctx={"bank":...}` 钉 mock 链路键——
  键改名后这条钉的是生产里不再存在的键，静默失效，必须重写）**。
- scope 迁移测试（存量 JSON 无 bank/project 残留）；`split_captures` 缺 scope 走
  interface 守卫；mock 管线兜底三层各一条（本次 > 上次 > Undefined，含 **None 不击穿
  兜底**一条）；**接口级变量不出现在 vars.global**；同名跨 scope 不互相覆盖
  （upsert 谓词守卫）；fallback 不落库（结构性保证，§5.1）；三个读端
  scope 过滤各一条；bank-usage 计数（interface 计对、bank 归零）；create_variable
  跨 scope 同名可建；update_variable 允许集合四条路径各一条。
- 接口级 upsert：容量超限跳过+可见明细、datetime 本机时区、DB 异常重试/放弃不打断
  响应（结构复用 global 现有）；「只写变化值」判据含 source 转换。
- api 删除应用层清理（cascade）；试运行矩阵四条路径各一条；AI sample_vars 双键
  校验用例；`test_header_var_render.py` 补 `vars.interface` 用例（响应头白名单改名）。
- **唯一约束与迁移（MySQL 为主验收，用户 2026-10-13 裁决：生产即 MySQL，不跑 SQLite 双份）**：
  MySQL create_all 四例（项目级同名唯一、同 api 同名唯一、跨 api 同名允许、并发同名不双插）；
  MySQL 迁移 upgrade/downgrade 端到端实跑（**必须带存量行**）；
  ~~SQLite 侧代码保留但**不作验收依据**（其正确性由 `test_migration_0051.py` 的 SQLite
  用例维持）~~ —— **2026-10-14 订正（执行期实测）**：该口径已随「A 全清」失效，且原文
  自身即自相矛盾（既说「不作验收依据」又说「由那些用例维持正确性」）。实际是：SQLite
  迁移路径（`_sqlite_rebuild`）已从 0051 整段删除，0051/0052 在非 MySQL 方言由
  `_require_mysql()` **显式抛 `RuntimeError`**；`test_migration_0051.py` 现在**不验证**
  SQLite 侧的迁移结果（该文件开头的 docstring 已明说），它唯一碰 SQLite 的用例
  `test_sqlite_is_refused_loudly` 验的是**拒绝**而非结果，且因历史迁移的 SQLite 分支
  同批删净（Task 2c），已改用 `stamp` 而非跑全链。CI 的 MySQL job
  当前 `if: false`（ci.yml:27-32、注释写"R1 接入后删除本行"），故 DoD 靠本地实跑达成，
  命令与结果记录进实施报告。
- **`test_step_timeout.py`（v3 整文件漏列，本版补）**：:155-164 是「fallback 进
  内存桶」的承重墙（`assert bank == {"tk": "fb"}`）——契约句的守卫，改造后必须仍绿
  （实现者若据「fallback 不落库」误删 bank 里的 fallback，这条红）;
  :122/:158/:197 的三元组拆包**不用改**（§5.1 形态已定签名不变）。
- **夹具 churn（实测 7 文件，分项相加 25 处；v2「5 文件 10 处」、v3.2 正文
  「21」/台账「20」三个数字都不对，以本分项清单为准）**：
  `test_post_steps.py`(10：131/158/185/211/288-289/**312**/308/410/628-629/684-690)、
  `test_bank_run_write_project_vars.py`(4：107/151/177/198——「bank 不落库」断言与
  文件名都要改)、`test_bank_variable_names.py`(2)、`test_bank_variable_size.py`(3：
  含 capture_rules JSON:120)、`test_bank_capture_regex.py`(:685 字面量 +
  **:680 二元拆包 `bank, proj = split_captures(...)` 三桶化后 ValueError +
  :689 `assert bank == {"bank_only": "3"}` 必红（无 scope 规则走新 default interface
  后落第二桶）——整条重写**)、`test_bank_variable_source.py`(1 + **:70 `_make_var`
  硬编码 scope="project"——漏改则造出的行走 'project'、新读端按 'global' 过滤查不到，
  197-203/217-223/237-241/260-265 四条用例全红**)、
  `test_bank.py`(:563 字面量 + **:563 二元拆包 + :564 `assert bank == {"uid": 1}`
  必红（uid 改 interface 后落第二桶）** + usage 用例 467-495/509-524/829-830 改写)。
  **Literal 收窄后所有 JSON 夹具会 422**——漏改必红。
  `test_post_steps.py:728/740` 替身位置参签名不变（泛化是 keyword-only）。
  `test_template_library.py:112-113` 注释随修。
  **fixture 辅助函数同批改**（漏改 = 测试静默用错数据）：`test_bank_variable_size.py:74`
  `_make_var` 造行 scope + `:83` `_var_map` 加 scope 谓词（同名跨 scope 两行互相
  覆盖）、`test_bank_variable_source.py:79` `_select_var` 加 scope/api_id 谓词
  （同名跨 scope 时 `scalar_one()` 抛 MultipleResultsFound）。
  **明确不改的（防实现者误改）**：`bank-var-names.test.mts` 四条缓存语义守卫
  （listBankVarNames 默认 global + Fetcher 签名不变 → 缓存键不动，§6.2 已定）；
  `test_post_steps.py:194-203`
  （vars.project 负向用例断言 500 undefined——改造后 project 仍是 legacy 未识别，
  行为不变）。
  `test_template_vars_namespace.py:1-16` 模块 docstring 重写（2026-10-12 旧口径
  「bank/project 合并为 global」与 v3 正面矛盾）。
- **基线纪律（两条）**：① SQLite pytest 既有失败集（当前约 50 条）动手前先记录，
  改造后按失败函数体归因；② **`npx vue-tsc --noEmit` 当前 3 条 error 全在
  varTokens.ts（§1.3）——本次必须一并修掉**，否则 DoD「vue-tsc 干净」永远不成立。

**前端 .mts 守卫（全量 9 个，行号区间为 bank 命中全部）**：
`bank-op-http-tabs.test.mts:88-91` + `capture-targets.test.mts:450-452`
（**v3.2 漏列**：两者都取 BankOpDialog.vue 第一条 grid-template-columns 断言
「档数=表头列数」——§6.3 改试运行按钮区若带来更早的 grid 会同时撞红，且报错
指向错误方向）,
`op-capture-rules.test.mts`(54/63-64/75/81-85/115-133/140-172/330)、
`tpl-completion.test.mts`(12/68-86/152-157/158-172/196)、
`tpl-completion-provider.test.mts`(323-327/341-376/398-399)、
`tpl-vars-completion-wiring.test.mts`(180-224：ns==='bank' 正则 190/195、let bankCaps
200)、`project-vars.test.mts`(226-227)、**`data-bank-drawer-filters.test.mts:131-136`
（服务端分页重写，§6.2）**、**`capture-snapshot.test.mts`（整文件删，§4.2）**。
全部配**变异验证**（删掉被守卫的逻辑必须红）。

## 9. 迁移（alembic **0051**，无兼容窗口）

> **编号（已落地）**：`0050_user_session_version.py`（down_revision=0049）是 head
> 之前的最后一个版本，0051 的 `down_revision="0050"` 已实现并实测。

1. `mockplat_bank_variables` 结构（**仅 MySQL**，§4.1 已定）：
   - **MySQL**：add_column(api_id) → add_column(api_key Computed persisted=True，
     api_id 先声明) → drop 旧唯一约束 → create 新唯一约束 →
     alter_column(scope server_default='global')。**不建 FK**（§4.1 裁决）。
     该序列已在 MySQL 8.0.44 上对**有存量行**的表实跑通过，并经
     `pytest tests/test_migration_0051.py` 端到端验证（upgrade/downgrade 往返，
     含 §9.6 撞车的两条分支）。
   - ~~SQLite：整表重建~~ —— **2026-10-13 执行期裁决：整段删除**。生产即 MySQL
     （DEPLOY.md 的唯一 DB 要求），SQLite 不再是受支持的迁移目标。`_sqlite_rebuild`
     已从 0051 移除，dialect 不是 mysql 时 `_require_mysql()` **显式抛
     RuntimeError**（不静默跳过——静默跳过会让版本号推进到 0051 而结构未改，
     即 schema 漂移）。连带：`tests/test_migrations.py` 里两条跑 SQLite 全链的
     用例**钉在 0050**（最后一个支持 SQLite 的版本）
     （历史记录：原处方是「反射旧表列集 → 建 _new → 搬行 → DROP → RENAME」，
     并需显式重声明反射到的外键；随裁决整段作废，不再适用。）
   - **存量数据无需去重**：api_id 全 NULL → api_key=0 → 新约束与旧约束等价，且旧
     约束已保证同名唯一（省 0014 式去重）。
2. `scope` 列存量回填 `UPDATE ... SET scope='global' WHERE scope='project'`
   （downgrade 反向回填 `IN ('global','interface')` → 'project'——**v3.2 漏了反向，
   留着一个库两种拼写**）。
3. 存量 `capture_rules` JSON：`"scope":"bank"`→`"interface"`、`"project"`→`"global"`
   （逐行 JSON 重写；本地 mockapi.db 是空库无数据可验，记录在案；downgrade 反向）。
4. **0051 不 DROP 快照表**（2026-10-13 执行期裁决）：DDL 与「引用它的代码」必须
   同批进退。0051 若 DROP，而 `cascade.py`（`delete(BankOperationCaptureCache)`）、
   `capture_cache.py`（`record_capture`）、capture-snapshot 端点仍在引用它，则在
   **alembic 建出来的 MySQL 库**上出现破损窗口（删项目 1146 → 500、端点 500、
   record_capture 被吞成静默降级），而 create_all 建的测试库看不出（模型仍在
   metadata 里，表照样被建回来）—— 最危险的一类：DDL 先行、代码滞后。
   **该 DROP 与快照层代码删除一起进 Task 11（新增迁移 0052）**：届时
   `cascade.py:16/63-67` 的清理行、capture-snapshot 端点、
   `tests/test_capture_snapshot.py`(801 行) / `test_capture_snapshot_api.py`、
   以及 `models/__init__.py` 对该模型的导出一并处理。
   （历史快照不恢复，已知损失。）
5. `mockapi_schema.sql`（root 权威那份；两个 .worktrees 副本是并行分支各自处理）
   **已同步**：api_id + `GENERATED ALWAYS AS (COALESCE(api_id,0)) STORED` +
   scope default 'global' + 新唯一约束 `uq_bank_variables_project_api_name`；
   **不建 FK——与模型/迁移一致**（§4.1 裁决）。归属 **Task 2**，执行期已落地
   （整份脚本 52/52 条语句实测可执行，生成列/唯一约束/默认值行为均验证过）。
6. **downgrade 的 interface 行处置（数据决策，定死）**：downgrade 后表不含
   api_id/api_key → 原 interface 行的归属信息丢失，**行保留**（scope 一并回
   'project'），记录为已知损失；实施报告必须写明「downgrade 后接口级变量退化为
   项目级变量」。
   旧二元唯一约束 `(project_id, name)` 比新三元严，**同名跨 scope 必须二选一**，
   规则两条分支（`_drop_legacy_name_collisions`，均只删 interface 行、global 行永不删）：
   - **① 同组有 global 行** → 只留 global 行，该组 interface 行整删；
   - **② 同组没有 global 行** → 留 **id 最小的 interface 行**（退化为 project 行），
     其余删。
   两条分支都有 MySQL 用例覆盖（`tests/test_migration_0051.py`：'a' 走 ①、'c' 走 ②、
   'b' 只走 global 行不触发任一分支）。
7. downgrade 可逆（上述反向全集：scope 回填、capture_rules JSON 反向、结构回退
   ——`drop_column` + 唯一约束换回，MySQL 实测可逆）；前后端同版本发布；alembic
   手动执行纪律不变。

## 10. 分期实施

- **一期「止血」**：scope 改名（schemas Literal + 三处 project 字面量 + context 保证
  集合 + ORM __table_args__）+ 结构迁移；名单修复（§6.1 全部，含 bankVarSources、
  VarInput hover、varTokens VarKind 补成员=修 CI 红）；兜底链路 + interface upsert
  （§5.1 全部，writes 桶只收真实捕获、合并查询、upsert 谓词、三处 api_id 关键字参）；
  bank-usage 正则；守卫测试。**联想错/回显错/vue-tsc 红在此期结束即修复。**
  **AI 双键的前置件同批进一期**（v3.2 分期倒置的订正：双键契约依赖的
  `api/bank.ts` listVariables(scope/api_id) 透传 + AiAssistDrawer 的 apiId prop
  原本排在二期，会把一期结束时的 AI 自校验留成半成品——正是 spec 自己命名的
  「教了却 undefined」AI 版。接口 Tab 的 UI 可以二期，数据管道必须一期）。
- **二期「管理面」**：接口变量 Tab 落地（§6.2 全部，含服务端分页改造与六签名）；
  BankOpDialog/DataBankDrawer apiId prop + 试运行矩阵（§5.2/§6.3）；预览改读表
  （§5.3，referenced 拆 ns + tryExpression 两调用方）。
- **三期「收尾」**：capture_cache 整体退役（§4.2 全爆炸半径，含 test.mts 与
  README 计数）；legacy 指路删除；手册全量口径（§7）；试运行 capture 字段随消解。
- **依赖序**：兜底读表 → Tab 落地 → capture_cache 删。每期独立 commit + 复跑验证。

## 11. 风险

- **generated column 双库**：ORM 层已实证可行（§4.1），但**SQLite 迁移必须整表
  重建**（ALTER ADD STORED 只空表可行、batch 拷贝 generated 列被拒——v3.3 实证
  推翻旧处方）；项目无 generated column 先例，实现第一步在**有存量行**的临时库
  实跑双库（空库通过=没验）。
- **CI 无 MySQL 覆盖**：ci.yml:27-32 的 MySQL job `if: false`（R1 规划才接入），
  双库 DoD 靠本地实跑（现按用户裁决收敛为 **MySQL 单库**验收）。
- **best-effort 吞异常放大静默失败**：upsert 的 DB 异常只记 warning——任何约束类
  失误表现为「已写入但没进去」，测试必须覆盖写入后**回读验证**，不能只测不报错。
- **热路径写压力**：每次 mock 请求多 N 次 select 比对；每阶段一次 commit（前置/
  后置各一次，非单事务）。
- **用户面硬切的遗漏面**：§6.4 全量清单（backend 16 行/5 文件 + frontend 20 行/
  4 文件 + 手册 14 处 + manual.py 与 ai_assist.py:765 双消费者 + opCaptureRules 9 处
  + api/bank.ts 四签名）必须逐项核对；漏一处 = 一个「教了却 undefined」平台缺陷。
- **兜底语义的隐蔽性**：请求没捕到却渲染出旧值；fallback 与兜底不可区分（§3.1 已知
  限制）；可见性依赖 interface 未定义文案 + steps_detail。
- **api 删除清理：唯一路径 = 应用层**（2026-10-13 裁决后 FK 已去）。`cascade.py`
  必须补 `delete(BankVariable)`（删 api → 该 api 的 interface 行；删项目 → 该项目
  全部行），且**必须有测试**——这条从"双路径之一"升级为"唯一防线"，空头支票
  即数据完整性缺陷（reviewer 实测：现 `cascade.py` 全 79 行无任何 BankVariable
  删除，而迁移 docstring 曾声称它负责）。
- **并行会话基线漂移**：工作区 7 个 M 状态 .mts + 未提交迁移 0049/0050 + 若干未跟踪
  文件（§5.4 提醒）——§8 行号以代码锚点为准，合入后重新核对。

## 12. 验收（DoD）

- **MySQL** 迁移 upgrade/downgrade 端到端实跑通过（命令与结果记录；**必须有存量行数据**——
  空库通过不算，§4.1 实证教训：spec 的旧处方正是死在空库验证上）；MySQL create_all
  唯一约束四例全过；写入后回读验证（非只测不报错）。
- 兜底三层优先级（含 None 不击穿）、fallback 不落库、_load_global_vars 过滤、
  upsert 谓词、三读端过滤、CASCADE 均有测试；test_template_vars_namespace 五条
  更新后绿。
- 9 个 .mts 守卫全部更新/删除 + 变异验证红→绿；opCaptureRules 9 处双向转换
  守卫绿；VariableBase.scope 默认 'global' 有守卫测试钉住。
- 手册 14 处 + manual.py + ai_assist.py:765 + forbidden 四模式 + _ctx() interface
  样本更新且 test_manual_consistency 绿；**vue-tsc 3 条既有 error 消除** + build
  干净。
- 分期三期各自独立 commit，每期复跑 pytest 基线归因。

## 附：审计处置台账（v1 → v3）

| 来源 | 编号 | 处置 |
|---|---|---|
| C | P0 表名 | §4.2/§9 改 mockplat_bank_operation_capture_cache |
| C/A/B/D/F | P0 接口行污染 global（mock/upsert/列表/预览） | §4.1/§5.1/§5.3/§6.2 |
| A | P0 split_captures default | §5.1 三处字面量 + 守卫 |
| B | P0 schemas Literal + 三处 project | §4.1 |
| B | P0 bank-usage 正则 | §5.4 |
| B | P0 referenced 不带 ns | §5.3 返回 dict[ns,set] |
| B | P0 AI sample_vars | §5.3 双键 + interface 数据源裁决 |
| C | P0 漏删端点/测试崩 | §4.2 全爆炸半径 |
| D | **B1 fallback 不落库不可落地（spec 自相矛盾）** | §3.1/§5.1 结构性保证（writes 桶只收真实捕获，无 fallback_keys 契约，签名不变） |
| D | B2 split_captures 返回形状 | §5.1 三桶裸值 + execute_steps_detailed 组 writes 时打 scope |
| D | C7 interface 样例值无数据源 | §5.3 拉接口级变量表 |
| D | 快照退役漏 3 块（test.mts/filters 守卫/schema 族） | §4.2/§6.2/§8 |
| D | 服务端分页不留中间态 | §6.2 查询架构定死 |
| D | 手册 :1168-1169 + forbidden 加 scope | §7 |
| D | 四条硬契约（list 默认 global/runOperation 签名/prop/update 允许集合） | §5.2/§6.2 |
| D | 禁止显式写 api_key 不变量 | §4.1 |
| E | None 击穿兜底 | §3.1 捕到非空 |
| E | upsert 泛化 19 点 0 红形态 + 判据含 source | §5.1（订正：mock 两调用点加 api_id 关键字参，非「一行不改」） |
| G/H | **v3 修订次生：upsert 源自相矛盾 / fallback_keys 跨 step 误滤 / 6 类拆包必崩** | §5.1 最终形态（签名不变，全部消解） |
| G/H | **P0 VariableUpdate 缺 api_id（改绑静默失效）/ 第 4/5 读端 / test_step_timeout 漏列 / bank.py:559-607 错引用 / 全局 Tab 已分页事实错误 / OpenAPI 三处 / opCaptureRules 9 处** | §6.2/§6.3/§6.4/§8 逐项订正 |
| H | fallback 四类语义 / 缓存键 / 合并查询 / 全量读无 limit | §3.1/§5.1/§6.2 定死或记录 |
| E | 死代码/单事务/fallback 覆盖 | §5.1/§11 |
| E | 矩阵误读防护 + BankOpDialog 无 prop | §5.2 硬约束 |
| E | 迁移三补（alter_column guard/SQLite batch/FK 口径） | §4.1/§9 |
| F | **P0 capture-snapshot.test.mts 漏删（CI 红）** | §4.2/§8 |
| F | **P0 opCaptureRules 9 处（保存/回显全坏）** | §6.3 重写 |
| F | **P0 api/bank.ts 四签名（Tab 落不了地）** | §6.2 |
| F | **P0 ai_assist.py:765 手写 prompt** | §6.4 |
| F | **P0 varTokens VarKind 缺成员（vue-tsc 今天红）** | §1.3/§6.1/§8 |
| F | bankVarSources scope 拆分 / sampleVars 扁平结构 | §6.1/§5.3 |
| F | tryExpression 两调用方 / README 计数 / 手册 :1203 | §5.3/§4.2/§7 |
| F | test_manual_consistency _ctx() / 夹具 7 文件 20 处 | §7/§8 |
| A/B/C | P2（capture 混装、注释漂移、port 不携带、ui-proto） | §5.2/§6.4/记录在案 |
| 五轮 G2 | **D1 迁移号 0050 撞车** | §9 改 0051 + 归属确认提醒 |
| 五轮 E2 | **迁移三 P0：STORED 只空表可行/batch 被拒/fresh 库无约束** | §4.1/§9 SQLite 整表重建 |
| 五轮 G2 | **C1 ORM __table_args__ 不在锚点（= 最危险静默失败路径）** | §4.1 模型同步 + create_all 唯一真源口径 |
| 五轮 G2 | **C2 VariableBase.scope 默认未定死** | §4.1 定 'global' + 守卫测试 |
| 五轮 G2/H2 | **B1 §5.1「一行不改」与台账矛盾（mock 热路径）** | §5.1 三处补 api_id |
| 五轮 G2 | **B3 一期/二期倒置（AI 双键缺前置件）** | §10 数据管道进一期 |
| 五轮 E2 | writes 同名跨 scope / 只写变化值三态 / None 第三处 / write_global / 669 挂载点 / approval 最小改动 | §5.1/§5.2 裁决 |
| 五轮 G2/H2 | create_variable 校验 / api_name 产出 / scope=interface 400 / update 查重 / 两个 .mts / source:70 / post_steps:312 / 死代码 / 并行会话 | §6.2/§8/§4.2/§5.4 |
| 五轮 G2 | D5 coercion 行为变更 / D6 updated_at / _RequestCtx 命名 / referenced 落点 / OpRunRequest 位置 | §4.1/§5.3 记录或订正 |
