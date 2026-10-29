# i18n 全量执行报告（P0–P5）

- 日期：2026-10-29
- 设计：`docs/superpowers/specs/2026-10-28-i18n-design.md`
- 分支：`m1-foundation`（相对 `main` 1628 个提交，其中 i18n 相关工作 40+ 个）
- 结论：**P0–P4 完成并可验证；P5 按设计原文「再评估」推迟**。下方逐项附实测证据。

## 1. 规模（实测）

| 项 | 数 | 来源 |
|---|---|---|
| 前端目录叶子键（中文） | 2507 | `node -e` 展平 `src/locales/zh-CN.ts` |
| 后端 `AppError` 建键 | 303 | `backend/scripts/i18n/errors_map.json` 的 `entries` |
| 其中静态调用点 | 290 | `python3 backend/scripts/i18n_errors.py extract` |
| 动态调用点（无键，允许） | 32 | 同上 |
| 模板诊断码 | 21（4 个 stable） | `backend/scripts/i18n/diagnostics_codes.json` |
| 校验诊断码 | 19（9 个 stable） | 同上 |
| 用户手册 | zh 3297 行 / en 3297 行，各 89 个 h2/h3 | `wc -l` + 守卫 |

## 2. 各阶段状态

### P0 / P1 / P2（前端全量迁移）— 已完成
- 2,507 条键中英 100% 对齐，`locales-parity` 守 7 类（键集合、叶子类型、参数名、空值、命名规范、英文无中文、每条可被 vue-i18n 编译）。
- CJK 棘轮：`no-hardcoded-cjk` 当前 91 条 / 基线 91 条 / 18 文件，0 超限。

### P3（错误契约）— 已完成，含本轮补的一个真缺口
- 后端 `AppError(code, message, *, key, params)`；响应体在有键时附加 `message_key`/`params`，无键时响应形状与迁移前逐字节一致（`errors.py:113-118`）。
- 中文 `message` 逐字不变：每批次用 `ast.unparse` 多重集对比 `git show HEAD:<path>` 验证，0 处漂移（`ai_knowledge.knowledge_for_error()` 按关键词匹配它）。
- 前端消费链：`appErrorText()` —— 有键且 `te(key)` → `t(key, params)`；否则回退中文 `message`；再否则 ''。
- 422 明细查表键为 `errors.validation.*`（设计 §6 命名）。
- 诊断码：`errors.template.<code>` / `errors.validate.<code>`，只给「文案唯一」的码建键。

**本轮审计发现的缺口（已修，提交 `093bb58`）**：后端 290 个键此前从未被前端消费，
英文界面会把中文 `message` 原样显示 —— P3 等于只做了一半。修复后新增 8 条断言钉住链路，
并做 4 个变异验证（摘掉消费 / 次序颠倒 / 假键显示键名 / 丢 params，各自变红对口的断言）。

### P4（用户手册双语）— 已完成
- `GET /api/v1/template/manual` 支持 `?lang=`、`Accept-Language`、`Vary: Accept-Language`、
  按 `(lang, path, mtime)` 缓存、英文缺失回退中文并回报 `lang: "zh-CN"`。
- 中文手册 34 个标题补 ASCII slug；旧中文 slug 全部进 `ANCHOR_ALIASES`（34 条，由 git 历史机械对位生成）。
- `docs/user-manual.en.md` 3297 行逐行镜像，分三段并行翻译后合并，由三处独立机械校验把关：
  行类型序列、标题层级+slug 逐位、围栏内代码部分逐字（示例值按规范保留中文）。
- `backend/scripts/audit_manual.py` 从长期 exit 1 转为 exit 0；原先登记 §7.10 的
  `strict` xfail 按其自身解除条件摘除。
- 部署：Dockerfile `COPY docs ./docs` + `.dockerignore` 不排手册，新增两条断言守着（有人加
  `docs/*.md` 排除规则时会红，而不是线上静默掉回中文）。

