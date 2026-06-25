# Mock API Platform V1 设计文档

- 文档日期：2026-06-23
- 状态：Draft，待用户审核
- 范围：V1 首版功能与架构

---

## 1. 项目概述

### 1.1 项目背景

Mock API Platform 是面向测试工程师的企业级 Mock 数据平台。核心价值是提供比 WireMock 更强大、更易用的响应模板引擎：支持嵌套循环、动态取值、丰富的内置函数库，同时保留团队协作能力。

定位差异：测试场景的痛点不是"接口没做好我先顶一个"，而是"我要在 Mock 响应里灵活地按请求上下文动态构造数据"，所以本平台把重心压在响应引擎的表达力与易用性上。

### 1.2 范围边界（V1）

**包含：**
- 用户登录与项目协作（owner / member 两级权限，公开/私有项目）
- 多级目录树管理 API 接口
- 一个 API 多个响应 Example
- WireMock 风格路径匹配（exact / template / regex，支持用户可调 priority）
- 智能 JSON 模板（`${}` 插值 + `${repeat(...)}` 循环 + `$if/$else/$switch` 条件 + `$set` 局部变量 + `$raw`）
- 丰富内置函数库（随机 / Faker / 时间 / 编解码 / HTTP / ID 生成）
- 模板格式化、合规性检查、内嵌用户手册
- Mock 请求全量日志记录（headers / body / 匹配规则）+ 手动清理
- 目录 / 接口拖拽归组
- Docker Compose 一键部署

**明确不包含（推后到 V2 及以后）：**
- OpenAPI 导入 / 导出
- 录制向导
- 自定义 Python / JS 脚本执行
- 模板内 DB 直查
- 目录 / Example 同层级拖拽排序
- 三级成员角色（viewer）、邀请流程
- 接口在线测试工具
- 高级匹配（urlPathPattern、anyUrl 等）
- 统计图表 / Dashboard / Dark Mode
- 头像上传

### 1.3 技术选型

- **后端**：FastAPI + Python 3.11+
- **数据库**：MySQL 8.0
- **模板引擎底层**：Jinja2 `SandboxedEnvironment` 做表达式求值；自定义 JSON AST 遍历做指令解析
- **前端**：Vue 3 + TypeScript + Monaco Editor + 主流组件库（Element Plus 或 Ant Design Vue，二选一）
- **部署**：Docker Compose（FastAPI + MySQL 两容器）

### 1.4 架构与模块边界

采用单进程 FastAPI，通过最先执行的 middleware 实现"内部拆分"：

```
FastAPI 单进程
 |- Mock Middleware (最先执行)
 |   - 无 JWT
 |   - 路径匹配 / 模板渲染 / 日志入队
 |- /api/v1 路由 (管理后台)
 |   - JWT 鉴权
 |   - 用户 / 项目 / 目录 / API / Example CRUD
 |   - 调用日志查询
 |- MySQL 8.0 (持久化)
 |- 后台协程池
     - 日志批量 flush (asyncio.Queue -> 每 100 条 / 500ms 写库)
     - 模板编译缓存
```

优势：部署简单（一个容器 + 数据库），Mock 路径不走任何额外中间件，性能贴近独立服务。后续如需独立扩容，可平滑迁出。

---

## 2. 数据库设计

### 2.1 表结构

