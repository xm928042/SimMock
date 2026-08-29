# 数据银行 + AI 助手 · 多 Agent 测试评审报告（第一轮）

- 日期：2026-08-30
- 评审方式：4 角色并行（产品工程师/UI 交互设计师/需求分析师/测试工程师）+ 首席质疑综合，全部 SuperPower 6.0 实证守则
- 开销：5 Agent / 488,659 token / 205 工具调用 / 约 60 分钟
- 结论：38 条 issue 提出，**0 条被推翻**，两处实测比原报告更严重（版本注释绕过闸门、Vue 转义写法失效 8 处）
- 状态：**本报告全部 quick wins 与 P1/P2/P3 热修已于当日落地**（见 git 提交记录），第二轮质疑评审随后进行

## 执行摘要

四角色评审共提出 38 条 issue。综合者对全部 8 条 P1 与关键 P2 逐条亲自验证：4 项做了运行级实测（JSON 解析逃逸、只读闸门、Vue 模板编译、全量测试基线复跑 319 passed/2 skipped），其余做代码级核对。结论：零条断言被推翻，且有两处实测比原报告更严重——(1) 只读闸门不仅放行 INTO OUTFILE/DUMPFILE，实测 /*!50000 DROP TABLE users*/ SELECT 1 这类版本注释夹带写语句也整体绕过；(2) React JSX 转义写法失效不止前端组件 2 处，docs/user-manual.md 7.9 节还有 6 处，且守卫测试 RENDER_CASES 是硬编码用例、未覆盖 7.9 新增示例，未能拦截。整体判断：架构与核心机制方向正确（AI 生成-本地试运行-失败回喂闭环、凭据 Fernet 加密不回显、CC-switch 式激活、跨项目 NOT_FOUND 防探测均有测试守卫），但「测试全绿」掩盖了 4 条实测可复现的 500/越权路径（IDOR、JSON 解析 500、闸门放行写文件、AIConfig 双 active 500）——测试呈「主路径强、边界与网络层弱」的结构性缺口：_call_llm/test_connectivity 约 150 行网络代码零覆盖（所有测试 monkeypatch 绕过），两条最有价值的 e2e 被 MySQL-only skip 绑架，SQLite 日常基线对 pre_steps 注入渲染与 SQL 回喂闭环零覆盖。建议优先级：P1 的 IDOR 归属校验与两条解析/闸门热修复先行（均可当日完成并红绿验证），数据源删除语义需产品裁决后落迁移 0014，测试基建三件套（MockTransport/respx、e2e 拆链路层+真实层、coverage 门禁）并行推进。

## 已验证问题（32 条）

### 1. [P1] AI 会话消息读取/删除端点无项目归属校验（IDOR），任何登录用户可跨项目读取/删除他人会话
- 证据：backend/app/routers/ai_assist.py:433-462 get_ai_conversation_messages 与 465-479 delete_ai_conversation 只按 conversation_id 查询，436 行声明的 user 参数在函数体未使用；对比同文件 _load_history（337-364）对 assist 路径有 AIConversation.project_id == project_id 校验且有测试（test_ai_assist.py:619），两端点既无校验也无对抗测试（现有 605 行用例是主人自查）。登录用户可用自增 id 枚举读取/删除任意项目会话（含用户意图、生成模板、sample_output）。
- 来源：product-engineer + qa-testing | 验证：双角色独立发现，我亲自读代码确认（user 参数未使用、查询无归属条件、与 _load_history 标准不一致）。评审声称的 pytest 运行时复现未由我重跑，但静态证据链完整；修复时应按 QA 给出的用例设计走红-绿验证落实运行时证据。

### 2. [P1] React JSX 转义写法在 Vue/手册中共 8 处失效，页面与文档原样显示垃圾字符（实测复现）
- 证据：DataBankDrawer.vue:53「模板用 ${'${'}vars.bank.变量名} 取值」与 ExampleEditor.vue:222「模板里用 ${'{'}vars.bank.变量名{'}'} 引用」。我用 @vue/compiler-core baseParse 实测：两处均解析为单个纯 TEXT 节点，渲染输出原样是 ${'${'}vars.bank.变量名 与 ${'{'}vars.bank.变量名{'}'} 垃圾字符。扩展发现：docs/user-manual.md 7.9 节另有 6 处同样写法（532/534/535/556/561/562 行），markdown 渲染同样原样显示；且 test_manual_consistency.py 的 RENDER_CASES 是硬编码用例、未覆盖 7.9 新增示例，守卫失效。这两处组件位置恰是数据银行核心概念的首次教学
- 来源：ui-designer（孤证，综合者实测确认并扩展影响面至手册 6 处） | 验证：运行级实测（Vue 编译器 + grep -F 全文扫描）确认，且影响面比原报告大（2 处组件 + 6 处手册）；手册守卫测试的提取机制与实际内容脱节是新增发现。

