"""capture_rules.regex 扩展：子串捕获 + ReDoS 静态体检。

安全背景（实测，非理论）：CPython 的 re 对 ``(a+)+$`` 配 ``"a"*100 + "!"``
超过 20 秒未返回 —— 101 个字符就够挂死一个 worker 线程。
``re2`` 未安装（ModuleNotFoundError），所以静态体检是唯一的第一道防线。

本文件**绝不实际执行**危险正则 —— 只测「是否被拒绝」。拒绝发生在跑之前，
所以测试本身是安全的。真的去跑 `(a+)+$` 会把 pytest 进程挂死。
"""

import re

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from app.errors import AppError
from app.main import app
from app.models.project import Project
from app.models.user import User
from app.security import create_access_token, hash_password
from app.services.regex_guard import RegexRejected, ensure_safe_regex
from app.services.step_runner import capture_values


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


def _client():
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def _seed(session, code: str = "rgxdemo", username: str = "alice"):
    u = User(username=username, password_hash=hash_password("p"), is_admin=True)
    session.add(u)
    await session.commit()
    await session.refresh(u)
    p = Project(code=code, name=code, owner_id=u.id)
    session.add(p)
    await session.commit()
    await session.refresh(p)
    return u, p


# ---- ReDoS 静态体检：只测拒绝，不测执行 ----

@pytest.mark.parametrize("pattern", [
    r"(a+)+$",
    r"(a*)*",
    r"(a|a)+",
    r"([a-z]+)*x",
    r"a{2000,}",
    # ---- 有界重复嵌套：2026-09-29 审计的漏网区（关键 1）----
    # 旧文本判据只看到 "+"，看不到 {} 里的量词语义。实测：
    #   (a{1,10})+$   11 字符过体检 → 26 字符值耗时 4.247s
    #   (a{0,100})+$  12 字符过体检 → 31 字符值 >8s 未返回
    # 端到端后果是持久化 DoS：正则存进 capture_rules，在事件循环里同步跑。
    r"(a{1,10})+$",
    r"(a{0,100})+$",
    r"^(a{1,3})+$",
    r"(\d{1,9})+",
    r"(?:a+)+",
    r"(x+)*",
])
def test_redos_patterns_rejected(pattern):
    """嵌套量词与大界重复必须被拒绝。"""
    with pytest.raises(RegexRejected):
        ensure_safe_regex(pattern)


@pytest.mark.parametrize("pattern", [
    # 审计点名「不许误伤」的 5 条 —— 过度保守会把功能做成摆设
    r"Bearer\s+([\w\-\.=]+)",
    r"\d{1,500}",
    r"[A-Za-z_][A-Za-z0-9_]*",
    r"^Bearer\s+(\S+)$",
    r"eyJ[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+",
    # 其余常见写法一并钉住
    r"a(\d)",
    r"a\d",
    r"(?:abc)+",              # 非捕获组下的 +，子树里没有量词
    r"a{2,3}b{4,5}",          # 两个并列的有界重复，互不嵌套
    r"(\d+)-(\d+)",           # 两个并列的 +，互不嵌套
    r"[a-z]+@[a-z]+\.[a-z]{2,}",
    r"\(\s*(\d{4})\s*\)",
    r"(?P<y>\d{4})-\d{2}",    # 命名捕获组
    r"^(.*),(.*)$",           # 贪婪 .* 配捕获组（. 不是量词）
    r"\w+@\w+\.\w+",
    r"(?i)abc+",              # 内联标志
    r"\s*",
    # 有界嵌套必须放行：抠 IP 段是「从字段值里抠出一段」的核心形态之一。
    # 审计发现纯 AST 判据把它连带拒绝了（{1,3} 里有 {3}），等于把功能砍一半，
    # 所以加了「全部有界且重复次数乘积 ≤ MAX_NESTED_PRODUCT」的例外。
    r"^(?:\d{1,3}\.){3}\d{1,3}$",
    r"(?:\d{1,3}\.){3}\d{1,3}",
    r"([0-9]{1,3}\.){3}[0-9]{1,3}",
    r"(\w{1,64})@(\w{1,64})\.com",
    r"([a-z]{2,8})@",
    # (a{1,2}){1,2} 此前被列为「必须拒绝」，实测是**误判**：
    # 乘积只有 2×2=4 个候选分支，对 n=10..800 的输入实测耗时 <0.0001s。
    # 它与 (a{0,100})+$（实测 >8s）的区别正是「有界且乘积小」——
    # 所以按新例外放行。把它钉在这里，避免有人以为有界嵌套一律拒绝。
    r"(a{1,2}){1,2}",
])
def test_normal_patterns_allowed(pattern):
    """正常正则不得被误伤 —— 过度保守会把功能做成摆设。"""
    ensure_safe_regex(pattern)  # 不抛即通过


