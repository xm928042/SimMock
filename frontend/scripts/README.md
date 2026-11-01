# scripts/ —— 前端纯函数测试（无测试运行器）

本仓前端**没有测试运行器**（无 vitest/jest，为几个纯函数引入框架是本末倒置）。
按既有约定（`docs/superpowers/plans/2026-09-27-preview-unify.md`「纯函数测试怎么跑」）
用 node 的类型剥离（`--experimental-strip-types`）直接 import **真实源文件**。

## 跑法：一条命令

```bash
cd frontend
npm test
```

CI（`.github/workflows/ci.yml` 的 frontend job）跑的就是这条。
`npm test` 依次跑 85 个脚本（**数法**：`package.json` 的 `test` 里 `&&` 分段数；`scripts/` 下恢复本次缺失的 7 个守卫后共有 87 个，多出的几个走单独的 `test:*` 脚本），任一条红则整条退出码非 0。
想单跑某一个，就用「逐个跑法」里的命令。

⚠️ **这个数字已经漂过六次**（21 → 29 → 31 → 39 → 38 → 39 → 72）。
前五次的原因见文末；第六次是 2026-10-29 i18n 收口：并行会话与 i18n 各加了
一批守卫（`visible-cjk-scope` / `glossary-bans` / `mp-ops` / `token-drift` /
`heading-hierarchy` / `login-reflow` / `query-bar-responsive` /
`pager-xs-overflow` / `scroll-hint` / `reduced-motion` / `drawer-size` /
`project-vars` 等），**两次都按下面那条命令实跑核对，不是手写**。
加新守卫时**必须同步改这里**，否则下一个读者会以为落选的那些是"故意不纳入"的。真正的判据是
`node -e "console.log((require('./package.json').scripts.test.match(/node --experimental-strip-types/g)||[]).length)"`。

⚠️⚠️ **`&&` 链的第一个红会吞掉其后所有段**（2026-10-29 实测）。
并行会话有 6 段红时，`npm test` 退出码 1，但**第 18 段之后一次都没跑** ——
所以「某个守卫单独跑绿」不等于「`npm test` 覆盖到它」，两者必须分开说。
要知道**当前到底哪几段是红的**，用 `node scripts/run-all-guards.mjs`
（逐段跑完 + 汇总，约 16 秒；`--only <片段>` 只跑匹配的段）。
它不修红也不替代 `npm test`，只是一张比 npm 输出更完整的体检表。

**`canonical-fixed-point.test.mts` 不在 `npm test` 里**（它要打真实后端，
`npm test` 必须保持纯 node 不联网）—— 跑法与理由见文末那一节。
**`pick-rule-dom-roundtrip.test.mts` 同样不在 `npm test` 里**（它要起真浏览器，
理由见文末最后一节）。
**`verify-databank-pagination.mjs` / `verify-bignum-3ways.mjs` 是 Playwright 真机验证**，
要起前后端双服务，同样不进 `npm test`（跑法见各自文件头）。

> 脚本数这一行**已经漂过**（曾写「10 个」而 `npm test` 里实际有 12 个）。
> 改 `package.json` 的 `test` 脚本时**数一遍**再改这里。

### `log-asset-state-machine.test.mts`：SFC 状态机的**行为**替身

它测的是 `LogDetailDrawer` 的「查看图片」状态机（复审 I-1：`imgLoading` 卡死
会让按钮永久转圈且点不动）。仓库没有 jsdom，SFC 挂不上组件树，所以
`asset-library.test.mts` 的 9f 只能做**接线 grep**。

但 I-1 讲的是**状态转移**，状态机本身可以脱离模板复现：这个脚本把该组件的
`clearPreview` / `holder` / ticket 守卫**原样搬成可跑的最小模型**（holder
是真 `import`），然后按复审给的复现路径跑：

```
点「查看图片」→ 请求在飞 → 切到另一条日志 → 新那条的按钮还能点吗？
```