### 3. [P1] 捕获规则变量名 placeholder 教用户输入「bank.xxx」，与后端纯标识符校验直接冲突，照提示输入必然保存失败
- 证据：DataBankDrawer.vue:248 placeholder 为「变量名（bank.xxx）」；backend/app/schemas/bank.py CaptureRule var 的 pattern 为 ^[a-zA-Z_][a-zA-Z0-9_]*$，services/step_runner.py:81 同规则——输入 bank.token 保存即 400。bank. 前缀是 mock.py:269-280 执行期注入的命名空间，不该由用户输入。附加确认：AI capture_suggestions 的 var 由模型生成且 _extract_sql_payload（services/ai_assist.py:255-259）不做格式校验，前端 364 行「应用」直接 push 进 captureRules，AI 建议非法 var 名时保存必 400。
- 来源：ui-designer（孤证，综合者代码级确认） | 验证：代码级三处交叉验证成立（placeholder 文案、双端校验正则、AI 建议无校验的放大链）。未运行 UI 复现，但输入路径与 400 逻辑确定。

### 4. [P1] 实时预览对 ${vars.bank.*} 必报「变量未定义」，预览链路与前置步骤执行链路断层且无解释
- 证据：backend/app/routers/template_tools.py PreviewRequest（61-65 行）仅 template/mode/request，无 vars 字段；app/template/context.py:113 vars 缺省为 {}；app/template/sandbox.py:47 使用 StrictUndefined。前置步骤只在 mock 链路（mock.py:278-284）执行，ExampleEditor 实时预览对 ${vars.bank.*} 必抛 undefined_variable 且无任何 UI 解释，手册 7.9 也未说明。
- 来源：ui-designer（孤证，综合者代码级确认） | 验证：三个代码点亲自核对成立（schema 无 vars、缺省空、StrictUndefined）。 StrictUndefined 下未定义变量抛错是 Jinja2 确定行为，未再运行复现。

### 5. [P1] AI 生成最长 5 分钟期间可切换/删除会话，响应回来后消息错挂到别的会话（竞态）
- 证据：AiAssistDrawer.vue 模板中 generating 仅用于生成按钮（106 行 :loading/:disabled），会话下拉 @change（34 行）、新建/删除会话按钮（36-39 行）均无 :disabled="generating" 保护；onGenerate（265-323 行）响应回来后无条件 push 到当前 messages 并把 conversationId 覆盖为 data.conversation_id（317-319 行有 if 判断但发起新会话时 conversationId=0 必然触发覆盖）。前端超时 AI_TIMEOUT_MS=5 分钟（bank.ts:146 实证），窗口极长；期间删除当前会话还会让 conversationId 指向已删除会话。
- 来源：ui-designer（孤证，综合者代码级确认） | 验证：代码级确认（generating 无守卫、超时值、push/覆盖链）。评审表述「317-319 无条件覆盖」与实际「有 if 但等价生效」略有出入，不影响结论。

### 6. [P1] _call_llm / test_connectivity 等网络层函数整体零覆盖（所有测试 monkeypatch 绕过），约 150 行生产代码无任何执行证据
- 证据：grep tests/ 全目录：_call_llm、_chat_url_candidates、_models_url_candidates、test_connectivity、_extract_template_payload、_extract_sql_payload、_upstream_detail 仅在 monkeypatch.setattr(ai_mod, "_call_llm", fake_llm) 中出现（7 处），真实函数体零执行。候选回退（services/ai_assist.py:424-443）、200 响应缺 choices 转 400（505-508）、404/401 提示文案（511-514）、fence 容忍与兜底截取（178-188、243-260）、test_connectivity 七个分支（521-592）全为盲区。test_connectivity 是用
- 来源：qa-testing | 验证：grep 实证零覆盖断言成立（QA 报的两条 _call_llm 与 test_connectivity 缺口同源——缺 HTTP mock 基建——故合并为一条）。venv 无 respx/coverage（实测 ModuleNotFoundError）。

### 7. [P1] 两条最有价值的端到端用例被 MySQL-only skip 绑架，SQLite 日常基线对核心链路 0 覆盖（实测复跑确认）
- 证据：test_bank.py:212-215 与 test_ai_assist.py:460-463 的 skipif(engine.dialect.name != "mysql")，全库 grep 仅此两处 skipif。我复跑全量 SQLite 基线：319 passed, 2 skipped（99.5s，exit 0）——与 digest 声明一致，且 2 个 skip 恰是这两条。即日常 SQLite 基线对「pre_steps 注入 ${vars.bank.*} 渲染」（数据银行核心承诺）与「只读闸门拒绝写 SQL → 回喂 → SELECT 通过」的链路编排 0 覆盖；_fetch_schema_digest 的 information_schema SQL（MySQL 专用）连带阻塞 generate_sql 闭环在 SQLite 测试。
- 来源：qa-testing | 验证：运行级实测：全量测试复跑结果与 QA 推断完全一致（skip 恰为这两条）。QA 提出的「链路层 monkeypatch + 真实层保留」拆层方案可行（run_db_query 可 patch）。

