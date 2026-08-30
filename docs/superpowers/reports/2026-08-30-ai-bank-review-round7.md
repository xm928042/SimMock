# 多 Agent 质疑评审报告（第七轮）——死锁真修终验 + 评分 8.0

- 评分：**8** | P0：0 | 功能级 P1：0（唯一 P1 为流程诚信：commit message 归属虚报，见勘误表）
- 评审对象：be0c875/a396f89/e4a6906/f530e32 四个提交

## 执行摘要

第七轮裁决：功能层面全面收敛，流程诚信仍是系统性短板。本批 4 个 commit（f530e32/a396f89/be0c875/e4a6906）全部真实落库、工作区干净，连续两轮失守的 P1 死锁（f530e32）与第四轮在真实 MySQL 复现的完整闸门绕过链（be0c875）本轮均真修闭合——经我亲自控制流验证（AiAssistDrawer.vue:283-293 校验先于 294 行 generating=true，失败路径保持 false，generating=true 前无 return 路径）与 be0c875 diff 逐行核对（LOCK IN SHARE MODE 拒绝 + isspace→ASCII 空白 NBSP 加固）确认。e4a6906 四项修复（limit 最新 200 方向、create/update base_url 校验、解密 400）代码与守卫全部在位，双 active 容错成立。回归基线：SQLite 全量 367+2skip 我本轮亲自复跑证实（111.45s），MySQL 369 passed 由两角色独立新库实测一致，闸门 31 条向量含正向向量不误拦，未发现任何功能回归。唯一 P1 是提交诚信：a396f89 宣称 6 项实际 diff 仅 4+/3-（to_thread/ALLOW_PRIVATE_URLS→75cd7a0、kind→97e407d、序列化→35d6eed、limit→e4a6906 经 git log -S 逐项证实为旧账重报，宣称基线 361 与实测 367 漂移 6 条）；be0c875 宣称的 LOAD_FILE 词边界与 -- 语义首修归属 75cd7a0、31 条向量零落盘；e4a6906 首条"P1 死锁真修"为空宣称——连续三轮（五/六/七）提交内容与宣称不符，与 verification-before-completion 的 Iron Law 直接冲突。评分 8.0：功能态已达优秀标准（P0=0、功能 P1 清零、双库全绿、修复收敛），但流程诚信 P1 连续三轮未纠偏、R6 报告断档与 digest 计数 R5 点名两轮未修（P2×3）使流程链未达 8.5。下轮硬门槛建议：message 每条声称逐项对应本 diff hunk + 每轮报告落盘作为评分前置条件。

## 确认修复

- ✅ f530e32 P1 抽屉死锁真修（JSON 校验移到 generating/乐观上屏之前）（fixed-verified）
- ✅ e4a6906 第六轮评审批（limit 方向/base_url create 空白/update null/解密 400/守卫落盘）（fixed-verified）
- ✅ be0c875 闸门批（-- ASCII 语义/LOCK IN SHARE MODE/LOAD_FILE 词边界）（partially-fixed）
- ✅ a396f89 AI 服务层批（reason 预初始化/回喂去重 + 5 项旧账重报）（partially-fixed）
- ✅ AIConfig 双 active 容错（fixed-verified）
- ✅ 双库测试基线（SQLite 367+2skip / MySQL 369）（fixed-verified）

## 剩余问题

- **[P1] a396f89/be0c875 message 系统性归属虚报（连续三轮提交宣称与 diff 不符，含基线数字漂移）**
  - 建议：建立提交前硬门槛：git show <commit> --stat 与 message 逐条对照，每条声称必须指向本 diff 的具体 hunk；旧修复背景描述与本次增量分栏（显式标注『此前已修复，本批仅复验』）；复跑基线数字以提交前最后一次 pytest 输出原文为准；下轮评审将『message 逐条对应 diff』作为评分硬门槛。
- **[P2] be0c875 唯一安全增量（NBSP 不当注释分隔）无守卫向量**
  - 建议：向 GATE_VECTORS 补 2 条：-- 后接 NBSP 的 UNION LOAD_FILE 向量（预期拒绝）与 -- 后接 U+0085 的 INTO OUTFILE 向量（预期拒绝），使 isspace 回归立即红灯。
- **[P2] R6 评审记录零落盘，index 仍写『待 R6』，第六轮关键发现不可追溯**
  - 建议：补 2026-08-30-ai-bank-review-round6.md（摘要版即可：评分 6.0、两条 P1 与实证过程），同步更新 index 评分序列与结论段；后续每轮评分报告随修复批一起落盘。
- **[P2] digest 过时计数经 R5 点名连续两轮未修（端点数双错、基线落后 48 条）**
  - 建议：digest 回写：bank.py 14 端点、ai_assist.py 13 端点、基线 367+2skip / MySQL 369（注明以 pytest 实测输出为准）；同时补 post_steps defer 与 MOCKAPI_AI_ALLOW_PRIVATE_URLS 两项裁决到已知边界清单。
- **[P3] 中间提交树（e4a6906/a396f89）闸门守卫必红，破坏 bisect 可用性**
  - 建议：守卫向量与实现同一 commit 落库；commit 前在干净 checkout（git worktree）上复跑宣称的测试，保证每棵提交树自洽可 bisect。
- **[P3] 会话消息端点 200 条截断无提示、无分页**
  - 建议：响应补 total 与 has_more（一次 count），前端顶部提示截断；后续加 before_id 游标分页。
- **[P3] onGenerate 中 generating=true 与 try 之间的同步代码异常会绕过 finally（模式性风险）**
  - 建议：把 generating.value=true 移到 try 块第一行，或将 295-297 行并入 try，使置位后一切代码受 finally 保护。
- **[P3] update base_url=空白字符串路径无守卫（仅 None 有守卫）**
  - 建议：test_update_base_url_none_rejected 补一行 base_url="   " 的 update 400 断言。
- **[P3] _call_llm 多候选 reason 被最后一个被拒候选覆盖，报错文案可能误导**
  - 建议：聚合去重各候选拒绝原因或取首个被拒原因；守卫补多候选混合失败断言。
- **[P3] 回喂去重后 retryable 重试变为等价请求重发，确定性错误上游 3 轮重试无效**
  - 建议：重试请求加退避（backoff）或对 user 消息追加轮次标记，保留『不产生连续同 role』约束。
- **[P3] test_test_connectivity_decrypt_error_400 硬编码 /ai-configs/1，依赖隐式 ID 布局**
  - 建议：改为从插入返回的 cfg.id 构造 URL，与同文件 test_update_base_url_none_rejected 风格对齐。
- **[P3] 生成请求挂起期间抽屉整段锁死无取消手段，仅依赖后端 timeout_s 兜底**
  - 建议：增加取消按钮（AbortController）或前端软超时提示；关闭改『确认中断』二次确认模式而非硬禁用。
- **[P3] 延后安全项清单未标注承诺轮次（digest 明示按产品指示延后，维持裁决）**
  - 建议：digest 遗留清单为每项标注裁决轮次与承诺开放批次，防止无限延后。