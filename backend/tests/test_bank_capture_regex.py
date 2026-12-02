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
from app.services.step_runner import (
    capture_values, missing_literal, missing_literal_hint, pattern_literals,
)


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
    r"(\w{1,64})@(\w{1,64})\.com",
    r"([a-z]{2,8})@",
    # ⚠️ 第 22 轮：所有"嵌套"写法一律拒绝（结构规则，可证明）。
    # IP 的**无嵌套改写**放行 —— 文案里也给了同样的提示。
    r"\d+\.\d+\.\d+\.\d+",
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


@pytest.mark.parametrize("pattern", [
    r"^(?:\d{1,3}\.){3}\d{1,3}$",
    r"([0-9]{1,3}\.){3}[0-9]{1,3}",
    r"(a{1,2}){1,2}",
])
def test_nested_patterns_rejected_with_rewrite_hint(pattern):
    """第 22 轮换用结构规则后，所有嵌套写法被拒 —— 文案必须给出可操作的改写方向。

    误杀是**响亮**的 400；漏判是免认证热路径的静默冻结。
    """
    with pytest.raises(RegexRejected) as e:
        ensure_safe_regex(pattern)
    assert "嵌套" in e.value.reason
    assert "\\d+" in e.value.reason or "改写" in e.value.reason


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
    # 判据是"不许把它说成**危险/嵌套量词**"，不是"文案里不能出现'量词'这个词"
    # （合法语法提示"请检查括号、方括号、量词与分组名"里也有这个词）。
    assert "不安全" not in str(e.value), f"实际：{e.value}"
    assert "嵌套" not in str(e.value), f"实际：{e.value}"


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
    r"\d+\.\d+\.\d+\.\d+",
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


def test_capture_redos_regex_is_bounded_at_runtime():
    """危险正则不再被静态拒绝，但**求值有硬界**（第 24 轮架构结论）。

    静态判据六版全被打穿、且误杀常见写法；运行时安全改由 `regex_isolated` 的
    子进程 + 硬超时保证：超时 → 按不匹配处理（fail-closed），进程不冻。
    保存入口（CaptureRule）仍然静态拒绝 —— 那是**快速反馈**，不是安全保证。
    """
    import time

    t0 = time.perf_counter()
    out = capture_values(
        {"t": "a" * 30 + "!"}, [{"var": "v", "path": "$.t", "regex": r"(a+)+$"}]
    )
    assert time.perf_counter() - t0 < 2.0, "危险正则没有被硬超时中止"
    assert out == {"v": None}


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


# ===========================================================================
# 2026-09-30 捕获契约：path 可选 + 「只填正则」模式（规格 §2）
# ===========================================================================
#
# 三种填法：只填 path（已有）/ **只填 regex**（新增）/ 两者都填（已有，语义不动）。
#
# 「只填正则」的匹配对象是**零缩进规范文本 T**（``json_canonical.canonical_text``），
# 也就是预览树渲染出来的那段文字 —— 所见即所得。命中多个 → 列表。
#
# ⚠️ 承重的分工（规格 §2.3，实测 ``step_runner.py:1104`` 是 ``rx.search``）：
#   - 只填 regex  → 新函数走 ``finditer``，一个值里抠多段
#   - path + regex → ``apply_capture_regex`` **一字不改**，每值一个结果
# 把后者改成 finditer 会与 schema 描述「取第 1 个捕获组」矛盾，并让存量规则
# 静默从单值变列表。

# 3 行同名 username 的结果（只填正则的典型场景）
SAMPLE_RESULT = {
    "rows": [
        {"user_id": 1, "username": "viewer1", "score": 1.0},
        {"user_id": 2, "username": "viewer2", "score": 2.0},
        {"user_id": 3, "username": "viewer3", "score": 3.0},
    ],
    "row_count": 3,
}

# 每值一个结果的存量场景（path + 正则）
THREE_TOKEN_ROWS = {
    "rows": [
        {"h": "Bearer a"}, {"h": "Bearer b"}, {"h": "Bearer c"},
    ]
}


# ---- 只填正则：0 / 1 / 多命中 ----

def test_regex_only_multi_match_returns_list():
    """核心新增场景：**多命中 → 列表**。

    整段 T 上跑 finditer，「取 username 这个 key」一次命中 3 次 —— 这正是用户
    此前做不到的事（原来只能手写 JSONPath 且点不到 rows）。
    """
    rules = [{"var": "names", "regex": r'"username":\s*"([^"]*)"'}]
    result = capture_values(SAMPLE_RESULT, rules)
    assert isinstance(result["names"], list)
    assert result["names"] == ["viewer1", "viewer2", "viewer3"]


def test_regex_only_zero_match_is_none():
    """0 命中 → None，与现有 JSONPath 未命中口径一致。"""
    out = capture_values(SAMPLE_RESULT, [{"var": "x", "regex": r'"nope":\s*(\S+)'}])
    assert out == {"x": None}


def test_regex_only_single_match_is_scalar():
    """1 命中 → 单值，**不是**单元素列表。

    值是**字符串**（从文本里抠出来的只能是文本）—— 与 ``path+正则`` 模式
    同口径（``test_capture_regex_extracts_substring`` 拿到的也是字符串），
    所以「单值」不等于「原生类型」。
    """
    out = capture_values(SAMPLE_RESULT, [{"var": "x", "regex": r'"row_count":\s*(\d+)'}])
    assert out == {"x": "3"}
    assert not isinstance(out["x"], list)


def test_regex_only_no_group_takes_whole_match():
    """无捕获组时取整个匹配（与 path+正则 模式同口径）。"""
    out = capture_values(SAMPLE_RESULT, [{"var": "x", "regex": r"viewer\d"}])
    assert out == {"x": ["viewer1", "viewer2", "viewer3"]}


def test_regex_only_runs_on_zero_indent_canonical_text():
    """**匹配对象是零缩进规范文本 T**（规格 §3）—— 断言钉住「所见即所得」。

    这条不是「实现细节」断言：跨行选区是 T 的子串才合成得出正则，
    而带缩进的 T 会让跨行选区静默失配。这里直接断言「\\n 后是行首无空格」。
    """
    from app.services.json_canonical import canonical_text

    text = canonical_text(SAMPLE_RESULT)
    assert '\n"rows"' in text and '\n{\n"user_id"' in text
    assert "\n " not in text, "T 带缩进，跨行选区将不再是 T 的子串"
    # 数字走 JS 口径：1.0 渲染成 1（不是 1.0）
    assert '"score": 1\n' in text


def test_regex_only_not_limited_by_max_value_len():
    """只填正则模式**不受 8000 字符值上限**（规格 §6：实测 100 行 ≈ 22000 字符）。

    8000 会挡死真实数据，而行数上限默认 1000 ⇒ 那等于把功能做成摆设。
    同时证明**模式决定上限**：同一条超长值配 path 时仍然被拒。
    """
    from app.services.json_canonical import canonical_text

    big = {"rows": [{"i": i, "token": f"tok-{i}"} for i in range(2000)]}
    out = capture_values(big, [{"var": "t", "regex": r'"token":\s*"([^"]*)"'}])
    assert isinstance(out["t"], list) and len(out["t"]) == 2000
    assert out["t"][0] == "tok-0" and out["t"][-1] == "tok-1999"
    # 真的超过 8000 字符（否则下面那条「有 path 仍生效」会空转）
    assert len(canonical_text(big)) > 20000, "语料不够长，测试会空转"

    # **模式决定上限**：同一段数据配 path 时 8000 上限依然生效（存量口径一字未动）。
    # 取的那一格本身也要超 8000 —— 长度限的是「值」不是「整段 T」。
    long_val = {"rows": [{"i": 1, "token": "Bearer " + "z" * 20000}]}
    with pytest.raises(AppError) as e:
        capture_values(long_val, [{"var": "t", "path": "$.rows[0].token",
                                   "regex": r"Bearer\s+(\S+)"}])
    assert "8000" in str(e.value), f"实际：{e.value}"


def test_regex_only_pattern_len_limit_still_applies():
    """**模式本身**仍受 8000 上限（§6：合成正则很短，但存量的超长模式要拦住）。"""
    with pytest.raises(AppError) as e:
        capture_values({"a": 1}, [{"var": "x", "regex": "a" * 9000}])
    assert "8000" in str(e.value)


