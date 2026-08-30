# 第三轮（验证 6 条 P1 修复）（round3）

- 评分：**6.5** | P0：0 | P1：3
- 评审对象：见 git 提交历史（每轮评审对应上一批修复提交）

## 执行摘要

第三轮评审（HEAD=97e407d）四角色报告经我逐条亲自查证：not-fixed/regression 与全部 P1 条目均用运行时探针或代码链复验，修复宣称中两处与实现不符（MockTransport 虚报、update_variable 409 死代码）被证实。第二轮 6 条 P1 中 3 条完全修复且有对抗测试守卫（前端项目级路径/闸门对抗/捕获 placeholder），3 条部分修复（竞态守卫缺失败路径、网络层测试未兑现 MockTransport、SQL 会话只修 404 层未修消息结构与前端接线）。最严重的问题是修复过程自身引入的 P1 回归：pre_steps_failed detail 塞进既写日志又当对外响应体的同一 dict，免认证 mock 端点实测泄露内部细节，回退了第一轮脱敏成果。评审间最大的分歧——「MySQL 330 全绿不可复现」——我用独占库复现了全绿（283s），判定宣称有效，但 conftest 每测试 DDL 重建 + loop scope 未设的脆弱基建真实存在（间歇 1684 误报 + 多进程共享库假失败），且 CI MySQL 门禁仍禁用。第一轮遗留的 SET NULL 语义问题两轮未修，测试环境 PRAGMA 掩盖生产缺陷的模式值得警惕。综合评分 6.5：无 P0，3 条 P1（1 条引入回归 + 1 条修复宣称端到端未闭环 + 1 条两轮遗留），修复到位率约 65-70%，多条一行级 P2（detail 分离、OUTFILE 词边界、db.py PRAGMA、create_example 补字段）未顺手修，且存在两处宣称与实现不符的诚实性瑕疵。下一批最小闭环路径：mock.py detail 日志/响应分离 + step_runner OUTFILE 词边界正则 + db.py SQLite PRAGMA 一行 + create_example 补 pre_steps + DataBankDrawer 透传 conversation_id，五项预计半天内可清零全部 P1。

## 确认修复

- ✅ P1#1 SQL 会话续用 404（_load_history kind 改 sql）（fixed-verified（带重大保留））
- ✅ P1#2 前端 3 处旧全局路径改项目级（fixed-verified）
- ✅ P1#3 闸门 INTO/**/OUTFILE 注释拆词 + 版本注释拒绝 + WITH CTE 放行（fixed-verified（带保留））
- ✅ P1#4 生成竞态守卫（三控件禁用 + 快照校验）（partially-fixed）
- ✅ P1#5 捕获规则 placeholder 纠正 + AI 建议应用预校验（fixed-verified）
- ✅ P1#6 网络层测试补齐（宣称 MockTransport 化）（partially-fixed）
- ✅ 双 active 端点内 limit(1) 容错（fixed-verified）
- ✅ ExampleUpdate.pre_steps 上限 10（fixed-verified）
- ✅ gotoBank 触发按钮 emit 链路（fixed-verified）
- ✅ intent max_length=4000（P3）（fixed-verified）
- ✅ update_variable PUT 重名 409 兜底（not-fixed）
- ✅ pre_steps_failed detail 落日志（regression）

## 剩余问题

- **[P1] 免认证 mock 端点对外泄露 pre_steps 内部错误细节（第三批修复引入回归）**
  - 我写免认证探针实测：GET /mock/{code}/v 的 500 响应体含 "detail":"前置步骤引用的数据银行操作 99999 不存在"。mock.py:343-344 detail 与对外响应共用同一 error_payload/err_body（:355 json.dumps → :381-383 return Response），可进一步泄露数据源 host:port/SQL 报错原文（step_runner.py:193/209 错误消息透传）。mock 端点免认证，现有守卫
  - 建议：日志体与响应体分离：write_log 增加独立 detail 参数（或写独立列），响应 error_payload 不含 detail；补守卫断言 "detail" not in body（一行级修复）。
- **[P1] SQL 会话「继续修复」端到端未交付：assistant 历史落库模板空壳 + 前端无会话入口**
  - 两个环节叠加：(a) 探针实测 sql-assist 第二轮 LLM 收到的 assistant 历史为 {"template":"","explain":"查 42","syntax_notes":[],"render_ok":null}——ai_assist.py:390-403 _append_messages 硬编码模板 schema，generate_sql 返回的 sql/capture_suggestions 键被丢弃，「继续修复」时 AI 看不到上一轮 SQL，盲修；(b) Da
  - 建议：_append_messages 按 conv.kind 分支序列化（sql 落 {sql, explain, capture_suggestions, run_ok}）；DataBankDrawer 保存并透传返回的 conversation_id（最小接线）；roundtrip 测试增加第二轮 fake_llm 收到消息含 SQL 的断言。
