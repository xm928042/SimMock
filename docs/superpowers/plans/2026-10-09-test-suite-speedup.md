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

- MySQL 单文件 A/B（tests/test_users.py，50 个测试，同一库）：
  旧行为 69.94s → 新模式 **41.16s**
- fixture 开销：约 580ms/测试 → **约 60ms/测试**
- 剩余耗时是真实业务逻辑（bcrypt 密码哈希等），不是 fixture
- SQLite：86ms → **8.5ms** 每测试

## 保留旧行为

`MOCKAPI_TEST_RESET=drop` 可随时退回原来的 drop/create 全路径，
迁移试跑等依赖「表结构全新」的场景不受影响。

## 验收

改造前后 SQLite 全量失败数必须一致（当前基线 52 failed /
2148 passed，来自未提交的「资源库投送」WIP 用了 MySQL 专有的
`json_contains`，与本次改造无关）。任何新增失败都是改造引入的回归。