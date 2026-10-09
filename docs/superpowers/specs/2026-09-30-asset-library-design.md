# 资源库 + 响应模板返回图片/文件（2026-09-30 设计）

> 目标：项目级「资源库」菜单（上传一次、多处引用），响应模板支持返回图片与文件。
> 全仓此前**零上传基础设施**（无 multipart / FormData / UploadFile），本设计是新增地基。
>
> 前置：[2026-09-27-preview-unify-design.md](2026-09-27-preview-unify-design.md)
> （`BodyPreviewBox` 统一预览形态，本文复用不重造）

## 1. 背景与已核实的事实

| 事实 | 位置 | 对设计的影响 |
|---|---|---|
| `example.response_body` 是**文本**模板，MySQL `MEDIUMTEXT`（16,777,215 B） | `models/example.py:70` | base64 存得下，但上限被它卡死 |
| `SNAPSHOT_FIELDS` 含 `response_body`，`MAX_VERSIONS = 50` | `services/example_versions.py:26,29` | **base64 绝不能内联进响应模板**（50 × 6.7MB） |
| `response_format` 列是 `VARCHAR(16)` | `models/example.py:73` | 装得下 `image` / `asset`，**零迁移** |
| CT 优先级：显式 `response_headers` > `response_format` > 兜底 json | `routers/mock.py:718-734` | 图片需反转这条（§5） |
| mock 端点**免认证公开** | `routers/mock.py` | 禁 SVG、禁脚本类、禁代抓（§3、§5） |
| `redact_url()` 已存在 | `services/step_runner.py:2207` | 302 目标 URL 的**日志**脱敏直接复用 |
| `mockplat_system_settings` + `SETTING_DEFS` 注册表，注释写明「新增全局开关只加一行 + 前端自动渲染」 | `services/system_settings.py:1-3,46` | 配额等 3 项配置 **零前端改动** |
| `SystemSettingsView` 是 `v-for="g in groups"` 纯通用渲染 | `SystemSettingsView.vue:21-27` | 同上 |
| 最后一个迁移是 `0041` | `alembic/versions/` | 新迁移 `0042` |
| `require_member` / `require_member_strict` 已存在 | `deps.py:150,174` | 资源接口复用 |

## 2. 决策记录（全部已与用户确认）

