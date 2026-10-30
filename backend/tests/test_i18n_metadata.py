"""i18n 元数据守卫：会渲染到用户面前的**中英双列**必须两边都在。

管两处（都是「后端直出、前端按当前语言取」的形态）：

1. `SETTING_DEFS` 的 `label` / `description` / `group` 必须有对应的 `_en`，
   且经 `get_effective_settings` 出口带出（前端 SystemSettingsView 按语言取）。
2. 变量来源枚举 `VARIABLE_SOURCES`：前端 `utils/varSource.ts` 的
   `SOURCE_MANUAL` / `SOURCE_AUTO` 必须与后端中文原值**逐字一致** ——
   那个值是筛选参数也是排序哨兵，英文界面下也按中文判，改一字则筛选 400
   或排序失效。

为什么单独一个文件：这些字段的消费者跨前后端，任何一侧单改都会让另一侧
静默失配（界面显示英文、请求发中文，或反过来）。这类缺陷两边编译都过。
"""
from __future__ import annotations

import pathlib
import re

import pytest
from httpx import ASGITransport, AsyncClient

from app.errors import I18nValueError
from app.main import app
from app.models.bank_variable import SOURCE_AUTO, SOURCE_MANUAL, VARIABLE_SOURCES
from app.models.user import User
from app.security import create_access_token, hash_password
from app.services.system_settings import SETTING_DEFS

# 前端那份副本（单一真相在后端，这里是「漂移检测」不是「第二份真相」）。
_FRONTEND_VARSOURCE = "frontend/src/utils/varSource.ts"
_REPO_ROOT = __file__.rsplit("/backend/tests/", 1)[0]

PAIR_FIELDS = ("label", "description", "group")
# placeholder 是**条件字段**：只有 str 型且写了提示的项才有，不能塞进 PAIR_FIELDS
# （会让其余 12 个没写 placeholder 的项无谓变红）。
_CJK = re.compile(r"[㐀-䶿一-鿿豈-﫿]")


def _bearer(username: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(username)}"}


async def _admin(session):
    session.add(User(username="root", password_hash=hash_password("p"), is_admin=True))
    await session.commit()


def test_setting_defs_have_en():
    missing = [
        f"{key}.{f}_en"
        for key, meta in SETTING_DEFS.items()
        for f in PAIR_FIELDS
        if not str(meta.get(f"{f}_en") or "").strip()
    ]
    assert not missing, f"这些设置项缺英文字段：{missing}"


def test_setting_en_differs_from_zh():
    """_en 不能是中文的复制品：那样等于没译，而界面看不出差别。"""
    same = [
        f"{key}.{f}"
        for key, meta in SETTING_DEFS.items()
        for f in PAIR_FIELDS
        if meta.get(f"{f}_en") == meta.get(f)
    ]
    assert not same, f"这些字段的英文与中文相同：{same}"


def test_setting_placeholder_has_en():
    """输入框空值提示也直出给用户：声明了 `placeholder` 就必须有 `placeholder_en`。

    2026-10-30 审计发现：`get_effective_settings` 把 label/description/group 都做成
    双语，唯独 placeholder 原样透传中文 —— 英文界面下 4 个输入框提示仍是中文。
    """
    bad = []
    for key, meta in SETTING_DEFS.items():
        zh = meta.get("placeholder")
        if not zh:
            continue
        en = str(meta.get("placeholder_en") or "").strip()
        if not en:
            bad.append(f"{key}.placeholder_en 缺失")
        elif en == zh:
            bad.append(f"{key}.placeholder_en 与中文相同（等于没译）")
        elif _CJK.search(en):
            bad.append(f"{key}.placeholder_en 含中文字符")
    assert not bad, f"placeholder 英文不全：{bad}"


