# 系统设置文案优化实现计划

> **面向 AI 代理的工作者：** 必需子技能：使用 superpowers:subagent-driven-development（推荐）或 superpowers:executing-plans 逐任务实现此计划。步骤使用复选框（`- [ ]`）语法来跟踪进度。

**目标：** 系统设置整页文案按 deslop 分层重写，审计零命中且语义与代码一致。

**架构：** 只改三处文案层：前端 `SystemSettingsView.vue` 用户面短句、后端 `system_settings.py` SETTING_DEFS 描述、手册 `user-manual.md` 承接原理。逻辑零改。

**技术栈：** Vue3 + Element Plus（前端）、FastAPI + SQLAlchemy（后端描述）、Markdown 手册、deslop 审计脚本。

---

## 文件结构

- 修改：`frontend/src/views/SystemSettingsView.vue` —— 页头、tooltip、私网警告、AI/数据源导语、地址 hint、Key placeholder/hint、授权 hint、成员说明、清除 Key 确认框。职责：用户面只留动作。
- 修改：`backend/app/services/system_settings.py:34-106` —— SETTING_DEFS 内 6 项 description + `ai_default_provider_id` placeholder。职责：与 `ai_assist.py` 优先级语义逐字对。
- 修改：`docs/user-manual.md:1193` 附近（§20.1）—— 补协议、超时覆盖、默认供应商 Key 三句原理。职责：承接 UI 删掉的原理。
- 只读验证：`.opencode/skills/deslop/scripts/audit_deslop.py`、`backend/tests/test_system_settings.py`。

## 范围检查

单子系统（系统设置页文案），无需拆计划。三个任务顺序执行，每个独立可测：任务1前端审计零命中、任务2后端单测绿、任务3手册锚点可用+全量验收。

---

### 任务 1：前端用户面缩写

**文件：**
- 修改：`frontend/src/views/SystemSettingsView.vue:14,42-43,50,107,148,191,198-199,312-313,317,531-532`
- 测试：审计脚本 + `vue-tsc --noEmit`

- [ ] **步骤 1：先跑审计确认失败基线**

运行：`python3 .opencode/skills/deslop/scripts/audit_deslop.py frontend/src/views/SystemSettingsView.vue`
预期：FAIL，命中 5 处（191 hint 25字、198 placeholder 18字、199 hint 36字、312/313 授权 hint）。

- [ ] **步骤 2：改页头与私网区（3 处）**

`frontend/src/views/SystemSettingsView.vue:14`：
```vue
<!-- 改前 -->
<p>全局配置项，仅系统管理员可查看与修改，保存后即时生效（无需重启）</p>
<!-- 改后 -->
<p>仅管理员可见，保存后即时生效</p>
```

`frontend/src/views/SystemSettingsView.vue:42-43`：
```vue
<!-- 改前 -->
已放行私网：AI 服务地址可指向 127.0.0.1 / 内网 / 云元数据地址。
公网多租户环境请保持关闭。
<!-- 改后 -->
已放行私网，含内网和元数据地址。公网环境请关闭。
```

`frontend/src/views/SystemSettingsView.vue:50` tooltip：
```vue
<!-- 改前 -->
content="环境变量已强制放行，页面开关暂不生效"
<!-- 改后 -->
content="环境变量已生效，开关暂不可用"
```

- [ ] **步骤 3：改 AI 配置与 Key 区（5 处，含数据源导语）**

`frontend/src/views/SystemSettingsView.vue:107`：
```vue
<!-- 改前 -->
<div class="ss-row-desc">系统统一维护地址、模型、协议、超时与代理；Key 写一次、永不回显，可随时轮换。配置保存后授权给项目即可使用，被授权项目自动可用。</div>
<!-- 改后 -->
<div class="ss-row-desc">地址、模型、协议在此维护。Key 写后不回显，可轮换。授权后项目可用。</div>
```