| # | 决策 | 取值 | 否决的替代 |
|---|---|---|---|
| D1 | 图片字节来源 | 上传到资源库 + 模板内联 base64（**<64KB**，即 <65536B**）两条路 | 平台现生成（要引图像库）、302 跳 URL 当唯一方案 |
| D2 | 如何标记「这是图片」 | 新增 `response_format = image` / `asset` | 纯内容嗅探（属"猜"）、复用显式 CT 头 |
| D3 | SVG | **禁**，只放行位图 | 允许+attachment（图片 mock 废掉）、允许+CSP sandbox（多一个浏览器依赖） |
| D4 | 体积上限 | 单文件 **10MB**，可配，**硬顶 11MB** | 不限（撞 MEDIUMTEXT） |
| D5 | 日志 | 不存 base64 全文，存 `mime · 大小 · sha256:前缀` | 存全文（免认证端点会灌爆日志表） |
| D6 | 编辑器 | 同一 Monaco 模板编辑器 + base64 折叠 + 预览卡 | 专用图片区（丢掉插值能力）、只加 tab 不折叠（大文本卡） |
| D7 | 文件上传 | 项目级资源库，模板引用 | 纯泛化格式（无上传）、mock 接收上传（请求侧，另一方向） |
| D8 | 存储 | **base64 存 DB**（自包含、零基础设施） | 磁盘/对象存储（素材量涨到 GB 级时才需要） |
| D9 | URL 型资源 | **只 302，不代抓** | 代抓（在免认证端点开"任意外部 URL 抓取"原语 = 开放代理） |
| D10 | 生命周期 | 引用保护（硬拒+点名）+ 项目配额 | 全自动级联（删一个响应弄坏另外四个）、不管（运行时才炸） |
| D15 | 内联上限的边界与状态码 | 严格 **<65536 字节**（65535 过 / 65536 拒，按 §10.1-11 的测试用例裁定）+ 保存时用 **422**；**补充裁定见 §6「两个状态码是有意的分层取舍」** | 原文 §6 写「≤64KB」而 §10.1-11 写「65536 拒」—— **规格内部自相矛盾**（65536B 正好是 64KB）。且把状态码从仓库约定的 422 改成 400 要把检查复制到 5 条写入路径 |
| D16 | 资源类型互转 | **只做「本地 → URL」**（独立端点 `POST /assets/{id}/convert-to-url`）；**「URL → 本地」不实现、不留钩子** | ① URL→本地必须服务端代抓，而 mock 端点**免认证公开** —— 在那里开「任意外部 URL 抓取」原语就是**开放代理**，直接违反 §6/D9「绝不代抓」不变式；② 它必须先改规格才能做，属于产品决策而非实现补漏；③ 走 `outbound_guard` 抓取虽技术上可行（AI/步骤已在用），但那是**另一条带网络 I/O 的写路径**，要另立超时/大小/重定向一整套边界，不该顺手塞进本轮。<br>**为什么独立端点而非扩进 PUT**：PUT 语义是「改属性」、客户端可安全重试；转换是「换类型 + 丢字节」且**不可逆**。混在一起会让「改个名字」这条最无害的路径也带上丢数据的可能（同一 body 里既改名又转类型时，谁丢了字节说不清）。**换动作就该有自己的端点。**<br>**为什么不加 `confirm: true` 布尔**：一个「所有调用方都会无脑填 `true`」的布尔不是确认，只是把一次显式动作伪装成两次。不可逆性应由**端点本身**表达（路径独立 = 意图已明确），而不是靠一个必填开关。 |
| D17 | 部署形态与 `crypto.subtle` 的关系 | **图片照常显示**，只有「有没有变过」这一项核对不了；界面明说「无法核对是否变更（当前环境不支持计算指纹）」 | 曾误以为「查看图片」在纯 http 下**不出现**（我自己说错，已订正）。实读实现：`assetPreviewUrl` 在**算指纹之前**就设好了（`LogDetailDrawer.vue:541`），`sha256HexOf` 在 `subtle` 缺失时**返回 null 而非抛错**（`assetLibrary.ts:615`），`shaHintOf` 只在 `!hasPreview` 时返回空串 —— 三者合起来：**图必然显示，指纹降级为 null，提示是叠加的**。<br>⚠️ 返回空串是错的：空串会被 `shaVerdictOf` 当成「一个不同的摘要」→ **谎报「图已变更」**。这正是测试 `9h` 钉住「subtle=null → 返回 **null**」的原因。<br>⚠️ 自签证书点「继续」**不构成** secure context，现象一样 —— 要真生效必须是受信任证书的 HTTPS。 |
| D14 | 配额闸门的边界判定 | 用「存量 + 增量 **恰好等于**上限」作正向用例（`>` 而非 `>=`） | 用「199MB+1.5MB」—— 原写法算不通：199+1.5=200.5MB 已超 200MB 上限，却写「前者成功」 |
| D11 | 配额可配 | 系统设置新增分组「资源限制」，管理员配 | 硬编码、项目级覆盖 |
| D12 | 插值引用 | **v1 不支持**，只允许静态 `asset:<数字>` | 支持插值（删除保护降级为警告） |

## 3. 数据模型

### 3.1 新表 `mockplat_assets`

| 列 | 类型 | 说明 |
|---|---|---|
| `id` | PK | |
| `project_id` | `INT NOT NULL` | **不建外键**（见下方口径） |
| `kind` | `VARCHAR(8)` | `upload` / `url` |
| `name` | `VARCHAR(100)` | 项目内唯一（大小写不敏感） |
| `mime` | `VARCHAR(100)` | 上传时由 **magic number 嗅探**得出，不信扩展名 |
| `filename` | `VARCHAR(255)` | 原始文件名，进 `Content-Disposition` |
| `size_bytes` | `BIGINT` | url 型填 0（不代抓，大小未知） |
| `content_b64` | `MEDIUMTEXT` | 仅 `upload`；url 型 NULL |
| `url` | `VARCHAR(2048)` | 仅 `url` |
| `delivery` | `VARCHAR(10)` | `inline` / `attachment`，**默认 attachment** |
| `width` | `INT NULL` | 图片嗅探得出 |
| `height` | `INT NULL` | 同上 |
| `created_by` | `INT NULL` | 同上不建外键 |
| `created_at` / `updated_at` | `DateTime` | |