### 8. [P2] AI 输出 JSON 解析兜底路径 JSONDecodeError 逃逸，用户直接看到 500 而非按设计回喂重试（实测复现）
- 证据：实测运行验证：模型输出 '{"sql": "SELECT 1"} 以上是我的回答...}' 时，_extract_template_payload（services/ai_assist.py:188 兜底 json.loads 无 try）与 _extract_sql_payload（251 行唯一一处裸 json.loads）均抛 JSONDecodeError（非 AppError），穿透 assist()/generate_sql() 的 except AppError 回喂分支（660-668、347-355），最终走 errors.py _catch_unhandled 返回 500「服务器内部错误」。而 docstring 与回喂文案的设计意图是可回喂的非致命错误——LLM 在 JSON 后带尾巴是高频真实场景。
- 来源：product-engineer | 验证：运行级实测复现成功（两个函数均抛 JSONDecodeError、is AppError: False）。原报告「_extract_sql_payload 首个 json.loads」表述不精确（该函数无首个 try 包裹的 loads，仅 251 行一处），缺陷本质不变。

### 9. [P2] 只读闸门放行 INTO OUTFILE/DUMPFILE，实测版本注释还可夹带写语句整体绕过；另有 4 类假阳性（实测复现）
- 证据：实测运行验证：SELECT 'pwned' INTO OUTFILE '/tmp/x.txt' 与 INTO DUMPFILE 均通过 validate_readonly_sql（_SQL_FORBIDDEN_RE 无 INTO，只查 SELECT 开头/写关键字/分号）；且实测发现更严重的绕过：/*!50000 DROP TABLE users*/ SELECT 1 也整体通过（47 行注释剥离使版本注释内写语句免检，MySQL 对版本注释内语句会执行）。假阳性 4 类全部实测确认：字符串含分号 WHERE name = 'a;b'、WITH CTE、反引号列名 `drop`、SELECT 1 # DROP 均被误拒。正则无法理解 SQL 语法结构，假阴/假阳性同源。
- 来源：product-engineer | 验证：运行级实测全部复现，且「版本注释夹带 DROP 绕过」是我实测新发现（原报告只提到免检未给出具体 payload）。实际写文件危害取决于数据源账号 FILE 权限与 secure_file_priv，属环境依赖。

### 10. [P2] 数据库事务跨越 LLM 长调用占用连接池（pool_size=5），并发可拖垮全站接口
- 证据：backend/app/routers/ai_assist.py:507-540 template_assist / 562-595 sql_assist：_load_history 的 select 自动开启事务后调用 assist()/generate_sql()（内部最多 5 轮 LLM，每轮 timeout_s 上限 300s 且逐个试探候选 URL，_call_llm 481-518），直到 _append_messages 才 commit；db.py 实证 pool_size=5 + max_overflow=10（仅 MySQL）。前端 AI_TIMEOUT_MS=5 分钟小于后端最坏时长，用户超时重试进一步叠加占用。
- 来源：product-engineer | 验证：代码级确认（事务生命周期、池参数、5 轮×300s×多候选的最坏时长链）。「15 个并发耗尽池」为推算值未压测复现，但机制成立；expire_on_commit=False 已设置，评审给出的「commit 后再开新事务写会话」方案可行。

### 11. [P2] 删数据源级联物理删除引用它的操作资产，前端文案称「失效」实为静默删除，相关 mock 全部 500
- 证据：models/bank_operation.py datasource_id 声明 ForeignKey ondelete=CASCADE，迁移 0011 同；bank.py:132-138 delete_datasource 直接删无引用检查。前端 DataBankDrawer.vue:491 确认文案写「引用它的查询操作也会失效」——实际操作资产（含 capture_rules/http 配置）物理消失；悬空 op_id 使对应 mock 请求全部 500 pre_steps_failed（mock.py:283-284 + step_runner.py:201-204「引用的数据源不存在」）。create/update 端点专门校验数据源存在性（bank.py:214-215、239-240），删除行为与设计在意引用完整性的姿态矛盾。
- 来源：product-engineer + requirements-analyst | 验证：双角色一致 + 代码级确认（FK 声明、删除无检查、文案、500 链）。评审声称的删除后查询复现未由我重跑，但 InnoDB CASCADE 行为确定。修复需产品裁决（RESTRICT vs SET NULL）。

### 12. [P2] pre_steps_failed 错误体向匿名 mock 调用方泄露内部细节（host:port/SQL 片段/目标 URL）
- 证据：mock.py:334-341 error_payload 把 pre_steps_error.message 原文返回给匿名调用方（mock_entry 119-129 无认证依赖）；step_runner.py:132-135 连接错误含异常原文（含 host:port）、149-150 行含 SQL 片段、177-178 行含目标 URL。对照同函数 320 行渲染失败分支刻意「不回显原始模板，避免泄露内部表达式」——同一函数内安全姿态不一致。
- 来源：requirements-analyst | 验证：代码级确认（泄露链与对比分支）。错误文案确含异常原文，host 端口是否出现取决于 pymysql/aiomysql 异常内容，方向成立。修复成本极低（通用文案+日志详情）。