@pytest.mark.parametrize("pattern", [
    # 有界嵌套的例外有**乘积预算**，不是无条件的放行口：
    # {1,1000}×{1,1000} = 10^6 个候选分支，一次匹配就能拖垮事件循环。
    r"(a{1,1000}){1,1000}",
    r"(a{1000,2000}){1000,}",
])
def test_bounded_nested_product_budget_enforced(pattern):
    with pytest.raises(RegexRejected):
        ensure_safe_regex(pattern)


def test_bounded_exception_did_not_open_unbounded():
    """加了有界例外之后，无界形态一个都不能漏（逐条钉住，不实际执行）。"""
    for p in (r"(a+)+$", r"(a*)*", r"(a+)*", r"([a-z]+)*x", r"(a{0,100})+$",
              r"(a{1,10})+$"):
        with pytest.raises(RegexRejected):
            ensure_safe_regex(p)


@pytest.mark.parametrize("pattern", [r"(", r"[unclosed", r"a)(", r"*"])
def test_invalid_syntax_reports_illegal_not_dangerous(pattern):
    """非法 ≠ 危险（**运行期**这一层）。

    体检不负责判语法（那是 ``re.compile`` 的活），但**绝不能**把语法错误
    说成「有嵌套量词，请简化」—— 那会把用户引到完全错误的方向，去简化一个
    其实没写错的正则。解析失败必须安全返回 False，交给下一分支。

    这条守的是 ``capture_values`` / ``test_jsonpath`` 的运行期兜底（存量脏数据
    还会走到）；**持久化入口**（CaptureRule）两道都过，见
    ``test_uncompilable_rejected_at_schema_layer``。两者不是同一层，不要合并。
    """
    from app.errors import AppError
    from app.services.step_runner import apply_capture_regex

    ensure_safe_regex(pattern)          # 体检不抛 —— 语法错误不是它的判据
    with pytest.raises(AppError) as e:
        apply_capture_regex(["x"], pattern, "v")
    assert "正则非法" in str(e.value), f"实际：{e.value}"
    assert "量词" not in str(e.value)


def test_regex_too_long_rejected():
    with pytest.raises(RegexRejected):
        ensure_safe_regex("a" * 9000)


# ---- 可编译性：schema 层第二道检查（2026-09-29 任务 12 · I-1）----

# 终审实测枚举的 8 个形态：全部**过 ensure_safe_regex**，全部 **re.compile 失败**。
# 保留这份清单是为了「判别力」：其中任何一个被 ensure_safe_regex 改拒了，
# test_guarded_alone_lets_these_through 的断言就会红 —— 那正是我们要防的
# 「只加 ReDoS 体检就以为完事」的回归。
UNCOMPILABLE = [
    r"[unclosed",
    r"(",
    r"a)(",       # unbalanced parenthesis
    r"a{2,1}",    # min repeat greater than max repeat
    r"*abc",      # nothing to repeat
    r"a**",       # multiple repeat
    r"(?P<n>a)(?P<n>b)",   # 重复组名（合法写法里的命名组不能被误伤，见 LEGAL）
    r"\p{Alpha}+",         # bad escape
]


def test_guarded_alone_lets_these_through():
    """**判别力锚点**：这些模式只过 ReDoS 体检 —— 所以「只加体检」拦不住。

    少了它，上面的 schema 层用例即使全绿，也可能是因为体检被改严了
    （而不是因为补了可编译性检查），那就证明不了任何事。
    """
    for p in UNCOMPILABLE:
        ensure_safe_regex(p)  # 不抛即通过
        with pytest.raises(re.error):
            re.compile(p)     # 但编译必然失败


