# HTTP 回调白名单实现计划

> **面向 AI 代理的工作者：** 必需子技能：使用 superpowers:subagent-driven-development（推荐）或 superpowers:executing-plans 逐任务实现此计划。步骤使用复选框（`- [ ]`）语法来跟踪进度。

**目标：** 系统设置新增内网回调总开关 + HTTP 回调白名单抽屉管理，模板回调按"开关开且命中名单"放行。

**架构：** 设置沿用 `SETTING_DEFS` 注册（前端按分组自动渲染）；判定收敛在 `http_fns._safe_url` 单点（`step_runner` 复用它，零改动即生效）；同步模板引擎内读库走短会话（照抄 `is_ai_private_allowed` 模式，fail-closed）。

**技术栈：** FastAPI + SQLAlchemy（async）、Element Plus 抽屉/表格、MySQL 测试库。

---

## 文件结构

- `backend/app/config.py` —— 加 `http_allow_private`（bool，默认 False）、`http_allowlist`（str，默认空）环境变量。
- `backend/app/services/system_settings.py` —— `SETTING_DEFS` 加两项；`"AI 出站安全"` 改名 `"出站安全"`（5 处 group 字符串）；加 `parse_allowlist_entry` 校验（IP/域名/CIDR，非法抛 ValueError）。
- `backend/app/template/functions/http_fns.py` —— 加 `_parse_allowlist`、`_is_allowlisted`、`is_http_private_allowed()`、`get_http_allowlist()`（短会话，fail-closed）；`_safe_url` 开头加白名单门。
- `backend/tests/test_http_fns_ssrf.py` —— 扩展白名单用例（命中/未命中/空表/非法条目/DNS 失败）。
- `frontend/src/views/SystemSettingsView.vue` —— 出站安全 Tab 内名单行（"已放行 N 条"+管理按钮，总开关关时置灰）+ 抽屉（表格+新增校验）。
- `docs/user-manual.md` —— §13 "尚未实现"改"已实现"；`backend/app/template/manual.py:70` 描述补白名单半句。

---

### 任务 1：后端设置项 + 判定语义

**文件：**
- 修改：`backend/app/config.py`（加 2 字段，仿 `ai_allow_private_urls:95` 写法）
- 修改：`backend/app/services/system_settings.py:34-91`（加 2 项 defs，group 全用 `"出站安全"`）
- 修改：`backend/app/template/functions/http_fns.py:49-78`（白名单解析+判定+门）
- 测试：`backend/tests/test_http_fns_ssrf.py`（扩展）

- [ ] **步骤 1：先写失败的测试（白名单命中放行）**

```python
def test_safe_url_allows_allowlisted_private(monkeypatch):
    monkeypatch.setattr("app.template.functions.http_fns.get_http_allowlist",
                        lambda: ["192.168.1.50"])
    monkeypatch.setattr("app.template.functions.http_fns.is_http_private_allowed",
                        lambda: True)
    assert _safe_url("http://192.168.1.50:8080/hook") is True
```

- [ ] **步骤 2：运行确认失败**

运行：`cd backend && .venv/bin/pytest tests/test_http_fns_ssrf.py -q`
预期：FAIL（`get_http_allowlist` 不存在）

- [ ] **步骤 3：实现（defs + 解析 + 门，同步短会话照抄 `is_ai_private_allowed:305-320`）**

```python
def _parse_allowlist(raw: str) -> list[str]:
    out = []
    for part in (raw or "").replace("，", ",").split(","):
        v = part.strip()
        if v:
            out.append(_parse_allowlist_entry(v))  # 非法抛 ValueError
    return out
```

`_safe_url` 开头加：

```python
if _is_private(parsed.hostname):
    if not is_http_private_allowed():
        return False
    return _is_allowlisted(parsed.hostname, get_http_allowlist())
return True
```

（保持原公网直通、scheme/host 校验、DNS 失败判私网语义不变。）

- [ ] **步骤 4：跑测试确认通过**

运行：`cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test .venv/bin/pytest tests/test_http_fns_ssrf.py tests/test_system_settings.py -q`
预期：PASS

- [ ] **步骤 5：Commit**

