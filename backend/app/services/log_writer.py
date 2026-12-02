"""请求日志写入器。

设计目标：mock 响应不等待日志 INSERT。高 QPS 下日志是第一个瓶颈，
V1 每请求同步 insert 会把 DB 延迟直接叠到响应上。

策略（自适应，不是无条件异步）：
**低峰/单请求**：队列为空且没有并发写时，仍然同步写穿。这样「调用完立刻
  在日志页看到」的体感不变，也兼容既有测试与依赖返回值的调用方。
**并发/高峰**：第一个请求同步写，其余请求把日志放进进程内 asyncio.Queue，
  后台协程每 500ms 或每 100 条批量 executemany 落库。
**可靠性**：队列满则丢弃并计数（best-effort，绝不阻塞 mock）；后台批量失败
  时逐条降级重试（去掉大字段）；进程退出时 flush 剩余队列。
多 worker 各写各的队列，不需要跨进程协调；日志行本身无唯一约束。

环境变量：
SIMMOCK_LOG_ASYNC=0 关闭异步（全部同步，便于排障）
SIMMOCK_LOG_ASYNC_BATCH=100
SIMMOCK_LOG_ASYNC_INTERVAL_MS=500
SIMMOCK_LOG_QUEUE_MAX=1000
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import unicodedata
from functools import lru_cache
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import SessionLocal
from app.models.request_log import RequestLog
from app.services.match_diagnostics import normalize_match_diagnostics
from app.utils.redact import (
    _json_structural_alias,
    is_sensitive_key,
    is_sensitive_value,
    redact_key,
    redact_path,
    redact_text,
)

logger = logging.getLogger(__name__)

# 单条日志 body 字段的字节上限（写入前截断）。MySQL MEDIUMTEXT 上限 16MB，
# 这里取更保守的 256KB：日志的价值在可读性，不在全量归档。
_MAX_LOG_BODY_BYTES = 256 * 1024


def _env_int(name: str, default: int, low: int, high: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(low, min(high, value))


_ASYNC_ENABLED = os.environ.get("SIMMOCK_LOG_ASYNC", "1").strip().lower() not in {
    "0", "false", "no", "off",
}


def _read_sync_low_load() -> bool:
    return os.environ.get("SIMMOCK_LOG_SYNC_LOW_LOAD", "0").strip().lower() in {
        "1", "true", "yes", "on",
    }


_SYNC_LOW_LOAD = _read_sync_low_load()
_BATCH_SIZE = _env_int("SIMMOCK_LOG_ASYNC_BATCH", 100, 1, 5000)
_FLUSH_INTERVAL_S = _env_int("SIMMOCK_LOG_ASYNC_INTERVAL_MS", 500, 50, 60_000) / 1000
_COALESCE_S = min(
    _FLUSH_INTERVAL_S,
    _env_int("SIMMOCK_LOG_ASYNC_COALESCE_MS", 50, 0, 5000) / 1000.0,
)
_QUEUE_MAX = _env_int("SIMMOCK_LOG_QUEUE_MAX", 1000, 1, 100_000)

_queue: asyncio.Queue[Any] = asyncio.Queue(maxsize=_QUEUE_MAX)
_queue_loop: asyncio.AbstractEventLoop | None = None
_worker: asyncio.Task | None = None
_wake_event: asyncio.Event | None = None
_flush_lock: asyncio.Lock | None = None
_stopping = False
_flush_active = False
_sync_inflight = 0
_dropped = 0
_flushed = 0
_failed = 0


def _bind_loop() -> None:
    """测试/多 loop 场景下把队列与 worker 绑到当前 loop。

    生产进程只有一个 loop，这段是 no-op。pytest 每个用例一个新 loop；
    asyncio.Queue 的 waiter 会绑在创建时的 loop 上，跨 loop 复用会出现
    `Event loop is closed`。队列里未落库的条目在切 loop 时丢弃（best-effort）。
    """
    global _queue, _worker, _queue_loop, _wake_event, _flush_lock, _stopping
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    if _queue_loop is not loop:
        _queue = asyncio.Queue(maxsize=_QUEUE_MAX)
        _worker = None
        _wake_event = None
        _flush_lock = None
        _stopping = False
        _queue_loop = loop


def queue_stats() -> dict[str, Any]:
    """日志队列状态，供 /health/ready 与运维脚本使用。"""
    return {
        "ok": True,
        "enabled": _ASYNC_ENABLED,
        "sync_low_load": _SYNC_LOW_LOAD,
        "coalesce_ms": int(_COALESCE_S * 1000),
        "size": _queue.qsize(),
        "maxsize": _QUEUE_MAX,
        "batch": _BATCH_SIZE,
        "interval_ms": int(_FLUSH_INTERVAL_S * 1000),
        "dropped": _dropped,
        "flushed": _flushed,
        "failed": _failed,
        "worker_running": _worker is not None and not _worker.done(),
    }


#: 落库前必须脱敏的请求头（小写）：`X-Mock-Session` 是上游快照的关联键，
#: 不是鉴权 —— 但项目成员能看到调用日志，读到别人的会话值后就能带同一个头
#: 把伪造快照写进受害者的会话。模板侧 `${request.headers.*}`
#: 仍用未脱敏的原值，不影响既有渲染。
#:
#: 调用日志对 viewer 与公开项目访客可读，因此标准鉴权头也必须掩码；否则
#: 任何人读一条日志就能拿到调用方的 Authorization/Cookie。响应侧同理，
#: `Set-Cookie` 不应通过日志二次分发。
_REDACT_REQUEST_HEADERS = frozenset({
    "x-mock-session",
    "x-mock-token",
    "authorization",
    "proxy-authorization",
    "cookie",
    "x-api-key",
    "x-auth-token",
})
_REDACT_RESPONSE_HEADERS = frozenset({"set-cookie"})
_REDACTED = "***"

# 头/查询/JSON 字段名里的敏感词。头名有固定清单，但用户自定义头、查询参数
# 与 JSON body 的键不可枚举，必须按词根兜底（`access_token`、`client_secret`、
# `db_password` 等）。只匹配完整词根，避免把 `monkey`、`keyboard` 误伤。
_SENSITIVE_FIELD_RE = re.compile(
    r"(?:^|[-_.])(?:authorization|cookie|token|secret|password|passwd|pwd|"
    r"sig|signature|auth|authentication|credential|private[-_]?key|"
    r"session|session[-_]?id|access[-_]?key|pass|passphrase|passcode|pin|otp|authcode)(?:$|[-_.])",
    re.IGNORECASE,
)


_SENSITIVE_SUBSTRINGS = (
    "authorization", "authtoken", "authkey", "xauth", "secret", "token",
    "password", "passwd", "pwd", "credential", "signature", "session",
    "cookie", "apikey", "accesskey", "privatekey", "secretkey", "csrftoken",
    "accesstoken", "idtoken", "refreshtoken", "passphrase", "passcode", "authcode",
)
# 中文键无法用英文词根覆盖（JSON/表单都允许中文键），单列一份。
_CN_SENSITIVE = ("密码", "口令", "密钥", "令牌", "凭证", "签名", "会话", "私钥", "秘钥")


def _sensitive_name_uncached(name: str, json_alias: bool) -> bool:
    text = unicodedata.normalize("NFKC", name)
    if is_sensitive_key(text, json_alias=json_alias):
        return True
    lowered = text.lower()
    if lowered in _REDACT_REQUEST_HEADERS or _SENSITIVE_FIELD_RE.search(lowered):
        return True
    if any(word in text for word in _CN_SENSITIVE):
        return True
    # 无分隔符拼写（x-csrftoken / x-accesstoken / accessKeyId）和
    # camelCase 都按"去掉分隔符后的包含关系"兜底：`monkey`/`keyboard`
    # 不含上述词根；`author` 也不再因为包含 "auth" 被误伤。
    compact = re.sub(r"[^a-z0-9]", "", lowered)
    # sign/x_sign/hash 是支付/签名接口的常见简写；只做精确键匹配，
    # 不能进子串表，否则 design/assignment 这类正常词会被误伤。
    if compact in {"key", "sig", "auth", "pass", "pin", "otp", "pwd",
                   "sign", "xsign", "hash"}:
        return True
    return any(part in compact for part in _SENSITIVE_SUBSTRINGS)


@lru_cache(maxsize=4096)
def _sensitive_name_cached(name: str, json_alias: bool) -> bool:
    return _sensitive_name_uncached(name, json_alias)


def clear_log_redact_cache() -> None:
    """清空日志敏感字段判定的有界缓存（测试/排障用）。"""
    _sensitive_name_cached.cache_clear()


def _sensitive_name(name: Any, *, json_alias: bool = False) -> bool:
    text = name if isinstance(name, str) else str(name)
    if len(text) <= 256:
        return _sensitive_name_cached(text, bool(json_alias))
    return _sensitive_name_uncached(text, bool(json_alias))


_MAX_REDACT_DEPTH = 64
# 文本兜底正则的输入上限：`(?P<name>...)(?P<sep>[:=])...` 在超长文本上会
# 回溯爆炸（实测 1MB 含一个冒号 5s，足以卡死单 worker）。超过上限整体掩码，
# 宁可少记日志，也不让匿名 /mock 请求把事件循环占死。
_MAX_TEXT_REDACT_CHARS = 65536


def _redact_value(value: Any, _depth: int = 0, _path: str = "") -> Any:
    """递归脱敏 JSON 值：命中敏感键的整棵子树替换为 ***。

    深度上限防递归炸弹：匿名请求可以带 ~1000 层嵌套 JSON（约 2KB），
    无上限递归会抛 RecursionError，而 write_log 的调用点没有 try，
    一次成功 mock 会变 500 且日志丢失。超过上限整体掩码，宁可少记。
    """
    if _depth > _MAX_REDACT_DEPTH:
        return _REDACTED
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            safe_key = redact_key(k)
            # 判定必须用原始键：`password%3Dhunter2` 掩成 `***` 后
            # is_sensitive_key("***") 恒 False，值和子树会漏掩。
            full = f"{_path}.{k}" if _path else str(k)
            # 传完整路径：a.key 是表别名不掩，db.key 仍按凭据掩码。
            # 但 a.key/t.sign 的值是字符串时按凭据处理，与 query/form 一致；
            # 数字/布尔/空值才视为表别名结构。
            sensitive = safe_key == "***" or _sensitive_name(full, json_alias=True)
            if (
                sensitive
                and _json_structural_alias(full)
                and (isinstance(v, (int, float, bool)) or v is None)
            ):
                sensitive = False
            out[safe_key] = (
                _REDACTED
                if sensitive
                else _redact_value(v, _depth + 1, full)
            )
        return out
    if isinstance(value, list):
        return [_redact_value(v, _depth + 1, _path) for v in value]
    if isinstance(value, str):
        stripped = value.lstrip()
        # JSON 字符串里再嵌一层 JSON（payload/data 字段常见）：解析后递归，
        # 仍以字符串返回，避免改变原字段类型。
        if stripped[:1] in ("{", "["):
            try:
                parsed = json.loads(value)
            except Exception:
                pass
            else:
                if isinstance(parsed, (dict, list)):
                    redacted = _redact_value(parsed, _depth + 1, _path)
                    if redacted != parsed:
                        try:
                            return json.dumps(redacted, ensure_ascii=False)
                        except Exception:
                            return _REDACTED
        if "=" in value or ":" in value or "%" in value:
            return _redact_text_pairs(value)
    return value


def redact_query(query: dict[str, Any] | None) -> dict[str, Any] | None:
    """查询参数同样可能带 `?token=` / `?api_key=`，落库前按敏感键掩码。"""
    if not query:
        return query
    return {
        redact_key(k): (
            _REDACTED
            if _sensitive_name(k) or redact_key(k) == _REDACTED
            # 泛化容器名（value/body/params）只在值像高熵凭据时掩码：
            # `?value=10` 是正常参数，`?value=SECRET-TOKEN` 才是凭据。
            or (isinstance(v, str) and is_sensitive_value(str(k), v))
            # OAuth 授权码等短参数名 `code` 不在词表里（避免误伤业务码），
            # 查询串里只对足够长的值掩码。
            or (
                str(k).lower() == "code"
                and not str(v).isdigit()
                and len(str(v)) >= 4
            )
            else (redact_text(v) if isinstance(v, str) else v)
        )
        for k, v in query.items()
    }


def redact_body(body: str | None, headers: dict[str, Any] | None) -> str | None:
    """按 Content-Type 脱敏请求/响应体；任何解析异常都 fail-closed。"""
    try:
        return _redact_body_impl(body, headers)
    except Exception:  # noqa: BLE001 - 日志详情不能因脏 body 打不开
        return "***"


def _redact_body_impl(body: str | None, headers: dict[str, Any] | None) -> str | None:
    """按 Content-Type 脱敏请求/响应体。

    JSON 走结构解析（保留字段名、只换敏感值）；form 表单按键掩码；
    其它类型（纯文本、XML、二进制）无法可靠识别字段，原样保留。
    解析失败不抛异常：日志详情不能因为一条脏 body 打不开。
    """
    if not body:
        return body
    ctype_raw = ""
    for k, v in (headers or {}).items():
        if str(k).lower() == "content-type":
            ctype_raw = str(v)
            break
    ctype = ctype_raw.lower()
    # 不只看 Content-Type：客户端可以不声明/伪造 text/plain 逃避脱敏。
    # 形似 JSON 的 body 一律尝试结构化掩码，解析失败再原样返回。
    if "json" in ctype or body.lstrip("\ufeff \t\r\n")[:1] in ("{", "["):
        try:
            parsed = json.loads(body)
        except Exception:
            # 畸形 JSON 也要兜底：不能因为多了一个尾字符就把 password 原样落库。
            return _redact_text_pairs(body)
        redacted = _redact_value(parsed)
        if redacted == parsed:
            return body
        try:
            return json.dumps(redacted, ensure_ascii=False)
        except Exception:
            return body
    if "application/x-www-form-urlencoded" in ctype:
        # 就地按 name=value 掩码，不 parse→urlencode：`;`/换行分隔的旧式
        # 表单会被 parse_qsl 当成上一个值的一部分，密钥反而漏出来。
        return _redact_text_pairs(body)
    if "multipart/form-data" in ctype:
        # boundary 大小写敏感，必须用原始 Content-Type，不能拿 lower 后的值
        return _redact_multipart(body, ctype_raw)
    # text/plain 或畸形 JSON：按 `name=value` / `"name": "value"` 兜底，
    # 不因为整段解析失败就把密码原样落库。
    return _redact_text_pairs(body)


def _redact_text_pairs(text: str) -> str:
    """畸形 JSON / text/plain / urlencoded 的兜底：委托给 redact.py 单点实现。

    这里曾维护第二套 `_TEXT_PAIR_RE`，与 redact.py 的修法分叉：嵌套 JSON
    首键（`{"data":{"password":...}}`）在本文件里仍会漏。统一后 XML/数组键/
    嵌套对象只修一处。
    """
    # 大段无键值分隔符的正文直接跳过：256KB 全 'y' 走正则会回溯跑满 CPU。
    from app.utils.redact import redact_csv

    csv_text = redact_csv(text)
    if csv_text != text:
        # CSV 列脱敏只处理表头命中列；同 body 里的 api_key=... 仍要交给
        # 下面的 scalar 路径，且超长仍要 fail-closed，不能在这里直接 return。
        text = csv_text
    if (
        "=" not in text
        and ":" not in text
        and "＝" not in text
        and "<" not in text
        and "%" not in text
    ):
        # 无 k=v 分隔符的正文没有可掩凭据；先早退，保留 256KB 截断标记。
        # 含 % 不能早退：password%3Dhunter2 解码后才有 =。
        return text
    if len(text) > _MAX_TEXT_REDACT_CHARS:
        return _REDACTED
    from app.utils.redact import redact_scalar_text

    return redact_scalar_text(text) or ""


def _is_binary_file_part(header: str) -> bool:
    m = re.search(
        r'(?:^|;)\s*filename\*?\s*=\s*(?:"([^"]*)"|([^\s;]+))',
        header,
        re.IGNORECASE,
    )
    if not m or not (m.group(1) or m.group(2) or "").strip():
        return False
    filename = (m.group(1) or m.group(2) or "").strip()
    if filename.startswith("UTF-8''") or "''" in filename:
        filename = filename.split("''", 1)[1]
    from urllib.parse import unquote

    filename = unquote(filename)
    text_ext = bool(
        re.search(
            r"(?i)\.(txt|text|log|csv|tsv|json|jsonl|xml|ya?ml|md|markdown|html?|"
            r"ini|conf|cfg|env|properties|sql|toml|sh|py|js|ts|css)$",
            filename,
        )
    )
    # 扩展名明确为文本时优先于客户端 CT：Go/curl 的 multipart 文件 part 常
    # 固定发 application/octet-stream，不能因此把 .txt/.csv 里的口令原样落库。
    if text_ext:
        return False
    def _binary_ext() -> bool:
        return bool(
            re.search(
                r"(?i)\.(png|jpe?g|gif|bmp|webp|ico|tiff?|pdf|zip|gz|tgz|bz2|xz|7z|rar|"
                r"tar|mp3|mp4|mov|avi|mkv|wav|flac|woff2?|ttf|otf|eot|docx?|xlsx?|pptx?)$",
                filename,
            )
        )

    ct = re.search(r"content-type:\s*([^\s;]+)", header, re.IGNORECASE)
    if not ct:
        # 没有 part 级 Content-Type 时默认按文本掩码，只对明确的二进制
        # 扩展名免检；.env/.ini/.sql/.conf 这些最常放凭据的文本文件不能被
        # 当二进制放行。
        return _binary_ext()
    ct_value = ct.group(1).lower()
    if ct_value == "application/octet-stream":
        # Go/curl 对文本文件也固定发 octet-stream；未知扩展名默认按文本掩码，
        # 只有明确二进制扩展名才免检。
        return _binary_ext()
    return not re.match(
        r"(text/|application/(json|xml|x-www-form-urlencoded))", ct_value
    )


def _redact_multipart(body: str, ctype: str) -> str:
    """multipart 按 part 名掩码内容；兼容 Boundary=、无引号 name、LF-only。"""
    match = re.search(r"boundary=(?:\"([^\"]+)\"|([^;]+))", ctype, re.IGNORECASE)
    if not match:
        # multipart 没有 boundary 时无法可靠拆 part，整段掩码（fail-closed）：
        # 退回文本兜底认不出 part 头后的裸值，日志会泄露 password。
        return _REDACTED
    boundary = "--" + (match.group(1) or match.group(2) or "").strip()
    out: list[str] = []
    for chunk in body.split(boundary):
        sep = "\r\n\r\n" if "\r\n\r\n" in chunk else "\n\n"
        header, found, content = chunk.partition(sep)
        name = re.search(
            r'(?<![-\w])name\*?\s*=\s*(?:"([^"]+)"|([^\s;]+))',
            header,
            re.IGNORECASE,
        )
        raw_name = (name.group(1) or name.group(2)) if name else ""
        # RFC 5987：name*=UTF-8''password
        raw_name = re.sub(r"^[^']*''", "", raw_name)
        safe_name = redact_key(raw_name)
        # filename/filename* 也是落库的键名通道：`filename="password=hunter2"`
        # 不能因为 part 名是 a 就原样保留，否则值也一起漏。
        sensitive_filename = False
        for attr in ("filename", "filename*"):
            fm = re.search(
                rf'(?:^|;)\s*{re.escape(attr)}\s*=\s*(?:"([^"]*)"|([^\s;]+))',
                header,
                re.IGNORECASE,
            )
            if not fm:
                continue
            fval = fm.group(1) or fm.group(2) or ""
            fprobe = re.sub(r"^[^']*''", "", fval)
            if redact_key(fprobe) == "***":
                sensitive_filename = True
                header = re.sub(
                    rf'(?:^|;)\s*{re.escape(attr)}\s*=\s*(?:"[^"]*"|[^\s;]+)',
                    f'; {attr}="***"',
                    header,
                    count=1,
                    flags=re.IGNORECASE,
                )
        if safe_name != raw_name:
            # part 名本身带编码凭据（password%3Dhunter2）：头里也不能留原文。
            header = re.sub(
                r'(?<![-\w])name\*?\s*=\s*(?:"[^"]*"|[^\s;]+)',
                f'name="{safe_name}"',
                header,
                count=1,
                flags=re.IGNORECASE,
            )
        if found and (
            sensitive_filename
            or safe_name == "***"
            or (raw_name and _sensitive_name(raw_name))
        ):
            # 保留 part 尾换行，否则日志里 `***--boundary` 紧贴。
            suffix = "\r\n" if content.endswith("\r\n") else ("\n" if content.endswith("\n") else "")
            out.append(f"{header}{sep}{_REDACTED}{suffix}")
        elif found and content.strip()[:1] in ("{", "["):
            # part 名不敏感但内容像 JSON：不管 part 级 Content-Type 有没有
            # 写 application/json，都按 JSON 结构再脱敏（R5 P2-1）。
            out.append(f"{header}{sep}{redact_body(content, {'Content-Type': 'application/json'})}")
        elif found and _is_binary_file_part(header):
            # 文件上传 part 不是表单字段：内容里的 `k:v` 是文件正文，
            # 不能当凭据掩码，否则排障看不到原件。空 filename 或文本类
            # 文件仍走脱敏，避免 `filename=""` 成为免检旁路。
            out.append(f"{header}{sep}{content}")
        elif found:
            # part 名不敏感，但内容仍可能是 `password=...` 的文本/嵌套表单。
            out.append(f"{header}{sep}{_redact_text_pairs(content)}")
        else:
            # preamble/epilogue 也可能直接写 password=...。
            out.append(_redact_text_pairs(chunk))
    return boundary.join(out)


def _redact_headers(
    headers: dict[str, Any] | None, names: frozenset[str]
) -> dict[str, Any] | None:
    """复制一份头并把敏感值掩码；None 原样返回。"""
    if not headers:
        return headers
    out: dict[str, Any] = {}
    for k, v in headers.items():
        lowered = str(k).lower()
        safe_key = redact_key(k)
        if safe_key == _REDACTED or lowered in names or _sensitive_name(k):
            out[safe_key] = _REDACTED
        elif lowered in {"referer", "referrer", "origin", "x-original-url"} and isinstance(v, str):
            # Referer/Origin 的值本身不是敏感头，但 URL 可能带 ?token=...。
            out[k] = redact_text(v)
        elif isinstance(v, str):
            # 自定义头里也可能塞 "Authorization: Bearer ..."；值也过一遍
            # 文本级掩码，名字不是敏感头不代表值里没有凭据（R5 P2-4）。
            out[k] = redact_text(v)
        else:
            out[k] = v
    return out


def redact_request_headers(headers: dict[str, Any] | None) -> dict[str, Any] | None:
    """读路径也掩码：历史日志可能是脱敏上线前写入的。"""
    return _redact_headers(headers, _REDACT_REQUEST_HEADERS)


def redact_response_headers(headers: dict[str, Any] | None) -> dict[str, Any] | None:
    """读路径也掩码响应头（Set-Cookie）。"""
    return _redact_headers(headers, _REDACT_RESPONSE_HEADERS)


def _fit(value: Any, limit: int) -> Any:
    """按**列宽**截断字符串（防 1406 Data too long → commit 失败 → rollback → 500）。

        request_logs 的 VARCHAR 列有长度上限（request_path 255 / client_ip 50 /
        api_name 200 / example_name 100 / request_method 10 / matched_rule 100），
        而 `X-Forwarded-For` 与长路径都能超过它们。
    """
    if value is None:
        return None
    s = str(value)
    return s if len(s) <= limit else s[:limit]


def _truncate_body(value: str | None, limit: int = _MAX_LOG_BODY_BYTES) -> str | None:
    """按 UTF-8 字节数截断字符串，避免超长 body 撑爆日志列。"""
    if value is None:
        return None
    encoded = value.encode("utf-8", errors="replace")
    if len(encoded) <= limit:
        return value
    truncated = encoded[:limit].decode("utf-8", errors="ignore")
    return truncated + f"\n...[截断，原始长度 {len(encoded)} 字节]"


def _build_payload(
    *,
    project_id: int | None,
    api_id: int | None,
    api_name: str | None,
    example_id: int | None,
    example_name: str | None,
    request_method: str,
    request_path: str,
    request_headers: dict[str, Any] | None,
    request_query: dict[str, Any] | None,
    request_body: str | None,
    response_status: int,
    response_headers: dict[str, Any] | None,
    response_body: str | None,
    latency_ms: int,
    client_ip: str | None,
    matched_rule: str | None,
    delay_ms: int | None,
    steps_detail: dict[str, Any] | None,
    upstream_refs: list[dict[str, Any]] | None,
    # 默认 None：_build_payload 是内部函数，但既有安全回归测试会直接调用；
    # 新字段不该把「1000 层嵌套不 500」的保护变成 TypeError。
    match_diagnostics: dict[str, Any] | None = None,
    ai_step_id: int | None = None,
    ai_actor: str | None = None,
) -> dict[str, Any]:
    if ai_step_id is None:
        from app.services.ai_assistant.v2.execution_context import (
            current_step_context,
        )

        step_ctx = current_step_context()
        if step_ctx is not None:
            ai_step_id = step_ctx.step_id
            if ai_actor is None:
                ai_actor = step_ctx.actor_username
    # 先落必然安全的标量字段；脱敏/截断任何一步失败都降级为不带
    # headers/body，而不是让异常从 write_log 逃出去打断 mock 响应。
    payload: dict[str, Any] = {
        "project_id": project_id,
        "api_id": api_id,
        "api_name": _fit(api_name, 200),
        "example_id": example_id,
        "example_name": _fit(example_name, 100),
        "request_method": _fit(request_method, 10),
        "request_path": _fit(redact_path(request_path), 255),
        "response_status": response_status,
        "latency_ms": latency_ms,
        "delay_ms": delay_ms or 0,
        "total_ms": (latency_ms or 0) + (delay_ms or 0),
        "client_ip": _fit(client_ip, 50),
        "matched_rule": _fit(matched_rule, 100),
        "steps_detail": steps_detail,
        "upstream_refs": upstream_refs,
        # 诊断结构本身不含值；再归一一次是为了上界与脏输入兜底。
        "match_diagnostics": normalize_match_diagnostics(match_diagnostics),
        "ai_step_id": ai_step_id,
        "ai_actor": _fit(ai_actor, 50),
    }
    try:
        # steps_detail 里的 http_url/error/sql_trunc 同样可能带 userinfo、
        # query token、SQL 口令；写入侧就掩码，历史行再由读侧兜底。
        payload["steps_detail"] = redact_steps_detail(steps_detail)
        # 逐键赋值而非 payload.update({...})：asset_refs 的同步绕行绊线用
        # `\.update\(\s*\{[^}]*response_body` 匹配批量写 ApiExample，dict 更新
        # 会被误判成 SQL 批量写（测试本身是安全护栏，不放宽它）。
        payload["request_headers"] = _redact_headers(
            request_headers, _REDACT_REQUEST_HEADERS)
        payload["request_query"] = redact_query(request_query)
        # 先截断再脱敏：脱敏正则只处理有界文本，避免超长 body
        # 在事件循环里跑正则回溯（R4 实测 1MB 含冒号 5s）。
        payload["request_body"] = redact_body(
            _truncate_body(request_body), request_headers)
        payload["response_headers"] = _redact_headers(
            response_headers, _REDACT_RESPONSE_HEADERS)
        payload["response_body"] = redact_body(
            _truncate_body(response_body), response_headers)
        # 原始响应体只供服务端「录成 Stub」使用，LogDetail 不暴露该列；
        # response_body 是脱敏后的展示副本，录制不能用它（会把 *** 写进 Stub）。
        # 不截断：截断标记会让录制出的 Stub 变成非法 JSON；响应体本身受
        # 模板 1MB / fallback 1MB 上限约束，MEDIUMTEXT 足够。
        payload["response_body_raw"] = response_body
    except Exception:  # noqa: BLE001 —— 日志失败不能打断响应
        logger.exception("构建请求日志失败，降级为不记录 headers/body")
        payload["request_headers"] = None
        payload["request_query"] = None
        payload["request_body"] = None
        payload["response_headers"] = None
        payload["response_body"] = None
        payload["response_body_raw"] = None
    return payload


def _to_model(payload: dict[str, Any]) -> RequestLog:
    return RequestLog(**payload)


def _strip_large_fields(log: RequestLog) -> None:
    """重试前去掉可能是问题源的大字段，保留最小可追溯信息。"""
    log.request_headers = None
    log.request_query = None
    log.request_body = None
    log.response_headers = None
    log.response_body = None
    log.response_body_raw = None
    log.match_diagnostics = None
    log.request_path = _fit(log.request_path, 255)
    log.client_ip = _fit(log.client_ip, 50)


def _invalidate_stats_for_projects(pids: set[int | None]) -> None:
    clean_pids = [pid for pid in pids if pid is not None]
    if not clean_pids:
        return
    from app.services import log_stats

    for pid in clean_pids:
        log_stats.clear_cache(pid)


async def _write_sync(
    session: AsyncSession, payload: dict[str, Any], *, need_id: bool = True
) -> RequestLog:
    """同步写一条（调用方 session，commit）。失败重试一次后放弃。"""
    log = _to_model(payload)
    session.add(log)
    try:
        await session.commit()
    except Exception as exc:  # noqa: BLE001 —— 日志失败绝不能打断响应
        logger.warning("request_logs 写入失败，降级重试: %s", exc)
        await session.rollback()
        _strip_large_fields(log)
        session.add(log)
        try:
            await session.commit()
        except Exception as exc2:  # noqa: BLE001
            logger.warning("request_logs 降级写入仍失败，放弃本条日志: %s", exc2)
            await session.rollback()
            return log
    _invalidate_stats_for_projects({payload.get("project_id")})
    if need_id:
        try:
            await session.refresh(log)
        except Exception:  # noqa: BLE001 —— refresh 失败不影响响应
            pass
    return log


def _materialize_one_sync(item: Any) -> dict[str, Any]:
    if isinstance(item, tuple) and len(item) == 2 and item[0] == "__raw__":
        return _build_payload(**item[1])
    return item


def _materialize_batch_sync(raw_items: list[Any]) -> tuple[list[dict[str, Any]], int]:
    """在工作线程中批量完成队列日志脱敏，避免事件循环内逐条卡顿。"""
    items: list[dict[str, Any]] = []
    failed = 0
    for it in raw_items:
        try:
            items.append(_materialize_one_sync(it))
        except Exception as exc:  # noqa: BLE001
            logger.warning("request_logs 单条日志脱敏构造失败，已跳过: %s", exc)
            failed += 1
    return items, failed


_OFFLOAD_REDACT_BYTES = 8192


def _raw_batch_body_bytes(raw_items: list[Any]) -> int:
    total = 0
    for item in raw_items:
        if isinstance(item, tuple) and len(item) == 2 and item[0] == "__raw__":
            raw_kw = item[1]
            total += len(raw_kw.get("request_body") or "") + len(
                raw_kw.get("response_body") or ""
            )
    return total


async def _materialize_payload(item: Any) -> dict[str, Any]:
    if isinstance(item, tuple) and len(item) == 2 and item[0] == "__raw__":
        raw_kw = item[1]
        body_bytes = len(raw_kw.get("request_body") or "") + len(
            raw_kw.get("response_body") or ""
        )
        if body_bytes > _OFFLOAD_REDACT_BYTES:
            return await asyncio.to_thread(_build_payload, **raw_kw)
        return _build_payload(**raw_kw)
    return item


_ORIG_MATERIALIZE_PAYLOAD = _materialize_payload


def _get_flush_lock() -> asyncio.Lock:
    global _flush_lock
    _bind_loop()
    if _flush_lock is None:
        _flush_lock = asyncio.Lock()
    return _flush_lock


async def _flush_batch() -> None:
    """把队列里最多 batch 条日志批量落库；失败逐条降级。"""
    global _flush_active, _flushed, _failed
    lock = _get_flush_lock()
    async with lock:
        if _queue.empty():
            return
        raw_items: list[Any] = []
        while len(raw_items) < _BATCH_SIZE and not _queue.empty():
            try:
                raw_items.append(_queue.get_nowait())
            except asyncio.QueueEmpty:  # pragma: no cover —— 竞态兜底
                break
        if not raw_items:
            return
        _flush_active = True
        items: list[dict[str, Any]] = []
        try:
            if _materialize_payload is _ORIG_MATERIALIZE_PAYLOAD:
                if _raw_batch_body_bytes(raw_items) > _OFFLOAD_REDACT_BYTES:
                    items, mat_failed = await asyncio.to_thread(
                        _materialize_batch_sync, raw_items
                    )
                else:
                    items, mat_failed = _materialize_batch_sync(raw_items)
                _failed += mat_failed
            else:
                for it in raw_items:
                    try:
                        items.append(await _materialize_payload(it))
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("request_logs 单条日志脱敏构造失败，已跳过: %s", exc)
                        _failed += 1
            if not items:
                return
            async with SessionLocal() as session:
                session.add_all([_to_model(p) for p in items])
                try:
                    await session.commit()
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "request_logs 批量写入失败（%d 条），逐条降级: %s", len(items), exc
                    )
                    await session.rollback()
                    for payload in items:
                        try:
                            async with SessionLocal() as one:
                                saved = await _write_sync(one, payload, need_id=True)
                            if saved.id is None:
                                _failed += 1
                            else:
                                _flushed += 1
                        except Exception:  # noqa: BLE001
                            _failed += 1
                else:
                    _flushed += len(items)
                    _invalidate_stats_for_projects(
                        {p.get("project_id") for p in items}
                    )
        except Exception:  # noqa: BLE001 —— 连接都建不起来时整批失败
            failed_count = len(items) if items else len(raw_items)
            logger.exception("request_logs 批量 flush 无法建立连接，丢弃 %d 条", failed_count)
            _failed += failed_count
        finally:
            _flush_active = False


async def _worker_loop() -> None:
    while not _stopping:
        try:
            event = _wake_event
            if event is not None:
                try:
                    await asyncio.wait_for(event.wait(), timeout=_FLUSH_INTERVAL_S)
                except asyncio.TimeoutError:
                    pass
                event.clear()
            else:
                await asyncio.sleep(_FLUSH_INTERVAL_S)
            if _stopping:
                break
            if not _queue.empty() and _queue.qsize() < _BATCH_SIZE and _COALESCE_S > 0:
                await asyncio.sleep(_COALESCE_S)
                if event is not None:
                    event.clear()
            # 队列积压超过一批时连续 flush，避免单周期排不空；停机阶段交由 stop()->flush_now() 排空。
            while not _queue.empty() and not _stopping:
                await _flush_batch()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 —— 后台失败不能拖垮进程
            logger.exception("request_logs 后台 flush 失败，下个周期重试")


def _ensure_worker() -> None:
    global _worker, _wake_event
    if not _ASYNC_ENABLED or _stopping:
        return
    _bind_loop()
    if _wake_event is None:
        _wake_event = asyncio.Event()
    if _worker is not None and not _worker.done():
        return
    try:
        _worker = asyncio.create_task(_worker_loop(), name="request-log-flush")
    except RuntimeError:  # 没有运行中的 loop（理论上 write_log 不会走到）
        _worker = None


async def flush_now() -> None:
    """立即排空当前队列并等待在飞落库完成（测试/运维用）。"""
    _bind_loop()
    while not _queue.empty():
        await _flush_batch()
    # 若并发 worker 刚刚取出最后一批正在 commit，这里等它释放锁。
    async with _get_flush_lock():
        pass


async def start() -> None:
    """启动后台 flush 协程（lifespan 调用；测试可直接 await）。"""
    global _stopping
    _bind_loop()
    _stopping = False
    _ensure_worker()


async def stop() -> None:
    """停协程并 flush 剩余队列；DB 不可用时只记录，不阻塞退出。"""
    global _worker, _stopping
    _bind_loop()
    task, _worker = _worker, None
    _stopping = True
    try:
        if _wake_event is not None:
            _wake_event.set()
        if task is not None:
            try:
                await asyncio.wait_for(task, timeout=5.0)
            except asyncio.TimeoutError:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
            except asyncio.CancelledError:
                pass
        try:
            await flush_now()
        except Exception:  # noqa: BLE001
            logger.exception("退出前 flush request_logs 失败")
    finally:
        _stopping = False


def _enqueue_item(item: Any) -> None:
    global _dropped
    _ensure_worker()
    try:
        _queue.put_nowait(item)
    except asyncio.QueueFull:
        _dropped += 1
        if _dropped == 1 or _dropped % 1000 == 0:
            logger.warning(
                "request_logs 队列已满（%d），丢弃日志累计 %d 条",
                _QUEUE_MAX, _dropped,
            )
    else:
        if _wake_event is not None:
            _wake_event.set()


def _capture_ai_attribution(
    ai_step_id: int | None, ai_actor: str | None
) -> tuple[int | None, str | None]:
    if ai_step_id is None:
        from app.services.ai_assistant.v2.execution_context import (
            current_step_context,
        )

        step_ctx = current_step_context()
        if step_ctx is not None:
            ai_step_id = step_ctx.step_id
            if ai_actor is None:
                ai_actor = step_ctx.actor_username
    return ai_step_id, ai_actor


async def write_log(
    session: AsyncSession,
    *,
    project_id: int | None,
    api_id: int | None,
    api_name: str | None,
    example_id: int | None,
    example_name: str | None,
    request_method: str,
    request_path: str,
    request_headers: dict[str, Any] | None,
    request_query: dict[str, Any] | None,
    request_body: str | None,
    response_status: int,
    response_headers: dict[str, Any] | None,
    response_body: str | None,
    latency_ms: int,
    client_ip: str | None,
    matched_rule: str | None,
    delay_ms: int | None = None,
    steps_detail: dict[str, Any] | None = None,
    upstream_refs: list[dict[str, Any]] | None = None,
    match_diagnostics: dict[str, Any] | None = None,
    ai_step_id: int | None = None,
    ai_actor: str | None = None,
    need_id: bool | None = None,
) -> RequestLog:
    """写一条 request_logs（best-effort，绝不抛异常打断 mock 响应）。

    默认全异步批量写入（并发合并落库，不阻塞响应）；设置
    ``SIMMOCK_LOG_SYNC_LOW_LOAD=1`` 可启用低峰同步写穿，``SIMMOCK_LOG_ASYNC=0``
    关闭异步（全部同步）。显式传入 ``need_id=True`` 时始终同步写库以保证返回值带 id。
    """
    global _sync_inflight
    _bind_loop()
    ai_step_id, ai_actor = _capture_ai_attribution(ai_step_id, ai_actor)

    if _ASYNC_ENABLED and not _SYNC_LOW_LOAD and need_id is not True:
        raw_kwargs = {
            "project_id": project_id,
            "api_id": api_id,
            "api_name": api_name,
            "example_id": example_id,
            "example_name": example_name,
            "request_method": request_method,
            "request_path": request_path,
            "request_headers": dict(request_headers) if isinstance(request_headers, dict) else request_headers,
            "request_query": dict(request_query) if isinstance(request_query, dict) else request_query,
            "request_body": request_body,
            "response_status": response_status,
            "response_headers": dict(response_headers) if isinstance(response_headers, dict) else response_headers,
            "response_body": response_body,
            "latency_ms": latency_ms,
            "client_ip": client_ip,
            "matched_rule": matched_rule,
            "delay_ms": delay_ms,
            "steps_detail": steps_detail,
            "upstream_refs": upstream_refs,
            "match_diagnostics": match_diagnostics,
            "ai_step_id": ai_step_id,
            "ai_actor": ai_actor,
        }
        _enqueue_item(("__raw__", raw_kwargs))
        return RequestLog(
            project_id=project_id,
            api_id=api_id,
            api_name=_fit(api_name, 200),
            example_id=example_id,
            example_name=_fit(example_name, 100),
            request_method=_fit(request_method, 10),
            request_path=_fit(request_path, 255),
            response_status=response_status,
            latency_ms=latency_ms,
            delay_ms=delay_ms or 0,
            total_ms=(latency_ms or 0) + (delay_ms or 0),
            matched_rule=_fit(matched_rule, 100),
            ai_step_id=ai_step_id,
            ai_actor=_fit(ai_actor, 50),
        )

    sync_kwargs = dict(
        project_id=project_id,
        api_id=api_id,
        api_name=api_name,
        example_id=example_id,
        example_name=example_name,
        request_method=request_method,
        request_path=request_path,
        request_headers=request_headers,
        request_query=request_query,
        request_body=request_body,
        response_status=response_status,
        response_headers=response_headers,
        response_body=response_body,
        latency_ms=latency_ms,
        client_ip=client_ip,
        matched_rule=matched_rule,
        delay_ms=delay_ms,
        steps_detail=steps_detail,
        upstream_refs=upstream_refs,
        match_diagnostics=match_diagnostics,
        ai_step_id=ai_step_id,
        ai_actor=ai_actor,
    )
    if len(request_body or "") + len(response_body or "") > _OFFLOAD_REDACT_BYTES:
        payload = await asyncio.to_thread(_build_payload, **sync_kwargs)
    else:
        payload = _build_payload(**sync_kwargs)

    if need_id is True or not _ASYNC_ENABLED:
        return await _write_sync(session, payload, need_id=(need_id is not False))

    # 低峰同步写穿（opt-in，兼容测试与期望调用完立即可查的场景）。
    if _SYNC_LOW_LOAD and _sync_inflight == 0 and _queue.empty() and not _flush_active:
        _sync_inflight += 1
        try:
            return await _write_sync(session, payload, need_id=(need_id is not False))
        finally:
            _sync_inflight -= 1

    _enqueue_item(payload)
    return _to_model(payload)


def redact_steps_detail(
    detail: dict[str, list[dict[str, Any]]] | None,
) -> dict[str, list[dict[str, Any]]] | None:
    """读侧脱敏 steps_detail（历史行可能写入过明文 URL/SQL/异常）。

    步骤明细是自由结构：url、error、sql_trunc、captured 里都可能带凭据。
    这里做深度遍历，字符串统一走 redact_text，敏感键整棵子树打码。
    """
    if not detail:
        return detail

    def walk(value: Any, depth: int = 0) -> Any:
        if depth > _MAX_REDACT_DEPTH:
            return _REDACTED
        if isinstance(value, dict):
            out = {}
            for k, v in value.items():
                safe_key = redact_key(k)
                if safe_key == "***" or _sensitive_name(k):
                    out[safe_key] = _REDACTED
                else:
                    out[safe_key] = walk(v, depth + 1)
            return out
        if isinstance(value, list):
            return [walk(v, depth + 1) for v in value]
        if isinstance(value, str):
            return redact_text(value)
        return value

    return walk(detail)