@pytest.mark.parametrize("pattern", UNCOMPILABLE)
def test_uncompilable_rejected_at_schema_layer(pattern):
    """编译不了的正则在 **schema 层**就被拒 —— 在任何写入发生之前。

    为什么这条是承重的：草稿试运行是 ``execute_operation``（**已 commit**）
    之后才 ``capture_values``。只查 ReDoS 时，坏正则在写操作路径上是
    「第一次 200 计数 → 第二次 400 正则非法，而库里已经多了一行」。
    用户心智是「试运行 = 不落库」，看到 400 会再点一次 —— 那就是第二次写入。
    """
    from app.schemas.bank import CaptureRule

    with pytest.raises(ValidationError):
        CaptureRule(var="tok", path="$.data.token", regex=pattern)


@pytest.mark.parametrize("pattern", [
    r"Bearer\s+([\w\-\.=]+)",
    r"(?P<jwt>[\w\-\.=]+)",         # 命名组本身合法
    r"(?P<y>\d{4})-\d{2}",
    r"^(?:\d{1,3}\.){3}\d{1,3}$",
    r"[a-z]+@[a-z]+\.[a-z]{2,}",
    r"(?i)abc+",
    r"\s*",
    # 组名含下划线 / 数字（`(?P<n>a)(?P<n>b)` 被拒的依据是**重复**，不是名字形态）
    r"(?P<a_1>x)(?P<b_2>y)",
])
def test_legal_regexes_survive_schema_check(pattern):
    """合法写法一个都不能被新检查误伤 —— 尤其命名组。

    重复组名是 ``re.compile`` 层的错误，与「用了命名组」无关。
    """
    from app.schemas.bank import CaptureRule

    assert CaptureRule(var="v", path="$.t", regex=pattern).regex == pattern


def test_schema_reason_is_chinese_and_has_no_engine_text():
    """拒绝原因要能直接展示给用户：vendor-neutral，不许漏 re 引擎英文原文。"""
    from app.schemas.bank import CaptureRule

    for bad in (r"[unclosed", r"a{2,1}", r"(?P<n>a)(?P<n>b)", r"\p{Alpha}+"):
        with pytest.raises(ValidationError) as e:
            CaptureRule(var="v", path="$.t", regex=bad)
        msg = str(e.value)
        assert "语法有误" in msg, f"实际：{msg}"
        for leaked in ("unterminated", "nothing to repeat", "min repeat",
                       "multiple repeat", "redefinition", "bad escape",
                       "re.error", "position"):
            assert leaked not in msg, f"泄漏了引擎原文 {leaked!r}：{msg}"


def test_schema_deep_nesting_is_rejected_not_500():
    """括号套 500 层：schema 层 ``re.compile`` 抛的是 RecursionError，不是 re.error。

    不兜住就是 500 逃逸（规格 §8）。运行期那条见
    ``test_deeply_nested_groups_do_not_become_500``。
    """
    from app.schemas.bank import CaptureRule

    with pytest.raises(ValidationError) as e:
        CaptureRule(var="v", path="$.t", regex="(" * 500 + "a" + ")" * 500)
    assert "嵌套层数过深" in str(e.value), f"实际：{e.value}"


def test_reject_reason_is_chinese_and_no_engine_text_directly():
    """``ensure_compilable_regex`` 直接调用时（不经 pydantic）同样 vendor-neutral。"""
    from app.services.regex_guard import ensure_compilable_regex

    with pytest.raises(RegexRejected) as e:
        ensure_compilable_regex(r"[unclosed")
    assert "语法有误" in e.value.reason
    assert "unterminated" not in e.value.reason
    # 给出位置（数字，可操作），不给引擎话术
    assert "1 个字符" in e.value.reason


def test_none_and_empty_regex_still_accepted():
    """存量兼容：不填 / 显式 None 都必须逐字不变（新检查不得碰这条路径）。"""
    from app.schemas.bank import CaptureRule

    assert CaptureRule(var="v", path="$.t").regex is None
    assert CaptureRule(var="v", path="$.t", regex=None).regex is None