# ---- 两者都填：一个字都不许改 ----

def test_path_plus_regex_still_one_per_value():
    """**判别力锚点**：``path + 正则`` 仍走 ``search``，每值一个结果。

    把 ``apply_capture_regex`` 的 search 换成 finditer（或让只填正则分支复用它）
    都会让这条红：``$.rows[*].h`` 取 3 个值，每个值里 ``Bearer\s+(\S+)`` 只出 1 个。
    """
    rules = [{"var": "t", "path": "$.rows[*].h", "regex": r"Bearer\s+(\S+)"}]
    out = capture_values(THREE_TOKEN_ROWS, rules)
    assert out == {"t": ["a", "b", "c"]}


def test_path_plus_regex_one_value_many_hits_still_one_result():
    """一个值里有多段时**仍然只出 1 个**（存量契约，不许被 finditer 污染）。"""
    out = capture_values(
        {"t": "Bearer a and Bearer b and Bearer c"},
        [{"var": "v", "path": "$.t", "regex": r"Bearer\s+(\S+)"}],
    )
    assert out == {"v": "a"}


def test_path_plus_regex_8000_still_enforced():
    """``path + 正则`` 的 8000 值上限**仍在**（§6 明确不动 = 零存量风险）。"""
    with pytest.raises(AppError) as e:
        capture_values({"t": "a" * 20000},
                       [{"var": "v", "path": "$.t", "regex": r"a+"}])
    assert "8000" in str(e.value)


# ---- 两者都空才报错 ----

def test_neither_path_nor_regex_rejected():
    """两者都空才 400；文案含「至少」且 vendor-neutral。"""
    with pytest.raises(AppError) as e:
        capture_values(SAMPLE_RESULT, [{"var": "x"}])
    msg = str(e.value)
    assert "至少" in msg, f"实际：{msg}"
    assert "x" in msg
    # 不得出现框架/引擎原文
    for leaked in ("AppError", "re.error", "ValueError", "missing"):
        assert leaked not in msg, f"泄漏：{msg}"


def test_empty_string_path_and_regex_also_rejected():
    """空串与 None 一样算「没填」（前端会传空串，不能绕过）。"""
    for rule in ({"var": "x", "path": "", "regex": ""},
                 {"var": "x", "path": None, "regex": None},
                 {"var": "x", "path": "  ", "regex": None}):
        with pytest.raises(AppError) as e:
            capture_values(SAMPLE_RESULT, [rule])
        assert "至少" in str(e.value), f"实际：{rule} → {e.value}"


# ---- 坏正则：无 path 时仍在 schema 层被拒（不能因缺 path 就绕过体检） ----

def test_bad_regex_rejected_without_path():
    """**没有 path 不得成为绕过体检的缺口**（规格 §10）。

    存量的脏数据 / 直接构造的 dict 仍会走到运行期，所以运行期两道体检也必须
    在新分支里 —— 且顺序是**先体检再编译再匹配**（re2 装不上，体检是唯一防线）。
    """
    from app.schemas.bank import CaptureRule

    with pytest.raises(ValidationError):
        CaptureRule(var="v", regex=r"(a+)+$")
    with pytest.raises(ValidationError):
        CaptureRule(var="v", regex=r"[unclosed")

    # 运行期（存量脏数据）：危险正则**有界求值**（超时 → 不匹配），语法错误仍 400
    out = capture_values({"a": 1}, [{"var": "v", "regex": r"(a+)+$"}])
    assert out == {"v": None}
    with pytest.raises(AppError) as e:
        capture_values({"a": 1}, [{"var": "v", "regex": r"[unclosed"}])
    assert "正则非法" in str(e.value)


def test_legal_regex_without_path_survives_schema_check():
    """合法正则在无 path 时不得被误伤（尤其命名组）。"""
    from app.schemas.bank import CaptureRule

    for p in (r'"username":\s*"([^"]*)"', r"(?P<jwt>[\w\-\.=]+)",
              r"\d+\.\d+\.\d+\.\d+", r"\s*"):
        assert CaptureRule(var="v", regex=p).regex == p
        assert CaptureRule(var="v", regex=p).path is None


def test_capture_rule_path_becomes_optional():
    """``path`` 变可选（``str | None = None``），但**必填的 var 不受影响**。

    ``path`` 变可选不等于两者都能空 —— 那是**运行期**判据（capture_values
    报「至少要填一个」），schema 层这里只钉「path 不再是必填」。
    """
    from app.schemas.bank import CaptureRule

    assert CaptureRule(var="v", path="$.a").path == "$.a"
    assert CaptureRule(var="v").path is None
    assert CaptureRule(var="v", path=None).path is None
    # var 仍然必填且有命名约束（放松 path 不得顺带放松 var）
    with pytest.raises(ValidationError):
        CaptureRule(path="$.a")
    with pytest.raises(ValidationError):
        CaptureRule(var="1bad")
    # 描述要提到「至少要填一个」—— 用户靠它知道还能只填正则
    assert "至少" in (CaptureRule.model_fields["path"].description or "")


def test_regex_only_deep_nesting_is_rejected_not_500():
    """括号套 500 层：``re.compile`` 抛的是 RecursionError 而不是 re.error。

    不兜住就是 500 逃逸（规格 §11）。既有 ``path+正则`` 那条见
    ``test_deeply_nested_groups_do_not_become_500``。
    """
    with pytest.raises(AppError) as e:
        capture_values({"a": 1}, [{"var": "v", "regex": "(" * 500 + "a" + ")" * 500}])
    assert "嵌套层数" in str(e.value), f"实际：{e.value}"


def test_regex_only_error_prefix_names_the_var():
    """错误前缀沿用 ``capture_rules[{var}]``，且不含引擎原文。"""
    with pytest.raises(AppError) as e:
        capture_values({"a": 1}, [{"var": "myvar", "regex": r"[unclosed"}])
    msg = str(e.value)
    assert "myvar" in msg
    for leaked in ("unterminated", "re.error", "position", "set size"):
        assert leaked not in msg, f"泄漏引擎原文 {leaked!r}：{msg}"
    assert len(msg) < 200, "异常信息过长会倾倒堆栈"


# ---- 存量规则逐字不变（回归） ----

def test_existing_rules_unchanged():
    """存量三类规则（纯 path / path+正则 / 多命中）逐字不变。"""
    # 纯 path
    assert capture_values({"a": {"b": 1}}, [{"var": "x", "path": "$.a.b"}]) == {"x": 1}
    # path + 正则
    assert capture_values(
        {"token": "Bearer eyJ.a7f.xQ"},
        [{"var": "jwt", "path": "$.token", "regex": r"Bearer\s+(\w+)"}],
    ) == {"jwt": "eyJ"}
    # 多命中（JSONPath 命中多个值，与「一个值多段」无关）
    assert capture_values(
        {"ids": ["a1", "a2"]}, [{"var": "v", "path": "$.ids[*]", "regex": r"a(\d)"}],
    ) == {"v": ["1", "2"]}
    # 无 regex 键 / 显式 None
    assert capture_values({"rows": [{"id": 7}]}, [{"var": "i", "path": "$.rows[0].id"}]) \
        == {"i": 7}
    assert capture_values({"a": 1}, [{"var": "v", "path": "$.a", "regex": None}]) == {"v": 1}


def test_scope_split_still_works_with_regex_only():
    """``split_captures`` 复用 capture_values，新模式不得破坏 scope 拆分。"""
    from app.services.step_runner import split_captures

    bank, iface, glob = split_captures(
        [
            # 只填正则 → 字符串（从 T 里抠出来的）；缺 scope ⇒ interface（落 bank 桶）
            {"var": "bank_only", "regex": r'"row_count":\s*(\d+)'},
            # 填了 path → 保持原生类型（数字 3，不是 "3"）
            {"var": "glob_only", "path": "$.row_count", "scope": "global"},
        ],
        SAMPLE_RESULT,
    )
    assert bank == {"bank_only": "3"}
    assert iface == bank                      # bank 桶与 interface 桶同内容（内存 vs 落库）
    assert glob == {"glob_only": 3}


