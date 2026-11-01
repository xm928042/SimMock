# 易摹 SimMock 部署指南

## 你需要准备什么

- 一台服务器（Linux x86\_64 或 arm64），装好 Docker
- 一个 MySQL（5.7.8+ / 8.0，需要 JSON 类型支持）

---

## 第一步：MySQL 建库

```sql
CREATE DATABASE IF NOT EXISTS mockapi CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER IF NOT EXISTS 'mockuser'@'%' IDENTIFIED BY 'your-password-here';
GRANT ALL PRIVILEGES ON mockapi.* TO 'mockuser'@'%';
FLUSH PRIVILEGES;
```

> **建议把 MySQL 的 `time_zone` 设为 UTC**（`--default-time-zone='+00:00'` 或配置文件里
> `default-time-zone = '+00:00'`）。应用侧写入的时间戳是 **UTC**（`app/models/types.py` 的
> `UTCDateTime` + 各模型里的 `_utcnow()`），而 DDL 里 `DEFAULT CURRENT_TIMESTAMP` /
> `ON UPDATE CURRENT_TIMESTAMP` 取的是**服务器本地时间**。正常走 ORM 不受影响（SQLAlchemy
> 总会显式写值），但只要有人用裸 SQL 插入/更新、或某些行回落到 DB 默认值，时间就会比
> 应用写的差一个时区偏移——这类混排事后很难查。容器版 MySQL 默认就是 UTC，裸机安装
> 常见是 `SYSTEM`（跟随系统时区），部署时顺手确认一下。

> 也可部署到已有的共享库（如 `pwms_dev`），表名统一带 `mockplat_` 前缀不会与其它应用冲突。账号只要有该库的 CREATE / ALTER / INDEX / INSERT / SELECT / UPDATE / DELETE 权限即可——**不需要 REFERENCES 权限**，DDL 不创建外键（2026-10-25 复核：`mockapi_schema.sql` 全文 `FOREIGN KEY` 计数为 **0**，这一条现在是名副其实的）。

---

## 第二步：建表与初始化管理员（执行 DDL）

> 镜像启动时**不再自动建表**，需要你手动执行建表脚本。脚本会创建全部表（表名统一带 `mockplat_` 前缀），并插入一个初始管理员账号：用户名 `admin` / 密码 `admin123`（**登录后请立即修改密码**）。
>
> 为兼容无 REFERENCES 权限的共享库账号，脚本 **不创建外键约束**（零外键，`FOREIGN KEY` 计数为 0）；删除项目 / 删除用户的级联清理由应用层保证（`app/services/cascade.py`）。
>
> 两条建库路径的差别要说清，别混着理解：
>
> - **用本脚本建的生产库：零数据库级外键**（`FOREIGN KEY` 计数 0），删除级联**全靠应用层**。应用层目前显式覆盖了评论与 AI 用量这 7 条关系（`mockplat_comments` 3 条 CASCADE + 1 条 SET NULL、`mockplat_ai_usage` 1 条 CASCADE + 2 条 SET NULL；见 `app/services/cascade.py` 的 `purge_comments_for_apis` / `purge_comments_for_examples`，以及 `users.py`、`ai_assist.py` 里的显式置空）。
> - **全新用 alembic 建出来的库：有 46 条数据库级外键**，DB 级级联直接生效（注意：仓库里现成的开发库 `mockapi` 停在 `0066`、只有 38 条，别拿它当基准）。0071 把 `mockplat_ai_actions` 的 conversation/project 两条外键改为 `SET NULL`（数量不变）：删项目/会话时审计行保留，归属键置空。**回退 0071 会先删除 `conversation_id IS NULL` 的审计行**（旧 schema 要求 NOT NULL），回退前先导出这些行；已按新语义删过项目的库不要直接降级。
> - 所以两者的删除**语义并不等价**：删项目 / 删接口 / 删用户这些主链路应用层已覆盖，但 alembic 侧**另外 39 条外键的 DB 级语义，应用层仍未逐一覆盖**——其中不乏热表（如 `ai_configs.project_id`、`example_versions.example_id`），生产库上这些关系**没有库级兜底**。也别拿 alembic 库的 `SHOW CREATE TABLE` 去反推生产库。

**建表脚本的唯一来源是仓库根目录的 `mockapi_schema.sql`** —— 本文件**不再内嵌** DDL 副本：

```bash
mysql -h MySQL-IP -P 3306 -u your-user -p 你的库 < mockapi_schema.sql
```

> ⚠️ **先看清这个脚本的语义：它是「重建」，不是幂等升级。** 开头一整段 `DROP TABLE IF EXISTS`
> 会先删掉全部 27 张 `mockplat_*` 表，**重跑 = 清库，而且退出码 0、无任何报错**。
> 只用于首次建库 / 空库重建 / 半途失败后的恢复；**有业务数据的存量库禁止执行**，
> 升级走 alembic。完整说明见本文档「用 `mockapi_schema.sql` 建库（首次 / 空库重建）」一节。

> ⚠️ **为什么这里不再贴一份 DDL**（2026-10-14 移除）：
> 本文件曾内嵌一份 DDL 副本，它与 `mockapi_schema.sql` **各自漂移**，实测后果（全部已修，但足以说明这个模式有多危险）：
>
> - 内嵌副本只有 **8 张表**，而 `mockapi_schema.sql` 有 **27 张** → 照内嵌副本执行会得到一个
>   **缺 19 张表**的库，应用**根本起不来**（不是"少个功能"，是整站不可用）。
>   （27 = 27 张 `mockplat_*` 业务表；脚本现在另建 1 张 `alembic_version` 系统表，**不算**业务表。）
> - 两份都曾**缺** `mockplat_users.session_version` 与 `mockplat_ai_configs.max_tokens` 两列
>   （迁移 0049/0050 加的）→ 照它们建库后**登录必崩**（实测 `OperationalError 1054
>   Unknown column 'mockplat_users.session_version' in 'field list'`）。
> - 两份都曾把 `mockplat_request_logs.request_body` / `response_body` 建成 `TEXT`（64KB 上限），
>   而模型与迁移 0010 要求 `MEDIUMTEXT` → 大响应体写入失败，**一次成功的 mock 会变成 500**。
> - 两份都曾缺 `SET NAMES utf8mb4` → 初始管理员的 `display_name`（`管理员`）与全部中文列注释
>   被**静默**双重编码成乱码（不报错，只是存进去是乱码）。
>
> **重复的 DDL 是漂移磁铁**：每加一条迁移都要记得同步两处，漏一次就是上面这类静默故障。
> 故只保留单一真相源。若确实需要离线副本，请**用 `mockapi_schema.sql` 重新生成**，不要手改。

