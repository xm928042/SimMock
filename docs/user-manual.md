# 用户手册

Mock API Platform 的操作与模板参考。适合两类读者：

- **测试工程师**：想快速把接口 mock 出来，看第 2 章「快速上手」和第 3 章「工作台」。
- **模板开发者**：想深入用响应模板动态生成数据，看第 5 章「模板语法」到第 8 章「函数库」。

> 图标约定：本文中出现的 <kbd>?</kbd> 图标在页面上都可点击打开手册，并跳到当前功能对应的章节。

---

## 1. 术语（terminology）

| 名词 | 含义 |
|------|------|
| 项目（Project） | 一组共享 base_path 的 Mock 接口集合。URL 上表现为 `/mock/{project_code}/...` |
| 目录（Directory） | 项目内部的分层结构，纯组织用，不影响匹配 |
| 接口（Api） | 一条 `method + path` 定义，比如 `GET /users/{id}` |
| Stub / 响应模板 | 同一接口下的多个响应样本；用「匹配条件」路由，或作为 default 兜底 |
| 匹配条件 | Header / Query 上的等值/正则/JSONPath 等断言，控制哪个 Stub 命中 |
| 模板 | Stub 的响应体，可以带 `${...}` 表达式和 `$if / $repeat / ...` JSON 指令 |

---

## 2. 快速上手（quickstart）

三分钟起一个可用的 mock 接口：

1. **新建项目**：项目列表页 → 新建项目。填「编码」（如 `demo`），Base Path 会自动填 `/demo`。
2. **进入工作台**：点项目的「工作台」，左侧目录树。
3. **新建接口**：顶部「新建接口」→ 填方法 `GET`、路径 `/hello`、匹配方式 `exact`。
4. **编辑响应**：右侧编辑区，直接改模板：

   ```json
   { "hello": "${request.query.who || 'world'}" }
   ```

5. **测试命中**：任何终端跑：

   ```bash
   curl 'http://<平台地址>/mock/demo/hello?who=alice'   # 本地开发是 http://localhost:5173
   ```
   返回 `{"hello":"alice"}`。

## 3. 工作台（workbench）

工作台上下分区：

- **顶栏**：项目名 + 新建目录 / 新建接口 / 更多下拉
- **左侧**：目录树 + 接口列表，支持右键新建/重命名/移动
- **右侧**：接口详情，包含 header 信息、Stub 列表、Stub 编辑器
- **「更多」下拉**：日志 / 设置 / 导出 / 导入 / 数据银行 / 手册

## 4. 接口与 Stub（api-and-stubs）

一个接口下可以挂多个 Stub。规则：

- 每个 Stub 有可选的「匹配条件」，全部满足才算命中
- **未填任何匹配条件** 的 Stub 是 default 兜底，任意请求都能命中
- 有多个 Stub 命中时按**条件精确度**取最优，精确度并列按拖拽排序（详见第 12 章）

### 4.1 保存与切换（stub-save）

编辑 Stub 后**必须点保存**才落库。切换到别的 Stub / 别的接口时，如果当前 Stub 有未保存改动，会弹确认框。

### 4.2 历史版本与回滚（stub-versions）

响应模板编辑器工具栏的「更多」下拉里有「历史版本」（时钟图标），每次保存都会自动记录一版快照
（**内容与上一版相同则不重复记录**，每模板保留最近 **50** 版），修改导致数据丢失时可以找回。

版本列表（新→旧）显示：版本号 / 来源 / 操作人 / 时间 / 状态码 / 正文字符数。

**来源标签**：

| 标签 | 含义 |
|------|------|
| 创建 | 初始创建（v1） |
| 手动保存 | 编辑器点保存 |
| AI 应用 | AI 助手「保存并试一试 / 填入并保存」落库 |
| 回滚 | 一次回滚操作（回滚本身也记版本） |

**查看**：点「查看」进入只读详情——正文（JSON 自动缩进美化）、状态码、响应格式、模板名；
点「← 返回列表」退回。

**回滚**：点「回滚」→ 二次确认 → 该版本的全部字段（正文/状态码/响应头/匹配条件/前置步骤/
延迟策略等）写回当前模板并**立即保存**，同时记一条「回滚」版本。因此：

- 错误的修改不会消失——它仍在历史里，可以再次回滚找回
- 回滚后编辑器为「已保存」状态（不会误报未保存修改）
- 「AI 应用」标签帮您区分哪些版本是 AI 生成的，回滚时心里有数

> 试一试的「测试发送」命中的是**已保存**的模板——改完想验证又怕改坏，先看历史版本：
> 随时可回滚。

### 4.3 复制 curl（copy-curl）

接口详情顶部有「cURL」按钮，一键复制当前接口的调试命令；使用时把里面的 `{param}` 占位替换成具体值。

---

## 5. 匹配条件（match-conditions）

匹配条件分两层：**接口级路径匹配**（决定哪个接口命中）和 **Stub 级条件匹配**（同一接口内路由到哪个 Stub）。

### 5.1 接口级匹配方式（match-types）

接口的 path 支持四种匹配方式，在顶部下拉框中选择：

| 匹配方式 | 说明 |
|----------|------|
| 精确匹配（exact） | URL 路径必须完全相等 |
| 路径参数（template） | 用 `{param}` 占位，参数注入 `path_params` |
| 包含匹配（contains） | 请求路径包含接口 path 子串即命中 |
| 正则匹配（regex） | path 整体当 Python 正则 `re.fullmatch` 跑 |