def test_brace_repeat_under_quantifier_is_caught_by_ast_not_text():
    """判据必须是 AST，不是文本正则。

    旧文本判据 ``\\([^()]*[+*][^()]*\\)\\s*[+*]`` 在 ``(a{0,100})+`` 上匹配不到
    量词语义（``{0,100}`` 对它只是普通字符序列）—— 这正是审计实测的绕过。
    本用例把 AST 判据临时关掉，**证明**文本判据确实漏，然后证明 AST 抓住了。
    """
    from app.services import regex_guard as rg

    saved = rg._SRE_PARSER
    try:
        rg._SRE_PARSER = None            # 模拟老解释器（解析器不可用）的回落路径
        ensure_safe_regex(r"(a{0,100})+$")   # 文本判据漏网 —— 这就是绕过
    finally:
        rg._SRE_PARSER = saved
    with pytest.raises(RegexRejected) as e:
        ensure_safe_regex(r"(a{0,100})+$")
    assert "量词" in e.value.reason


def test_deeply_nested_groups_do_not_become_500():
    """括号套 500 层（约 1000 字符，**在 8000 长度上限之内**）会让
    ``re.compile`` 自己抛 RecursionError —— 它不是 re.error，会一路逃成 500。
    体检必须干净返回，执行层必须把这条也变成 400（规格 §8「不出现 500 逃逸」）。"""
    from app.errors import AppError
    from app.services.step_runner import apply_capture_regex

    deep = "(" * 500 + "a" + ")" * 500
    with pytest.raises(AppError) as e:
        apply_capture_regex(["x"], deep, "v")
    assert "嵌套层数" in str(e.value), f"实际：{e.value}"


def test_reject_reason_is_chinese():
    """拒绝原因要能直接展示给用户，不许出现英文异常类名。"""
    with pytest.raises(RegexRejected) as e:
        ensure_safe_regex(r"(a+)+$")
    assert "量词" in e.value.reason
    assert "re.error" not in e.value.reason
    assert "_parser" not in e.value.reason
    # 私有 API 的存在绝不能漏进给用户看的文案
    assert "SubPattern" not in e.value.reason
    assert "MAX_REPEAT" not in e.value.reason


# ---- capture_values 正则分支 ----

def test_capture_without_regex_unchanged():
    """存量行为：path 命中 1 个取该值。"""
    out = capture_values({"a": {"b": 1}}, [{"var": "x", "path": "$.a.b"}])
    assert out == {"x": 1}


def test_capture_regex_extracts_substring():
    """核心场景：token 字段里抠出 JWT 本体（连前缀一起去掉）。"""
    out = capture_values(
        {"token": "Bearer eyJhbGciOiJIUzI1NiJ9.a7f.xQ"},
        [{"var": "jwt", "path": "$.token", "regex": r"Bearer\s+([\w\-\.=]+)"}],
    )
    assert out == {"jwt": "eyJhbGciOiJIUzI1NiJ9.a7f.xQ"}


def test_capture_regex_no_group_takes_whole_match():
    """无捕获组时取整个匹配。"""
    out = capture_values(
        {"t": "id=42;"}, [{"var": "v", "path": "$.t", "regex": r"\d+"}]
    )
    assert out == {"v": "42"}


def test_capture_regex_no_match_is_none():
    """0 命中 → None，与现有 JSONPath 未命中口径一致。"""
    out = capture_values(
        {"t": "abc"}, [{"var": "v", "path": "$.t", "regex": r"\d+"}]
    )
    assert out == {"v": None}


def test_capture_regex_multiple_matches_becomes_list():
    """多命中返回列表 —— 与现有 JSONPath 多命中口径一致。"""
    out = capture_values(
        {"ids": ["a1", "a2"]},
        [{"var": "v", "path": "$.ids[*]", "regex": r"a(\d)"}],
    )
    assert out == {"v": ["1", "2"]}


def test_capture_regex_on_non_string_is_400():
    """数字配正则必须明确 400，不静默跳过。"""
    with pytest.raises(AppError) as e:
        capture_values({"n": 5}, [{"var": "v", "path": "$.n", "regex": r"\d+"}])
    msg = str(e.value)
    assert "正则只能作用于字符串" in msg
    # 类型必须中文化，不许出现 Python 类名
    assert "int" not in msg and "数字" in msg


def test_capture_invalid_regex_names_the_var():
    with pytest.raises(AppError) as e:
        capture_values({"t": "x"}, [{"var": "myvar", "path": "$.t", "regex": "("}])
    msg = str(e.value)
    assert "myvar" in msg
    assert len(msg) < 200, "异常信息过长会倾倒堆栈"


