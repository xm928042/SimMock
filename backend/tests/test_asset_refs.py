"""静态资源引用提取、`asset_refs` 派生列同步、删除保护（规格 §2-D10/D12、§3.2、§9）。

**为什么这层是纯函数**：任务 8/9 会把同一份解析用于运行时下发与预览端点，
规格 §6 硬性要求「不允许两处各写一遍解析」。所以 `extract_asset_refs` /
`parse_asset_ref` 不碰 DB、不碰 HTTP，可直接单测；派生列的同步用 ORM 事件
兜住全部写路径（见 `app/services/asset_refs.py` 的模块 docstring）。

**最关键的一条不变量是「任何位置都算引用」**（`test_position_independent`）：
`asset:12` 是否成立与它在 body 的位置、与它在不在模板语法内部**完全无关**。
这不是「聪明」而是安全方向：删除保护宁可多拦（误报 400，用户改掉那段文本即可），
绝不可漏报（漏报 = 删掉正在被引用的资源，用户接口直接坏）。
凡是在提取里加「上下文判断」（要求前面是空白/引号、跳过某些片段）都会打开漏报口子。

⚠️ **但「漏报更糟」不等于「这里是硬保证」**。这个方向的选择只在**提取这一步**
成立；删除判定整体是「一致性由写路径维护」，有三类已知例外（与
`app/services/asset_refs.py` 模块 docstring、`routers/assets.py` 的
`delete_asset` docstring 同口径）：

1. **绕过 ORM 的写库** —— `values(**fields)` / `query().update()` /
   `bulk_update_mappings` / 裸 `text()` / core insert 都不触发属性事件。
   `find_unreconciled_examples()` 自检能查出来，但**没有接任何端点**。
2. **派生列与 body 不一致时以库里那一行为准**（不在读路径重算 —— body 是
   MEDIUMTEXT，读时重算等于把反查成本又搬回大列）。
3. **存量行**的一致性依赖迁移 `0042` 的 backfill（已实现，并在
   `simmock_mig_assets` 上试跑 upgrade/downgrade/re-upgrade 三轮）。

说「删除保护是硬保证 / 不漏报」是**比实现更宽的宣称**，比没有防线更坏 ——
后人会据此以为不需要第二道防线。

断言清单（`pytest --collect-only` 实测条数；改动时一起改，别让清单漂移）：
- TestExtractAssetRefs            14（+1：超长数字串不是引用 / 合法档位不变）
- TestParseAssetRef                7（+2：超长串抛规格文案 / 位数边界）
- TestParseImpliesExtract         14（1 + 6 参 parametrize，另 +1 个 7 参
  parametrize 的「两条正则同判定」对照）
- TestDerivedColumnSync            6
- TestReadPathDoesNotRescan        3
- TestSyncBypassTripwires          3
- TestReferencingExamples          6
- TestDeleteProtection             8
- TestListRefCount                 4
本文件 65 条；`tests/test_asset_refs_edge.py` **55 条**（含
`TestOverlongDigitRuns` 3 条与 `TestParseRefParityWithExtract` 2 条新增）。
两个文件合计 **120 条**（2026-10-05 实测 `pytest --collect-only`）。

⚠️ **本文件不复制 `test_assets_api.py` 的 helper**：任务 7 简报原写「把删除保护
用例追加到 test_assets_api.py」，但那会让同一套 `_bearer/_seed/_client` helper
在两个文件里各留一份、改一处忘一处。两文件同 helper 形态、互不依赖，故统一放在
本文件，删除保护用例也一并在此（它们测的就是本任务的派生列与保护逻辑）。
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text

from app.main import app
from app.models.api import Api
from app.models.asset import Asset
from app.models.example import ApiExample
from app.models.project import Project
from app.models.user import User
from app.schemas.asset import AssetListItem, AssetRead
from app.security import create_access_token, hash_password
from app.services.asset_refs import (
    ASSET_REF_ERROR_MSG,
    extract_asset_refs,
    find_unreconciled_examples,
    install_asset_refs_listener,
    parse_asset_ref,
    ref_counts,
    referencing_examples,
)
from app.services.example_versions import SNAPSHOT_FIELDS

# ---------------------------------------------------------------------------
# helper（与 tests/test_bank.py、tests/test_assets_api.py 同形态）
# ---------------------------------------------------------------------------


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


def _client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def _user(session) -> User:
    u = (
        await session.execute(select(User).where(User.username == "alice"))
    ).scalar_one_or_none()
    if u is None:
        u = User(username="alice", password_hash=hash_password("p"), is_admin=True)
        session.add(u)
        await session.commit()
        await session.refresh(u)
    return u


async def _project(session, code: str = "refdemo") -> Project:
    u = await _user(session)
    p = (await session.execute(
        select(Project).where(Project.code == code)
    )).scalar_one_or_none()
    if p is None:
        p = Project(code=code, name=code, owner_id=u.id)
        session.add(p)
        await session.commit()
        await session.refresh(p)
    return p


async def _api(session, project: Project, path: str = "/orders") -> Api:
    a = Api(project_id=project.id, method="GET", path=path, match_type="exact")
    session.add(a)
    await session.commit()
    await session.refresh(a)
    return a


async def _asset(session, project: Project, name: str, aid: int | None = None) -> Asset:
    """URL 型资源（不存字节，最省事）。给了 aid 就显式定 id —— 前缀串扰用例要靠它
    造出 id=1 与 id=12 这种「1 是 12 的前缀」的组合。"""
    kw = {} if aid is None else {"id": aid}
    row = Asset(
        project_id=project.id, kind="url", name=name, mime="application/octet-stream",
        filename="http://x/a.png", size_bytes=0, url="http://x/a.png",
        delivery="inline", **kw,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return row


# ---------------------------------------------------------------------------
# 纯函数：extract_asset_refs
# ---------------------------------------------------------------------------


class TestExtractAssetRefs:
    def test_plain(self):
        assert extract_asset_refs("asset:12") == [12]

    def test_multiple_dedup_keeps_order(self):
        assert extract_asset_refs("asset:12\nasset:345") == [12, 345]
        assert extract_asset_refs("asset:1\nasset:2\nasset:1") == [1, 2]

    def test_no_prefix_bleed(self):
        r"""`asset:1` 绝不能被 `asset:12` 命中（反之亦然）。

        变异点（**两个都真实**，别只信一个）：
        - 把捕获组写成裸单数字 `(\d)` → "asset:12" 抽出 [1]，立刻红。
        - 去掉收尾 `(?!\d)` → 量词有界（`\d{0,9}`）时它**承重**，去掉后
          11 位串会被**截成前 10 位**当引用（不是「多抽一个」），
          由 `TestOverlongDigitRuns` 抓 —— 本条抓不到，因为它只测合法长度。
        """
        assert extract_asset_refs("asset:12") == [12]
        assert extract_asset_refs("asset:1") == [1]
        assert extract_asset_refs("asset:12 asset:1") == [12, 1]
        # 前缀关系反过来：查 12 时不能命中 1，查 1 时不能命中 312
        assert extract_asset_refs("asset:312") == [312]
        assert extract_asset_refs("asset:1234") == [1234]

    def test_position_independent(self):
        """**任何位置都算引用** —— 本任务的承重口径。

        这条测试存在的意义是**堵死"给提取加上下文判断"这条改法**：
        有人觉得 `xasset:12` / `src=asset:12` 不是真引用，于是给正则加
        「前面必须是行首/空白/引号」的前置条件 —— 上一行 `test_no_prefix_bleed`
        与本用例都绿，但删除保护已经在漏报了。所以下面每一形态都必须抽出 id。
        """
        cases = {
            "json 值": '{"img": "asset:12"}',
            "json 裸值": '{"img": asset:12}',
            "html 无引号属性": "<img src=asset:12>",
            "html 单引号属性": "<img src='asset:12'>",
            "紧贴前缀词": "xasset:12",
            "查询串": "/p/a.png?ref=asset:12",
            "模板语法内": "{{ asset:12 }}",
            "jinja 变量里": "${vars.a}asset:12",
            "行中间": "前面有字 asset:12 后面也有字",
            "逗号后": "a,asset:12,b",
            "括号内": "f(asset:12)",
        }
        for label, body in cases.items():
            assert extract_asset_refs(body) == [12], label

    def test_lowercase_only(self):
        """只有小写 `asset:` 才是引用。

        与 `parse_asset_ref` 同口径：任务 8/9 保存 asset 格式模板时
        `Asset:12` 会被 400 拒掉，所以它永远不可能是一条合法引用。
        若这里改成大小写不敏感，删除保护会拦下一些永远不会被解析成引用的文本。
        """
        assert extract_asset_refs("Asset:12") == []
        assert extract_asset_refs("ASSET:12") == []
        assert extract_asset_refs("aSSet:12") == []

    def test_zero_and_leading_zero_rejected(self):
        """资源 id 从 1 开始：0 与 007 不是合法 id。"""
        assert extract_asset_refs("asset:0") == []
        assert extract_asset_refs("asset:01") == []
        assert extract_asset_refs("asset:007") == []
        assert extract_asset_refs("asset:0 asset:10") == [10]

    def test_non_numeric_rejected(self):
        assert extract_asset_refs("这是一段说明：asset:不是数字") == []
        assert extract_asset_refs("asset:") == []
        assert extract_asset_refs("asset:-1") == []
        assert extract_asset_refs("asset:+1") == []
        assert extract_asset_refs("asset: 12") == []
        assert extract_asset_refs("data:image/png;base64,AAA") == []

    def test_interpolation_is_not_static(self):
        """v1 不支持插值引用（§2-D12）：`asset:${...}` 不计入 asset_refs。

        这条**不是**靠什么"跳过插值片段"的额外判断成立的 —— 正则要求
        `asset:` 后面紧跟 `[1-9]`，`$` 直接让它整个匹配不上。写一个恒真的
        `${` 守卫再声称"因此插值被排除"就是假保证（简报里那条守卫的切片
        长度是 1 字符，`"${"` 永远不可能落在里面，它是个恒假判断）。
        """
        assert extract_asset_refs("asset:${vars.global.avatar_id}") == []
        assert extract_asset_refs("asset:${vars.a}") == []
        assert extract_asset_refs("asset:${") == []

    def test_interpolation_wrapper_around_literal_still_counts(self):
        """`${asset:12}`（字面量被 `${}` 包着）**仍然算引用**。

        这不是 bug 而是"任何位置都算"口径的直接推论：`${asset:12}` 不是
        本项目的插值形态（插值一律是 `${vars.*}`），它就是一串普通文本里
        出现了 `asset:12`。真要在这里开例外，就得开始判断"这个 `${` 是不是
        插值" —— 而那正是漏报口子的起点。保守多拦的代价只是用户改掉
        一段本来就没用的文本。
        """
        assert extract_asset_refs("${asset:12}") == [12]

    def test_empty_and_none(self):
        assert extract_asset_refs("") == []
        assert extract_asset_refs(None) == []

    def test_plain_json_untouched(self):
        assert extract_asset_refs('{"a": 1, "b": "x"}') == []
        assert extract_asset_refs("<html><body>hi</body></html>") == []

    def test_returns_python_ints(self):
        """必须是 Python int 而不是字符串：asset_refs 要能直接 int 化并参与
        JSON_CONTAINS 数值比对（字符串 "12" 会被 JSON_CONTAINS 当 JSON 串，
        与 `[12]` 不匹配 —— 那是「引用存在却删得掉」的静默失效）。"""
        out = extract_asset_refs("asset:12 asset:345")
        assert out == [12, 345]
        assert all(type(i) is int for i in out)

    def test_overlong_digit_run_is_not_a_reference(self):
        """**超出 INT 上界的数字串不是引用** —— 且**绝不抛异常**。

        这条钉的是两个合起来的不变量：**判成「不是引用」**（语义）+
        **不抛**（可用性）。它替换掉原先那条 `test_huge_id_does_not_crash`
        —— 那条断言 20 位串抽出 `[99999999999999999999]`，等于**把缺陷钉成了
        期望行为**，必须翻掉。

        ⚠️ 判据是**值** ≤ `2**31-1`，不是「位数 ≤10」：2147483648 是 10 位
        但已越界，9999999999 也是 10 位。`Asset.id` 是
        `Column(Integer)`（`models/asset.py:36`，`simmock_schema.sql:432`
        同为 INT），所以 `int_max` 才是真上界；位数上限只负责让超长串
        不进 `int()`。

        ⚠️ 判据的来源是**独立**的：`2**31-1` 来自 MySQL INT 列宽，**不是**从
        被测模块 import 一个常量再拿它和自己比；这里用字面量写死并另外断言
        那个真值，让判据可被独立复核。曾用 19 位（BIGINT 语义）—— 那会把
        11~19 位本不该存在的串也算引用，方向是过拦而非漏拦；对齐列宽的判据
        更贴近事实、边界用例也更好读。

        ⚠️「不抛」这一半为什么是承重的：本函数被 ORM 的 `set` 事件调用
        （`models/example.py` 末尾注册），那条路径**不在任何 try/except 里**。
        Python 3.11+ 对十进制串转 int 有 4300 位上限（CVV-2020 缓解项，
        `sys.set_int_max_str_digits`），无界的 `int()` 遇到 5000 位抛
        `ValueError: Exceeds the limit (4300 digits)` → 全局兜底 → **HTTP 500**。
        也就是说：一个 5KB 的 body 就能让任何人拿到一个服务器错误。
        """
        int_max = 2**31 - 1                       # 2147483647，判据的独立来源
        assert int_max == 2147483647
        int_max_digits = len(str(int_max))       # 10
        assert int_max_digits == 10
        assert len(str(10**10)) == 11
        assert str(int_max + 1) == "2147483648"   # 10 位，但已越 INT 值上界

        # 区间上限仍算引用
        assert extract_asset_refs("asset:2147483647") == [2147483647]
        # 10 位但越值上界 → 不是引用
        assert extract_asset_refs("asset:2147483648") == []
        assert extract_asset_refs("asset:" + "9" * 10) == []
        # 11 位（位数越界）不是引用
        assert extract_asset_refs("asset:" + "9" * 11) == []
        assert extract_asset_refs("asset:" + "1" + "0" * 10) == []
        # 5000 位：不抛（见上面那条 docstring），且什么也不产出
        assert extract_asset_refs("asset:" + "9" * 5000) == []
        assert extract_asset_refs("asset:" + "1" + "0" * 4999) == []

    def test_ordinary_ids_behaviour_unchanged(self):
        """1 位 / 2 位 / 10 位内的正常 id **行为不得改变**（别把合法的也砍了）。

        上界收紧最危险的退化是**误伤合法引用** —— 那会让删除保护漏拦，
        后果比过拦严重得多（漏拦 = 删掉正在被引用的资源，用户接口当场坏）。
        所以这里把 1 / 2 / 10 位最大合法值各钉一遍，并逐条写出期望值而不是
        从别处算。

        变异点：把量词收紧成 `\\d{0,0}`（只允许 1 位）→ 2 位与 10 位立刻红。
        """
        assert extract_asset_refs("asset:1") == [1]
        assert extract_asset_refs("asset:9") == [9]
        assert extract_asset_refs("asset:12") == [12]
        assert extract_asset_refs("asset:99") == [99]
        assert extract_asset_refs("asset:2147483647") == [2147483647]
        # 10 位但越值上界：不得被抽出（否则删除保护会为不存在的资源误拦）
        assert extract_asset_refs("asset:2147483648") == []
        # 多引用共存时，一个越界串不得把整条 body 的判定带偏
        assert extract_asset_refs(f"asset:1 asset:{'9' * 5000} asset:2") == [1, 2]
        assert extract_asset_refs(f"asset:{'9' * 5000} asset:12") == [12]

# ---------------------------------------------------------------------------
# 纯函数：parse_asset_ref
# ---------------------------------------------------------------------------


class TestParseAssetRef:
    def test_ok(self):
        assert parse_asset_ref("asset:12") == 12

    def test_whitespace_around_ok(self):
        """前后空白（含尾随换行）都容忍：文本域里手输一个换行不该被拒。"""
        assert parse_asset_ref("  asset:12  ") == 12
        assert parse_asset_ref("\tasset:12\n") == 12
        assert parse_asset_ref("asset:12\n") == 12

    def test_whitespace_set_matches_frontend_contract(self):
        r"""前端 assetLibrary.ts 的 ASSET_SPACE_CLASS 镜像本模块的 Python `\s`。

        两边集合不同（JS trim 认 U+FEFF、不认 U+0085，Python 相反）曾导致
        `asset:7\uFEFF` 在编辑器里全绿，而 /mock 每次受控 500
        （2026-11-17 三轮审计 P1-1）。前端 asset-library.test.mts 钉同一张表；
        这里若改 `\s` 或收紧字符类，对应那条会一起红。
        """
        for ch in ("\t", "\n", "\x0b", "\x0c", "\r", "\x1c", "\x1d", "\x1e", "\x1f",
                   " ", "\x85", "\xa0", "\u1680", "\u2000", "\u200a",
                   "\u2028", "\u2029", "\u202f", "\u205f", "\u3000"):
            assert parse_asset_ref(f"{ch}asset:12{ch}") == 12, repr(ch)
        for ch in ("\ufeff", "\u200b"):
            with pytest.raises(ValueError):
                parse_asset_ref(f"asset:12{ch}")

    def test_rejects_non_reference(self):
        for bad in ("asset:", "asset:abc", "asset:0", "asset:-1", "asset:1.5",
                    "data:image/png;base64,AAA", "asset:12  asset:13", "", "  ",
                    "Asset:12", "asset:12x", "prefix asset:12"):
            with pytest.raises(ValueError):
                parse_asset_ref(bad)

    def test_rejects_none(self):
        with pytest.raises(ValueError):
            parse_asset_ref(None)

    def test_error_message_is_the_spec_copy(self):
        """文案必须是规格 §9 逐字的那句（任务 8/9 直接复用本函数的 ValueError）。"""
        assert ASSET_REF_ERROR_MSG == "资源格式下模板应为 asset:<资源ID>"
        with pytest.raises(ValueError) as ei:
            parse_asset_ref("nope")
        assert str(ei.value) == ASSET_REF_ERROR_MSG

    def test_overlong_digit_run_raises_the_spec_copy_not_a_python_error(self):
        """超长数字串 → 抛**规格 §9 那句**，绝不是 CPython 的内部消息。

        ⚠️ 这是本组最容易漏的一层。`parse_asset_ref` 的 `ValueError` 是**有
        契约**的：`mock.py:1138` 与 `assets.py:832` 都用 `except ValueError`
        接住它、把 `str(e)` 直接当用户文案回显。所以内部异常一旦同型地冒充
        它，CPython 的实现细节就会直接出现在响应里 ——
        实测（限长之前）：`asset:` + 5000 位让 `/raw` 返回
        「Exceeds the limit (4300 digits) for integer string conversion: value
        has 5000 digits; use sys.set_int_max_str_digits() …」。

        所以这条断言的是**消息逐字相等**，不是「抛了 ValueError」：
        `pytest.raises(ValueError)` 在上面那个缺陷下**照样是绿的**。
        """
        with pytest.raises(ValueError) as ei:
            parse_asset_ref("asset:" + "9" * 5000)
        assert str(ei.value) == ASSET_REF_ERROR_MSG
        # 同款：11 位（越界一位）
        with pytest.raises(ValueError) as ei2:
            parse_asset_ref("asset:" + "9" * 11)
        assert str(ei2.value) == ASSET_REF_ERROR_MSG
        # 任何 Python/CPython 内部措辞都不许出现
        for needle in ("Exceeds the limit", "int_str_digits", "ValueError",
                       "Traceback", "digit"):
            assert needle not in str(ei.value), needle

    def test_unicode_decimal_digits_are_not_refs(self):
        r"""资源 ID 只认 ASCII 数字。

        Python 的 ``\d`` 默认匹配 Unicode Nd（如阿拉伯-印度数字 ٢），而前端
        JS 的 ``\d`` 只匹配 ASCII；同一份 ``asset:1٢`` 会被后端的 ``int()``
        读成 12、前端却判非法。两端必须同一判据，否则卡片显示「无效」的引用
        能在保存时被后端收下。这里同时钉住提取与严格解析两条路径。
        """
        for body in ("asset:1\u0662", "asset:12\u0663"):
            with pytest.raises(ValueError) as ei:
                parse_asset_ref(body)
            assert str(ei.value) == ASSET_REF_ERROR_MSG
            assert extract_asset_refs(body) == []

    def test_boundary_digits_still_parse(self):
        """上界必须是数值 2**31-1，而不是「位数 ≤10」。

        10 位数字里 2147483648..9999999999 仍超出 INT；只按位数放行
        会让它们落库后永远解析不到（challenger P3-1）。
        """
        assert parse_asset_ref("asset:2147483647") == 2**31 - 1
        for bad in (
            "asset:2147483648",             # 10 位但越界一位
            "asset:" + "9" * 10,            # 10 位远越界
            "asset:" + "9" * 11,            # 位数越界
            "asset:1" + "0" * 10,
        ):
            with pytest.raises(ValueError) as ei:
                parse_asset_ref(bad)
            assert str(ei.value) == ASSET_REF_ERROR_MSG


# ---------------------------------------------------------------------------
# 两条纯函数之间的一致性（任务 8/9 复用同一份解析的前提）
# ---------------------------------------------------------------------------


class TestParseImpliesExtract:
    @pytest.mark.parametrize("aid", [1, 9, 10, 12, 345, 2 ** 31 - 1])
    def test_parse_ok_implies_extracted(self, aid):
        """**方向性不变量**：能被 `parse_asset_ref` 认下的 body，
        `extract_asset_refs` 必须恰好抽出那一个 id。

        反向不成立是设计使然（extract 是全串扫描，parse 是整串严格解析）。
        若这条红了，意味着删除保护会漏掉一条合法引用 —— 用户删掉资源后
        那个模板就指向了不存在的 id。
        """
        body = f"asset:{aid}"
        assert parse_asset_ref(body) == aid
        assert extract_asset_refs(body) == [aid]

    def test_parse_ok_on_padded_body_still_extracted(self):
        body = "  asset:12\n"
        assert parse_asset_ref(body) == 12
        assert extract_asset_refs(body) == [12]

    @pytest.mark.parametrize("n_digits,parse_ok", [
        (1, True), (2, True), (9, True), (10, False),
        (11, False), (12, False), (5000, False),
    ])
    def test_both_functions_agree_on_digit_length(self, n_digits, parse_ok):
        """**两条正则必须给出相同判定**（只修一条不够，这是本轮的核心不变量）。

        `_REF_RE`（宽松，`extract_asset_refs` 用）与 `_STRICT_RE`（整串严格，
        `parse_asset_ref` 用）是两份**独立**的 pattern —— 没有共同常量、
        没有共享的构造函数，所以「同时改了」这件事本身需要被验。
        位数上界只加在一条上的话，那条不炸、另一条照旧抛 ValueError。

        10 位全 9 越过了 INT 上界，两条都必须判「不是引用」；10 位内的
        合法值另见 `test_both_functions_agree_on_int_max`。

        为什么这条不变量承重（不只是「顺手对齐」）：删除保护（extract）漏一个
        超长串 → 用户删得掉正在被引用的资源；严格解析（parse）多认一个 →
        一条根本不是引用的 body 被当引用写进 `asset_refs`、并让删除被无故
        拦下。方向相反，所以两条都得对。
        """
        body = "asset:" + "9" * n_digits
        if parse_ok:
            assert parse_asset_ref(body) == int("9" * n_digits)
            assert extract_asset_refs(body) == [int("9" * n_digits)]
        else:
            with pytest.raises(ValueError) as ei:
                parse_asset_ref(body)
            assert str(ei.value) == ASSET_REF_ERROR_MSG
            assert extract_asset_refs(body) == []

    @pytest.mark.parametrize("aid,ok", [
        (2 ** 31 - 2, True), (2 ** 31 - 1, True),
        (2 ** 31, False), (9_999_999_999, False),
    ])
    def test_both_functions_agree_on_int_max(self, aid, ok):
        """数值上界也必须两条路径同口径，而不只是位数。

        parse 接受的值必须被 extract 看见（删除保护不能漏），parse 拒绝的
        值 extract 也不能抽出来（否则会为不存在的资源拦删除）。
        """
        body = f"asset:{aid}"
        if ok:
            assert parse_asset_ref(body) == aid
            assert extract_asset_refs(body) == [aid]
        else:
            with pytest.raises(ValueError) as ei:
                parse_asset_ref(body)
            assert str(ei.value) == ASSET_REF_ERROR_MSG
            assert extract_asset_refs(body) == []


# ---------------------------------------------------------------------------
# 派生列同步：ORM 事件兜住全部写路径
# ---------------------------------------------------------------------------


class TestDerivedColumnSync:
    def test_listener_count_is_exactly_one_in_a_clean_process(self):
        """**在 models 尚未加载的干净进程里**装一次，监听器必须恰好 1 个。

        这条是「幂等闸门在重入时失效」那个 bug 的判别式，**必须开子进程** ——
        本进程里 `app.models.example` 早被 conftest 导入了，重入路径根本走不到。

        走到的顺序：import 本模块（本模块**故意**不在模块级 import models，
        所以此刻 models 未加载）→ 调 `install()` → `install()` 内部那句
        `from app.models.example import ApiExample` 触发
        `models/example.py` 末尾的 `_install_refs()` **重入**本函数。
        单靠 `_installed` 闸门时，此刻它还是 False，内层完整装一遍、外层回来
        再装一遍 ⇒ 实测 2 个。

        测「重复调用 install」**测不出这个 bug**：那正是外层已经置过位的顺序
        （我第一版就是这么写的，绿得毫无意义）。
        """
        code = (
            "import sys\n"
            "assert 'app.models.example' not in sys.modules, '前提不成立'\n"
            "from app.services.asset_refs import install_asset_refs_listener\n"
            "install_asset_refs_listener()\n"
            "install_asset_refs_listener()\n"
            "from app.models.example import ApiExample\n"
            "n = len(list(ApiExample.response_body.dispatch.set))\n"
            "print('LISTENERS', n)\n"
            "assert n == 1, '监听器叠成了 %d 个' % n\n"
            "ex = ApiExample(api_id=1, response_body='asset:12')\n"
            "assert ex.asset_refs == [12], ex.asset_refs\n"
        )
        env = dict(os.environ)
        env["PYTHONPATH"] = str(Path(__file__).resolve().parent.parent)
        env.setdefault("SIMMOCK_JWT_SECRET", "x" * 32)
        p = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(Path(__file__).resolve().parent.parent),
            capture_output=True, text=True, env=env,
        )
        assert p.returncode == 0, f"stdout={p.stdout}\nstderr={p.stderr}"
        assert "LISTENERS 1" in p.stdout, p.stdout

    def test_listener_installed_once_is_idempotent(self):
        """重复调 install 不叠监听器（models 已加载的常规顺序）。

        与上面那条互补：那条覆盖「重入」，这条覆盖「重复调用」。
        单靠一个哨兵都会漏 —— 只用 `_installed` 漏重入，只用 `_installing`
        漏重复调用。两条都要。

        断言的是**监听器条数**，不是「派生结果对不对」（结果两种情况都一样，
        那样断言恒绿）。
        """
        install_asset_refs_listener()
        install_asset_refs_listener()
        install_asset_refs_listener()
        listeners = ApiExample.response_body.dispatch.set
        assert len(listeners) == 1, f"监听器叠成了 {len(listeners)} 个"

    def test_constructor_kwargs_derive(self):
        """`ApiExample(response_body=...)` 就地派生 —— 构造器赋值同样触发 set 事件。"""
        ex = ApiExample(api_id=1, response_body='{"a":"asset:12"}')
        assert ex.asset_refs == [12]

    def test_assignment_derive(self):
        ex = ApiExample(api_id=1)
        ex.response_body = "asset:345"
        assert ex.asset_refs == [345]

    def test_clears_when_ref_disappears(self):
        """改 body 去掉引用后派生列必须**清空**，不是残留。

        残留会让「解除引用后可删」这条永远不成立，且症状极难查：
        用户明明改掉了模板，删资源还是被拦。
        """
        ex = ApiExample(api_id=1, response_body="asset:12")
        assert ex.asset_refs == [12]
        ex.response_body = '{"ok": true}'
        assert ex.asset_refs is None
        ex.response_body = None
        assert ex.asset_refs is None

    def test_dirty_derived_column_not_repaired_on_load(self):
        """手工改脏的派生列，在读的时候**保持脏值**（不重算）。

        这条只验「读路径不重算」这一件事。**不能**反过来断言「加载后
        asset_refs 变成 extract 的结果」—— 那恰恰是要禁止的读路径重算。
        上一版把这两件事混在一句里，名字叫「读时不算」，实际验的是
        「手工改派生列不会被自动修回」。
        """
        ex = ApiExample(api_id=1, response_body="asset:12")
        assert ex.asset_refs == [12]
        ex.asset_refs = None          # 手工改脏
        assert ex.asset_refs is None  # 读/赋值都不修
        assert ex.response_body == "asset:12"


class TestReadPathDoesNotRescan:
    """**读路径零开销**（规格 §6 关心的运行时成本）：下面 5 类读操作
    **都不得**触发 extract。

    上一轮这条**零覆盖**：当时的用例断言「脏值不被修回」，而那个断言在
    「把监听器整个清空」时也成立，所以那个变异照样绿。这里改成**直接数
    extract 的调用次数**，判别式换成了对的那一种。

    ⚠️ **上一版的注释写着「属性访问、refresh、flush」，函数体里后两者一个都
    没做** —— 又是一次「宣称宽于做到」（注释说验了、实际没验）。这版把三样
    真的做起来：函数体覆盖的读操作与类 docstring 列的**逐条对应**。
    """

    def test_read_does_not_call_extract(self, monkeypatch):
        """SELECT / refresh / 属性访问 —— 三种读都不调 extract。

        前三个断言逐条对应 docstring 里的清单。**不写「大概不会调」这种总括
        断言**：一个断言挂掉时能立刻知道是哪条读路径被破坏了。
        """
        import app.services.asset_refs as mod

        calls: list[str] = []
        real = mod.extract_asset_refs

        def counting(body):
            calls.append(body)
            return real(body)

        monkeypatch.setattr(mod, "extract_asset_refs", counting)
        row = ApiExample(api_id=1, response_body="asset:12")
        calls.clear()
        # 构造已完成；下面这些全是「读」
        _ = row.response_body                     # 读 1：实例属性访问
        _ = row.asset_refs
        ApiExample.__mapper__                      # 读 2：类级属性访问
        assert calls == [], f"读路径调了 extract {len(calls)} 次：{calls}"

    async def test_db_reads_do_not_call_extract(self, session, monkeypatch):
        """SELECT / refresh / refresh(指定列) / 改无关字段后 commit —— 四种。

        这四条是「读路径」里唯一可能真的碰到大列（MEDIUMTEXT 的
        `response_body`）的操作，也是规格 §6 真正关心的运行时成本。
        **逐条清空计数再断言**，让失败时能指出是哪一步引入了 extract 调用。
        """
        import app.services.asset_refs as mod

        p = await _project(session)
        a = await _api(session, p, "/x")
        ex = ApiExample(api_id=a.id, name="r", response_body="asset:12")
        session.add(ex)
        await session.commit()

        calls: list[str] = []
        real = mod.extract_asset_refs

        def counting(body):
            calls.append(body)
            return real(body)

        monkeypatch.setattr(mod, "extract_asset_refs", counting)
        try:
            calls.clear()
            # ⚠️ **必须先 expunge**：同一 session 里刚 commit 过的对象还在
            # identity map 里，SELECT 会直接返回那个对象、**根本不连库**，
            # 于是「SELECT 不触发 load 事件」这条恒成立 —— 把监听器挂到
            # `load` 上也照样绿（实测：这条测试抓不住那个变异）。
            session.expunge_all()
            loaded = (await session.execute(
                select(ApiExample).where(ApiExample.id == ex.id))).scalar_one()
            assert calls == [], f"SELECT 载入调了 extract：{calls}"

            calls.clear()
            await session.refresh(loaded)
            assert calls == [], f"refresh() 调了 extract：{calls}"

            calls.clear()
            await session.refresh(loaded, ["asset_refs"])
            assert calls == [], f"refresh(attribute_names) 调了 extract：{calls}"

            calls.clear()
            loaded.name = "改名了"          # 与 body 无关的字段
            await session.commit()
            await session.refresh(loaded)
            assert calls == [], f"改无关字段 + commit 调了 extract：{calls}"
            assert loaded.asset_refs == [12]   # 派生列没被读路径改动
        finally:
            monkeypatch.setattr(mod, "extract_asset_refs", real)

    def test_listener_actually_calls_extract_on_write(self, monkeypatch):
        """反向对照：写路径**确实**调 extract。

        没有这条，上面那条「读路径不调 extract」有个更廉价的假绿方式 ——
        把监听器整个摘掉，两条都绿。这条保证监听器是在的，于是
        「读路径 0 次」才是「区分出来了」而不是「压根没在工作」。
        """
        import app.services.asset_refs as mod

        calls: list[str] = []
        real = mod.extract_asset_refs

        def counting(body):
            calls.append(body)
            return real(body)

        monkeypatch.setattr(mod, "extract_asset_refs", counting)
        ex = ApiExample(api_id=1)
        ex.response_body = "asset:77"
        assert calls == ["asset:77"], calls


class TestSyncBypassTripwires:
    """⚠️ **这组断言只覆盖源码的字面形态，不是绕过路径的完整防线。**

    事件只覆盖 ORM 属性赋值。下列写法**都不会**触发（已逐条实测）：

    | 绕过形态 | 本组能抓住吗 |
    |---|---|
    | `update(ApiExample).values(response_body=…)` | ✅ 能 |
    | `update(ApiExample).values(**fields)`（字段来自 dict 变量） | ❌ |
    | `session.query(ApiExample).update({ApiExample.response_body: …})` | ❌ |
    | `session.bulk_update_mappings(ApiExample, [{...}])` | ❌ |
    | `text("UPDATE simmock_api_examples SET response_body=…")` | ❌ |
    | `insert(ApiExample)` / `ApiExample.__table__.insert()` | ❌ |

    真正的防线是 `TestAllWritePathsDeriveInDb`（逐条走真实写入路径后查库）
    与 `services.asset_refs.find_unreconciled_examples()`（自检）。
    本组只是顺带拦一下最常见的几种写法。
    """

    APP_DIR = Path(__file__).resolve().parent.parent / "app"

    def test_no_literal_bulk_write_of_response_body(self):
        """扫四种**字面**形态：`.values(...response_body` /
        `.update({...: response_body` / `bulk_update_mappings(ApiExample` /
        core `insert(ApiExample`。

        扫 `routers/` + `services/` + `models/`，跳过 `asset_refs.py` 自身 ——
        那里这些串出现在**模块 docstring 逐条列举绕过形态**的那几行里，
        扫全目录会被自己的文档判红（第一版踩过这个）。
        """
        pats = {
            "values(response_body": r"\.values\([^)]*response_body",
            "query().update(dict)": r"\.update\(\s*\{[^}]*response_body",
            "bulk_update_mappings": r"bulk_update_mappings\(\s*ApiExample",
            "core insert": r"\binsert\(\s*ApiExample\b",
        }
        offenders = []
        for sub in ("routers", "services", "models"):
            for p in (self.APP_DIR / sub).rglob("*.py"):
                if p.name == "asset_refs.py":
                    continue
                src = p.read_text(encoding="utf-8")
                for label, pat in pats.items():
                    for m in re.finditer(pat, src, re.S):
                        offenders.append(
                            f"{p.relative_to(self.APP_DIR)} [{label}]: "
                            f"{src[max(0, m.start() - 40):m.end() + 40]!r}"
                        )
        assert offenders == [], offenders

    def test_no_raw_sql_mentioning_the_refs_table(self):
        """裸 SQL 里同时出现 `simmock_api_examples` 与 `response_body` /
        `asset_refs` 的段落也要盯一眼（core 那几条字面断言完全看不见它们）。

        命中不一定是问题（可能有正当的只读统计），所以这条断言清单为空，
        将来真出现时人工审阅决定要不要加白名单。
        """
        offenders = []
        for sub in ("routers", "services", "models"):
            for p in (self.APP_DIR / sub).rglob("*.py"):
                src = p.read_text(encoding="utf-8")
                for m in re.finditer(r"simmock_api_examples", src):
                    seg = src[max(0, m.start() - 200):m.start() + 200]
                    if "response_body" not in seg and "asset_refs" not in seg:
                        continue
                    # 跳过「文档里列举绕过形态」的那几段
                    if "绕过" in seg or "裸 SQL" in seg:
                        continue
                    offenders.append(
                        f"{p.relative_to(self.APP_DIR)}: {seg.strip()[:120]!r}"
                    )
        assert offenders == [], offenders

    def test_snapshot_fields_exclude_asset_refs(self):
        """派生列不进快照（规格 §3.2）：进快照会让回滚把**过期的**引用写回去，
        而 body 是新版本 —— 引用数与实际引用错位，删除保护立刻失准。"""
        assert "asset_refs" not in SNAPSHOT_FIELDS


# ---------------------------------------------------------------------------
# 反查：referencing_examples / ref_counts
# ---------------------------------------------------------------------------


class TestReferencingExamples:
    async def test_finds_and_names(self, session):
        p = await _project(session)
        a1 = await _api(session, p, "/orders")
        a2 = await _api(session, p, "/users")
        asset = await _asset(session, p, "logo")
        body = f'asset:{asset.id}'
        session.add(ApiExample(api_id=a1.id, name="引用图", response_body=body))
        session.add(ApiExample(
            api_id=a2.id, name="头像", response_body=f'{{"a":"{body}"}}'))
        session.add(ApiExample(api_id=a1.id, name="无关", response_body='{"ok":1}'))
        await session.commit()

        hits = await referencing_examples(session, p.id, asset.id)
        assert len(hits) == 2
        got = {(h["api_path"], h["name"]) for h in hits}
        assert got == {("/orders", "引用图"), ("/users", "头像")}
        assert all("id" in h for h in hits)

    async def test_deterministic_order(self, session):
        """返回顺序必须是 `(Api.id, example.id)` 升序，与插入顺序无关。

        ⚠️ **不能只断言「两次调用结果相同」** —— 那样即使没有 ORDER BY 也必然绿
        （同一条 SQL 连跑两次，MySQL 给的是同一个执行计划、同一个顺序）。
        那是恒真断言。这里刻意**逆序插入**：无序时 MySQL 按物理/主键序返回
        （p2, p1, p0），有序时按 api.id 升序（p0, p1, p2）—— 两者不同，
        去掉 ORDER BY 立刻红。
        """
        p = await _project(session)
        apis = [await _api(session, p, f"/p{i}") for i in range(3)]
        asset = await _asset(session, p, "logo")
        for a in reversed(apis):                      # 逆序插入
            session.add(
                ApiExample(api_id=a.id, name=f"ex{a.id}",
                           response_body=f"asset:{asset.id}")
            )
        await session.commit()
        got = [h["api_path"] for h in await referencing_examples(session, p.id, asset.id)]
        assert got == ["/p0", "/p1", "/p2"], got
        # 再钉一次：同名模板在不同 API 下也按 api.id 排，不被 example id 带偏
        p2 = await _project(session, "refp2")
        for i, a in enumerate(apis):
            session.add(
                ApiExample(api_id=a.id, name="同名",
                           response_body=f"asset:{asset.id}")
            )
        await session.commit()
        hits2 = await referencing_examples(session, p.id, asset.id)
        got2 = [(h["api_path"], h["id"]) for h in hits2]
        assert [x[0] for x in got2] == ["/p0"] * 2 + ["/p1"] * 2 + ["/p2"] * 2, got2
        assert p2.id != p.id

    async def test_blank_name_falls_back(self, session):
        """脏数据（name 为空串）不能让点名文案塌成「/orders · 」。

        name 列是 NOT NULL，所以脏值只能是空串（老导入/裸 SQL 改库能造出来）。
        模板列的 name 有 min_length=1，正常路径写不进空串 —— 这条守的是
        「万一有了」而不是「现在就有」。
        """
        p = await _project(session)
        a = await _api(session, p, "/x")
        asset = await _asset(session, p, "logo")
        ex = ApiExample(api_id=a.id, name="tmp", response_body=f"asset:{asset.id}")
        session.add(ex)
        await session.commit()
        # 绕开 ORM 写脏 name（绕开属性监听，正好也验证脏值不会被自动修回）
        await session.execute(
            text("UPDATE simmock_api_examples SET name='' WHERE id=:i"), {"i": ex.id}
        )
        hits = await referencing_examples(session, p.id, asset.id)
        assert [h["name"] for h in hits] == ["默认响应"]

    async def test_other_project_not_leaked(self, session):
        """别的项目的模板引用了本项目的资源 id 时：本项目的删除**不被拦**，
        且返回值里不含别的项目的任何信息（不能变成存在性探测口）。"""
        p1 = await _project(session, "refp1")
        p2 = await _project(session, "refp2")
        a2 = await _api(session, p2, "/secret")
        asset1 = await _asset(session, p1, "logo")
        session.add(ApiExample(api_id=a2.id, name="别的项目", response_body=f"asset:{asset1.id}"))
        await session.commit()
        assert await referencing_examples(session, p1.id, asset1.id) == []
        assert len(await referencing_examples(session, p2.id, asset1.id)) == 1

    async def test_ref_counts(self, session):
        p = await _project(session)
        a = await _api(session, p, "/x")
        one = await _asset(session, p, "one")
        two = await _asset(session, p, "two")
        both = f"asset:{one.id} asset:{two.id}"
        session.add(ApiExample(api_id=a.id, name="e1", response_body=both))
        session.add(ApiExample(api_id=a.id, name="e2", response_body=f"asset:{one.id}"))
        await session.commit()
        counts = await ref_counts(session, p.id, [one.id, two.id, 999999])
        assert counts == {one.id: 2, two.id: 1, 999999: 0}
        assert await ref_counts(session, p.id, []) == {}

    async def test_ref_counts_survives_dirty_json(self, session):
        """脏 asset_refs（嵌套数组）不让列表接口 500，且**与删除判定一致**。

        `JSON_CONTAINS` 是**递归**匹配的：`[[12]]` 也算「含 12」。旧实现
        （拉回行、在 Python 里数顶层元素）会因为 `i in wanted`（wanted 是 set）
        撞 `TypeError: unhashable type: 'list'` → 500；就算不撞，它也会把这行
        算成 0，而 `referencing_examples` 算成 1 —— 列表说「0 处引用」却删不掉，
        自相矛盾。

        现在 `ref_counts` 直接用同一个 `JSON_CONTAINS` 谓词做聚合，两个出口对
        任何数据（含脏数据）给同一答案：这里断言 1，并显式比对两者条数相等。
        """
        p = await _project(session)
        a = await _api(session, p, "/x")
        one = await _asset(session, p, "one")
        session.add(ApiExample(api_id=a.id, name="脏", response_body="x"))
        await session.commit()
        await session.execute(
            text("UPDATE simmock_api_examples SET asset_refs='[[1],[2]]' "
                 "WHERE api_id=:a"), {"a": a.id}
        )
        counts = await ref_counts(session, p.id, [one.id])
        assert counts == {one.id: 1}, counts
        # **一致性不变量**：同一个 id，删除判定认几处，列表就必须显示几处
        assert len(await referencing_examples(session, p.id, one.id)) == counts[one.id]


# ---------------------------------------------------------------------------
# 删除保护（端到端）
# ---------------------------------------------------------------------------


_ASSETS = "/api/v1/projects/{pid}/assets"


async def _create_asset(c: AsyncClient, pid: int, name: str) -> int:
    r = await c.post(
        _ASSETS.format(pid=pid) + "/url",
        headers=_bearer("alice"),
        json={"name": name, "url": "http://x/a.png"},
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _make_example(c: AsyncClient, api_id: int, name: str, body: str) -> int:
    r = await c.post(
        f"/api/v1/apis/{api_id}/examples",
        headers=_bearer("alice"),
        json={"name": name, "response_format": "json", "response_body": body},
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


class TestDeleteProtection:
    async def test_referenced_asset_400_and_names_each(self, session):
        p = await _project(session)
        a1 = await _api(session, p, "/orders")
        a2 = await _api(session, p, "/users")
        async with _client() as c:
            aid = await _create_asset(c, p.id, "logo")
            await _make_example(c, a1.id, "引用图", f"asset:{aid}")
            await _make_example(c, a2.id, "头像", f'{{"img":"asset:{aid}"}}')
            r = await c.delete(_ASSETS.format(pid=p.id) + f"/{aid}",
                               headers=_bearer("alice"))
        assert r.status_code == 400, r.text
        detail = r.json()["message"]
        assert "/orders" in detail and "引用图" in detail
        assert "/users" in detail and "头像" in detail
        # 真没删掉
        assert (await session.execute(
            select(Asset).where(Asset.id == aid))).scalar_one_or_none() is not None

    async def test_unreferenced_asset_204(self, session):
        p = await _project(session)
        async with _client() as c:
            aid = await _create_asset(c, p.id, "solo")
            r = await c.delete(_ASSETS.format(pid=p.id) + f"/{aid}",
                               headers=_bearer("alice"))
        assert r.status_code == 204, r.text

    async def test_ok_after_unreferencing_via_update(self, session):
        p = await _project(session)
        a = await _api(session, p, "/x")
        async with _client() as c:
            aid = await _create_asset(c, p.id, "u2")
            eid = await _make_example(c, a.id, "r", f"asset:{aid}")
            u = await c.put(f"/api/v1/examples/{eid}", headers=_bearer("alice"),
                            json={"response_body": "asset:999999"})
            assert u.status_code == 200, u.text
            r = await c.delete(_ASSETS.format(pid=p.id) + f"/{aid}",
                               headers=_bearer("alice"))
        assert r.status_code == 204, r.text

    async def test_ok_after_unreferencing_via_example_delete(self, session):
        """解除引用的另一条路：把模板删掉。删模板后资源必须可删。"""
        p = await _project(session)
        a = await _api(session, p, "/x")
        async with _client() as c:
            aid = await _create_asset(c, p.id, "u3")
            eid = await _make_example(c, a.id, "r", f"asset:{aid}")
            d = await c.delete(f"/api/v1/examples/{eid}", headers=_bearer("alice"))
            assert d.status_code == 204, d.text
            r = await c.delete(_ASSETS.format(pid=p.id) + f"/{aid}",
                               headers=_bearer("alice"))
        assert r.status_code == 204, r.text

    async def test_no_id_prefix_bleed_at_sql_layer(self, session):
        """**SQL 层的前缀串扰**：`asset_refs` 里存的是 JSON 数组，
        用 `LIKE '%1%'` 反查会让 `[312]` / `[1234]` 命中 —— 删 #1 时误报
        #312 在用它。这条在纯函数层测不到（纯函数是对的，坏在查询层）。
        """
        p = await _project(session)
        a = await _api(session, p, "/x")
        one = await _asset(session, p, "a1", aid=1)
        twelve = await _asset(session, p, "a12", aid=12)
        session.add(ApiExample(api_id=a.id, name="只用12", response_body="asset:12"))
        await session.commit()

        assert await referencing_examples(session, p.id, one.id) == []
        assert [h["name"] for h in await referencing_examples(session, p.id, twelve.id)] == ["只用12"]
        async with _client() as c:
            r = await c.delete(_ASSETS.format(pid=p.id) + f"/{one.id}",
                               headers=_bearer("alice"))
            assert r.status_code == 204, r.text   # #1 没被引用 → 删得掉

    async def test_rollback_re_derives_and_blocks_again(self, session):
        """**回滚必须重推派生列**：回滚把 body 恢复成带引用的旧版本后，
        删除必须重新被拦。这条绿了才说明回滚路径没漏（回滚是最容易漏的一处）。
        """
        p = await _project(session)
        a = await _api(session, p, "/x")
        async with _client() as c:
            aid = await _create_asset(c, p.id, "rb")
            eid = await _make_example(c, a.id, "带引用", f"asset:{aid}")
            u = await c.put(f"/api/v1/examples/{eid}", headers=_bearer("alice"),
                            json={"response_body": '{"ok":true}'})
            assert u.status_code == 200, u.text
            # v1 = 带引用的初始版本，v2 = 改掉引用后的版本
            r = await c.post(f"/api/v1/examples/{eid}/versions/1/rollback",
                             headers=_bearer("alice"))
            assert r.status_code == 200, r.text
            assert r.json()["response_body"] == f"asset:{aid}"
            d = await c.delete(_ASSETS.format(pid=p.id) + f"/{aid}",
                               headers=_bearer("alice"))
            assert d.status_code == 400, d.text
            assert "带引用" in d.json()["message"]

    async def test_clone_and_api_clone_derive(self, session):
        """**复制路径也必须派生**：模板 clone 与接口 clone 都会带一份新 body，
        漏派生就会造出"库里明明在引用、删资源却没人拦"的行。

        条数是 4 而不是 3：`clone_api` 复制的是**源 API 下的全部 example**，
        而此时源 API 已经有 2 个（源 + 它的克隆），所以是 1 + 1 + 2。
        这里刻意不做「逐个名字算一遍」的推导 —— 复制份数是别处的实现细节，
        钉死它会让复制逻辑的正常改动也变成测试要改的红。
        """
        p = await _project(session)
        a = await _api(session, p, "/x")
        async with _client() as c:
            aid = await _create_asset(c, p.id, "cl")
            eid = await _make_example(c, a.id, "源", f"asset:{aid}")
            cl = await c.post(f"/api/v1/examples/{eid}/clone", headers=_bearer("alice"))
            assert cl.status_code == 201, cl.text
            api_cl = await c.post(f"/api/v1/apis/{a.id}/clone", headers=_bearer("alice"))
            assert api_cl.status_code in (200, 201), api_cl.text
            hits = await referencing_examples(session, p.id, aid)
            # 源 1 个 + example clone 1 个 + api clone 复制当时存在的 2 个 = 4
            assert len(hits) == 4, [h["name"] for h in hits]
            assert all(h["name"].startswith("源") for h in hits), hits
            d = await c.delete(_ASSETS.format(pid=p.id) + f"/{aid}",
                               headers=_bearer("alice"))
            assert d.status_code == 400, d.text

    async def test_message_caps_named_but_reports_total(self, session):
        """>10 处时只点名前 10 条，但**总数必须是真实总数**（用户要知道
        还剩多少要改），不能只说 10。"""
        p = await _project(session)
        a = await _api(session, p, "/x")
        async with _client() as c:
            aid = await _create_asset(c, p.id, "many")
            for i in range(12):
                await _make_example(c, a.id, f"ex{i:02d}", f"asset:{aid}")
            d = await c.delete(_ASSETS.format(pid=p.id) + f"/{aid}",
                               headers=_bearer("alice"))
        assert d.status_code == 400, d.text
        detail = d.json()["message"]
        assert "12" in detail
        assert "ex00" in detail and "ex09" in detail
        assert "ex10" not in detail and "ex11" not in detail


# ---------------------------------------------------------------------------
# 列表引用数（规格 §7）
# ---------------------------------------------------------------------------


class TestListRefCount:
    async def test_ref_count_present_and_correct(self, session):
        p = await _project(session)
        a = await _api(session, p, "/x")
        async with _client() as c:
            one = await _create_asset(c, p.id, "one")
            two = await _create_asset(c, p.id, "two")
            await _make_example(c, a.id, "e1", f"asset:{one}")
            await _make_example(c, a.id, "e2", f"asset:{one} asset:{two}")
            r = await c.get(_ASSETS.format(pid=p.id), headers=_bearer("alice"))
        assert r.status_code == 200, r.text
        items = {it["id"]: it for it in r.json()["items"]}
        assert items[one]["ref_count"] == 2
        assert items[two]["ref_count"] == 1

    async def test_zero_and_paged_ids(self, session):
        """没被引用的资源 ref_count=0；当前页之外的 id 也要算得对
        （否则「第 2 页的资源全是 0」这种假数据会误导用户）。"""
        p = await _project(session)
        a = await _api(session, p, "/x")
        async with _client() as c:
            solo = await _create_asset(c, p.id, "solo")
            referenced = None
            for i in range(25):                     # referenced 落在第 2 页
                aid = await _create_asset(c, p.id, f"f{i:02d}")
                referenced = referenced or aid
            await _make_example(c, a.id, "e", f"asset:{referenced}")
            p1 = await c.get(_ASSETS.format(pid=p.id), headers=_bearer("alice"))
            assert p1.json()["total"] == 26
            assert all(it["ref_count"] == 0 for it in p1.json()["items"])
            p2 = await c.get(_ASSETS.format(pid=p.id) + "?page=2",
                             headers=_bearer("alice"))
            got = {it["id"]: it["ref_count"] for it in p2.json()["items"]}
            assert got.get(referenced) == 1
            assert got.get(solo, 0) == 0

    async def test_single_asset_endpoints_have_no_ref_count(self, session):
        """单条返回（建/改/URL 建）**不给** ref_count —— 逐个端点验，不抽样。

        给了就等于宣称「这个 0 是数出来的」，而实际上那三条路径都没查过引用数。
        前端一渲染就是假信息（「0 处引用」→ 用户以为能删，点了却 400）。
        列表项是唯一数过的地方（`AssetListItem.ref_count` 是必填，漏填在
        pydantic 层就炸）。

        顺带钉住「建/改返回的 id 与库里一致」—— 保护这条用例不被别的改动
        悄悄挪到「建完就返回」的时机上。
        """
        p = await _project(session)
        a = await _api(session, p, "/x")
        async with _client() as c:
            url_asset = await c.post(
                _ASSETS.format(pid=p.id) + "/url",
                headers=_bearer("alice"),
                json={"name": "urlshape", "url": "http://x/a.png"},
            )
            assert url_asset.status_code == 201, url_asset.text
            assert "ref_count" not in url_asset.json(), url_asset.json()

            aid = await _create_asset(c, p.id, "single")
            await _make_example(c, a.id, "e", f"asset:{aid}")
            u = await c.put(_ASSETS.format(pid=p.id) + f"/{aid}",
                            headers=_bearer("alice"), json={"delivery": "inline"})
        assert u.status_code == 200, u.text
        assert "ref_count" not in u.json(), u.json()

    async def test_asset_read_schema_has_no_ref_count(self, session):
        """schema 层也守着：单条返回用的 `AssetRead` 里没有 ref_count 字段。

        端到端用例验的是「响应 JSON 里没有这个键」；但如果有人把 ref_count
        加到 `AssetRead` 上再让单条端点不填它，端到端照样绿（值是默认值），
        而前端拿到的是「0 处引用」的假信息。这条从类型层堵。
        """
        assert "ref_count" not in AssetRead.model_fields
        assert "ref_count" in AssetListItem.model_fields
        assert AssetListItem.model_fields["ref_count"].is_required()