# ---- 三桶 + 缺 scope 缺省 interface（2026-10-14 双层变量体系） ----


def test_split_captures_three_buckets_and_default():
    """三桶各自独立；缺 scope 一律当 interface（与 ``CaptureRule`` 模型缺省同源）。"""
    from app.services.step_runner import split_captures

    rules = [
        {"var": "a", "path": "$.a"},                                    # 缺 scope
        {"var": "b", "path": "$.b", "scope": "interface"},
        {"var": "c", "path": "$.c", "scope": "global"},
    ]
    bank, iface, glob = split_captures(rules, {"a": 1, "b": 2, "c": 3})
    assert bank == {"a": 1, "b": 2} and iface == bank and glob == {"c": 3}


def test_missing_scope_never_falls_out_of_all_buckets():
    """缺省值守卫：缺 scope 的规则必须与显式 scope=interface 逐字同桶。

    承重面是**掉出所有桶**，不是桶名：掉出去不报错，模板照出 200、那处变量悄悄
    变 undefined —— 比报错难查得多。两种真实故障都被这条钉住（变异实测见
    task-3-report.md）：
    1. 缺省漂移成旧值（``r.get("scope", "bank")`` 配 ``== "interface"``）→ 缺
       scope 的规则掉出所有桶；
    2. 整体回退到改前的 ``== "bank"`` → 显式 ``scope="interface"`` 的规则掉出所
       有桶，而 **API 存下来的每一条规则都带这个值**（``CaptureRule`` 的缺省）。
    """
    from app.services.step_runner import split_captures

    no_scope = split_captures([{"var": "x", "path": "$.x"}], {"x": 9})
    explicit = split_captures([{"var": "x", "path": "$.x", "scope": "interface"}], {"x": 9})
    assert no_scope == explicit, (
        f"缺 scope 必须与 scope=interface 同桶（掉出所有桶 = 静默 undefined）："
        f"{no_scope} vs {explicit}"
    )
    bank, iface, glob = no_scope
    assert bank == {"x": 9} and iface == bank and glob == {}


# ---- max_rows 默认 1000（规格 §6.1：连带点易漏） ----

def test_max_rows_default_is_1000():
    """schema 层两处默认（OperationBase / OperationPreviewRequest）都必须是 1000。"""
    from app.schemas.bank import OperationCreate, OperationPreviewRequest

    assert OperationCreate(name="op", op_type="db_query").max_rows == 1000
    assert OperationPreviewRequest(op_type="db_query").max_rows == 1000
    # le=1000 不变
    assert OperationCreate(name="op", op_type="db_query", max_rows=1000).max_rows == 1000
    with pytest.raises(ValidationError):
        OperationCreate(name="op", op_type="db_query", max_rows=1001)


def test_max_rows_zero_falls_back_to_1000():
    """**执行器的两处硬编码兜底必须是 1000，不是 100**（规格 §6.1）。

    ``max_rows`` 为 0/None 时执行器会走 ``max_rows or <默认>``。只改 schema 默认值
    会漏这两处 ⇒ 界面显示 1000 而实际按 100 静默走，用户拿到的行数对不上。

    这里不打真库（那是 test_bank.py 的活），而**直接读源码里的那两个兜底字面量**
    —— 兜底散落在两处不同分支（MySQL fetchmany / PG 切片），源码断言能保证
    两处都不漏，且不依赖网络。
    """
    import inspect
    from app.services import step_runner

    src = inspect.getsource(step_runner)
    assert "max_rows or 1000" in src, "执行器兜底没改成 1000"
    # **恰好 4 处**：MySQL / PG / SQLite / Redis 四条数据源分支各一个。
    # 计划与规格 §6.1 只点了 MySQL(:1536) 与 PG(:1614) 两处，实测另有
    # SQLite 与 Redis 两处同样的硬编码兜底 —— 只改两处会让另外两种数据源
    # 在 max_rows=0/None 时静默按 100 走。数字钉死，新增分支时要同步。
    assert src.count("max_rows or 1000") == 4, \
        f"期望恰好 4 处兜底，实际 {src.count('max_rows or 1000')} 处"
    # 反向钉住：不得残留 100 的裸兜底（`1000` 后面必须不是 `)` 或 `]`)
    assert "max_rows or 100)" not in src
    assert "max_rows or 100]" not in src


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
async def test_jsonpath_test_redos_is_bounded_not_hung(session):
    """测试端点对危险正则**有界求值**（第 24 轮）：不 400、不挂死、返回空结果。"""
    import time

    _, p = await _seed(session)
    async with _client() as c:
        t0 = time.perf_counter()
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-jsonpath-test",
            json={"sample": '{"a": "aaaaaaaaaaaaaaaaaaaaaaaaaaaa!"}',
                  "path": "$.a", "regex": "(a+)+$"},
            headers=_bearer("alice"))
        elapsed = time.perf_counter() - t0
    assert r.status_code == 200, r.text
    assert elapsed < 3.0, f"危险正则没有被硬超时中止（{elapsed:.1f}s）"
    assert r.json()["values"] == []      # 超时 → 按不匹配处理（fail-closed）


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


# ============================================================================
# 零命中诊断：点名「模式里有字面量在数据里根本不存在」（规格 §3.6 / D5）
#
# 用户 2026-09-30 实测踩到：正则写成 ``v([A-Za-z0-9]+¡)``，那个 ``¡`` 是字面量、
# 数据里没有 ⇒ ``re.search`` 零命中 ⇒ ``capture_values`` 落 ``None`` 且**不报错**。
# 运行期那条语义是存量契约、一个字都不许改；诊断只加在**测试**通道上，
# 因为那正是用户发现自己写错的地方。
# ============================================================================


def test_pattern_literals_skips_classes_and_shorthand_escapes():
    """抽取：字符类内容与简写类转义都不是字面量。"""
    assert pattern_literals(r"v([A-Za-z0-9]+¡)") == ["v", "¡"]
    assert pattern_literals(r"^tok(en)$") == ["tok", "en"]
    # 字符类内容不是字面量（否则 `[A-Za-z0-9]+` 会抽出 `A-Za-z0-9`）
    assert pattern_literals(r"[A-Za-z0-9]+") == []
    # 简写类转义不是字面量（否则 `Bearer\s+` 会抽出 `Bearers`）
    assert pattern_literals(r"Bearer\s+(eyJ)") == ["Bearer", "eyJ"]
    assert pattern_literals(r"[^abc]x") == ["x"]
    assert pattern_literals(r"a\.b") == ["a.b"]
    assert pattern_literals("") == []
    # \uXXXX / \xXX / \p{...} 整段跳过：不跳的话 `00a1` 会被当成字面量，
    # 而数据里是 `¡`、根本没有「00a1」这串字符 —— 每次都报一个**假的**缺失。
    assert pattern_literals(r"(\u00a1)") == []
    assert pattern_literals(r"(\x41)") == []
    assert pattern_literals(r"a(\u00a1)b") == ["a", "b"]
    assert pattern_literals(r"\p{L}+") == []


def test_missing_literal_matches_frontend_judgement():
    """判据：最长的**缺失**字面量；等长时取先出现的（可复算）。"""
    assert missing_literal(r"v([A-Za-z0-9]+¡)", "viewer1") == "¡"
    assert missing_literal(r"^tok(en)$", "token") is None
    assert missing_literal(r"(foo|bar)", "baz") == "foo"
    assert missing_literal(r"v([A-Za-z0-9]+¡)", "v" * 300 + "¡") is None
    assert missing_literal(r"[A-Za-z0-9]+", "viewer1") is None
    # 修好的洞：\u00a1 不再被当成 `00a1`
    assert missing_literal(r"(\u00a1)", "x") is None
    assert missing_literal(r"a(\u00a1)b", "x") == "a"