> `mockapi_schema.sql` 文件开头有 `SET NAMES utf8mb4;`（在注释横幅之后、**第一条可执行 SQL 语句**；行号会随注释增删漂移，以 `grep -n "SET NAMES"` 为准）—— **别删**。表尾的 `DEFAULT CHARSET=utf8mb4`
> 只管**表**的字符集、管不了**连接**的，救不了这个问题。

> 想换默认账号/密码：可修改 `mockapi_schema.sql` 末尾那条 INSERT 的用户名，或用 bcrypt 重新生成 `password_hash` 替换；也可建表后在容器内另建管理员：

```bash
docker exec mockapi-app sh -c \
  'MOCKAPI_JWT_SECRET=$(cat /app/data/jwt_secret) \
   python -m app.cli init-admin <用户名> <密码>'
```

> **为什么要套一层 `sh -c`**：容器里没有 `.env`，`MOCKAPI_JWT_SECRET` 是 `docker-entrypoint.sh`
> 在自己进程里 `export` 的，`docker exec` 起的是新进程、**不继承**它 → 直接
> `docker exec mockapi-app python -m app.cli init-admin ...` 会报
> `ValidationError: jwt_secret Field required`（`jwt_secret` 是 `Settings` 的必填字段）。
> 上面的写法在容器内现读 `/app/data/jwt_secret`（entrypoint 生成并持久化在 volume 里的那把）
> 再注入给这条命令。数据库连接串不用额外传：`docker run` 时的 `-e MOCKAPI_DB_URL_FILE=...`
> 属于**容器配置环境**，`docker exec` 能看到它，`Settings` 会自己从该文件读 `db_url`。
> 反之，如果你在 `docker run` 时显式传过 `-e MOCKAPI_JWT_SECRET=...`，那它也在容器配置环境里，
> 直接 `docker exec mockapi-app python -m app.cli init-admin <用户名> <密码>` 即可。

---

## 第三步：创建数据库连接配置文件

在宿主机上创建一个文件，写入 MySQL 连接串。这个文件不会打包进镜像，
只在 `docker run` 时只读挂载进容器，`docker inspect` 和 `ps` 都看不到内容。

```bash
# 创建配置目录
mkdir -p /opt/mockapi/secrets

# 写入连接串（改成你的实际信息）
echo 'mysql+aiomysql://mockuser:your-password@MySQL-IP:3306/你的库名' > /opt/mockapi/secrets/db_url

# 只允许 root 读取
chmod 600 /opt/mockapi/secrets/db_url
```

> ⚠️ **这个文件必须在容器的整个生命周期内一直存在，不能删。**
> `docker-entrypoint.sh` **每次启动**都重新读它：读不到、且 `MOCKAPI_DB_URL` 为空时直接
> `ERROR: provide MOCKAPI_DB_URL or MOCKAPI_DB_URL_FILE` 并 `exit 1`。
> `MOCKAPI_DB_URL` 只是 entrypoint 在自己进程里 `export` 的变量（不在容器配置环境里），
> 所以 `docker restart` 会重新跑一遍 entrypoint，**同样需要这个文件**；
> `docker rm` 后重建容器更不用说。
> 想"收紧"它请靠 `chmod 600` + 只读挂载（`-v ...:ro`），**不要靠删文件**。

---

## 第四步：部署

### 在线部署（服务器有网）

```bash
# 1) 上传代码
scp -r /path/to/Ww-MockPlatfrom user@your-server:/opt/mockapi

# 2) 构建镜像
cd /opt/mockapi
docker build -t mockapi-platform:latest .

# 3) 一条命令启动（密码通过文件挂载，不暴露在命令行）
docker run -d \
  --name mockapi-app \
  --restart unless-stopped \
  -p 80:80 \
  -v mockapi-data:/app/data \
  -v /opt/mockapi/secrets/db_url:/app/secrets/db_url:ro \
  -e MOCKAPI_DB_URL_FILE=/app/secrets/db_url \
  mockapi-platform:latest

# 4) 验证（探 DB：建表失败/连不上库时这一步会直接失败）
curl -f http://localhost/api/v1/health/ready
# 浏览器 → http://你的服务器IP，用 admin / admin123 登录
```

> 启动前请确认已完成第一步建库 + 第二步建表。**注意 `docker ps` 显示 running + 探活 200 并不等于能登录**：
> 启动期的 DB 检查只记 warning、不拦启动（`app/main.py`），缺表时容器照常起来。
> 所以上面验证用 `/api/v1/health/ready`（真连一次 DB 并 `SELECT 1`）；
> `/api/v1/health` **只是存活探针（liveness）**，不碰数据库，缺表/库挂了它照样返回 200——
> 拿它当"部署成功"就是假绿灯，故障会延后到用户登录时变成 500。

---

### 离线部署

适用于目标服务器无网络。

#### 在开发机上打包