### P5（AI 回复语言 / 知识英文关键词 / `users.language`）— 推迟
按设计原文「P5 再评估：三项都要跑同一套基准，不能只靠'看起来能答'」。
当前未动的具体内容：系统提示词、`_BUILTIN_ENTRIES`、`knowledge_for_error` 的注入文本都是中文；
英文手册 §7 不进 AI 知识库。这是**已知限制**，需在发布说明与手册英文版写清。

## 3. 已知限制（诚实记录，未修）

1. **32 个动态 AppError 点无键**（25 个 `str(e)` + 7 个其它表达式）。逐个追溯到
   raise 点，message 全是我们写的中文，英文界面显示中文 —— 与设计 §6.2 一致，非缺陷。
2. **AI 上游错误会漏英文原文**：`services/ai_assist.py:1495 / 3372` 把
   `_upstream_detail()` 的返回值拼进 message，而上游 OpenAI 兼容错误体的
   `error.message` 是**供应商英文原文**。英文界面会看到
   「中文前缀 + 上游英文」混合文案（例：`上游 AI 服务返回 401：Incorrect API key
   provided——API Key 无效或未授权…`）。修法：给这条链路上键、上游原文降级为服务端日志。
   涉及 AI 错误契约，单独一轮做，不混进本次收口。
3. **ManualDrawer 未接 `manualSlug.ts` 真源、切换语言不重拉手册**（设计 §5.6 要求重拉并保留锚点）。
   原因：`ManualDrawer.vue` 正被并行会话修改，按纪律不动脏文件。补丁已写好待落地
   （import 真源 + `watch(locale)` 重拉 + 保留当前锚点）。当前行为：抽屉打开后切语言，
   内容仍是旧语言（关闭重开即正确）。
4. **前端 `client.ts` 的 `message_key` 消费**：`userFacingErrorText()` 已支持，`client.ts`
   已改为调用它（该改动属并行会话，已核对与我的实现兼容）。

## 4. 门禁清单（每条都跑过，附退出码）

| 守卫 | 覆盖 | 状态 |
|---|---|---|
| `frontend/scripts/locales-parity.test.mts` | 键集合/类型/参数/空值/命名/英文无中文/可编译 | EXIT=0 |
| `frontend/scripts/error-key-coverage.test.mts` | 303 条后端键两侧可渲染、zh 等于 template、en 含全部占位 | EXIT=0 |
| `frontend/scripts/diagnostics-key-coverage.test.mts` | 诊断码该有键的有、不该有的没有 | EXIT=0 |
| `frontend/scripts/error-text.test.mts` | 422 映射 + 传输层 + message_key 链（111 条） | EXIT=0 |
| `frontend/scripts/user-manual-i18n.test.mts` | 手册结构/slug/代码块/anchor/别名（11 条） | EXIT=0 |
| `frontend/scripts/no-hardcoded-cjk.test.mts` | CJK 棘轮 + allowlist 失效检测 | EXIT=0 |
| `frontend/scripts/i18n-key-usage.test.mts` | 目录键无死键 | EXIT=0 |
| `frontend/scripts/guards-registered.test.mts` | 每个 `*.test.mts` 都在 package.json 里 | EXIT=0 |
| `backend/tests/test_error_keys.py` | 静态点全建键、key 正则、params 与 f-string 槽位一致、builder 新鲜度 | 6 passed |
| `backend/tests/test_manual_i18n.py` | 语言解析/回退/Vary/缓存/镜像部署（18 条） | 18 passed |
| `backend/tests/test_manual_section_audit.py` | `audit_manual.py` 门禁全绿 | 4 passed |
| `npm run build` | vue-tsc + vite | BUILD_EXIT=0 |

## 5. 不属于本次改动的红（并行会话）

`asset-library-edit` / `page-style` / `project-vars` / `heading-hierarchy` / `mp-ops`
五个守卫当前为红，其测试文件与目标 `.vue` 都在并行会话的未提交 diff 里（已用
`git diff --stat` 确认）。本报告不认领也不修。
