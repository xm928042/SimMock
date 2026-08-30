# 第四轮（验证 P1 清零批）（round4）

- 评分：**7** | P0：0 | P1：2
- 评审对象：见 git 提交历史（每轮评审对应上一批修复提交）

## 执行摘要

第四轮评审（commit 35d6eed）核心结论：第三轮 3 条 P1 的行为层修复全部真实可信——mock.py detail 响应/日志分离、SQLite PRAGMA foreign_keys、SQL 会话按类型序列化+conversation_id 端到端，经 4 角色独立实测加首席质疑者代码级抽查交叉确认；SQLite 328+2skip 本人复跑全绿，MySQL 330×3 角色独立复跑，无套件回归。但首席质疑者亲自查证发现 2 条 P1：其一为存量安全洞——step_runner 闸门 -- 注释剥离不校验 MySQL「-- 后需空格」语义，SELECT 1--2 UNION SELECT LOAD_FILE/INTO OUTFILE 在真实 MySQL 8.0.44 放行并真实执行（检查对象 skeleton 与执行对象 cleaned 语义不一致，第一轮引入、前三轮四批修复均漏检）；其二为本批修复引入的回归——_safe_url 同步 gethostbyname 在 async _call_llm 栈内阻塞事件循环 5.00 秒（插桩确认），全 mock 服务共享 loop 即停摆。系统性短板是守卫缺失：6 项修复零测试落盘（OUTFILE/LOAD_FILE 对抗向量、PUT 409、pre_steps POST、detail 分离断言全为 0），PRAGMA 修复被 conftest 主动掩蔽，「修复=完成」的标准未达。另有 P2×8（内网 LLM 功能回退无文档、ALLOWLIST 手册-实现漂移、SQL 会话跨数据源/项目串话、gotoBank 配置闭环断裂、乐观消息残留、AI 网络层零覆盖、post_steps 半交付无裁决）。评分 7.0：行为修复扎实但 P1≠0、新引入回归、防护网为零，验证环境的进程脱节问题（旧 uvicorn 复现已修 bug）提示验收前须核对运行代码与 HEAD 一致。

## 确认修复

- ✅ mock.py detail 响应/日志分离（第三轮 P1①）（确认修复（fixed-verified））
- ✅ _append_messages 按会话类型序列化 + conversation_id 前端透传（第三轮 P1②）（确认修复（fixed-verified，守卫缺失））
- ✅ db.py 生产 SQLite PRAGMA foreign_keys=ON（第三轮 P1③）（确认修复（fixed-verified，被测试环境掩蔽））
- ✅ VariableUpdate 补 name + PUT 改名 409 兜底（确认修复（fixed-verified，无守卫））
- ✅ create_example 补 pre_steps（确认修复（fixed-verified，无守卫））
- ✅ 闸门 OUTFILE/LOAD_FILE 词边界 + REPLACE INTO 精确匹配（部分修复（partially-fixed，首席质疑者复现 P1 绕过））
- ✅ resolve_ai_settings 捕获解密异常转 400（确认修复（fixed-verified））
- ✅ _call_llm/test_connectivity 出站过 _safe_url（SSRF）（部分修复（partially-fixed，引入 DNS 阻塞 P1 回归 + 内网 LLM 功能回退））
- ✅ 前端快照守卫拆写（moved 变量）（确认修复（fixed-verified））
- ✅ 抽屉 generating 防误关（部分修复（partially-fixed，三条误关路径堵两条））
- ✅ gotoBank 按钮真实可达（AI 未启用 banner）（部分修复（partially-fixed））

## 剩余问题

- **[P1] 闸门 -- 注释语义偏差：MySQL 数据源只读闸门可被完全绕过（LOAD_FILE 读文件/INTO OUTFILE 写文件）**
  - 首席质疑者完整复现：validate_readonly_sql 对 SELECT 1--2 UNION SELECT LOAD_FILE('/etc/hostname') 与 INTO OUTFILE 载荷均放行（skeleton='SELECT 1 '，攻击段全被剥掉）；真实 MySQL 8.0.44 实测 SELECT 1--2=3 确认非注释语义，闸门放行后 step_runner.py:203 cur.execute(clean_sql) 原样发送真实执行成功。影响链：bank-oper
  - 建议：对齐 MySQL 语义：仅当 -- 后跟空白或行尾才视为注释（否则让 - 进入 skeleton 即被既有 LOAD_FILE/OUTFILE 检查拦截）；同时在 tests/ 固化本轮全部对抗向量（含 -- 变体），修复后用真实 MySQL 复验。