```bash
cat > pack-for-offline.sh << 'SCRIPT'
#!/usr/bin/env bash
# 用法: ./pack-for-offline.sh [目标架构]
# 架构可选: amd64(默认/Intel) | arm64(ARM/苹果M/树莓派)
set -euo pipefail
ARCH="${1:-amd64}"
echo "=== 目标架构: linux/${ARCH} ==="

# 构建
docker build --platform linux/${ARCH} -t mockapi-platform:latest .

# 导出
docker save mockapi-platform:latest | gzip > mockapi-platform-${ARCH}.tar.gz

echo "=== 完成: mockapi-platform-${ARCH}.tar.gz ==="
SCRIPT
chmod +x pack-for-offline.sh

# 打包
./pack-for-offline.sh amd64     # Intel 服务器
# 或
./pack-for-offline.sh arm64     # ARM 服务器
```

#### 在目标服务器部署

```bash
# 1) 拷贝镜像和建表脚本到服务器
scp mockapi-platform-amd64.tar.gz mockapi_schema.sql user@server:/opt/mockapi/

# 2) 导入镜像
cd /opt/mockapi
docker load < mockapi-platform-amd64.tar.gz

# 3) 建库 + 建表（先完成第一、二步）
mysql -h MySQL-IP -P 3306 -u your-user -p 你的库 < mockapi_schema.sql

# 4) 启动（密码通过文件挂载，不暴露在命令行）
docker run -d \
  --name mockapi-app \
  --restart unless-stopped \
  -p 80:80 \
  -v mockapi-data:/app/data \
  -v /opt/mockapi/secrets/db_url:/app/secrets/db_url:ro \
  -e MOCKAPI_DB_URL_FILE=/app/secrets/db_url \
  mockapi-platform:latest

# 5) 验证（探 DB；/api/v1/health 只是 liveness，缺表也返 200，别拿它当成功）
curl -f http://localhost/api/v1/health/ready
# 浏览器 → http://你的服务器IP，用 admin / admin123 登录
```

---

## 用 `mockapi_schema.sql` 建库（首次 / 空库重建）

> ⚠️ **这个脚本是【重建】语义，不是幂等升级。** 它开头就是一整段 `DROP TABLE IF EXISTS`
> （27 张 `mockplat_*` 表全在清单里），**对已有数据的库重跑 = 清库**：项目 / 接口 / 模板 /
> 评论 / 请求日志全部丢失，而脚本**退出码 0、无任何报错**——`mysql ... < mockapi_schema.sql`
> 会安静地跑完，事后翻日志也看不出它删过东西。**删数据这件事不会给你任何提示。**

它只适用于三种场景：

| 场景 | 说明 |
|---|---|
| **首次建库** | 空库，按「第二步」执行 |
| **空库重建** | 想推翻重建一个**已经确认没有数据**的库 |
| **半途失败后的恢复** | 上次执行中断（网络断、权限不足、某条 DDL 报错）留下半套表结构 → **直接重跑本脚本**即可：它先 DROP 再全量建，把库补齐到一致状态。这是它作为「重建脚本」的真实价值 |

**禁止**：对任何**有业务数据**的存量库执行。存量库升级一律走 alembic（见下一节「存量升级」）。

> 脚本执行完会**自动写入 `alembic_version = 0072`**（文件尾，与当前 alembic head 一致），
> 所以用它建的库可以直接 `alembic upgrade head` 接管后续升级，**不需要手工 `stamp`**。

---

## 存量升级（已有实例如何升级到新版本）

> **schema 变更只有一条真源：alembic 迁移链**（`backend/alembic/versions/`，当前 head 为 **`0072`**）。
> `mockapi_schema.sql` 只是"全新部署一次性建库"的**快照**，**不是升级工具**——
> 它是**重建**语义（开头 `DROP TABLE IF EXISTS`，重跑 = 清库，见上一节）。升级一律用 alembic。

### 第一步：判断你的库属于哪一种

```sql
-- 连到目标库执行（表不存在会报 ERROR 1146，那正说明是"旧脚本建的库"）
SELECT version_num FROM alembic_version;
```

| 现场 | 判据 | 动作 |
|---|---|---|
| **新脚本建的库** | 表存在，且版本是 `0072` | **什么都不用做**，已经在 head 上（脚本尾部自动写了版本戳，不需要手工 `stamp`） |
| **旧脚本建的库**（老版本 `mockapi_schema.sql`） | 表不存在（`ERROR 1146`），**或**表存在但**一行都没有** | 先 `alembic stamp <旧脚本文件尾的版本号>`（如 `0067`），再 `alembic upgrade head`；**不要**直接 `upgrade`（没有版本戳时 upgrade 会从 `0001` 重放 → `1050`） |
| **alembic 管的库** | 有其它版本号（`0001`…`0066`、`0007a` 等） | `alembic upgrade head` |

> ⚠️ 旧库**不要**直接 `alembic upgrade head`：没有版本戳时它会从 `0001` 开始重放 68 个迁移，
> 第一条建表就撞上已存在的表 —— `pymysql.err.OperationalError: (1050, "Table 'mockplat_users' already exists")`，`EXIT=1`。
> `stamp` 只写版本号、**不执行任何 DDL**，所以对旧库是安全的。

> ⚠️ **共库警告**：脚本写的是 alembic 的**默认**表名 `alembic_version`。同一数据库里若还有**别的应用**
> 也用 alembic 默认 `version_table`，两边的版本戳会挤在同一张表里，alembic 报**多个 head**
> （`Multiple heads are present`），`upgrade` 直接失败。这种库请**不要共库**，或给对方应用配独立的
> `version_table`。脚本清版本戳用的是 `DELETE ... WHERE version_num REGEXP '^[0-9]{4}a?$'`：**只认「4 位数字（可选一个 `a`）」这个形态，不认应用**，所以对方若是同样的 4 位数字戳（如 `0042`）**照样会被清掉**（非该形态的，如 `abc123`，会留下）。换句话说，共库没有任何技术兜底，只能靠「别共库」。