它先证明「上一版（`clearPreview` 不复位 `imgLoading`）会卡死」——**这条是前提**，
没有它就只是一份「现在不卡」的断言，说明不了修的是什么。

### 逐个跑法（以下命令都已实跑验证，退出码 0）

```bash
cd frontend

# bankWriteGuard 的三个脚本需要 --import 那个解析钩子
node --experimental-strip-types \
  --import ./scripts/register-guard-hook.mjs \
  scripts/bank-write-guard.placeholder.test.mts
node --experimental-strip-types \
  --import ./scripts/register-guard-hook.mjs \
  scripts/bank-write-guard.parse.test.mts
node --experimental-strip-types \
  --import ./scripts/register-guard-hook.mjs \
  scripts/bank-write-guard.table-name.test.mts

# 以下七个源文件零 alias 依赖，不需要 hook
node --experimental-strip-types scripts/match-ops.test.mts
node --experimental-strip-types scripts/pick-rule.test.mts
node --experimental-strip-types scripts/capture-targets.test.mts
node --experimental-strip-types scripts/sql-format.test.mts
node --experimental-strip-types scripts/op-capture-rules.test.mts
node --experimental-strip-types scripts/ai-sql-panel.test.mts
node --experimental-strip-types scripts/asset-library.test.mts
node --experimental-strip-types scripts/error-text.test.mts

# 函数库「snippet 不给按钮」（真渲染 + 真点击，~1s）
node --experimental-strip-types scripts/function-library-snippet.test.mts

# 日志「查看图片」状态机（复审 I-1；组件树挂不上，用最小模型替身）
node --experimental-strip-types scripts/log-asset-state-machine.test.mts

# 真组件那条（vite SSR，见下），耗时 ~2s
node --experimental-strip-types scripts/json-tree-pickable.test.mts
```

预期末行分别是 `N passed, 0 failed`（三个 guard 脚本）、`断言 N 条：N 通过 / 0 失败`
（matchOps）、`状态机推理：N 条全部通过`（log-asset-state-machine）与
`全部通过（<脚本名>：N 条断言）`，退出码都 0。

**现行基线（node v24，2026-10-30 机械重数，83 段全绿）**：

> 跑 `node scripts/recount-assertions.mjs --write` 重生成下表。手填过一版，39 段撑到 81 段就烂了 —— 别再手改数字。

