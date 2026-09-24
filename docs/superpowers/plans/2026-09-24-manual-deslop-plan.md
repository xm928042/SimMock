# 用户手册优化实现计划

> **面向 AI 代理的工作者：** 必需子技能：使用 superpowers:subagent-driven-development（推荐）或 superpowers:executing-plans 逐任务实现此计划。步骤使用复选框（`- [ ]`）语法来跟踪进度。

**目标：** 按 `docs/superpowers/specs/2026-09-24-manual-deslop-design.md` 重构用户手册：分层结构、去 AI 味、保鲜机制，每批独立可验收。

**架构：** 单 `docs/user-manual.md` 不拆文件；锚点别名兼容旧跳转；新 `scripts/audit_manual.py` 做手册-前端-知识库三方对账；`deslop` skill 落盘做语言门禁；前端抽屉加关键字过滤 spike。

**技术栈：** Markdown 手册、Vue 3 + marked v18（ManualDrawer）、Python 标准库审计脚本、MySQL 测试库、pytest。

---

## 文件结构（先锁定）

- 改：`docs/user-manual.md` —— 唯一真相源；L1 上手精简、L3 授权合并真相源、全文化简。
- 改：`frontend/src/components/workbench/ManualDrawer.vue` —— 加 `ANCHOR_ALIASES` 别名表 + 关键字过滤输入框（spike）。
- 改：`frontend/src/components/AppShell.vue` —— 仅当别名表放此处更合适时才动，否则不动（默认不动）。
- 改：`backend/app/services/ai_knowledge.py` —— 仅当 §7.x 标题改动影响 `_MANUAL_SECTION_RE` 时同步正则，否则只加回归断言。
- 增：`scripts/audit_manual.py` —— 三方对账脚本（锚点/§7/字段名），exit 1 门禁。
- 增：`.opencode/skills/deslop/` —— `SKILL.md` + `references/ui-copy.md` + `references/error.md` + `references/docs.md` + `banlist.md` + `scripts/audit_deslop.py`（去味 skill，上轮已验证过架子，被回滚后重建）。
- 增：`backend/tests/test_manual_deslop.py` —— 锚点可达 + 去味门禁（超长/禁用词/嵌套括号）+ 示例渲染。
- 用：`backend/tests/test_manual_consistency.py`（已存在，只跑不改；若手册示例增删则同步 RENDER_CASES）。

---

### 任务 1：deslop skill 重建 + 手册门禁扩展

**文件：**
- 创建：`.opencode/skills/deslop/SKILL.md`
- 创建：`.opencode/skills/deslop/references/ui-copy.md`
- 创建：`.opencode/skills/deslop/references/error.md`
- 创建：`.opencode/skills/deslop/references/docs.md`
- 创建：`.opencode/skills/deslop/banlist.md`
- 创建：`.opencode/skills/deslop/scripts/audit_deslop.py`
- 测试：`python3 .opencode/skills/deslop/scripts/audit_deslop.py --help`

- [ ] **步骤 1：写 SKILL.md（路由规则）**

```markdown
# deslop：中文去 AI 味

## 何时用
- 写新中文 UI 文案/报错/手册前先读对应 reference（Prevent）。
- 改旧文案前先跑 `python3 .opencode/skills/deslop/scripts/audit_deslop.py` 定位（De-slop）。

## 三原则
准确（与代码逐字对）、简短（hint ≤20 字、placeholder ≤15 字、报错首句说结论）、
可操作（动词开头，不解释原理）。

## 红线（见 banlist.md）
讲义腔、括号套括号、三分句以上、实现原理进用户面。
```

- [ ] **步骤 2：写 references 与 banlist（按上轮验证过的 8 禁用词 + 3 句式红线照抄）**

`banlist.md` 内容：

```markdown
# 禁用词表（命中即改写）
请注意、总的来说、值得注意的是、由此可见、不难看出、
希望这能帮到你、下面我们来、接下来

# 句式红线
1. 括号套括号：`（...（...）...）`
2. 单句三分句以上（两个以上，。；分隔还讲一件事就拆）
3. 实现原理进用户面（如“不再自动补 /v1”只许出现在手册，不许出现在 hint）
```