`UNIQUE(project_id, name)` + `INDEX(project_id)`

**⚠️ 不建外键约束**：`mockapi_schema.sql` 第 3-4 行明文「为兼容无 `REFERENCES` 权限的共享库账号，本脚本不创建外键约束；删除项目 / 删除用户的级联清理由应用层保证（见 `app/services/cascade.py`）」。迁移脚本与 DDL 脚本必须长得一样，所以 `0042` 同样不建外键，**项目级联删除要在 `cascade.py` 的 `cascade_delete_projects()` 里显式加一行**（`assets` 排在 `api_examples` 之前删，因为 `asset_refs` 指向它）。

**`width`/`height` 不引图像库**：PNG/GIF/JPEG 的宽高都在文件头固定位置，手写解析约 50 行即可（PNG 读 IHDR 偏移 16..24；GIF 读逻辑屏描述符偏移 6..10；JPEG 逐段扫 SOFn 标记）。**不引 Pillow / opencv** —— 为了一张缩略图引入二进制依赖不划算。

资源列表的缩略图同样**不生成服务端缩略图**：直接 `<img src="预览端点">` + CSS 缩放（`loading="lazy"` 避免一次性拉 50 张 10MB 图）。代价是滚动时按需拉原图，因此**列表默认每页 20 条**。

**配额按 `size_bytes`（原始字节）计**，不用 base64 后字节 —— 用户对"我传了 10MB"的认知是原始大小。但要知道 DB 实际占用是 ×1.33，UI 上明写这一点。

### 3.2 example 行加一列

`api_examples.asset_refs`（JSON，可空，**服务端维护的派生列**）

- 每次写 `response_body` 时从文本抽出静态 `asset:<id>` 写入
- **不进 `SNAPSHOT_FIELDS`**：派生列，回滚时随 body 重新推导；也避免历史版本表沾它
- 同步点只有 4 处（全在我们代码里，无外部旁路）：example 创建/更新、版本回滚、端口导入、example 删除

**为什么不用 `LIKE '%asset:12%'` 反查**：`response_body` 是 MEDIUMTEXT，每行可达 16MB，几百行就是 GB 级扫描。改存小 JSON 列后，删资源时 `JSON_CONTAINS` 只读小列，**完全不碰 response_body 的溢出页**。

## 4. 系统设置（新增分组「资源限制」）

| key | 类型 | 默认 | 范围 | 标签 |
|---|---|---|---|---|
| `asset_quota_mb` | int | **200** | 1 ~ 10240 | 项目资源配额（MB） |
| `asset_max_file_mb` | int | **10** | 1 ~ **11** | 单文件大小上限（MB） |
| `asset_batch_files` | int | **10** | 1 ~ 50 | 单次上传文件数上限 |

**为什么 `asset_max_file_mb` 的 max 是 11 而不是 12**：

```
12 MiB = 12,582,912 B → base64 = ceil(12582912/3)×4 = 16,777,216 B
MEDIUMTEXT 上限                              = 16,777,215 B
                                            差 1 字节 → INSERT 失败
11 MiB = 11,534,336 B → base64 = 15,379,116 B（占 91.6%）→ 安全
```

设成 12 会造出「刚好差 1 字节」的幽灵 bug，只在传满 12MB 时炸。

- 生效路径：复用 `get_int_setting(session, key, fallback)`（库值优先、非法值 fail-safe 回退默认，该函数已实现并有测试）
- **不缓存** —— 与既有 `ai_timeout_s` 同口径，YAGNI
- **单次请求总量**不另设开关：上界 = 单文件上限 × 文件数上限（默认 10×10 = 100MB），调小任一项即收紧
- **不做**：项目级覆盖、环境变量兜底、改小配额后自动回收