### 13. [P2] 历史会话回看时「应用到模板编辑器/应用并试一试」按钮恒禁用（render_ok 未落库 content）
- 证据：ai_assist.py:367-400 _append_messages 落库的 assistant content JSON 仅含 template/explain/syntax_notes，render_ok 在 meta；前端 AiAssistDrawer.vue parseAssistant 只读 content 的 obj.render_ok 得 undefined，71/73 行 :disabled="!m.parsed?.render_ok" 恒为禁用。实时消息因前端自行拼 render_ok 不受影响，仅历史回看受损——「找回上次生成的模板直接用」路径断裂。
- 来源：requirements-analyst | 验证：代码级确认（落库字段与前端读取字段不匹配），评审自标 CONFIRMED 与我核对一致。修复两行（后端加字段 + 前端 fallback 到 m.meta.render_ok）。

### 14. [P2] current_ai_config 端点不校验项目成员资格，与 ai_status 权限不一致（租户间配置探测面）
- 证据：routers/ai_assist.py:305-329 project_id 为裸 query 参数且仅 UserDep；同文件 482-485 ai_status 端点对同样信息用 require_member（ProjectDep）。任一登录用户传其他项目 project_id 即可探测其 AI 配置存在性/供应商/模型名/base_url。
- 来源：requirements-analyst | 验证：代码级确认（裸参数 + 权限双标）。与 test-connectivity 缺 _can_manage（P3 条目）同属权限校验不一致家族，可一批修。

### 15. [P2] example.pre_steps 数量无上限，单个公开 mock 请求可放大为长时串行外部调用
- 证据：schemas/example.py:19/76/99 pre_steps 为 list[dict[str, Any]] | None，无长度/去重/元素结构校验（迁移 0011 仅 add_column pre_steps JSON）；mock.py:73-116 逐元素 select + 串行 await，db_query/http_request 各最多 30s（timeout_ms 上限 30000）；mock_entry 公开无认证。100 个 op_id 理论上单请求可放大约 50 分钟外部调用，期间主库事务与连接被持续占用。
- 来源：product-engineer | 验证：代码级确认（schema 无上限、串行执行、公开端点）。「50 分钟」为理论上限推算未实测，机制成立。schema 校验 + 后端防御纵深双改即可。

### 16. [P2] AI 请求 payload 无长度约束（超长 intent 直通 prompt），AI 输出防御路径无对抗测试
- 证据：TemplateAssistRequest/SqlAssistRequest 的 intent 只有 min_length=1（ai_assist.py:81、544），百万字符 intent 直通 prompt 构造与 user 消息落库（user 截 8000 但 prompt 不截）；template 截断 [:20000]（service ai_assist.py:194）、fence 容忍（178-188）、缺字段 400（189-191）、syntax_notes 截 8 条（197-199）、validate_template text 分支（415-417）均无测试。
- 来源：qa-testing | 验证：代码级确认（schema 字段约束、截断逻辑存在但零测试）。「测试先红（超长 intent 当前 200）再改代码」的 TDD 建议可落地。

### 17. [P2] pre_steps 失败分支五条路径未测；AIUpstreamError 429/网络分支及回喂循环未测
- 证据：test_bank.py:283-292 仅覆盖「op 不存在 → 500 pre_steps_failed」；未覆盖（routers/mock.py:83-87、102-106 + step_runner.py:128-135、201-204）：step 非 dict/缺 op_id、db_query 缺数据源、数据源被删、真实连接失败（host 指向 127.0.0.1:1 即可在 SQLite 环境测异常转译）、pre_steps_error 优先于 render_failed 的出口顺序。且 AIUpstreamError 的 429 与 status=0 分支无测试（test_ai_assist.py:512-521 只测 401/404/503），retryable 上游错误的回喂 continue 循环（646-657）未测——现有 test_assist_stops_imm
- 来源：qa-testing | 验证：代码级确认（测试文件仅一条 pre_steps 失败用例、upstream 测试只有三态）。两条测试缺口合并为一条（同属「失败分支矩阵」），QA 给出的用例设计均可 SQLite 落地。

### 18. [P2] 响应头不支持模板渲染，${vars.bank.*} 只能用于响应体，与产品定位「其他地方引用」存在真实缺口
- 证据：mock.py:230-237 final_headers 仅 str(v) 拼接，全文无 headers 渲染调用；产品定位第 2 条说捕获变量「在模板/其他地方引用」。典型场景 Authorization: Bearer ${vars.bank.token} 会原样输出字面量。
- 来源：requirements-analyst | 验证：代码级确认。修复方向需产品拍板（MVP 先手册明示边界 vs 实现 headers 渲染），属需求缺口而非实现 bug。