**命中优先级**：精确匹配 > 路径参数 > 包含匹配 > 正则匹配；同类型中优先级数字大者优先。

#### 详细示例

**示例 1：精确匹配（exact）**

接口配置：`GET`，path `/orders/list`，匹配方式 `精确匹配`

| 请求路径 | 是否命中 | 说明 |
|----------|----------|------|
| `/orders/list` | ✅ 命中 | 路径完全相等 |
| `/orders/List` | ❌ 不命中 | 大小写不同 |
| `/orders/list?page=1` | ✅ 命中 | query 不影响 path 匹配 |
| `/orders/list/123` | ❌ 不命中 | 路径多了一段 |

**示例 2：路径参数（template）**

接口配置：`GET`，path `/orders/{id}`，匹配方式 `路径参数`

| 请求路径 | 是否命中 | 提取到的 path_params |
|----------|----------|---------------------|
| `/orders/123` | ✅ 命中 | `{ id: "123" }` |
| `/orders/abc` | ✅ 命中 | `{ id: "abc" }` |
| `/orders/` | ❌ 不命中 | `{id}` 要求至少一个非 `/` 字符 |
| `/orders/123/items` | ❌ 不命中 | 路径多了一段 |

> 模板里用 `${path_params.id}` 取值，如 `"orderId": "${path_params.id}"`。

**示例 3：包含匹配（contains）**

接口配置：`GET`，path `/orders`，匹配方式 `包含匹配`

| 请求路径 | 是否命中 | 说明 |
|----------|----------|------|
| `/api/orders` | ✅ 命中 | `/orders` 是子串 |
| `/orders/123/items` | ✅ 命中 | `/orders` 是子串 |
| `/orders` | ✅ 命中 | 完全包含 |
| `/users` | ❌ 不命中 | 不含 `/orders` |

**示例 4：正则匹配（regex）**

接口配置：`GET`，path `/ord-(?P<cat>\d+)`，匹配方式 `正则匹配`

| 请求路径 | 是否命中 | 提取到的 path_params |
|----------|----------|---------------------|
| `/ord-42` | ✅ 命中 | `{ cat: "42" }` |
| `/ord-999` | ✅ 命中 | `{ cat: "999" }` |
| `/ord-abc` | ❌ 不命中 | `\d+` 不匹配字母 |
| `/ord-` | ❌ 不命中 | `\d+` 要求至少一个数字 |

### 5.2 Stub 级匹配条件（stub-conditions）

同一接口内跨多个 Stub 路由：所有条件都命中才算命中该 Stub（AND 关系）。
条件类型分三组，每组可添加多条：

- **Header 条件**：匹配请求头（如 `X-Auth`、`Content-Type`）
- **Query 条件**：匹配 URL 查询参数（如 `version`、`page`）
- **Body 匹配**：匹配请求体字段，支持点号路径（`user.id`）和 JSONPath（`$.data.id`）

所有条件之间是 AND 关系——全部满足才算命中。留空所有条件的 Stub 作为 default 兜底。
打开右侧「试一试」抽屉可执行命中测试，验证条件配置是否正确。

#### 算子一览

Header / Query / Body 三组条件使用同一套算子：

| 算子 | 中文 | 值输入框 | 说明 |
|------|------|----------|------|
| `equalTo` | 等于 | 显示 | 完全相等；可开启忽略大小写 |
| `notEqual` | 不等于 | 显示 | 与 equalTo 相反；可开启忽略大小写 |
| `contains` | 包含 | 显示 | 子串匹配；可开启忽略大小写 |
| `notContains` | 不包含 | 显示 | 子串不匹配；可开启忽略大小写 |
| `matches` | 正则 | 显示 | Python 正则语法 |
| `exists` | 存在 | 隐藏 | 字段存在即命中 |
| `absent` | 不存在 | 隐藏 | 字段不存在即命中 |

> **Body 字段路径**使用点号语法，如 `user.id`。`$.user.id` 和 `user.id` 效果相同（`$.` 前缀会自动去掉），可按习惯任选一种写法。支持嵌套对象（`user.address.city`）和数组下标（`items[0]`）。

#### 详细示例

**示例 1：等于（equalTo）**

Stub 配置：Header 条件 → 名 `X-Tag`，算子 `等于`，值 `vip`

| 请求 Header | 是否命中 | 说明 |
|-------------|----------|------|
| `X-Tag: vip` | ✅ 命中 | 完全相等 |
| `X-Tag: VIP` | ❌ 不命中 | 大小写不同（开启 **Aa** 忽略大小写后命中） |
| `X-Tag: vipuser` | ❌ 不命中 | 不完全相等 |
| （无 X-Tag） | ❌ 不命中 | 字段不存在 |

> 点击值输入框右侧的 **Aa** 按钮可切换忽略大小写（高亮=开启）。开启后，`X-Tag: VIP`、`X-Tag: Vip` 均命中。Header / Query / Body 三组条件均支持此选项，适用于 equalTo、notEqual、contains 算子。

**示例 2：不等于（notEqual）**

Stub 配置：Query 条件 → 名 `version`，算子 `不等于`，值 `v1`

| 请求 Query | 是否命中 | 说明 |
|------------|----------|------|
| `?version=v2` | ✅ 命中 | v2 ≠ v1 |
| `?version=v1` | ❌ 不命中 | v1 = v1，不满足「不等于」 |
| `?version=v3` | ✅ 命中 | v3 ≠ v1 |
| （无 version） | ❌ 不命中 | 字段不存在，不满足 |