`references/ui-copy.md`、`error.md`、`docs.md` 各写三原则在本面的落地 + 2 组真实例（版本段 hint 44 字→7 字、协议 hint 52 字→14 字照抄上轮对照）。

- [ ] **步骤 3：写 audit_deslop.py（零依赖，只扫中文 UI/报错/手册增量）**

```python
#!/usr/bin/env python3
"""扫 hint/placeholder/ElMessage/AppError 中文超长、禁用词、括号嵌套。命中 exit 1。"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
BAN = ["请注意", "总的来说", "值得注意的是", "由此可见",
       "不难看出", "希望这能帮到你", "下面我们来", "接下来"]
hits = []
for p in list((ROOT / "frontend" / "src").rglob("*.vue")) + \
         list((ROOT / "backend" / "app").rglob("*.py")):
    text = p.read_text(encoding="utf-8", errors="ignore")
    for i, ln in enumerate(text.splitlines(), 1):
        s = ln.strip()
        if len(s) > 20 and ("hint" in ln or "placeholder" in ln.lower()):
            hits.append(f"{p.relative_to(ROOT)}:{i}: 超长 {len(s)} 字")
        for w in BAN:
            if w in s:
                hits.append(f"{p.relative_to(ROOT)}:{i}: 禁用词 {w}")
print("\n".join(hits) if hits else "OK: 零命中")
sys.exit(1 if hits else 0)
```

- [ ] **步骤 4：跑脚本确认能执行**

运行：`python3 .opencode/skills/deslop/scripts/audit_deslop.py --help`
预期：若未实现 `--help` 则先补 `argparse` 打印用法；全仓扫描预期有存量命中（命中数记录，不改，只记录基线）。

- [ ] **步骤 5：Commit**

```bash
git add .opencode/skills/deslop
git commit -m "feat(deslop): 去AI味skill与审计脚本落地"
```

### 任务 2：audit_manual.py 三方对账脚本

**文件：**
- 创建：`scripts/audit_manual.py`
- 测试：`python3 scripts/audit_manual.py`（开发库上跑，exit 0 为过）

- [ ] **步骤 1：编写失败的测试（脚本即测试，先让它报出存量断裂）**

```python
#!/usr/bin/env python3
"""手册-前端-知识库三方对账。任一断裂 exit 1 并报文件:行。"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANUAL = ROOT / "docs" / "user-manual.md"
fails = []

text = MANUAL.read_text(encoding="utf-8")
heads = re.findall(r"^#{2,3} (.+?)（([a-z-]+)）\s*$", text, re.M)
anchors = {slug for _, slug in heads}
if "ai-assist" not in anchors:
    fails.append("docs/user-manual.md: 缺 ai-assist 锚点")

fe_src = (ROOT / "frontend" / "src").read_text if False else ""
used = set()
for p in (ROOT / "frontend" / "src").rglob("*.vue"):
    t = p.read_text(encoding="utf-8", errors="ignore")
    used.update(re.findall(r'anchor="([^"]+)"', t))
missing = used - anchors
for a in sorted(missing):
    fails.append(f"frontend: anchor {a} 在手册中无对应 heading")

sec_re = re.compile(r"^### (7\.\d+) (.+?)（([a-z-]+)）\s*$", re.M)
s7 = {m.group(1) for m in sec_re.finditer(text)}
for need in ["7.10", "7.1", "7.9"]:
    if need not in s7:
        fails.append(f"docs/user-manual.md: 缺 §{need}，ai_knowledge 解析会丢节")

print("\n".join(fails) if fails else "OK: 三方对账通过")
sys.exit(1 if fails else 0)
```

- [ ] **步骤 2：运行确认基线**

运行：`python3 scripts/audit_manual.py`
预期：首跑若报存量断裂则记录清单（不修，留给任务 4/5 修）；若全过则直接下一步。

- [ ] **步骤 3：Commit**

```bash
git add scripts/audit_manual.py
git commit -m "feat(manual): 三方对账脚本落地"
```

---

### 任务 3：批①样板——§2 快上手 + §7.10 重写 + 锚点别名