### 19. [P2] 「应用并试一试」不自动发送，未保存时点测试发送验证的是旧模板
- 证据：ExampleEditor.vue:495-503 onAiApply 仅 onResponseBodyChange + tryVisible=true；TryRunner onSend 直接请求 mock 端点（执行已保存 example），无 isDirty 拦截；「记得保存」提示只在 AI 抽屉与 ElMessage 里，TryRunner 侧无防呆。
- 来源：requirements-analyst | 验证：代码级确认（onAiApply 行为 + TryRunner 无 dirty 检查）。闭环成立但半自动，修复方案（自动保存 or isDirty 确认弹窗）需小幅产品决策。

### 20. [P2] 数据银行编辑对话框无脏数据关闭保护，默认点遮罩即关闭丢失表单
- 证据：DataBankDrawer.vue 5 个 el-dialog（159/196/275/293/331 行，含 680px 的操作编辑多字段对话框）grep 确认均无 close-on-click-modal 与 before-close；对照 ExampleEditor 自身有 isDirty + beforeunload 保护，抽屉内编辑反而裸奔。
- 来源：ui-designer | 验证：grep 实证零命中两个防护属性。一行属性级修复（统一 close-on-click-modal=false），未保存脏检查可后续加。

### 21. [P2] 前置步骤无法调整顺序，且新增步骤默认悄悄选中第一个操作
- 证据：ExampleEditor.vue:486-489 addPreStep push({ op_id: bankOps.value[0]?.id ?? 0 }) 默认选中列表第一个操作；行内仅 op_id 下拉 + 移除，无上移/下移。后端按数组顺序执行（mock.py:280），前置步骤常有依赖顺序，错序只能靠试一试发现。
- 来源：ui-designer | 验证：代码级确认（默认值落库 + 无排序控件）。op_id 置 null + placeholder 强制显式选择是低成本防呆。

### 22. [P2] 四张资产表无加载态，加载中与真实空态都显示「暂无数据」，新用户易误判
- 证据：DataBankDrawer.vue:436-456 reload() 无 loading ref，打开瞬间四张表渲染 el-table 默认「暂无数据」；四个 Tab 空表格无引导按钮或三步引导（对照：前置步骤卡有空态文案）。
- 来源：ui-designer | 验证：代码级确认（reload 直接 await 无 loading）。v-loading + #empty 插槽是标准修法。

### 23. [P2] AI 未启用时只有文字指路，无「去配置」直达按钮
- 证据：AiAssistDrawer.vue:17-19 未启用 banner 仅文字 description；DataBankDrawer.vue:331-334 AI 生成 SQL 对话框同样只提示「请先到 AI 配置 Tab」。实际需 4 步导航（关抽屉 → 更多 → 数据银行 → AI 配置 Tab）。
- 来源：ui-designer | 验证：代码级确认（banner 无按钮）。需给 DataBankDrawer 增加初始 tab prop，工作量 S。

### 24. [P3] AIConfig 无 (scope, is_active) 唯一约束兜底，双 active 一旦出现所有 AI 功能 500 且无自愈
- 证据：models/ai_config.py 无 (scope, is_active) 唯一约束（迁移 0012 同）；resolve_ai_settings（services/ai_assist.py:69、84）用 scalar_one_or_none——双 active 时抛 sqlalchemy.exc.MultipleResultsFound → 500 internal_error，template-assist/sql-assist/current 全部不可用且无自愈。正常 API 流程被 _activate 的行锁串行化不易触发，但手工改库/备份恢复/未来改动可触发。
- 来源：product-engineer | 验证：代码级确认（无约束 + scalar_one_or_none）。MultipleResultsFound 行为是 SQLAlchemy 确定行为；评审声称的 pytest 复现未重跑，机制无疑。修复需在「MySQL 8 生成列唯一约束」与「limit(1) 容错+告警」间做架构决策（见 open_questions）。

### 25. [P3] 银行变量重名 TOCTOU：无 DB 唯一约束，并发创建产生重复名后 mock 取值不确定
- 证据：bank.py:295-315 create_variable 先 select 后 insert，迁移 0011 无 (project_id, name) UniqueConstraint；mock.py:269-275 构建 vars_ctx["project"] 的 select 无 order_by，同名变量生效行取决于返回序，模板取值可漂移。
- 来源：product-engineer | 验证：代码级确认（检查-插入间隙、无约束、无 order_by）。修复与迁移 0014 打包（唯一索引 + IntegrityError 转 CONFLICT + order_by）。

### 26. [P3] SQL 助手会话式能力前端未接线，后端契约字段悬空、每轮生成落孤立会话
- 证据：routers/ai_assist.py:547/551 后端支持 conversation_id 并返回；前端 bank.ts SqlAssistResult（223-232）缺 conversation_id 字段、aiSqlAssist payload 类型（234-241）不含 conversation_id；DataBankDrawer.vue onGenerateSql（737-753）不传会话。digest 第 22 行宣称的「会话式历史+继续修复」目前仅模板助手兑现，SQL 助手每次落一条孤立会话记录。
- 来源：product-engineer + requirements-analyst | 验证：双角色一致 + 代码级确认（类型缺失 + 调用不传）。补最小会话 UI 或前端不传时后端不落库，二选一需产品拍板。

