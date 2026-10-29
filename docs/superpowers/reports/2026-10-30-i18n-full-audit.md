# i18n 完整审计报告（2026-10-30）

两个 subagent 并行审计（前端漏翻 / 后端异常信息），本文件是结论与处置。

## 一、后端审计：契约现状（已核实）

| 项 | 实测 |
|---|---|
| `errors_map.json` 键数 | 330 |
| AppError 调用点 | 422 处，其中 **392 处带 `key=`**，30 处无键（`keyless_baseline.json` 登记） |
| 动态文案 `str(e)` | 31 处，全部在 allowlist；**逐个溯源确认无一条泄漏供应商英文** |
| 诊断码 | template 21 / validate 18；stable 14 已建键，dynamic 25 按设计不建键 |
| 守卫 | `test_error_keys.py` + `test_error_key_ratchet.py` 11 passed |
| `HTTPException` 全仓 | 仅 2 处，detail 都是英文（`metrics.py`） |

**结论：AppError 主链已封口。** 剩余漏翻集中在「绕过 AppError 的五个侧面」。

## 二、本轮已修（后端）

`list_categories()` 补 `label_en`（10 个分类页签）—— commit `639be04`。

## 三、确认漏翻、但**被并行会话阻塞**（不碰）

前端 8 个文件共 58 条，全都有未提交改动：

| 文件 | 条数 | 暴露面 |
|---|---|---|
| `WorkbenchHome.vue` | 8 | 工作台空态页**完全没用 useI18n**，新用户第一屏整屏中文 |
| `GlobalSearch.vue` | 6+1 | 全站常驻左侧搜索 |
| `KvEditor.vue` | 6 | 被 ExampleEditor/TryRequestCard/BodyKvRows/VarInput 四处复用 |
| `FunctionLibrary.vue` | 15 | 函数库抽屉整页中文，含试运行器长说明与错误提示 |
| `ImagePreviewCard.vue` | 7 | 图片预览四种常见态全中文 |
| `CodeExpandDialog.vue` | 5 | 代码放大弹窗，四处共用 |
| `ManualDrawer.vue` | 7 | 手册抽屉，含 2 条 markdown 错误串直渲染进 DOM |
| `FallbackKvList.vue` | 4 | 变量回退列表 |

**联动前提**：`FunctionLibrary.vue` / `ProjectSettingsView` 需要 **locale-change refetch**，
否则后端元数据（`label_en` 等）切语言不刷新，改了也白改。

## 四、后端剩余漏翻（按优先级，均为干净文件可修）

### P0 — 用户一进设置就看到（建议下一轮）
1. `faker_locales.py` 93 个 locale 缺 `label_en` / `deprecated_en`（`_BASE` 56 + `_REGION` 74 + `_OVERRIDE` 11 = 141 条翻译）。
   消费方 `ProjectSettingsView.vue:100,106` 直接渲染下拉。
   **阻塞原因**：141 条国名/语言名的英文翻译需要准确数据，不能猜；属翻译工作量不是代码缺陷。
2. `manual.py` `FunctionMeta.description` 407 条缺 `description_en`（346 条 `faker_doc.py` 生成 + 80 条手写）。
   设计 §6.5 已拍板核心纳入，估 4-5 翻译人日。

### P1 — 主路径错误（出现频率高）
3. `services/ai_assist.py:727,736,752,761,758` — 4 条 `disabled_reason` + `"环境变量"` name，
   `AiSourceSelect.vue:24,28` 直接渲染。**5 条，一次性能修完**。
4. `validate_match_regexes` 4 条 ValueError（上游 `examples.py:195,236,351,413` + `port.py:869`）——
   响应模板 matches 写错时的主路径报错。
5. `validate_capture_rules` 3 条 ValueError（`bank.py:759,805,1327`）—— 数据银行保存主路径。
6. `schemas/project.py` 19 条 validator ValueError（透传 12 + CORS 7）—— 项目设置高级 Tab 保存即 422。
   这条是 `errorText.ts` 明确知道但不翻译的 `value_error` 类型。

### P2 — 单点
7. `mock.py:1798,1811` 前置/后置步骤失败的中文 detail（TryRunner 已译 `preFailed`，
   但非 TryRunner 的 API 消费者看到中文）。
8. `bank.py:2262` `{"reason": "变量不存在"}`（`ProjectVarsView.vue:672` 拼进 ElMessage.error）。
9. `routers/ai_assist.py:1257,1262` `"已停止生成"`。
10. `template_tools.py:1516` `output_too_large` 是**手写的第二处**，AST 清单没覆盖到。
11. `services/ai_assist.py:2461` `_protocol_label` `"OpenAI 对话"`。
12. `refs_for_save_template` 的「未闭合占位符」（覆盖 `examples.py:758` 克隆 +
    `example_versions.py:207` 回滚两个入口，一个键即可）。
13. `datasource_presets.py:100,131` except 后丢掉上游已有的 key，应直接转发。
14. `routers/port.py:1072` `{"name": "默认响应"}` 未用已有的 `default_example_name(locale)`。

### 明确不修（已核实）
- 72 处 `Field(description="中文")`：只进 `/openapi.json`，前端无消费点。
- `ai_assist.py:732,748` `name: row.name`：用户数据，按设计不译。
- 3 条 params 夹带中文已在 `cjk_params_baseline.json` 登记。

## 五、前端守卫全量状态（不短路跑法，实测）

