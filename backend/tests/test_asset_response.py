"""资源（asset）格式响应的 body 解析（规格 §6）。

⚠️ 2026-10-09：内联 base64 的「图片」格式已下线，本文件原来 124 个 **test item**
里的 110 个随它一起删除（下面清单里的单位是 pytest 的 test item，不是 `yes()`
调用次数 —— 这两个在参数化时会分叉，写清单时按 item 数）（`TestParseImageBody` / `TestInlineLimitBoundary` /
`TestRuntimeGate` / `TestBase64Tolerance` / `TestSniffRejection` /
`TestDimensions` / `TestDeclaredMime` / `TestImageResponseShape` /
`TestNonAsciiPayload` / `TestWhitespacePaddingBypass` /
`TestInlinePayloadLen` / `TestWhitespaceStripping` /
`TestDataUriParamTolerance` / `TestSaveTimeGate` /
`TestUpdateEffectiveFormatGate`）。删的是「被删功能的正面测试」，
不是「为了让别的测试通过而放宽断言」—— 保留下来的每一条都在断言**现行**行为。

留下这 14 条的理由：它们守的是**资源引用解析**这条唯一还活着的路径，且其中
`TestNoDuplicatedRefParsing` 是**结构守卫**，守「不许在本模块私抄一份
`asset:` 正则」—— 下线 base64 后本模块瘦到 40 行，正是结构最容易腐化的时候。

断言清单（`pytest --collect-only` 实测 **14** 条；改动时一起改，别让清单漂移 ——
这个文件历史上漂过三次，见 git log）：
`TestParseRedirectBody` 9 · `TestSharedWithAssetRefs` 2 ·
`TestNoDuplicatedRefParsing` 3

⚠️ 跨形态用例断到**消息文本**而不是只断「抛错」：本文件多条用例的拒绝路径
不同、结果同是 ValueError，只断 raises 会让「判据比它要防的更窄」而不自知。
"""

from __future__ import annotations

import pytest

from app.services.asset_response import parse_redirect_body

# 规格 §9 逐字文案，**独立字面量**（不是 import 常量）——见 TestSharedWithAssetRefs
# 里「拿常量比自己比是恒真」的教训：这条必须能挡住「常量被改」。
_SPEC_ASSET_REF_MSG = "资源格式下模板应为 asset:<资源ID>"


class TestParseRedirectBody:
    def test_ok(self):
        r = parse_redirect_body("asset:12")
        assert r.asset_id == 12

    def test_bad(self):
        with pytest.raises(ValueError) as e:
            parse_redirect_body('{"a":1}')
        assert str(e.value) == _SPEC_ASSET_REF_MSG

    def test_interpolation_rejected(self):
        """v1 不支持插值引用，明确拒绝而不是静默。"""
        with pytest.raises(ValueError):
            parse_redirect_body("asset:${vars.global.avatar_id}")

    def test_trailing_text_rejected(self):
        """`asset:12 后面还有字` 拒：asset 格式的 body 只能是**整串**一个引用。

        这条守的是「整串」而不是「包含」：若把严格解析换成任务 7 的
        `extract_asset_refs`，本例会抽出 [12] 然后放行。
        """
        with pytest.raises(ValueError) as e:
            parse_redirect_body("asset:12 后面还有字")
        assert str(e.value) == _SPEC_ASSET_REF_MSG

    def test_two_refs_rejected(self):
        with pytest.raises(ValueError) as e:
            parse_redirect_body("asset:1 asset:2")
        assert str(e.value) == _SPEC_ASSET_REF_MSG

    def test_zero_and_leading_zero_rejected(self):
        """资源 id 自增从 1 开始：`asset:0` / `asset:007` 不是合法引用。"""
        for body in ("asset:0", "asset:007"):
            with pytest.raises(ValueError) as e:
                parse_redirect_body(body)
            assert str(e.value) == _SPEC_ASSET_REF_MSG

    def test_surrounding_whitespace_ok(self):
        assert parse_redirect_body("  asset:7\n").asset_id == 7

    def test_none_and_empty_rejected(self):
        for body in (None, "", "   "):
            with pytest.raises(ValueError) as e:
                parse_redirect_body(body)
            assert str(e.value) == _SPEC_ASSET_REF_MSG

    def test_uppercase_prefix_rejected(self):
        """提取只认小写 `asset:`（与任务 7 的派生列同口径），大写不是引用。"""
        with pytest.raises(ValueError) as e:
            parse_redirect_body("ASSET:12")
        assert str(e.value) == _SPEC_ASSET_REF_MSG


class TestSharedWithAssetRefs:
    """规格 §6 硬性要求：运行时与预览端点**共用同一份**解析。

    这条守的不是「代码重复没发生」（那是 review 的事），而是
    「严格解析与提取用的是同一个正则口径」——把 `parse_redirect_body`
    改成自己写一份 `int(body[6:])`，下面两条会红。
    """

    def test_error_message_constant_is_the_one_from_asset_refs(self):
        with pytest.raises(ValueError) as e:
            parse_redirect_body("nope")
        assert str(e.value) == _SPEC_ASSET_REF_MSG

    def test_accepts_exactly_what_extractor_extracts(self):
        """`parse` 接受 ⊆ `extract` 抽出的 id：对每个合法 body 都成立。"""
        from app.services.asset_refs import extract_asset_refs

        for body in ("asset:1", "asset:12", " asset:9 ", "asset:100000"):
            assert parse_redirect_body(body).asset_id in extract_asset_refs(body)