**管理员把配额调小到低于当前用量时**：

- 不自动删任何资源
- **不阻断已有资源的返回**（已在用的图照常发，不让用户接口突然挂掉）
- 只在下次上传时拦（400 + 「当前 213MB / 上限 200MB」）
- 资源库页顶部显示红色超限提示，人工清理

自动删或自动停发都会造成「管理员改了个数，用户接口就坏了」这种极难排查的事故。

## 5. 上传校验（纵深防御，按序执行）

1. **单文件 ≤ `asset_max_file_mb`** —— 留足 base64 ×1.33 撞 MEDIUMTEXT 的余量
2. **magic number 嗅探真实类型** —— 不信扩展名、不信客户端 `Content-Type`。同一份 sniff 函数也供图片响应复用
3. **拒脚本类类型**（`html` / `svg` / `xhtml` / `xml` / `xsl`）—— 这些字节将来在 mock 站点上原样发给客户端就是给自己开 XSS。**存储时就拒**，不留后患
4. **文件名净化** —— 不是洁癖：`filename` 会进 `Content-Disposition: attachment; filename="..."`，引号/CRLF 即**响应头注入**
5. 资源名 `^[A-Za-z0-9_\u4e00-\u9fa5-]{1,100}$`，撞名给明确提示而非 500
6. **URL 型**：scheme 只允许 `http`/`https`（拒 `file://` `gopher://` `data:` `javascript:`），长度上限 2048。**不代抓故无需 SSRF 闸门**

## 6. 引用与运行时

**不新增 `asset_id` 列** —— 资源引用写在 `response_body` 里，body 是唯一真源，版本回滚/导入导出/匹配全部自动生效。编辑器的资源选择器只是往 body 写 `asset:12` 文本。

| `response_format` | body 渲染后形态 | 用途 |
|---|---|---|
| `image` | `data:image/png;base64,…` 或裸 base64 | 动态小图（前置步骤捕获的 base64），**<64KB**（<65536B）|
| `asset` | `asset:<id>`（**仅静态数字**，D12） | 引用资源库 |

**两个上限防的不是同一件事**：
- `asset_max_file_mb`（10MB）= 上传到资源库的单文件上限 → 撞 MEDIUMTEXT 物理天花板
- 64KB = 直接内联在响应模板里的 base64 上限（**严格小于 65536 字节**） → 防 `example_versions` 把 6.7MB 复制 50 份撑爆历史版本表

### ⚠️ Content-Type 一律以 magic number 嗅探为准

**`data:` URI 里声明的 mime 不参与 Content-Type 派发。**

理由：`X-Content-Type-Options: nosniff` 会**禁止**浏览器纠正 Content-Type —— 一张 JPEG 被声明成 `image/png` 再加 nosniff，Chrome 直接不渲染（而不是"猜出来能显示"）。所以：

```
解码字节 → sniff 真实 mime → 用它派发 CT + nosniff
data: URI 声明的 mime → 仅做交叉校验，不一致时记 warning，不阻断、不改结果
```

这条同时消灭了「裸 base64 默认 image/png」这个错误策略：裸 base64 也走 sniff，JPEG 就派发 `image/jpeg`。嗅探与派发共用 §5 的同一个函数。

### 64KB 双重校验

`image` 格式的 body 在**两处**都要查，只查一处会漏：

- **保存时**：body 文本超 64KB 直接报错（用户立刻看到，不等到线上才发现）。
  **状态码用 422 而非 400**：本仓库 schema 层校验一律 422（FastAPI 约定），
  凑 400 要把同一份检查复制到 5 条写入路径各写一遍 —— 那正是 `asset_refs.py`
  docstring 反对的形态（同一规则散落在多处，迟早分叉）。
- **运行时**：`${…}` 插值可能膨胀超限，渲染后仍要再查一次，超限按渲染失败处理（与现有 `render_failed` 同路径：对外 500 已脱敏，细节只进服务端日志）

