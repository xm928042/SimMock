"""哈希 / 编解码 / JWT 相关函数。"""

from __future__ import annotations

import base64
import binascii
import hashlib
import urllib.parse
from typing import Any

import jwt as pyjwt


def _to_bytes(value: Any) -> bytes:
    """把字符串或 bytes 都转 bytes，方便统一处理。"""
    if isinstance(value, bytes):
        return value
    return str(value).encode("utf-8")


def md5(value: Any) -> str:
    return hashlib.md5(_to_bytes(value)).hexdigest()


def sha1(value: Any) -> str:
    return hashlib.sha1(_to_bytes(value)).hexdigest()


def sha256(value: Any) -> str:
    return hashlib.sha256(_to_bytes(value)).hexdigest()


def base64_encode(value: Any) -> str:
    return base64.b64encode(_to_bytes(value)).decode("ascii")


def base64_decode(value: Any) -> str:
    """返回 utf-8 解码后的字符串；非 utf-8 字节保留为 latin-1 字符。"""
    raw = base64.b64decode(_to_bytes(value))
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


def url_encode(value: Any) -> str:
    return urllib.parse.quote(str(value), safe="")


def url_decode(value: Any) -> str:
    return urllib.parse.unquote(str(value))


def hex_encode(value: Any) -> str:
    return binascii.hexlify(_to_bytes(value)).decode("ascii")


def hex_decode(value: Any) -> str:
    raw = binascii.unhexlify(str(value))
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


def jwt_encode(payload: dict, secret: str, algorithm: str = "HS256") -> str:
    return pyjwt.encode(payload, secret, algorithm=algorithm)


def jwt_decode(token: str, secret: str, algorithm: str = "HS256") -> dict:
    return pyjwt.decode(token, secret, algorithms=[algorithm])


def export() -> dict[str, object]:
    return {
        "md5": md5,
        "sha1": sha1,
        "sha256": sha256,
        "base64_encode": base64_encode,
        "base64_decode": base64_decode,
        "url_encode": url_encode,
        "url_decode": url_decode,
        "hex_encode": hex_encode,
        "hex_decode": hex_decode,
        "jwt_encode": jwt_encode,
        "jwt_decode": jwt_decode,
    }
