"""URL 脱敏：剥 userinfo、遮敏感 query 值。

step_runner 曾把 http_url 原样写进 request_logs.steps_detail，失败 warning 里
也带完整 URL，而 http_url 允许 userinfo 与任意 query，于是
https://user:pass@host/ 与 ?api_key=... 会明文落库。日志与明细共用这一个函数，
避免两处口径漂移。

覆盖范围有限，别当通用凭据清洗器用：只处理 userinfo、命中 `_SENSITIVE`
的 query 值，以及路径里的 `;name=value` 矩阵参数；fragment 不覆盖。解析失败时
退化为 redact_text 的文本级掩码（至少不把 userinfo/token 原样吐回）。
"""
from __future__ import annotations

import json
import csv
import io
import re
import unicodedata
from functools import lru_cache
from typing import Any
from urllib.parse import (
    parse_qsl,
    quote,
    unquote,
    urlencode,
    urlsplit,
    urlunsplit,
)

# query 参数名 → 该参数的值是否算凭据。判定只做「参数名精确匹配（小写）」，
# 不做子串包含：子串包含会把 keyword/tokenizer/session 这类正常业务参数
# 一起吃掉，排障时日志失真同样有害。代价是 X-Api-Key 这类变形写法收不全，
# 故下面把常见变形逐个显式列出。
_SENSITIVE = {
    # —— 简报基线词表（一字不改，全部保留）——
    "api_key", "apikey", "key", "token", "access_token", "password",
    "passwd", "pass", "pass_word", "pwd", "secret", "signature", "auth",
    # —— 在基线之上补充的高危项 ——
    # OAuth / Bearer：口令最常见的直传形态，基线里的 auth 拦不住全称
    "authorization", "auth_token", "bearer",
    # 通用凭据容器名（父级审查点名的漏项）
    "credential", "credentials",
    # secret 家族变体：云厂商/IM 惯例把 secret 拼在 client/app/secret_ 后面
    "client_secret", "clientsecret", "app_secret", "appsecret",
    "api_secret", "apisecret", "secret_key", "secretkey",
    # token 家族：refresh/id/session/api token 与 api_key 同级敏感
    "refresh_token", "id_token", "session_token", "sessiontoken",
    "api_token", "apitoken", "sso_token", "private_token",
    # 会话票据：拿到即可冒用会话，等价于口令
    "session_id", "sessionid", "jsessionid",
    # 密钥与证书：形似噪声但泄露即失守
    "private_key", "privatekey", "passphrase", "jwt",
    # AK/SK 形态（云厂商签名凭证）
    "access_key", "accesskey", "access_key_id", "accesskeyid",
    "secret_access_key", "secretaccesskey",
    # 签名简写：部分网关用 sig 而非 signature；x_sign/hash 是回调签名常见键
    "sig", "x_sign", "x-sign", "hash",
    # 签名：支付宝/微信 v2 支付的签名参数名就是 sign（本产品对接的支付域内
    # 高频形态），与 signature 同义但拼写不同，漏掉即漏掉支付回调的签名字段
    "sign",
    # 一次性口令：短时效但可完成登录/支付
    "otp", "totp",
    # header 形态落到 query 的常见写法（含云厂商签名四件套）
    "x-api-key", "x_api_key", "x-auth-token", "x_auth_token",
    "x-mock-token", "x_mock_token",
    "x-amz-signature", "x-amz-credential", "x-amz-security-token",
    # CSRF 令牌：会话绑定，泄露等于把会话交出去
    "csrf_token", "csrftoken",
    # 中文键：URL query / 文本里同样常见
    "密码", "口令", "密钥", "秘钥", "令牌", "凭证", "签名", "会话", "私钥",
}

# 泛化容器名：`value=...`、`body=...` 本身不是凭据（`value=100`、`response: 200`
# 是正常文案/SQL），只有值像高熵凭据时才掩码。放独立集合，避免把正常
# `SELECT ... WHERE value = 100` 打码（R6 P2-3）。
# SQL 常见表别名：u.key / t1.sign / c.hash 是列引用，不是凭据。
# x.sign / db.key / v1.key / id.hash 不在白名单，仍按凭据掩码。
_STRUCTURED_ALIASES = {"a", "t"}
_SQL_ALIASES = {
    "a", "t", "u", "s", "b", "e", "c", "o",
    "t1", "t2", "u1", "u2", "c1", "c2", "o1", "o2",
}
_GENERIC_CONTAINERS = {
    "value", "body", "params", "request", "response", "items", "properties",
}


_CTRL_CHARS = r"\x00-\x08\x0b\x0c\x0e-\x1f\x7f"

_MATRIX_RE = re.compile(
    # 矩阵参数不只 ; 分隔：& 在 path 里也合法（R25 P1）；键名放宽到 Unicode，
    # 分隔符兼容 =/:/%3D/%3A，并支持 %253D 等多重编码（调用方先解 3 轮）。
    # 非空白控制字符也当分隔符（R36 P1）：%00 解码后不能把后面的 pwd= 吞掉。
    rf"((?:;|%3B|&|%26|\?|%3F|\uFF1B|\uFF06|%EF%BC%9B|%EF%BC%86|[{_CTRL_CHARS}]))\s*"
    rf"([^;&#\s=:\uFF1D\uFF1A{_CTRL_CHARS}]+(?:\s+[^;&#\s=:\uFF1D\uFF1A{_CTRL_CHARS}]+)*?)\s*"
    rf"(?:=|%3D|:|\uFF1A|\uFF1D)([^;&#\uFF1B\uFF06{_CTRL_CHARS}]+)",
    re.IGNORECASE | re.UNICODE,
)