#### D15 补充裁定：两个状态码是**有意的分层取舍**，不是遗漏（2026-10-05）

上面「保存时用 422」只说了请求**显式**带 `response_format=image` 的那条路。
实现落地后这道闸门有**两个**状态码，分裂的原因是**闸门有两处实现**：

| 触发条件 | 拦在哪 | 状态码 |
|---|---|---|
| 请求**显式**带 `response_format=image` | `schemas/example.py::ExampleUpdate` 的 `@model_validator` → FastAPI 请求体校验 | **422** |
| 请求**不带** `response_format`（`PUT` 只改 body、生效格式取自**库里那一行**） | `routers/examples.py::update_example` 按生效格式算，失败转 `AppError(BAD_REQUEST)` | **400** |
| 运行时（渲染后字节超限） | `services/asset_response.parse_image_body` | **500**（按渲染失败处理） |

**接受这个分裂**，理由三条：

1. 统一成 400 只有两条路，都比收益贵：要么**删掉 schema validator** ——
   而 `port.py` 的导入路径直接构造 `ExampleUpdate`，**不经路由层**，删了就
   重新打开那个洞；要么加一个**全局异常处理器**把 RequestValidationError 翻成
   400，那是全仓所有 422 的语义变更，波及面远超本设计。
2. 前端 `errorTextOf`（`utils/assetLibrary.ts`）**同时吃得下两种响应体**，
   用户侧无感。它先读 `data.message`（400 那种 `AppError` 形状），再读
   `data.detail` 数组并交给 `detailToUserText` 翻成人话（422 那种 FastAPI
   形状，任务 11 补的分支）。⚠️ 注意它是按**响应体形状**分支的、**不看
   status code** —— 所以这个「无感」比「分别处理了 400 和 422」更成立：
   状态码怎么分裂都不影响它取文案。
3. **关键事实：闸门确实生效了。** 第二行那条正是它原先漏掉的那条路
   （`85503a5` 修掉，`test_update_without_delay_fields_still_checked`
   的期望从 200 翻成 400）。所以状态码分裂是**表现层**问题，不是**拦截**问题。

⚠️ 别把「两个码」当成「两道闸门」—— 是**一道规则、两处实现**，判据只有
一份（`check_inline_with_format` + `INLINE_MAX_BODY_CHARS`）。

### 运行时插入点

现有 `渲染 → 后置步骤 → write_log → Response` 之中，在**后置步骤之后、写日志之前**解码。

顺序有讲究：后置步骤看到的仍是文本形态（`asset:12` 或 ≤64KB base64），因为「后置不能改 body」是结构保证，解码必须在其后。

```
kind=url    → 302，Location 原样
kind=upload → 解 base64 → CT = asset.mime
              delivery=inline      → 内联
              delivery=attachment  → Content-Disposition: attachment; filename="…"
              一律加 X-Content-Type-Options: nosniff
```

### Content-Type 优先级反转（仅图片/资源格式）

现有规则是「显式 CT > `response_format` > 兜底 json」（`mock.py:718-734`）。图片场景必须反转：若 CT 指向非 `image/*`（或被显式 CT 改掉），解码出的字节与头对不上，浏览器只显示坏图。

> `response_format ∈ {image, asset}` → **一律按图片/资源发**：CT 由 data URI 或资源 mime 决定，**忽略显式 `Content-Type`**，并强制 `nosniff`。UI 上把 Content-Type 响应头输入灰掉。

反向不动：用户没选这两个 tab、手填了 `image/*` CT 的老数据，行为与现在完全一致（照发字符串）。

### ⚠️ 302 的 Location 必须原样

URL 里的 `access_token` 一个字都不能改 —— 改了跳转就坏。密钥只在**日志侧**用 `redact_url()` 脱敏，与手册「HTTP 回调地址脱敏后才记」同口径。

**安全残余（不假装是零）**：免认证端点 + 成员可配的任意跳转 = 平台域名能当钓鱼跳板。风险边界是「只有项目成员能创建这种资源」，判断可接受。