```bash
git add backend/app/config.py backend/app/services/system_settings.py backend/app/template/functions/http_fns.py backend/tests/test_http_fns_ssrf.py
git commit -m "feat(ssrf): HTTP回调白名单判定+系统设置项"
```

---

### 任务 2：前端出站安全 Tab + 抽屉

**文件：**
- 修改：`frontend/src/views/SystemSettingsView.vue`（出站安全 pane 内名单行 + `el-dialog` 抽屉，仿 `grantVisible` 授权对话框写法）
- 测试：`cd frontend && ./node_modules/.bin/vue-tsc --noEmit` + 浏览器截图（/tmp）

- [ ] **步骤 1：在出站安全 pane 末尾加名单行（`g.name === '出站安全'` 条件块）**

```vue
<div v-if="g.name === '出站安全'" class="ss-row">
  <div class="ss-row-main">
    <div class="ss-row-label">HTTP 回调白名单</div>
    <div class="ss-row-desc">已放行 {{ allowlistCount }} 条；总开关关闭时不可管理</div>
  </div>
  <div class="ss-ctrl">
    <el-button size="small" :disabled="!httpPrivateAllowed" @click="allowVisible = true">管理</el-button>
  </div>
</div>
```

`allowlistCount` 取设置项 `http_allowlist` 按逗号计数；`httpPrivateAllowed` 取 `http_allow_private` 生效值。

- [ ] **步骤 2：加抽屉（表格 值/类型/删除 + 新增输入行，非法标红不让存，保存拼逗号串调已有 `updateSystemSetting`）**

- [ ] **步骤 3：跑类型检查**

运行：`cd frontend && ./node_modules/.bin/vue-tsc --noEmit`
预期：PASS（零输出，exit 0）

- [ ] **步骤 4：浏览器验证截图（/tmp）**

开关开→管理可用→加一条→条数+1→保存→重进仍在；开关关→管理置灰。三截图。

- [ ] **步骤 5：Commit（只提交本文件）**

```bash
git add frontend/src/views/SystemSettingsView.vue
git commit -m "feat(ssrf): 出站安全白名单抽屉管理"
```

---

### 任务 3：手册 + 验收证据

**文件：**
- 修改：`docs/user-manual.md`（§13）
- 修改：`backend/app/template/manual.py:70`（`http_get` 描述补半句）
- 测试：`backend/tests/test_manual_consistency.py`（只跑，确认 §13 改字不断言）

- [ ] **步骤 1：改 §13（三句话）**

"白名单尚未实现"→"已实现：系统设置「出站安全」Tab 打开「允许内网回调」并在白名单填入地址"；保留黑名单清单原文；删"MOCKAPI_HTTP_ALLOWLIST 尚未实现"句。

- [ ] **步骤 2：补 manual.py 描述**

```python
"description": "GET 请求，返回 {status, headers, text, json}。SSRF 黑名单已生效，内网回调需系统设置白名单放行。"
```

- [ ] **步骤 3：跑手册一致性 + 边界实测**

运行：`cd backend && MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test .venv/bin/pytest tests/test_manual_consistency.py tests/test_http_fns_ssrf.py -q`
预期：PASS。另用真实 `http_get` 测一条白名单内网地址放行 + 一条表外地址仍拦（脚本放 /tmp，证据贴报告）。

- [ ] **步骤 4：Commit**

```bash
git add docs/user-manual.md backend/app/template/manual.py
git commit -m "docs: 白名单已实现（§13+函数描述）"
```

---

## 自检

- 规格覆盖：§1→任务 1（defs+改名+env）+ 任务 2（Tab 自动渲染）；§2→任务 1（门+三形态+空表/DNS/审计——审计由 `set_setting` 现有 `updated_by` 落库覆盖，不新增表）；§3→任务 2（抽屉+置灰）；§4→任务 3。无遗漏。
- 占位符扫描：无；每步含真实代码与真实命令；`296px` 式精确取值（`is_ai_private_allowed:305-320`、`grantVisible` 模式）齐备。
- 类型一致：`get_http_allowlist()->list[str]`、`is_http_private_allowed()->bool` 与调用点一致；前端 `allowlistCount: number`、`httpPrivateAllowed: boolean` 与模板一致。