**示例 3：包含（contains）**

Stub 配置：Body 匹配 → 路径 `user.name`，算子 `包含`，值 `张`

请求 Body：
```json
{ "user": { "name": "张三" } }
```
→ ✅ 命中（`张三` 包含 `张`）

请求 Body：
```json
{ "user": { "name": "李四" } }
```
→ ❌ 不命中（`李四` 不包含 `张`）

**示例 4：不包含（notContains）**

Stub 配置：Body 匹配 → 路径 `user.name`，算子 `不包含`，值 `测试`

请求 Body：
```json
{ "user": { "name": "张三" } }
```
→ ✅ 命中（`张三` 不包含 `测试`）

请求 Body：
```json
{ "user": { "name": "测试用户" } }
```
→ ❌ 不命中（`测试用户` 包含 `测试`）

**示例 5：正则（matches）**

Stub 配置：Header 条件 → 名 `X-Uid`，算子 `正则`，值 `^u-\d+$`

| 请求 Header | 是否命中 | 说明 |
|-------------|----------|------|
| `X-Uid: u-123` | ✅ 命中 | 匹配 `^u-\d+$` |
| `X-Uid: u-abc` | ❌ 不命中 | `\d+` 不匹配字母 |
| `X-Uid: x-u-123` | ❌ 不命中 | `^u` 要求以 u 开头 |

**示例 6：存在（exists）**

Stub 配置：Body 匹配 → 路径 `user.address.city`，算子 `存在`（值输入框隐藏）

请求 Body：
```json
{ "user": { "address": { "city": "武汉" } } }
```
→ ✅ 命中（`user.address.city` 存在）

请求 Body：
```json
{ "user": { "name": "张三" } }
```
→ ❌ 不命中（`user.address.city` 路径不存在）

**示例 7：不存在（absent）**

Stub 配置：Header 条件 → 名 `X-Auth`，算子 `不存在`（值输入框隐藏）

| 请求 Header | 是否命中 | 说明 |
|-------------|----------|------|
| （无 X-Auth） | ✅ 命中 | 字段不存在，满足条件 |
| `X-Auth: token123` | ❌ 不命中 | 字段存在，不满足「不存在」 |

> 典型用途：某个 Stub 专门处理「缺少认证头」的请求。

**示例 8：多条件组合（AND）**

Stub 配置：
- Header 条件 → 名 `X-Tag`，算子 `等于`，值 `vip`
- Query 条件 → 名 `version`，算子 `等于`，值 `v2`

| 请求 | 是否命中 | 说明 |
|------|----------|------|
| `X-Tag: vip` + `?version=v2` | ✅ 命中 | 两个条件都满足 |
| `X-Tag: vip` + `?version=v1` | ❌ 不命中 | version 不满足 |
| `X-Tag: free` + `?version=v2` | ❌ 不命中 | X-Tag 不满足 |
| （无 X-Tag）+ `?version=v2` | ❌ 不命中 | X-Tag 不满足 |

## 6. 响应头（response-headers）

Stub 的响应头由两部分合并：

1. 项目级 `global_headers`（当前版本需调管理 API 设置；工作台 UI 入口在规划中）
2. Stub 自己的 `响应头` 表格

**Stub 优先级更高**，同名 header 会覆盖项目级。

### 6.1 Content-Type 自动派发

如果响应头里**没有显式**写 Content-Type，会按响应模板的格式标签自动填：

| 格式 | Content-Type |
|------|--------------|
| JSON | `application/json` |
| XML  | `application/xml` |
| HTML | `text/html` |
| Text | `text/plain` |

---

## 7. 模板语法（template-syntax）

响应体是"模板"，有两种模式：

- **JSON 模式**（Content-Type 是 `application/json`）：整段 body 必须是合法 JSON；字符串里能用 `${...}`，对象层支持 `$if / $repeat / $set / $switch / $raw` 等指令。
- **文本模式**（其它 Content-Type）：只支持 `${...}` 字符串插值。

### 7.1 表达式 `${...}`（expressions）

**输入**：
```json
{
  "user_id": "${request.headers['X-User-Id']}",
  "amount":  "${random_int(1, 100)}",
  "at":      "${now_iso()}"
}
```

**输出**（示例）：
```json
{ "user_id": "u-123", "amount": 42, "at": "2026-06-23T10:00:00Z" }
```

支持：变量取值、算术、比较、字符串拼接、内置函数调用（第 8 章）。

### 7.2 请求上下文（request-context）

模板里能直接访问请求的全部信息：

| 表达式 | 说明 |
|---|---|
| `request.method` | 请求方法（GET / POST / …） |
| `request.path` | 命中的路径（不含 `/mock/{项目码}` 前缀） |
| `request.headers['X-Xxx']` | 请求头；key 大小写不敏感 |
| `request.query.foo` | 查询参数 `?foo=1` 里的 `foo` |
| `request.body` | 请求体**原始字符串** |
| `request.json` | 请求体解析成的 JSON 对象；解析失败为 `null` |
| `request.body_json` | `request.json` 的别名（二者等价） |
| `request.form.foo` | 表单字段（`application/x-www-form-urlencoded`） |
| `path_params.id` | 路径参数（接口 path 为 `/orders/{id}` 时） |
| `client_ip` | 调用方 IP |

**在响应里引用请求体字段**（业务逻辑最常用）：

请求 `POST /orders`，body：