<!-- recount:begin -->
| # | 脚本 | 断言 | # | 脚本 | 断言 |
|---|---|---|---|---|---|
| 1 | bank-write-guard.placeholder | 31 | 43 | function-description-i18n | 52 |
| 2 | bank-write-guard.parse | 30 | 44 | datetime-timezone | 21 |
| 3 | bank-write-guard.table-name | 51 | 45 | code-format | 119 |
| 4 | match-ops | 55 | 46 | json-pretty | 98 |
| 5 | pick-rule | 210 | 47 | data-bank-drawer-filters | 120 |
| 6 | capture-targets | 156 | 48 | editor-overflow-widgets | 9 |
| 7 | ai-panel-shell | 265 | 49 | suggest-contrib-loaded | 7 |
| 8 | json-tree-pickable | 34 | 50 | editor-float-zindex | 14 |
| 9 | sql-format | 74 | 51 | tpl-completion | 72 |
| 10 | op-capture-rules | 131 | 52 | var-tokens | 22 |
| 11 | http-body-format | 88 | 53 | bank-var-names | 14 |
| 12 | try-request-card-shape | 61 | 54 | tpl-vars-completion-wiring | 96 |
| 13 | try-request-card | 45 | 55 | bank-op-run-api-id | 46 |
| 14 | ai-sql-panel | 128 | 56 | preview-vars-api-id-wiring | 30 |
| 15 | asset-library | 460 | 57 | preview-abort-wiring | 42 |
| 16 | asset-id-filter | 41 | 58 | tpl-completion-provider | 55 |
| 17 | asset-library-edit | 214 | 59 | user-manual-markdown | 25 |
| 18 | asset-picker-cols | 48 | 60 | preview-markers | 22 |
| 19 | asset-delivery-toggle | 60 | 61 | icon-imports | 230 |
| 20 | log-asset-state-machine | 8 | 62 | query-bar-responsive | 17 |
| 21 | error-text | 166 | 63 | pager-xs-overflow | 9 |
| 22 | error-text-usage | 10 | 64 | mp-ops | 94 |
| 23 | i18n-key-gate | 10 | 65 | visible-cjk-scope | 3 |
| 24 | system-settings-draft | 58 | 66 | locales-parity | 16 |
| 25 | system-settings-i18n | 9 | 67 | error-key-coverage | 5 |
| 26 | global-search-i18n | 10 | 68 | diagnostics-key-coverage | 5 |
| 27 | bank-op-edit-read | 24 | 69 | user-manual-i18n | 12 |
| 28 | bank-op-http-tabs | 36 | 70 | glossary-bans | 20 |
| 29 | page-style | 136 | 71 | i18n-key-usage | 3 |
| 30 | chip-contrast | 133 | 72 | no-hardcoded-cjk | 3 |
| 31 | header-grid-overflow | 17 | 73 | sample-payload-i18n | 75 |
| 32 | mock-endpoint-button | 23 | 74 | assistant-intents | 10 |
| 33 | guards-registered | 5 | 75 | ai-assistant-sse | 23 |
| 34 | alert-contrast | 47 | 76 | manual-provider | 16 |
| 35 | drawer-size | 35 | 77 | ai-assistant-dock | 34 |
| 36 | token-drift | 17 | 78 | ai-assistant-settings | 16 |
| 37 | scroll-hint | 29 | 79 | ai-assistant-actions | 51 |
| 38 | heading-hierarchy | 17 | 80 | action-card-render | 18 |
| 39 | reduced-motion | 6 | 81 | assistant-notice | 8 |
| 40 | login-reflow | 18 | 82 | assistant-route | 32 |
| 41 | project-vars | 144 | 83 | ai-personal-flag | 10 |
| 42 | function-library-snippet | 116 |  |  |  |
| | | | | **合计** | **4830** |
<!-- recount:end -->

> 2026-10-30 这次是**脚本重数**（`scripts/recount-assertions.mjs`：把 `package.json`
> 的 test 链拆成 83 段逐个真跑、解析末行数字，末行不带数字的按 ✓ 行数）。它同时暴露
> 了上一版手工表的腐烂速度：2026-10-14 手工填的 39 段，两周后仓库已有 83 段，
> 另外 42 段从未进表 —— 而这张表唯一的价值就是「覆盖范围」。所以数字改由脚本写，
> 人手只维护上面那句日期。
>
> 两次历史教训（保留，因为下次还会想手填）：2026-10-10 与 2026-10-14 各查出 3 项
> 陈旧数、以及「没在表里」的整段（`pick-rule 170→210`、`error-text 89→103`、
> `project-vars 175→142`）。「对不上/漏掉的计数比没有计数更坏」——
> 它让人以为覆盖范围就是表里那些。

基线清单同时抄在 `src/utils/bankWriteGuard.ts` 与 `src/utils/matchOps.ts` 的头部注释
（各自记着**逐条断言清单**，改代码时一定会看到的地方）。2026-10-30 重数结果：
31/30/51 仍对得上；`match-ops` 是 **55**（旧表记 53，中间加过两条）。

> ⚠️ **2026-10-10 那次重数发现表漂得比预想远**：上一版写的 826 条里，
> pick-rule（170→**210**）、capture-targets（94→**156**）、sql-format（58→**74**）
> 三个都是旧数，而 page-style（120）、project-vars（175）**根本没在表里**。
> 也就是说「对过两轮」的那句自我评价并不成立。逐个实跑重数后整张重写，
> 下次再改断言数请直接重跑，别照着记忆填。

