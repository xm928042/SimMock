# 第五轮（验证 -- 语义/异步检查批）（round5）

- 评分：**6.5** | P0：0 | P1：1
- 评审对象：见 git 提交历史（每轮评审对应上一批修复提交）

## 执行摘要

第五轮（评审对象 75cd7a0）结论：修复主体真实且验证质量为本轮次最高——闸门 -- 语义对齐经真实 MySQL 对照、出站检查异步化经心跳计时（202ms vs 1508ms）、SQL 会话历史经 mock LLM 抓包、双库基线三方复现（SQLite 361+2skip 我亲自复现一致，MySQL 363 三方复现），24 项修复验证 19 项 fixed-verified、5 项 partially。P0=0。但第五轮被两条本批引入的回归压分：唯一 P1 是前端 onGenerate JSON 校验失败提前 return 绕过 finally，generating 永久卡死叠加三路关闭禁用导致抽屉死锁（用户手填错 JSON 即触发，只能刷新页面）；另有 _call_llm 空 base_url 触发 NameError→500（公共配置波及所有项目）。P2 遗留 7 条：test-connectivity 损坏密文 500 与 assist 路径行为不一致、宣称的"AI 私网开关手册说明"全文档零记载且开关/出站检查零测试守卫、MySQL 全量套件三方独立复现间歇性崩溃、gotoBank 配置后 AI 抽屉不刷新误导首用用户。P3 约 15 条（isspace Unicode 分歧纵深防御缺口、docstring 与实现相反、LOCK IN SHARE MODE 放行、回喂无退避、消息无分页、报告/digest/commit 计数漂移、前端零自动化守卫等）。得分 6.5：修复到位率约 80%、无造假、验证证据充分，但 P1=1 且系本批回归、宣称与落地存在偏差（手册/计数）、守卫体系对 AI 网络层与前端仍有结构性空白——未达 8.5 优秀线，且按"对修复引入回归从严"低于第四轮的 7.0。

## 确认修复

- ✅ 闸门 -- 语义对齐 MySQL + LOAD_FILE 词边界 + REPLACE INTO 精确匹配 + 29 向量守卫全绿（fixed-verified）
- ✅ AI 出站检查异步化（asyncio.to_thread）+ DNS 失败/私网分开报错（fixed-verified）
- ✅ _append_messages kind 分支：SQL 会话第二轮 LLM 收到完整 sql 历史（fixed-verified）
- ✅ render_failed 外发分离 + mock 500 移除内部递增 ID（fixed-verified）
- ✅ 前端交互卫生 5 项（intent 禁用/乐观消息清理/X 关闭禁用/moved 语义/既有修复无回归）（fixed-verified）
- ✅ 手册 MOCKAPI_HTTP_ALLOWLIST 更正 + post_steps defer 裁决三方一致（fixed-verified）
- ✅ create_example pre_steps 回读 / PUT 改名 409 / name=null 422（partially-fixed）
- ✅ 双库基线宣称（SQLite 361+2skip / MySQL 363 全绿）（partially-fixed）
- ✅ MOCKAPI_AI_ALLOW_PRIVATE_URLS 私网开关（实现+手册说明）（partially-fixed）

## 剩余问题

- **[P1] onGenerate JSON 校验失败提前 return 绕过 finally，generating 永久卡死 → 三路关闭全禁 + 输入全禁 = 抽屉死锁（本批 75cd7a0 引入的回归）**
  - 已亲自确认：AiAssistDrawer.vue:282 先置 generating=true，:285-291 JSON 校验在 try 块之外，:290 失败 return 不经过 :348-353 finally；叠加 :15/:16/:17（ESC/遮罩/X 全绑 !generating）与 :38/:43/:44/:92 全禁用。触发路径常规：新会话 + placeholder 鼓励手填 bodyText（:96 无 disabled）+ 写错 JSON + 点生成，唯一出路刷新页面。
  - 建议：最小修法：把 generating.value=true（及 snapshotConvId）移到 JSON 校验块之后；或把校验包进 try/finally。补守卫：onGenerate 任何 return 路径必须经过 generating 复位（单函数包裹或 catch/finally 统一收口），并加 Vitest 组件测试。