```sql
-- 用户表
CREATE TABLE users (
  id INT AUTO_INCREMENT PRIMARY KEY,
  username VARCHAR(50) NOT NULL UNIQUE,
  password_hash VARCHAR(255) NOT NULL,
  created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
);

-- 项目表
CREATE TABLE projects (
  id INT AUTO_INCREMENT PRIMARY KEY,
  code VARCHAR(50) NOT NULL UNIQUE,
  name VARCHAR(100) NOT NULL,
  description TEXT,
  base_path VARCHAR(100) DEFAULT '/',
  global_headers JSON,
  owner_id INT NOT NULL,
  is_public BOOLEAN DEFAULT FALSE,
  created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  INDEX idx_code (code),
  FOREIGN KEY (owner_id) REFERENCES users(id) ON DELETE CASCADE
);

-- 项目成员（owner 不在此表，用 projects.owner_id 判断）
CREATE TABLE project_members (
  id INT AUTO_INCREMENT PRIMARY KEY,
  project_id INT NOT NULL,
  user_id INT NOT NULL,
  role ENUM('member') DEFAULT 'member',
  joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uk_project_user (project_id, user_id),
  FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE,
  FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

-- 目录树
CREATE TABLE directories (
  id INT AUTO_INCREMENT PRIMARY KEY,
  project_id INT NOT NULL,
  parent_id INT DEFAULT 0,
  name VARCHAR(100) NOT NULL,
  created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
);

-- API 定义
CREATE TABLE apis (
  id INT AUTO_INCREMENT PRIMARY KEY,
  project_id INT NOT NULL,
  directory_id INT DEFAULT 0,
  method VARCHAR(10) NOT NULL,
  path VARCHAR(255) NOT NULL,
  match_type ENUM('exact', 'template', 'regex') DEFAULT 'exact',
  priority INT DEFAULT 0,
  name VARCHAR(100),
  description TEXT,
  created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  INDEX idx_project_method_path (project_id, method, path),
  FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
);

-- API 响应示例
CREATE TABLE api_examples (
  id INT AUTO_INCREMENT PRIMARY KEY,
  api_id INT NOT NULL,
  name VARCHAR(100) DEFAULT '默认响应',
  match_headers JSON,
  match_query JSON,
  status_code INT DEFAULT 200,
  response_headers JSON,
  response_body LONGTEXT,
  response_delay INT DEFAULT 0,
  is_default BOOLEAN DEFAULT FALSE,
  created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (api_id) REFERENCES apis(id) ON DELETE CASCADE
);

-- 请求日志（全量）
CREATE TABLE request_logs (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  project_id INT,
  api_id INT,
  example_id INT,
  request_method VARCHAR(10),
  request_path VARCHAR(255),
  request_headers JSON,
  request_query JSON,
  request_body LONGTEXT,
  response_status INT,
  response_headers JSON,
  response_body LONGTEXT,
  latency_ms INT,
  client_ip VARCHAR(50),
  matched_rule VARCHAR(100),
  created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  INDEX idx_project_created (project_id, created_at),
  INDEX idx_api_created (api_id, created_at)
);
```

### 2.2 权限模型

- **超管角色不入表**：系统初始化创建第一个用户作为事实上的初始管理员；之后由该用户在 UI 上手动加人
- **项目角色二元化**：`projects.owner_id` 决定 owner；`project_members` 仅存 member
- **公开项目**：`is_public=true` 时，所有登录用户可读，但不可改

---

## 3. Mock 引擎设计

### 3.1 路由格式

```
{协议}://{host}:{port}/{project_code}/{用户自定义路径}
```

示例：`http://mock.example.com:8000/demo-project/api/users/123`

`project_code` 校验：3-50 字符，`^[a-zA-Z0-9_-]+$`，全局唯一。

### 3.2 匹配算法

1. 取 URL 第一段作为 project_code，查 `projects.code`；不存在则 404
2. 按 `method` 过滤项目下候选 API
3. 对每个候选 API 尝试匹配：
   - `exact`：path 字符串全等
   - `template`：模板里 `{param}` 匹配并提取参数
   - `regex`：正则匹配，提取命名组
4. 多个 API 命中时按下列顺序决出胜者：
   1. `match_type` 优先级：exact > template > regex
   2. 同 `match_type`，`priority` 大的优先
   3. `priority` 相同：template 取参数多的，regex 取正则长的
   4. 仍并列：`created_at` 早的优先