### 27. [P3] test-connectivity 端点缺管理权限校验，任何登录用户可用任意配置的 key 发起探测
- 证据：routers/ai_assist.py:280-291 test_ai_config_connectivity 只做 _get_cfg，无 _can_manage；同文件 update/delete/activate（252-302）都执行了 _can_manage，与文件头声明的权限模型不一致。任何登录用户可对管理员的 public 配置发起探测（chat 探测消耗上游 max_tokens=1）。
- 来源：product-engineer + requirements-analyst | 验证：代码级确认（唯一一个漏 _can_manage 的配置端点）。修复一行；或产品确认「登录即可探测」为有意设计并写入 docstring。

### 28. [P3] 所有 ElMessageBox.confirm 取消路径未捕获，产生 unhandled rejection（5 处）
- 证据：DataBankDrawer.vue:491/583/629/710 与 AiAssistDrawer.vue:249 共 5 处 await ElMessageBox.confirm 无 try/catch，用户取消时 reject('cancel') 产生 unhandled rejection；confirm 取消不走 axios 拦截器故无兜底。功能不受损，属代码卫生问题。
- 来源：product-engineer | 验证：代码级确认 5 处。统一封装 confirmAction 工具是标准修法。

### 29. [P3] 手册滞后：7.9 写「三个 Tab」实际四个；7.10 未提会话式历史/继续修复（且「最多 3 轮」与可配 1-5 不符）
- 证据：docs/user-manual.md:530 写「三个 Tab」实际 DataBankDrawer 四 Tab（含 AI 配置）；7.10（568-586 行）无会话下拉/历史回看/继续修复的说明（而这些是需求 7 核心交付点）。附加发现：7.10 写「最多尝试 3 轮」而后端 max_attempts 可配 1-5（默认 3），表述不完全准确。
- 来源：requirements-analyst | 验证：代码/文档级确认。手册守卫测试不覆盖叙述性内容，更新后需人工核对一遍。

### 30. [P3] 「数据超市」命名残留 4 处（模型 docstring/服务注释/迁移文件名/测试名），与产品裁决矛盾
- 证据：services/ai_assist.py:41「数据超市 > 环境变量」、models/ai_config.py:3 docstring、迁移文件 0012_ai_configs_data_market.py、test_ai_assist.py:377 test_assist_uses_market_config + 「市集」fixture，与 digest「没有数据超市概念」的裁决矛盾，误导后续维护者。
- 来源：requirements-analyst | 验证：grep 实证 4 处齐全（评审列举准确）。注释/测试名可即时改；迁移文件名已应用不可改，下个大版本别名处理。

### 31. [P3] _load_history 不校验 kind，template 会话可被 sql-assist 引用混入历史
- 证据：routers/ai_assist.py:337-364 _load_history 只查 id + project_id，不校验 conv.kind；UI 上模板/SQL 助手入口分开不易触发，但 API 层 template 会话 id 传给 sql-assist 会把模板历史混进 SQL 上下文。另 GET messages 端点无分页全量返回、mockplat_ai_messages 无限增长。
- 来源：requirements-analyst | 验证：代码级确认（无 kind 过滤）。加一行 kind 校验即可；消息增长/分页属设计债，与 QA 的 defer 建议一致。

### 32. [P3] 会话历史边界与 bank CRUD 长尾分支未测（limit 20 顺序、PUT 密码重加密、变量重名 409 等）
- 证据：grep 确认：会话历史 limit 20 + reversed 顺序（ai_assist.py:353-359）、history content 截 8000 无测试；bank.py PUT 数据源密码重加密/留空不动（115-129）、PUT 操作再过只读闸门（226-245）、变量重名 CONFLICT（299-310）、各 DELETE、GET /ai-configs/current 无配置分支均无测试；capture_values 的 rule 非 dict 与 result None 分支（step_runner.py:77-78、97）未测。
- 来源：qa-testing | 验证：代码级抽查确认（如 test_datasource_crud_never_leaks_password 只测 POST 不测 PUT）。QA 对「并发交错测试成本高收益低，先以 20 条历史上限用例兜底」的诚实 defer 判断合理。

## 被驳回断言

- **（无被推翻的断言，此条为核查范围与边界说明，非拒绝项）** → 全部 38 条 issue 的核心断言均通过代码核对或运行实测成立，本字段按 schema 保留为空语义。仅两处表述精度修正记录在对应 verification_note：product-engineer 关于 _extract_sql_payload「首个 json.loads」的说法（实际该函数仅 251 行一处裸 json.loads，缺陷本质不变）；ui-designer 关于 onGen

## Quick Wins（S 级，已全部修复）

### AI 会话两端点补归属校验 + 红绿回归测试（S）
get_ai_conversation_messages / delete_ai_conversation 复用 require_member 或在函数内校验 conv.project_id 对请求者可见；先写 bob 跨用户 404 的红测试再修复转绿。P1 修复中成本最低、收益最高。