_BARE_PAIR_RE = re.compile(r"(?<![A-Za-z0-9_.%~-])([^/=&?#;\s%]{1,64})[=:：＝﹕∶](?!=)([^/&?#;\s]+)")


def _redact_bare_pair(m: re.Match[str]) -> str:
    return f"{m.group(1)}=***" if is_sensitive_key(m.group(1)) else m.group(0)


def _redact_matrix(m: re.Match[str]) -> str:
    if redact_key(m.group(2)) == "***" or is_sensitive_value(m.group(2), m.group(3)):
        return f"{m.group(1)}{m.group(2)}=***"
    # 值里可能再嵌 URL/query 凭据（;next=https://x?token=...），补一层文本掩码。
    # 只在确实像 URL/query/userinfo 时做，避免把 sort=created_at:desc 误判。
    value = m.group(3)
    if "://" in value or "?" in value or "@" in value:
        safe = redact_text(value)
        if safe != value:
            return f"{m.group(1)}{m.group(2)}={safe}"
    return m.group(0)


def redact_url(raw: str | None) -> str:
    """返回可安全落日志/落库的 URL 形态：去 userinfo，敏感 query 值打码。

    解析失败（ValueError，如畸形 IPv6 字面量）时**原样返回 raw** 而非空串：
    脱敏是日志侧的防护，不是业务正确性的一环；让一条畸形 URL 变成空串会让
    排障时凭空多一个「URL 丢了」的假象，而原样返回最坏情况只是这次脱敏
    失效——漏一条日志，远好过把可定位的信息从日志里抹掉。
    """
    # 掩码用的转义函数：只把 `*` 追加进 safe，其余照常转义。
    # 为什么不用 urlencode 的默认 quote_plus：`*` 不在 Python quote 的
    # 始终安全集（ascii_letters+digits+'_.-~'）里，默认与 quote_via=quote
    # 都会把 `***` 渲染成 `%2A%2A%2A`，日志里搜 `***` 搜不到、可读性也差。
    # 为什么不用「原样输出」的 quote_via：那会让 %0A 变回真换行、裸空格
    # 破坏日志行结构，等于给出 log forging 的口子。只放开 `*` 是最小面。
    def _quote_keep_mask(s, safe="", encoding=None, errors=None):
        return quote(s, safe=safe + "*:",
                     encoding=encoding or "utf-8", errors=errors or "strict")

    if not raw:
        return ""
    try:
        parts = urlsplit(raw)
        if not parts.scheme or not parts.netloc:
            # 相对 URL / 无 host（/x?pwd=...、https:///x?pwd=...）仍可能带
            # 敏感 query；退化为路径矩阵脱敏，不能原样返回。
            return redact_path(raw)
        netloc = parts.netloc.rsplit("@", 1)[-1]      # 剥 userinfo
        path = _escape_control_chars(_redact_matrix_path(parts.path))
        pairs = parse_qsl(parts.query, keep_blank_values=True)
        if pairs:
            q = urlencode(
                [
                    (
                        redact_key(k),
                        "***"
                        if redact_key(k) == "***" or is_sensitive_value(k, v)
                        else (redact_text(v) or v),
                    )
                    for k, v in pairs
                ],
                quote_via=_quote_keep_mask,
            )
        else:
            q = parts.query
        frag = redact_text(parts.fragment) if parts.fragment else parts.fragment
        return urlunsplit((parts.scheme, netloc, path, q, frag))
    except ValueError:
        # 爆炸半径（CPython 3.13 实测，两条独立触发路径，都会让 return raw
        # 把带 userinfo 与 token 的**整条 URL 原样**吐回，即本次脱敏彻底失效）：
        #
        # 1) NFKC netloc 守卫（**更易达，优先看这条**）。只要 NFKC 归一后的
        #    netloc 含分隔符，urlsplit 就抛 ValueError。实测全角冒号 U+FF1A：
        #      "https://cbuser：cbpass@example.com/x?api_key=AKIA_LEAK"
        #      -> ValueError: netloc '...' contains invalid characters under
        #         NFKC normalization -> redact_url 原样返回，AKIA_LEAK 在里面
        #    全角 ＠ U+FF20 同理。仅当归一后不含分隔符才静默通过
        #    （如全角字母 "https://ｅxample.com" 会正常脱敏）。
        #    易达原因：用户从中文输入法/网页复制一个带全角 `：`/`＠` 的地址
        #    就会触发，不需要构造畸形 URL。
        #    且它不需要任何异常路径配合：entry["url"] 在 execute_steps_detailed
        #    里早于 execute_operation 赋值，同一个 URL 过不了 _safe_url
        #    （urlparse 同样抛 -> _safe_url 返 False）而走**常规** AppError
        #    失败路径 append，照样落进 request_logs.steps_detail。
        # 2) 畸形 IPv6 字面量，如 "https://cbuser:cbpass@[::1/x?api_key=AKIA_LEAK"
        #    -> ValueError: Invalid IPv6 URL -> 原样返回。
        #
        # 不原样返回：畸形 URL 里的 userinfo/token 会整条落库（R4 实测全角
        # 冒号即可触发）。退化为文本级掩码，结构可能不再可解析，但凭据不再
        # 外泄；纯文本/日志展示仍能看出这是哪条 URL。
        return redact_text(raw)