5. Example 匹配：
   - 遍历该 API 下所有非默认 example
   - `match_headers` / `match_query` 的键值对必须全部匹配（headers key 大小写不敏感）
   - 第一个命中的胜出
   - 无命中走 `is_default=true`；无默认则 404

### 3.3 路径参数注入

`template` 或 `regex` 模式提取到的参数会注入到模板上下文的 `path` 命名空间：

```jinja2
# API path 配置：/orders/{orderId}/items/{itemId}
# 请求：/orders/123/items/456
# 模板内访问：${path.orderId} = "123", ${path.itemId} = "456"
```

### 3.4 响应头合并规则

最终响应头 = `project.global_headers` + `example.response_headers`，后者覆盖前者。`Content-Type` 默认 `application/json`。

### 3.5 人工延迟

`example.response_delay` 单位毫秒，渲染完成后 `asyncio.sleep` 再返回。延迟不计入 `latency_ms` 日志字段。

### 3.6 渲染错误处理

模板语法错或表达式异常时：

- 返回 `500 Internal Server Error`
- 响应体：`{"error":"template_render_failed","message":"...","path":"orders[1].items[2].sku","api_id":42,"example_id":108}`
- 这次失败也记入 `request_logs`，`matched_rule` 字段填 `render_failed`

### 3.7 渲染超时

单请求模板渲染最多 3 秒，超时直接返回 500，避免坏模板拖垮引擎。

---

## 4. 模板引擎

### 4.1 两种响应模式

| 模式 | 触发条件 | 引擎行为 |
|------|---------|---------|
| JSON 模式 | `response_headers.Content-Type` 是 `application/json`（默认） | 把响应体当 JSON 解析，识别全部模板指令 |
| 文本模式 | 其他 Content-Type | 当纯文本，只识别 `${...}` 表达式插值 |

### 4.2 JSON 模板指令一览

| 指令 | 用途 | 出现位置 |
|------|------|---------|
| `${expr}` | 表达式求值 | 字符串内任意位置 |
| `${repeat(n)}` | 数组循环 | 数组的第一个元素 |
| `$if` / `$then` / `$else` / `$switch` | 条件分支 | 对象的特殊键 |
| `$set` | 局部变量 | 对象第一个键 |
| `$raw` | 原样输出 | 对象的特殊键 |

### 4.3 表达式求值规则

- 字符串里只有单个 `${...}` 且无其他字符 → 自动按表达式真实类型输出（保持数字/布尔/对象）
- 字符串里含有其他字符 → 强制转字符串拼接
- 转义：`$${` 输出字面量 `${`

### 4.4 循环 `${repeat(...)}`

- 形式 1：固定次数 `["${repeat(N)}", { ...item... }]`
- 形式 2：表达式次数 `["${repeat(random_int(2,5))}", {...}]`
- 形式 3：遍历数组 `["${repeat(arr, as='x')}", {...x...}]`
- 循环内可用变量：`index`（0 起）、`index1`（1 起）、`total`、`first`、`last`

### 4.5 条件 `$if`

- 单条件：`{"$if":"cond", "field":"val"}` → false 时整个对象消失
- if/else：`{"$if":"cond", "$then":A, "$else":B}`
- 多分支：`{"$switch":[{"$if":"...", "$then":...}, {"$else":...}]}`
- 短路求值：`$if` 为 false 时，对象内其他表达式不会被求值（防止访问空字段报错）

### 4.6 局部变量 `$set`

- 必须放在对象第一个键
- 作用域：当前对象及其嵌套子节点；离开对象失效
- 嵌套循环里可以读取外层 `$set`

### 4.7 内置函数库

**请求上下文（全局变量）：**
- `request.method`、`request.path`、`request.client_ip`
- `request.headers[key]`（dict，key 大小写不敏感）
- `request.query[key]`（dict）
- `request.body`（原始字符串）
- `request.json`（请求体 JSON 解析后的对象，失败为 null）
- `request.form`（form-urlencoded 表单）
- `path[param]`（路径参数）