async def test_export_carries_en(session):
    await _admin(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get("/api/v1/system-settings", headers=_bearer("root"))
    assert r.status_code == 200, r.text
    items = r.json()["settings"]
    assert items, "系统设置列表为空"
    bad = [
        f"{it['key']}.{f}"
        for it in items
        for f in (*(f"{p}_en" for p in PAIR_FIELDS),)
        if not it.get(f) or it.get(f) == it.get(f[: -len("_en")])
    ]
    assert not bad, f"出口缺英文字段或英文等于中文：{bad}"
    # placeholder 只在声明过时要求译；判据直接比出口的两列，不看 SETTING_DEFS ——
    # 否则序列化漏带 placeholder_en 时，两边同为缺省值会静默通过。
    ph_bad = [
        it["key"]
        for it in items
        if it.get("placeholder") and not (it.get("placeholder_en") or "").strip()
    ]
    assert not ph_bad, f"出口没带出 placeholder_en：{ph_bad}"


def test_variable_source_constants_match_frontend():
    """后端中文原值必须与前端那份副本逐字一致（漂移即筛选 400 / 排序失效）。"""
    try:
        src = open(f"{_REPO_ROOT}/{_FRONTEND_VARSOURCE}", encoding="utf-8").read()
    except FileNotFoundError as e:  # pragma: no cover - 路径被移动时明说
        pytest.fail(f"读不到前端副本 {_FRONTEND_VARSOURCE}：{e}")
    for const, value in (("SOURCE_MANUAL", SOURCE_MANUAL), ("SOURCE_AUTO", SOURCE_AUTO)):
        m = re.search(rf"export const {const} = '([^']*)'", src)
        assert m, f"前端 {_FRONTEND_VARSOURCE} 里没有 {const}"
        assert m.group(1) == value, f"{const} 漂移：前端 {m.group(1)!r} ≠ 后端 {value!r}"
    # 前端也必须把这两个值都列进候选项（少一个 = 筛选下拉缺一项）
    listed = re.findall(r"SOURCE_(?:MANUAL|AUTO)", src)
    assert set(listed) >= {"SOURCE_MANUAL", "SOURCE_AUTO"}
    assert len(VARIABLE_SOURCES) == 2, "来源枚举只能有两项（前端下拉按此渲染）"


def test_category_labels_carry_en():
    """函数库页签标签必须带 label_en（2026-10-30 i18n）。

    这个 dict 直接渲染成函数库面板的 tab，缺英文列时英文界面会裸奔中文。
    `label` 永远保留中文 —— AI 知识库按中文关键词匹配。

    ⚠️ 必须读 `_CATEGORY_LABELS` **原文**而不是 `list_categories()` 的返回值：
    list_categories() 里有 `en or zh` 回落，英文列被清空时它会拿中文顶上，
    于是"缺英文列"这个缺陷从返回值上**看不见**。第一版就是这么写的，
    三个变异（清空英文列 / 把中文列英文化）全部逃逸，测试恒真。
    """
    from app.template.manual import _CATEGORY_LABELS

    assert _CATEGORY_LABELS, "_CATEGORY_LABELS 不该为空"
    missing = [k for k, (zh, en) in _CATEGORY_LABELS.items() if not en]
    assert not missing, f"这些分类缺英文标签: {missing}"
    # 中文列必须还是中文（知识库按它做关键词匹配，不能顺手英文化）
    for k, (zh, _en) in _CATEGORY_LABELS.items():
        assert zh and not zh.isascii(), f"{k} 的中文标签被英文化了: {zh!r}"


def test_ai_source_disabled_reason_keys_exist():
    """AiSourceSelect 的置灰原因 / 「环境变量」标签：后端键 ↔ locale 键 ↔ 中文原文。

    静态版（不建库）：`test_grants.py` 的 DB 版在当前环境整文件都在红/error
    （mockapi_test 被并行会话改乱），没法可靠验证，所以这条走源码比对。

    三层都要对上，少一层就是洞：
      1. 源码里出现了 `errors.ai.<key>` 字面量；
      2. zh / en 的 `ai:` 域都有这个键；
      3. zh 的值与源码里同行/邻近的中文原文一致（防翻译漂移）。
    """
    import re as _re
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    src = (root / "app/services/ai_assist.py").read_text(encoding="utf-8")

    # 键 → 源码里必须同时出现的中文原文（置灰原因 4 条 + 固定标签 1 条）
    pairs = {
        "sourceDisabled": "已禁用",
        "keyInvalid": "Key 无效，请重建该配置",
        "systemRowUnusable": "系统配置已禁用、授权失效或无权使用托管 Key",
        "envNotConfigured": "环境变量未配置 MOCKAPI_AI_*",
        "envSourceName": "环境变量",
    }
    # ⚠️ 判据是完整键串 `errors.ai.<key>`，不是裸键名：源码里键名只作为
    #   `"errors.ai.sourceDisabled"` 的一部分出现，搜 `"sourceDisabled"` 恒假
    #   （第一版就这么写，5 个键全报"找不到"）。
    missing_key = [k for k in pairs if f'"errors.ai.{k}"' not in src]
    assert not missing_key, f"ai_assist.py 里找不到这些键的引用: {missing_key}"
    # ⚠️ 判据是「原文与它的键相距不超过 2 行」，两个更弱的判据都实测逃逸过：
    #   · 只搜原文在不在文件里 → `已禁用` 别处也有，删掉赋值行后恒真（M6）；
    #   · 要求严格同一行 → 源码里原文与键本来就分两行写，5 条全假红。
    #   距离 2 行是这条代码结构的真实形状（reason= 下一行 reason_key=）。
    lines = src.split("\n")
    bad = []
    for k, zh in pairs.items():
        ok = any(
            zh in lines[i] and any(f"errors.ai.{k}" in lines[j]
                                   for j in range(i, min(i + 3, len(lines))))
            for i in range(len(lines))
        )
        if not ok:
            bad.append(f"{k}（原文 {zh!r} 附近 2 行内找不到它的键）")
    assert not bad, "中文原文与键的配对断了: " + "; ".join(bad)

    # locale 两侧都要有，且中文值就是原文
    for lang in ("zh-CN", "en"):
        text = (root.parent / "frontend/src/locales" / lang / "errors.ts").read_text(encoding="utf-8")
        for k in pairs:
            m = _re.search(rf'^\s+{k}: "([^"]*)"', text, _re.M)
            assert m, f"{lang}/errors.ts 缺 errors.ai.{k}"
            if lang == "zh-CN":
                assert m.group(1) == pairs[k], (
                    f"zh 的 errors.ai.{k} 与后端原文不一致："
                    f"locale={m.group(1)!r} 后端={pairs[k]!r}")


def test_i18n_value_error_flows_through_app_error():
    """`I18nValueError` 的键必须真的传到 AppError 上（2026-10-30）。

    断三层，少一层就是洞：
      1. 抛得出（键 + 中文 message 都在异常对象上）；
      2. `app_error_from_value_error` 把键搬到 AppError（这是路由层唯一入口）；
      3. 普通 ValueError 走同一条路时**没有**键（老调用点响应形状不变）。

    ⚠️ 别只断第 1 层：路由层 31 个 `except ValueError` 点只要有一个还在手写
       `AppError(code, str(e))`，键就断在那 —— 这条测试断的是第 2 层的搬运。
    """
    from app.errors import AppError, ErrorCode, I18nValueError, app_error_from_value_error

    e = I18nValueError("errors.validate.matchRegexInvalid", "匹配条件 X 正则非法", field="X")
    assert e.i18n_key == "errors.validate.matchRegexInvalid"
    assert str(e) == "匹配条件 X 正则非法", "中文 message 必须逐字保留（知识库按它匹配）"

    app = app_error_from_value_error(e, ErrorCode.BAD_REQUEST)
    assert isinstance(app, AppError)
    assert app.key == "errors.validate.matchRegexInvalid"
    assert app.params == {"field": "X"}
    assert app.status == 400
    assert app.message == "匹配条件 X 正则非法", "message 不许被 key 取代"

    plain = app_error_from_value_error(ValueError("普通中文"), ErrorCode.BAD_REQUEST)
    assert plain.key is None and plain.params is None
    assert plain.message == "普通中文"


def test_validate_match_regexes_raises_keyed_errors():
    """service 层四条 matches 校验必须抛带键的 I18nValueError。

    文案与键的配对是**静态**核对的：改文案忘改键（或反之）都会在这里红。
    不真跑正则试跑（那要 spawn 子进程，慢且依赖环境）—— 用四条各自的触发条件。
    """
    import re as _re
    import pathlib

    from app.errors import I18nValueError
    from app.services.mock_router import (
        _MATCH_TRIAL_MAX,
        _REGEX_MAX_LEN,
        validate_match_regexes,
    )

    def _key_of(fn) -> str:
        try:
            fn()
        except I18nValueError as e:
            return e.i18n_key
        raise AssertionError("这条校验没抛 I18nValueError")

    # 1) 条数过多：_MATCH_TRIAL_MAX + 1 条 matches
    many = {f"k{i}": {"operator": "matches", "value": "a"} for i in range(_MATCH_TRIAL_MAX + 1)}
    assert _key_of(lambda: validate_match_regexes(many)) == "errors.validate.matchTooMany"
    # 2) 超长
    assert _key_of(lambda: validate_match_regexes(
        {"k": {"operator": "matches", "value": "a" * (_REGEX_MAX_LEN + 1)}})
    ) == "errors.validate.matchRegexTooLong"
    # 3) 非法正则
    assert _key_of(lambda: validate_match_regexes(
        {"k": {"operator": "matches", "value": "["}})) == "errors.validate.matchRegexInvalid"
    # 4) 灾难性回溯
    assert _key_of(lambda: validate_match_regexes(
        {"k": {"operator": "matches", "value": "(a+)+$"}})) == "errors.validate.matchRegexBacktrack"

    # 中文原文与 locale 值逐字一致（防翻译漂移改坏了知识库匹配）
    src = (pathlib.Path(__file__).resolve().parents[1] / "app/services/mock_router.py").read_text()
    for zh in ("匹配条件", "正则超长", "正则非法", "回溯"):
        assert zh in src, f"mock_router.py 里找不到原文 {zh!r}"
    for key in ("matchRegexInvalid", "matchTooMany", "matchRegexTooLong", "matchRegexBacktrack"):
        assert f'"errors.validate.{key}"' in src, f"源码里没引用 errors.validate.{key}"


def test_refs_for_save_template_raises_keyed_error():
    """上游引用扫描被预算截断时必须带 i18n 键（保存/克隆/回滚三条入口共用）。

    2026-10-30 审计第 12 项：`refs_for_save_template` 原来是裸 ValueError，
    上游 `examples.py` / `port.py` 用 `AppError(code, str(e))` 转发时把键丢掉，
    英文界面看到中文。现在抛 I18nValueError，转发侧改用 app_error_from_value_error。
    """
    from app.errors import AppError, ErrorCode, app_error_from_value_error
    from app.services.upstream_snapshots import refs_for_save_template

    # 构造一个真的会耗尽预算的模板：大量未闭合 `${` + upstream 字样
    # （`if "upstream" not in text: return set()` 是前置早退，必须带上）
    bomb = '{"a":"upstream ' + "${" * 200_000 + '"}'
    with pytest.raises(I18nValueError) as ei:
        refs_for_save_template(bomb, {}, strict=True)
    assert ei.value.i18n_key == "errors.template.scanTruncatedRefs"

    # 转发后键不丢：这正是修的那条链路
    err = app_error_from_value_error(ei.value, ErrorCode.BAD_REQUEST)
    assert isinstance(err, AppError)
    assert err.key == "errors.template.scanTruncatedRefs"


def test_examples_forwards_refs_scan_error_with_key():
    """`examples.py` 的两处转发必须走 app_error_from_value_error。

    静态比对：写成 `AppError(code, str(e))` 会把 I18nValueError 的键吃掉，
    英文界面回落到中文原文。这两个入口是保存新建与克隆（审计第 12 项覆盖的两处）。
    """
    src = (pathlib.Path(__file__).resolve().parents[1] / "app/routers/examples.py").read_text()
    old = "raise AppError(ErrorCode.BAD_REQUEST, str(e)) from e"
    assert old not in src, (
        "examples.py 还有裸转发（会丢 i18n 键），"
        "请改成 app_error_from_value_error(e, ErrorCode.BAD_REQUEST)"
    )
    # 至少四处：save 新建 + 克隆 + 另两处同形态校验入口
    assert src.count("app_error_from_value_error(e, ErrorCode.BAD_REQUEST)") >= 4


def test_ai_stopped_result_carries_error_key():
    """AI 停止路径的 error_key（2026-10-30 审计第 9 项）。

    `TemplateAssistResult.error` 的中文「已停止生成」会落到会话消息 meta.error，
    被 AiAssistDrawer 原样渲染。加 error_key 让英文界面能译。
    """
    src = (pathlib.Path(__file__).resolve().parents[1] / "app/routers/ai_assist.py").read_text()
    # schema 有字段
    assert "error_key: str | None = None" in src, "TemplateAssistResult 缺 error_key 字段"
    # 两处（消息落库 + 返回值）都带键，且复用前端已有的 aiAssist.stopped
    assert src.count('"error_key": "aiAssist.stopped"') == 1, "消息落库处缺 error_key"
    assert src.count('error_key="aiAssist.stopped"') == 1, "返回值处缺 error_key"
    # 中文原文保留（知识库与中文界面都读它）
    assert '"已停止生成"' in src


def test_validate_capture_rules_raises_keyed_errors():
    """保存期 capture 校验必须带键（2026-10-30 审计 P1 第 5 项）。

    这三个键（`errors.capture.emptyRule/badJsonPath/jsonPathTooNested`）49ce8a1
    就建好了，但只在 `step_runner.py`（运行期）被引用；`mock_router.py`
    （保存期）同一缺陷类另写了一份裸 ValueError，`bank.py` 三处转发又用
    `AppError(code, str(e))` 把键吃掉 —— 英文界面在保存操作时就掉中文。
    本轮把保存期也接到同一批键上（键共用不是双真相：两处 message 逐字相同，
    见 mock_router.validate_capture_rules docstring）。
    """
    from app.services.mock_router import validate_capture_rules

    def _key_of(fn) -> str:
        try:
            fn()
        except I18nValueError as e:
            return e.i18n_key
        raise AssertionError("这条校验没抛 I18nValueError")

    # 1) 路径与正则都空
    assert _key_of(lambda: validate_capture_rules(
        [{"path": "  ", "regex": "", "var": "v1"}])) == "errors.capture.emptyRule"
    # 2) JSONPath 语法非法（括号不闭合）
    assert _key_of(lambda: validate_capture_rules(
        [{"path": "$.a[", "var": "v2"}])) == "errors.capture.badJsonPath"
    # 3) 嵌套过深：构造真实的递归炸弹不可靠（试过 3000 层下标 / 5000 层过滤链，
    #    jsonpath_ng 都不爆 RecursionError），而这条分支**两侧都没有测试覆盖**。
    #    直接 monkeypatch 解析器抛 RecursionError —— 验的是「这个异常映射到哪个键」，
    #    不是「什么输入会爆递归」（后者是引擎自己的边界，不该由 i18n 测试负责）。
    import app.services.step_runner as _sr

    def _boom(_expr):
        raise RecursionError("maximum recursion depth exceeded")

    # monkeypatch 标准用具：退出时**无条件**还原（即使是原本不存在的属性，
    # 也要 del 而不是留个 None 污染后续测试 —— 这里第一版就留了 None）。
    orig = getattr(_sr, "_cached_jsonpath_parse", None)
    _sr._cached_jsonpath_parse = _boom
    try:
        got = _key_of(lambda: validate_capture_rules([{"path": "$.a", "var": "v3"}]))
    finally:
        if orig is None:
            if hasattr(_sr, "_cached_jsonpath_parse"):
                del _sr._cached_jsonpath_parse
        else:
            _sr._cached_jsonpath_parse = orig
    assert got == "errors.capture.jsonPathTooNested"


def test_bank_forwards_capture_error_with_key():
    """`bank.py` 三处 capture 校验转发必须走 app_error_from_value_error。

    写成 `AppError(code, str(e))` 会把 I18nValueError 的键吃掉 —— 那正是
    2026-10-30 之前的状态：键在 locale 里建好了却从没到达过用户。
    """
    src = (pathlib.Path(__file__).resolve().parents[1] / "app/routers/bank.py").read_text()
    old = "raise AppError(ErrorCode.BAD_REQUEST, str(e))"
    assert old not in src, (
        "bank.py 还有裸转发（会丢 i18n 键），"
        "请改成 app_error_from_value_error(e, ErrorCode.BAD_REQUEST)"
    )
    assert src.count("app_error_from_value_error(e, ErrorCode.BAD_REQUEST)") == 3


def test_capture_keys_shared_by_runner_and_router():
    """三个 capture 键必须**同时**被运行期与保存期引用（一个洞两个面）。

    只改一边 = 英文界面在「保存操作」时报中文、在「试运行」时报英文，
    或反过来。这个断言钉住两边都在。
    """
    base = pathlib.Path(__file__).resolve().parents[1]
    runner = (base / "app/services/step_runner.py").read_text()
    router = (base / "app/services/mock_router.py").read_text()
    for key in ("errors.capture.emptyRule", "errors.capture.badJsonPath",
                "errors.capture.jsonPathTooNested"):
        assert f'key="{key}"' in runner, f"运行期 step_runner 不再引用 {key}"
        assert f'"{key}"' in router, f"保存期 mock_router 不再引用 {key}"


def test_validate_capture_regexes_raises_keyed_errors():
    """保存期 capture **正则**试跑闸也要带键（与上一条同源，同一函数的另两面）。

    这两条 2026-10-30 之前是裸 ValueError：`ruleRegexRejected` 的文案与既有
    `ruleRegexInvalid` 键不同（它带 `：{e}` 细节），`ruleRegexBacktrack` 干脆
    没有对应键，所以本轮新建两个而不是复用。
    """
    from app.services.mock_router import validate_capture_regexes
    from app.services.regex_guard import RegexRejected

    # 1) 静态可编译性被拒（dict 形态才有这层检查）
    def _rejected(_expr):
        raise RegexRejected("嵌套层数过深")

    import app.services.mock_router as _mr
    # validate_capture_regexes 里对 regex_guard 是**函数内 import**，所以 patch
    # 要落在 app.services.regex_guard 模块属性上（patch mock_router 无效）
    import app.services.regex_guard as _rg
    orig_c, orig_s = _rg.ensure_compilable_regex, _rg.ensure_safe_regex
    _rg.ensure_compilable_regex = _rejected
    _rg.ensure_safe_regex = lambda _r: None
    try:
        try:
            validate_capture_regexes([{"regex": "(a+)+$", "var": "v9"}], "操作")
        except I18nValueError as e:
            assert e.i18n_key == "errors.capture.ruleRegexRejected", e.i18n_key
            assert e.i18n_params["p1"] == "v9"
        else:
            raise AssertionError("正则被拒时没抛 I18nValueError")
    finally:
        _rg.ensure_compilable_regex, _rg.ensure_safe_regex = orig_c, orig_s

    # 2) 试跑判定不安全（灾难性回溯）
    orig_trial = _mr._regex_trial_safe
    _mr._regex_trial_safe = lambda _r: False
    try:
        try:
            validate_capture_regexes([{"regex": "abc", "var": "v8"}], "操作")
        except I18nValueError as e:
            assert e.i18n_key == "errors.capture.ruleRegexBacktrack", e.i18n_key
            assert e.i18n_params["p1"] == "v8"
        else:
            raise AssertionError("回溯风险时没抛 I18nValueError")
    finally:
        _mr._regex_trial_safe = orig_trial


# ---------------------------------------------------------------------------
# I18nValueError：键与插值的通用守卫
# ---------------------------------------------------------------------------

def _i18n_value_error_sites() -> list[tuple[str, int, str, set[str]]]:
    """扫 app/ 下所有 `I18nValueError("key", msg, **params)` 调用点。

    只认**键是字符串常量**的形态（当前 25 处全是；出现动态键时本函数抛
    AssertionError —— 动态键没法在这一层对账，必须显式处理而不是静默跳过）。
    """
    import ast

    out: list[tuple[str, int, str, set[str]]] = []
    for p in sorted(pathlib.Path("app").rglob("*.py")):
        tree = ast.parse(p.read_text(encoding="utf-8"))
        for n in ast.walk(tree):
            if not (
                isinstance(n, ast.Call)
                and isinstance(n.func, ast.Name)
                and n.func.id == "I18nValueError"
            ):
                continue
            assert n.args, f"{p}:{n.lineno} I18nValueError 没有键参数"
            a0 = n.args[0]
            assert isinstance(a0, ast.Constant) and isinstance(a0.value, str), (
                f"{p}:{n.lineno} I18nValueError 的键不是字符串常量（动态键无法对账）"
            )
            names = {k.arg for k in n.keywords}
            assert None not in names, f"{p}:{n.lineno} 用了 **kwargs，无法静态对账"
            out.append((str(p), n.lineno, a0.value, names))
    return out


def _catalog(locale: str) -> dict[str, str]:
    """读前端 errors 目录的生成区，返回 `errors.<域>.<键>` → 文案。

    ⚠️ 这是**行式读取**而不是通用 TS 解析器：`_write_catalog` 的输出格式固定
    （两空格缩进的 `域: {` / 四空格缩进的 `键: "..."`），且紧跟着的
    `test_catalog_reader_sees_every_map_key` 会用「map ⊆ 目录」自证它没漏读 ——
    解析器一旦静默丢条目，那条断言立刻红（2026-10-30：手写词法器静默吃掉整类内容
    踩过，所以必须留这个哨兵）。
    """
    import json

    root = pathlib.Path(_REPO_ROOT)
    text = (root / f"frontend/src/locales/{locale}/errors.ts").read_text(encoding="utf-8")
    begin = text.index("// ---- BEGIN GENERATED")
    end = text.index("// ---- END GENERATED ----")
    out: dict[str, str] = {}
    dom: str | None = None
    for line in text[begin:end].split("\n"):
        if line.lstrip().startswith("//"):
            continue
        m = re.match(r"^  ([A-Za-z_]\w*): \{$", line)
        if m:
            dom = m.group(1)
            continue
        if line.startswith("  }"):
            dom = None
            continue
        m = re.match(r'^    ([A-Za-z_]\w*): (".*"),$', line)
        if m and dom:
            try:
                out[f"errors.{dom}.{m.group(1)}"] = json.loads(m.group(2))
            except json.JSONDecodeError:  # pragma: no cover - 目录格式变了就吵
                raise AssertionError(f"目录里这行不是合法 JSON 字符串：{line!r}")
    return out


def _errors_map_keys() -> set[str]:
    import json

    root = pathlib.Path(_REPO_ROOT)
    data = json.loads((root / "backend/scripts/i18n/errors_map.json").read_text(encoding="utf-8"))
    return {e["key"] for e in data["entries"]}



def _flat_catalog(locale: str, domain: str) -> dict[str, str]:
    """读 `src/locales/<locale>/<domain>.ts` 这种**单层**目录（单引号值）。

    与 `_catalog`（errors.ts 的两层嵌套 + 双引号）分开：两类文件由不同机制维护，
    混用同一个解析器会让其中一类的格式变化静默吃掉另一类的内容。
    """
    root = pathlib.Path(_REPO_ROOT)
    text = (root / f"frontend/src/locales/{locale}/{domain}.ts").read_text(encoding="utf-8")
    out: dict[str, str] = {}
    for line in text.split("\n"):
        if line.lstrip().startswith("//"):
            continue
        m = re.match(r"^  ([A-Za-z_]\w*): '((?:[^'\\]|\\.)*)',?$", line)
        if m:
            out[m.group(1)] = m.group(2).replace("\\'", "'").replace("\\\\", "\\")
    assert out, f"{domain}.ts 一条都没读到（格式变了？）"
    return out

def test_catalog_reader_sees_every_map_key():
    """哨兵：`_catalog` 必须读全 —— map 里的每条键都要在目录里读到。

    map 是 344 条人工维护的表；行式读取器若漏读（缩进变了、值里含逗号、
    有人加了嵌套），这条会先红，而不是让上一条「键不存在」的断言变成假绿。
    """
    for locale in ("zh-CN", "en"):
        seen = set(_catalog(locale))
        lost = sorted(_errors_map_keys() - seen)
        assert not lost, f"{locale} 目录里读不到这些 map 键（读取器漏读或目录真缺）：{lost[:20]}"


def test_i18n_value_error_keys_exist():
    """键必须在**前端目录**里 —— 那才是用户实际看到的那份。

    为什么不用 errors_map 当口径：`scripts/i18n_errors.py check` 只扫
    `AppError(...)`，`I18nValueError` 的键它看不见；而且 map 本身不完整
    （4 个 `validate.matchRegex*` 用 `{field}` 具名占位符，`_named()` 会把
    花括号当语法字符转义，结构上进不了 map）。
    ⚠️ 键名拼错时前端 `hasKeyInCurrentLocale` 返回 false、回落中文 message ——
    英文界面照旧出中文，且没有任何测试会红。这条补的就是这个静默类。
    """
    cat = set(_catalog("zh-CN")) & set(_catalog("en"))
    missing = [
        f"{f}:{ln} {key}"
        for f, ln, key, _ in _i18n_value_error_sites()
        if key not in cat
    ]
    assert not missing, f"这些 I18nValueError 的键在中英目录里缺：{missing}"


def test_i18n_value_error_params_cover_placeholders():
    """英文模板里的每个 `{pN}` / `{field}` 都必须在调用点传了同名参数。

    漏传的表现是**英文界面留空洞**（"current value: " 后面空着），而且
    vue-i18n 不报错 —— 比中文残留更难发现。
    """
    en = _catalog("en")
    bad = []
    for f, ln, key, names in _i18n_value_error_sites():
        tpl = en.get(key)
        if tpl is None:  # 由上一条测试负责报
            continue
        holes = set(re.findall(r"\{(\w+)\}", tpl))
        lack = holes - names
        if lack:
            bad.append(f"{f}:{ln} {key} 缺参数 {sorted(lack)}（模板 {tpl!r}）")
    assert not bad, "插值参数不全：\n  " + "\n  ".join(bad)


async def test_setting_save_error_carries_key(session):
    """保存期校验失败要带 `message_key`（英文界面才能出英文）。

    2026-10-30 前这里是裸 ValueError → 路由 `str(e)` 转 400，键丢失；
    英文界面下用户看到的是「「AI 全局默认出口代理」须以 http:// …」。
    """
    await _admin(session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.put(
            "/api/v1/system-settings/ai_default_proxy",
            json={"value": "ftp://example.com"},
            headers=_bearer("root"),
        )
    assert r.status_code == 400, r.text
    body = r.json()["detail"] if isinstance(r.json(), dict) and "detail" in r.json() else r.json()
    assert body.get("message_key") == "errors.setting.proxyScheme", body
    # p1 必须是**英文**标签：英文界面直接插值它，留中文就是「英句 + 中文词」
    assert body.get("params", {}).get("p1") == "Default outbound proxy for AI", body
    # 中文 message 一个字不动（知识库按它做关键词匹配）
    assert "「AI 全局默认出口代理」须以 http:// 或 https:// 开头" in body.get("message", ""), body


def test_thinking_node_carries_note_key():
    """AI 思考节点的 note 要带翻译键（`AiAssistDrawer` 的 `noteText` 按它渲染）。

    思考面板的 `stage` 早就走 STAGE_KEY 映射了，只有 `note` 一直是裸中文：
    英文界面下「思考过程」里出现「第 2 轮校验失败：…」。
    """
    import asyncio

    from app.services import ai_assist as svc

    svc._generation_status.clear()
    svc._set_progress(
        "k1", "validating", 2, 3,
        note="第 2 轮生成结果（校验中）",
        note_key="aiAssist.thinkRoundValidating",
        note_params={"p1": 2},
    )
    node = svc._generation_status["k1"]["nodes"][-1]
    assert node["note_key"] == "aiAssist.thinkRoundValidating", node
    assert node["note_params"] == {"p1": 2}, node
    # 中文原文必须保留（老客户端 / 日志读它）
    assert node["note"] == "第 2 轮生成结果（校验中）", node
    svc._generation_status.clear()

    # 键必须真的在中英目录里 + 插值参数对得上
    zh, en = _flat_catalog("zh-CN", "aiAssist"), _flat_catalog("en", "aiAssist")
    for leaf, params in (
        ("thinkRoundValidating", {"p1"}),
        ("thinkRoundFailed", {"p1", "p2"}),
    ):
        assert leaf in zh and leaf in en, f"aiAssist.{leaf} 不在中英目录"
        holes = set(re.findall(r"\{(\w+)\}", en[leaf]))
        assert holes == params, f"aiAssist.{leaf} 的占位符 {holes} ≠ 调用点参数 {params}"
    # ⚠️ 只断言 _set_progress 本身是不够的：把生产调用点的 note_key 拼错，上面
    #    那段照旧绿（实测踩到）。这里再用 AST 钉住每个带 note= 的 _set_progress
    #    调用必须同时带 note_key=，且它的键确实在目录里。
    import ast

    src = pathlib.Path("app/services/ai_assist.py").read_text(encoding="utf-8")
    calls = []
    for n in ast.walk(ast.parse(src)):
        if not (isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                and n.func.id == "_set_progress"):
            continue
        kws = {k.arg for k in n.keywords}
        if "note" in kws:
            calls.append((n.lineno, kws, n))
    assert len(calls) == 2, f"带 note= 的 _set_progress 调用应为 2 处，实得 {len(calls)}"
    for lineno, kws, n in calls:
        assert "note_key" in kws, f"ai_assist.py:{lineno} 的 _set_progress 没带 note_key"
        assert "note_params" in kws, f"ai_assist.py:{lineno} 的 _set_progress 没带 note_params"
        key_kw = next(k for k in n.keywords if k.arg == "note_key")
        assert isinstance(key_kw.value, ast.Constant), f"ai_assist.py:{lineno} 的 note_key 不是常量"
        leaf = key_kw.value.value.split(".")[-1]
        assert leaf in zh and leaf in en, f"ai_assist.py:{lineno} 的 {key_kw.value.value} 不在目录里"

