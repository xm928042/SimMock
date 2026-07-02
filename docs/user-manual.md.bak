# Mock API Platform 模板用户手册

本手册讲清楚两件事：怎么写模板、踩坑时怎么排查。所有示例都可以直接在前端的"模板编辑器 → 预览"里粘贴试运行。

---

## 1. 总览

一个 Mock 接口的响应体就是一段"模板"。模板有两种模式：

- **JSON 模式**：当响应头 `Content-Type` 是 `application/json`（默认）时启用。整段 body 必须是合法 JSON，里面的字符串可以包含 `${...}` 表达式，对象层支持 `$if / $repeat / $set / $switch / $raw` 等指令。
- **文本模式**：其它 Content-Type（如 `text/plain`、`text/xml`、`text/html`）走文本模式，只支持 `${...}` 字符串插值，不解析指令。

举例：

```json
{
  "user_id": "${request.headers['X-User-Id']}",
  "amount": "${random_int(1, 100)}",
  "now": "${now_iso()}"
}
```

渲染后大概长这样：

```json
{ "user_id": "u-123", "amount": 42, "now": "2026-06-23T10:00:00Z" }
```

---

## 2. 上下文（Context）

模板里能用的"输入数据"分两类：请求上下文和内置函数。

### 2.1 请求上下文

| 名字 | 类型 | 说明 |
|------|------|------|
| `request.method` | string | HTTP 方法（GET/POST/...） |
| `request.path` | string | 请求路径（不含 query） |
| `request.headers` | dict | 请求头，**大小写不敏感**：`request.headers['x-user-id']` 与 `['X-User-Id']` 等价 |
| `request.query` | dict | 查询参数；同名参数取第一个值 |
| `request.body` | string | 原始请求体文本 |
| `request.json` | dict/list/None | 自动按 JSON 解析请求体，失败时为 `None` |
| `request.form` | dict | 自动按 `application/x-www-form-urlencoded` 解析请求体 |
| `request.client_ip` | string | 客户端 IP（优先取 `X-Forwarded-For` 首段） |
| `path.*` | dict | 路径参数；只有 API 用 `template` 或 `regex` 匹配规则时有值 |

示例：

```text
/orders/{id}            → path.id = "42"
?status=paid&page=2     → request.query = { status: "paid", page: "2" }
```

### 2.2 局部变量（$set）

在对象里用 `$set` 声明局部变量，作用域仅限该对象及其子节点。

```json
{
  "$set": { "uid": "${request.headers['X-User-Id']}", "n": "${random_int(1, 5)}" },
  "user_id": "${uid}",
  "items": [
    "${repeat(n)}",
    { "no": "${index + 1}" }
  ]
}
```

---

## 3. 表达式语法

表达式写在 `${...}` 里。底层用 Jinja2 的表达式求值器（**沙箱版本**，禁止访问下划线属性、危险内置）。

### 3.1 取值

```text
${request.query.x}              点访问
${request.headers['X-User-Id']} 下标访问（带横线的字段必须用 [])
${path.id}                      路径参数
${request.body}                 原始 body
```

### 3.2 运算与比较

```text
${1 + 2 * 3}
${request.query.page | int + 1}      用 | 调用过滤器
${'vip' if request.query.tier == 'vip' else 'free'}
```

### 3.3 调用内置函数

```text
${random_int(1, 100)}
${date_format(now(), '%Y/%m/%d')}
${default(request.query.x, 'N/A')}
```

完整函数清单见前端"函数库"面板，或 `GET /api/v1/template/functions`。

### 3.4 转义

想原样输出 `${`，用 `$${`：

```text
$${not_an_expression}            ← 输出字面量 "${not_an_expression}"
```

---

## 4. JSON 指令

只在 JSON 模式下生效，写在对象（dict）层级。

### 4.1 `$if` / `$then` / `$else`

按条件保留 / 替换对象。

```json
{
  "always": 1,
  "vip_only": {
    "$if": "request.headers['x-tier'] == 'vip'",
    "level": "gold",
    "discount": 0.2
  }
}
```

- 条件为 false 且无 `$else`：整个 `vip_only` **被移除**（不会输出 `null`，也不会留空对象）。
- 配 `$then` / `$else` 可写成 if-else：

```json
{
  "$if": "request.query.x == 'vip'",
  "$then": { "tier": "gold" },
  "$else": { "tier": "free" }
}
```

### 4.2 `$repeat`（循环展开）

在数组首元素位置写 `${repeat(...)}`，后续元素是循环模板。

固定次数：

```json
{
  "items": [
    "${repeat(3)}",
    { "i": "${index}", "code": "${random_str(6)}" }
  ]
}
```

对数组循环：

```json
{
  "users": [
    "${repeat(request.json.users, as='u')}",
    { "id": "${u.id}", "name": "${u.name}" }
  ]
}
```

循环内可用变量：

- `index`：当前下标（从 0 开始）。
- 自定义 `as=` 名：当前元素（对数组循环时）。
- **嵌套循环**：内层 `index` 会覆盖外层，建议给内外层都起名。

### 4.3 `$switch`（多分支）

```json
{
  "tier": {
    "$switch": [
      { "case": "request.query.x == 'vip'", "then": "gold" },
      { "case": "request.query.x == 'pro'", "then": "silver" },
      { "case": "true",                       "then": "free" }
    ]
  }
}
```