**随机：**
- `random_int(min, max)`、`random_float(min, max, precision=2)`
- `random_str(length)`、`random_choice(list)`、`random_sample(list, n)`
- `random_bool(true_prob=0.5)`、`random_weighted(items, weights)`

**ID：**
- `uuid()`、`uuid_short()`（8 字符）、`snowflake()`
- `incr(key)`（进程内全局自增）

**Faker（中文 zh_CN）：**
- `faker.name()`、`faker.first_name()`、`faker.last_name()`
- `faker.phone()`、`faker.email()`、`faker.address()`
- `faker.city()`、`faker.province()`、`faker.company()`
- `faker.id_card()`、`faker.bank_card()`
- `faker.ipv4()`、`faker.ipv6()`、`faker.user_agent()`
- `faker.text(max_length=100)`、`faker.sentence()`、`faker.paragraph()`

**时间：**
- `now()`、`now_ms()`、`now_iso()`
- `date_format(ts, fmt)`、`date_parse(s, fmt)`
- `date_add(ts, days=0, hours=0, minutes=0, seconds=0)`

**编解码：**
- `md5(s)`、`sha1(s)`、`sha256(s)`
- `base64_encode(s)`、`base64_decode(s)`
- `url_encode(s)`、`url_decode(s)`
- `hex_encode(s)`、`hex_decode(s)`
- `jwt_encode(payload, secret, algorithm='HS256')`、`jwt_decode(token, secret)`

**HTTP：**
- `http_get(url, headers={}, timeout=3)`
- `http_post(url, json={}, data={}, headers={}, timeout=3)`
- `http_request(method, url, ...)`
- 返回 Response 对象，含 `.status` / `.headers` / `.text` / `.json`
- 超时不抛异常，返回 null

**工具：**
- `json_dumps(obj)`、`json_parse(s)`
- `len(x)`、`range(n)`、`sum(arr)`、`max(arr)`、`min(arr)`
- `default(value, fallback)`：空值兜底

### 4.8 沙箱安全

- Jinja2 `SandboxedEnvironment` 做求值底层
- 函数白名单注入，禁止 `import`、`exec`、`open`
- 禁止访问下划线属性（`__class__`、`__globals__` 等）
- HTTP 调用配置文件级域名白名单 / 内网黑名单（防 SSRF）
- 单请求渲染超时 3 秒

### 4.9 完整示例

请求 `GET /orders`，Header `X-User-Id: 1001`：

```json
{
  "$set": {
    "uid": "${request.headers['X-User-Id']}"
  },
  "user": {
    "id": "${uid}",
    "name": "${faker.name()}",
    "level": "${random_choice(['normal','vip','svip'])}"
  },
  "orders": [
    "${repeat(random_int(2, 5))}",
    {
      "order_id": "${uuid_short()}",
      "user_id": "${uid}",
      "created_at": "${date_format(date_add(now(), days=-index), '%Y-%m-%d')}",
      "amount": "${random_float(10, 9999, 2)}",
      "is_first": "${first}",
      "items": [
        "${repeat(random_int(1, 4))}",
        {
          "sku": "${random_choice(['SKU-A','SKU-B','SKU-C','SKU-D'])}",
          "qty": "${random_int(1, 10)}",
          "price": "${random_float(1, 999, 2)}",
          "gift": {
            "$if": "random_bool()",
            "$then": "GIFT"
          }
        }
      ]
    }
  ]
}
```

这个例子覆盖了：取 header、嵌套循环、循环次数动态计算、循环内取索引、内置函数调用、条件字段。

---

## 5. 管理后台 API 清单（共 35 个）

### 5.1 认证与用户

| Method | Path | 说明 | 权限 |
|--------|------|------|------|
| POST | `/api/v1/auth/login` | 用户登录 | 公开 |
| GET | `/api/v1/users/me` | 当前用户信息 | 登录 |
| PUT | `/api/v1/users/me/password` | 修改密码 | 登录 |
| POST | `/api/v1/users` | 创建用户 | 登录（首用户直接创建，之后由 admin 加人）|