# 文本级凭据兜底（不依赖 URL 可解析）。用于 redact_url 的解析失败分支与
# steps_detail 的 url/error/sql 等自由文本：畸形 URL、异常消息、SQL 片段里
# 同样可能出现 user:pass@ 与 password=...。
_CRED_TEXT_RE = re.compile(
    r"(?<![A-Za-z0-9._%+-])([A-Za-z0-9._%+-]+[：:][^\s@/]+)@"
)
_TEXT_PAIR_RE = re.compile(
    # name/sep/value 都允许 JSON 引号：steps_detail 的 error 里常内嵌
    # `{"password":"S1"}`，旧模式只认裸键，导致 JSON 文本整段漏掩码。
    r'(?P<name>["\']?(?:[^\W\d_]|[\u4e00-\u9fff]|%)[\w.\[\]%\-]{0,63}["\']?)'
    r'(?P<sep>\s*[=:＝]\s*)'
    # `:request.query.h` 这类绑定占位不是凭据：掩掉会让前端的
    # mayHaveBindPlaceholder 失配，试运行不再弹上下文框（R8 P2-2）。
    # 值里排除 `{ } [ ]`：否则 `{"data":{"password":"X"}}` 会先被 `data`
    # 把内层键当值吞掉，re.sub 从内层键之后继续扫，嵌套首键永久逃逸。
    r"(?P<value>(?!:)(?:\"[^\"]*\"|'[^']*'|[^\s,;&?{}\[\]]*))"
)


_JSON_VALUE_PAIR_RE = re.compile(
    r'(?P<name>["\']?(?:[^\W\d_]|[\u4e00-\u9fff]|%)[\w.\[\]%\-]{0,63}["\']?)'
    r'(?P<sep>\s*:\s*)'
    r'(?P<value>\{[^{}]*\}|\[[^\[\]]*\])',
    re.DOTALL,
)

_SENSITIVE_COMPACT = {k.replace("_", "") for k in _SENSITIVE}
_COMPACT_SUBSTRINGS = (
    "pwd", "password", "passwd", "passphrase", "secret", "token", "apikey",
    "accesskey", "privatekey", "signature", "credential", "sessionid",
    "csrftoken", "accesstoken", "idtoken", "refreshtoken", "clientsecret",
)

# user:pass（无 @ 的异常文本，如 "connect cbuser:cbpass failed"）。排除常见
# 标签与 URL scheme，避免把 "error: failed" 之类正常文案整段吃掉。
_HASH_ALGOS = {"sha1", "sha256", "sha512", "md5", "blake2b", "blake2s"}
_CRED_PAIR_RE = re.compile(r"""(?<![A-Za-z0-9._%+<])(?<!</)(?=[A-Za-z0-9._%+-]*[A-Za-z])([A-Za-z0-9._%+-]{2,})[：:]([^\s@/&;,'"<>:>]{3,})""")
_AUTH_SCHEME_RE = re.compile(
    r"(?i)(?:\b(authorization|proxy-authorization)\s*[:=]\s*)?"
    r"\b(bearer|basic|token|digest)\s+[A-Za-z0-9._~+/=-]{8,}"
)
_CN_PAIR_RE = re.compile(
    r'(?P<name>"?(?:密码|口令|密钥|秘钥|令牌|凭证|签名|会话|私钥)"?)'
    r'(?P<sep>\s*[=:：]\s*)'
    r'(?P<value>\"[^\"]*\"|\'[^\']*\'|[^\s,;&?}]+)'
)
_NON_CRED_LABELS = {
    "http", "https", "mysql", "postgres", "postgresql", "redis", "sqlite",
    "error", "warning", "detail", "message", "time", "code", "status", "type",
    "file", "line", "host", "port", "url", "path", "select", "where",
    # JSON Schema / 模板提示里的「键:值」不是凭据；误掩码会把
    # `required:false`、`default:...` 这类可操作文案变成 ***。
    "required", "optional", "nullable", "default", "min", "max",
    # 算法名本身不是凭据；具体摘要值由 _HASH_ALGOS 的十六进制判定放行。
    "algo", "algorithm",
    # 排序/分页不是凭据；避免 order=id:desc 被当成 user:pass（R35 P2-1）。
    "id", "uid", "name", "asc", "desc", "created", "updated", "page", "size",
    "minlength", "maxlength", "pattern", "enum", "const", "example",
    "description", "title", "additionalproperties", "uuid", "urn", "timestamp",
    "ref", "schema", "format", "mode", "kind", "method",
    # 排序/时间枚举：`sort=created_at:desc` 不是凭据，掩掉会丢排障信息。
    "sort", "order", "direction", "created_at", "updated_at",
}


def _normalized_key(name: str, flat: bool = False) -> str:
    text = unicodedata.normalize("NFKC", name)
    text = re.sub(r"[\u200b-\u200f\u2060\ufeff\x00-\x1f\x7f]", "", text)
    text = text.strip().strip("\"'").lower().replace("-", "_")
    # 三重编码（sign%25255B%25255D）要能解到 sign。
    for _ in range(3):
        decoded = unquote(text)
        if decoded == text:
            break
        text = decoded
    if not flat and "." in text:
        text = text.rsplit(".", 1)[-1]
    # sign[0][x] / sign[0][x][y]：循环剥掉所有尾部下标，不能只剥一层。
    for _ in range(8):
        stripped = re.sub(r"\[[^\]]*\]$", "", text)
        if stripped == text:
            break
        text = stripped
    return text.strip().strip("/").rstrip("_-~")


def _key_is_sensitive(key: str) -> bool:
    return key in _SENSITIVE or key in _SENSITIVE_COMPACT