> **改任何一个脚本的断言数就回来重跑这张表，别照着记忆填** ——
> 对不上的计数比没有计数更坏（它让人以为覆盖范围没变）。
> （2026-10-10 与 2026-10-14 各因「照着记忆填 / 只填一部分」付出过一次代价，见上面两条⚠️。）

## `canonical-fixed-point.test.mts`：唯一一条**要打后端**的门禁

```bash
cd frontend && npm run test:canonical-gate     # 或 node --experimental-strip-types scripts/canonical-fixed-point.test.mts
```

它断言规格 §3.4 的跨语言不动点：对语料里的每个值 v，
**JS 侧的零缩进规范化(`JSON.parse(T)`) 逐字等于后端产出的 `T`**。`T` 由**真实后端**
（`POST /projects/{id}/bank-operations/preview` → `canonical_text`）产出，语料由本脚本
用 `node:sqlite` 自己写一个 `.db` 再让后端真去查 —— 所以 §3.3 那 6 类数字分歧
（`1.0` / `-0.0` / `1e-7` / `1e-5` / `1e16` / 超 2^53 整数）都是**走完整链路**拿到的。

**它不挂在 `npm test` 上，是有意的**：`npm test` 必须是纯 node、不联网的（规格 §9
第 ④ 条：CI 挂不了后端），把一条要打后端 HTTP 的脚本塞进去会让所有其他人的
`npm test` 全红。所以单列 `test:canonical-gate`。

**连不上后端就退出码 2，不跳过** —— 静默跳过的门禁等于没有门禁。

环境变量（都有默认值）：`CF_GATE_BASE`（默认 `http://localhost:8000`）、
`CF_GATE_USER` / `CF_GATE_PASS`（默认 `admin` / `admin123`）、
`CF_GATE_DB`（默认 `/tmp/cf6-fixed-point.db`）、`CF_GATE_MYSQL_DS` /
`CF_GATE_MYSQL_PROJECT` / `CF_GATE_SQLITE_DS` / `CF_GATE_PROJECT`。
不设时它自建项目（描述 `cf-fixed-point-gate`）+ sqlite 源，并在项目里认出名为
`cf-gate-mysql` 的源就跑第二遍 MySQL 链路。

## `json-tree-pickable.test.mts` 为什么特殊：它挂**真组件**

`pickable=false` 时「DOM 与加这个 prop 之前逐字节一致」是 10 个预览框使用方的护栏，
而仓里没有 jsdom / @vue/test-utils。所以这个脚本走 vite 的 `ssrLoadModule` 加载
**真实的 `JsonTreeView.vue`**（真实模板 + 真实 `walkJson`），再用
`vue/server-renderer` 渲染成 HTML 比对 sha256：

- 基线常量是**改动之前**的渲染结果（记在脚本头部）。变异验证 = 把
  `jpathFor` 里的 `props.pickable` 去掉 → 前 4 条断言必须变红。
- `server: { middlewareMode: true }` + `appType: 'custom'` ⇒ **不监听任何端口**
  （不是另起 dev server，更不是 5174；`vite.config.ts` 里的 `server.proxy/port`
  在 middleware 模式下不生效）。
- 唯一允许的归一化是 `data-v-xxxxxxxx`（scoped CSS 的 id，按**文件路径**哈希、
  与源码内容无关；NODE_ENV 不同会让 vue 插件切到按内容哈希）。其余一个字节都不归一化。

> **不要用 `--import 'data:text/javascript,...'` 那版写法**（2026-09-29 前本文件
> 记的就是它）：它**跑不起来**，`ERR_INVALID_URL` 退出码 1、0 条断言被执行。
> 原因是钩子注册写在 data: URL 里时，data: URL 没有 base，
> `register("./scripts/…")` 这个相对路径**无法再解析**。
> 改用 `register-guard-hook.mjs`：它用 `import.meta.url` 定位同目录的钩子文件，
> 于是 `--import` 只接一个干净的相对路径。