- **[P1] _safe_url 同步 DNS 解析阻塞事件循环：async _call_llm/test_connectivity 中 gethostbyname 停摆全 mock 服务 5 秒**
  - 插桩证明：gethostbyname 在 _call_llm async 执行栈内（ai_assist.py:513 → http_fns.py:42）同步阻塞 5.00s；对照实验心跳探针捕捉 5.06s 停摆（time.sleep(2) 对照 2.06s 证明探针有效）。DNS 失败被报为「SSRF 防护」误导用户（域名拼错≠私网攻击）。触发面：不可解析域名（.local 走 mDNS 5s 超时最慢；.invalid 0.03s），ai_env fixture 正用 fake-ai.loc
  - 建议：_is_private 的 DNS 解析包 asyncio.to_thread（或预解析缓存）；DNS 失败与私网分别报错文案。
- **[P2] AI 配置指向内网/本地 LLM（Ollama/vLLM）被 SSRF 收紧整体拒绝，无文档无逃生门——修复引入的功能回退**
  - _call_llm/test_connectivity 候选过滤全拒私网/环回（product-engineer 实测 127.0.0.1:11434 被拒）；本平台是内网自托管 Mock 工具，Ollama/内网 vLLM/公司网关是主场景。手册 7.10 无「必须公网」提示，提交信息未披露取舍。威胁模型上 AI 配置有 _can_manage 权限门槛，SSRF 面远窄于免认证 mock 模板。
  - 建议：三选一：恢复内网放行（权限兜底）/ 部署开关 MOCKAPI_AI_ALLOW_PRIVATE / 手册与错误文案明示限制。可与 MOCKAPI_HTTP_ALLOWLIST 实现合并处置。
- **[P2] 手册 774 行承诺的 MOCKAPI_HTTP_ALLOWLIST 后端零实现（文档-实现漂移）**
  - docs/user-manual.md:774「联系管理员调 MOCKAPI_HTTP_ALLOWLIST」；首席质疑者 grep backend/app/ 仅命中 CORS allowlist（config.py:49），http_fns 无白名单参数。管理员按手册配置无效，前三轮未发现。
  - 建议：实现白名单网段参数（模板 http_get 与 AI 出站共用，同时解决内网 LLM 与内网回调）或删改手册明示不支持。
- **[P2] SQL 会话跨项目 404 / 跨数据源串话：aiSqlConvId 不随上下文重置，后端不校验会话归属**
  - DataBankDrawer.vue 无任何 watch；跨项目切换后 aiSqlConvId 保留旧值 → 后端 project_id 过滤 404 弹给用户；同项目切数据源则旧数据源对话历史混入新数据源生成上下文（AIConversation 无 datasource 字段无法校验）。后端 _load_history 只校验 kind。
  - 建议：watch projectId 与 opForm.datasource_id 变化重置 aiSqlConvId/aiSqlResult；AIConversation 增加 datasource_id 并校验一致性。
- **[P2] gotoBank 配置闭环断裂 + 落点偏差：AI 抽屉 banner 假「未启用」，银行抽屉不定位 AI 配置 Tab**
  - loadStatus 仅组件 setup 调用（AiAssistDrawer.vue:200-210）；银行抽屉默认落「数据源」Tab 与文案指引的「AI 配置」Tab 不一致（无 initialTab prop）。
  - 建议：watch 银行抽屉关闭事件重跑 loadStatus；gotoBank 携带目标 tab 参数直达 AI 配置 Tab。
- **[P2] AI 生成 HTTP 失败后乐观消息幽灵残留，二次生成产生重复用户消息**
  - AiAssistDrawer.vue:284-286 乐观消息 push 在 try 外，HTTP 失败不回滚；'pending-u' 固定 id + findIndex 替换逻辑使下次生成命中旧残留产生双条用户消息；intent 输入框生成中可编辑致前端展示与落库不一致。
  - 建议：push 移入 try 并在失败路径按 pendingUserId 清理；发送时快照 sentIntent；生成中禁用 intent 输入框。
- **[P2] 第四批 6 项修复全部无守卫测试，PRAGMA 修复被 conftest 主动掩蔽（回滚不可检测）**
  - tests/ 中 OUTFILE/LOAD_FILE/DUMPFILE 向量 0 条（首席质疑者 grep 确认）、test_readonly_sql_gate 仅 6 个旧向量、bank-variables PUT 零测试、pre_steps POST 零断言、detail 分离零断言；qa 实验性禁用 db.py listener 后 test_audit 依然全绿——修复回滚不可检测。闸门是安全边界，核心脚本需测试保护的守则未兑现。
  - 建议：把本轮评审验证的全部向量与行为断言落成 tests/ 守卫（闸门向量、PUT 409、pre_steps 回读、detail 不在响应、PRAGMA 对生产 engine 断言）；闸门改动必须双库+向量全绿。