- **[P2] 【本批引入的回归】_call_llm 空 base_url（pydantic 先校验后 strip 可落空串）触发 NameError→500，公共 scope 波及所有项目**
  - 已亲自确认代码链：AIConfigPayload.base_url min_length=1（routers/ai_assist.py:43，'   ' 长度 3 通过校验）→ create 落库 payload.base_url.strip() 成空串、update 路径 setattr 原样落库；ai_assist.py:500-502 空 base 返回 [] → :551-556 for 循环不执行 reason 未绑定 → :559 f-string 引用抛 UnboundLocalE
  - 建议：① :556 raise 前对 candidates 为空且循环未执行给固定文案（或预初始化 reason='base_url 无效'）；② create/update 路径对 base_url strip 后校验非空（pydantic validator），空白直接 422；③ 补守卫测试：base_url='   ' 创建后 assist 应 400 而非 500。
- **[P2] 解密异常转 400 覆盖不全：test-connectivity 对损坏密文仍 500（与 assist 路径行为不一致）**
  - 已亲自确认：routers/ai_assist.py test_ai_config_connectivity 直接 decrypt_secret(cfg.api_key_enc) 无 try/except；对照 services/ai_assist.py resolve_ai_settings 两处（project/public）均有 except ValueError → AppError(400, 'AI 配置「name」密文无效…请重新保存 API Key')。product-engine
  - 建议：test-connectivity 用与 resolve_ai_settings 相同的 try/except ValueError→AppError(400) 包装 decrypt_secret，补守卫测试。
- **[P2] AI 私网开关 MOCKAPI_AI_ALLOW_PRIVATE_URLS：手册零记载 + 测试零覆盖（commit 宣称与落地不符）**
  - 已亲自 grep 确认：docs/user-manual.md 全文零 MOCKAPI_AI_ALLOW_PRIVATE_URLS 字样（7.10 节仅 :584 提 MOCKAPI_AI_* 为兜底）；backend/tests/ 全目录 grep 同样零命中；_call_llm 网络层在 test_ai_assist.py 全部被 monkeypatch（grep 13 行命中）。开关实现在 config.py:72 与 ai_assist.py:62-77 且 requirements-a
  - 建议：① 手册 7.10 补：AI 地址默认禁用私网/环回，自托管 LLM 需管理员配置 MOCKAPI_AI_ALLOW_PRIVATE_URLS=1（注明 SSRF 防护显式例外）；② 用 httpx.MockTransport 注入做行为级测试：_check_outbound_url 三分类、开关两态、候选回退顺序。
- **[P2] MySQL 全量套件间歇性崩溃，'MySQL 363 全绿'基线不可稳定复现（三方独立复现）**
  - qa-testing 5 次全量运行 2 次大面积崩（最多 30F+256E：首因 conftest.py:31 连接被对端关闭 → 537 个跨 loop RuntimeError → 3730 外键 drop 级联缺表）；requirements-analyst 用任务建议的 mockuser+独立库复跑 29F+267E（MySQL 1684 concurrent DDL），仅 root@mockapi_test 可复现 363 全绿；product-engineer 并发跑两次即触发 1
  - 建议：conftest MySQL 分支 drop_all 前 SET FOREIGN_KEY_CHECKS=0（会话级）；CI 接入 services: mysql:8 容器并删除 if:false 作为守卫；在 conftest/README 注明可复现基线的环境要求（root、全新库、单进程）；排查 pytest-asyncio loop 与 aiomysql 连接绑定漏网路径。
- **[P2] gotoBank 配置 AI 后返回抽屉不刷新启用状态（误导首用用户反复重配）**
  - 已亲自确认链路：ExampleEditor.vue:287 aiVisible=true 打开 AI 抽屉 → :350 @goto-bank="bankVisible=true"（AI 抽屉 v-if 保持 true 不销毁）→ AiAssistDrawer setup 一次性调 loadStatus/loadConversations（:201-211，无 visible watch）→ DataBankDrawer @changed="loadBankOps"（:356）不触发 AI 状态
  - 建议：AI 抽屉 visible false→true 时重跑 loadStatus/loadConversations，或 gotoBank 场景下 bank 抽屉 @changed 时联动刷新。