## 7. 接口

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| GET | `/api/v1/projects/{pid}/assets` | `require_member` | 列表（含 size/引用数/缩略图信息） |
| POST | `/api/v1/projects/{pid}/assets` | `require_member_strict` | multipart 上传（≤`asset_batch_files` 个） |
| POST | `/api/v1/projects/{pid}/assets/url` | `require_member_strict` | 新建 URL 型资源 |
| PUT | `/api/v1/projects/{pid}/assets/{id}` | `require_member_strict` | 重命名 / 改 delivery（**不含互转**，见 D16） |
| POST | `/api/v1/projects/{pid}/assets/{id}/convert-to-url` | `require_member_strict` | **本地 → URL** 互转（**不可逆**，丢字节；URL → 本地**不做**，见 D16） |
| DELETE | `/api/v1/projects/{pid}/assets/{id}` | `require_member_strict` | 有引用 → 400 + 点名 |
| GET | `/api/v1/projects/{pid}/examples/{eid}/image` | `require_member` | **预览**：从 example 当前 `response_body` 现取现解码，返回字节+CT |

预览端点被**编辑器预览卡**与**调用日志「查看图片」**共用。

## 8. 前端

侧栏「当前项目」分组新增「资源库」（与「全局变量」并列）→ 路由 `/projects/:id/assets`。

响应模板格式 tab 加两个：**图片** | **资源**

| | 交互 |
|---|---|
| 图片 | base64 折叠条（`data:image/png;base64,iVBORw0KG…（共 1.2MB）` + 展开原文）+ 预览卡 |
| 资源 | **资源选择器**（搜索 + 缩略图列表），选中往 body 插入 `asset:12`；body 仍可见可改 |
| 两者 | 预览走 §7 的预览端点；未保存时按钮置灰 +「保存后可预览」；Content-Type 响应头灰掉；✎ 格式化与 AI 助手禁用 |

**折叠时绝不把全文灌进 Monaco**（2MB base64 会卡），只渲染摘要条；点「展开原文」才 mount Monaco 灌全文。

**试一试（TryRunner）**：
- image / attachment：`resp.blob()` 而非 `resp.text`（否则二进制变乱码），`URL.createObjectURL` 后 `<img>` / 下载链接
- **302 资源**：`fetch` 跟随跳转会撞**外部站点 CORS**，blob 读不回来。故不试图渲染，直接显示「已跳转到 `<url>`」+ 可点链接。这与「不代抓」语义一致，也诚实反映「外部挂了这里就废」

**调用日志**：`response_body` 落摘要 `image/png · 1.2MB · sha256:ab12cd34`，或 `302 → <脱敏 URL>`。日志详情显示摘要行 +「查看图片」→ 调 §7 预览端点。

界面必须明写：**显示的是该响应当前的内容**（正文不入库）；sha256 不符时提示「图已变更」。

## 9. 错误文案（vendor-neutral）

| 场景 | 文案 |
|---|---|
| 图片模板为空 | `图片格式下模板不能为空` |
| 内联 base64 超 64KB（保存时 / 运行时） | `内联图片上限 64KB，请改用资源库引用` |
| 非合法 base64 | `模板不是合法的 base64 图片数据` |
| mime 不在白名单 | `暂不支持 {mime}，可用：png / jpeg / gif / webp / bmp / ico` |
| 资源格式下模板内容不合法 | `资源格式下模板应为 asset:<资源ID>` |
| 引用不存在的资源 | `引用的资源 #12 不存在或已被删除` |
| 引用别的项目的资源 | 同上（**不区分**，避免探测其它项目资源是否存在） |
| 资源项目不匹配（`asset:` 后不是数字） | `资源格式下模板应为 asset:<资源ID>` |
| URL 型资源：网址为空 | `网址不能为空` |
| URL 型资源：含非 ASCII（中文/重音符等） | `网址不能含中文或特殊字符，请用浏览器地址栏复制已转义的完整网址` |
| URL 型资源：含控制字符或空格 | `网址不能含控制字符或空格，请检查是否粘贴完整` |
| convert-to-url 目标已是 URL 型 | `该资源已经是链接类型，无需转换` |
| convert-to-url 目标 kind 不是 upload | `该资源类型无法转换，请重新上传后再试` |
| 上传类型是脚本类 | `出于安全考虑不支持存放 {mime}（浏览器会执行其中的脚本）` |
| 上传超单文件上限 | `{name} 为 11.2MB，超过单文件上限 10MB` |
| 上传超配额 | `项目资源已用 213MB / 上限 200MB，请先清理` |
| 预览端点：非图片/资源格式 | `该响应不是图片格式` |
| 批量文件数超限 | `一次最多上传 10 个文件，本次 {n} 个` |