class TestNoDuplicatedRefParsing:
    """规格 §6「不允许两处各写一遍解析」—— 这条**结构守卫**才真的守得住。

    ⚠️ 上一版这里只有两条**行为**测试，声称守「共用同一份解析」，其实守不住：
    把 `parse_redirect_body` 换成**行为完全等价**的本地实现（同一句正则 +
    从 `asset_refs` 取同一个消息常量），69 条全绿（变异 P3 实测）。
    原因是 `test_error_message_constant_is_the_one_from_asset_refs` 拿
    `ASSET_REF_ERROR_MSG` 去比一个**同文字符串** —— 那在恒真意义上是
    「自己和自己比」，它只能挡**不同**文案，挡不住复制粘贴的**相同**文案。

    「能守住行为的测试守不住代码分叉」，所以这里换成扫源码形状。
    **判据要比它要防的东西更宽**，所以扫**两条互补**的判据而不是一条：
    单扫「有没有本地正则」会被「换个不叫正则的写法」绕过，
    单扫「有没有 import」会被「import 了但没真用」绕过。两条同时成立才算守住。

    ⚠️ 这是**结构**断言，天然有它的天花板：它守的是「不要出现第二份正则 /
    不要放弃复用」，守不住「复用的对象是不是对的」。后者由上面的行为测试负责。
    两层缺一不可 —— 这也是本文件里「结构断言」与「行为断言」分工的样板。

    ### 曾有一条 `test_both_ref_modules_still_agree_on_the_regex_source`，已删

    它想用「本模块代码里不出现 `asset:` 字面量」当**最宽**的判据，实现方式是
    `tokenize` 过滤掉 `COMMENT` 与 `STRING` token 再扫剩下的。
    **它恒真，而且 docstring 里的核心声称是假的**：复审实测四种变体 ——
    私抄一份 `re.compile(r"\\A\\s*asset:…")` → **pass**（声称「复制粘贴也会被抓住」
    不成立）；只有 `f"asset:{1}"` 那一种形态会 FAIL。

    根因值得记住：**正则字面量本身就是 STRING token**，
    「过滤 STRING 以剔除注释与 docstring」会把它一起剔掉 ——
    **想剔除注释，结果把目标也剔了。** 这与「过滤 COMMENT 却漏掉 docstring」
    是同一种「净化手段本身把判据削没了」的错。
    真正抓住私抄正则的是上面第 1 条（`ast` 扫 `re.compile` 的实参）：
    它看 AST 节点、不过滤 token，所以正则字面量对它可见。
    名字也不诚实 —— 它叫 `both_ref_modules_still_agree` 却从头到尾没跟
    `asset_refs` 比对过任何东西。**删掉比修更诚实。**
    """

    @staticmethod
    def _mod_source() -> str:
        import inspect

        import app.services.asset_response as mod

        return inspect.getsource(mod)

    def test_module_does_not_define_its_own_asset_ref_regex(self):
        """本模块**不得**自己定义匹配 `asset:` 的正则（唯一真源是 asset_refs）。"""
        import ast
        import re as _re

        tree = ast.parse(self._mod_source())
        local_re_names: set[str] = set()
        offenders: list[str] = []
        for node in ast.walk(tree):
            # 1) re.compile(...) 的结果赋给了模块级/局部变量
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
                fn = node.value.func
                fname = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "")
                if fname == "compile":
                    for t in node.targets:
                        if isinstance(t, ast.Name):
                            local_re_names.add(t.id)
            # 2) 直接内联的正则字面量（没有中间变量的 re.match(r"…") 之类）
            if isinstance(node, ast.Call):
                for arg in list(node.args) + [k.value for k in node.keywords]:
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                        if "asset:" in arg.value and _re.search(r"asset:", arg.value):
                            offenders.append(arg.value)
        # 只在**真的匹配 asset:** 且是本模块自定义的编译结果上报
        for name in local_re_names:
            for node in ast.walk(tree):
                if (isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)
                        and any(isinstance(t, ast.Name) and t.id == name for t in node.targets)):
                    fn = node.value.func
                    fname = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "")
                    if fname == "compile":
                        for arg in list(node.value.args) + [k.value for k in node.value.keywords]:
                            if (isinstance(arg, ast.Constant) and isinstance(arg.value, str)
                                    and "asset:" in arg.value):
                                offenders.append(arg.value)
        assert not offenders, (
            "asset_response.py 里出现了自己写的 asset: 正则 —— 应复用 "
            f"asset_refs.parse_asset_ref：{offenders}"
        )

    def test_module_imports_parse_asset_ref_from_asset_refs(self):
        """必须**真的 import** `parse_asset_ref`（而不是自己写）。"""
        import app.services.asset_response as mod

        assert mod.parse_asset_ref is not None
        from app.services.asset_refs import parse_asset_ref

        assert mod.parse_asset_ref is parse_asset_ref, (
            "asset_response.parse_asset_ref 不是 asset_refs.parse_asset_ref 本身"
        )

    def test_parse_redirect_body_calls_the_imported_symbol(self):
        """判据二：`parse_redirect_body` 的函数体里**真的调用**了那个符号。

        「import 了但没真用」是 import 断言守不住的形态，所以再扫一次调用。
        """
        import ast
        import inspect

        import app.services.asset_response as mod

        tree = ast.parse(inspect.getsource(mod.parse_redirect_body))
        called = {
            (n.func.id if isinstance(n.func, ast.Name)
             else n.func.attr if isinstance(n.func, ast.Attribute) else "")
            for n in ast.walk(tree) if isinstance(n, ast.Call)
        }
        assert "parse_asset_ref" in called, (
            f"parse_redirect_body 的函数体里没有调用 parse_asset_ref()，实际调用：{called}"
        )
