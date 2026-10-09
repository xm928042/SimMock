"""下线「图片」响应格式（base64 内联），只留「资源」（asset 引用）。

2026-10-09，用户决定：抛弃 base64 内联那套。理由（原始讨论）：
「图片应该也属于资源类型，有必要区分图片和资源两个卡片吗」—— 两者在界面上
长得一模一样，区别只是「内联 base64 本体」vs「引用 asset:<id>」，用户必须
先想清要哪种才能选对。内联那条还额外背着一套体积闸门与 base64 解析。

本迁移做**存量归一**：``response_format='image'`` → ``'text'``。

⚠️ 归一的是**三张表的三个位置**，不是一张表
------------------------------------------
``mockplat_api_examples.response_format`` 只是**当前**状态。三条写路径**不经过**
Pydantic，而是从 JSON 快照直接 ``setattr``：

| 路径 | 位置 | 快照来源 |
|---|---|---|
| 版本回滚 | ``services/example_versions.py`` 的 ``setattr`` + ``SNAPSHOT_FIELDS`` | ``mockplat_example_versions.snapshot`` |
| 审计还原 | ``routers/audit.py::_restore_example`` 的 ``setattr`` | ``mockplat_audit_logs.snapshot_before`` |
| 回收站还原 | ``services/recycle.py`` 的 ``snapshot.get(...)`` | 同上 |

所以**只改 examples 表会漏**：快照里留着 ``image`` 时，用户在编辑页点一次
「回滚到 v1」就把它复活了 —— 而那正是本 docstring 下一节认定为「不可接受」
的静默降级状态。**实测**（2026-10-09，本仓开发库）：``mockplat_api_examples``
里 image 为 0 条（只改它确实是 no-op），但两张快照表里各躺着 2 条 image ——
只归一 examples 表的迁移，在本仓自己的开发库上就是一颗待引爆的雷。

三处一起归一之后，「image 能被写进任何位置」这条路才真正封死：新数据经
Pydantic（422），旧数据经本迁移（三张表全清），无残留入口。

为什么是 ``text`` 而不是删行或留空
--------------------------------
- **删行**毁数据。即便开发期「数据不是问题」，迁移也不该是删数据的脚本 ——
  一旦部署到有旧数据的库，那一步就不可逆了。
- **留空 / 留 image** 才是真问题：``image`` 已不在 ``RESPONSE_FORMATS`` 里，
  留着的行在编辑保存时会撞 422，而运行时 ``mock.py`` 的 ``asset_fmt_active``
  只认 ``asset``，这些行会**静默退化成按纯文本下发** —— 一条曾经能返回图片
  的接口悄悄变成返回一串base64 文本，且没有任何提示。这正是本项目反复吃过
  的「静默降级」亏。
- ``text`` 的语义是确定的：那行正文本来就是一段文本（base64 串），按文本
  下发不会「看起来正常但其实是错的」，用户一看就知道该重新配。

⚠️ 只改 ``response_format``，**不动 response_body**：正文原样留着，用户
还能从历史版本里把它捞回来重新配。真正删正文是产品决定，不是迁移该做的。
"""

from __future__ import annotations

from alembic import op

revision = "0044"
down_revision = "0043"


def upgrade() -> None:
    # (1) 当前状态
    op.execute(
        "UPDATE mockplat_api_examples "
        "SET response_format = 'text' "
        "WHERE response_format = 'image'"
    )
    # (2)(3) 两处 JSON 快照 —— 版本回滚 / 审计还原 / 回收站还原的唯一来源。
    #
    # JSON_SET 而不是字符串替换：那一列是真正的 JSON 类型，用 REPLACE 去改
    # 会在「值里含转义引号」时改坏结构，且整个文档再解析不了。
    #
    # WHERE 用 JSON_EXTRACT 而不是 JSON_SEARCH/JSON_CONTAINS：前者断的是
    # 「`$.response_format` 这个**键**恰好等于 image」，后者断的是「文档里
    # 某处出现 image 这个子串」—— 后者会把 `{"note":"image"}` 这种
    # response_body 里带 image 字样的快照也改掉，那是误伤。
    op.execute(
        "UPDATE mockplat_example_versions "
        "SET snapshot = JSON_SET(snapshot, '$.response_format', 'text') "
        "WHERE JSON_EXTRACT(snapshot, '$.response_format') = 'image'"
    )
    op.execute(
        "UPDATE mockplat_audit_logs "
        "SET snapshot_before = JSON_SET(snapshot_before, '$.response_format', 'text') "
        "WHERE JSON_EXTRACT(snapshot_before, '$.response_format') = 'image'"
    )


def downgrade() -> None:
    """**故意不做任何事**（no-op），而不是 raise，也不是把 text 改回 image。

    三种写法里选这个，理由是另外两种各有一处更坏的后果：

    ⚠️ **不能改回 image**：upgrade 把 ``image`` 归一为 ``text`` 时，「哪些行
    原本是 image」这个信息**丢掉了**（表里只剩 ``text``）。所以 downgrade 若
    真要还原，只能把**所有** ``text`` 行改成 image —— 那会把用户自己写的
    文本模板也变成图片格式。这不是「有损回滚」，是把数据改成错的。

    ⚠️ **不能 raise**：本迁移是链上最后一环的下一环（0043 → 0044），raise 会让
    ``alembic downgrade -1`` 直接失败，连**后面那些真正可逆的结构迁移**也一起
    回滚不了 —— 为了守住一行数据，堵死整条回滚链，代价与收益不成比例。
    且 raise 发生在事务里，操作者看到的往往是「回滚失败」而不是「这行数据
    不可逆」。

    no-op 之后系统停在一个**正确且可用**的状态：那些行的格式是 ``text``，
    运行时按文本下发（0043 的 ``mock.py`` 本来就不认 image 分支之外的
    base64），用户一看就知道该重新配。正文一字未动，随时能手工改回。

    真需要还原原样，从备份恢复 —— 那本来就该走备份，而不是靠一个
    「信息已丢失」的 downgrade 去猜。
    """
    return None