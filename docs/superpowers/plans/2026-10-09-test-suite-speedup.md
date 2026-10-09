# 测试提速：把「每测试重建全库」换成「清空 + 按需重置自增」

日期：2026-10-09
状态：实现中

## 问题

`backend/tests/conftest.py` 的 `_init_db` 是 autouse，每个测试函数都
`drop_all` + `create_all` 25 张表。实测单价（MySQL，`innodb_flush_log_at_trx_commit=1`
+ `sync_binlog=1` + binlog 开启，每次 DDL 都 fsync 落盘）：

| 方案 | 单次 | x2200 个测试 |
|---|---|---|
| 现状 DROP+CREATE | 2465 ms | 90 分钟 |
| TRUNCATE x25 | 1502 ms | 38 分钟 |
| DELETE x25 + ALTER 重置全部 | 669 ms | 17 分钟 |
| **DELETE x25 + 仅重置脏表** | **49 ms** | **1.8 分钟** |

背景实况：全量 MySQL 跑 49 分钟时进程 CPU 仅 1.2%，卡在
`waiting for handler commit`——纯等磁盘，不在算。

## 方案

首次建表走原路 drop+create；之后每个测试只 `DELETE` 全部表，再**仅对
`auto_increment > 1` 的脏表**做 `ALTER TABLE ... AUTO_INCREMENT=1`。

必须重置自增的原因：测试里写死了具体 id
（`test_asset_refs_edge.py:263` 的 `assert asset.id == 12`、
`test_audit.py:590` 的 `out["id"] == 1`），DELETE 不重置计数器会让它们红。

## 三个必须处理的坑（均已实测验证）

### 1. information_schema 的 AUTO_INCREMENT 是缓存值

MySQL 8 的 `information_schema_stats_expiry` 默认 86400 秒，
`information_schema.tables.AUTO_INCREMENT` 会返回陈旧值。
必须 `SET SESSION information_schema_stats_expiry=0` 才能读到真值。
实测：清空表后默认设置仍读到 2（陈旧），`expiry=0` 读到真值。

### 2. SQLite 没有 sqlite_sequence 时也能自动归零

SQLAlchemy 的 `INTEGER PRIMARY KEY` 是 rowid 别名（无 AUTOINCREMENT 关键字），
空表插入自动从 1 开始。实测 `DELETE` 后 `last_insert_rowid()` 回到 1。
所以 SQLite 侧只需 DELETE，不需要额外处理。

### 3. schema 漂移会跨测试泄漏

`test_ai_conversation_op_id.py:91` 的 `_drop_fk` 在主库上 `DROP FOREIGN KEY`
且从不恢复。旧的「每测试重建表」隐式兜住了，新方案不会。
对策：每个测试前比对 information_schema 结构指纹（表/列/约束/索引计数），
与建立时的基线不一致就退回整库重建。指纹查询 6.3 ms。
实测能检出 FK 数量 68 → 67 的变化。

### 4. SQLite 内存库不能用「本会话已建表」标志位

`:memory:` 走 StaticPool，fixture 结束时的 `engine.dispose()` 会把整个内存库
销毁，下一个测试就「表都没了」。实测 dispose 后 DELETE 直接报 no such table。
对策：SQLite 改成每次问一次库本身（查 sqlite_master，亚毫秒），
并且 **SQLite 不再 dispose**——aiosqlite 的连接跑在自己的线程里、不绑定事件
循环，跨 loop 复用安全（原注释也写明「SQLite 无此问题」）。

### 5. 误报澄清：删除顺序其实不影响正确性

改动过程中曾怀疑「按 metadata 插入顺序删会违反外键」（父表在前）。
实测证伪：31 条外键中 26 条 ON DELETE CASCADE、5 条 SET NULL，都能优雅处理
父行消失；造了 4 层父子数据实测两种顺序都成功。
最终仍保留「子表优先」（reversed(sorted_tables)）作为防御性顺序，
但注释已改成如实描述，不再声称是必需。

## 实测结果（2026-10-09）

改造前后同一台机器实测：

| 场景 | 旧行为 | 新模式 | 提速 |
|---|---|---|---|
| fixture 单测开销（MySQL） | ~580 ms | **~60 ms** | ~10x |
| fixture 单测开销（SQLite） | 86 ms | **8.5 ms** | ~10x |
| MySQL `tests/test_users.py`（50 测试） | 69.94 s | **41.16 s** | 1.7x |
| MySQL `tests/test_port.py`（13 测试） | 11.65 s | **3.58 s** | 3.3x |
| SQLite 全量（2200 测试） | 762 s | **514 s** | 1.48x |

