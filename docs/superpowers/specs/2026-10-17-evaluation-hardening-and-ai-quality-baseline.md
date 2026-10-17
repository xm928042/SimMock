# 求值层加固（2026-10-17）与 AI 质量线基线

> 状态：求值层加固**已完成并收口**；AI 生成质量线**未开始**（本文记录入口与已知存量）。
> 相关提交：`eab3240..` 之后 30+ 个 commit（详见 `git log`）。

## 1. 求值层加固：七版静态判据 → 进程隔离

### 1.1 问题

模板/正则/表达式都是**用户可控**的，而它们的成本可以全部落在**一次 C 调用**里
（`10**100000000` 302s、`"a"*1e9` 7.4s/1GB、`(a+)+$` 配 30 字符数十秒）。
这些调用**持有 GIL**，在事件循环线程里跑会冻住所有用户。

### 1.2 走过的弯路（必读）

静态判据连写七版，**每版都被下一轮审计用构造输入打穿**：

| 版本 | 判据 | 被什么打穿 |
|---|---|---|
| 1 | 分隔符启发式 | `(?:a+a)+`（分隔符落在变体字母表里） |
| 2 | 定长 body | `(?:(?=(?:a+)+$)a)+`（零宽断言藏炸弹） |
| 3 | 乘积预算 | `(?:a?){30}`（乘积 30，真实 2^30） |
| 4 | 变体数上界 | `(?:(?:a?){16}){2}`（内层代价不乘外层） |
| 5 | 结构 S | `a*a*a*b`（顺序重复重叠） |
| 6 | 序列 S2 | `a*aa*b`（必耗字符重置不查字母表） |
| 7 | （未及实施） | — |

**根因**：估算模型要对**输入空间**做论证，而它做不到。

### 1.3 最终架构

- `app/services/render_isolated.py`：模板渲染（body / 响应头批量 / lint / preview / try /
  validate）进 2 个常驻 spawn worker，硬超时 kill + 重建；**常驻 + ready 握手**。
- `app/services/regex_isolated.py`：用户正则求值（regex path / **template 生成的正则** /
  matches / capture search+finditer）进**独立** 2-worker 池；250ms 硬超时；**逐条回传**
  （一条病态不拖垮整批）；**运行时黑名单**（超时的 pattern TTL 300s 内直接拒，零 worker 占用）。
- **调用方必须离开事件循环**：`match_request` / `shadow_preview` / `split_captures` /
  `bank-jsonpath-test` 全部 `asyncio.to_thread` —— 子进程挡的是"无限卡死"，`conn.poll`
  是同步的，在 loop 里调仍会冻 250ms+。
- **静态判据只留在保存期**（快速反馈，可以误杀，不再承担安全职责）：
  `ensure_safe_regex` / `ensure_compilable_regex` / `_regex_trial_safe`；
  启动期 `audit_existing_regexes` 列出存量里被标记的规则。

### 1.4 收敛出的原则（比代码更重要）

1. **把"需要证明的性质"换成"不需要证明的机制"**：结构约束（长度/条数）一眼可验；
   子进程 kill 由内核保证；`to_thread` 一眼可验。凡需要"对输入空间论证"的修法都会漂。
2. **隔离"执行"之外还要隔离"等待"**：`conn.poll` 同步阻塞，必须离开 loop。
3. **派生可执行物**：漏的往往不是"用户写的正则"，而是"由用户输入**生成**的"——
   `match_type=template` 生成的正则就是第 25 轮才抓到的 P0。枚举所有"用户输入 → 编译/求值"的面。
4. **加约束要问两句**：① 新数据怎么进；② **存量怎么绕过它**（schema 只保护新数据）。
5. **拒绝要可观测**：保存期 400 + 改写方向；运行时拒绝打 **error** 级日志；启动期清单。

### 1.5 已知残留（诚实记录）

- `/template/preview` 的变量引用提取、`_walk_validate` 的 JSON 解析仍在父进程
  （有长度上限 1MB / 512KB，线性）。
- capture 的保存期只有静态判据（试跑要进 pydantic 校验器，会阻塞请求解析）。
- 超大文档的 capture 有界返回 `[]`（`finditer` 被 250ms 超时截断）。
- `regex_isolated` 的 `shutdown()` 未接 lifespan（仅测试调用）。

### 1.6 验证命令

```bash
cd backend
# 纯逻辑（无 DB）
.venv/bin/python -m pytest tests benchmark/tests -q --noconftest
# DB 层：用**独立库**避免并行会话撞库
docker exec mockapi-mysql mysql -uroot -proot -e "CREATE DATABASE IF NOT EXISTS mockapi_test_x;"
MOCKAPI_TEST_DB_URL='mysql+aiomysql://root:root@127.0.0.1:13306/mockapi_test_x' \
  .venv/bin/python -m pytest tests/test_apis.py tests/test_mock_template.py ...
```

## 2. AI 生成质量线：入口与基线（未开始）

### 2.1 入口

| 位置 | 作用 |
|---|---|
| `app/services/ai_assist.py::build_system_prompt` / `build_sql_system_prompt` | 提示词 |
| `app/services/ai_assist.py::lint_template` | 静态检查（已进子进程） |
| `app/services/ai_knowledge.py::knowledge_for_error` | 错误回喂（含 `origin` 分派） |
| `app/services/ai_assist.py::validate_template` | 本地试运行（已进子进程） |
| `benchmark/`（31 条参考用例 + `golden_prompts.json`） | 质量基准 |

设计文档：`docs/superpowers/specs/2026-10-15-ai-assist-quality-loop-design.md`（614 行，未变）。

### 2.2 已知存量（需要产品决策，不是 bug）

| 项 | 现状 | 修法二选一 | **验收标准** |
|---|---|---|---|
| 31 条参考模板在默认 ctx 下 **8 条失败** | 前端预览不发 `headers` / `path_params` | 前端补字段 / 预览造默认值 | 改完后 `validate_template` 在默认 ctx 下 **≥29/31 通过**，且**不引入**新的预览/真跑分歧 |
| `${path.month\|length}` 预览/真跑分歧 | 真跑 `expression_error`、预览 `undefined_variable` | 同上 | 两侧**错误码一致**（都 `undefined_variable` 或都 `expression_error`） |
| `faker_locale` 预览 vs 真跑 | 已修过一轮 | — | 回归守卫在 `test_preview_vs_real_divergence.py` |

> **没有验收标准的存量，修起来会变成"改到看起来对为止"** —— 这正是七版判据的教训。

### 2.3 验证状态

- 提示词快照与当前提示词一致：**已验证**（2026-10-17 20:38，`8ca916b` 上
  `pytest benchmark/tests/test_variants.py` → **19 passed**）。
- 31 条用例的**实际生成质量**：**阻塞 —— 环境不可用**（需要 Deepseek/GLM + MySQL；
  本会话 MySQL 全程 `Connection refused`）。**不是"跑一下就能验"的待办。**