def _redact_key_uncached(raw: str) -> str:
    decoded = raw
    for _ in range(3):
        # 键名不用 unquote_plus：`sign+type` 里的 + 不是空格，否则会误伤。
        nxt = unquote(decoded)
        if nxt == decoded:
            break
        decoded = nxt
    parts = [p for p in re.split(r"[;&\n\t ：﹕∶]+", decoded) if p]
    if len(parts) == 1 and not any(
        sep in decoded
        for sep in ("=", ":", "＝", "：", "﹕", "∶", ";", "&", "；", "＆")
    ):
        # 纯键名（password / public_key）保持原样，只掩 value。
        return raw
    for part in parts:
        left = part
        for sep in ("=", ":", "＝", "：", "﹕", "∶"):
            if sep in part:
                left = part.split(sep, 1)[0]
                break
        if is_sensitive_key(left.strip()):
            return "***"
    # R24 P2-1：`filename=password=hunter2` 的凭据在第二个分隔符右侧；
    # 逐段再查一次，任一段命中就把整键掩掉。
    for part in parts:
        for seg in re.split(r"[=:＝：﹕∶]", part):
            if seg and is_sensitive_key(seg.strip()):
                return "***"
    return raw


@lru_cache(maxsize=4096)
def _redact_key_cached(raw: str) -> str:
    return _redact_key_uncached(raw)


def redact_key(key: Any) -> str:
    """键名本身可能携带编码后的凭据：`password%3Dhunter2`。

    查询串/JSON object key/multipart part name 只掩 value 不够——键里的
    `password=hunter2` 会原样落库并被 viewer 读到。键名解码后有敏感片段时
    整键替换为 `***`；纯键名（password）保持原样，只掩其 value。
    """
    raw = key if isinstance(key, str) else str(key)
    if len(raw) <= 256:
        return _redact_key_cached(raw)
    return _redact_key_uncached(raw)


def _is_sensitive_key_uncached(
    name: str,
    flat: bool = False,
    sql_alias: bool = False,
    json_alias: bool = False,
    compact_fallback: bool = True,
) -> bool:
    if flat:
        return _key_is_sensitive(_normalized_key(name, True))
    # 先解码再切段：urlencoded 的 user%2Epassword / user%5Bpassword%5D
    # 与 multipart 的 unquote 口径一致，否则编码形式绕过词表。
    decoded = str(name)
    for _ in range(10):
        # 键名不用 unquote_plus：`sign+type` 里的 + 不是空格，否则会误伤。
        nxt = unquote(decoded)
        if nxt == decoded:
            break
        decoded = nxt
    # 全角点/全角括号先 NFKC 再切段，否则 `user．password` 整段不命中。
    decoded = unicodedata.normalize("NFKC", decoded)
    # `user+password` 在表单/query 里是空格分隔；一并当路径分隔符，
    # 避免只掩后半段或整段漏掉。
    parts = [p for p in re.split(r"[.\[\]\s+;&]+", decoded) if p]
    # 配置项名不是凭据：password_policy / token_expire / secret_enabled。
    last_token = re.split(r"[_\-\s]+", parts[-1].lower())[-1] if parts else ""
    if last_token in {
        "policy", "enabled", "enable", "expire", "expires", "expiry",
        "min_length", "max_length", "required", "strength", "hint", "length",
        "count", "total", "num", "number",
    }:
        return False
    for idx, part in enumerate(parts):
        part_norm = _normalized_key(part, flat=True)
        if not _key_is_sensitive(part_norm):
            continue
        # SQL 表别名 a.key / t.sign 不是凭据；user.password / data.token 是。
        prev_norm = _normalized_key(parts[idx - 1], flat=True) if idx else ""
        if part_norm in {"key", "sig", "sign", "hash"} and idx > 0:
            # 只放过明确的 SQL/对象别名 a.key / t.sign / public.key；
            # db.key / id.hash / v1.key 是真实凭据字段，不能因短前缀放过。
            if sql_alias:
                aliases = _SQL_ALIASES
            else:
                # JSON/query/form 不套 SQL 表别名：{"a":{"key":"SECRET"}}
                # 与 ?a.key=SECRET 必须同口径掩码；数字值由调用方保留结构。
                aliases = set()
            if prev_norm in aliases or (sql_alias and prev_norm == "public"):
                continue
            # a[0].key 同样按数组下标别名处理（仅 SQL 文本上下文）。
            if (
                sql_alias
                and prev_norm.isdigit()
                and idx >= 2
                and _normalized_key(parts[idx - 2], flat=True)
                in (
                    _SQL_ALIASES
                    if sql_alias
                    else (_STRUCTURED_ALIASES if json_alias else set())
                )
            ):
                continue
        return True
    # 无分隔符拼写（userpassword / pass%00word 归一后）按词根兜底。
    compact = re.sub(r"[^a-z0-9]", "", decoded.lower())
    if compact_fallback and any(word in compact for word in _COMPACT_SUBSTRINGS):
        return True
    return False


@lru_cache(maxsize=4096)
def _is_sensitive_key_cached(
    name: str,
    flat: bool,
    sql_alias: bool,
    json_alias: bool,
    compact_fallback: bool,
) -> bool:
    return _is_sensitive_key_uncached(
        name, flat, sql_alias, json_alias, compact_fallback
    )


def clear_redact_caches() -> None:
    """清空脱敏键判定的有界缓存（测试/排障用）。"""
    _redact_key_cached.cache_clear()
    _is_sensitive_key_cached.cache_clear()