```json
{"user": {"id": "u-1", "vip": true}, "amount": 99}
```

模板：

```json
{
  "echo_id": "${request.json.user.id}",
  "echo_vip": "${request.json.user.vip}",
  "amount":  "${request.json['amount']}",
  "body_len": "${len(request.body)}"
}
```

**输出**：

```json
{"echo_id": "u-1", "echo_vip": true, "amount": 99, "body_len": 43}
```

要点：

- 点号写法 `${request.json.user.id}` 与下标写法 `${request.json['user']['id']}` 等价；key 含特殊字符（如 `-`、空格）时必须用下标
- `request.json` 解析失败时为 `null`，访问其子字段得到的也是 `null`（不报错）
- **字段缺失容错**：`${default(request.json.num, 3)}` 在 num 缺失时返回 3
  （default 对"对象存在但字段缺失"同样生效）
- 字符串里**只有单个** `${...}` 时保留原始类型（如布尔/数字）；混合拼接时一律转字符串

### 7.3 局部变量 `$set`（set-vars）

**写法**：

```json
{
  "$set": {"n": "${random_int(1, 5)}"},
  "count": "${n}",
  "list": ["${repeat(n)}", {"index": "${index}"}]
}
```

**解释**：`$set` 必须是对象的**第一个 key**，值为 `{变量名: 表达式}` 映射；后续模板里直接用 `${n}` 引用。

**输出示例**（假设 `random_int` 返回 3）：

```json
{"count": 3, "list": [{"index": 0}, {"index": 1}, {"index": 2}]}
```

### 7.4 `$if` / `$then` / `$else`（if-then-else）

**写法**（注意：`$if` 的值是**表达式本身**，不要再包 `${...}`）：

```json
{
  "$if": "request.headers['X-Vip'] == 'true'",
  "$then": {"tier": "vip", "discount": 0.2},
  "$else": {"tier": "normal", "discount": 0}
}
```

**输入请求**（带 `X-Vip: true` header）→ **输出**：

```json
{"tier": "vip", "discount": 0.2}
```

**输入请求**（不带或 `X-Vip: false`）→ **输出**：

```json
{"tier": "normal", "discount": 0}
```

**要点**：

- `$if` 里写 `${request.headers['X-Vip'] == 'true'}` 是**错误写法**，会报"表达式语法错误"——`${}` 只用在"值"的位置
- 条件为假且没有 `$else` 时，整个对象被移除（不出现在输出里）

### 7.5 `$repeat`（repeat）

`$repeat` 只能出现在**数组的首元素**，格式：`["${repeat(次数或数组)}", 模板元素, ...]`。

**固定次数**：

```json
{"items": ["${repeat(3)}", {"id": "${index}"}]}
```

**输出**：

```json
{"items":[{"id":0},{"id":1},{"id":2}]}
```

**表达式次数**：

```json
{"items": ["${repeat(random_int(1, 3))}", {"id": "${index}"}]}
```

**遍历数组**（`as` 给元素起变量名）——请求 body 为 `{"skus": [{"name": "A"}, {"name": "B"}]}`：

```json
{"items": ["${repeat(request.json.skus, as='s')}", {"name": "${s.name}", "seq": "${index1}"}]}
```

**输出**：

```json
{"items":[{"name":"A","seq":1},{"name":"B","seq":2}]}
```

**循环内可用变量**：`index`（从 0 开始）、`index1`（从 1 开始）、`total`、`first`（是否第一个）、`last`（是否最后一个）。

**数字字符串**：`repeat("5")` 与 `repeat(5)` 等价（请求体数字常以字符串传输，自动转换）。

**上限**：单次 `$repeat` 展开不超过 10000 个元素，超出报 `repeat_limit_exceeded`。

**注意**：`{"$repeat": 3, "template": {...}}` 这种**对象写法是错误的**（校验器报 `repeat_misplaced`）——repeat 永远写在数组首元素，后面跟一个或多个模板元素（多元素会依次展开）。

### 7.6 `$switch`（switch）

`$switch` 的值必须是**数组**；每个分支是 `{"$if": 条件, "$then": 结果}`，最后可加一个 `{"$else": 结果}` 兜底。从上到下取第一个命中的分支。

**写法**：

```json
{
  "$switch": [
    {"$if": "request.query.plan == 'free'", "$then": {"limit": 10}},
    {"$if": "request.query.plan == 'pro'",  "$then": {"limit": 100}},
    {"$if": "request.query.plan == 'vip'",  "$then": {"limit": 1000}},
    {"$else": {"limit": 0}}
  ]
}
```

**输入 `?plan=pro`** → **输出**：

```json
{"limit": 100}
```

**输入不传 plan 或 `?plan=enterprise`** → 走 `$else`：**输出**：

```json
{"limit": 0}
```

**要点**：

- `$if` 里直接写表达式**内容**（不包 `${...}`），与 7.4 相同
- `$then` 可以是任意 JSON 节点（对象 / 数组 / 字符串 / 数字都行）
- 所有分支都不命中且**没有** `$else` 时，`$switch` 所在的对象整体被移除
- `{"$switch": "xxx", "$cases": {...}}` 这种**对象写法是错误的**（校验器报 `switch_must_be_list`）

### 7.7 `$raw`（raw）

当模板值本身是形如 `${xxx}` 的字面量而不想被解析时用：

**写法**：
```json
{"desc": {"$raw": "使用 ${var} 表示占位符"}}
```