`npm test` 是 `&&` 链，`page-style`（第 26 段）一红，**后面 47 个守卫从没跑过**。
改用逐段跑：前 25 段（含本轮改的全部 i18n 守卫）全绿；
第 26 段起 15 条红，**全部来自 4 个守卫、全部是并行会话未提交的 WIP**：

| 守卫 | 红 | 归属 |
|---|---|---|
| `page-style` | 1 | AuditLogsView 查询栏「重置」按钮（另一分支功能） |
| `token-drift` | 2 | `--mp-color-*` 回退值 54→55，增量属别人未提交的用法 |
| `heading-hierarchy` | 2 | LogDetailDrawer 标题层级改造 |
| `mp-ops` | 9 | 「交付方式拆列」「资源类型收起」「三个统计图」等未提交改造 |

**这些不是 i18n 的债，刻意不动** —— 改它们等于替别人定验收标准。

---

## 六、P1 第 6 项的处置：schema validator 文案（defer，附方案）

`schemas/*.py` 共 **51 处** `raise ValueError("中文")`，且**只分布在 6 个文件**
（2026-10-30 下午实测 `grep -c`，修正本报告初版的 85 处与「+ 其余」）：

| 文件 | 处数 |
|---|---|
| `project.py` | 19 |
| `api.py` | 13 |
| `example.py` | 8 |
| `bank.py` | 5 |
| `user.py` | 5 |
| `auth.py` | 1 |

它们走 FastAPI 422：

```
app/errors.py:96 剥掉 "Value error, " 前缀 → detail[i].msg = 我们的中文
frontend/src/utils/errorText.ts:184  case 'value_error': return ownMessage(item.msg)
                                              ↑ 原样透传，所以英文界面必掉中文
```

**为什么本轮不修**（不是懒，是风险面）：
1. 51 处横跨 6 个文件，只改一处不解决类别问题（「一个样本堵不住一类」）。
2. 正解要让 validator 带机器码，而 Pydantic 2.9 只能靠 `PydanticCustomError`
   改 `type` 字段 —— 这会动到 `errorText.ts` 的分发逻辑与**全部既有 422 测试**
   （`error-text.test.mts` 136 条断言里有一批钉着 `type` 与 msg 的关系）。
3. 属架构变更，该有独立 spec + 计划，不该塞在 i18n 补漏里。

**建议方案（下一轮独立做）**：
- 后端：新增 `app/schemas/i18n.py`，提供 `raise_i18n(code, zh, **params)`，
  内部抛 `PydanticCustomError(error_type=code, message_template=zh, ctx=params)`；
  响应侧 `app/errors.py` 把 `type` 原样带回（已经是了）。
- 前端：`errorText.ts` 的 `value_error` 分支改成「先查 `errors.schema.<type>`，
  查不到再回落 `ownMessage(msg)`」—— 回落保证老接口不破。
- 顺序：先做 2 个高频文件（project.py 19 条 + api.py 13 条），
  验证不回归后再铺开；每批配「zh 值 = 后端原文」的静态守卫（照本轮
  test_ai_source_disabled_reason_keys_exist 的写法）。

---

## 六·补：P1 第 6 项 defer 方案的可行性实测（2026-10-30 下午）

原方案写「内部抛 `PydanticCustomError(error_type=code, message_template=zh, ctx=params)`」。
**这条技术路径实测可行**，且发现一个原方案没写的关键约束：

```
$ python3 -c "…field_validator 抛 PydanticCustomError('my_code','我的中文文案 {v}',{'v':1})…"
errors: [{'type': 'my_code', 'loc': ('x',), 'msg': '我的中文文案 1',
          'input': 1, 'ctx': {'v': 1}}]
```

三点结论（pydantic 2.9.2 实测）：

1. `type` 确实变成自定义码，且 `app/errors.py:132` 的 422 handler 原样保留
   `detail` 的 `type` / `loc` / `ctx` —— 前端拿得到码与原始参数。
2. **`msg` 已被 pydantic 插值**（上面是 `我的中文文案 1`，不是模板）。
   所以前端**不能**把 `msg` 当模板用；`ownMessage(item.msg)` 那类「原文透传」
   的回落仍可用（中文能过 `ENGINE_TEXT_RE`），但它给的是中文。
3. 因此前端按键渲染时，模板占位名必须与 `PydanticCustomError` 的 **`ctx` 键名**
   一致（`{v}` ↔ `ctx={'v':1}`），不是 `{p1}/{p2}`。这与 `errors_map.json` 的
   `{}`→`{pN}` 规范是**两套命名**，下一轮要么统一占位规范，要么在
   `errorText.ts` 里做一层 ctx→pN 的映射。**建议统一占位规范**：让
   `errors.schema.*` 也用 `{p1}/{p2}`，`raise_i18n` 内部把 kwargs 按序转成
   `pN` 再传给 `PydanticCustomError` 的 ctx —— 这样能继续复用
   `build_map.py` 的占位一致性校验。

另：`errors.py:150` 剥 `"Value error, "` 前缀的判据钉在 `type == "value_error"`。
改用 `PydanticCustomError` 后 `type` 不再是 `value_error`，那段剥前缀逻辑对
新码自然失效（不剥、也不需要剥）—— 但**存量**用裸 `ValueError` 的调用点在
迁移完成前仍走老路径，两套会并存一段时间，`error-text.test.mts` 里钉
`type` 与 msg 关系的断言要按批次更新，不能一次性改。
