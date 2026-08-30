# 提交归属勘误表（回应第七轮评审 P1「message 归属虚报」）

第七轮评审经 git log -S 实证：a396f89/be0c875 两个提交的 message 存在系统性归属虚报
（旧批成果重复认领、基线数字漂移）。本勘误表为每条虚报给出真实归属，作为可追溯记录。
今后提交纪律：message 每条声称必须对应本提交 diff 的具体 hunk；历史背景与本次增量分栏。

## a396f89（"AI 服务层修复批"）实际内容 vs 宣称

| message 宣称 | 真实归属 |
|---|---|
| reason 预初始化（空白 base_url 400） | ✅ 本提交（+1 行） |
| 回喂去重（不产生连续同 role） | ✅ 本提交（删 2 处 append） |
| 出站 SSRF to_thread 异步化 / ALLOW_PRIVATE_URLS 开关 / DNS-私网分开报错 | ❌ 第四轮 75cd7a0 已落（git log -S 证实） |
| SQL 会话 _load_history kind="sql" | ❌ 第二轮 97e407d 已落 |
| _append_messages 按会话类型序列化 | ❌ 第三轮 35d6eed 已落 |
| 消息端点 limit 最新 200 | ❌ e4a6906（同批早 2 分钟提交）已落 |
| "双库全量 361+2skip" | ❌ 实测 367+2skip（漂移 6 条） |

## be0c875（"闸门 -- 注释语义对齐"）实际内容 vs 宣称

| message 宣称 | 真实归属 |
|---|---|
| -- 判定 ASCII 空白精确化（NBSP 加固） | ✅ 本提交（唯一真实增量） |
| LOCK IN SHARE MODE 拒绝 | ✅ 本提交（_SQL_LOCK_RE） |
| -- 语义首修（后跟空白才是注释） | ❌ 第四轮 75cd7a0 已落 |
| LOAD_FILE 词边界 \bLOAD_FILE\s*\( | ❌ 第四轮 75cd7a0 已落 |
| "守卫 31 条向量" | ❌ 29 条为 75cd7a0 落盘 + 2 条 e4a6906；本提交零测试改动 |
| "双库全量 361+2skip" | ❌ 实测 367+2skip |

## e4a6906（"第六轮评审批"）—— 首条宣称空

- message 首条「P1 死锁真修」为空宣称（stat 仅 backend 3 文件，前端修复在其后
  3 分钟的 f530e32）；limit 方向/base_url 校验/解密 400/守卫 4 条真实落盘 ✓
