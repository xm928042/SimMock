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

| 匹配方式 | 说明 | 示例 |
|----------|------|------|
| 精确匹配（exact） | URL 路径必须完全相等 | path `/orders/123` 仅命中 `/orders/123` |
| 路径参数（template） | 用 `{param}` 占位，参数注入 `path_params` | path `/orders/{id}` 命中 `/orders/123`，模板用 `${"$"}{path_params.id}` 取值 |
| 包含匹配（contains） | 请求路径包含接口 path 子串即命中 | path `/orders` 命中 `/api/orders`、`/orders/123/items` |
| 正则匹配（regex） | path 整体当 Python 正则 `re.fullmatch` 跑 | path `/ord-(?P<cat>\\d+)` 命中 `/ord-42` |

**命中优先级**：精确匹配（exact）> 路径参数（template）> 包含匹配（contains）> 正则匹配（regex）；同类型中优先级数字大者优先。

### 5.2 Stub 级匹配条件（stub-conditions）

同一接口内跨多个 Stub 路由：所有条件都命中才算命中该 Stub（AND 关系）。
条件类型：Header 条件、Query 条件（body/method 走接口本身）。

### 5.3 匹配算子（match-operators）

| 算子 | 中文 | 说明 | 示例 |
|------|------|------|------|
| `equalTo` | 等于 | 完全相等；可勾选「忽略大小写」 | `X-Tag equalTo vip` |
| `contains` | 包含 | 子串匹配 | `path contains admin` |
| `matches` | 正则 | Python 正则语法 | `X-Uid matches ^u-\d+$` |
| `absent` | 不存在 | 请求中缺少该字段（值输入框会隐藏） | `X-Auth absent` |
| `doesNotContain` | 不包含 | 值不包含指定子串 | `X-Tag doesNotContain test` |
| `notEqual` | 不等于 | 与 equalTo 相反 | `X-Tag notEqual free` |
| `equalToJson` | JSON 相等 | 结构化比较，忽略键顺序 | `body equalToJson {"a":1}` |
| `matchesJsonPath` | JSONPath | 支持 `$.user.id` 类表达式 | `body matchesJsonPath $.user.id` |
| `equalToXml` | XML 相等 | 结构化比较 XML | 用得较少 |
| `exists` | 存在 | 请求体中存在该字段路径即命中（仅 Body 匹配，值输入框隐藏） | `body exists I_MBLNR` |

### 5.4 例子：按 VIP 分流（match-example-vip）

- Stub A：`Header X-Tag = vip` → 返回 VIP 数据
- Stub B：无条件 → 兜底返回普通数据

请求 `X-Tag: vip` → 命中 A；请求无该 Header → 命中 B。

### 5.5 例子：按 query 分版本（match-example-version）

- Stub A：`Query version equalTo v2` → 返回 v2 结构
- Stub B：无条件 → 返回 v1 结构

---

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
- **matched_rule**：本次请求走的匹配规则
- **client_ip**：请求来源 IP（受 `X-Forwarded-For` 影响）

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