def is_sensitive_key(
    name: str,
    flat: bool = False,
    sql_alias: bool = False,
    json_alias: bool = False,
    compact_fallback: bool = True,
) -> bool:
    """键名归一后是否命中凭据词表（query/JSON/XML 共用）。

    flat=True 用于 SQL/纯文本：`a.key` 是表别名，不是凭据，不按点号切段。
    JSON 路径（data.password、sign[0].value）按段判定，任一段命中即敏感。
    """
    name_str = name if isinstance(name, str) else str(name)
    if len(name_str) <= 256:
        return _is_sensitive_key_cached(
            name_str,
            bool(flat),
            bool(sql_alias),
            bool(json_alias),
            bool(compact_fallback),
        )
    return _is_sensitive_key_uncached(
        name_str, flat, sql_alias, json_alias, compact_fallback
    )


_CSV_CRED_RE = re.compile(
    r"(?:^|[_.\-\s])(password|passwd|pass|pwd|secret|token|api_?key|"
    r"private_?key|access_?key|client_?secret|credential|session_?id|signature)"
    r"(?:$|[_.\-\s])"
)
_CSV_POLICY_SUFFIXES = (
    "_policy", "_enabled", "_enable", "_expire", "_expires", "_expiry",
    "_min_length", "_max_length", "_required", "_strength", "_hint",
    "_length", "_count", "_total", "_num", "_number",
)


def _simple_header_cell(cell: str) -> bool:
    # 撇号/引号/下标在真实列名里合法（user's_email、items[0].name）；
    # 只把结构字符视为“可能不是表格”，交给 JSON/k=v 路径。
    value = cell.strip().strip("\"'")
    return bool(value) and not re.search(r"[={}:]", value)


def _csv_header_is_sensitive(name: str) -> bool:
    """CSV 列名判定：保留词根兜底，但按分隔符边界，避免 tokenizer 误伤。"""
    norm = _normalized_key(name)
    if is_sensitive_key(name, compact_fallback=False):
        return True
    if norm.endswith(_CSV_POLICY_SUFFIXES):
        return False
    # 密码类词根不要求边界：mypassword / userpassword 也是凭据列。
    if any(word in norm for word in ("password", "passwd", "pass_word", "pwd")):
        return True
    return bool(_CSV_CRED_RE.search(norm))


def is_sensitive_value(
    name: str,
    value: str,
    flat: bool = False,
    sql_alias: bool = False,
    json_alias: bool = False,
) -> bool:
    """键名 + 值联合判定；泛化容器名只在值像凭据时才算敏感。"""
    if is_sensitive_key(name, flat, sql_alias, json_alias):
        return True
    key = _normalized_key(name, flat)
    if key not in _GENERIC_CONTAINERS:
        return False
    return bool(
        len(value) >= 12
        and re.search(r"[A-Za-z]", value)
        and (re.search(r"\d", value) or re.search(r"[-_]", value))
    )


_XML_SENSITIVE_TAGS = sorted(_SENSITIVE, key=len, reverse=True)
_XML_OPEN_RE = re.compile(
    r"<(?P<tag>(?:[A-Za-z_][\w.-]*:)?(?:"
    + "|".join(re.escape(t) for t in _XML_SENSITIVE_TAGS)
    + r"))(?:\s[^>]*)?>",
    re.IGNORECASE,
)


