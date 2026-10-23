"""URL 脱敏：凭据不得进日志与 steps_detail。"""
from app.utils.redact import redact_url


def test_strips_userinfo():
    assert redact_url("https://user:pass@host/x") == "https://host/x"


def test_redacts_sensitive_query():
    got = redact_url("https://host/x?api_key=AKIA123&page=2")
    assert "AKIA123" not in got
    assert "page=2" in got


def test_redacts_multiple_sensitive_keys():
    got = redact_url("https://h/x?token=t1&password=p1&secret=s1&access_token=a1")
    for leaked in ("t1", "p1", "s1", "a1"):
        assert leaked not in got


def test_clean_url_unchanged():
    assert redact_url("https://host/a/b?page=2#frag") == "https://host/a/b?page=2#frag"


def test_empty_and_garbage_safe():
    assert redact_url("") == ""
    assert redact_url(None) == ""
    assert redact_url("not a url") == "not a url"


def test_mask_renders_as_readable_stars():
    """掩码要渲染成可搜的 `***`，不能是 `%2A%2A%2A`。

    手册与 commit body 都按 `***` 描述掩码形态，运维也会照此在日志里检索；
    转义成 %2A 之后手册就成了假描述，排障时会怀疑「日志里根本没打码」。
    """
    got = redact_url("https://host/x?api_key=AKIA123&page=2")
    assert "api_key=***" in got, got
    assert "%2A" not in got, got
    # 顺带钉住：非敏感参数不受掩码形态改动影响
    assert "page=2" in got, got


def test_mask_readable_but_other_values_still_encoded():
    """掩码可读 ≠ 放弃整体编码：换行/空格仍要转义。

    若为图省事改用「原样输出」的 quote_via，`%0A` 会变成真换行，
    攻击者就能在日志里伪造多行记录（log forging）。这里把该性质钉死，
    防止后续为了可读性把编码整条丢掉。
    """
    got = redact_url("https://host/x?msg=hello world&nl=a%0Ab&api_key=v")
    assert "api_key=***" in got, got
    assert "\n" not in got, "真换行进日志＝可伪造多行记录"
    assert "%0A" in got, got
    assert " " not in got, "裸空格同样会破坏日志行结构"


def test_redact_text_keeps_bind_placeholders():
    """R8 P2-2：掩码 SQL 不能把 :request.* 占位打掉，否则试运行不弹上下文框。"""
    from app.utils.redact import redact_text

    sql = "SELECT * FROM t WHERE hash = :request.query.h AND token = :request.headers.x"
    out = redact_text(sql)
    assert ":request.query.h" in out, out
    assert ":request.headers.x" in out, out
    # 真值仍要掩码
    assert "SECRET" not in redact_text("SELECT * FROM t WHERE hash = 'SECRET'")


def test_redact_url_masks_indexed_and_percent_encoded_matrix_keys():
    """R8 P2-6：sign[0] 与 %3Bsign= 都是签名参数变体。"""
    from app.utils.redact import redact_url

    assert "SECRET" not in redact_url("https://h/p?sign[0]=SECRET&x=1")
    assert "SECRET" not in redact_url("https://h/p%3Bsign=SECRET")


def test_redact_text_masks_nested_json_xml_and_array_keys():
    """R8 P1-1：嵌套首键/XML/数组键/multipart 不能整体逃逸。"""
    from app.utils.redact import redact_text

    for raw, secret in [
        ('{"data":{"password":"NEST_PWD_LEAK"}}', "NEST_PWD_LEAK"),
        ('{"a":{"b":{"c":{"token":"NEST3_LEAK"}}}}', "NEST3_LEAK"),
        ("<req><sign>XML_LEAK</sign><password>XML_PWD</password></req>", "XML_LEAK"),
        ("sign[]=BODY_SARR&x_sign[]=BODY_XARR", "BODY_SARR"),
        ("sign[0]=BODY_IDX_LEAK", "BODY_IDX_LEAK"),
        ("sign%5B%5D=PCT_LEAK", "PCT_LEAK"),
        ('{"sign[]":"P5"}', "P5"),
    ]:
        out = redact_text(raw)
        assert secret not in out, (raw, out)
    # 正常结构不误伤
    for raw in ["error: failed at line 3", "items[]=1&page=2", "{{:request.query.h}}"]:
        assert redact_text(raw) == raw


def test_redact_text_masks_json_object_value_under_sensitive_key():
    """敏感键的值是对象/数组时，整棵子树都要掩，不能只看到 `{` 就放过。"""
    from app.utils.redact import redact_text

    out = redact_text('{"password":{"nested":"OBJ_SECRET"}}')
    assert "OBJ_SECRET" not in out, out
    out = redact_text('{"data":{"password":["A_SECRET","B_SECRET"]}}')
    assert "A_SECRET" not in out and "B_SECRET" not in out, out


def test_redact_body_malformed_json_xml_and_semicolon_forms():
    """R9 P1/P2：畸形 JSON、XML 宽词表、`;` 分隔表单、preamble multipart 都不漏。"""
    from app.services.log_writer import redact_body

    json_cases = [
        '{"data":{"password":"X1"},}',
        "{'data':{'password':'X2'}}",
        '{"data":{"password":"X4"}} // trailing comment',
        'payload={"data":{"password":"MAL2"}}',
    ]
    for raw in json_cases:
        out = redact_body(raw, {"content-type": "application/json"})
        assert "X1" not in out and "X2" not in out and "X4" not in out and "MAL2" not in out, out

    xml = "<req><key>TAG_KEY</key><sig>TAG_SIG</sig><pwd>TAG_PWD</pwd></req>"
    out = redact_body(xml, {"content-type": "application/xml"})
    for marker in ("TAG_KEY", "TAG_SIG", "TAG_PWD"):
        assert marker not in out, out

    out = redact_body("user=a;password=SEMI_SECRET", {
        "content-type": "application/x-www-form-urlencoded"})
    assert "SEMI_SECRET" not in out, out

    body = ('preamble\r\n--b\r\nContent-Disposition: form-data; name="password"'
            '\r\n\r\nPRE_SECRET\r\n--b--')
    out = redact_body(body, {"content-type": "multipart/form-data; boundary=b"})
    assert "PRE_SECRET" not in out, out


def test_redact_text_namespaced_xml_and_nested_embedded_vectors():
    """R9 P1/P2：命名空间 XML、外层键吞内层、SQL 引号包裹、query 内矩阵参数。"""
    from app.utils.redact import redact_text, redact_url

    xml = "<ns:req><ns:sign>NS_LEAK</ns:sign><ns:password>NS_PWD</ns:password></ns:req>"
    out = redact_text(xml)
    assert "NS_LEAK" not in out and "NS_PWD" not in out, out

    for raw, marker in [
        ('x=1 {"password":{"v":"ERR_OBJ"}}', "ERR_OBJ"),
        ("invalid param: sign%255B%255D=Q_SWALLOW", "Q_SWALLOW"),
        ("WHERE s='?sign%255B%255D=SQL_DBL'", "SQL_DBL"),
    ]:
        out = redact_text(raw)
        assert marker not in out, (raw, out)

    out = redact_url("https://x.com/p?a=1%3Bsign=U_SEMI")
    assert "U_SEMI" not in out, out