### 5.2 项目

| Method | Path | 说明 | 权限 |
|--------|------|------|------|
| POST | `/api/v1/projects` | 创建项目 | 登录 |
| GET | `/api/v1/projects` | 项目列表（分页 + 搜索） | 登录 |
| GET | `/api/v1/projects/{id}` | 项目详情 | 成员 or 公开 |
| PUT | `/api/v1/projects/{id}` | 修改项目设置 | owner |
| DELETE | `/api/v1/projects/{id}` | 删除项目（级联删 API/日志） | owner |

### 5.3 项目成员

| Method | Path | 说明 | 权限 |
|--------|------|------|------|
| GET | `/api/v1/projects/{id}/members` | 成员列表 | 成员 |
| POST | `/api/v1/projects/{id}/members` | 添加成员（输入 username） | owner |
| DELETE | `/api/v1/projects/{id}/members/{user_id}` | 移除成员 | owner |

### 5.4 目录

| Method | Path | 说明 | 权限 |
|--------|------|------|------|
| GET | `/api/v1/projects/{id}/tree` | 完整目录树 + API 列表 | 成员 |
| POST | `/api/v1/projects/{id}/directories` | 创建目录 | 成员 |
| PUT | `/api/v1/directories/{id}` | 重命名 / 改父目录 | 成员 |
| DELETE | `/api/v1/directories/{id}` | 删除目录（级联删子目录 + API） | 成员 |

### 5.5 API 接口

| Method | Path | 说明 | 权限 |
|--------|------|------|------|
| GET | `/api/v1/projects/{id}/apis` | 项目下所有 API（分页 + 搜索） | 成员 |
| GET | `/api/v1/apis/{id}` | 接口详情（含所有 example） | 成员 |
| POST | `/api/v1/projects/{id}/apis` | 创建 API | 成员 |
| PUT | `/api/v1/apis/{id}` | 修改 API（含改 directory_id） | 成员 |
| DELETE | `/api/v1/apis/{id}` | 删除 API | 成员 |

### 5.6 批量操作

| Method | Path | 说明 | 权限 |
|--------|------|------|------|
| POST | `/api/v1/projects/{id}/apis/batch-move` | 批量移动 API 到目标目录 | 成员 |

### 5.7 Example

| Method | Path | 说明 | 权限 |
|--------|------|------|------|
| GET | `/api/v1/apis/{id}/examples` | 列出 API 下所有 example | 成员 |
| POST | `/api/v1/apis/{id}/examples` | 新增 example | 成员 |
| PUT | `/api/v1/examples/{id}` | 修改 example | 成员 |
| DELETE | `/api/v1/examples/{id}` | 删除 example | 成员 |

### 5.8 调用日志

| Method | Path | 说明 | 权限 |
|--------|------|------|------|
| GET | `/api/v1/projects/{id}/logs` | 查询日志（多条件筛选 + 分页） | 成员 |
| GET | `/api/v1/logs/{id}` | 单条日志详情（完整 headers/body） | 成员 |
| GET | `/api/v1/projects/{id}/logs/stats` | 日志统计（条数 / 最早时间 / 估计大小） | 成员 |
| DELETE | `/api/v1/projects/{id}/logs` | 按条件清理日志（手动） | owner |

### 5.9 模板工具

| Method | Path | 说明 | 权限 |
|--------|------|------|------|
| POST | `/api/v1/template/preview` | 渲染模板预览 | 登录 |
| POST | `/api/v1/template/validate` | 合规性检查（lint） | 登录 |
| POST | `/api/v1/template/try` | 单函数试用（手册「试一试」按钮用） | 登录 |
| GET | `/api/v1/template/functions` | 获取内置函数清单（UI 自动补全） | 登录 |

