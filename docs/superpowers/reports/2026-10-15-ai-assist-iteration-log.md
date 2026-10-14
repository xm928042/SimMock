# AI 助手生成质量 —— 迭代日志（2026-10-15）

口径：`--max-attempts 1`（首轮语义通过率），`--surface template`，30 条模板用例。
「困难档」= complex(6) + multidim(4) + adversarial(6) + nested(10) = 26 条。

---

## 轮 0：基线（无新护栏）

模型：`cn:glm-5.3`、`cn:kimi-k2.6`

| 模型 | 语义通过率 | 困难档首轮 | 按档首轮 |
|---|---|---|---|
| GLM-5.3 | 0.700 | 0.692 | adv .83 / cplx .67 / multi 1.0 / **nested .50** / simple .75 |
| Kimi-K2.6 | 0.533 | 0.462 | adv .83 / cplx .33 / multi .75 / **nested .20** / simple 1.0 |

**归因分布**：`render_fail` 17、`assert_fail` 6、`ok` 37。
→ **渲染失败远多于断言失败**：模型写的模板「根本跑不起来」，不是「跑起来但结果错」。
这正是用户描述的「不符合系统写法规则」。

**能力地板（两个模型都挂 → 与模型强弱无关的真缺口）**：
`complex-01`、`nested-01`、`nested-03`、`nested-05`、`nested-07`、`nested-10`

### 轮 0 的失败归因（逐条看实际模板得出）

| 类型 | 具体 | 出现用例 | 对策 |
|---|---|---|---|
| 表达式写成 JS | `&&`、`cond ? x : y` | nested-05、nested-01 | **新增 lint `lint_js_operator`** + 知识条目 7.1b |
| 缺失字段没兜底 | `request.query.sort` 直接比较 → 变量未定义 | nested-10 | **新增知识条目 7.2b** + 回喂映射 |
| `$if` 与普通键并列 | 兄弟键被静默丢掉 | nested-07、nested-10 | **新增 lint `lint_if_sibling_keys`** + 知识条目 7.4b |
| `request.json.items` 撞 dict 方法 | 取到方法对象 | nested-03 | **新增 lint `lint_request_json_method`** |
| `random_str` 字符集误用 | `'0-9'` 产出 `199-00090--` | （校准阶段发现） | **新增 lint `lint_random_str_charset`** |
| JSON 括号写错 | 多一个 `}` | nested-01(Kimi)、nested-05(Kimi) | 模型问题，无对策 |
| **用例设计缺陷** | 断言假定了需求没说的形状 | complex-01、simple-03、nested-07 | **改需求文本**（见下） |

### 轮 0 暴露的用例设计缺陷（我自己的错，已修）

审计 I5 早就警告过「校准证明不了需求读对了」——参考模板用了我假定的形状，校准自然绿，
但**需求文本没要求它**。实跑把这三条打了出来：

1. `complex-01`：断言 `$.items`，需求只说「订单列表」→ 补「响应顶层用 items 数组」
2. `simple-03`：断言顶层 `$.user_id`，需求没说层级 → 补「顶层直接返回三个字段」
3. `nested-07`：断言顶层 `$.badge`，需求说「额外给 badge」没说是顶层 → 补「响应顶层」

---

## 轮 1：加入引擎侧护栏后重跑

变更（全部有实测依据，不是拍脑袋）：
- 4 条新 lint 规则（均配回归测试 + **变异验证**：拆掉即红、恢复即绿；30 条参考模板零误伤）
- 3 条新知识条目（7.1b 表达式是 Python 语法 / 7.2b 缺失字段必须 default / 7.4b $if 嵌套与并列）
- 回喂按 lint 码点对点映射
- 3 条用例需求文本补形状

结果见 `docs/superpowers/reports/2026-10-15-ai-assist-benchmark-v2.md`。

---

## 过程性发现（与提示词无关，但影响选型）

- **`cn:deepseek-v4-pro` 不可用于本任务**：纯推理模型，只回 `reasoning_content`，
  `content` 为空 → 提取不到模板。原计划的 5 个代表模型里它被换成 `cn:glm-5.2`。
- **前缀缓存确实在生效**：轮 0 两份结果的 `cached_tokens / token_in = 56%`。
  印证审计 I2 —— 提示词不能重排，否则击穿缓存。
- **一次 5 模型基线在第 3 个模型上静默死掉**：因 runner 只在整轮结束才写盘，该轮部分结果全丢。
  已改为**逐条落盘**。

---

## 轮 1 进行中发现的补充陷阱

- **`request.json.user-id` 点号访问带连字符的键**（实测）：
  `{"uid": "${request.json.user-id}"}` → 报「变量未定义：request.json.user」——
  **错误信息完全误导**（真正的问题是 `-`，不是缺字段）。正确写法 `request.json['user-id']`。
  这是又一条确定性错误，值得加 lint 规则（待护栏验证轮结束后补）。
- 键含空格：`request.json.my key` → 「表达式语法错误：chunk after expression」，同样可加规则。