- **[P1] 手册 7.9 SET NULL 语义在运行路径不成立（生产 SQLite 外键关闭，测试环境 PRAGMA 掩盖）**
  - docs/user-manual.md:544 承诺「删除数据源不会删除引用它的操作（操作保留并标记缺少数据源，可重新绑定）」。代码链复验：app/db.py:35-38 connect 监听对 SQLite 直接 return（生产 SQLite foreign_keys=0，requirements-analyst 实测 PRAGMA=0），models/bank_operation.py:50 ondelete="SET NULL" 落空 → 删数据源后 datasource_id 悬空，
  - 建议：db.py connect 监听对 SQLite 执行 PRAGMA foreign_keys=ON（一行）；delete_datasource 显式置 NULL 兜底；前端操作列表加「缺少数据源」徽标；补「删数据源→操作保留」红绿守卫测试；手册报错文案与实现对齐。
- **[P2] 银行变量无法通过 PUT 改名（VariableUpdate 无 name 字段），改名请求被静默忽略**
  - 探针实测 PUT {"name":"newname"} 返回 200 且 name 不变（Pydantic 静默忽略），409 兜底死代码。两个方向都有问题：宣称的修复无效 + 非法输入被静默吞掉违反最小惊讶原则。
  - 建议：VariableUpdate 增加 name: str | None = Field(None, pattern=_VAR_NAME_PATTERN, max_length=100) 使 409 可达；或 model_config=ConfigDict(extra="forbid") 使未知字段 422。
- **[P2] AI 生成失败时乐观消息永久残留 + lastResult 旧标签误导，与自身注释「失败再移除」矛盾**
  - AiAssistDrawer.vue:281-345 try/finally 无 catch（我复验代码）：(a) :291-293 body 非法 JSON 时 return，此刻 :283 已 push 的 pending 消息残留；(b) await aiTemplateAssist 抛错（502/网络断/5 分钟超时）跳过 :312-314 替换逻辑。叠加 lastResult 仅成功时更新（:310），:114-118 状态栏显示上一轮旧结果。ui-designer 定 P1、qa 定
  - 建议：补 catch 移除 pendingUserId 消息、lastResult=null、给业务提示；JSON.parse 校验移到乐观上屏之前。
- **[P2] gotoBank 回流断层：数据银行配置完成后 AI 抽屉 aiEnabled 不回刷**
  - AiAssistDrawer.vue:206-208 loadStatus/loadConversations 仅 setup 执行一次（我复验代码），无 watch(visible)；用户经 gotoBank 配置完成后返回，:17-22 未启用 banner 依旧，须手动重开抽屉。
  - 建议：watch(() => props.visible, v => { if (v) { loadStatus(); loadConversations() } })。
- **[P2] 生成结果上屏后不滚动，结果可能落在 420px 视口外**
  - AiAssistDrawer.vue:315-336 push 助手卡片后无 scrollThread() 调用（我复验代码），.aa-thread max-height:420px（:375），长会话下等待数秒至 5 分钟后结果在可视区外。
  - 建议：结果上屏后及载入历史后 await scrollThread()。
- **[P2] AI test-connectivity 与 _call_llm 出站请求零 SSRF 防护，防护水平低于同迭代 step_runner**
  - 我 grep 复验：ai_assist.py 无 _safe_url（:506/:546 httpx 直连用户配置 base_url），对比 step_runner.py:220-224 复用 _safe_url。项目成员可录入内网地址借测连通响应差异（ok/url/models/detail）探测内网拓扑。qa-testing 定 P2，我复验确认。
  - 建议：test_connectivity/_call_llm 出站前过 _safe_url，与 step_runner 同标准。
- **[P2] create_example 静默丢弃 pre_steps（POST 丢、PUT 留，探针实测）**
  - 探针实测 POST /apis/{id}/examples 带 pre_steps:[{op_id:1}] 返回 201 且 pre_steps:null；同字段 PUT /examples/{id} 生效（我的探针 5b 对照确认）。examples.py create_example（:129-147）逐字段构造 ApiExample 漏 pre_steps，schema 契约与实现不一致，API 直调/自动化/导入链路静默丢数据。
  - 建议：create_example 补 pre_steps=body.pre_steps；补 POST 带 pre_steps 断言用例。
- **[P2] 闸门 OUTFILE 裸子串匹配误伤含 outfile/dumpfile 字样的合法标识符（本批修复引入）**
  - step_runner.py:99 "OUTFILE" in skeleton.upper() 无词边界，我的探针实测 SELECT outfile_name FROM t / SELECT dumpfile_size FROM t / SELECT * FROM outfile_log 三条合法查询全被拒且报错文案误导（「禁止写文件」）；:40 _SQL_OUTFILE_RE（含 INTO 前缀语义）成死代码。qa 定 P2 / product-engineer 定 P3，我裁定 P2：合法只
  - 建议：skeleton 上改词边界正则 r"\bINTO\s+(OUTFILE|DUMPFILE)\b"（注释已剥离，拆词向量依然被拦），删除死代码 _SQL_OUTFILE_RE，补 outfile_log 正向用例。