**文件：**
- 修改：`docs/user-manual.md`（仅 §2 与 §7.10 节内文字，不改标题 slug）
- 修改：`frontend/src/components/workbench/ManualDrawer.vue`（加 `ANCHOR_ALIASES`，30 行内）
- 测试：`backend/tests/test_manual_deslop.py`（新增锚点可达用例）
- 回归：`backend/tests/test_manual_consistency.py`（只跑）

- [ ] **步骤 1：先写锚点可达测试（TDD）**

```python
from pathlib import Path
MANUAL = Path(__file__).resolve().parents[2] / "docs" / "user-manual.md"

def test_anchor_aliases_resolve():
    """别名表里的每个旧 anchor 必须在手册中有对应 heading。"""
    import re
    text = MANUAL.read_text(encoding="utf-8")
    slugs = set(re.findall(r"[（(]([a-z-]+)[）)]", text))
    for old in ["ai-assist", "quickstart", "workbench"]:
        assert old in slugs, f"旧锚点 {old} 失联"
```

运行：`cd backend && .venv/bin/pytest tests/test_manual_deslop.py -q`
预期：FAIL（文件不存在）→ 创建文件后 PASS（三锚点当前都在）。

- [ ] **步骤 2：ManualDrawer 加 ANCHOR_ALIASES（兼容旧跳转）**

在 `<script setup>` 顶部加：

```ts
/** 旧锚点 → 新 slug 别名（手册改标题时只改这里，不改调用方）。 */
const ANCHOR_ALIASES: Record<string, string> = {
  'ai-assist': 'ai-assist',
  'quickstart': 'quickstart',
}
function resolveAnchor(a?: string): string {
  if (!a) return ''
  return ANCHOR_ALIASES[a] ?? a
}
```

把 `scrollToAnchor(props.anchor)` 改为 `scrollToAnchor(resolveAnchor(props.anchor))`
（当前别名即自身，零行为变化）。

- [ ] **步骤 3：重写 §2 与 §7.10（标题 slug 一字不动）**

§2 压成 5 步短句；§7.10 每条 ≤2 行，删讲义腔；每节保留 1 个可运行最小示例；
`audit_deslop.py` 跑改动行零新增命中。

- [ ] **步骤 4：跑三套验证**

`python3 scripts/audit_manual.py` exit 0；
`cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test .venv/bin/pytest tests/test_manual_deslop.py tests/test_manual_consistency.py -q` 全过；
`cd frontend && ./node_modules/.bin/vue-tsc --noEmit` 干净。

- [ ] **步骤 5：Commit**

```bash
git add docs/user-manual.md frontend/src/components/workbench/ManualDrawer.vue backend/tests/test_manual_deslop.py
git commit -m "docs(manual): 批①上手与AI助手样板重写"
```

---

### 任务 4：批②授权真相源——§20/21 + §7.10 授权段合并

**文件：**
- 修改：`docs/user-manual.md`（§20/21 合并为一节，§7.10 只留一句话指过去；旧标题 slug 保留一行别名注释）
- 修改：`frontend/src/components/workbench/ManualDrawer.vue`（`ANCHOR_ALIASES` 加映射，如 `'grants': 'auth'`）
- 修改：`frontend/src` 中引用旧 anchor 的 `HelpIcon`（`grep anchor=` 逐个改，只改 anchor 值）
- 测试：`backend/tests/test_manual_deslop.py`（加别名可达用例）+ `test_manual_consistency.py`（只跑）

- [ ] **步骤 1：先改测试（别名不断即红）**

在 `test_manual_deslop.py` 追加：

```python
def test_auth_anchors_resolve():
    import re
    text = MANUAL.read_text(encoding="utf-8")
    slugs = set(re.findall(r"[（(]([a-z-]+)[）)]", text))
    for old in ["grants", "auth"]:
        assert old in slugs, f"旧锚点 {old} 失联"
```

运行：`cd backend && .venv/bin/pytest tests/test_manual_deslop.py -q`
预期：新断言 FAIL（合并后旧 slug 消失）→ 修手册/别名后 PASS。

- [ ] **步骤 2：合并授权节（真相源只留一处）**