## `pick-rule-dom-roundtrip.test.mts`：唯一一条**要起真浏览器**的门禁

```bash
cd frontend && npm run test:dom-roundtrip
# 或 node --experimental-strip-types scripts/pick-rule-dom-roundtrip.test.mts
```

它钉的是**合成正则能不能活着穿过 `<input>`**（2026-09-30 修的缺陷 1：跨行拖选
合成出的正则在内存里匹配得上 → 「应用」闸绿灯 → 存库那条却因为 `<input>` 的
value 清洗（HTML「strip newlines」删掉 U+000A/U+000D）掉了换行 → 真捕获 0 命中、
变量 `null`，**无任何报错**）。

**为什么纯函数断言钉不住它**：`pick-rule.test.mts` 里原来那条跨行单例是**绿的**，
因为它只做 `new RegExp(r.regex).test(T)` —— **没走 DOM 往返**。纯函数测试钉不住
「序列化往返」：内存里的一切都对，只有过一趟 `<input>` 才坏。所以本脚本起**真的
Chromium**、用**真的 `<input>`**，并用 `<textarea>` 做对照（缺陷的另一半正在于
「只有 `<input>` 会清洗」）。

- 第 1 组是**环境自证**：先证明这个环境里的 `<input>` 真的会剥换行、`textarea` 不会。
  没有这一组，后面的断言在一个不修的世界上也可能恒绿。
- 第 3 组是**缺陷本体的对照**：把不转义的产出原样过一遍 `<input>`，**必须真的失配**
  —— 这样第 2 组才不是恒真断言。

**为什么不在 `npm test` 上**：与 `canonical-fixed-point` 同一处置 —— CI 的 frontend
job 只 `npm ci`，**不跑 `npx playwright install`**，把一条要起浏览器的脚本塞进去会让
所有其他人的 `npm test` 在 CI 上全红。playwright 是既有 devDependency，本仓的
`json-tree-pickable.test.mts` 已经用它做过浏览器级实测，所以不新增依赖。

**起不来就退出码 2，不跳过** —— 静默跳过的门禁等于没有门禁。
需要 `npx playwright install chromium`。

## `user-manual-markdown.test.mts`：唯一一条**读 `.md`** 的门禁

```bash
cd frontend && node --experimental-strip-types scripts/user-manual-markdown.test.mts
```

它把 `docs/user-manual.md` 用**产品同一个渲染器**（`marked`，`ManualDrawer.vue` 用的那个）
渲出来，断言代码块外**没有字面 `**`**，并且四处修复点的 `<strong>` **落在该落的词上**。

**为什么需要**：手册既不在 `.vue` 模板里、也不在后端代码里。三期验收的静态扫描器
（编译全部 `.vue` + 源码级补扫）**结构上看不见 `.md`** —— 于是「用户手册里 10 处星号裸显」
一路全绿到用户面前。同理，运行时来自 API 的文本（函数库抽屉）它也看不见。
要下「用户看不到星号」的结论，只能拿真渲染结果看。

**机制**：CommonMark 的 flanking 规则。`**「应用」**写入…` 里开定界符前是汉字、后是
CJK 标点 → 不算 left-flanking；闭定界符前是 `」`、后是汉字 → 不算 right-flanking。
整对强调不成立，于是星号裸显、**且 `<strong>` 会落到别的词上**（跨对配对）。
修法是把引号挪到强调外面（`「**应用**」`）。

- 第 3 组是**自证**：手册长度 / 标题数 / `<strong>` 总数下限 —— 防「读错文件」或
  「把强调全删光」也算过。
- 第 4 组是**变异对照**：把修复前的原句喂给同一渲染器，**必须复现出字面 `**`**。
  没有这一组，第 1 组可能只是恒真（本仓栽过两次否定式断言永真的坑）。