**硬性**：不整页倾倒堆栈、不出现 500、不出现英文异常类名。

**CT 反推不参与 `asset`**：`ExampleEditor.syncFormatFromHeaders()` 靠 Content-Type 反推 format，但 `asset` 格式的 CT 由**具体资源**决定（可能是 `image/png` 也可能是 `application/pdf`），无法一一映射回 `asset`。因此 `asset` 格式**只由 `response_format` 字段本身决定**，反推时跳过（现有 `RESP_FORMAT_TO_CT` 只加 `image → image/png`，不加 `asset`）。

## 10. 测试（DoD 三关）

### 10.1 后端（MySQL 测试库 `mockapi_test`，**不用 sqlite**）

| # | 用例 | 断言 |
|---|---|---|
| 1 | 配额边界：存量 199MB + 增量 1MB（合计 200MB 恰好用满）/ 存量 201MB + 1KB | 前者成功（**恰好等于上限**）；后者 400 且文案含「上限」与当前用量 |
| 2 | 单文件恰好 10MB / 10MB+1B | 前者成功；后者 400 |
| 3 | 批量 11 个 / 10 个 | 前者 400 点名数量；后者成功 |
| 4 | 删被引用的资源 | 400 且列出「接口路径 · 响应名」；解除引用后 204 |
| 5 | **`asset:1` 不得误匹配 `asset:12`** | 删 #1 时若只有 #12 在用，不误报也不漏报 |
| 6 | `.html`/`.svg` 改名成 `.png` 上传 | 400（magic number 嗅探，不信扩展名） |
| 7 | filename 含 `\r\nX-Injected: 1` | 拒绝；响应头里**不得出现**注入字段 |
| 8 | URL scheme `file://` / `javascript:` | 400；`http://127.0.0.1/` **允许存**（不代抓故无 SSRF 面） |
| 9 | 302 目标带 `?access_token=secret` | `Location` 原样含 secret；**日志里是 `***`** |
| 10 | A 项目引用 B 项目的资源 | 400，且不泄露 B 资源是否存在 |
| 11 | 内联 65535B / 65536B | 前者成功；后者 400（**保存时**与**运行时**各测一次） |
| 12 | **JPEG 字节声明为 `data:image/png`** | 响应 CT 是 `image/jpeg`（嗅探为准），且 `nosniff` 下浏览器**能显示** |
| 13 | 迁移 0042 | 临时库 upgrade→downgrade→upgrade 三轮 |
| 14 | 存量 example（json/xml/html/text） | 响应**逐字**不变 |

### 10.2 前端

- `cd frontend && ./node_modules/.bin/vue-tsc --noEmit` 干净
- `vite build` 通过
- 5173 端口逐点：折叠/展开后编辑器与 body 不失同步；未保存时预览置灰；试一试对 image / attachment / 302 三种表现各自正确

### 10.3 质疑者审计清单

- **协议/语义**：CT 优先级反转只作用于新增的两个 format 值，老数据路径逐字未动
- **安全**：SVG 拒（§2 D3）；脚本类存储即拒；`Location` 原样 vs 日志脱敏的分工；`nosniff`；响应头注入；跨项目 404/400 不区分；免认证端点无 fetch 原语
- **存量兼容**：`response_format` 零迁移；`asset_refs` 不进快照；`SETTING_DEFS` 追加不影响既有 key
- **前后端契约**：`response_format` Literal 加两个值（schemas/example.py 两处 + 前端 api/examples.ts）；`port.py` 走 `ExampleBase` 自动跟随
- **迁移可逆**：0042 upgrade/downgrade 临时库试跑三轮
- **错误文案**：逐条比对 §9