### 5.10 系统

| Method | Path | 说明 | 权限 |
|--------|------|------|------|
| GET | `/api/v1/health` | 健康检查 | 公开 |

### 5.11 通用约定

- 请求/响应都用 JSON
- 成功：`200 OK`，body 为业务数据
- 客户端错误：`400/401/403/404`，body：`{"error":"<code>","message":"<描述>"}`
- 服务端错误：`500`
- 分页：`{"items":[...], "total":123, "page":1, "page_size":20}`
- 时间戳统一用 ISO8601 字符串（`2026-06-23T10:30:00+08:00`）

---

## 6. 前端设计

### 6.1 页面结构（7 个）

| 页面 | 路由 | 核心内容 |
|------|------|---------|
| 登录页 | `/login` | 用户名密码登录 |
| 项目列表 | `/projects` | 我创建/我加入/公开 三标签 + 创建项目入口 |
| 项目工作台 | `/projects/{code}` | 左侧目录树 + 中间 API 列表 + 右侧 API+Example 编辑器 |
| 项目设置 | `/projects/{code}/settings` | 基本信息、全局 Headers、公开/私有、成员管理、删除项目 |
| 调用日志 | `/projects/{code}/logs` | 筛选 + 列表 + 详情抽屉 + 清理按钮 |
| 模板沙盒 | `/sandbox` | 在线写模板 + 模拟请求上下文 + 渲染预览 |
| 个人设置 | `/settings` | 修改密码、偏好 |

### 6.2 目录与接口拖拽归组

- 拖目录 → 另一个目录：移动到目标目录下
- 拖 API → 目录节点：单个接口移动
- 拖 API → 根目录：移出所有目录
- 多选 + 拖拽：Shift/Ctrl 多选，一次性批量移动
- 防错：不能拖父到子（循环检测）、跨项目无效、无权限禁拖
- 备用入口：API 右侧「⋮」菜单「移动到目录」弹窗
- 不做：同层拖拽排序（v2）、拖拽复制（v2）

### 6.3 模板编辑器（Example 响应体）

Monaco Editor 实现，必须支持：

1. JSON 语法高亮
2. `${...}` 表达式高亮
3. 函数补全（输入 `${` 后弹出函数列表）
4. 格式化（Ctrl+Shift+F），不破坏表达式内部格式
5. 实时合规性检查（防抖 500ms 调用后端 validate 接口，红波浪线 + 错误面板）
6. 渲染预览按钮（一键看效果，校验失败时不调用）
7. 错误定位：点错误项跳到对应行

### 6.4 内嵌用户手册

**入口三处：**
- 模板编辑器右上角「手册」按钮
- 快捷键 `?` 或 `F1`
- 错误提示「查看相关文档」链接

**形态：右侧抽屉**
- 默认宽度 480px，可拖拽调整
- 顶部全文搜索框
- 章节目录：速查表、基础语法、循环、条件、局部变量、原样输出、表达式、函数库、常见陷阱、完整示例

**核心特性：**
- 代码示例「插入到编辑器」按钮
- 全文搜索（函数名、关键字、错误码）
- 函数库「试一试」按钮（调 `/api/v1/template/try`）
- 上下文跳转：错误信息能跳到手册对应章节
- 离线优先：手册作为 Markdown 静态资源打包，不依赖网络

### 6.5 日志清理弹窗

```
当前项目共 N 条日志，占用约 X MB
最早一条：YYYY-MM-DD

清理条件（可组合）：
[ ] 早于 [日期选择器]
[ ] 仅特定接口 [接口下拉]
[ ] 仅错误日志 (4xx/5xx)
[ ] 仅渲染失败

预计删除：[实时计算] 条

[取消] [确认清理]
```

每改条件实时调 stats 接口预算，避免误删。

---

## 7. 日志系统

### 7.1 写入路径（异步队列）

