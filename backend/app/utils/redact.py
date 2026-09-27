"""URL 脱敏：剥 userinfo、遮敏感 query 值。

step_runner 曾把 http_url 原样写进 request_logs.steps_detail，失败 warning 里
也带完整 URL，而 http_url 允许 userinfo 与任意 query，于是
https://user:pass@host/ 与 ?api_key=... 会明文落库。日志与明细共用这一个函数，
避免两处口径漂移。

覆盖范围有限，别当通用凭据清洗器用：只处理 userinfo 与「参数名命中
_SENSITIVE 的 query 值」；`;` 矩阵参数、fragment、以及解析失败时的
return raw 兜底都不覆盖（后两者见 redact_url 的 except 分支注释）。
"""
from __future__ import annotations

from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode, quote

# query 参数名 → 该参数的值是否算凭据。判定只做「参数名精确匹配（小写）」，
# 不做子串包含：子串包含会把 keyword/tokenizer/session 这类正常业务参数
# 一起吃掉，排障时日志失真同样有害。代价是 X-Api-Key 这类变形写法收不全，
# 故下面把常见变形逐个显式列出。
_SENSITIVE = {
    # —— 简报基线词表（一字不改，全部保留）——
    "api_key", "apikey", "key", "token", "access_token", "password",
    "passwd", "pwd", "secret", "signature", "auth",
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
    # 签名简写：部分网关用 sig 而非 signature
    "sig",
    # 签名：支付宝/微信 v2 支付的签名参数名就是 sign（本产品对接的支付域内
    # 高频形态），与 signature 同义但拼写不同，漏掉即漏掉支付回调的签名字段
    "sign",
    # 一次性口令：短时效但可完成登录/支付
    "otp", "totp",
    # header 形态落到 query 的常见写法（含云厂商签名四件套）
    "x-api-key", "x_api_key", "x-auth-token", "x_auth_token",
    "x-amz-signature", "x-amz-credential", "x-amz-security-token",
    # CSRF 令牌：会话绑定，泄露等于把会话交出去
    "csrf_token", "csrftoken",
}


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
        return quote(s, safe=safe + "*",
                     encoding=encoding or "utf-8", errors=errors or "strict")

    if not raw:
        return ""
    try:
        parts = urlsplit(raw)
        if not parts.scheme or not parts.netloc:
            return raw                      # 不是 URL，原样返回，不加工
        netloc = parts.netloc.rsplit("@", 1)[-1]      # 剥 userinfo
        pairs = parse_qsl(parts.query, keep_blank_values=True)
        if pairs:
            q = urlencode(
                [(k, "***" if k.lower() in _SENSITIVE else v) for k, v in pairs],
                quote_via=_quote_keep_mask)
        else:
            q = parts.query
        return urlunsplit((parts.scheme, netloc, parts.path, q, parts.fragment))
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
        # 取舍：这条兜底的价值是「不让脱敏失败把 URL 变空、免得排障时凭空多出
        # 一个 URL 丢失的假象」；代价就是上面这一次脱敏失效。换成空串能堵住
        # 泄露，但会把「URL 记空了」和「URL 真没了」混为一谈，排障成本更高。
        # 已知取舍，待办跟进（不在这层改，见任务 2 报告的 L1/L2 与本节）。
        return raw