## 11. 部署项（DEPLOY.md 当前一个字都没有）

| 项 | 要求 | 后果 |
|---|---|---|
| MySQL `max_allowed_packet` | ≥ **16M**，且**必须显式确认**（`SHOW VARIABLES LIKE 'max_allowed_packet'`） | 值不足时接近上限的 INSERT 被服务端拒绝、连接被掐，表现为上传报网络错误 / `MySQL server has gone away`。⚠️ **不要写「默认 4MB」**：本平台支持 MySQL 5.7.8+ 与 8.0，**5.7 服务端默认 4MB、8.0 已提高到 64MB** —— 「默认 4MB」对 8.0 用户是错的。实际值随版本、发行版与初始化方式而变，`DEPLOY.md:448` 有自查步骤 |
| nginx `client_max_body_size` | **12m** | 默认 1MB 时请求到不了 FastAPI，浏览器只看到 413 |
| 新增依赖 | `python-multipart` | FastAPI 收 multipart 必需 |
| 备份体积 | 提示：资源以 base64 入库，备份 ≈ 原件 ×1.33 | 容量规划 |

## 12. 交付拆分

| 段 | 内容 | 独立可交付 |
|---|---|---|
| **A** | 资源库：菜单、上传、存储、配额、引用保护、预览/下载 | ✅ 上传完就能当素材管起来 |
| **B** | 响应模板引用：格式 tab、`asset:` 解析、内联 base64、预览卡、试一试、日志 | ✅ 依赖 A |

先 A 后 B。B 单独交付无意义（没有资源可引）。

## 13. 改动文件清单

**新增**
- `backend/alembic/versions/0042_assets.py`（upgrade/downgrade 可逆）
- `backend/app/models/asset.py`
- `backend/app/services/asset_store.py`（上传校验 + magic number 嗅探 + 配额）
- `backend/app/services/asset_refs.py`（静态 `asset:<id>` 提取与同步）
- `backend/app/routers/assets.py`
- `backend/tests/test_assets.py`
- `frontend/src/views/AssetLibraryView.vue`
- `frontend/src/api/assets.ts`
- `frontend/src/components/workbench/AssetPicker.vue`（资源选择器）
- `frontend/src/components/common/ImagePreviewCard.vue`（预览卡）

**修改**
- `backend/app/models/example.py`（`asset_refs` 列）
- `backend/app/models/__init__.py`
- `backend/app/services/cascade.py`（项目级联加 `assets`）
- `backend/app/schemas/example.py`（`response_format` Literal 加 `image`/`asset`；`asset_refs` 不进 schema）
- `backend/app/schemas/asset.py`（新增）
- `backend/app/routers/examples.py`（写 body 时同步 `asset_refs`）
- `backend/app/routers/mock.py`（解码 + CT 派发 + 日志摘要）
- `backend/app/services/example_versions.py`（回滚时重推 `asset_refs`）
- `backend/app/services/system_settings.py`（3 行注册项）
- `backend/app/main.py`（挂载 assets 路由）
- `frontend/src/api/examples.ts`（类型）
- `frontend/src/components/workbench/ExampleEditor.vue`（格式 tab、折叠、预览卡、禁用项）
- `frontend/src/components/workbench/LogDetailDrawer.vue`（摘要 + 查看图片）
- `frontend/src/components/workbench/TryRunner.vue`（blob 通道）
- `frontend/src/components/AppShell.vue`（侧栏入口）
- `frontend/src/router.ts`（`/projects/:id/assets`）
- `mockapi_schema.sql`（`mockplat_assets` + `asset_refs`）
- `docs/user-manual.md`（资源库章节 + 响应模板图片/文件格式）
- `DEPLOY.md`（§11 四项）