### 第二步：备份（别跳）

```bash
mysqldump -h MySQL-IP -P 3306 -u your-user -p \
  --single-transaction --default-character-set=utf8mb4 \
  你的库 > mockapi-backup-$(date +%F-%H%M).sql
```

### 第三步：执行迁移

**方式 A（推荐，容器内跑）**——镜像里已带 `alembic.ini`、`alembic/`，`WORKDIR=/app`，`/venv/bin` 在 `PATH` 上：

```bash
# 只有「旧脚本建的库」需要补版本戳：先 stamp 它自带的那版（如 0067），再 upgrade head
# （新脚本建的库已有 0072，跳过；alembic 管的库也跳过）
docker exec mockapi-app sh -c 'MOCKAPI_JWT_SECRET=$(cat /app/data/jwt_secret) alembic stamp 0067'
docker exec mockapi-app sh -c 'MOCKAPI_JWT_SECRET=$(cat /app/data/jwt_secret) alembic upgrade head'
```

> 为什么要套 `sh -c` 带 `MOCKAPI_JWT_SECRET`：容器内没有 `.env`，而 `alembic/env.py` 会调用
> `get_settings()`，`jwt_secret` 是 `Settings` 的**必填字段**（`backend/app/config.py`）——
> 不注入就是 `ValidationError: jwt_secret Field required`，迁移根本跑不起来。
> 密钥从 volume 里的 `/app/data/jwt_secret` 现读即可（entrypoint 生成的那把）。
> 连接串不用额外传：`docker run` 时的 `-e MOCKAPI_DB_URL_FILE=/app/secrets/db_url` 属于
> **容器配置环境**，`docker exec` 能看到，`Settings` 会自己从该文件读 `db_url`；
> 若你当初用的是 `-e MOCKAPI_DB_URL=...`，它同样在容器配置环境里，也自动生效。

**方式 B（宿主机 backend 目录）**——把 `MOCKAPI_DB_URL` 指向目标库：

```bash
cd backend
MOCKAPI_DB_URL='mysql+aiomysql://mockuser:your-password@MySQL-IP:3306/你的库' \
MOCKAPI_JWT_SECRET='任意≥32字符的临时值' \
  .venv/bin/alembic upgrade head
```

> 宿主机这条路同样需要 `MOCKAPI_JWT_SECRET`（原因同上：`env.py` → `get_settings()`）。
> 现有迁移里没有用该密钥加解密数据的地方，所以这里给一个 ≥32 字符的临时值即可；
> 但如果你的 `backend/.env` 里已经有 `MOCKAPI_JWT_SECRET`，优先用它，别临时编。

> ⚠️ **0072 的滚动升级要求（多副本部署必读）**
>
> `0072` 给 `mockplat_api_examples` 加了 `latest_version_no` 计数器列，ETag / `If-Match`
> 只认这一列（不再读版本表）。**旧版本副本写模板时不会更新这个计数器**：滚动升级窗口内
> 旧副本每写一版，计数器就落后一格（实测：版本表已有 v1/v2，计数器仍是 1）。
> 落后期间，新副本会把**拿着正确 ETag `2`** 的保存 409 掉，却接受**过期的 ETag `1`**
> 并覆盖掉 v2 的内容——正好是这次要堵的那个洞。
>
> 所以二选一：
>
> - **首选**：升级期间停写（摘流量或停应用），迁移完成、所有副本都切到新版本后再放流量；
> - 无法停写时：全部副本换新后补跑一次对账（只前进、不回退）：
>
> ```sql
> UPDATE mockplat_api_examples e JOIN (
>   SELECT example_id, MAX(version_no) AS max_no
>   FROM mockplat_example_versions GROUP BY example_id
> ) v ON v.example_id = e.id
> SET e.latest_version_no = v.max_no
> WHERE e.latest_version_no < v.max_no;
> ```
>
> 迁移本身已经对存量数据跑过同一条回填；滚动窗口里旧副本新写的版本只能靠这次补跑收口。
> 注意对账**只修计数器、不恢复内容**：窗口内若已发生过期 ETag 覆盖，被覆盖的那版仍在
> `mockplat_example_versions` 历史里（可在「Stub 版本」里回滚），但对账不会自动回滚它。

### 第四步：验证

```bash
curl -f http://localhost/api/v1/health/ready
docker exec mockapi-app sh -c 'MOCKAPI_JWT_SECRET=$(cat /app/data/jwt_secret) alembic current'
```

### 关于降级（downgrade）

- **迁移前必须备份**，这是硬要求：部分 `downgrade` 只恢复**结构**、不恢复数据。
- **有数据时会主动拒绝**：`0035`、`0037` 等破坏性迁移在 `downgrade()` 里做了**数据门禁**——
  一旦检测到不可恢复的数据（接口级前后置步骤、日志 `steps_detail`、数据源个人授权等），
  直接抛错并**以退出码 1 中止**，不碰任何结构。**这是设计，不是 bug**：它宁可拒绝，
  也不做"结构回退了、数据悄悄没了"。按报错提示先备份/清理，再决定是否降级。

---

## 安全与 TLS（HTTPS）

默认情况下容器以 HTTP 运行（便于本地开发与调试）。**生产内网部署强烈建议开启 TLS**，
否则登录密码、JWT Token 等敏感信息会以明文在网络上传输。

### 开启 TLS（自签名证书，开箱即用）

```bash
docker run -d \
  --name mockapi-app \
  --restart unless-stopped \
  -p 80:80 \
  -v mockapi-data:/app/data \
  -v /opt/mockapi/secrets/db_url:/app/secrets/db_url:ro \
  -e MOCKAPI_DB_URL_FILE=/app/secrets/db_url \
  -e MOCKAPI_TLS_ENABLED=true \
  mockapi-platform:latest
```

