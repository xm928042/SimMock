from app.errors import AppError, ErrorCode


def test_apperror_carries_code_and_message():
    e = AppError(ErrorCode.NOT_FOUND, "missing")
    assert e.code == "not_found"
    assert e.status == 404
    assert e.message == "missing"


def test_known_codes_have_distinct_status():
    assert AppError(ErrorCode.UNAUTHORIZED, "x").status == 401
    assert AppError(ErrorCode.FORBIDDEN, "x").status == 403
    assert AppError(ErrorCode.BAD_REQUEST, "x").status == 400
    assert AppError(ErrorCode.CONFLICT, "x").status == 409


# ---------------------------------------------------------------------------
# 文案不许**说谎**：指错方向比不报错更费时间
# ---------------------------------------------------------------------------


def _msg(tpl: str, **kw) -> str:
    from app.template.context import build_default_context
    from app.template.engine import render_text
    from app.template.errors import TemplateRenderError

    base = dict(method="POST", path="/x", headers={}, query={}, body='{"a":1}',
                path_params={}, vars={"interface": {"items": {"a": 1}},
                                      "global": {"items": {"a": 1}}})
    base.update(kw)
    try:
        render_text(tpl, build_default_context(**base))
    except TemplateRenderError as e:
        return str(e)
    raise AssertionError(f"{tpl} 竟然没报错")


def test_subscript_chain_does_not_invent_a_namespace_name():
    """`${vars.global['items'].missing}` 不许报出一个**不存在**的命名空间名。

    ⚠️ `_split_chain` 曾按 `.` 裸切，把 `vars.global['items']` 当成一段 →
    文案里凭空出现命名空间「vars.global['items']」，用户被告知去改一个
    根本不存在的写法（`_CHAIN_RE` 本身是能正确处理方括号的，只有这一处漏了）。
    """
    m = _msg("${vars.global['items'].missing}")
    assert "命名空间不存在" not in m, m
    assert "missing" in m, m
    assert "vars.global" in m, m


def test_null_request_json_says_so_instead_of_blaming_the_field_name():
    """`request.json` 是 null 时，别让用户去改字段名。

    真实原因是请求体没解析成对象（空串 / 非 JSON / 表单体），字段名再对也取不到。
    实测（2026-10-16）：body 为空时 `${request.json.items}` 与 `${request.json.user.id}`
    给出的是**同一句**"请确认变量名拼写正确"——把人指向错误的方向。
    """
    for tpl in ("${request.json.items}", "${request.json.user.id}"):
        m = _msg(tpl, body="")
        assert "null" in m, m
        assert "request.form" in m, m          # 给出真正该用的写法
        assert "拼写正确" not in m, m
    # 用户写 body_json 时，文案要说 body_json（而不是一律说 request.json）
    m = _msg("${request.body_json.x}", body="")
    assert "request.body_json 是 **null**" in m, m


def test_normal_missing_field_message_is_unchanged():
    """body 正常但字段缺失时，仍是原来那句"拼写/存在性"提示（别把正常场景改坏）。"""
    m = _msg("${request.json.nope}")
    assert "拼写正确" in m and "null" not in m, m


def test_blocked_faker_member_says_blocked_not_a_typo():
    """`faker.<被禁成员>` 的文案必须说"被禁"，不能说"拼写错"。

    说"请确认变量名拼写正确"会把模型引向**反复换名字**，而正确动作是**换写法** ——
    白烧重试。`faker_fns.BLOCKED` 里每个名字都受影响（实测 25 个）。
    """
    from app.template.functions.faker_fns import BLOCKED

    for name in sorted(BLOCKED):
        m = _msg("${faker.%s}" % name)
        assert "不能用于模板" in m, f"{name}: {m}"
        assert "拼写正确" not in m, f"{name}: {m}"
        assert f"faker.{name}" in m, f"{name}: {m}"


def test_unknown_faker_name_is_still_a_normal_undefined():
    """反方向：**没被禁**的未知名字仍走通用提示（别把所有 faker 名字都说成"被禁"）。

    ⚠️ `${faker.nope}` 本身**不报错**（`_BoundMethod` 会渲染成一个 repr），
    所以这里用链上更深处取不到的名字来验。
    """
    m = _msg("${faker.locale.nope}")
    assert "不能用于模板" not in m, m