def test_missing_literal_hint_only_when_actually_missing():
    assert "¡" in missing_literal_hint(r"v([A-Za-z0-9]+¡)", ["viewer1"])
    assert missing_literal_hint(r"^tok(en)$", ["token"]) == ""
    # **逐值判**：JSONPath 命中多个值时，每个值各判一次「有没有缺失的字面量」。
    # 「other¡」里有 `¡` 但缺 `v`，「viewer1」反之 —— 两条都失败，各自有话说，
    # 取其中最长的报出来。只在「所有值都缺同一段」时报一次是漏报。
    assert "¡" in missing_literal_hint(r"v([A-Za-z0-9]+¡)", ["viewer1", "other¡"])
    assert missing_literal_hint(r"[A-Za-z0-9]+", ["viewer1"]) == ""
    assert missing_literal_hint(r"x(¡)", [1, 2]) == ""   # 非字符串值不参与判
    # 截断：超长字面量不整段倾倒到界面上
    assert "…" in missing_literal_hint("(" + "a" * 40 + ")", ["viewer1"])


@pytest.mark.asyncio
async def test_jsonpath_zero_hit_names_missing_literal(session):
    _, p = await _seed(session, code="d5demo", username="d5user")
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-jsonpath-test",
            json={"sample": '{"username": "viewer1"}',
                  "path": "$.username", "regex": r"v([A-Za-z0-9]+¡)"},
            headers=_bearer("d5user"))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["values"] == []
    assert "¡" in body["hint"]


@pytest.mark.asyncio
async def test_jsonpath_hit_has_no_hint_key(session):
    """命中时不加 hint 键 —— 存量响应形状逐字不变。"""
    _, p = await _seed(session, code="d5ok", username="d5okuser")
    async with _client() as c:
        r = await c.post(
            f"/api/v1/projects/{p.id}/bank-jsonpath-test",
            json={"sample": '{"username": "viewer1"}',
                  "path": "$.username", "regex": r"^v([a-z]+[0-9])$"},
            headers=_bearer("d5okuser"))
    assert r.status_code == 200, r.text
    assert r.json() == {"values": ["iewer1"]}


def test_capture_values_zero_hit_stays_none():
    """运行期零命中仍然是 None —— 诊断不许改存量语义（D5 的核心约束）。"""
    assert capture_values(
        {"username": "viewer1"},
        [{"var": "u", "path": "$.username", "regex": r"v([A-Za-z0-9]+¡)"}],
    ) == {"u": None}


def test_capture_values_hit_unchanged():
    """命中路径逐字不变（`search` 取第一个、有组取 group(1)）。"""
    assert capture_values(
        {"username": "viewer1"},
        [{"var": "u", "path": "$.username", "regex": r"^v([a-z]+[0-9])$"}],
    ) == {"u": "iewer1"}


# ---- 保存期试跑：静态判据放行的模式，落库前必须真的跑一次（第 26 轮 P1-1） ----

async def test_operation_save_trials_capture_regex(session):
    """`a*aa*b` 过静态体检，但试跑 2s 超时 → 保存入口必须 400。

    背景（实测）：这条模式在存量 5 条规则上让一次 `/run` 冻 ~0.9s；静态判据
    对它放行（"没有嵌套"），所以只能靠试跑。若这条测试变红，说明保存入口
    又把"跑一次"丢了 —— 用户在界面上能直接存进一条每次运行都冻一下的规则。
    """
    _, p = await _seed(session, "captrial")
    async with _client() as c:
        r_bad = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations",
            headers=_bearer("alice"),
            json={
                "name": "坏正则", "op_type": "http_request",
                "http_method": "GET", "http_url": "https://example.com/x",
                "capture_rules": [{"var": "v", "path": "$.a", "regex": "a*aa*b"}],
            },
        )
        # 同一入口的合法模式不得被误杀（试跑只拒绝"跑不完"的）
        r_ok = await c.post(
            f"/api/v1/projects/{p.id}/bank-operations",
            headers=_bearer("alice"),
            json={
                "name": "好正则", "op_type": "http_request",
                "http_method": "GET", "http_url": "https://example.com/x",
                "capture_rules": [
                    {"var": "v", "path": "$.a", "regex": r"Bearer\s+(\w+)"}
                ],
            },
        )
    assert r_bad.status_code == 400, r_bad.text
    assert "灾难性回溯" in r_bad.text and "v" in r_bad.text
    # 第 56 轮 P3-4：文案必须同时覆盖"环境抖动"这种可能（否则用户被引导去改一条没问题的正则）
    assert "安全试跑超时" in r_bad.text and "约 1 分钟后重试" in r_bad.text, r_bad.text
    assert r_ok.status_code == 201, r_ok.text


async def test_operation_update_trials_capture_regex(session):
    """更新入口与创建入口同口径（漏一处就能先建后改绕过）。"""
    from app.models.bank_operation import BankOperation

    _, p = await _seed(session, "captrial2")
    op = BankOperation(
        project_id=p.id, name="op", op_type="http_request",
        http_method="GET", http_url="https://example.com/x", capture_rules=[],
    )
    session.add(op)
    await session.commit()
    await session.refresh(op)
    async with _client() as c:
        r = await c.put(
            f"/api/v1/projects/{p.id}/bank-operations/{op.id}",
            headers=_bearer("alice"),
            json={"capture_rules": [{"var": "v", "regex": "a*aa*b"}]},
        )
    assert r.status_code == 400, r.text
    assert "灾难性回溯" in r.text
    assert "安全试跑超时" in r.text and "约 1 分钟后重试" in r.text, r.text


def test_capture_trial_accepts_dicts_and_degrades_beyond_cap(monkeypatch):
    """第 27 轮 P3-3 / P3-1：dict 形态要校验；超过试跑上限**降级不拒绝**。

    - DB 里的 `capture_rules` 是 dict 列表，只支持属性访问会让未来"从 DB 读出
      再校验"的调用点静默全跳过。
    - 前端每次保存都发全量规则：硬上限会让"已有 33 条规则的操作连改名都存不了"。
      试跑只是快速反馈，安全边界在运行时子进程硬超时。
    """
    from app.services import mock_router as mr

    with pytest.raises(ValueError):
        mr.validate_capture_regexes([{"var": "v", "regex": "a*aa*b"}])
    # dict 路径也有静态检查（第 29 轮 #8 / 第 30 轮 M4）：把试跑改成恒通过，
    # 只有静态检查能拦住 —— 否则删掉静态检查这条断言仍绿（试跑也会拒）。
    monkeypatch.setattr(mr, "_regex_trial_safe", lambda _p: True)
    with pytest.raises(ValueError):
        mr.validate_capture_regexes([{"var": "v", "regex": "(a+)+$"}])

    monkeypatch.setattr(mr, "_CAPTURE_TRIAL_MAX", 0)
    # 不抛：超出上限的部分只做静态检查
    mr.validate_capture_regexes([{"var": "v", "regex": "a*aa*b"}])


def test_save_time_rejects_invalid_jsonpath():
    """第 48 轮 P2-1：JSONPath 也要有保存期闸（此前只有正则有）。

    第 47 轮把解析移到预算短路**之后**，于是"路径写错"退化成条件性 400
    （预算充足才报），脏规则能落库后在 `/run`、`/mock` 里静默变 `null`。
    这里钉住与正则对称的保存期拒绝，并钉住两条既有口径：
    - 空串 / None 仍归运行期那句「路径和正则至少要填一个」；
    - dict 形态（DB 读出来的形状）也要查，不能只支持属性访问。
    """
    from app.services import mock_router as mr
    from app.schemas.bank import CaptureRule

    with pytest.raises(ValueError, match="JSONPath 非法"):
        mr.validate_capture_rules([{"var": "v", "path": "$.[bad"}], "操作")
    with pytest.raises(ValueError, match="JSONPath 非法"):
        mr.validate_capture_rules([CaptureRule(var="v", path="$.[bad")], "操作")
    # 不抛：合法 / 空串 / None / 无 path
    mr.validate_capture_rules([{"var": "v", "path": "$.rows[0].id"}], "操作")
    mr.validate_capture_rules([{"var": "v", "path": "", "regex": "x"}], "操作")
    mr.validate_capture_rules([{"var": "v", "path": None, "regex": "x"}], "操作")
    # 第 49 轮 P3-2：纯空白与 None 同义（运行期 `has_path = bool(path and
    # str(path).strip())`，按"没填 path"走正则那条路）。这里若报「JSONPath 非法」，
    # 就把运行期本来能跑通的规则挡在保存期，还和运行期的「至少要填一个」两套说法。
    mr.validate_capture_rules([{"var": "v", "path": "   ", "regex": "x"}], "操作")
    mr.validate_capture_rules([], "操作")
    # 第 50 轮 P2-1：两者皆空必须提前拦，文案逐字复用运行期那句
    # （否则 preview 写分支是"提交之后才 400"，重试即二次写入）
    with pytest.raises(ValueError, match="路径和正则至少要填一个"):
        mr.validate_capture_rules([{"var": "v"}], "操作")
    with pytest.raises(ValueError, match="路径和正则至少要填一个"):
        mr.validate_capture_rules([{"var": "v", "path": "   ", "regex": "  "}], "操作")
    # 规格 §8 vendor-neutral：解析器英文原文不进响应（正则侧早有同款断言）
    # 规格 §8 vendor-neutral：**两类**解析错误（parse / lexer）的英文原文都不许外泄。
    # 第 51 轮审计 H 指出：只查 "Parse error" 会漏掉 lexer 的
    # "Error on line 1, col 7: Unexpected character: ?" —— 那条分支被重新拼回
    # `{e}` 时旧断言照样绿。
    for bad in ("$.[bad", "$?x"):
        try:
            mr.validate_capture_rules([{"var": "v", "path": bad}], "操作")
        except ValueError as e:
            msg = str(e)
            assert "JSONPath 非法" in msg, msg
            for leaked in ("Parse error", "Unexpected character", "Error on line", "near token"):
                assert leaked not in msg, f"英文解析器原文外泄：{msg}"