端到端提速没有 DDL 单价暗示的那么夸张，因为剩余耗时是真实业务逻辑
（bcrypt 密码哈希、迁移实跑等），不是 fixture。

## 回归核验

新旧模式各跑一次全量，失败集做 diff：
- 存量共同失败 50 条（未提交的「资源库投送」WIP 用了 MySQL 专有的
  `json_contains`，SQLite 下不存在，与本次改造无关）
- 新模式**未引入**新失败
- 新模式额外修好 3 条（test_example_versions / test_faker_ext / test_takeover）
- `test_port.py::test_import_preview_lists_new_and_conflicts` 在四次全量里
  出现过一次，单跑与整文件跑（新旧模式各 3 轮）全部通过，判定为存量
  顺序相关抖动，非本次改造引入

## 尚未做的优化

~~**pytest-xdist 并行**~~ 已完成，见下节。

## 第二阶段：pytest-xdist 并行（2026-10-09）

`pytest-xdist==3.8.0` 加入 dev 依赖，8 核机器上 `-n 6 --dist loadfile`。

关键约束与解法：
- **SQLite 无需任何处理**——`:memory:` 天然按 worker 进程隔离。
- **MySQL 必须每 worker 一个独立库**，否则多进程同时 DROP/CREATE 同一批表
  会撞 1684「concurrent DDL」。`conftest.py` 检测 `PYTEST_XDIST_WORKER`，
  把库名改成 `<原库名>_<worker>`（`mockapi_test` → `mockapi_test_gw0`）。
  改写发生在 `import app.config` 之前，因为 `Settings` 读的是环境变量。
- **建库要root**——`mockuser` 只有「对具体库」的权限，没有 CREATE DATABASE。
  新增 `backend/scripts/prepare_test_dbs.sh` 批量建库并授权。
- 用 `--dist loadfile` 而非 `load`：整文件不跨 worker，规避已知的顺序相关抖动。

### 实测（同一代码状态，2964 个测试）

| 场景 | 串行 | 并行 `-n 6` | 提速 |
|---|---|---|---|
| SQLite 全量 | 292.27 s | **75.85 s** | 3.85x |
| MySQL 全量 | 406.76 s | **101.12 s** | 4.02x |

### 对你最初那个痛点的总结

MySQL 全量从「49 分钟没跑完」降到 **1 分 41 秒**（并行）或 6 分 46 秒（串行）。

### 正确性核验

- 串行与并行的失败集**完全一致**（MySQL 各 1 条、SQLite 各 50 条，
  且 SQLite 那 50 条与改动前完全相同，均为「资源库投送」WIP 的
  `json_contains` 方言漂移）。
- `--collect-only` 串行与并行均收集到 2964 个用例，零差异。
- 唯一的 MySQL 失败 `test_bank.py::test_write_mysql_real_table` 在新旧两种
  模式（`MOCKAPI_TEST_RESET=drop` 与默认）下均失败，确认为存量问题。
- 各 worker 库实测独立建表：`mockapi_full_gw0..gw5` 各 25 张表。

### 已知抖动

全量跑里偶发多 1 条失败（如 `test_port.py::test_import_preview_lists_new_and_conflicts`、
一次多出的 `test_bank.py` 失败）。单跑、整文件跑、新旧模式多轮复跑均通过，
判定为存量顺序相关抖动，非本次改动引入。**但未做到 100% 证明**。

## 用法

```bash
# SQLite（最常用，无需任何准备）
cd backend && .venv/bin/pytest -n 6 --dist loadfile -q

# MySQL：先建库（一次即可），再跑
./scripts/prepare_test_dbs.sh mockapi_test 6
MOCKAPI_DB_URL=mysql+aiomysql://mockuser:mockpass@127.0.0.1:13306/mockapi_test \
  .venv/bin/pytest -n 6 --dist loadfile -q

# 需要「每测试全新表结构」时（迁移试跑等）
MOCKAPI_TEST_RESET=drop .venv/bin/pytest ...
```

## 保留旧行为

`MOCKAPI_TEST_RESET=drop` 可随时退回原来的 drop/create 全路径，
迁移试跑等依赖「表结构全新」的场景不受影响。

## 验收

改造前后 SQLite 全量失败数必须一致（当前基线 52 failed /
2148 passed，来自未提交的「资源库投送」WIP 用了 MySQL 专有的
`json_contains`，与本次改造无关）。任何新增失败都是改造引入的回归。