> ⚠️ `-e MOCKAPI_DB_URL_FILE=...` **必须配一条对应的 `-v` 挂载**（上面这行，与「第四步」的在线部署示例一致）。
> 少了它，entrypoint 找不到文件、`MOCKAPI_DB_URL` 又为空 → 直接 `exit 1`，容器起不来。

- 未提供证书时，`docker-entrypoint.sh` 会自动生成一张自签名证书（10 年有效期），
  持久化到 volume（`/app/data/tls.crt`、`/app/data/tls.key`）。
- 访问地址改为 `https://你的服务器IP:80`（上面 `-p 80:80` 把 HTTPS 开在宿主 80 端口，
  **端口号不能省**——浏览器默认走 443，省了就打不开；想直接用 `https://IP` 就把 `-p` 改成 `-p 443:80`）。
  浏览器会提示证书不受信任，点「继续」即可（自签名证书的固有行为，内网可接受）。

### 使用正式证书（推荐）

把证书和私钥挂载进容器并指定路径：

```bash
docker run -d \
  --name mockapi-app \
  --restart unless-stopped \
  -p 443:80 \
  -v mockapi-data:/app/data \
  -v /opt/mockapi/secrets/db_url:/app/secrets/db_url:ro \
  -e MOCKAPI_DB_URL_FILE=/app/secrets/db_url \
  -e MOCKAPI_TLS_ENABLED=true \
  -e MOCKAPI_TLS_CERT=/app/certs/server.crt \
  -e MOCKAPI_TLS_KEY=/app/certs/server.key \
  -v /opt/mockapi/certs:/app/certs:ro \
  mockapi-platform:latest
```

### 相关环境变量

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `MOCKAPI_TLS_ENABLED` | `false` | 是否启用 TLS（HTTPS）。`Settings` 字段 |
| `MOCKAPI_TLS_CERT` | **空串** | 证书路径。`Settings`（`backend/app/config.py`）的默认值是**空串**，不是 `/app/data/tls.crt`；后者是 `docker-entrypoint.sh` 的**兜底路径**——只有 TLS 开启且本项为空时才用它 |
| `MOCKAPI_TLS_KEY` | **空串** | 私钥路径。同上：`Settings` 默认空串，`/app/data/tls.key` 是 entrypoint 兜底 |
| `MOCKAPI_TLS_HOST` | `localhost` | 自签名证书的 CN / SAN 主机名。**只由 `docker-entrypoint.sh` 读取，不是 `Settings` 字段** |
| `MOCKAPI_PORT` | `80` | 容器内 uvicorn 监听端口。**只由 entrypoint 读取，不是 `Settings` 字段**；且**只在 TLS 分支生效**（非 TLS 时走镜像 `CMD` 里写死的 `--port 80`，改这个变量无效——对外端口请改 `-p`） |
| `MOCKAPI_LOGIN_RATE_LIMIT` | `10/minute` | 登录限流，防暴力破解 |
| `MOCKAPI_CORS_ORIGINS` | 空 | 跨域来源白名单，逗号分隔；同源部署留空 |
| `MOCKAPI_CONFIRM_SECRET_FILE` | `/app/data/confirm_secret` | 写操作确认票据的签名密钥落盘位置；未设 `MOCKAPI_CONFIRM_SECRET` 时自动生成并写入该文件。**只由 entrypoint 读取，不是 `Settings` 字段** |

### 已内置的安全措施

- 密码 bcrypt 哈希存储；JWT 密钥强制 ≥32 字符
- 登录接口限流（默认每 IP 每分钟 10 次），防暴力破解
- 登录失败统一返回「用户名或密码错误」，避免账号枚举
- 安全响应头：`X-Content-Type-Options`、`X-Frame-Options: DENY`、
  `Content-Security-Policy: frame-ancestors 'none'`、`Referrer-Policy`、
  `Permissions-Policy`；HTTPS 下额外下发 `Strict-Transport-Security`
- CORS fail-closed：配置异常时不再回退到 `*` + 凭证的危险组合
- 数据源密码 / AI 配置 api_key 经 secret_box（Fernet）对称加密落库，数据库里存的是密文，接口不回显明文（见下方「加密主密钥」）
- SSRF 防护：模板 `http_get/http_post` 内置函数只允许 http/https + 公网 host，阻断私网/回环/保留/CGNAT 网段，并对明文 http 直连已解析 IP 防 DNS 重绑
- `/mock/*` 响应**不套用平台那套业务安全头**（`_BASE_HEADERS` 里的 `Permissions-Policy`、
  `X-XSS-Protection`、`Referrer-Policy: strict-origin-when-cross-origin`、`CSP frame-ancestors 'none'`
  以及 HTTPS 下的 HSTS 都不加），保证 Mock 引擎响应保真；**但会强制注入 4 个防执行头**：
  `X-Content-Type-Options: nosniff`、`X-Frame-Options: DENY`、`Referrer-Policy: no-referrer`、
  `Content-Security-Policy: default-src 'none'; img-src * data: blob:; style-src 'unsafe-inline' *;
  font-src * data:; script-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'`
  （`app/main.py` 的 `SecurityHeadersMiddleware`）。这层不能删：Mock 可返回 `text/html`，而前端 token
  存在 localStorage、`/mock` 与工作台同源，不禁止脚本执行就是可窃取登录态的存储型 XSS。
  这 4 个头**同名覆盖**模板自己设的值，其余响应头与 `Content-Type` 原样透传。
- 写操作的红色确认框用「确认票据」把「你确认的行数」与「实际执行的语句」绑死：
  票据同时绑 **SQL + 数据源 + 绑定参数**，且**一次性消费**（同一张票重复提交 →
  409，不会写第二次）。一次性由数据库唯一索引保证，**跨 worker / 跨副本都成立**。

