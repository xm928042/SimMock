"""后端 i18n 语言谈判、归一化与决议优先级测试。"""

from __future__ import annotations

import pytest

from app.i18n import (
    DEFAULT,
    SUPPORTED,
    default_example_name,
    default_faker_locale_for,
    match_supported_locale,
    negotiate_locale,
    normalize_locale_tag,
    parse_accept_language,
    parse_stored_locale,
    resolve_request_locale,
)


def test_supported_and_default_contract():
    assert SUPPORTED == ("zh-CN", "en")
    assert DEFAULT == "en"


@pytest.mark.parametrize(
    ("raw", "want"),
    [
        ("zh-CN", "zh-cn"),
        ("zh_CN", "zh-cn"),
        ("  en_GB  ", "en-gb"),
        ("zh_Hans_CN", "zh-hans-cn"),
        ("", ""),
        (None, ""),
    ],
)
def test_normalize_locale_tag(raw, want):
    assert normalize_locale_tag(raw) == want


@pytest.mark.parametrize(
    ("tag", "want"),
    [
        ("zh-CN", "zh-CN"),
        ("zh_CN", "zh-CN"),
        ("zh", "zh-CN"),
        ("zh-TW", "zh-CN"),
        ("zh_HK", "zh-CN"),
        ("zh-Hans", "zh-CN"),
        ("zh-Hant-TW", "zh-CN"),
        ("yue-HK", "zh-CN"),
        ("en", "en"),
        ("en-US", "en"),
        ("en_GB", "en"),
        ("EN-au", "en"),
        ("ja-JP", None),
        ("de-DE", None),
        ("fr", None),
        ("*", None),
        ("", None),
        (None, None),
    ],
)
def test_match_supported_locale(tag, want):
    assert match_supported_locale(tag) == want


@pytest.mark.parametrize(
    ("header", "want"),
    [
        (None, "en"),
        ("", "en"),
        ("   ", "en"),
        ("zh-CN,zh;q=0.9,en;q=0.8", "zh-CN"),
        ("zh_CN,en_US;q=0.8", "zh-CN"),
        ("zh-TW,en-US;q=0.9", "zh-CN"),
        ("yue-HK,en;q=0.8", "zh-CN"),
        ("en-US,en;q=0.9,zh;q=0.8", "en"),
        ("en_GB,zh_CN;q=0.9", "en"),
        # 非中英首选时继续看次选
        ("ja-JP,zh-CN;q=0.9", "zh-CN"),
        ("ms-MY,zh;q=0.8,en;q=0.7", "zh-CN"),
        ("ja-JP,en-US;q=0.9", "en"),
        # 全部非中英时统一兜底 en
        ("ja-JP", "en"),
        ("de-DE,fr-FR;q=0.9,es-ES;q=0.8", "en"),
        ("ko-KR;q=0.9,ru-RU;q=0.8", "en"),
        # q 权重排序
        ("en-US;q=0.5,zh-CN;q=0.9", "zh-CN"),
        ("zh-CN;q=0.5,en-US;q=0.9", "en"),
        # q=0 明确拒绝：拒绝中文后即使次选仅剩非中英也应避开中文
        ("zh-CN;q=0,fr;q=1", "en"),
        ("en-US;q=0,zh-CN;q=0.8", "zh-CN"),
        ("en-US;q=0,fr;q=1", "zh-CN"),
        # 畸形 q / NaN / inf / 负值不崩溃
        ("zh-CN;q=abc,en-US;q=0.8", "en"),
        ("zh-CN;q=nan,en-US;q=0.8", "en"),
        ("zh-CN;q=inf,en-US;q=0.8", "en"),
        ("zh-CN;q=-0.5,en-US;q=0.8", "en"),
        (",,,", "en"),
    ],
)
def test_parse_accept_language(header, want):
    assert parse_accept_language(header) == want


def test_negotiate_locale_with_rejected():
    assert negotiate_locale(["ja-JP", "fr-FR"]) == "en"
    assert negotiate_locale(["en-US", "zh-CN"], rejected={"en"}) == "zh-CN"
    assert negotiate_locale(["fr-FR"], rejected={"en"}) == "zh-CN"


@pytest.mark.parametrize(
    ("raw", "want"),
    [
        ("zh-CN", "zh-CN"),
        ("en", "en"),
        ("  zh-CN  ", "zh-CN"),
        ("EN", None),
        ("zh_CN", None),
        ("fr", None),
        ("", None),
        (None, None),
    ],
)
def test_parse_stored_locale(raw, want):
    assert parse_stored_locale(raw) == want


def test_resolve_request_locale_precedence():
    assert resolve_request_locale(
        explicit="zh-TW", user_locale="en", accept_language="en-US",
    ) == "zh-CN"
    assert resolve_request_locale(
        explicit="fr", user_locale="zh-CN", accept_language="en-US",
    ) == "zh-CN"
    assert resolve_request_locale(
        explicit=None, user_locale="en", accept_language="zh-CN",
    ) == "en"
    assert resolve_request_locale(
        explicit=None, user_locale=None, accept_language="zh-CN,en;q=0.8",
    ) == "zh-CN"
    assert resolve_request_locale(
        explicit=None, user_locale=None, accept_language="ja-JP",
    ) == "en"
    assert resolve_request_locale() == "en"


def test_default_faker_locale_for():
    assert default_faker_locale_for("zh-CN") == "zh_CN"
    assert default_faker_locale_for("zh-TW") == "zh_CN"
    assert default_faker_locale_for("en") == "en"
    assert default_faker_locale_for("en-US") == "en"
    assert default_faker_locale_for("ja-JP") == "en"
    assert default_faker_locale_for(None) == "en"


def test_default_example_name():
    assert default_example_name("zh-CN") == "默认响应"
    assert default_example_name("zh") == "默认响应"
    assert default_example_name("en") == "Untitled"
    assert default_example_name("ja-JP") == "Untitled"