### JSON 解析兜底包 try 转 AppError（S）
ai_assist.py 两处兜底 json.loads 包 try/except 转 AppError(BAD_REQUEST)，落入既有回喂分支；补一条 mock _call_llm 脏输出、断言 attempts 增加且不 500 的单测。几行代码消除一条 500 路径。

### 只读闸门短期补丁（S）
_SQL_FORBIDDEN_RE 增加 INTO\s+(OUTFILE|DUMPFILE)；版本注释不再剥离而是整体拒绝含 /*! 的语句；字符串字面量剔除后再做分号/关键字检查减少假阳性。不引新依赖的当日级止血。

### render_ok 落库 + 前端 fallback，恢复历史会话应用按钮（S）
后端 _append_messages content JSON 加 render_ok 字段，前端 parseAssistant 加 m.meta.render_ok fallback；补历史回看可应用的测试。恢复「找回上次生成的模板直接用」路径。

### pre_steps_failed 对外脱敏 + 两处权限补齐（S）
message 改通用文案、完整原因只写调用日志（matched_rule=pre_steps_failed 日志通道已有）；current_ai_config 补 require_member、test-connectivity 补 _can_manage。三个小改动收敛两个泄露/探测面。

### Vue/手册 8 处转义修复 + placeholder 纠正（S）
DataBankDrawer.vue 两处 hint 改 ${vars.bank.变量名} 直写；手册 7.9 六处同步改；捕获规则 placeholder 改「token（模板里用 ${vars.bank.token} 引用）」。消除新用户首次教学位的垃圾字符。

### intent 加 max_length + _load_history kind 校验（S）
TemplateAssistRequest/SqlAssistRequest 的 intent 加 max_length（建议 2000-4000）；_load_history 加 conv.kind 校验防止模板历史混入 SQL 上下文。先写红测试（超长 intent 当前 200）。

### MySQL-only e2e 拆链路层，SQLite 基线常跑（S）
拆出 monkeypatch run_db_query/_fetch_schema_digest 的 SQLite 链路层用例（保护注入/渲染/回喂/闸门编排），现有 MySQL 用例保留为真实层；SQLite 基线从 319+2 变约 324+2。消除日常基线对核心链路 0 覆盖。

### AI 未启用直达按钮 + 编辑对话框防误关 + confirm 统一封装（S）
未启用 banner 加事件直达按钮；5 个 el-dialog 统一 close-on-click-modal=false（未保存表单可再加 before-close 确认）；封装 confirmAction 工具统一 catch 取消。三处交互卫生一次性清完。

### 「数据超市」命名清理（S）
改注释/测试名（test_assist_uses_market_config 等），优先级注释改「项目激活 > 公共激活 > 环境变量」；已应用的 0012 迁移文件名不动，下个大版本别名处理。防产品模型误解扩散。

## 优化路线图

- **近期（本迭代 1-2 周内） · P1/P2 修复 + 测试基建三件套**：1) P1/P2 修复批次：IDOR 归属校验、JSON 解析兜底、闸门 OUTFILE/版本注释补丁（字符串剔除同步做）、删除语义按裁决落迁移 0014、错误脱敏、权限补齐、转义修复；2) 测试基建三件套：引入 respx/MockTransport 建立 HTTP mock fixture（网络函数单测入基线）、两条 MySQL-only e2e 拆链路层+真实层、加 coverage[rules] 与 fails_under 阈值（app/services/ai_assist.py、step_runner.py、routers/ai_assist.py）；3) 确认/补 CI MySQL
- **中期（1-2 个迭代 / R1 为主） · 运行时健壮性与数据约束升级**：1) LLM 调用移出数据库事务（配置解析/历史装载后 commit 释放连接，expire_on_commit=False 已支持）+ 生成循环总时长预算（如 120s 超时返回当前最优）；2) 外部 MySQL 每数据源轻量 LRU 连接池（≤2 连接、空闲回收、失败即弃，替代每查询即建即用握手）；3) 引入 sqlglot 按 AST 判定语句类型与节点，替换正则闸门，并补假阳性场景测试；4) 迁移 0014：(scope, is_active) 唯一性（生成列方案或 limit(1) 容错+自愈清理）、(project_id, name) 变量唯一索引、数据源删除 FK 语义、pre_
- **远期（R2+/R3） · 延后安全批次与产品增强**：1) 按产品指示延后的安全批次：SSRF 重构（http_fns 黑名单缺段）、mock 端点限流、权限读写分离（deps.py public 可写）、日志敏感头脱敏、ReDoS 加固；2) 读路径缓存：项目手动变量进程内缓存（写接口与 pre_steps 失效，TTL 60s 兜底）、AI 配置首个成功 chat URL 缓存（配置更新失效）、_function_catalog 与系统提示词模块级缓存；3) 产品增强：捕获变量总览（来源操作+JSONPath+最近试运行值）、AI 轮次进度展示、AI 配置按钮按角色显隐、数据银行抽屉 initialTab 入口参数与响应式尺寸、AI 会话重命

## 测试覆盖缺口（Top）

- 网络层整体零覆盖：_call_llm（候选回退/200 缺 choices/404/401 文案/_upstream_detail 提取）与 test_connectivity（/models 200/404 回退 chat 探测/401/400/网络异常/全失败建议）约 150 行生产代码，tests/ 中除 monkeypatch.setattr(ai_mod, "_call_llm", ...) 外零出现（grep 实证），需 MockTransport/respx 基建补齐。
- IDOR 零对抗测试：GET /ai/conversations/{id}/messages 与 DELETE 端点无任何跨用户用例（现有 605 行用例是主人自查）；test_conversation_isolated_by_project 只覆盖 assist 引用路径。补上即红的「测试先行暴露缺陷」型缺口。
- 两条核心 e2e 被 MySQL-only skip 绑架（全库仅此 2 处 skipif，实测复跑 319 passed/2 skipped 证实）：pre_steps 注入渲染与 SQL 回喂闭环在 SQLite 日常基线零覆盖；_fetch_schema_digest 的 information_schema SQL 也是 MySQL 专用并连带阻塞 generate_sql 闭环测试。
- pre_steps 失败分支矩阵 5 条路径未测：step 非 dict/缺 op_id、db_query 缺 datasource_id、数据源被删、真实连接失败、pre_steps 失败优先于渲染失败的出口顺序（现有仅「op 不存在」一条）。
- AIUpstreamError 429 与 status=0 分支无测试（现有仅 401/404/503）；assist/generate_sql 的 retryable 回喂 continue 循环（上游暂时不可用→重试→耗尽）未测。
- AI 输出防御无对抗测试：超大模板截断 20000、```json fence 容忍与 { 到 } 兜底截取、缺 template 字段 400、syntax_notes 截 8 条、validate_template text 模式分支、超长 intent（无 max_length 直通 prompt 与落库）。
- 会话历史边界未测：_load_history limit 20 与 reversed 正序、history content 截 8000；kind 混用未测。
- bank CRUD 长尾未测：数据源 PUT 密码重加密/留空不动、操作 PUT 再过只读闸门（PUT 传 DELETE FROM 应 400）、变量重名 CONFLICT 409、各 DELETE 端点、GET /ai-configs/current 无配置分支。

## 开放问题

- IDOR 越权边界裁决：GET /ai/conversations/{id}/messages 的读取是否属「数据银行共享货架」语义延伸（200 可读）还是疏漏（应 404）？DELETE 允许任意登录用户删他人项目会话按任何口径都不成立。此裁决决定对抗测试断言写法（评审与 QA 均提出）。
- 数据源删除产品语义：RESTRICT（有引用时 409 并提示先处理）还是 SET NULL（操作保留但执行时报缺数据源）？影响迁移 0014 与前端文案，需裁决后再动 FK（product-engineer 与 requirements-analyst 给出不同建议方向）。
- AIConfig 激活唯一性兜底方案：MySQL 8 生成列 + DB 唯一约束（一劳永逸、迁移复杂）vs resolve 处 limit(1) 容错 + _activate 自愈清理（改动小、依赖代码纪律）。
- 只读闸门是否允许引入 sqlglot（纯 Python、MySQL 方言 AST 判定）替换正则闸门？正则方案的假阴/假阳性已实测同源，长期不可两全；若运维不便加依赖则至少先做 OUTFILE 正则补丁、假阳性另立迭代。
- 延后的安全大项清单（SSRF 重构/mock 限流/权限读写分离/日志脱敏/ReDoS）是否包含本次 P1 的「AI 会话跨用户访问」？该条实测复现且修复成本极低，建议剥离出延后批次并入近期修复。
- 需求 4 的「后置交互对齐 Postman」全库无 post_steps 实现——后置步骤是与写操作一起归 R3，还是本应属于 MVP 的遗漏？
- 捕获变量是否需支持响应头引用（如 Authorization: Bearer ${vars.bank.token}）？当前 mock.py:230-237 纯拼接不渲染，决定 headers 模板渲染是否排期（建议先在手册 7.9 明示「变量仅响应体可用」）。
- SQL 助手会话式能力：后端 conversation_id 契约已就绪但前端未接线、每轮落孤立会话记录——补最小会话 UI，还是前端不传时后端不落库？
- AI 返回超大模板的预期行为：静默截断 20000 字符（可能产出语法残缺模板再被本地校验拦下）还是直接拒绝？intent 长度限制在 payload 层加 max_length 还是依赖网关 body 限制？二者决定 QA issue7 对抗用例的断言写法。
- CI 流水线是否有 MySQL 服务？digest 的「MySQL 321 全绿」若只在开发者本机 docker 13306 跑过，两条 skip 的端到端在 CI 从未执行，需确认并补 CI MySQL job（qa-testing 提出）。