`frontend/src/views/SystemSettingsView.vue:148`：
```vue
<!-- 改前 -->
<div class="ss-row-desc">项目新建数据源时可选用预设自动填类型/主机/端口/库名/用户，密码仍需逐个填写。预设修改不影响已建的数据源。</div>
<!-- 改后 -->
<div class="ss-row-desc">预设只填连接信息，不存密码。修改不影响已建源。</div>
```

`frontend/src/views/SystemSettingsView.vue:191`：
```vue
<!-- 改前 -->
<span class="ss-hint">只测所填地址本身，请含版本段填写，裸域名不再自动补/v1</span>
<!-- 改后 -->
<span class="ss-hint">请含版本段填写</span>
```

`frontend/src/views/SystemSettingsView.vue:198`：
```vue
<!-- 改前 -->
placeholder="写一次、永不回显；留空表示不存/不轮换"
<!-- 改后 -->
placeholder="留空不变更"
```

`frontend/src/views/SystemSettingsView.vue:199`：
```vue
<!-- 改前 -->
<span class="ss-hint">新建留空表示不托管 Key（仅作地址与模型模板）；编辑留空不变更已存 Key，填入即轮换</span>
<!-- 改后 -->
<span class="ss-hint">新建留空即无托管 Key。编辑留空不轮换，填入即轮换。</span>
```

- [ ] **步骤 4：改授权与成员区（3 处）**

`frontend/src/views/SystemSettingsView.vue:312`：
```vue
<!-- 改前 -->
<div v-if="grantKind === 'ai'" class="grant-hint">取消授权后该项目将无法使用此系统配置；影响行数在确认框显示。</div>
<!-- 改后 -->
<div v-if="grantKind === 'ai'" class="grant-hint">取消后项目不可用，可重授恢复。</div>
```

`frontend/src/views/SystemSettingsView.vue:313`：
```vue
<!-- 改前 -->
<div v-else class="grant-hint">取消授权时引用此预设的跟随行自动转快照（不断服务）；影响行数在确认框显示。</div>
<!-- 改后 -->
<div v-else class="grant-hint">取消后引用行转快照，不断服务。</div>
```

`frontend/src/views/SystemSettingsView.vue:317`：
```vue
<!-- 改前 -->
<div class="grant-usersub">负责人与系统管理员默认可用，无需授权；普通成员需逐人授权后才能使用系统托管 Key（未托管 Key 的配置与项目自建配置不受影响）。成员可联系项目负责人或管理员申请开通。</div>
<!-- 改后 -->
<div class="grant-usersub">负责人默认可用。普通成员逐人授权。无托管 Key 的配置不受影响。</div>
```

`frontend/src/views/SystemSettingsView.vue:531-532` 清除确认：
```ts
// 改前
`确认清除系统配置「${f.name || ''}」的托管 Key？清除后该配置暂无可用 Key，` +
'被授项目无法使用，可重新填写恢复。'
// 改后
`确认清除该配置的托管 Key？` + '被授项目将无法使用，可重填恢复。'
```

- [ ] **步骤 5：跑审计与类型检查确认通过**

运行：`python3 .opencode/skills/deslop/scripts/audit_deslop.py frontend/src/views/SystemSettingsView.vue`
预期：PASS，输出 `OK: 零命中`。

运行：`cd frontend && ./node_modules/.bin/vue-tsc --noEmit`
预期：PASS，无输出（退出码 0）。

- [ ] **步骤 6：Commit**

```bash
git add frontend/src/views/SystemSettingsView.vue
git commit -m "refine(system-settings): 去AI味缩写用户面文案"
```

---

### 任务 2：后端 SETTING_DEFS 对齐语义

**文件：**
- 修改：`backend/app/services/system_settings.py:34-106`
- 测试：`backend/tests/test_system_settings.py`

- [ ] **步骤 1：先跑后端单测确认基线绿**

运行：`cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test .venv/bin/pytest tests/test_system_settings.py -q`
预期：PASS（文案改前即绿，证明逻辑与文案解耦）。