```
Mock 命中 -> 渲染响应 -> 把日志对象放进 asyncio.Queue -> 立即返回响应
                                |
                                v
        后台协程：每 100 条或 500ms flush 一次到 MySQL
```

- 日志写入不阻塞 Mock 响应路径
- 队列上限 10000 条，满了丢最旧的（监控告警）
- 进程崩溃时未 flush 的日志会丢（几百毫秒级，可接受）

### 7.2 默认全量记录

- 必记字段：`project_id`、`api_id`、`example_id`、`method`、`path`、`status`、`latency_ms`、`client_ip`、`matched_rule`、`created_at`
- 也记：`request_headers`、`request_query`、`request_body`、`response_headers`、`response_body`

### 7.3 手动清理

- 不做自动清理任务（用户明确要求）
- 通过 `DELETE /api/v1/projects/{id}/logs` 按条件清理
- 大量删除走异步任务，分批 DELETE 避免锁表
- 日志统计接口辅助用户决策清理时机

### 7.4 监控建议

- `request_logs` 表条数超过 100 万时在前端高亮警告
- 健康检查接口暴露 `queue_size` 字段

---

## 8. 里程碑拆分

| 里程碑 | 内容 | 工期 |
|--------|------|------|
| M1 | 数据库 + 认证 + 项目管理 | 3 天 |
| M2 | 目录 + API + Example 管理 + 拖拽 | 3.5 天 |
| M3 | Mock 引擎核心（路由、匹配、最小渲染） | 4 天 |
| M4 | 模板系统全套 + 格式化 + 合规检查 + 内嵌手册 | 6 天 |
| M5 | 日志系统 + 手动清理 + 统计 | 2.5 天 |
| M6 | Docker Compose + 部署 + 测试 + 文档 | 2 天 |
| **总计** | | **21 天** |

### M1 交付物
- 7 张表初始化脚本（含 request_logs，M5 启用)
- JWT 登录、登出、修改密码
- 项目 CRUD、项目列表（我创建/我加入/公开）
- 权限中间件（登录、成员、owner 三层）
- 前端：登录页 + 项目列表页 + 项目设置页

### M2 交付物
- 目录 CRUD + 树查询
- API CRUD（含 match_type / priority）
- Example CRUD
- 前端：项目工作台 + 拖拽归组 + 基础编辑

### M3 交付物
- FastAPI middleware 挂载 Mock 路由
- 项目匹配 + API 匹配（含 priority）
- Example 匹配（headers/query）
- 最简版模板渲染（仅 `${expr}` 插值）
- response_delay 人工延迟
- 前端：Mock 访问 URL 提示

### M4 交付物
- 完整模板指令：repeat、$if、$switch、$set、$raw
- 全部内置函数库
- 变量作用域 + 路径参数注入
- 渲染错误捕获与路径上报
- 模板格式化（前端）
- 实时合规性检查（前后端）
- 内嵌用户手册（前端 + 内容 Markdown）
- 模板沙盒页

### M5 交付物
- 异步日志队列 + 批量 flush
- 日志查询、详情、统计、清理接口
- 前端日志页 + 清理弹窗

### M6 交付物
- Dockerfile（FastAPI + 前端构建产物）
- docker-compose.yml（含 MySQL）
- 配置文件文档：JWT secret、DB 连接、Faker locale、HTTP 调用白名单
- 端到端冒烟测试脚本
- 模板用户手册定稿

---

## 9. 非功能性需求

### 9.1 性能

- Mock 响应延迟 < 50ms（不含人工 delay）
- 单机并发 100+ 请求
- 模板编译缓存（按 example_id + updated_at），避免重复解析

### 9.2 安全

- 模板沙箱：Jinja2 SandboxedEnvironment + 白名单函数 + 禁止下划线属性
- HTTP 调用域名白名单（在配置文件维护）
- JWT 鉴权 + 密码 bcrypt 哈希
- 所有写操作校验项目成员关系
- SQL 注入：使用 ORM 参数化查询（建议 SQLAlchemy）

