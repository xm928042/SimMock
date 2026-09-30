# 用户测试数据种子脚本（2000 条）设计

日期：2026-09-30
状态：已批准，待实现

## 背景与目标

前端「用户管理」列表目前只有 4 条数据（admin / zxw / member1 / viewer1），
无法验证分页、搜索、按创建时间排序、筛选（管理员/禁用）等交互的真实表现。

目标：向 `mockplat_users` 表灌入 2000 条贴近真实分布的测试数据，
脚本可重复执行而不污染开发库的既有账号。

## 现状核查结论

| 事项 | 结论 |
|---|---|
| 表名 | `mockplat_users`（非 `user`），见 `backend/app/models/user.py:25` |
| 必填字段 | `username`(唯一,≤50)、`password_hash`(bcrypt,≤255) |
| 可空字段 | `display_name`(≤100) |
| 布尔字段 | `is_admin` / `is_disabled` / `must_change_password`，均 `nullable=False`，有 `server_default="0"` |
| 时间字段 | `created_at` / `updated_at`，`DateTime(timezone=True)` |
| 开发库现状 | 4 条 |
| bcrypt 成本 | 默认 rounds=12，实测 0.47s/次 → 2000 次约 16 分钟（瓶颈） |
| 密码强度规则 | 8-128 位，须含大写+小写+数字，无空白（`backend/app/schemas/user.py:20-40`） |
| 列表接口性能 | `list_users` 为单条 count + 单条分页 select，无 N+1；`page_size` 上限 50（`backend/app/routers/users.py:115-141`） |

2000 条 / 每页 50 ≈ 40 页，OFFSET 分页在该量级无性能问题，不需改动接口。

## 方案选型

### 采用：新建独立脚本 `backend/scripts/seed_users.py`

复用已验证的种子脚本模式（`backend/scripts/seed_grant_demo.py`）：
环境变量注入 DB URL、`REFUSE_PROD` 生产库拦截、async SQLAlchemy、幂等可重跑。

### 备选与否决理由

- **并入 `seed_grant_demo.py`**：该脚本是「授权链路演示数据」（4 用户 + 项目 + 授权 + 数据源），
  职责单一。混入 2000 条会破坏其语义清晰度，且每次跑授权演示都要付出灌数据成本。
- **写成 pytest fixture**：测试库与开发库用途不同；本次目标是开发库的可视化验证，
  fixture 无法覆盖。且 AGENTS.md 已规定测试库唯一性，测试路径另有归属。

## 详细设计

### 1. 护栏

| 项 | 设计 |
|---|---|
| DB URL | `os.environ["MOCKAPI_DB_URL"]`，不硬编码 |
| 生产库拦截 | `REFUSE_PROD=1`（默认开）时，URL 不含 `mockapi_test` / `mockapi` / `127.0.0.1` / `localhost` 则 `sys.exit(2)` |
| 目标库 | 开发库 `mockapi`（用户明确指定） |

### 2. 幂等策略：标记前缀 + 先删后插

- 所有生成的用户名统一以 `qa_` 开头（如 `qa_zhangwei042`）
- 默认行为：先 `DELETE FROM mockplat_users WHERE username LIKE 'qa\_%'`，再插入 2000 条
- `--keep` 参数：跳过删除，仅插入（用于在既有数据上手动叠加）
- 安全性：开发库既有的 `admin` / `zxw` / `member1` / `viewer1` 均不匹配 `qa_` 前缀，
  不会被删除。删除范围严格限定在带标记的行。
- 选择「先删后插」而非「跳过已存在、只补缺」：后者在 faker 随机生成下难以判断
  「已存在」是否属于本次生成，重复执行会产生不可预测的混合数据集。

### 3. 字段分布

| 字段 | 规则 | 数量 |
|---|---|---|
| `username` | faker zh_CN 拼音 + 数字后缀去重，`qa_` 前缀，≤50 字符 | 2000 |
| `password_hash` | 全员共用明文 `Test@123456`，**仅调用 1 次** `hash_password` | — |
| `display_name` | faker 中文姓名，85% 填充 / 15% 留 `NULL` | ~1700 / ~300 |
| `is_admin` | 约 1% | ~20 |
| `is_disabled` | 约 5% | ~100 |
| `must_change_password` | 约 20% | ~400 |
| `created_at` | 过去 365 天内均匀散布（UTC） | — |
| `updated_at` | `[created_at, now]` 内随机，保证 ≥ `created_at` | — |

`Test@123456` 经校验满足强度规则：12 位、含大写 `T`、小写 `est`、数字 `123456`、无空白。

### 4. 性能

- 使用 `sqlalchemy.insert(...).values([...])` 批量插入，每批 500 条，共 4 批
- 消除 bcrypt 瓶颈后，整体耗时秒级

### 5. 明确不做（YAGNI）

- 不创建项目 / 成员关系
- 不签发 JWT，不做登录态验证
- 不提供 CSV 导出
- 不编写 pytest 用例（测试库路径由 AGENTS.md 的测试流程覆盖）

### 6. 自验证（脚本末尾自动执行）

1. `COUNT(*)` 校验净增 2000 条
2. 抽样打印 3 行
3. 随机抽 1 个账号断言 `verify_password("Test@123456", hash)` 通过
4. 断言全部记录 `created_at <= updated_at`
5. 任一断言失败 → 非零退出码

## 明确不做

- 不做 DDL 变更 → 无需同步 ORM / 迁移 / `mockapi_schema.sql`（AGENTS.md 表结构同步规则不触发）
- 不改用户手册（纯测试数据，不构成功能变更）

## 风险

| 风险 | 缓解 |
|---|---|
| 误删开发库真实用户 | 删除严格限定 `qa_` 前缀；启动时打印将被删除的数量 |
| faker 生成的用户名重复 | 逐个查已存在集合，冲突则追加递增数字后缀 |
| bcrypt 72 字节静默截断 | 共用密码 11 字节，远低于上限 |
| 事务中断留下半截数据 | 删除与插入在同一事务内，失败整体回滚 |