- 它用裸 `marked.parse`，与 `ManualDrawer` 的差异只有 heading 渲染器（加目录 id）。
  flanking 判定发生在 inline lexer 里、**早于 renderer**，所以两者结果一致 ——
  这是它敢当守卫的前提。

## node 版本要求

`--experimental-strip-types` 在 **Node 22.6.0** 才存在（22.5.1 及以前是
`bad option`，退出码 9）；**22.18.0 起类型剥离默认开启**，该 flag 变成 no-op
（带不带都能跑）。所以：

| Node | `--experimental-strip-types` | 带 flag | 不带 flag |
|------|------------------------------|---------|-----------|
| ≤ 18（**CI 原值**） | `bad option`，退出码 9 | ✗ 跑不了 | ✗ 跑不了 |
| 22.5.1 | `bad option`，退出码 9 | ✗ | ✗ |
| 22.6.0 – 22.17.x | 接受 | ✓ | ✗ `ERR_UNKNOWN_FILE_EXTENSION ".mts"` |
| **≥ 22.18.0（含 24.x）** | 接受（no-op） | ✓ | ✓ |

（2026-09-29 在 18.20.8 / 22.5.1 / 22.6.0 / 22.12.0 / 22.17.0 / 22.18.0 / 24.15.0
上逐个实跑 `scripts/match-ops.test.mts` 得出，非查文档。）

`package.json` 的 `engines.node` 记的是 `>=22.18.0`：取的是「flag 可省」那一侧的
下界，这样即使将来 Node 取消该 flag，脚本仍然能跑。
CI 固定用 `node-version: 24`（= 本地验证通过的版本线，类型剥离已默认开启）。

## 为什么放在这里而不是 /tmp

`src/utils/matchOps.ts` 的头部曾写着「脚本本身不入仓」——那是 2026-09-27 的状态：
脚本在 /tmp，一次清理或重启就归零，而断言清单是**这个文件唯一的防回归证据**。
三个月后没人能回答「这条不变量到底钉了哪些串」。所以本目录的脚本**入库**，
断言清单同时抄进被测源文件的头部注释（那边才是改代码时一定会看到的地方）。

放在 `scripts/` 而不是 `src/`：`tsconfig.json` 的 `include` 只有 `src/**/*`，
本目录**不在 vue-tsc 的编译范围**（`vue-tsc --noEmit` 验证过），也不会被 vite 打包。

## 那个 `--import` 是干什么的

`bank-write-guard-alias-hook.mjs` 是 node 的解析钩子，替 vite 补三件事：
`@/` 别名、无扩展名相对路径（`./client`）、以及变异副本写在仓库外时的
`element-plus`。没有它，node 连 `bankWriteGuard.ts` 都 import 不进来。

`register-guard-hook.mjs` 只是它的 `--import` 入口（`--import` 只接受一个
URL/路径，而钩子注册写在 data: URL 里时无法再解析相对路径，见上文）。

## 变异验证（改坏源码，确认这里变红）

五个脚本支持用环境变量把被测源文件指到**仓库外**的副本，因此不必动工作区：

| 环境变量 | 作用 | 适用脚本 |
|---|---|---|
| `BANK_WRITE_GUARD_SRC` | 被测 `bankWriteGuard.ts` 副本（绝对路径） | 三个 guard 脚本 |
| `FE_SRC` | `@/` 别名根，默认 `<frontend>/src` | 同上（副本在仓库外时才需要） |
| `MATCHOPS_SRC` | 被测 `matchOps.ts` 副本（绝对路径） | match-ops |
| `FN_LIBRARY_SRC` | 被测 `FunctionLibrary.vue` 副本（绝对路径） | function-library-snippet |
| `FN_MANUAL_PY` | 被测 `manual.py` 路径（相对仓库根，默认 `backend/app/template/manual.py`） | function-library-snippet |