**输出**：
```json
{"desc": "使用 ${var} 表示占位符"}
```

（如果没有 `$raw`，`${var}` 会被当成表达式去求值，可能报错。）

### 7.8 转义（escape）

- 单个 `$`（后面不是 `{`）**不需要转义**，原样输出。
- 想输出字面量 `${`（不让它被当成表达式），写 `$${`。

**写法**：
```json
{"tag": "$${var}", "price": "$100"}
```

**输出**：
```json
{"tag": "${var}", "price": "$100"}
```


---

### 7.9 变量与数据银行（data-bank）

「更多 → 数据银行」是平台的**变量与操作管理中心**（类似 Postman 变量管理器，
但能执行数据库查询和接口请求）。四个 Tab：

**变量（${vars.project.*}）**

- 项目级手动变量：变量名 + 值，模板里 `${vars.project.变量名}` 直接引用
- 例：变量 `env_name = staging`，模板 `{"env": "${vars.project.env_name}"}`
  → 响应 `{"env": "staging"}`
- 换环境只改变量值，不用改每个模板

**数据源**

- 登记数据库连接（当前支持 MySQL；密码加密存储、永不回显）
- 「测试连接」按钮验证连通性
- 只被**数据库查询操作**引用，是查询的地基
- 删除数据源**不会**删除引用它的操作（操作保留并标记缺少数据源，可重新绑定）

**操作（数据库查询 / 接口请求）**

- **数据库查询**：选数据源 + 写 SQL（**仅允许 SELECT**，禁多语句；有超时和行数上限）
- **接口请求**：发一个 HTTP 请求（GET/POST/…），复用 Mock 引擎的 SSRF 私网防护
- **捕获规则**：把结果 JSON 用 JSONPath 提取成变量，如
  `{"var": "token", "path": "$.data.token"}`；命中多个值时变量是数组
- 「试运行」：立即真实执行一次，直接看到结果 JSON 和捕获出的变量值

**前置步骤（在 Stub 编辑器的「前置步骤（数据银行）」卡片配置）**

- 给响应模板挂 1..N 个数据银行操作，命中 Stub 后**按顺序执行**
- 操作捕获出的变量进入 `${vars.bank.变量名}`
- 典型场景：请求到达时先查库取最新配置/字典值，再把它渲染进响应：

```json
{
  "user_id": "${vars.bank.ok}",
  "greeting": "${vars.bank.greeting}"
}
```

- 前置步骤失败时该请求返回 500 `pre_steps_failed`，原因写进调用日志

### 7.10 AI 模板助手（ai-assist）

模板工具条上的「AI 助手」按钮：用自然语言描述你想要的响应，AI 生成模板。

- **本地试运行校验**：AI 生成的每个模板都会在平台内真实渲染一遍
  （用你填的示例请求体/Query），只有渲染通过的模板才标记「已本地试运行通过」
- **会话式**：每次生成自动落历史会话（AI 配置在数据银行里按项目隔离）；
  从会话下拉可回看历史，输入框变为「继续对话」——发现语法不对，直接用
  自然语言告诉 AI 修复（会带全部上下文）；每条回复附「为什么这么写」的
  语法解释（syntax_notes），逐条说明用到的关键写法
- **折叠式会话流**：历史回复默认折叠成一行摘要卡（第 N 轮 + 试运行状态 +
  一句话解释），**仅最新一条回复默认展开**——打开会话直接看到最新交付物；
  点摘要行展开/收起（可同时展开多轮对比），模板全文 / 语法解释 /
  试运行输出 / 应用按钮只在展开时显示，应用按钮不会在收起的旧轮次里误触
- **失败自动修复**：渲染报错会把错误信息回喂给 AI 修正，最多尝试 3 轮
- **知识检索提效**：AI 不再每次背负全量手册——系统按需求关键词从
  平台手册 §7 检索相关语法细则（最多 2 条）注入，命中函数给用法详情；
  简单需求 prompt 减小约 40%，注意力更集中，首轮通过率更高
- **速度建议**：生成耗时的最大因素是所选模型——思考类模型（如
  doubao-seed/ark-code-latest）单轮输出慢；追求速度请选非思考模型
- **生成任务与通知**：生成中显示动画占位卡，可点「停止生成」（停止等待后
  结果仍可能落库并提醒）；生成中可关闭抽屉、可切换浏览其它会话；
  多个会话并行生成互不影响
- **会话历史**（时钟图标按钮）：**每次发送一条记录**（跨会话，按时间
  倒序），每条显示会话号 / 发送内容 / 状态（试运行通过 · 未通过 · 生成中）/
  发送时间；会话有未读新结果时红色「#N 未读」标签；历史图标带数字角标
  （追踪中任务 + 未读），有未读时图标呼吸提醒；点「打开」跳到对应会话
  （同时清除该会话未读）
- **三种应用方式**（生成结果通过本地试运行后可选，按常用程度从左到右排列）：
  - 「保存并试一试」（主按钮）：**自动保存到数据库后**再打开试一试——因为
    「测试发送」真打 Mock 端点、读的是已保存的模板，不保存命中的
    仍是旧模板；保存失败（如表单校验不过）不会打开试一试
  - 「填入并保存」：填入编辑器并立即保存，不打开抽屉
  - 「仅填入」：只填进编辑器（不保存），可继续编辑后再手动保存
  - 打开试一试时会智能预填匹配条件与模板所需参数（见 9.1 节）