- **[P3] -- 注释 isspace 与 MySQL Unicode 空白分歧（NBSP+OUTFILE 纵深防御缺口）；闸门 docstring 与实现/守卫测试相反；LOCK IN SHARE MODE 放**
  - step_runner.py:76 nxt.isspace() 而 MySQL 只认 ASCII 空白/控制符（product-engineer 实测 --\x1c/\x1d 一致但 --\x85/--\xa0 分歧；NBSP 列名 + INTO OUTFILE 载荷通过闸门并解析至 FILE 权限检查 1227——测试账号无 FILE 权限未落盘，数据源凭据自填场景即纵深防御缺口）。step_runner.py:52 docstring'注释里夹带的关键字仍会被检查'与实现（注释内容整体丢弃）
  - 建议：-- 判定改 ASCII 白名单集合并补 Unicode 空白攻击向量；更正 docstring；forbidden 增加 LOCK IN SHARE MODE 词组或 connect 显式 autocommit=True。
- **[P3] 429/5xx 回喂无退避无行为测试；AI 会话消息端点无分页**
  - qa-testing：retryable=True 分支 messages.append 后立即再调 _call_llm 无 sleep（_MAX_ATTEMPTS=3），retryable 路径零行为测试；:480-486 消息端点 select 全量无 limit，user 消息单条可达 8000 字符而 _load_history 内部 ≤20 截断对外不生效。
  - 建议：回喂加指数退避并补 429 重试轮数断言；消息端点加 limit/after_id 游标。
- **[P3] 评审报告/digest/commit 计数漂移：R2-R4 报告未落盘、digest 端点计数与测试基线过时、同一 commit 内 27/29/33 三数互斥**
  - requirements-analyst：docs/superpowers/reports/ 仅 round1 一份，plans:5 的'32→19→14 递减'条数不可从仓库追溯；digest.md:16 bank.py 称 9 端点实际 14、:17 ai_assist.py 称 14 实际 13、:42 基线 319/321 过时（实测 361/363）；qa-testing：test_step_runner_gate.py:3 注释'27 条'与实际 29 不符，同 commit 又称'
  - 建议：补落盘 R2-R4 报告（摘要版亦可）；digest 回写真实端点数/基线数/新裁决（post_steps defer、私网开关）；计数一律以 pytest --collect-only 为准。
- **[P3] 前端交互修复零自动化守卫；响应头不支持 ${vars} 既未实现也无手册明示；sqlglot 无显式裁决；迁移文件名残留**
  - qa-testing：find frontend 零 spec/test 文件，本批 4 项交互修复只能人工 DOM 审计兜底（恰是本批引入 P1 死锁而现有手段未拦住的原因）；requirements-analyst：mock.py:235-237 响应头仍 str(v) 拼接不渲染 ${vars}，手册 7.9 未注明仅响应体可用（open_question 7 最小处置建议也未执行）；sqlglot 分支已执行但无显式裁决；迁移文件名 0012_ai_configs_data_market
  - 建议：给 AiAssistDrawer 三态补 Vitest 组件测试；手册 7.9 补'捕获变量仅响应体可用'；规划文档补 sqlglot 暂不引入裁决行；迁移文件名安全更名。
- **[P3] 生成中 bodyText/queryText/sampleVars 未禁用；切换会话残留输入；成功后不滚动；最长 5 分钟无取消途径**
  - ui-designer：:96/:100/:104 与 intent（:92）禁用集合不对齐（值已快照、仅误导）；:256-261 newConversation 不清三输入，可能被无意识带入新会话请求；:296 仅乐观消息后滚动、成功 push assistant 后不再滚动（420px 视口外）；bank.ts:146 超时 5 分钟 + 三路关闭全禁，用户最长被锁 5 分钟无中止（AbortController 可解）；onGenerate 无 catch 产生 unhandled rej
  - 建议：补 :disabled 对齐或表单区整体遮罩；newConversation 一并清空（或 placeholder 标注沿用）；成功 push 后追加 scrollThread()；提供生成中取消按钮；onGenerate 加空 catch。