def redact_csv(text: str) -> str:
    """表头含敏感列名的 CSV/TSV 整列掩码（列式数据没有 k=v 可认）。"""
    original = text
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")

    def _effective(line: str) -> bool:
        stripped = line.strip()
        return bool(stripped) and not stripped.startswith("#") and not stripped.lower().startswith("sep=")

    header_line = next((ln for ln in lines if _effective(ln)), lines[0] if lines else "")
    # 表头可能在前导空行/注释/Excel sep= 之后；分隔符按有效表头行判定，
    # 否则首行空串会把 TSV 误判成逗号表，随后 len(header)<2 直接放行。
    # 分号/竖线 CSV 在部分 Excel/区域设置里是默认形态，不能只认逗号和制表符。
    delim = max([",", "\t", ";", "|"], key=lambda d: header_line.count(d))
    if len(normalized) > 200_000:
        # 超限不能原样返回：357KB 的 CSV 会绕过下面的 k=v 早退和长度闸。
        # 但普通大 body 没有分隔符，必须交回调用方走 256KB 截断。
        if delim not in header_line:
            # 单列大导出（password\n<210KB 值>）没有分隔符，不能原样放行。
            return "***" if _csv_header_is_sensitive(header_line.strip()) else original
        if header_line.count('"') % 2:
            return "***"
        try:
            header_cells = next(csv.reader([header_line], delimiter=delim), [])
        except csv.Error:
            return "***"
        if any(_csv_header_is_sensitive(str(c).strip()) for c in header_cells):
            return "***"
        return original
    text = normalized
    try:
        rows = list(csv.reader(io.StringIO(text), delimiter=delim))
    except csv.Error:
        # 单字段超限/引号畸形时不能原样放行：形似表格就 fail-closed。
        return "***" if ("," in text or "\t" in text) else original
    if header_line.count('"') % 2:
        # 未闭合引号会让 csv.reader 把后续行并成一行，rows<2 会 fail-open。
        return "***"
    if len(rows) < 2:
        # SQL 片段/散文可能含逗号（SELECT id,token FROM users），不能当表头。
        if _looks_like_sql(normalized):
            return original
        # 单行 TSV/CSV（password\thunter2）没有独立数据行：首格敏感时
        # 其余格一律掩码，避免 rows<2 直接放行。畸形 JSON 含逗号时
        # 首格不是简单列名，交回 k=v/JSON 路径，不能当表格改写。
        if rows and not all(_simple_header_cell(c) for c in rows[0]):
            return original
        if rows and len(rows[0]) >= 2 and any(
            _csv_header_is_sensitive(c.strip()) for c in rows[0]
        ):
            rows[0][:] = ["***"] * len(rows[0])
            out = io.StringIO()
            csv.writer(out, delimiter=delim, lineterminator="\n").writerows(rows)
            return out.getvalue()
        return original
    header_idx = 0
    while header_idx < len(rows) and (
        not rows[header_idx]
        or not "".join(rows[header_idx]).strip()
        or rows[header_idx][0].lstrip().startswith("#")
        or rows[header_idx][0].strip().lower().startswith("sep=")
    ):
        header_idx += 1
    if header_idx >= len(rows):
        return original
    header = rows[header_idx]
    # 只有真正的表格表头才按列脱敏：`password=hunter2` 是 k=v 文本，
    # 不是单列表头，交给 _mask_text_pairs；表头单元格也不该含 =/:。
    if any(("=" in c or ":" in c) for c in header):
        return original
    # 一行畸形 JSON 也可能含逗号；表头必须是简单列名，不能把
    # `{"data":{"password":"X"}` 当表格列名。
    if not all(_simple_header_cell(c) for c in header):
        return "***" if len(normalized) > 200_000 else original
    if len(rows) == header_idx + 1:
        # 注释行后只有一行（`#c\npassword\thunter2`）：这行没有独立数据行，
        # 但表头本身可能就是数据；任一列敏感就整行掩，不能原样放行。
        if any(_csv_header_is_sensitive(c.strip()) for c in header):
            rows[header_idx][:] = ["***"] * len(header)
            out = io.StringIO()
            csv.writer(out, delimiter=delim, lineterminator="\n").writerows(rows)
            return out.getvalue()
        return original
    if len(header) == 1:
        # 单列导出（password\nhunter2、密码\nhunter2）没有分隔符，
        # 只要表头是凭据就按列掩码，不能因为列数不足 2 放行。
        if not _csv_header_is_sensitive(header[0].strip()):
            return original
        for row in rows[header_idx + 1:]:
            if row:
                # 单列数据行里若因畸形多出逗号（ab,cd），整行掩，别只掩第一格。
                row[:] = ["***"] * len(row)
        out = io.StringIO()
        csv.writer(out, delimiter=delim, lineterminator="\n").writerows(rows)
        return out.getvalue()
    cols = [
        i
        for i, name in enumerate(header)
        if _csv_header_is_sensitive(name.strip())
    ]
    if not cols:
        return original
    for row in rows[header_idx + 1:]:
        # 行错列（少列/多列）时无法确定哪一格是值，整行 fail-closed。
        if len(row) != len(header):
            row[:] = ["***"] * len(row)
            continue
        for i in cols:
            if i < len(row):
                row[i] = "***"
    out = io.StringIO()
    csv.writer(out, delimiter=delim, lineterminator="\n").writerows(rows)
    return out.getvalue()


def _redact_xml_tags(text: str) -> str:
    """掩码敏感 XML 标签的整段内容，支持子元素/CDATA/同名嵌套。

    不用 `<tag>.*?</tag>`：未闭合输入会 O(n²) 回溯；这里按同名开/闭标签
    做深度扫描，单遍线性，找不到闭合就跳过该开标签。
    """
    pos = 0
    while True:
        m = _XML_OPEN_RE.search(text, pos)
        if not m:
            return text
        tag = m.group("tag")
        open_re = re.compile(rf"<{re.escape(tag)}(?:\s[^>]*)?>", re.IGNORECASE)
        close_re = re.compile(rf"</{re.escape(tag)}\s*>", re.IGNORECASE)
        cdata_at = text.find("<![CDATA[", m.end())
        first_close = close_re.search(text, m.end())
        if cdata_at != -1 and (first_close is None or cdata_at < first_close.start()):
            # CDATA 里的 `</password>` 是字面量，不能当闭合标签；先跳到
            # `]]>` 之后，再找真正的闭合标签。只有 CDATA 未闭合才整段
            # fail-closed，避免把后面的正常 XML 一起吞掉。
            cdata_end = text.find("]]>", cdata_at + 9)
            if cdata_end == -1:
                return text[: m.start()] + "***"
            real_close = close_re.search(text, cdata_end + 3)
            if not real_close:
                return text[: m.start()] + "***"
            close_end_new = m.end() + 3 + len(real_close.group(0))
            text = text[: m.end()] + "***" + text[real_close.start():]
            # real_close.end() 是旧串坐标；替换后串变短，必须用新串坐标，
            # 否则 pos 越过后续标签，CDATA 之后的敏感标签全部漏扫。
            pos = close_end_new
            continue
        depth, scan, close_start = 1, m.end(), None
        while depth:
            om = open_re.search(text, scan)
            cm = close_re.search(text, scan)
            if not cm:
                break
            if om and om.start() < cm.start():
                depth += 1
                scan = om.end()
            else:
                depth -= 1
                close_start = cm.start()
                scan = cm.end()
        if depth or close_start is None:
            # 未闭合（截断/恶意构造）不能 fail-open：从开标签起整段掩掉。
            # 不能只掩 m.end() 之后：`<password S7</password>` 会把 S7 吞进
            # 属性段，m.end() 已在 S7 之后。宁可少记，不可漏记。
            return text[: m.start()] + "***"
        text = text[: m.end()] + "***" + text[close_start:]
        pos = m.end() + 3