> **多 worker / 多副本部署**：票据的签名密钥默认每个进程各生成一份
> （`os.urandom(32)`），**跨进程之间互相验不过**（用户只会看到「确认票据无效或已失效」）。
> 用上面挂 volume 的 `docker run` 时 `docker-entrypoint.sh` 会把密钥落到
> `/app/data/confirm_secret`，**共享同一个 `/app/data` 的副本天然同钥**。
>
> 启动期 fail-fast 的**真实条件**（`app/main.py` 的 `lifespan` +
> `app/services/confirm_token.py`）：**只有**「单进程内 worker 数 > 1 **且** 未设置
> `MOCKAPI_CONFIRM_SECRET`」时才抛 `RuntimeError` 拒绝启动。worker 数只认两种显式声明：
> `WEB_CONCURRENCY` 环境变量、命令行 `--workers N` / `-w N`（不做启发式猜测）。
>
> 所以要注意两个**不会**触发 fail-fast 的场景，它们会静默半坏：
> - **多个容器、每个容器 1 个 worker、且不共享 volume**：各自 1 个 worker，检测不到 >1，
>   服务正常启动，但 A 容器签的票在 B 容器上验不过。→ 要么共享同一个 `/app/data`，
>   要么给所有副本显式配同一个 `MOCKAPI_CONFIRM_SECRET`。
> - **绕开 entrypoint 直接 `uvicorn`（单 worker）**：同上，密钥只在本进程内有效。
>
> 结论：多副本部署请**显式给所有副本配同一个 `MOCKAPI_CONFIRM_SECRET`**，或者确保它们
> 挂同一个 volume；`--workers N`（N>1）时该变量是**强制**的，不配就起不来
> （宁可启动失败，也不要静默半坏）。

---

## 配置说明

连接串写在 `/opt/mockapi/secrets/db_url` 文件里（第三步创建），格式：

```
mysql+aiomysql://用户名:密码@MySQL-IP:3306/数据库名
```

| 字段 | 示例 | 说明 |
|------|------|------|
| 用户名 | `mockuser` | MySQL 用户名 |
| 密码 | `your-password` | MySQL 密码 |
| MySQL-IP | `10.0.0.5` | MySQL 服务器地址 |
| 端口 | `3306` | MySQL 端口 |
| 数据库 | `mockapi` | 数据库名 |

> 也兼容旧方式 `-e MOCKAPI_DB_URL=...`，但文件方式更安全。

改端口的话改 `-p`：比如 `-p 6080:80` 外部用 6080 访问。

其余自动处理：
- JWT 密钥自动生成，持久化在 volume 里
- 静态资源内嵌在镜像里

> 数据库表需在部署前手动执行 DDL 创建（见第二步），镜像启动不再自动迁移。
> 这一步执行最新的 `mockapi_schema.sql`，已包含数据银行与 AI 助手的全部新表。

### 加密主密钥（可选独立配置）

数据源密码、AI 配置 api_key 等敏感字段由 secret_box（Fernet）加密落库，默认用
`MOCKAPI_JWT_SECRET` 派生密钥（向后兼容既有数据，**零迁移**）。生产建议额外独立配置：

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `MOCKAPI_ENC_MASTER_KEY` | 空（回退 jwt_secret） | 静态加密主密钥；若配置，则数据用该密钥加密 |
| `MOCKAPI_ENC_LEGACY_KEYS` | 空 | 逗号分隔的历史主密钥。轮换主密钥后，把旧密钥填此即可继续解密历史密文（无需重录数据源） |

> 注意：老数据若无 legacy 又仅依赖旧密钥，换主密钥后历史密文将解不开——请务必把旧主密钥保留在 `MOCKAPI_ENC_LEGACY_KEYS` 再做轮换。

### 内网访问放行（SSRF 白名单：内网数据源 / 内网回调必看）

默认**全部拦截**私网 / 回环 / 保留 / CGNAT 网段。要连内网必须显式放开，且**两套门各自独立**
（HTTP 回调用一套、数据库数据源用另一套，刻意不合并——自托管部署的库就在环回上，
混到"HTTP 回调白名单"名下会让运维误判）：

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `MOCKAPI_HTTP_ALLOW_PRIVATE` | `false` | 模板 `http_get` / `http_post` 与接口步骤里的 **HTTP 回调**是否允许内网地址。`false` = 私网一律拒绝 |
| `MOCKAPI_HTTP_ALLOWLIST` | 空 | HTTP 回调白名单，逗号分隔（IP / 域名 / CIDR） |
| `MOCKAPI_DB_ALLOW_PRIVATE` | `false` | **数据银行数据源**（MySQL / PostgreSQL / redis 等）是否允许连内网地址 |
| `MOCKAPI_DB_ALLOWLIST` | 空 | 数据源白名单，逗号分隔（IP / 域名 / CIDR） |

> 语义要点（别只开开关）：
> - 开关管的是「**是否进入白名单判定**」，不是「放行一切」：总开关为 `false` 时白名单**完全不生效**；
>   为 `true` 之后，仍要求目标命中对应白名单才放行（总开关开 **且** 命中名单）。
> - **白名单为空 = 一个都不放**（fail-closed），所以只开 `..._ALLOW_PRIVATE` 不改名单，等于什么都没开。
> - 两套门不互通：放行 HTTP 回调**不会**顺带放行数据源，反之亦然。
> - **平台「系统设置」里保存过的值优先于环境变量**；环境变量只是"库里还没配"时的兜底默认。
>   在界面上配过之后再改 `docker run -e` 是不生效的，先回去把界面上的值清掉/改掉。
> - 读取配置出错时一律 **fail-closed**（按拒绝处理）。
> - 典型场景：内网 MySQL 数据源 → `MOCKAPI_DB_ALLOW_PRIVATE=true` + `MOCKAPI_DB_ALLOWLIST=10.0.0.0/8`；
>   自托管 LLM（Ollama / vLLM）走的是另一个开关 `MOCKAPI_AI_ALLOW_PRIVATE_URLS`（见下节）。

