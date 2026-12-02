"""Path 自动补 '/' 的纯 schema 测试（不依赖数据库）。

跑法：cd backend && .venv/bin/pytest tests/test_api_path_normalize.py --noconftest -q
"""
import pytest
from pydantic import ValidationError

from app.schemas.api import ApiCreate, ApiUpdate


def test_create_path_without_leading_slash_gets_one():
    assert ApiCreate(method="GET", path="hello").path == "/hello"


def test_create_path_with_leading_slash_kept():
    assert ApiCreate(method="GET", path="/hello").path == "/hello"


def test_create_path_is_stripped():
    assert ApiCreate(method="GET", path="  hello  ").path == "/hello"


@pytest.mark.parametrize("blank", ["", "   ", "\t\n"])
def test_create_blank_path_rejected(blank):
    with pytest.raises(ValidationError, match="path 不能为空"):
        ApiCreate(method="GET", path=blank)


def test_update_path_without_leading_slash_gets_one():
    assert ApiUpdate(path="hello").path == "/hello"


def test_update_blank_path_rejected():
    with pytest.raises(ValidationError, match="path 不能为空"):
        ApiUpdate(path="   ")


def test_update_explicit_null_path_rejected():
    with pytest.raises(ValidationError, match="path 不能为空"):
        ApiUpdate(path=None)


def test_create_path_length_is_checked_after_prefixing():
    with pytest.raises(ValidationError, match="path 长度不能超过 255"):
        ApiCreate(method="GET", path="a" * 255)


def test_create_path_max_length_accepted():
    path = "/" + "a" * 254
    assert ApiCreate(method="GET", path=path).path == path


def test_update_path_length_is_checked_after_prefixing():
    with pytest.raises(ValidationError, match="path 长度不能超过 255"):
        ApiUpdate(path="a" * 255)

def test_create_double_slash_is_kept():
    assert ApiCreate(method="GET", path="//x").path == "//x"


def test_create_fullwidth_space_is_stripped():
    assert ApiCreate(method="GET", path="\u3000hello\u3000").path == "/hello"


def test_create_root_path_is_kept():
    assert ApiCreate(method="GET", path="/").path == "/"


def test_update_existing_leading_slash_kept():
    assert ApiUpdate(path="/hello").path == "/hello"


def test_create_256_with_leading_slash_rejected():
    with pytest.raises(ValidationError, match="path 长度不能超过 255"):
        ApiCreate(method="GET", path="/" + "a" * 255)