- **[P2] post_steps 零实现且无裁决/defer 记录——产品定位第 4 条「前置/后置对齐 Postman」半交付**
  - grep post_steps 于 backend/app、frontend/src、docs 全部零命中（首席质疑者确认）；digest 产品定位第 4 条「前置/后置交互形态对齐 Postman」只交付前置半边，第一轮 open_question 无任何裁决记录。
  - 建议：产品侧明确裁决：归 R3 则在手册与迭代规划写明；属 MVP 遗漏则单独立项补声明式后置块（纯本地操作先行，外部写操作仍门控）。
- **[P2] AI 网络层真实链路零覆盖：_chat_url_candidates/_safe_url/test_connectivity 行为零直接测试**
  - qa 零引用确认；test-connectivity 仅权限测试。本批最核心的安全修复处于无保护状态，恰是「修 A 破 B」最易复发处（本批 DNS 阻塞 P1 即为其一）。
  - 建议：补私网/不可解析 base_url 的 _call_llm/test_connectivity 守卫测试；_chat_url_candidates 纯函数单测；test_connectivity 用 httpx MockTransport 覆盖 200/401/降级三分支。
- **[P3] render_failed 分支 message 原样外发免认证调用者（暴露模板内部结构）**
  - str(e) 暴露模板引用的命名空间/变量名（'db' is undefined 等），与 detail 分离同面残留（首席质疑者在 mock.py:348 直接看到 str(render_failed) 外发）。
  - 建议：render_failed 分支复用 log_payload 机制：响应体只给通用文案，str(render_failed) 移入日志。
- **[P3] LOAD_FILE 裸子串匹配误拦合法标识符 + mock 500 error_payload 外发内部递增 ID（api_id/example_id）**
  - 首席质疑者实测 SELECT my_load_file_x 被误拦（commit 声称不再误伤——OUTFILE 侧修了 LOAD_FILE 侧没修）；mock.py:340-341 api_id/example_id 外发。
  - 建议：LOAD_FILE 改词边界正则 r"\bLOAD_FILE\s*\("；api_id/example_id 移入 log_payload。
- **[P3] VariableUpdate 显式 name=null 返回误导性 409「变量名已存在」（应为 422）**
  - bank.py:337-338 直接 setattr，name=None 写 NOT NULL 列触发 IntegrityError 被改名冲突分支吞掉。
  - 建议：setattr 前过滤 None 值键，或 schema 拒绝显式 null。
- **[P3] moved 提示在非竞态路径必弹 + 运行中 uvicorn 进程落后 HEAD（验证环境与运行环境脱节）**
  - AiAssistDrawer.vue:340 moved 在新会话首生成必为 true；旧进程在 35d6eed 前启动可复现已修 bug，验证结论在运行环境不成立。
  - 建议：区分场景提示；dev 启动加 --reload 或部署脚本加版本自检；评审前核对进程与 HEAD 一致性。
- **[P3] SQL 会话无历史列表 UI 且无「新会话」出口，抽屉重开后历史不可达、换数据源旧会话仍透传**
  - aiSqlConvId 唯一赋值点在成功后无归零；GET /ai/conversations?kind=sql 后端契约已就绪仅前端未消费（requirements/qa 双方确认）。
  - 建议：打开对话框时 datasource 变化即重置；加「新会话」按钮；复用会话下拉端点加 kind=sql 历史列表（后端零改动）。
- **[P3] 前三轮遗留 P3 未动：issue 19/21/22 无进展、响应头变量不可用无手册明示、操作缺数据源无 UI 标记**
  - requirements-analyst 逐项审计：issue 19（应用不自动保存无 isDirty 拦截）、21（addPreStep 默认选第一个操作+无排序控件）、22（四张资产表无加载态）均不在任何 roadmap 波次；headers 渲染/变量仅响应体可用的手册明示建议未落实。
  - 建议：产品拍板：自动保存或 isDirty 确认弹窗；op_id 默认 null+placeholder+↑↓ 排序；reload 加 loading+空态引导；手册 7.9 补一句变量作用范围明示。
- **[P3] MySQL 测试基线对并发/环境扰动脆弱（多评审并行时给出误导性红）**
  - qa 实测首轮 5 failed+104 errors（1050 表已存在/跨 loop RuntimeError）未复现，conftest.py 注释自认 aiomysql 跨 loop 脆弱；product-engineer 首轮 MySQL 大面积失败为多评审并发共用实例干扰。
  - 建议：MySQL 基线跑法文档化（独立库前缀+并行锁）或 per-test 独立 engine。