### AI 助手与数据银行（可选功能）

- **AI 助手**：三方式生效优先级 = **项目激活配置 > 公共激活配置 > 环境变量兜底**。
  生产推荐在平台「数据银行 → AI 配置」界面配置 OpenAI 兼容供应商（base_url / api_key / model，
  支持 DeepSeek、通义千问、GLM、Kimi 等），无需改部署；api_key 加密落库。
  若只想快速跑通，也可用环境变量 `MOCKAPI_AI_BASE_URL` / `MOCKAPI_AI_API_KEY` / `MOCKAPI_AI_MODEL`
  兜底。自托管 LLM（Ollama/vLLM 指向内网/127.0.0.1）需管理员显式设
  `MOCKAPI_AI_ALLOW_PRIVATE_URLS=true`（默认关闭，防 SSRF）。
- **数据银行**：数据源 / 操作资产 / 变量均在平台界面管理，无需部署配置；数据源密码加密落库。
- **响应模板历史版本**已启用：每次保存自动生成快照，可查看/回滚，每模板保留最近 50 版。

### 监控指标（Prometheus `/metrics`）

端点：`GET /metrics` —— **没有 `/api/v1` 前缀**（`app/main.py` 里无前缀挂载），返回 Prometheus 文本格式
（`text/plain; version=0.0.4; charset=utf-8`）。

**fail-closed**：未设置 `MOCKAPI_METRICS_TOKEN` 时端点直接返回 **404**（不是 403/401）——
默认部署**不暴露**指标，避免裸奔。

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `MOCKAPI_METRICS_TOKEN` | 空 | 设置后才启用 `/metrics`；抓取请求必须带 `Authorization: Bearer <token>`，否则 **401** |

```bash
# 启用（docker run 时加一个环境变量即可）
#   -e MOCKAPI_METRICS_TOKEN='一串足够长的随机串'

# 抓取验证（200 才有输出）
curl -fsS -H "Authorization: Bearer 你的token" http://localhost/metrics | head

# 没配 token 时是 404（这就是 fail-closed 的表现，不是端点没挂上）
curl -s -o /dev/null -w '%{http_code}\n' http://localhost/metrics
```

> - 该变量由路由**直接读环境变量**（`os.getenv("MOCKAPI_METRICS_TOKEN")`），**不是 `Settings` 字段**；
>   改了要**重建容器**（`docker rm` + 重新 `docker run`）——`docker restart` 沿用容器的旧配置，不会生效。
> - 指标本身不含项目 / 路径等业务标签，不会泄露业务数据；端点会顺带探一次 DB（2s 超时）用于 `db_up`，
>   DB 挂了也不影响抓取本身。

### 请求日志分区滚动维护（`request_logs`，建议每月跑一次）

`mockplat_request_logs` 按 `RANGE (TO_DAYS(created_at))` 做**月分区**，但 DDL 只预建到
**2028-12**（`p202812 VALUES LESS THAN (TO_DAYS('2029-01-01'))`），之后是一个
`pmax MAXVALUE`。2029-01-01 起新日志全部落进 `pmax`：

- **不报错**，所以没人会注意到；
- 但**分区裁剪失效** —— 按 `created_at` 查最近一天也要扫 `pmax` 里的全部历史行。
  这是平台写入量最大的表（每个 mock 请求一行，含响应体），攒到几亿行再
  `REORGANIZE` 就是一次长时间锁表重建。

所以这是一个**周期性运维动作**，不是一次性迁移。脚本：
`backend/scripts/maintain_request_log_partitions.py`

```bash
# 1) 先看会做什么（不落库）
MOCKAPI_DB_URL='mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi' \
  backend/.venv/bin/python backend/scripts/maintain_request_log_partitions.py --dry-run

# 2) 实际执行：向后补足 12 个月
MOCKAPI_DB_URL='...' backend/.venv/bin/python backend/scripts/maintain_request_log_partitions.py

# 3) 顺带删 24 个月前的分区（**永久删除那些日志**，默认不做）
MOCKAPI_DB_URL='...' backend/.venv/bin/python backend/scripts/maintain_request_log_partitions.py \
  --retention-months 24
```

它会做两件事：

| 动作 | 实际 SQL | 说明 |
|---|---|---|
| 补未来 | `ALTER TABLE mockplat_request_logs REORGANIZE PARTITION pmax INTO (PARTITION p202901 VALUES LESS THAN (TO_DAYS('2029-02-01')), ..., PARTITION pmax VALUES LESS THAN MAXVALUE)` | 从「最后一个显式分区」的下一个月补到 `今天+12 个月`；`pmax` 保留在末尾兜底 |
| 删过期 | `ALTER TABLE mockplat_request_logs DROP PARTITION p202501, ...` | 只在显式给 `--retention-months N`（N>0）时执行 |

**幂等**：已经存在的月份不会重复创建；没有待办时输出「无需变更。」并 `exit 0`，可以放心挂 cron。

> 现在就（2026 年）跑一次大概率是「无需变更」—— 因为 DDL 已经建到 2028-12。
> 真正开始需要执行的时间点是 **2028-01**（最后显式分区是 `p202812`，而脚本保证「未来 12 个月
> 都有分区」，所以要到 2028-01 才第一次出现待补的月份），
> 所以建议**一开始就挂上月度 cron**，而不是等 2029 年发现慢了再补。

安全护栏（脚本内已实现）：

- 只碰 `mockplat_request_logs` 这一张表，表名不接受外部输入；
- 表**不是分区表**时拒绝执行（提示走 alembic 迁移），绝不对普通表发 DDL；
- `--retention-months` 不给或给 0 = 保留全部，删数据必须显式传值；
- 用 MySQL `GET_LOCK` 保证同一时刻只有一个实例在跑（cron 撞车时后来者直接跳过）。