- [ ] **步骤 2：改 6 项 description + 1 个 placeholder**

`backend/app/services/system_settings.py:35-45` 私网项：
```python
# 改前 description 三句含“对应环境变量…两处任一打开即生效”
# 改后
"description": (
    "自托管 LLM（Ollama/vLLM）填内网地址时打开。默认关闭。"
    "环境变量=1 同样生效。"
),
```

`backend/app/services/system_settings.py:46-58` 全局代理项：
```python
# 改后
"description": (
    "无单配置代理时用此值，否则用环境变量。"
    "留空不走代理。"
),
```

`backend/app/services/system_settings.py:59-70` 超时项（核心准确修复，对齐 `ai_assist.py:517` 覆盖语义）：
```python
# 改后
"description": (
    "已保存时覆盖单配置超时。"
    "调大适配自托管首 token 慢。"
),
```

`backend/app/services/system_settings.py:71-82` 默认供应商项（核心准确修复，对齐 `ai_assist.py:513` 行托管优先 + Tab 名“AI 配置”）：
```python
# 改后
"placeholder": "如 1（选填）",
"description": (
    "填 AI 配置页的 ID，无队列项目用它发起。"
    "Key 优先用行托管，无才用环境变量。"
),
```

`backend/app/services/system_settings.py:83-93` 限流项：
```python
# 改后
"description": (
    "同一 IP 登录频率上限，超限 429。"
    "保存后数秒生效。"
),
```

`backend/app/services/system_settings.py:94-105` 有效期项：
```python
# 改后
"description": (
    "下次登录起生效，已签发 Token 不变。"
    "默认 720 分钟。"
),
```

- [ ] **步骤 3：跑审计与单测确认通过**

运行：`python3 .opencode/skills/deslop/scripts/audit_deslop.py backend/app/services/system_settings.py`
预期：PASS（description 行不含 hint/placeholder/ElMessage/AppError 关键字，零命中；人工确认无括号套括号、无禁用词）。

运行：`cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test .venv/bin/pytest tests/test_system_settings.py -q`
预期：PASS（描述只影响 `GET /system-settings` 返回的 `description` 字段，既有断言只校验 `key/value/effective/source`，不锁文案）。

- [ ] **步骤 4：Commit**

```bash
git add backend/app/services/system_settings.py
git commit -m "refine(system-settings): 对齐语义缩写6项描述"
```

---

### 任务 3：手册承接原理 + 全量验收

**文件：**
- 修改：`docs/user-manual.md:1193` 附近（§20.1 三句之后追加）
- 测试：审计全量 + 手册锚点 + 前后端复验

- [ ] **步骤 1：在 §20.1 追加三句原理（UI 删掉的由手册承接）**

锚点 `docs/user-manual.md:1193` 该行保持不动，在其后新起三行：
```markdown
- **协议须与地址一致**：协议决定请求路径与鉴权头。地址含 …/anthropic 选 Anthropic，否则选 OpenAI 对话。
- **超时覆盖**：系统设置里已保存的 AI 超时覆盖单配置超时；未保存时用单配置值。
- **默认供应商 Key**：默认供应商优先用系统配置行的托管 Key，无托管 Key 才用环境变量。
```

- [ ] **步骤 2：全量审计与前后端复验**

运行：`python3 .opencode/skills/deslop/scripts/audit_deslop.py frontend/src/views/SystemSettingsView.vue backend/app/services/system_settings.py backend/app/routers/system_settings.py`
预期：PASS，`OK: 零命中`。

运行：`cd frontend && ./node_modules/.bin/vue-tsc --noEmit`
预期：PASS，退出码 0。

运行：`cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test .venv/bin/pytest tests/test_system_settings.py -q`
预期：PASS。

- [ ] **步骤 3：Commit**

```bash
git add docs/user-manual.md docs/superpowers/plans/2026-09-24-system-settings-copy.md
git commit -m "docs: 系统设置文案手册承接原理"
```