@pytest.mark.parametrize("call_site", ["gate", "runtime"])
def test_jsonpath_error_log_does_not_allow_line_injection(caplog, call_site):
    """第 51/52 轮 P3：**两处**日志（闸 + 运行期）都必须转义换行并截断。

    第 51 轮只修了闸与运行期两处，但守卫只覆盖闸 —— 审计 J 的变异 M6
    （把运行期 `%r` 改回 `%s`）跑完仍是 2 passed，等于运行期那条没有守卫。
    这里参数化到两个调用点；顺带钉住单行长度上界（审计 I 实测原实现可到 2267 字符）。
    """
    import logging

    from app.errors import AppError
    from app.services import mock_router as mr
    from app.services.step_runner import capture_values

    if call_site == "gate":
        with caplog.at_level(logging.WARNING, logger="app.services.mock_router"):
            with pytest.raises(ValueError):
                mr.validate_capture_rules(
                    [{"var": "v", "path": "$.a\nFAKE-LOG-LINE"}], "操作"
                )
    else:
        with caplog.at_level(logging.WARNING, logger="app.services.step_runner"):
            with pytest.raises(AppError):
                capture_values({"a": 1}, [{"var": "v", "path": "$.a\nFAKE-LOG-LINE"}])

    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "FAKE-LOG-LINE" in text, f"{call_site} 没打日志"
    assert "\nFAKE-LOG-LINE" not in text, f"{call_site} 换行未转义：可伪造日志行"
    # path 与异常原文都截断到 200，整条日志应远小于 1.2KB
    assert all(len(r.getMessage()) < 1200 for r in caplog.records), (
        f"{call_site} 日志单行过长：{[len(r.getMessage()) for r in caplog.records]}"
    )


def test_runtime_jsonpath_error_is_vendor_neutral():
    """运行期 `capture_values` 的 JSONPath 报错同样不许带引擎英文（第 51 轮 P3-3）。

    第 50 轮只改了闸与运行期两处文案，但断言只覆盖闸（preview 用例命中的是闸，
    因为闸在 `execute_operation` 之前）—— 运行期这条**没有** vendor-neutral 断言。
    这里 parse error 与 lexer error 各取一例。
    """
    from app.errors import AppError
    from app.services.step_runner import capture_values

    for bad in ("$.[bad", "$?x"):
        with pytest.raises(AppError) as ei:
            capture_values({"a": 1}, [{"var": "v", "path": bad}])
        msg = str(ei.value)
        assert "JSONPath 非法" in msg, msg
        for leaked in ("Parse error", "Unexpected character", "Error on line", "near token"):
            assert leaked not in msg, f"运行期英文原文外泄：{msg}"