- **配置在「更多 → 数据银行 → AI 配置」里管理**（CC-switch 式多配置 + 激活切换）：
  可建多个供应商（名称 / API 地址 / Key / 模型 / 超时），点「激活」即切换；
  支持公共配置（所有人可用、管理员可改）与项目配置（项目成员可管），
  生效优先级：**项目激活 > 公共激活 > 环境变量**（`MOCKAPI_AI_*` 为兜底）；
  Key 加密存储、永不回显；无任何配置时该按钮显示「未启用」提示
- 写法不确定时（`$switch`、`$repeat` 怎么写）也可以让 AI 生成参考，
  但**生成结果必须通过本地试运行**才建议采用
- **AI 出站地址默认禁止私网/环回**（SSRF 防护）：自托管 LLM（Ollama/vLLM 等
  `127.0.0.1` / 内网地址）需管理员配置环境变量 `MOCKAPI_AI_ALLOW_PRIVATE_URLS=1`
  放开（仅管理员可配，注明 SSRF 风险）；DNS 无法解析与私网拦截的报错文案
  是区分开的，便于排查拼写错误
- **AI 生成 SQL**（数据银行 → 操作 → 数据库查询）：描述想查的数据，
  AI 自动读取所选数据源的表结构生成只读 SELECT，并**在该数据源上真实
  试运行校验**（失败自动回喂修复）；通过后一键应用到操作，捕获建议
  （从结果列提取银行变量）可逐条应用

### 7.11 延迟模拟（delay）

每个 Stub 可配置延迟策略（编辑器「延迟策略」下拉），用于模拟慢接口 / 弱网：

| 策略 | 行为 |
|------|------|
| 不延迟 | 立即返回 |
| 固定延迟 | 等待固定毫秒数 |
| 随机范围 | min~max 毫秒间均匀随机 |
| 弱网模拟 | 800~3000ms 随机（编辑器里有预设按钮） |

注意：人工延迟**不计入**调用日志的 `latency_ms` 耗时字段（耗时只统计渲染）。

## 8. 内置函数库（functions）

所有函数都可以在「函数库」抽屉里直接试运行。下面按分类列出，每条都给出 signature、说明和示例调用。

### 8.1 随机（random）

| 函数 | 说明 | 示例调用 | 输出示例 |
|------|------|---------|---------|
| `random_int(min, max)` | 返回 [min, max] 闭区间的随机整数 | `${random_int(1, 100)}` | `42` |
| `random_float(min, max, precision=2)` | [min, max] 区间随机浮点，保留 precision 位小数 | `${random_float(0, 1, 4)}` | `0.4823` |
| `random_str(length, charset='A-Za-z0-9')` | 随机字符串，可自定义字符集 | `${random_str(8)}` | `Kd8fJ2xQ` |
| `random_choice(items)` | 从列表中随机取一个 | `${random_choice(['A','B','C'])}` | `"B"` |
| `random_sample(items, n)` | 无重复随机抽取 n 个 | `${random_sample([1,2,3,4,5], 3)}` | `[2, 5, 1]` |
| `random_bool(true_prob=0.5)` | 按概率返回 true/false | `${random_bool(0.8)}` | `true` |
| `random_weighted(items, weights)` | 按权重抽取一个 | `${random_weighted(['vip','free'], [1, 9])}` | `"free"` |

### 8.2 标识（id）

| 函数 | 说明 | 示例调用 | 输出示例 |
|------|------|---------|---------|
| `uuid_v4()` | 生成 UUID v4 | `${uuid_v4()}` | `"550e8400-e29b-41d4-a716-446655440000"` |
| `uuid_short()` | UUID v4 去横线，32 位 | `${uuid_short()}` | `"550e8400e29b41d4a716446655440000"` |
| `snowflake()` | 64 位雪花 ID | `${snowflake()}` | `1523456789012345678` |
| `incr(key='default')` | 进程内自增计数器 | `${incr('order')}` | `1`（下一次 `2`） |

### 8.3 时间（time）

| 函数 | 说明 | 示例调用 | 输出示例 |
|------|------|---------|---------|
| `now()` | 当前 UTC datetime | `${now()}` | `2026-06-23T10:00:00Z` |
| `now_ms()` | Unix 毫秒时间戳 | `${now_ms()}` | `1750670400123` |
| `now_iso()` | ISO-8601 字符串 | `${now_iso()}` | `"2026-06-23T10:00:00Z"` |
| `date_format(value, fmt)` | 时间格式化 | `${date_format(now(), '%Y/%m/%d')}` | `"2026/06/23"` |
| `date_parse(text, fmt)` | 字符串→datetime | `${date_parse('2026-01-01', '%Y-%m-%d')}` | datetime 对象 |
| `date_add(value, days=0, hours=0, minutes=0, seconds=0)` | 时间加减 | `${date_add(now(), days=7)}` | 7 天后的 datetime |

### 8.4 编解码（encode）

