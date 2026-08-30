# 第二轮（验证第一轮修复）（round2）

- 评分：**6** | P0：0 | P1：6
- 评审对象：见 git 提交历史（每轮评审对应上一批修复提交）

## 执行摘要

第二轮质疑评审结论：后端修复主体真实有效——我以运行级探针+代码核对独立确认 IDOR 项目级改造、JSON 兜底转 AppError、LLM 前 commit、SET NULL 迁移等 11 项修复成立，双库基线亲测全绿（SQLite 321+2skip/76.6s、MySQL 323/208.1s，与提交声明一致）；但本轮存在 2 条修复引入的 P1 回归（SQL 会话续问必 404——我用临时 pytest 探针复现；前端 3 处 AI API 未跟随后端路径迁移，历史回看/删除会话静默失效），使「会话式 AI 助手」这一需求核心交付在用户侧三处不可用；安全闸门仍可被 INTO/**/OUTFILE 注释拆词绕过（我实测放行）；第一轮 P1 生成竞态与 placeholder 整条未动。更严重的是流程问题：第一轮报告「全部 quick wins 与热修已当日落地」的声明与 commit「对抗测试 9/9」经逐项查证不实（我 grep 实证 OUTFILE 对抗用例零命中、IDOR 红绿测试未写），违反 verification-before-completion 的 Iron Law。综合：修复到位率约六成、P1×6（含 2 回归）、P2×5 组、P3×8 组，评分 6.0。建议下批热修顺序：①ai_assist.py:609 kind 改 "sql"（一行）②bank.ts 三处路径改项目级 ③_OUTFILE_RE 检查对象改 skeleton（一行）④三个会话控件加 :disabled="generating" ⑤placeholder 纠正，每项独立 commit+红绿验证。

## 确认修复

- ✅ AI 会话 messages/delete 端点项目级路径+归属校验（第一轮 P1 #1 后端本体）（fixed-verified）
- ✅ JSON 解析兜底包 try 转 AppError（第一轮 P2 #8）（fixed-verified）
- ✅ LLM 长调用前 commit 释放连接池（第一轮 P2 #10）（fixed-verified）
- ✅ 数据源删除 SET NULL 不级联删操作资产（第一轮 P2 #11）（fixed-verified）
- ✅ Vue/手册 8 处转义修复（第一轮 P1 #2）（fixed-verified）
- ✅ el-dialog 防误关 6 处 + confirmAction 统一封装（第一轮 P3 #28）（fixed-verified）
- ✅ 银行变量唯一约束 + create 并发 409 兜底（第一轮 P3 #25）（fixed-verified）
- ✅ intent 加 max_length=4000（第一轮 P2 #16）（fixed-verified）
- ✅ MySQL-only e2e 拆链路层，SQLite 基线覆盖 sql-assist 编排（第一轮 P1 #7）（fixed-verified）
- ✅ AI 请求前端超时 5 分钟（fixed-verified）
- ✅ pre_steps_failed 对外脱敏（第一轮 P2 #12）（fixed-verified）

## 剩余问题

- **[P1] SQL 助手会话续用必 404：kind="template" 与 kind="sql" 错配（#31 修复引入的回归，我运行级复现）**
  - 我写临时 pytest 探针（跑完已删）运行级复现：sql-assist 第一轮 200 返回 conversation_id=1（kind=sql 落库），第二轮传回同一 id → 404 {"error":"not_found","message":"AI 会话 1 不存在（或类型不匹配：模板/SQL 会话不通用）"}。根因 routers/ai_assist.py:609 _load_history 传 kind="template"（从 template_assist 复制粘贴未改）与 
  - 建议：ai_assist.py:609 改 kind="sql"（一行）；补 SQLite 链路层回归测试：sql-assist 首轮→第二轮传 conversation_id 断言 200 且 conversation_id 不变、历史注入生效（monkeypatch _call_llm/run_db_query 即可）。
