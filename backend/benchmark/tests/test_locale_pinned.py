"""用例集有**未声明的 locale 前提**（审计 B3，2026-10-15）。

`_build_validation_context` 不传 `faker_locale` → 用 `faker_locales.DEFAULT_LOCALE`
（zh_CN）；生产链路传 `project.faker_locale`。而 4 条参考模板的断言硬依赖中文
（`[\\u4e00-\\u9fa5]`、`^1\\d{10}$`）——intent 也写的是「随机中文姓名」。

于是：只要被评项目 locale ≠ zh_CN，这 4 条就是把 zh_CN 的结果当通过。
实测 4/30 ≈ 11% 的偏乐观，而用例文件里 `grep locale` **零命中**——这个前提
从未被写下来。修法不是「改判定」，而是**把前提显式化并钉住**。
"""

import inspect
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # backend/


def test_validation_context_accepts_an_explicit_faker_locale():
    from app.services.ai_assist import _build_validation_context

    sig = inspect.signature(_build_validation_context)
    assert "faker_locale" in sig.parameters, "必须能显式指定 locale"


def test_assist_accepts_an_explicit_faker_locale():
    from app.services.ai_assist import assist

    assert "faker_locale" in inspect.signature(assist).parameters


def test_benchmark_pins_the_locale_explicitly():
    """基准必须**显式**传 locale，而不是靠 DEFAULT_LOCALE 的隐式默认。

    隐式默认一旦被上游改掉，30 条用例的判定会静默漂移——这类漂移正是
    「口径悄悄变了」的典型形态。
    """
    from benchmark import runner

    src = inspect.getsource(runner.run_template_case)
    assert "faker_locale" in src, "基准跑模板用例时必须显式钉住 locale"


def test_pinning_en_us_actually_changes_the_faker_namespace():
    """证伪性检查：locale 真的是**有效**参数，不是摆设。"""
    from app.services.ai_assist import _build_validation_context

    zh = _build_validation_context(None, None, faker_locale="zh_CN")
    en = _build_validation_context(None, None, faker_locale="en_US")

    assert zh["faker"].name() != en["faker"].name()