```bash
# 运维自查：看当前分区与每片行数
docker exec mockapi-mysql mysql -uroot -p -e "
  SELECT PARTITION_NAME, PARTITION_DESCRIPTION, TABLE_ROWS
  FROM information_schema.PARTITIONS
  WHERE TABLE_SCHEMA='mockapi' AND TABLE_NAME='mockplat_request_logs'
  ORDER BY PARTITION_ORDINAL_POSITION"
```

> `pmax` 的 `TABLE_ROWS` 长期不为 0 就说明分区已经跟不上了（正常情况它应该恒为 0 或极小）。
> 该列是 InnoDB 的**估算值**，只用于看趋势，别当精确计数。

### 资源库（图片/资源响应）部署项

资源库里上传的文件以 **base64 文本**存进 MySQL 的 `MEDIUMTEXT` 列（自包含、不引对象存储）。
这带来四个部署项，前两个不配就会在**上传大文件时**才暴露：

| 项 | 要求 | 不配的后果 |
|---|---|---|
| MySQL `max_allowed_packet` | ≥ **16M** | 接近上限的 base64 INSERT 被服务端拒绝，连接被掐，表现为上传报网络错误 / `MySQL server has gone away` |
| 反向代理请求体上限 | nginx 写 `client_max_body_size 12m;`（覆盖页面路径；脚本直连批量上传要按份数放大，见下） | nginx 默认 1m，请求**到不了 FastAPI**，浏览器只看到 413，平台里查不到任何记录 |
| Python 依赖 | `python-multipart` | FastAPI 收 multipart 表单必需，已写进 `backend/pyproject.toml`，正常构建镜像时已装好 |
| 备份体积 | 备份 ≈ 原件 ×1.33 | 按原件体积估的磁盘/备份空间不够 |

说明与自查：

- **`max_allowed_packet` 必须显式确认**：本文件开头写的支持范围是 MySQL 5.7.8+ / 8.0，
  而这个变量的默认值**随版本走**（5.7 是 4MB 量级、8.0 已到 64MB 量级）——同一份部署脚本
  在两个版本上的行为完全不同。**别按版本号推断**，上线前查一次实际值：

  ```sql
  SHOW VARIABLES LIKE 'max_allowed_packet';
  ```

  需要持久化时写进 MySQL 配置文件的 `[mysqld]` 段：`max_allowed_packet = 64M`。

- **16M 的由来**：单文件上限 11MB 编码后是 15379116 字节，距 16M（16777216）还剩
  约 1.33MB 给 INSERT 语句其余部分，所以 16M 是一个有余量的整数档。

- **单文件上限为什么是 11MB 而不是 12MB**：`MEDIUMTEXT` 单行上限 16777215 字节，
  12MB 文件编码后正好 16777216 字节，**超 1 字节**，插不进去。所以管理员在
  「系统设置 → 资源限制」里能调到的最大值就是 11MB，不要往上调。
  （上面那个 `12m` 与这个 11MB 不冲突：12m 是给 11MB 的文件留出 multipart 边界的余量。）

- **12m 只覆盖页面路径，直接调批量接口要按份数放大**：上传接口收的是文件**列表**，
  单次请求的文件数上限可在「系统设置 → 资源限制」调到 50。两者相乘，单请求最大可达
  **50 × 11MB = 550MB**，12m 会把这种合法请求打成 413。资源库页自己是一次传一个
  （逐个串行），所以 12m 对界面路径够用；**只有**你用脚本直连接口做批量上传时，
  才需要按 `单次上传文件数 × 单文件上限` 放大这一项。

- **反向代理那一项与默认部署无关**：上面「在线部署」第 3 步的 `docker run -p 80:80`
  前面没有代理，不受这个限制。**只有**你在前面加了 nginx / OpenResty / Traefik 之类的
  反向代理时才需要改——那才是生产上常见的形态，而它的默认值（1m）远小于平台自己的 11MB 上限。

#### 一条由部署形态决定的界面行为：调用日志里的「查看图片」指纹核对

调用日志只存图片的摘要（`Content-Type · 字节数 · sha256 前 8 位`），不存图片正文，
点「查看图片」时现取**当前**模板的内容再算指纹比对。要算指纹，浏览器需要
`crypto.subtle`，而它**只在 secure context 下存在**（HTTPS，或 `localhost`）。

所以在上面那个默认部署形态（`-p 80:80` + `http://你的服务器IP`）下，
`crypto.subtle` 不存在，界面显示「无法核对是否变更（当前环境不支持计算指纹）」，
也就是「有没有变过」这一项**核对不了**。这是默认部署下的常态，不是故障。

另外：**自签名证书不算**。开启上面「安全与 TLS」一节的自签名 HTTPS 后，
浏览器点「继续」也不构成 secure context，现象完全一样。

想让指纹核对真正生效，必须是浏览器认可的 secure context，即受信任证书的 HTTPS
（见「安全与 TLS → 使用正式证书」）。在此之前，界面不会谎称「没变」——
它明说核对不了。

---

## 多架构交叉打包

### Intel Mac → ARM 服务器

```bash
docker run --privileged --rm tonistiigi/binfmt --install all
./pack-for-offline.sh arm64
```

### ARM Mac（M系列）→ Intel 服务器

```bash
docker run --privileged --rm tonistiigi/binfmt --install all
./pack-for-offline.sh amd64
```

验证架构：
```bash
docker inspect mockapi-platform:latest | grep Architecture
```

---

## 常用命令

```bash
# 查看日志
docker logs -f mockapi-app

# 重启
docker restart mockapi-app

# 停止
docker stop mockapi-app

# 停止并删除
docker rm -f mockapi-app

# 启动（停止后）
docker start mockapi-app

# 重新构建
docker build -t mockapi-platform:latest .
```