| 函数 | 说明 | 示例调用 | 输出示例 |
|------|------|---------|---------|
| `md5(value)` | MD5 摘要 hex | `${md5('hello')}` | `"5d41402abc4b2a76b9719d911017c592"` |
| `sha1(value)` | SHA1 摘要 hex | `${sha1('hello')}` | `"aaf4c61d..."` |
| `sha256(value)` | SHA256 摘要 hex | `${sha256('hello')}` | `"2cf24dba..."` |
| `base64_encode(value)` | Base64 编码 | `${base64_encode('hello')}` | `"aGVsbG8="` |
| `base64_decode(text)` | Base64 解码 | `${base64_decode('aGVsbG8=')}` | `"hello"` |
| `url_encode(value)` | URL 编码 | `${url_encode('a b')}` | `"a%20b"` |
| `url_decode(text)` | URL 解码 | `${url_decode('a%20b')}` | `"a b"` |
| `hex_encode(value)` | 十六进制编码 | `${hex_encode('hello')}` | `"68656c6c6f"` |
| `hex_decode(text)` | 十六进制解码 | `${hex_decode('68656c6c6f')}` | `"hello"` |
| `jwt_encode(payload, secret, algorithm='HS256')` | 生成 JWT | `${jwt_encode({'sub':1}, 'k')}` | `"eyJhbGciOi..."` |
| `jwt_decode(token, secret, algorithm='HS256')` | 解析 JWT | `${jwt_decode(token, 'k')}` | dict |

### 8.5 Faker 假数据（faker）

| 函数 | 说明 | 示例调用 | 输出示例 |
|------|------|---------|---------|
| `faker.name()` | 随机中文姓名 | `${faker.name()}` | `"张伟"` |
| `faker.phone_number()` | 随机手机号 | `${faker.phone_number()}` | `"13812345678"` |
| `faker.email()` | 随机邮箱 | `${faker.email()}` | `"zhang.wei@example.com"` |
| `faker.address()` | 随机中文地址 | `${faker.address()}` | `"北京市海淀区..."` |
| `faker.id_card()` | 随机身份证号 | `${faker.id_card()}` | `"110101199003078888"` |
| `faker.company()` | 随机公司名 | `${faker.company()}` | `"某某科技有限公司"` |
| `faker.text(max_nb_chars=200)` | 随机文本 | `${faker.text(50)}` | 一段假文本 |

### 8.6 HTTP 回调（http）

| 函数 | 说明 | 示例调用 | 输出示例 |
|------|------|---------|---------|
| `http_get(url, headers=None, params=None, timeout=3)` | GET 请求，返回 `{status, headers, body, json}`；SSRF 黑名单已生效 | `${http_get('https://example.com')}` | `{"status": 200, "body": "...", ...}` |
| `http_post(url, headers=None, json=None, data=None, timeout=3)` | POST 请求 | `${http_post('https://example.com', json={'a':1})}` | 同上 |
| `http_request(method, url, ...)` | 通用 HTTP 请求 | `${http_request('PUT', 'https://example.com')}` | 同上 |

### 8.7 工具（utils）

| 函数 | 说明 | 示例调用 | 输出示例 |
|------|------|---------|---------|
| `json_dumps(obj, ensure_ascii=False)` | 对象→JSON 字符串 | `${json_dumps({'a':1})}` | `'{"a":1}'` |
| `json_parse(text)` | JSON 字符串→对象 | `${json_parse(request.body).x}` | 从 body 取字段 |
| `default(value, fallback)` | 空值兜底 | `${default(request.query.x, 'N/A')}` | `"N/A"` |
| `len(x)` | 长度 | `${len([1,2,3])}` | `3` |
| `range(start, stop, step=1)` | 整数序列 | `${range(1, 5)}` | `[1,2,3,4]` |
| `sum(iterable)` | 求和 | `${sum([1,2,3])}` | `6` |
| `max(iterable)` | 最大值 | `${max([3,1,2])}` | `3` |
| `min(iterable)` | 最小值 | `${min([3,1,2])}` | `1` |

> 想在这个函数上直接看输出效果？打开工作台右侧的「函数库」抽屉，点函数卡片右上的「试运行」按钮。


---

## 9. 试一试抽屉（try-runner）

接口详情右侧的「试一试」抽屉有**两条验证路径**，务必分清：

- **实时预览（不发真实 HTTP）**：编辑器下方的「实时预览」走模板预览接口，
  只做渲染、不产生调用日志、也不会触发 `http_get` 等外部回调。
- **「测试发送」（真实调用）**：抽屉内点「测试发送」会**真实打一次 Mock 端点**，
  走完整匹配+渲染链路，会产生调用日志，模板里的外部 HTTP 回调也会真实发出。

两条路径都会展示 status / headers / body；调多 Stub 路由时，
以「测试发送」的结论为准（它等价于真实调用）。

### 9.1 智能预填（打开即带好请求参数）

点「试一试」打开抽屉时，平台会**自动预填**命中当前模板所必需的请求信息，
减少手填：

- **请求方式 / 请求地址**：自动对齐所属接口的 method 与 path
  （路径参数如 `/orders/{id}` 会自动填占位值）
- **headers / query**：从该模板配置的匹配条件回填——如匹配条件是
  「header `num` 等于 `1`」，模拟请求会自动带上 `num: 1`
- **body**：两层合成——
  1. **匹配条件回填**：`match_body` 条件按嵌套路径生成，值做类型还原
     （条件值 `"true"` 回填为布尔 `true`、`"5"` 回填为数字 `5`，
     命中判断按字符串化比较，两种写法都能命中，原生类型更符合直觉）
  2. **模板引用生成**：扫描模板里的 `request.json.*` 引用，自动生成建议值：
     - `default(request.json.num, 3)` → 直接用默认值 `3`（最准）
     - `${repeat(request.json.num)}` → 生成数字 `3`（重复次数语义）
     - `${repeat(request.json.items, as='it')}` → 生成数组 `[1, 2, 3]`
     - 其余按字段名猜测：`page`→`1`、`num/count/total`→`3`、
       `size/limit`→`10`、`*id`→`"1"`、`name/user`→`"demo"`

