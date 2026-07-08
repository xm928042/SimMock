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
| Stub / 响应示例 | 同一接口下的多个响应样本；用「匹配条件」路由，或作为 default 兜底 |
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
   curl 'http://localhost:5173/mock/demo/hello?who=alice'
   ```
   返回 `{"hello":"alice"}`。

## 3. 工作台（workbench）

工作台上下分区：

- **顶栏**：项目名 + 新建目录 / 新建接口 / 更多下拉
- **左侧**：目录树 + 接口列表，支持右键新建/重命名/移动
- **右侧**：接口详情，包含 header 信息、Stub 列表、Stub 编辑器
- **「更多」下拉**：日志 / 设置 / 导出 / 导入 / 手册

## 4. 接口与 Stub（api-and-stubs）

一个接口下可以挂多个 Stub。规则：

- 每个 Stub 有可选的「匹配条件」，全部满足才算命中
- **未填任何匹配条件** 的 Stub 是 default 兜底，任意请求都能命中
- 有多个 Stub 命中时按「条件数量 > 优先级 > 更新时间」排序取第一条

### 4.1 保存与切换（stub-save）

编辑 Stub 后**必须点保存**才落库。切换到别的 Stub / 别的接口时，如果当前 Stub 有未保存改动，会弹确认框。

### 4.2 复制 curl（copy-curl）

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

1. 项目级 `global_headers`（项目设置里配置）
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

模板里能直接访问：

- `request.method` / `request.path`
- `request.headers['X-Xxx']`、`request.query.foo`、`request.body`（原始字符串）
- `path_params.id`（当接口 path 为 `/orders/{id}` 时）
- `client_ip`

### 7.3 局部变量 `$set`（set-vars）

**写法**：
```json
{
  "$set": {"n": "${random_int(1, 5)}"},
  "count": "${n}",
  "list":  {"$repeat": "${n}", "template": "${index}"}
}
```

**解释**：先定义局部变量 `n`（取 1~5 随机值），后续模板中直接用 `${n}` 引用；`$repeat` 也支持取变量值。

**输出示例**（假设 `random_int` 返回 3）：
```json
{"count": 3, "list": [{"index": 0}, {"index": 1}, {"index": 2}]}
```

### 7.4 `$if` / `$then` / `$else`（if-then-else）

**写法**：
```json
{
  "$if": "${request.headers['X-Vip'] == 'true'}",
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

### 7.5 `$repeat`（repeat）

**写法**：
```json
{"items": {"$repeat": 3, "template": {"id": "${index}"}}}
```

**输出**：
```json
{"items":[{"id":0},{"id":1},{"id":2}]}
```

`index` 是当前循环序号（从 0 开始）。也支持用表达式动态控制次数：
```json
{"items": {"$repeat": "${random_int(1, 3)}", "template": {"id": "${index}"}}}
```

### 7.6 `$switch`（switch）

**写法**：
```json
{
  "$switch": "${request.query.plan}",
  "$cases": {
    "free":  {"limit": 10},
    "pro":   {"limit": 100},
    "vip":   {"limit": 1000}
  },
  "$default": {"limit": 0}
}
```

**输入 `?plan=pro`** → **输出**：
```json
{"limit": 100}
```

**输入 `?plan=vip`** → **输出**：
```json
{"limit": 1000}
```

**输入不传 plan 或 `?plan=enterprise`（未命中任何 case）** → 走 `$default`：**输出**：
```json
{"limit": 0}
```

**简化写法**（$switch 直接比较一个值，不需要表达式时）：
```json
{
  "$switch": "pro",
  "$cases": {"free": "免费版", "pro": "专业版"},
  "$default": "未知"
}
```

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

想在字符串里写字面 `$` 而不触发表达式，用双 `$$`。

**写法**：
```json
{"tag": "price: $$100"}
```

**输出**：
```json
{"tag": "price: $100"}
```


---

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

接口详情右侧的「试一试」抽屉可以在**不发真实 HTTP**的情况下预览命中效果：

- 填模拟请求（method / path / headers / query / body）
- 点「测试发送」→ 看到实际返回的 status / headers / body

用途：路由匹配调完后一次性验证「哪个 Stub 命中」+「模板渲染成什么」。

---

## 10. 调用日志（log-rules）

「更多 → 日志」进入项目调用日志列表。

字段：
- **方法 / 路径 / 状态码 / 耗时**
- **API ID**：命中的接口 ID（未命中时为空）
- **Stub ID**：命中的响应示例 ID（未命中时为空）
- **matched_rule**：本次请求走的匹配规则
- **client_ip**：请求来源 IP（受 `X-Forwarded-For` 影响）

> 在接口详情页，API ID 显示在方法选择器左侧（蓝色标签），Stub ID 显示在每个 Stub 卡片标题旁（橙色标签）。可在日志列表中按 API ID 或 Stub ID 筛选，快速定位某接口或某响应的调用记录。

### 10.1 matched_rule 取值

| 取值 | 含义 |
|------|------|
| `exact` | method + 完整 path 精确命中 |
| `template` | 含路径参数（如 `/orders/{id}`）的接口被命中 |
| `regex` | path 使用正则匹配规则命中 |
| `contains` | path 使用包含匹配 |
| `not_matched` | 未匹配到任何接口，走兜底 404 |
| `render_failed` | 命中接口但模板渲染失败 |

### 10.2 清理

点顶部「清理」按钮 → 二次确认。**只清理当前筛选条件命中**的日志，不会清库。

---

## 11. 常见错误（troubleshooting）

| 症状 | 原因 | 处理 |
|------|------|------|
| 请求返回 `not_matched` | project_code 错、URL 少了 `/mock/` 前缀、method 不匹配、path 匹配算子不对 | 到「日志」查看 `matched_rule=not_matched` 的记录，确认请求 method/path |
| 请求返回 `template_render_failed` | 模板里表达式抛错（变量为 null、函数参数错等） | 详情抽屉里看 error 字段；到「函数库」验证表达式 |
| Content-Type 是 `application/json` 但 body 报错 | 模板 body 不是合法 JSON | 用编辑器上方的「校验」按钮跑一次 |
| 试一试模拟命中 A，实际请求命中 B | 请求的 headers 大小写、Query 编码差异 | 试一试和真实请求要严格一致 |

---

## 12. 排序优先级（priority）

多个 Stub 命中时按下面顺序取第一条：

1. **条件数量降序**：条件更多的 Stub 更"具体"
2. **优先级降序**：数值越大越靠前
3. **更新时间降序**：新改的排前面

同时接口自身的 `match_type` 也影响：
- 若同项目下有 `exact` 与 `template` 都命中同一路径，`exact` 优先
- `regex` / `contains` 优先级最低

---

## 13. SSRF 与安全（safety）

`http_get` / `http_post` 会走 SSRF 黑名单（内网 IP、127.0.0.1、link-local、docker 元数据地址）。

如果 mock 里需要真实回调内网服务，联系管理员在部署时调 `MOCKAPI_HTTP_ALLOWLIST`。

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
  "orders": {
    "$repeat": "${n}",
    "template": {
      "id":     "${uuid_short()}",
      "amount": "${random_float(10, 999, 2)}",
      "who":    "${faker.name()}",
      "at":     "${now_iso()}"
    }
  }
}
```

配合响应头 `X-Handled-By: MockAPI`；打开「试一试」抽屉，把 `X-Vip: true` 加进去，观察 `tier` 由 `normal` 变 `vip`。