- **[P1] 前端 3 处 AI API 调已下线的旧全局路径：历史回看静默空白、删除会话失效、AI 状态探测静默置 null（IDOR 修复未同步前端，P1 回归）**
  - 后端会话端点已迁项目级路径且旧全局路由已删（我 grep routers/ 确认旧路径零命中），但 frontend/src/api/bank.ts:283 仍调 GET /api/v1/ai/conversations/{id}/messages、:286 DELETE /api/v1/ai/conversations/{id}、:218 currentAIConfig 仍调 /api/v1/ai-configs/current?project_id=（后端实际为 /projects/{pid
  - 建议：bank.ts 三个函数加 projectId 参数改调 /api/v1/projects/${projectId}/ai/conversations|ai/... 路径（对齐同文件 listAIConversations 273 行写法）；删除/加载失败 catch 区分 404 与其他错误并提示；建议补前端 API 路径与后端路由一致性检查防再次脱节。
- **[P1] 只读闸门残留绕过：INTO/**/OUTFILE 注释拆词整体放行（MySQL 词法注释=空白，等价 INTO OUTFILE 可写文件；我运行级复现）**
  - 我直跑 validate_readonly_sql 实测："SELECT 1 INTO/**/OUTFILE \"/tmp/pwn.txt\"" 整体放行。step_runner.py:97-101 的 _SQL_OUTFILE_RE（INTO\s+(OUTFILE|DUMPFILE)）跑在原始文本 cleaned 上，/**/ 不是空白故不匹配；而 MySQL 词法中 /* */ 等价空白，该语句与 INTO OUTFILE 完全等价，FILE 权限数据源上可真实写文件——与第一轮 #9 同级
  - 建议：_SQL_OUTFILE_RE 与版本注释检查的检查对象从 cleaned 改为剥离后的 skeleton（一行改动，同时消除字符串/注释含 OUTFILE 字样的误拒）；长期仍按路线图引入 sqlglot AST 判定根治正则假阴/假阳同源问题。
- **[P1] AI 生成竞态（第一轮 P1 #5）整条未修：最长 5 分钟窗口内可切换/删除会话，响应错挂别的会话**
  - 我 grep AiAssistDrawer.vue 全文件：generating 仅 106 行生成按钮（:loading/:disabled=!intent.trim()）；会话下拉 el-select（33-36 行 @change=onSelectConversation）、新建会话按钮（39 行）、删除按钮（40-42 行）均无 :disabled="generating"，函数内也无检查。onGenerate 响应回来后 296-318 行无条件 push 到当前 messages、3
  - 建议：三个控件统一 :disabled="generating"；onGenerate 发起时快照 conversationId，响应回来校验一致才 push，不一致仅更新 lastResult 并提示「结果已存入会话 #N」。
- **[P1] 捕获规则 placeholder 仍教用户输入「bank.xxx」，照提示输入必 400（第一轮 P1 #3 的 placeholder 后半未修，quick win 声称已修）**
  - 我读 DataBankDrawer.vue:248 原样为 placeholder="变量名（bank.xxx）"；后端纯标识符校验 ^[a-zA-Z_][a-zA-Z0-9_]*$（schemas/bank.py 与 services/step_runner.py:126 共用）——照提示输入 bank.token 保存必 400。quick win 明确要求改「token（模板里用 ${vars.bank.token} 引用）」，commit 5235ab5 message 声称 quick
  - 建议：placeholder 改「token（模板里用 ${vars.bank.token} 引用）」；前端应用 AI 捕获建议时按纯标识符正则预校验，非法名拦下并提示。
- **[P1] _call_llm/test_connectivity 约 150 行网络层生产代码零覆盖延续（第一轮 P1 issue 6 完全未动，所有测试 monkeypatch 绕过）**
  - 我 grep tests/ 复核：test_connectivity 作为被测对象零命中，_call_llm 仅出现在 9 处 monkeypatch.setattr。候选 URL 回退（services/ai_assist.py:437-462）、200 缺 choices（518-521）、404/401 文案、_upstream_detail、test_connectivity 七个分支（534-605）仍无任何真实执行；AIUpstreamError 429 与 status=0 分支（
  - 建议：引入 httpx.MockTransport（httpx 已在依赖，零新增包）建立 HTTP 层 fixture：至少覆盖候选回退、200 缺 choices、404 回退 /models、401、网络异常、429 六分支；429/status=0 与回喂循环用 SQLite monkeypatch 即可补。
- **[P2] 修复状态声明不实：第一轮报告宣称「全部 quick wins 与 P1/P2/P3 热修已当日落地」实测至少 9 项未修；commit 宣称「对抗测试 9/9」测试库零命中；quick win 承诺的**
  - 第一轮报告状态行宣称「本报告全部 quick wins 与 P1/P2/P3 热修已于当日落地」。我逐项查证证伪：竞态 #5、placeholder #3 后半、直达按钮 #23（gotoBand emit 死管道：AiAssistDrawer.vue:162 声明+ExampleEditor.vue:350 监听，模板无任何 emit('gotoBank') 触发点，banner 仍纯文字）、数据超市清理 #30（我 grep 4 处残留：models/ai_config.py:3、servi
  - 建议：按诚实记录原则修订第一轮报告状态行，把未落地项显式列为 defer 并写明原因；对 commit 声明与测试库做对账；后续修复批次坚持每项独立 commit+红绿验证。
- **[P2] pre_steps 上限 PUT 绕过：ExampleUpdate 无 max_length 且执行侧无兜底（#15「schema 校验+防御纵深双改」只做了一半）**
  - 我读 schema 确认：ExampleBase.pre_steps Field(None, max_length=10)（schemas/example.py:20）仅覆盖创建链路；ExampleUpdate.pre_steps 为裸 list（77 行）无 max_length。两角色运行级实测 PUT pre_steps=100 → 200 且 100 步落库。我读执行侧确认 _run_example_pre_steps（mock.py:80-120）逐元素串行执行无步数防御——先建合法 
  - 建议：ExampleUpdate.pre_steps 加 Field(None, max_length=10)（一行）；_run_example_pre_steps 入口加 steps[:10] 截断或超限报错作执行侧兜底（覆盖存量数据与导入路径）；补创建 422 + PUT 绕过对抗测试。
- **[P2] 只读闸门假阳性批次：第一轮 4 类只修 2 类（WITH CTE 与 # 注释仍误拒），修复又引入 2 类新假阳性（字符串/注释含 OUTFILE 字样），且无正向放行断言**
  - 我直跑 validate_readonly_sql 四类全部复现：WITH cte AS (SELECT 1) SELECT * FROM cte 误拒（skeleton 须 SELECT 开头）、SELECT 1 # DROP TABLE x 误拒（_strip_strings_and_comments 仅处理 -- 与 /* */，MySQL # 行注释不剔除）、SELECT 'INTO OUTFILE' AS hint 误拒、SELECT 1 /* 历史: INTO OUTFILE 已废弃
  - 建议：短期当日止血：skeleton 开头白名单放宽为 (SELECT|WITH)、_strip_strings_and_comments 补 # 行注释分支；正向放行断言（字符串分号/反引号/WITH/# 注释/注释含关键字）先补上锁住现状防漂移；长期引入 sqlglot。
- **[P2] 测试缺口批次：test-connectivity 越权用例、429/status=0 分支、retryable 回喂循环、双 active 容错、pre_steps 422 守卫、0014 迁移均无测**
  - 我 grep 复核：tests/ 无 test-connectivity/test_connectivity 被测对象（403 越权分支 ai_assist.py:289-291 裸奔）；无双 active 场景用例（resolve_ai_settings limit(1) 容错与 0014 自愈 SQL 均无测试执行）；AIUpstreamError 仅测 401/404/503 三态（511-521）；test_migrations.py 无 0014 条目（SET NULL/唯一索引/自愈
  - 建议：补：普通用户调 test-connectivity 断言 403；双 active 造数断言 template-assist 200 不 500；pre_steps 11 步创建 422；CI 内 MySQL job 跑 alembic upgrade head + 断言 FK=SET NULL 与唯一索引存在。
- **[P2] 手册对账缺口：7.9 仍写「三个 Tab」、7.10 无会话式说明、轮数表述不符、守卫 RENDER_CASES 无 vars.bank 用例（转义修复无防回归屏障）**
  - 我 grep docs/user-manual.md:530 确认「三个 Tab」（实际 DataBankDrawer 四 Tab）；7.10 节无会话下拉/历史回看/继续修复/「为什么这么写」语法解释的任何说明——这些是用户原话需求的直接交付物；「最多尝试 3 轮」与后端 max_attempts 可配 1-5 不符；SET NULL 新删除语义未记载；test_manual_consistency.py RENDER_CASES 硬编码 7.1-7.8 用例，grep 7.9|bank|va
  - 建议：手册四点一次改齐（四 Tab、会话式小节、轮数表述「默认 3 轮（1-5 可配）」、删除语义+变量仅响应体可用边界）；RENDER_CASES 补 7.9 的 ${vars.bank.*} 渲染用例。
- **[P3] AIConfig 双 active 时 /ai/status 与 /ai/current-config 仍 500（#24 修复只覆盖 resolve_ai_settings，两端点内部查询裸 sca**
  - 我读 ai_assist.py 两处端点内部查询（约 320-330、510-522 行）均为裸 scalar_one_or_none 无 limit(1)，与 service 层 resolve_ai_settings 的修法不一致；造双 active 实测两端点 500（product-engineer 运行级复现）。生成主链路已不受影响，触发面同第一轮 #24（手工改库/备份恢复）。
  - 建议：两处补 .order_by(AIConfig.id).limit(1) 或抽公共 helper，与 resolve_ai_settings 对齐。
- **[P3] pre_steps_failed 脱敏后错误细节未落调用日志，注释「细节留在调用日志」与实现不符（诊断能力回退）**
  - 我读 write_log 调用（mock.py:355-380）确认 response_body 记录的是脱敏后的 error_payload；pre_steps_error.message（如 step_runner.py「数据源连接失败：{异常原文}」）既不对外也不落库——数据源被删/连接失败场景的真实根因无处可查，排障只能逐个去数据银行试运行。test_bank.py:292-296 只断言对外脱敏，未断言日志留痕。
  - 建议：write_log 增加 error_detail 参数或 response_body 附 meta 字段落 pre_steps_error.message（日志页已有权限模型）；同步修正注释并补日志留痕断言。
- **[P3] update_variable（PUT）改名为已存在名时 IntegrityError 逃逸 500（create 有 409 兜底，PUT 无）**
  - 我读 bank.py:325-338 确认 update_variable 直接 setattr+commit，无重名预检也无 IntegrityError 捕获；create 路径（313-318）有 409 兜底，PUT 与 POST 防御不对称。并发改名/改名为已存在名时数据库唯一约束（0014 已建）拒绝 → 未处理异常 → 500。
  - 建议：与 create 共用重名检查+IntegrityError 转 409 兜底（几行）；补 PUT 重名 409 用例。
- **[P3] 前端交互卫生批次：gotoBank 死管道+未启用无直达按钮（#23）、消息流不自动滚动、用户消息延迟上屏、lastResult 会话切换残留、加载失败静默、抽屉点遮罩误关**
  - 我 grep AiAssistDrawer.vue/ExampleEditor.vue 确认 emit('gotoBank') 声明与父级监听均存在但无任何触发点（静态检查会被误导认为已接通）；消息流容器 .aa-thread max-height:420px overflow:auto，scrollIntoView/scrollTop 全文件零命中；onGenerate 中 user 消息在 await aiTemplateAssist 之后才 push（296 行）、intent 在 322
  - 建议：补未启用 banner 直达按钮（或删死管道）；消息容器 nextTick 滚动到底；乐观上屏 user 消息+失败还原；切会话重置 lastResult；catch 区分 404 与其他错误；抽屉补防误关属性与 dialog 层对齐。
- **[P3] 批次遗留：#4 预览 ${vars.bank.*} 断层、#13 render_ok 前端 meta fallback 未做（旧历史消息按钮恒禁用）、#19 试一试无脏检查、#21 默认选中第一个操作**
  - 我 grep 确认 AiAssistDrawer.vue parseAssistant 只读 content JSON 的 obj.render_ok（216 行），无 m.meta.render_ok 兜底——修复前落库的历史消息按钮仍恒禁用（quick win 半途）；bank.ts SqlAssistResult 接口与 aiSqlAssist payload 均无 conversation_id 字段（后端契约已就绪），DataBankDrawer onGenerateSql 不传会话，
  - 建议：render_ok fallback 一行（parsed.render_ok undefined 时读 m.meta.render_ok）；#26 与 kind 错配修复一起做（接线时同步修 ai_assist.py:609）；#4 先在手册 7.9 明示预览边界止血；#19/#21/#22 并入下批 UI 卫生批次。
- **[P3] 「数据超市」命名残留 4 处（第一轮 P3 #30 quick win 声称已修，实际零改动）**
  - 我 grep 确认 4 处残留（services/ai_assist.py:41「数据超市 > 环境变量」、models/ai_config.py:3 docstring、test_ai_assist.py:380/411「市集」fixture），与 digest「没有数据超市概念」裁决矛盾，误导后续维护者。
  - 建议：改注释/测试名为「项目激活 > 公共激活 > 环境变量」语义（test_assist_uses_market_config 等测试名一并清）；已应用的 0012 迁移文件名不动。