例如模板是 `["${repeat(request.json.num)}", {"i": "${index}"}]`，
匹配条件带「header `num` = 1」，打开试一试即预填：
method/path 就绪、header `num=1`、body `{"num": 3}`——直接点「测试发送」就能验证。

> **只补缺不覆盖**：你自己填过的 header/query/body 键不会被预填覆盖；
> body 已是合法 JSON 时按深度合并补新键。改完模板想重新按新条件预填，
> 关闭抽屉再点一次「试一试」即可（已填的键仍会保留）。

---

## 10. 调用日志（log-rules）

「更多 → 日志」进入项目调用日志列表。

筛选条件分两行：

- **第一行**：方法 / 状态码 / 路径包含 / 接口名称
- **第二行**（点「展开」后显示）：接口 ID / 模板 ID / 命中状态（下拉选择：全部 / 命中 / 未命中）

列表字段：
- **方法 / 路径 / 接口名称 / 状态码 / 耗时**
- **是否命中**：有接口 ID 时显示「命中」（绿色），无接口 ID 时显示「未命中」（橙色）
- **命中响应模板**：命中的模板 ID + 名称（未命中时为空）
- **接口 ID**：命中的接口 ID（未命中时为空）
- **模板 ID**：命中的响应模板 ID（未命中时为空）
- **client_ip**：请求来源 IP（受 `X-Forwarded-For` 影响）

> 在接口详情页，接口 ID 显示在方法选择器左侧（蓝色标签），模板 ID 显示在每个响应模板卡片标题旁（橙色标签）。可在日志列表中按接口 ID 或模板 ID 筛选，快速定位某接口或某响应的调用记录。

> 未命中的请求（404）同样会记录响应头与响应体，可在详情抽屉中查看。

> 在「命中状态」下拉框中选择「未命中」可快速筛选出所有未命中任何接口的日志。

### 10.1 清理

点顶部「清理」按钮 → 二次确认。**只清理当前筛选条件命中**的日志，不会清库。

---

## 11. 常见错误（troubleshooting）

| 症状 | 原因 | 处理 |
|------|------|------|
| 返回 404 `not_found_api` | project_code 错、URL 少了 `/mock/` 前缀、method 不匹配、path 未命中任何接口 | 到「日志」看「未命中」记录，确认 method/path |
| 返回 406 `not_matched` | **命中了接口**，但该接口下没有可用响应模板（条件 Stub 全不满足且无 default） | 给接口补一个 default 模板，或放宽条件 |
| 返回 500 `template_render_failed` | 模板表达式抛错（变量未定义、函数参数错、JSON 语法错等） | 详情抽屉看 error/path 字段；「函数库」验证表达式 |
| 返回 500 `pre_steps_failed` | 数据银行前置步骤失败（引用的操作不存在、数据源连不上、SQL 被只读闸门拒绝） | 详情抽屉看 message；到「数据银行」试运行对应操作 |
| Content-Type 是 `application/json` 但 body 报错 | 模板 body 不是合法 JSON | 用编辑器上方的「校验」按钮跑一次 |
| 试一试模拟命中 A，实际请求命中 B | 请求的 headers 大小写、Query 编码差异 | 试一试和真实请求要严格一致 |

---

## 12. 排序优先级（priority）

**Stub（响应模板）选择**——同一接口多个 Stub 的选举规则：

1. 候选资格：只有**显式声明了至少一个匹配条件**（Header/Query/Body）且全部命中的
   非 default Stub 才参与选举；**没有声明任何条件、又不是 default 的 Stub 永不命中**
   （克隆出来的副本要特别注意——改完条件才生效）
2. 命中的候选按**条件精确度**取最优：条件总数 → 强约束数（equalTo/matches）→
   值总长度（值越长越专一，contains "ZX" 优于 contains "X"）
3. 精确度并列时按**拖拽排序**（sort_order）取靠前者
4. 全部未命中 → 回退到 default 兜底；连 default 都没有 → 406 `not_matched`

**接口（API）选择**——match_type 有内置权重：

- `exact` > `template` > `contains` > `regex`（同权重时参数多/表达式长的更优先）

---

## 13. SSRF 与安全（safety）

`http_get` / `http_post` 会走 SSRF 黑名单（内网 IP、127.0.0.1、link-local、docker 元数据地址），
**当前版本暂不支持白名单放行**——如需真实回调内网服务，请评估部署网络策略后另行处理
（历史上本文提到的 `MOCKAPI_HTTP_ALLOWLIST` 尚未实现，特此更正）。

---

## 14. 完整示例（full-example）

一个综合示例：按 VIP 分流 + 随机订单列表 + 追踪 header。

```json
{
  "$set": {
    "vip": "${request.headers['X-Vip'] == 'true'}",
    "n":   "${random_int(2, 4)}"
  },
  "trace_id": "${request.headers['X-Trace-Id']}",
  "tier":     "${'vip' if vip else 'normal'}",
  "orders": [
    "${repeat(n)}",
    {
      "id":     "${uuid_short()}",
      "amount": "${random_float(10, 999, 2)}",
      "who":    "${faker.name()}",
      "at":     "${now_iso()}"
    }
  ]
}
```

配合响应头 `X-Handled-By: MockAPI`；打开「试一试」抽屉，把 `X-Vip: true` 加进去，观察 `tier` 由 `normal` 变 `vip`。