`function-library-snippet.test.mts` 的 **10 个变异体全部变红**（2026-10-10 定稿，
复审后重跑核对，数字以本节为准）。含最承重的两条：去掉模板里的
`v-if="isSnippet(fn)"`（**29** 红）、把 `isSnippet` 的判据从 `kind === 'snippet'`
改成 `kind !== 'expr'`（**16** 红 —— 那正是会误伤 385 条无 `kind` 条目的写法）。

**「只隐藏试运行、保留插入」= 21 红**，复现方式（这个数字在 2026-10-10 复审里
被订正过一次：上一版这里写的是 3 红，但那个变异体其实不是这一类，改坏的是
「灰标那个 div」而不是按钮，实际只有 3 条断言响。按下面这样造才是真的半吊子）：

```bash
# 把「插入」那个 el-button 从 v-else 容器里挪出来，变成无条件渲染
cp src/components/workbench/FunctionLibrary.vue /tmp/mutant.vue
#   编辑：<div v-else class="fn-head-actions"> 里只留「试运行」，
#        「插入」单独放一个没有 v-if 的 <div class="fn-head-actions">
FN_LIBRARY_SRC=/tmp/mutant.vue \
  node --experimental-strip-types scripts/function-library-snippet.test.mts   # → 83 passed, 21 failed, exit 1
```

> ⚠️ 2026-10-14：下面是**在 104 条基线上**实测的红条数。加组 6 后基线是 116，
> 本次**没有逐条重跑**这些变异体（组 6 断的是 `.fn-desc`，与它们碰的按钮/snippet
> 路径不重叠；实测「让灰标无条件渲染」这一型仍是 16 红）。**当基线用请先重跑。**

其余 8 个变异体的红条数（同一份定稿脚本，104 条基线）：M1 删 `v-if` **29**、
M2 `v-if` 反转 **44**、M3 `!== 'expr'` **16**、M4 恒 false **32**、
M5 恒 true **25**、M7 删 `.fn-badge` 样式 **1**、M8 示例不换 `<pre>` **1**、
M9 「插入」传 signature **3**、M10 灰标文案改「试运行」 **9**。

⚠️ 反过来记一条**不该红的**：只在「试运行」按钮上加 `v-if="!isSnippet(fn)"`
而**不动外层容器**，104 条**全绿** —— 这是**对的**，因为整个
`fn-head-actions` 已经在 `v-if="isSnippet(fn)"` 的 `v-else` 里，snippet 卡片
压根不渲染它，内层那个 v-if 是冗余但无害的。半吊子的判据是「snippet 卡片上
真的多出了那个按钮」，不是「源码里有没有第二层 v-if」。

```bash
# 例：把 guessTableName 变异成恒返回「未知表」，table-name 脚本必须变红
cp src/utils/bankWriteGuard.ts /tmp/mutant.ts   # 改坏它
BANK_WRITE_GUARD_SRC=/tmp/mutant.ts \
  node --experimental-strip-types --import ./scripts/register-guard-hook.mjs \
  scripts/bank-write-guard.table-name.test.mts   # → 13 passed, 37 failed, exit 1
```

`bank-write-guard.table-name.test.mts` 的 **11 个变异体全部变红**（清单见该文件头）。
其中一条是「把 `guessTableName` 恒返回『未知表』」——这正是 2026-09-27 之前
114 条断言全都放过的那个变异（当时 3 个脚本里没有任何一条碰这个函数）。

## 改这些被测函数时

1. 先改源码，**不要改断言去迁就实现**——先判断是实现错还是断言错
   （`bankWriteGuard.ts` 头部记录了一次教训：断言写反了，若照错误断言改代码
   会漏问 `:request.path`，那是个完全合法的占位）
2. `npm test` 退出码要 0
3. 顺手做一次**变异验证**（把源码改坏，确认测试变红），把变异与失败数记进任务报告