def test_capture_redos_regex_rejected_before_running():
    """危险正则在**跑之前**就被拒 —— 绝不能先执行再判断。"""
    with pytest.raises(AppError) as e:
        capture_values(
            {"t": "a" * 30 + "!"}, [{"var": "v", "path": "$.t", "regex": r"(a+)+$"}]
        )
    assert "量词" in str(e.value)


def test_capture_regex_too_long_value_is_400():
    """长度兜底：值太长直接拒，不去跑正则。报字符数（8000），不报 KB ——
    8000 整除 1024 得 7，说「7KB」会让用户以为阈值是 7168。"""
    with pytest.raises(AppError) as e:
        capture_values(
            {"t": "a" * 20000}, [{"var": "v", "path": "$.t", "regex": r"a+"}]
        )
    assert "8000" in str(e.value)


def test_backward_compat_no_regex_key():
    """存量数据无 regex 键时行为逐字不变。"""
    out = capture_values({"rows": [{"id": 7}]}, [{"var": "i", "path": "$.rows[0].id"}])
    assert out == {"i": 7}


def test_backward_compat_explicit_none_regex():
    out = capture_values({"a": 1}, [{"var": "v", "path": "$.a", "regex": None}])
    assert out == {"v": 1}


# ---- test_jsonpath 接口的 regex 支持（变量行「测试」按钮） ----

@pytest.mark.asyncio
async def test_jsonpath_test_with_regex(session):
    _, p = await _seed(session)
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-jsonpath-test",
            json={"sample": '{"token": "Bearer abc.def"}',
                  "path": "$.token", "regex": r"Bearer\s+(\S+)"},
            headers=_bearer("alice"))
    assert r.status_code == 200, r.text
    assert r.json()["values"] == ["abc.def"]


@pytest.mark.asyncio
async def test_jsonpath_test_regex_rejected_by_guard(session):
    """静态体检在接口层同样生效，且文案不含英文异常类名。"""
    _, p = await _seed(session)
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-jsonpath-test",
            json={"sample": '{"a": "aaaaaaaaaaaaaaaaaaaaaaaaaaaa!"}',
                  "path": "$.a", "regex": "(a+)+$"},
            headers=_bearer("alice"))
    assert r.status_code == 400, r.text
    assert "嵌套量词" in r.text
    # 前缀必须是面向用户的 label，不许出现语境错位的内部表述
    assert "capture_rules" not in r.text
    assert "测试" in r.text


@pytest.mark.asyncio
async def test_jsonpath_test_bad_regex_names_test_not_capture_rules(session):
    """编译非法：前缀是「测试」，且不含 capture_rules。"""
    _, p = await _seed(session)
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-jsonpath-test",
            json={"sample": '{"t": "x"}', "path": "$.t", "regex": "[unclosed"},
            headers=_bearer("alice"))
    assert r.status_code == 400, r.text
    assert "正则非法" in r.text  # 钉住走的是「编译失败」这条分支
    assert "测试" in r.text
    assert "capture_rules" not in r.text
    assert len(r.text) < 2000, "错误响应过长会倾倒堆栈"


@pytest.mark.asyncio
async def test_jsonpath_test_regex_on_non_string(session):
    """正则作用于非字符串命中：400，前缀是「测试」，类型中文化。"""
    _, p = await _seed(session)
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-jsonpath-test",
            json={"sample": '{"n": 5}', "path": "$.n", "regex": r"\d+"},
            headers=_bearer("alice"))
    assert r.status_code == 400, r.text
    assert "正则只能作用于字符串" in r.text
    assert "数字" in r.text and "int" not in r.text
    assert "capture_rules" not in r.text


@pytest.mark.asyncio
async def test_jsonpath_test_without_regex_unchanged(session):
    """不传 regex 时行为逐字不变（响应形状仍只有 values）。"""
    _, p = await _seed(session)
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-jsonpath-test",
            json={"sample": '{"token": "Bearer abc.def"}', "path": "$.token"},
            headers=_bearer("alice"))
    assert r.status_code == 200, r.text
    assert r.json() == {"values": ["Bearer abc.def"]}