def _json_structural_alias(path: str) -> bool:
    """a.key / t.sign 只在 JSON 值不是字符串时视为表别名结构。

    字符串值按凭据处理：`{"a":{"key":"LEAK"}}` 与 query/form 的 a.key
    口径一致；数字/布尔/空值保留，避免误伤 `{"a":{"key":1}}`。
    """
    parts = [p for p in re.split(r"[.\[\]]+", path) if p]
    return (
        len(parts) >= 2
        and parts[-2] in _STRUCTURED_ALIASES
        and parts[-1] in ("key", "sign")
    )


def _redact_json_value(value, depth: int = 0, path: str = ""):
    """结构化 JSON 脱敏：敏感键的整棵子树直接换 ***，对象/数组值也不漏。"""
    if depth > 32:
        return "***"
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            safe_key = redact_key(k)
            full = f"{path}.{k}" if path else str(k)
            sensitive = safe_key == "***" or is_sensitive_key(full, json_alias=True)
            if (
                sensitive
                and safe_key != "***"
                and _json_structural_alias(full)
                and (isinstance(v, (int, float, bool)) or v is None)
            ):
                sensitive = False
            if sensitive:
                out[safe_key] = "***"
            elif isinstance(v, (dict, list)):
                # 泛化容器名（value/items/properties）只在标量像凭据时掩码；
                # 对象/数组继续递归，避免把正常结构化数据整段打码。
                out[safe_key] = _redact_json_value(v, depth + 1, full)
            elif is_sensitive_value(full, str(v), json_alias=True):
                out[safe_key] = "***"
            else:
                out[safe_key] = _redact_json_value(v, depth + 1, full)
        return out
    if isinstance(value, list):
        return [_redact_json_value(v, depth + 1, path) for v in value]
    if isinstance(value, str):
        return redact_scalar_text(value)
    return value


def redact_text(raw: str | None) -> str | None:
    """自由文本里的凭据掩码：userinfo 与敏感键值对。

    只做保守替换，不试图重建结构；输入上限 8KB，超长整体打码，避免正则回溯。
    整段是 JSON 时先结构化遍历：`{"password":{"nested":"X"}}` 这种对象值
    用键值正则只能看到 `{`，会把内层明文整段漏掉。
    """
    if not raw:
        return raw
    if len(raw) > 8192:
        return "***"
    stripped = raw.lstrip("\ufeff \t\r\n")
    if stripped[:1] in ("{", "["):
        try:
            parsed = json.loads(raw)
        except Exception:
            parsed = None
        if parsed is not None:
            redacted = _redact_json_value(parsed)
            if redacted != parsed:
                try:
                    return json.dumps(redacted, ensure_ascii=False)
                except Exception:
                    return "***"
    out = redact_scalar_text(raw)
    if out and (";" in out or "&" in out):
        out = _MATRIX_RE.sub(_redact_matrix, out)
    return out


_SPACE_PARAM_RE = re.compile(
    r"(\s+)([^;&#\s=:\uFF1D\uFF1A]+?)(\s*(?:=|%3D|:|\uFF1A|\uFF1D))([^;&#\uFF1B\uFF06]+)",
    re.U,
)


def _redact_space_param(m: re.Match[str]) -> str:
    if not is_sensitive_key(m.group(2)):
        return m.group(0)
    return m.group(1) + redact_key(m.group(2)) + m.group(3) + "***"


def _escape_control_chars(text: str) -> str:
    """解码后可能带换行/制表等控制字符；日志里回写成 %XX，避免伪造行。"""
    def esc(m: re.Match[str]) -> str:
        cp = ord(m.group())
        return f"%{cp:02X}" if cp <= 0xFF else f"\\u{cp:04X}"

    return re.sub(r"[\x00-\x1f\x7f\x85\u00a0\u2028\u2029]", esc, text)


def _redact_matrix_path(path: str) -> str:
    """路径矩阵参数脱敏（redact_path 与 redact_url 的 path 段共用）。"""
    masked = _BARE_PAIR_RE.sub(_redact_bare_pair, _MATRIX_RE.sub(_redact_matrix, path))
    decoded = masked
    for _ in range(6):
        nxt = unquote(decoded)
        if nxt == decoded:
            break
        decoded = nxt
    working = masked
    if decoded != masked:
        remasked = _MATRIX_RE.sub(_redact_matrix, decoded)
        # 只有解码后确实产生新掩码才采用解码串；否则保留原始编码形态，
        # 避免 %0A 变真换行、%2F 改写路径、%3F 把密钥挪进「query 位」。
        if remasked != decoded:
            working = remasked
    candidate = decoded if decoded != masked else working
    if re.search(r"\s", candidate):
        spaced = _SPACE_PARAM_RE.sub(_redact_space_param, candidate)
        if spaced != candidate:
            working = spaced
    return working


def redact_path(path: str | None) -> str | None:
    """裸路径（无 scheme/netloc）上的矩阵参数脱敏；redact_url 对裸路径早退。"""
    if not isinstance(path, str) or not path:
        return path
    working = _redact_matrix_path(path)
    if working != path:
        return _escape_control_chars(working)
    return _escape_control_chars(path)