def test_capture_call_sites_are_inside_request_budget():
    """第 36/37 轮：capture 的每个 `off_loop.run(...)` 都必须在预算窗内。

    第 37 轮 F2：第一版用**行邻近**判断（`src[i-4:i]`），审计把调用 dedent 出
    `with`、上面留一个空的 `with request_budget(): pass` —— 守卫仍绿，而真实
    行为 32.4s（正确版 8.6s）。改为 **AST 作用域**判断，并覆盖 `run_long`
    与 `step_runner` 的 `/mock` 前后置步骤（F1）。
    """
    import ast
    import inspect

    from app.routers import bank as bank_mod
    from app.services import step_runner as step_mod

    def is_budget_with(node):
        if not isinstance(node, ast.With):
            return False
        for item in node.items:
            call = item.context_expr
            if isinstance(call, ast.Call) and (
                getattr(call.func, "id", None) == "request_budget"
                or getattr(call.func, "attr", None) == "request_budget"
            ):
                return True
        return False

    def in_budget_scope(node, parents):
        """调用是否**执行时**在预算窗内：向上找最近的 With，但跨函数边界即失效。

        第 38 轮 P2：`with request_budget(): def f(): ...; f()` 这种形态，
        行号落在 with 内但执行时预算已归还（实测 30.0s，正确版 4.5s）。
        """
        cur = node
        while cur in parents:
            cur = parents[cur]
            if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                return False
            if is_budget_with(cur):
                return True
        return False

    def capture_calls(tree):
        out = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
            if name not in ("run", "run_long"):
                continue
            dumped = ast.dump(node)
            if "capture_values" in dumped or "split_captures" in dumped:
                out.append(node.lineno)
        return out

    import pathlib as _pathlib

    # 第 39 轮 P3-4：不要依赖 cwd（从仓库根跑会扫到 0 个文件）
    app_dir = _pathlib.Path(__file__).resolve().parents[1] / "app"
    checked = 0
    for path in sorted(app_dir.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        parents = {}
        for node in ast.walk(tree):
            for child in ast.iter_child_nodes(node):
                parents[child] = node
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
            if name not in ("run", "run_long"):
                continue
            dumped = ast.dump(node)
            if (
                "capture_values" not in dumped
                and "split_captures" not in dumped
                and "apply_capture_regex" not in dumped
            ):
                continue
            checked += 1
            assert in_budget_scope(node, parents), (
                f"{path} 第 {node.lineno} 行的 capture 调用不在 request_budget "
                "作用域内（跨函数边界也算失效）—— 没有它，N 条互异炸弹规则会"
                "从 4.2s 放大到 15-86s"
            )
    assert checked >= 5, f"只检查到 {checked} 处 capture 调用，预期 ≥5"


def test_capture_distinct_paths_are_bounded_by_cap():
    """第 42/43 轮 P2：**互异 path** 不能逐条无限解析（20k 条旧版 45s）。

    现在运行期硬上限 200 → 超限直接 400（不再静默截断）。
    """
    import time as _time

    import pytest as _pytest

    from app.services import regex_isolated as ri
    from app.services.step_runner import capture_values

    ri._clear_poison()
    # 恰好 200 条互异 path：允许，且耗时有界
    rules = [{"var": f"v{i}", "path": f"$.a{i}"} for i in range(200)]
    with ri.request_budget(4.0):
        t0 = _time.perf_counter()
        out = capture_values({"a": 1}, rules)
        total = _time.perf_counter() - t0
    assert len(out) == 200
    assert total < 2.0, f"200 条互异 path 耗时异常：{total:.2f}s"

    # 201 条：显式 400（旧版静默截断 → /mock 里 undefined_variable 500）
    with _pytest.raises(Exception) as e:
        capture_values({"a": 1}, rules + [{"var": "v200", "path": "$.a"}])
    assert "超过上限" in str(e.value)


def test_capture_rules_over_cap_are_rejected():
    """第 43 轮 P2-2：超限直接 400，不静默截断。"""
    import pytest as _pytest

    from app.services.step_runner import capture_values

    rules = [{"var": f"v{i}", "path": "$.a"} for i in range(1000)]
    with _pytest.raises(Exception) as e:
        capture_values({"a": 42}, rules)
    assert "超过上限 200" in str(e.value)


def test_capture_budget_exhausted_legal_rule_is_none():
    """第 43 轮 P3-5：预算耗尽后**合法**规则也返回 None（此前只有间接覆盖）。"""
    from app.services import regex_isolated as ri
    from app.services.step_runner import capture_values

    ri.end_request_budget()
    ri._clear_poison()
    with ri.request_budget(0.01):
        ri.regex_eval([{
            "pattern": r"(?:z+)+$", "text": "z" * 40 + "!", "kind": "search",
        }])
        assert ri.request_budget_left() is not None and ri.request_budget_left() <= 0
        out = capture_values({"a": 42}, [{"var": "v", "path": "$.a"}])
    assert out == {"v": None}


def test_invalid_rules_when_budget_exhausted():
    """第 41/47 轮：预算耗尽时，**廉价**校验仍 400，**昂贵**校验按未命中。

    第 41 轮曾要求"非法 JSONPath 在预算耗尽时也 400"，代价是每条规则都要先
    解析一遍 —— 20 步 × 200 条互异长 path 实测 30–44s（预算 4s）。
    第 47 轮把昂贵校验移到短路之后：变量名/字段/长度仍 400，JSONPath/正则
    语法在预算耗尽时按未命中（None）处理（fail-closed，墙钟有界）。
    """
    import pytest as _pytest

    from app.services import regex_isolated as ri
    from app.services.step_runner import capture_values

    def _run_exhausted(fn):
        ri.end_request_budget()
        ri._clear_poison()
        with ri.request_budget(0.01):
            ri.regex_eval([{
                "pattern": r"(?:w+)+$", "text": "w" * 40 + "!", "kind": "search",
            }])
            assert ri.request_budget_left() is not None and ri.request_budget_left() <= 0
            return fn()

    # 廉价校验：仍 400
    with _pytest.raises(Exception) as e:
        _run_exhausted(lambda: capture_values(
            {"a": 1}, [{"var": "1bad", "path": "$.a"}]
        ))
    assert "合法变量名" in str(e.value)
    with _pytest.raises(Exception) as e2:
        _run_exhausted(lambda: capture_values(
            {"a": 1}, [{"var": "v", "path": "$." + "a" * 2100}]
        ))
    assert "过长" in str(e2.value)

    # 昂贵校验：预算耗尽时按未命中（不再逐条解析）
    assert _run_exhausted(lambda: capture_values(
        {"a": 1}, [{"var": "v", "path": "$.[bad"}]
    )) == {"v": None}
    assert _run_exhausted(lambda: capture_values(
        {"a": 1}, [{"var": "v", "regex": "[unclosed"}]
    )) == {"v": None}

    # 预算充足时仍是 400
    ri.end_request_budget()
    with _pytest.raises(Exception) as e3:
        capture_values({"a": 1}, [{"var": "v", "path": "$.[bad"}])
    assert "JSONPath" in str(e3.value)


def test_schema_cap_only_on_input_models():
    """第 43 轮 P2-1：上限只在输入模型上，读模型不受限。

    上一版加在 `OperationBase`（读模型继承它）→ 存量 >200 条的操作
    **读接口 500**（整个列表不可用）。
    """
    import pytest as _pytest
    from pydantic import ValidationError

    from app.schemas.bank import (
        OperationCreate,
        OperationPreviewRequest,
        OperationRead,
        OperationUpdate,
    )

    rules = [{"var": f"v{i}", "path": "$.a"} for i in range(201)]
    for model in (OperationCreate, OperationUpdate, OperationPreviewRequest):
        assert model.model_fields["capture_rules"].metadata, (
            f"{model.__name__} 缺少 200 条上限"
        )
    # 读模型必须没有上限（否则存量读 500）
    assert not OperationRead.model_fields["capture_rules"].metadata, (
        "OperationRead 继承了输入上限 —— 存量 >200 条会读不出来"
    )
    with _pytest.raises(ValidationError):
        OperationCreate(
            name="x", op_type="http_request", capture_rules=rules,
        )


def test_capture_rejects_oversized_result():
    """第 44 轮 P1：结果大小要有界（canonical_text/JSONPath 不在请求预算内）。

    实测：200 条 regex-only × 20 步 × 10MB 结果 = 73.4s，未认证可达。
    """
    import pytest as _pytest

    from app.services.step_runner import capture_values

    big = {"rows": [{"v": "x" * 10000} for _ in range(300)]}  # ~3MB
    with _pytest.raises(Exception) as e:
        capture_values(big, [{"var": "v", "path": "$.rows[0].v"}])
    assert "结果过大" in str(e.value)
    # 小结果照常
    assert capture_values({"a": 1}, [{"var": "v", "path": "$.a"}]) == {"v": 1}


def test_split_captures_caps_total_not_per_bucket():
    """第 44 轮 P3：上限是**每操作**，不是每桶（200+200 原来会各处理 200）。"""
    import pytest as _pytest

    from app.services.step_runner import split_captures

    rules = (
        [{"var": f"i{i}", "path": "$.a", "scope": "interface"} for i in range(200)]
        + [{"var": f"g{i}", "path": "$.a", "scope": "global"} for i in range(200)]
    )
    with _pytest.raises(Exception) as e:
        split_captures(rules, {"a": 1})
    assert "超过上限" in str(e.value)
    # 非 list / 非 dict 元素也要 400（原来被静默丢弃）
    with _pytest.raises(Exception) as e2:
        split_captures({"var": "v"}, {"a": 1})
    assert "必须是数组" in str(e2.value)
    with _pytest.raises(Exception) as e3:
        split_captures([{"var": "v", "path": "$.a"}, "bad"], {"a": 1})
    assert "必须是对象" in str(e3.value)


def test_read_models_accept_dirty_legacy_rules():
    """第 44 轮 P2：读模型不做逐项校验（存量脏规则不能打崩列表接口）。"""
    from app.schemas.bank import OperationEditRead, OperationRead

    dirty = [
        {"var": "1bad", "regex": "(a+)+$"},           # 旧版允许 / 体检演进误杀
        {"var": "v" * 101, "path": "$.a"},             # 超长 var
        {"var": "v", "path": "$." + "a" * 2100},       # 超长 path
    ]
    for model in (OperationRead, OperationEditRead):
        m = model.model_validate({
            "id": 1, "project_id": 1, "name": "x", "op_type": "http_request",
            "capture_rules": dirty,
        })
        assert len(m.capture_rules) == 3


def test_result_size_counts_dict_keys():
    """第 45 轮 P1：体积估算必须计入 dict 的 key。

    绕过实测：60000 个 500 字符的 key + None value，旧估算只有 1.92MB（放行），
    实际规范文本 30.9MB；path-only 规则 20 步外推 503s。
    """
    from app.services.step_runner import _result_size_exceeds

    obj = {("k" * 500) + str(i): None for i in range(60000)}
    assert _result_size_exceeds(obj, 2_000_000) is True
    # 纯标量宽结构不该被高估（62500 个 int ≈ 426KB，旧估算 1MB+）
    assert _result_size_exceeds({"a": list(range(62500))}, 2_000_000) is False


def test_capture_work_counts_into_request_budget():
    """第 45 轮 P1：canonical_text / expr.find 也要计入请求预算。

    原来预算只计 regex_eval；path-only 规则一次都不调，永远不触发短路
    （200 条 × 20 步实测 218s）。现在每条规则的耗时都记账。
    """
    import time as _time

    from app.services import regex_isolated as ri
    from app.services.step_runner import capture_values

    big = {"rows": [{"v": i} for i in range(20000)]}
    rules = [{"var": f"v{i}", "path": "$..*"} for i in range(200)]
    ri._clear_poison()
    ri.end_request_budget()
    with ri.request_budget(1.0):
        t0 = _time.perf_counter()
        out = capture_values(big, rules)
        total = _time.perf_counter() - t0
    assert total < 2.5, f"capture 工作没有计入预算：{total:.2f}s"
    assert any(v is None for v in out.values()), "预算耗尽后应有规则被短路"


def test_capture_parse_cost_counts_into_budget():
    """第 46 轮 P1：JSONPath 解析 / re.compile 的固定成本也要计入预算。

    上一版 `_rule_start` 在解析之后、短路也在解析之后：合法配置
    （200 条互异长 path × 20 步）外推 ~62s，预算只记到 0.10s。
    """
    import time as _time

    from app.services import regex_isolated as ri
    from app.services.step_runner import capture_values

    rules = [
        {"var": f"v{i}", "path": f"$.a{i}" + ".a" * 890} for i in range(200)
    ]
    ri.end_request_budget()
    with ri.request_budget(1.0):
        t0 = _time.perf_counter()
        for _ in range(6):
            capture_values({"a": 1}, rules)
        total = _time.perf_counter() - t0
        left = ri.request_budget_left()
    assert total < 2.5, f"解析成本没有计入预算：{total:.2f}s"
    assert left is not None and left <= 0, f"预算没被解析成本消耗：left={left}"


def test_regex_capture_is_not_double_accounted():
    """第 46 轮 P2：regex 工作只记一次（原来 ratio≈1.95，等效预算腰斩）。"""
    import time as _time

    from app.services import regex_isolated as ri
    from app.services.step_runner import capture_values

    rules = [{"var": f"r{i}", "regex": rf"x{i}(\d+)"} for i in range(100)]
    ri.end_request_budget()
    with ri.request_budget(120.0):
        t0 = _time.perf_counter()
        capture_values({"a": "x0 42 x1 43"}, rules)
        wall = _time.perf_counter() - t0
        consumed = 120.0 - ri.request_budget_left()
    ratio = consumed / wall if wall else 1.0
    assert ratio < 1.3, f"regex 工作被重复记账：ratio={ratio:.2f}（wall={wall:.3f}s）"


def test_budget_bounds_wall_clock_after_exhaustion():
    """第 47 轮 P1：预算耗尽后不能再付解析成本（墙钟必须被预算约束）。

    上一版把昂贵校验放在短路之前：20 步 × 200 条互异长 path（共 4000 条）
    实测 30–44s，预算只有 4s。修复后 4.01s。
    这里用 2s 预算 + 10 步（2000 条互异长 path），阈值 6s（未修复 ~20s）。
    """
    import time as _time

    from app.services import regex_isolated as ri
    from app.services.step_runner import capture_values

    ri.end_request_budget()
    with ri.request_budget(2.0):
        t0 = _time.perf_counter()
        for step in range(10):
            rules = [
                {"var": f"v{step}_{i}", "path": f"$.s{step}x{i}" + ".a" * 890}
                for i in range(200)
            ]
            capture_values({"a": 1}, rules)
        total = _time.perf_counter() - t0
    assert total < 6.0, (
        f"预算耗尽后仍在解析：{total:.2f}s（修复前 2000 条约 20s）"
    )


def test_log_safe_escapes_newlines_and_truncates():
    """第 53 轮：日志片段必须单行、限长（防换行伪造日志行 + 控体积）。"""
    from app.log_safe import log_safe

    out = log_safe("a\nb\r\t\x1b[31m", 100)
    assert "\n" not in out and "\r" not in out and "\t" not in out
    assert "\\n" in out and "\\r" in out
    assert len(log_safe("x" * 500, 200)) <= 210
    assert log_safe(None) == repr("None")


def test_split_captures_warns_on_unknown_scope(caplog):
    """第 53 轮：脏 scope 的规则仍被忽略（语义不变），但**不再静默**。"""
    import logging

    from app.services.step_runner import split_captures

    with caplog.at_level(logging.WARNING, logger="app.services.step_runner"):
        bank, iface, glob = split_captures(
            [{"var": "x", "path": "$.a", "scope": "project"}], {"a": 1}
        )
    assert bank == {} and iface == {} and glob == {}
    assert any("scope 非法" in r.getMessage() for r in caplog.records), [
        r.getMessage() for r in caplog.records
    ]


def test_capture_skipped_counter_reports_short_circuited_rules():
    """第 53 轮：预算耗尽被短路的条数要能被响应体读到（否则与真没捕获到同形）。"""
    from app.services import regex_isolated as ri
    from app.services.step_runner import capture_values

    ri.end_request_budget()
    with ri.request_budget(0.001):
        ri.account_request_work(10.0)  # 先把预算耗尽
        got = capture_values({"a": 1}, [{"var": "v", "path": "$.a"}])
        assert got == {"v": None}
        assert ri.capture_skipped_count() == 1
    # 退出预算窗口后归零
    assert ri.capture_skipped_count() == 0


def test_log_safe_survives_broken_str():
    """第 53 轮 P2-1：`log_safe` 常在 except 块里调用，自己绝不能抛。

    审计 K 实测：`__str__` 抛异常的异常对象会让 log_safe 顶掉原异常，
    `raise AppError(...)` 永不执行 → 裸 500。
    """

    class Bad(Exception):
        def __str__(self):  # noqa: D105
            raise RuntimeError("boom in __str__")

    from app.log_safe import log_safe

    out = log_safe(Bad(), 50)
    assert "无法转成文本" in out


def test_global_log_hygiene_escapes_raw_newlines(caplog):
    """第 53 轮 P1-1 的兜底：即使调用方写 `%s`，换行也被全局转义。

    审计 K 实测还有 40+ 处 `logger.warning("... %s", 用户输入)`（ai_assist 27 处、
    step_runner 的 target、mock 的 `_safe_exc_detail` 兜底行…）。逐点改不可收敛，
    所以用 LogRecord 工厂兜底；这条钉住"普通 %s 也不会伪造日志行"。
    """
    import logging

    # 不在这里显式安装：conftest 会 import app.main，而 app.main 在模块级调用
    # install_log_hygiene()。这样这条用例同时钉住"装配真的生效"，而不只是函数本身。
    with caplog.at_level(logging.WARNING, logger="app.services.step_runner"):
        logging.getLogger("app.services.step_runner").warning(
            "raw=%s", "a\nFAKE-LOG-LINE"
        )
        # 第 54 轮：Unicode 行分隔符也会被部分日志管道当换行
        logging.getLogger("app.services.step_runner").warning(
            "uni=%s", "a\u2028FAKE-U+2028\u2029FAKE-U+2029\u0085FAKE-U+0085"
        )
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "\\nFAKE-LOG-LINE" in text, text
    assert "\nFAKE-LOG-LINE" not in text, "全局兜底失效：换行未被转义"
    # 转义后的字面形式必须在，原始分隔符必须不在（否则断言是空转）
    for literal in ("\\u2028", "\\u2029", "\\u0085"):
        assert literal in text, f"未转义成字面量 {literal}：{text}"
    for raw in ("\u2028", "\u2029", "\u0085"):
        assert raw not in text, f"Unicode 行分隔符未被转义：{raw!r}"


def test_log_hygiene_covers_traceback_and_non_str_args():
    """第 54 轮 P1/P2：traceback（exc_info）与非 str 实参也必须单行化。

    工厂层只能看到 str 实参；`logger.exception` 的 traceback 与
    `warning("...%s", obj)`（自定义 `__str__`）都会绕过它 —— 审计 M 实测 500
    兜底日志里出现独立的 `2026-10-19 ERROR 伪造行`。Formatter 层兜底。
    """
    import io
    import logging

    from app.log_safe import install_log_hygiene

    install_log_hygiene()
    buf = io.StringIO()
    handler = logging.StreamHandler(buf)
    handler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    log = logging.getLogger("hygiene-traceback-test")
    log.handlers.clear()
    log.addHandler(handler)
    log.setLevel(logging.INFO)

    class Evil:
        def __str__(self):  # noqa: D105
            return "boom\n2026-10-19 ERROR FORGED"

    log.warning("非 str 实参 %s", Evil())
    try:
        raise RuntimeError("user-sql\n2026-10-19 ERROR FORGED-2")
    except RuntimeError:
        log.exception("500 兜底")

    lines = buf.getvalue().splitlines()
    # traceback 的**内部**换行必须被转义：否则会出现 `  File ...` 这类独立行。
    # （`Formatter.format` 在 message 与 traceback 之间会补一个真实的 "\n"，
    #  那是格式化换行、不是用户数据，所以不要求整个异常记录只占一行。）
    assert not any(ln.strip().startswith("2026-10-19 ERROR") for ln in lines), lines
    assert not any(ln.strip().startswith("File ") for ln in lines), lines
    assert sum("Traceback" in ln for ln in lines) == 1, lines


def test_formatter_preserves_ansi_colors():
    """第 55 轮 P2-1：Formatter 层兜底不能把 uvicorn 的 ANSI 颜色码字面化。

    uvicorn 把颜色写在格式串的 `%(levelprefix)s` 里、由基类 formatMessage 展开；
    若在该层转义 `\x1b`，TTY 下每条日志都会出现 `\x1b[33m` 字面垃圾。
    """
    import io
    import logging

    from uvicorn.logging import DefaultFormatter

    from app.log_safe import install_log_hygiene

    install_log_hygiene()
    buf = io.StringIO()
    handler = logging.StreamHandler(buf)
    handler.setFormatter(
        DefaultFormatter("%(levelprefix)s %(message)s", use_colors=True)
    )
    log = logging.getLogger("ansi-color-test")
    log.handlers.clear()
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    log.warning("hello")
    out = buf.getvalue()
    assert "\x1b[" in out, "颜色码被字面化（应为真实 ESC）"
    assert "hello" in out


def test_trial_cache_transient_failure_is_short_lived(monkeypatch):
    """第 54/55 轮：瞬态结论**入缓存但只留 60s**（两个方向都踩过）。

    - 永久缓存瞬态 → 一次机器抖动让合法正则永远报"灾难性回溯"（审计 N）；
    - 完全不缓存 → 炸弹的"危险"只能由超时体现（worker 只有 re.search 抛异常
      才给 False，语法错早被前置拦截），于是每次保存都烧满 2s（审计 P 实测 2005ms/次）。
    """
    from app.services import mock_router as mr

    # P3-3：核心契约"瞬态只留 60s"必须被钉住（否则改成 0.001/3600 测试仍绿）
    assert mr._TRIAL_TRANSIENT_TTL_S == 60.0

    calls = {"n": 0}

    def fake(pattern: str):
        calls["n"] += 1
        return None if calls["n"] == 1 else True

    monkeypatch.setattr(mr, "_regex_trial_safe_uncached", fake)

    # TTL 内命中缓存：不重复 spawn（炸弹不会每次保存都烧 2s）
    mr._TRIAL_CACHE.clear()
    calls["n"] = 0
    monkeypatch.setattr(mr, "_TRIAL_TRANSIENT_TTL_S", 60.0)
    assert mr._regex_trial_safe("^x$") is False
    assert mr._regex_trial_safe("^x$") is False
    assert calls["n"] == 1, "TTL 内应命中缓存"

    # TTL 过期后必须重试（不能被一次抖动永久固化）
    mr._TRIAL_CACHE.clear()
    calls["n"] = 0
    monkeypatch.setattr(mr, "_TRIAL_TRANSIENT_TTL_S", 0.0)
    assert mr._regex_trial_safe("^x$") is False
    assert mr._regex_trial_safe("^x$") is True
    assert calls["n"] == 2, "TTL 过期后应重新试跑"

    # 确定性 False（真危险）永久缓存
    mr._TRIAL_CACHE.clear()
    calls["n"] = 0
    monkeypatch.setattr(
        mr,
        "_regex_trial_safe_uncached",
        lambda p: (calls.__setitem__("n", calls["n"] + 1), False)[1],
    )
    assert mr._regex_trial_safe("^danger$") is False
    assert mr._regex_trial_safe("^danger$") is False
    assert calls["n"] == 1, "确定性结果应永久命中缓存"
    # P4-3：清掉全局缓存，避免给同进程后续用例留下假结论
    mr._TRIAL_CACHE.clear()


def test_formatter_escapes_user_ansi_but_keeps_uvicorn_colors():
    """第 56 轮 P2-1：Formatter 层必须转义**用户**的 ESC，同时保留 uvicorn 颜色。

    第 55 轮为保颜色把 Formatter 层改成只转义行分隔符，副作用是 traceback /
    非 str 实参里的 `\\x1b` 原样进日志（可清屏、OSC 52、伪造超链接）。
    修法：`formatException` 用全量转义，`formatMessage` 只转义 `record.message`
    （uvicorn 颜色在 `%(levelprefix)s` 里，不受影响）。
    """
    import io
    import logging

    from uvicorn.logging import DefaultFormatter

    from app.log_safe import install_log_hygiene

    install_log_hygiene()
    buf = io.StringIO()
    handler = logging.StreamHandler(buf)
    handler.setFormatter(
        DefaultFormatter("%(levelprefix)s %(message)s", use_colors=True)
    )
    log = logging.getLogger("ansi-user-esc-test")
    log.handlers.clear()
    log.addHandler(handler)
    log.setLevel(logging.INFO)

    class EvilEsc:
        def __str__(self):  # noqa: D105
            return "obj\x1b[35mMAGENTA\nNEXT"

    log.warning("n=%s", EvilEsc())
    try:
        raise RuntimeError("exc\x1b[36mCYAN")
    except RuntimeError:
        log.exception("500")

    out = buf.getvalue()
    # 用户的 ESC 必须被字面化（35/36 是用户数据里的颜色码）
    assert "\\x1b[35m" in out and "\x1b[35m" not in out, out
    assert "\\x1b[36m" in out and "\x1b[36m" not in out, out
    # uvicorn 自己的 levelprefix 颜色必须保留（WARNING=33 / ERROR=31）
    assert "\x1b[33m" in out or "\x1b[31m" in out, out
    # 非 str 实参里的换行也要转义
    assert "\\nNEXT" in out, out


def test_short_circuit_does_not_overwrite_same_var(monkeypatch):
    """第 58 轮 P2-1：预算耗尽短路时，不能把同 scope 同名规则已捕获的值抹成 None。

    第 43 轮否决"超限截断"的理由正是"重复变量名跨边界会把已捕获值覆盖成 None"；
    短路路径不该重蹈。schema/validate_capture_rules/前端都不查重，所以可达。
    """
    from app.services import regex_isolated as ri
    from app.services import step_runner as sr

    real_account = sr.account_request_work
    calls = {"n": 0}

    def fake_account(dt: float) -> None:
        calls["n"] += 1
        real_account(dt)
        # 第一条规则的记账顺序：①廉价校验后 ②解析后。在第 2 次记账时耗尽，
        # 第一条已经通过预算检查（能正常捕获），第二条才会被短路。
        if calls["n"] == 2:
            real_account(100.0)

    monkeypatch.setattr(sr, "account_request_work", fake_account)
    ri.end_request_budget()
    with ri.request_budget(100.0):
        got = sr.capture_values(
            {"a": "keep"},
            [
                {"var": "x", "path": "$.a"},          # 先捕获 "keep"
                {"var": "x", "path": "$.missing"},    # 被短路
            ],
        )
        assert ri.capture_skipped_count() == 1
    assert got == {"x": "keep"}, got


def test_whitespace_only_regex_after_path_is_ignored():
    """第 58 轮 P3-1：path + 纯空白 regex 与"没填 regex"同义，返回原值。

    此前取值分支用裸 `if pattern:`，会把 "   " 当真正则执行，与 docstring
    「空白串与 None 同义」矛盾（实测 "x   y" 会被正则吃成 "   "）。
    """
    from app.services.step_runner import capture_values

    got = capture_values({"a": "x   y"}, [{"var": "v", "path": "$.a", "regex": "   "}])
    assert got == {"v": "x   y"}, got


def test_dirty_scope_warning_is_rate_limited(caplog):
    """第 60 轮：脏 scope 告警要限流（/mock 每步都调 split_captures）。

    一条存量脏行会让每个匿名请求都打一行日志；与 `capture_values` 的预算告警
    同口径按 60s 限流。
    """
    import logging

    from app.services import step_runner as sr

    sr._scope_warn_at[0] = 0.0
    with caplog.at_level(logging.WARNING, logger="app.services.step_runner"):
        for _ in range(5):
            sr.split_captures(
                [{"var": "x", "path": "$.a", "scope": "project"}], {"a": 1}
            )
    hits = [r for r in caplog.records if "scope 非法" in r.getMessage()]
    assert len(hits) == 1, f"限流失效，打了 {len(hits)} 行"