- **[P2] MySQL 测试基建脆弱：每测试 DDL 重建 + loop scope 未设 + 1684 并发 DDL 误报 → 间歇 flaky；CI MySQL 门禁 if:false 禁用**
  - 我以独占库亲自复现 MySQL 全量 336 passed（283s，exit 0），判定「MySQL 330 全绿」宣称有效（product-engineer 正确，qa/ui/requirements 的大面积失败系多评审进程共享库假失败 + 间歇 1684 误报）。但脆弱性真实：conftest.py:31-40 每测试 drop_all+create_all 撞 MySQL 8.0.44 并发 DDL 窗口（product-engineer 独占跑仍 1f+1e 且在基线 5235ab5
  - 建议：pyproject 显式设 asyncio_default_fixture_loop_scope；DDL 重建改 session 级建表+事务回滚/TRUNCATE；启用 CI MySQL job 使「双库全绿」机器保证。
- **[P2] 响应头不渲染模板变量且手册未明示（open_question 7 两轮未处置）**
  - mock.py:230-236 final_headers 纯字符串拼接不渲染 ${vars.*}，docs/user-manual.md 第 6 章与 7.9 无说明（requirements-analyst grep 确认）；第一轮 open_question 7 建议未落。
  - 建议：手册 7.9 补一句「变量仅在响应体生效」；渲染支持另排期。
- **[P2] AI 配置密文损坏/密钥变更时助手端点 500 而非友好错误**
  - services/ai_assist.py:92 decrypt_secret 未捕获 ValueError（secret_box.py:42），探针造无效密文后 template-assist → 500 internal_error（product-engineer 实测）。
  - 建议：捕获解密异常转 AppError(BAD_REQUEST, "AI 配置密文无效，请重新保存")。
- **[P3] 闸门误伤 REPLACE() 字符串函数与字符串含 /*! 字样（原有行为）**
  - 我的探针 4 实测 SELECT REPLACE(name,'a','b') FROM t 被拒（:35-38 \bREPLACE\b 无法区分写语句与字符串函数）；SELECT '/*!' AS s 被拒（版本注释检查在未剥离的 cleaned 上）。原有行为非本批引入，安全侧保守。
  - 建议：REPLACE 改 \bREPLACE\s+INTO\b 精确匹配；版本注释检查可用剥离器变体，优先级低。
- **[P3] 前端交互细节组：竞态守卫赋值表达式写法、快照首轮必弹「已存入会话」、生成中可 ESC 关闭、切会话/载入不滚动、手动捕获规则无前端预校验**
  - AiAssistDrawer.vue:338 if (snapshotConvId !== (conversationId.value = data.conversation_id)) 先赋值再比较（我复验代码）；:337 注释「不挂进当前流」与 :315 push 矛盾；新会话首轮 snapshotConvId=0≠N 恒真必弹提示；:11-15 未禁 ESC/遮罩关闭；:240-250 与 :336 缺 scrollThread；onSaveOp（DataBankDrawer.vue:544
  - 建议：拆开赋值与比较、区分提示文案、generating 期间禁 ESC/遮罩、补滚动、提取共享 VAR_NAME_RE 校验。
- **[P3] 测试覆盖盲区组：429/网络错误回喂路径零测试且产生连续 user 消息、会话消息端点无分页、upstream_4xx 用例近乎重复、test-connectivity 权限只有红侧、test_ido**
  - qa-testing 逐条核实：retryable=True 回喂 continue 分支零测试且会产生连续 user 消息；ai_assist.py:466-472 会话消息无分页；test_ai_assist.py:524-546 与 :871-889 近乎重复；test-connectivity 权限只有 403 红侧；test_idor 未 mock _call_llm 单跑 11.76s 真实 DNS（我复核 SQLite 全量 107s 中占约 13%）。
  - 建议：补 429 序列用例并省略重复 user 追加；消息端点加 limit；删除重复用例或转测 sql 侧；补 200 绿侧对照；test_idor monkeypatch _call_llm。
- **[P3] 规划裁决遗留组：post_steps 后置步骤无实现无裁决（open_question 6）、AI 返回模板超 20000 字符静默截断未裁决（open_question 9 后半）、手册 ${var**
  - requirements-analyst 对账：规划文档仅一行提及、全库 grep 零实现；ai_assist.py:202 template[:_MAX_TEMPLATE_CHARS] 静默截断语义未裁决；test_manual_consistency.py:169-180 守卫未覆盖手册 :560-565 的 ${vars.bank.greeting} 示例。均为文档/裁决层面，实现风险低。
  - 建议：规划文档补显式裁决各一条；守卫用例补 greeting 或改手册示例。