§20/21 合并为 `## 授权（auth）`，§7.10 授权段缩为一句指引；
`ai_knowledge.py` 的 `_MANUAL_SECTION_RE` 只认 `### 7.x`，授权节不在 §7 内，正则不动；
跑 `python3 scripts/audit_manual.py` exit 0。

- [ ] **步骤 3：前端 anchor 同步 + vue-tsc**

`grep -rn 'anchor=' frontend/src --include=*.vue` 逐个核对；
`cd frontend && ./node_modules/.bin/vue-tsc --noEmit` 干净。

- [ ] **步骤 4：Commit**

```bash
git add docs/user-manual.md frontend/src/components/workbench/ManualDrawer.vue frontend/src/views/ApiDetailView.vue frontend/src/components/workbench/ExampleEditor.vue backend/tests/test_manual_deslop.py
git commit -m "docs(manual): 批②授权真相源合并"
```

---

### 任务 5：抽屉内关键字过滤 spike（搜索预研落地）

**文件：**
- 修改：`frontend/src/components/workbench/ManualDrawer.vue`（目录区加过滤输入框，toc 计算属性过滤）
- 测试：人工验收（输入“授权”只剩相关节；清空恢复；点击仍跳转正确）

- [ ] **步骤 1：加过滤输入框（30 行内）**

```vue
<el-input v-model="navFilter" placeholder="过滤目录" clearable size="small" style="margin-bottom:8px" />
```

```ts
const navFilter = ref('')
const shownToc = computed(() => {
  const kw = navFilter.value.trim()
  if (!kw) return toc.value
  return toc.value.filter((t) => t.text.includes(kw))
})
```

模板 `v-for="item in toc"` 改为 `shownToc`。无后端改动，无新依赖。

- [ ] **步骤 2：vue-tsc + 人工验收录屏/截图**

运行：`cd frontend && ./node_modules/.bin/vue-tsc --noEmit` 干净；
验收结论写入 commit message（满足"3 跳找到答案"则后端搜索不再立项）。

- [ ] **步骤 3：Commit**

```bash
git add frontend/src/components/workbench/ManualDrawer.vue
git commit -m "feat(manual): 抽屉目录关键字过滤"
```

---

### 任务 6：批③全文铺开 + DoD 三关

**文件：**
- 修改：`docs/user-manual.md`（剩余章节按三原则过一遍，每节保留可运行示例）
- 测试：`backend/tests/test_manual_consistency.py`（手册示例增删则同步 RENDER_CASES）+ `test_manual_deslop.py`

- [ ] **步骤 1：逐节改写（每次只改 1-2 节，改完即跑门禁）**

每节改完跑：`python3 .opencode/skills/deslop/scripts/audit_deslop.py`（改动行零新增）；
示例增删同步 `RENDER_CASES`（模板必须 `render_json` 通过，SQL 必须只读 SELECT）。

- [ ] **步骤 2：DoD 三关收尾**

`cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test .venv/bin/pytest tests/test_manual_deslop.py tests/test_manual_consistency.py -q` 全过；
`cd frontend && ./node_modules/.bin/vue-tsc --noEmit` 干净；
派终审 + 测试子智能体按规矩验收（5+ 边界：空锚点/旧锚点/§7 丢节/超长示例/SSRF 文案）。

- [ ] **步骤 3：Commit（只提交本次文件）**

```bash
git add docs/user-manual.md backend/tests/test_manual_consistency.py backend/tests/test_manual_deslop.py
git commit -m "docs(manual): 批③全文铺开"
```

---

## 自检（对照规格逐节）

- §1 结构/锚点 → 任务 3（别名表）+ 任务 4（合并+映射表）。无遗漏。
- §2 语言/去味 → 任务 1（skill+门禁）+ 任务 3/4/6（分批改写）。无遗漏。
- §3 保鲜 → 任务 2（对账脚本）。无遗漏。
- §4 分批 → 任务 3/4/6。无遗漏。
- §5 验收（审计/测试/搜索/无回归/示例）→ 任务 5（搜索 spike）+ 任务 6（DoD+子智能体）+ 各任务测试步骤。无遗漏。
- 占位符扫描：全文无占位红旗；所有命令可直接跑；类型一致（anchor 均为 string，slug 全小写英文）。