def redact_scalar_text(raw: str, _depth: int = 0) -> str | None:
    if not raw:
        return raw
    # 只去零宽，不做整段 NFKC：NFKC 会把中文全角标点（：，）改成半角，
    # 改坏日志里的原始错误文案；键名的全角由正则 \w + is_sensitive_key 归一。
    raw = re.sub(r"[\u200b-\u200f\u2060\ufeff]", "", raw)
    # `_CRED_TEXT_RE` 的值类允许 ':'，无 '@' 时会从每个位置贪到串尾再回溯，
    # 8KB 的 "a:a:a:..." 可烧 0.4s 事件循环；没有 '@' 必然不匹配，直接跳过。
    text = _CRED_TEXT_RE.sub("***@", raw) if "@" in raw else raw

    def cred_pair(m: re.Match[str]) -> str:
        name, value = m.group(1), m.group(2)
        if name.lower() in _NON_CRED_LABELS or not re.search(r"[A-Za-z]", value):
            return m.group(0)
        # sha256:deadbeef 是摘要不是 user:pass；但 sha256:<非十六进制> 仍按凭据掩码。
        if name.lower() in _HASH_ALGOS and re.fullmatch(r"[0-9a-fA-F]{8,}", value):
            return m.group(0)
        return "***"

    text = _AUTH_SCHEME_RE.sub("***", text)
    text = _CRED_PAIR_RE.sub(cred_pair, text)
    def cn_repl(m: re.Match[str]) -> str:
        value = m.group("value")
        quote = value[0] if value and value[0] in "\"'" else ""
        return f"{m.group('name')}{m.group('sep')}{quote}***{quote}"

    text = _CN_PAIR_RE.sub(cn_repl, text)

    text = _redact_xml_tags(text)

    def json_repl(m: re.Match[str]) -> str:
        name, sep, value = m.group("name"), m.group("sep"), m.group("value")
        if is_sensitive_key(name):
            return f"{name}{sep}***"
        # 非敏感外层键包对象/数组（畸形 JSON 的兜底路径）必须继续往里扫，
        # 否则 `{"data":{"password":{"v":"X"}}}` 被外层整段消费后内层逃逸。
        if _depth < 8:
            inner = redact_scalar_text(value, _depth + 1)
            if inner != value:
                return f"{name}{sep}{inner}"
        return m.group(0)

    text = _JSON_VALUE_PAIR_RE.sub(json_repl, text)
    return _mask_text_pairs(text)


_SQL_HINT_RE = re.compile(
    r"\b(select|insert|update|delete|where|join|from|values|set)\b", re.IGNORECASE
)


_SQL_START_RE = re.compile(
    r"^\s*(?:(?:--[^\n]*\n)|(?:/\*.*?\*/)\s*)*"
    r"(?:select|insert|update|delete|with|replace)(?=\s|$)",
    re.IGNORECASE | re.DOTALL,
)


def _looks_like_sql(text: str) -> bool:
    # 必须从语句开头就是 SQL 关键字；任意位置出现 select/where 就让
    # 表单正文借别名豁免（q=select&t.sign=SECRET 曾因此漏掩）。
    return bool(_SQL_START_RE.match(text[:300]))


_INDEXED_PAIR_RE = re.compile(
    r"(?P<name>[A-Za-z_][\w.]*)\[[^\]]*\]\s*=\s*(?P<value>[^\s,;&?]+)"
)


def _decode_separator_entities(text: str) -> str:
    """只解码键值分隔符，不整体 unquote。

    %20/%0A/%FF 保留原样：整体 unquote 会改写无凭据正文，还会把 %0A
    变成真换行，形成日志行伪造面。%25 前缀最多剥 3 层，覆盖双重编码。
    """
    if "%" not in text:
        return text
    for _ in range(10):
        nxt = re.sub(r"%25(?=(?:25)*3[dDaA])", "%", text)
        if nxt == text:
            break
        text = nxt
    return (
        text.replace("%3D", "=").replace("%3d", "=")
        .replace("%09", "\t")
        .replace("%3B", ";").replace("%3b", ";")
        .replace("%26", "&")
        .replace("%3A", ":").replace("%3a", ":")
        .replace("%EF%BC%9D", "＝")
    )


def _mask_text_pairs(text: str, depth: int = 0) -> str:
    """掩码 name=value；外层普通键吞掉内层凭据时递归扫 value。"""
    if depth > 8:
        return text
    if "%" in text:
        # password%3Dhunter2 / 双重编码 %253D：有界解 3 次，再对解码结果
        # 重跑 CSV 判定（%09/%3B 解出来可能是 TSV/分号表）。
        text = _decode_separator_entities(text)
        csv_text = redact_csv(text)
        if csv_text != text:
            # 表格掩码后仍要跑 k=v 兜底：CSV 单元格里可能还有 api_key=...
            text = csv_text

    def indexed_repl(m: re.Match[str]) -> str:
        if is_sensitive_key(m.group("name")):
            return f"{m.group(0).split('=', 1)[0]}=***"
        return m.group(0)

    text = _INDEXED_PAIR_RE.sub(indexed_repl, text)

    def repl(m: re.Match[str]) -> str:
        value = m.group("value")
        if is_sensitive_value(
            m.group("name"),
            value,
            flat=False,
            # form body 以 `select 1&t.sign=...` 开头时不能被 SQL 别名豁免；
            # 只有不含 & 分隔符的整段 SQL 才启用别名。
            sql_alias=_looks_like_sql(text) and "&" not in text,
        ):
            quote = value[0] if value and value[0] in "\"'" else ""
            prefix = m.group(0)[: m.start("value") - m.start(0)]
            return f"{prefix}{quote}***{quote}"
        # ISO 时间戳（2024-01-01T12:00:00Z）不是 user:pass，递归会把
        # T12:00 误当凭据；带两位小时:分钟的片段直接跳过。
        if re.search(r"\d{2}:\d{2}", value):
            return m.group(0)
        if "=" in value or ":" in value:
            inner = _mask_text_pairs(value, depth + 1)
            if inner != value:
                prefix = m.group(0)[: m.start("value") - m.start(0)]
                return f"{prefix}{inner}"
        return m.group(0)

    return _TEXT_PAIR_RE.sub(repl, text)