匹配到第一个 `case` 为真的分支返回 `then`；都不匹配则该字段被移除。

### 4.4 `$raw`（原样输出）

对象里只写 `$raw`，整个对象会被原值替换：

```json
{
  "code_block": {
    "$raw": "${not.evaluated}"
  }
}
```

渲染结果：`"code_block": "${not.evaluated}"`。

### 4.5 `$set`

见 §2.2。`$set` 必须是对象里的第一个键。

---

## 5. 常见错误与排查

| 错误码 | 原因 | 怎么处理 |
|--------|------|----------|
| `json_parse_error` | 模板不是合法 JSON | 用前端"格式化"按钮检查括号/逗号 |
| `undefined_variable` | 表达式里引用了不存在的变量 | 用 `default(x, fallback)` 兜底 |
| `sandbox_violation` | 访问了 `_xxx` 等被沙箱屏蔽的属性 | 改用公开 API |
| `function_error` | 内置函数自身抛错（参数不对/网络失败等） | 看 message 字段 |
| `repeat_missing_template` | `${repeat(...)}` 后面没有模板元素 | 数组里至少要两个元素 |
| `if_must_be_str` | `$if` 的值不是字符串 | 表达式必须是字符串：`"$if": "x > 0"` |

所有错误都会带上 `path` 字段（JSON Pointer 风格），告诉你出问题的位置，比如 `$.items[3].sku`。

---

## 6. 排序优先级

如果一个 path 命中多条 API：

1. 先按匹配方式：`exact > template > regex`。
2. 同方式再按 `priority` 字段（大的优先）。
3. 同 `priority`：`template` 取参数多的；`regex` 取正则长的。
4. 都打平：按 `created_at` 早的优先。

一个 API 下有多个 example 时：

1. 遍历非默认 example，逐个比对 `match_headers / match_query`（headers 大小写不敏感）。
2. 第一个命中的胜出（按创建时间）。
3. 全都不命中 → 回退到 `is_default = true` 的 example。

---

## 7. SSRF 与安全

`http_get / http_post / http_request` 默认开启 SSRF 黑名单，禁止访问：

- `127.0.0.0/8`、`10.0.0.0/8`、`172.16.0.0/12`、`192.168.0.0/16`
- `169.254.0.0/16`（云元数据）、`::1`、`fc00::/7`

被拦截或网络失败时函数返回 `None`，不会抛异常，方便用 `default(...)` 兜底。

---

## 8. 完整示例

```json
{
  "$set": { "limit": "${request.query.limit | default(10) | int}" },
  "trace_id": "${uuid_v4()}",
  "ts": "${now_ms()}",
  "user": {
    "id": "${request.headers['x-user-id']}",
    "name": "${faker.name()}"
  },
  "orders": [
    "${repeat(limit, as='_')}",
    {
      "$set": { "amount": "${random_int(100, 9999)}" },
      "order_id": "ORD${incr('order')}",
      "amount": "${amount}",
      "vip_only": {
        "$if": "amount > 5000",
        "gift": "${random_choice(['杯子', '雨伞', '充电宝'])}"
      }
    }
  ]
}
```

把这段贴到"模板编辑器 → 预览"，再填几个不同的 `?limit=` 和 `X-User-Id`，就能看到完整效果。

## 9. 匹配条件（match-conditions）

Mock API 支持在同一个接口路径下配置多个 Stub（响应示例），通过「Header 条件」和「Query 条件」把不同请求路由到不同响应。

### 9.1 基本概念

- **所有条件**都命中才算命中该 Stub（AND 关系）
- **一个 Stub 不填任何条件**时，作为该接口的 `default` 兜底响应
- 同接口下有多个 Stub 命中时，按「条件数量 > 优先级 > 更新时间」排序取第一条

### 9.2 匹配算子（match-operators）

| 算子 | 含义 | 说明 |
|------|------|------|
| `equalTo` | 等于 | 完全相等；可勾选忽略大小写 |
| `contains` | 包含 | 子串匹配 |
| `matches` | 正则 | Python 正则语法 |
| `absent` | 不存在 | 请求中缺少该字段 |
| `notEqual` | 不等于 | 与 equalTo 相反 |
| `equalToJson` | JSON 相等 | 结构化比较，忽略键顺序 |
| `matchesJsonPath` | JSONPath | 例如 `$.user.id` |
| `equalToXml` | XML 相等 | 结构化比较 XML |

### 9.3 常见用法

**按用户身份返回不同响应**：

- Stub A：`Header X-Tag = vip` → 返回 VIP 数据
- Stub B：无条件 → 返回普通数据

**按查询参数分支**：

- Stub A：`Query type = pro` → 返回 Pro 版
- Stub B：`Query type = free` → 返回免费版
- Stub C：无条件 → 兜底

### 9.4 试一试抽屉

在接口详情右侧打开「试一试」抽屉，填入模拟请求（method / path / headers / query / body），可以直接看到：

- 命中了哪一个 Stub（含 stub 名称 / 响应状态码 / 响应体）
- 未命中时的原因（找不到项目 / 无 method 匹配 / 全部候选都不匹配 path 等）