### 9.3 可观测性

- 健康检查接口暴露：DB 连接状态、日志队列大小
- 关键操作（项目删除、批量清理）应用层日志记录

---

## 10. 风险与对策

| 风险 | 概率 | 影响 | 对策 |
|------|------|------|------|
| 模板引擎安全漏洞（任意代码执行） | 中 | 高 | SandboxedEnvironment + 白名单注入 + 上线前安全审计 |
| 日志长期不清导致 DB 膨胀 | 高 | 中 | 统计页持续提示 + 100 万条高亮警告 + 按月分区表 |
| 模板执行超时拖垮引擎 | 中 | 高 | 单请求 3 秒超时 + 异常 example 自动降级 |
| 用户反馈模板语法学习成本高 | 高 | 低 | 内嵌手册 + 函数补全 + 「试一试」+ 友好错误提示 |
| API 数量增长导致匹配变慢 | 低 | 中 | 正则编译缓存 + exact 走索引；500+ 时提示优化 |
| HTTP 调用 SSRF 漏洞 | 中 | 高 | 域名白名单 + 内网网段黑名单 + 3 秒超时 |

---

## 11. V2 候选清单

收集自本次设计过程中砍掉的功能，按优先级排：

1. 路径参数解析的高级匹配（已在 V1 通过 template 模式做了，进一步可加 urlPathPattern）
2. OpenAPI 导入 / 导出（很多团队的常用入口）
3. 录制向导（一次录制，永久回放）
4. 自定义 Python 函数注册（用户在受限沙箱写自己的函数）
5. 模板内 DB 直查（连测试库做 mock 数据）
6. 有状态 Mock（跨请求记录状态，做业务流程测试）
7. 故障注入（timeout / connection drop / corrupted body）
8. 场景集 / Verify API（测试用例驱动的高级能力）
9. Example 拖拽排序、目录同层拖拽排序
10. 接口在线测试工具（替代 Postman）
11. 统计图表 Dashboard
12. JS 脚本引擎（v1 已砍）

---

## 12. 附录：模板用户手册（要点速查）

完整手册随前端打包，以下为速查要点：

| 想做什么 | 写法 |
|---------|------|
| 取 header | `${request.headers['X-User-Id']}` |
| 取 query | `${request.query.type}` |
| 取 body 字段 | `${request.json.user.name}` |
| 取路径参数 | `${path.orderId}` |
| 重复 N 次 | `["${repeat(N)}", { ...item... }]` |
| 遍历数组 | `["${repeat(arr, as='x')}", { ...x... }]` |
| 条件保留 | `{ "$if": "cond", "其他字段": "..." }` |
| if/else | `{ "$if": "cond", "$then": A, "$else": B }` |
| 多分支 | `{ "$switch": [...] }` |
| 局部变量 | `{ "$set": {"x": "..."}, "用x": "${x}" }` |
| 原样输出 | `{ "$raw": true, "value": "..." }` |
| 随机整数 | `${random_int(10, 100)}` |
| 随机选择 | `${random_choice(['a','b','c'])}` |
| UUID | `${uuid()}` 或 `${uuid_short()}` |
| 假姓名/手机 | `${faker.name()}` / `${faker.phone()}` |
| 当前时间 ISO | `${now_iso()}` |
| 时间加减 | `${date_add(now(), days=7)}` |
| MD5 | `${md5('abc')}` |
| HTTP 调用 | `${http_get('http://...').json.field}` |
| 三元 | `${'A' if score > 90 else 'B'}` |

**常见陷阱：**
- repeat 必须是数组里的第一个元素
- `$if` 为 false 时整个对象消失，对象内表达式不会被求值（短路）
- JSON 字符串内的表达式只能用单引号
- 访问可能为 null 的字段加 `default()` 或三元保护
- `$set` 必须放在对象的第一个键
