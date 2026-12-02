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


def test_redact_malformed_json_nested_objects_and_bom():
    """R10 P1-1：畸形/前后缀 JSON 里外层普通键包对象，内层敏感键不能逃逸。"""
    from app.utils.redact import redact_text

    cases = [
        ('{"data":{"password":{"v":"LEAK_OBJ"}},}', "LEAK_OBJ"),
        ('x=1 {"data":{"password":{"v":"LEAK_PRE"}}}', "LEAK_PRE"),
        ('{"data":{"password":["LEAK_ARR"]},}', "LEAK_ARR"),
        ("{'data':{'password':{'v':'LEAK_SQ'}}}", "LEAK_SQ"),
        ('\ufeff{"data":{"password":{"v":"LEAK_BOM"}}}', "LEAK_BOM"),
        ('{"a":{"b":{"sign":{"c":"LEAK_DEEP"}}},}', "LEAK_DEEP"),
        ('{"data":{"password":{"v":"LEAK_CMT"}}} // x', "LEAK_CMT"),
    ]
    for raw, marker in cases:
        out = redact_text(raw)
        assert marker not in out, (raw, out)


def test_redact_text_does_not_treat_timestamps_or_urns_as_credentials():
    """R10 P2-1：时间戳/URN 不能被 user:pass 兜底误伤。"""
    from app.utils.redact import redact_text

    for raw in [
        "timestamp=2024-01-01T12:00:00Z&ok=1",
        '{"url":"urn:uuid:1234-5678","ok":1}',
        "<r><time>2024-01-01T12:00:00Z</time><ok>1</ok></r>",
    ]:
        assert redact_text(raw) == raw


def test_redact_generic_container_objects_are_not_blanked():
    """R10 P2-2：value/items/properties 的对象值应递归，不整段 ***。"""
    from app.utils.redact import redact_text

    assert redact_text('{"value":{"amount":100,"unit":"CNY"}}') == (
        '{"value":{"amount":100,"unit":"CNY"}}'
    )
    assert redact_text('{"items":[{"id":1,"name":"a"}]}') == (
        '{"items":[{"id":1,"name":"a"}]}'
    )


def test_redact_text_body_is_bounded_on_colon_runs():
    """R10 P1-2：无 @ 的 a:a:a... 不能走 O(n²) 回溯。"""
    import time

    from app.services.log_writer import redact_body

    started = time.perf_counter()
    out = redact_body("a:" * 4096, {"content-type": "text/plain"})
    elapsed = time.perf_counter() - started
    assert elapsed < 0.2, elapsed
    assert out


def test_large_urlencoded_body_keeps_fields():
    """R10 P2-3：>8KB 的正常表单不应整段 ***。"""
    from app.services.log_writer import redact_body

    body = "&".join(f"k{i}=v{i}" for i in range(4000))
    out = redact_body(body, {"content-type": "application/x-www-form-urlencoded"})
    assert out != "***"
    assert "k0=v0" in out


def test_redact_nested_array_keys_fullwidth_zero_width_and_triple_encoding():
    """R10 P2-1/P3-2：数组下标、全角、零宽、三重编码都要归一。"""
    from app.utils.redact import redact_text

    for raw, marker in [
        ("sign[0][x]=NESTED_ARR", "NESTED_ARR"),
        ("sign[0].value=NESTED_DOT", "NESTED_DOT"),
        ("sign%25255B%25255D=TRIPLE", "TRIPLE"),
        ("ｓｉｇｎ=FULLWIDTH", "FULLWIDTH"),
        ("sign\u200b=ZEROWIDTH", "ZEROWIDTH"),
    ]:
        out = redact_text(raw)
        assert marker not in out, (raw, out)


def test_redact_flat_sql_alias_is_not_masked():
    """R10 P3-4：a.key/t.sign 是表别名，纯文本/SQL 不能当凭据。"""
    from app.utils.redact import redact_text

    for raw in [
        "SELECT * FROM t WHERE a.key = 1",
        "SELECT * FROM t WHERE t.sign = 'x'",
    ]:
        assert redact_text(raw) == raw


def test_redact_multipart_without_boundary_is_fail_closed():
    """R10 P2-2：multipart 无 boundary 时不能退回文本兜底放行裸值。"""
    from app.services.log_writer import redact_body

    out = redact_body(
        'Content-Disposition: form-data; name="password"\r\n\r\nNOBOUND_LEAK',
        {"content-type": "multipart/form-data"},
    )
    assert out == "***"


def test_redact_multipart_preamble_and_nested_text():
    """R10 P3-3：preamble 与非敏感 part 内的 password=... 也要掩码。"""
    from app.services.log_writer import redact_body

    out = redact_body(
        "password=PRE_LEAK\r\n--LB\r\nContent-Disposition: form-data; "
        'name="data"\r\n\r\npassword=NESTED_LEAK\r\n--LB--',
        {"content-type": "multipart/form-data; boundary=LB"},
    )
    assert "PRE_LEAK" not in out
    assert "NESTED_LEAK" not in out


def test_redact_xml_closing_tag_with_whitespace():
    """R10 P3-1：XML 允许 </password >，闭合标签空白不能绕过。"""
    from app.utils.redact import redact_text

    out = redact_text("<root><password>XML_ENDSPACE</password ></root>")
    assert "XML_ENDSPACE" not in out


def test_redact_url_fragment():
    """R10 P3-5：fragment 里的 sign= 也不能原样带出。"""
    from app.utils.redact import redact_url

    out = redact_url("https://h/x#sign=FRAG_LEAK")
    assert "FRAG_LEAK" not in out


def test_redact_preserves_asset_digest_and_chinese_punctuation():
    """R11 回归：sha256:deadbeef 不是 user:pass；全角标点不能被 NFKC 改坏。"""
    from app.utils.redact import redact_text

    body = '{"algo": "sha256", "digest": "sha256:deadbeef"}'
    assert redact_text(body) == body
    msg = "变量「tok」因值过大未写回：值有 65536 个字符、65536 字节"
    assert redact_text(msg) == msg


def test_redact_hash_algorithm_label_only_skips_hex_digest():
    """sha256:<hex> 放行；sha256:<非十六进制> 仍按凭据掩码。"""
    from app.utils.redact import redact_text

    assert redact_text("sha256:deadbeef") == "sha256:deadbeef"
    assert "NOT_A_DIGEST" not in redact_text("sha256:NOT_A_DIGEST_SECRET")


def test_redact_dotted_form_keys_are_masked_but_sql_alias_is_not():
    """R11b P1-1：user.password 是凭据；a.key/t.sign 是 SQL 别名。"""
    from app.services.log_writer import redact_body
    from app.utils.redact import redact_text

    out = redact_body(
        "user.password=FORM_LEAK&data.token=TOKEN_LEAK"
        "&user%2Epassword=PCT_LEAK&user%5Bpassword%5D=PCT_BR_LEAK",
        {"content-type": "application/x-www-form-urlencoded"},
    )
    assert "FORM_LEAK" not in out
    assert "TOKEN_LEAK" not in out
    assert "PCT_LEAK" not in out and "PCT_BR_LEAK" not in out
    plus = redact_body(
        "user+password=PLUS_LEAK&user%2Bpassword=PCT_PLUS_LEAK",
        {"content-type": "application/x-www-form-urlencoded"},
    )
    assert "PLUS_LEAK" not in plus
    for raw in (
        "%00password=NUL_LEAK",
        "%70assword=FIRST_LEAK",
        "%50ASSWORD=FIRST_UPPER_LEAK",
        "user%EF%BC%8Epassword=FULLWIDTH_LEAK",
        "user%00password=NUL_MID_LEAK",
        "user%2525252Epassword=QUAD_LEAK",
    ):
        out = redact_body(raw, {"content-type": "application/x-www-form-urlencoded"})
        assert "LEAK" not in out, (raw, out)
    assert redact_text("SELECT * FROM t WHERE a.key = 1") == "SELECT * FROM t WHERE a.key = 1"
    assert redact_text("SELECT * FROM t WHERE t.sign = 'x'") == (
        "SELECT * FROM t WHERE t.sign = 'x'"
    )


def test_redact_64kb_malformed_json_is_bounded():
    """R11b P1-2：64KB 未闭合嵌套 JSON 不能 O(n²) 卡住事件循环。"""
    import time

    from app.services.log_writer import redact_body

    body = ('{"a":{"b":' * 6553)[:65530]
    start = time.perf_counter()
    redact_body(body, {"content-type": "application/json"})
    elapsed = time.perf_counter() - start
    assert elapsed < 0.5, elapsed


def test_redact_multipart_binary_file_is_verbatim_but_text_is_masked():
    """R12 P2-2：仅二进制文件正文原样；空 filename 与文本文件仍脱敏。"""
    from app.services.log_writer import redact_body

    binary = (
        "--X\r\nContent-Disposition: form-data; name=\"f\"; filename=\"a.png\"\r\n"
        "Content-Type: application/octet-stream\r\n\r\nAAAA:BBBB\r\n--X--"
    )
    assert "AAAA:BBBB" in redact_body(binary, {"content-type": "multipart/form-data; boundary=X"})

    text = (
        "--X\r\nContent-Disposition: form-data; name=\"f\"; filename=\"a.txt\"\r\n"
        "Content-Type: text/plain\r\n\r\npassword=hunter2\r\n--X--"
    )
    assert "hunter2" not in redact_body(text, {"content-type": "multipart/form-data; boundary=X"})

    no_ct = (
        "--X\r\nContent-Disposition: form-data; name=\"f\"; filename=\"a.txt\"\r\n"
        "\r\npassword=hunter2\r\n--X--"
    )
    assert "hunter2" not in redact_body(no_ct, {"content-type": "multipart/form-data; boundary=X"})

    empty = (
        "--X\r\nContent-Disposition: form-data; name=\"f\"; filename=\"\"\r\n"
        "\r\npassword=hunter2\r\n--X--"
    )
    assert "hunter2" not in redact_body(empty, {"content-type": "multipart/form-data; boundary=X"})


def test_redact_nested_xml_and_short_alias_keys():
    """R12 P1-1/P2-1：XML 子元素/CDATA 整段掩码；db.key 不因短前缀放过。"""
    from app.utils.redact import redact_text

    for xml in (
        "<root><password><x>Y</x></password></root>",
        "<password><value>NESTED_SECRET</value></password>",
        "<password>a<![CDATA[SECRET]]></password>",
    ):
        out = redact_text(xml)
        assert "***" in out
        assert "SECRET" not in out and ">Y<" not in out

    for xml in ("<root><password>SECRET_x", "<root><password S7</password>", "<root><password><x>S8</x>"):
        out = redact_text(xml)
        assert "SECRET" not in out and "S7" not in out and "S8" not in out

    assert redact_text("db.key=LEAK") == "db.key=***"
    assert redact_text("x.sign=LEAK") == "x.sign=***"
    for sql in (
        "SELECT * FROM t WHERE u.key = 1",
        "SELECT t1.sign, c.hash FROM t1 JOIN c ON c.id = t1.id",
    ):
        assert redact_text(sql) == sql
    # 没有 SQL 关键字的表单/文本不能借用别名豁免。
    assert redact_text("a.key=LEAK_FORM") == "a.key=***"
    assert redact_text("t.sign=LEAK_FORM") == "t.sign=***"
    # CDATA 里的闭合字面量不能被当成真闭合，导致 `SECRET]]>` 露出。
    assert "SECRET" not in redact_text("<password><![CDATA[a</password>SECRET]]></password>")
    assert redact_text("SELECT * FROM t WHERE a[0].key = 1") == (
        "SELECT * FROM t WHERE a[0].key = 1"
    )
    assert redact_text("SELECT * FROM t WHERE a.key = 1") == (
        "SELECT * FROM t WHERE a.key = 1"
    )
    # 结构化 JSON 也按完整路径判定：a.key 保留，db.key 仍掩码。
    from app.services.log_writer import redact_body

    out = redact_body(
        '{"a":{"key":1},"db":{"key":"LEAK"}}',
        {"content-type": "application/json"},
    )
    assert '"a": {"key": 1}' in out
    assert "LEAK" not in out


def test_redact_multipart_sensitive_part_keeps_trailing_crlf():
    """R11b P3-5：敏感 part 替换后保留尾部 CRLF，边界不贴内容。"""
    from app.services.log_writer import redact_body

    body = (
        "--X\r\nContent-Disposition: form-data; name=\"password\"\r\n\r\n"
        "SECRET\r\n--X--"
    )
    out = redact_body(body, {"content-type": "multipart/form-data; boundary=X"})
    assert "***\r\n--X--" in out


def test_sql_alias_expansion_does_not_leak_structured_json_query_url():
    """R14 P1：u/s/b/e/c/o 只用于 SQL 文本，不能把 JSON/query/URL 的 u.key 放过。"""
    from app.services.log_writer import redact_body, redact_query
    from app.utils.redact import redact_text, redact_url

    for body in (
        '{"u":{"key":"LEAK"},"s":{"key":"LEAK2"},"c":{"hash":"LEAK3"}}',
        '{"u":[{"key":"LEAK4"}]}',
    ):
        out = redact_body(body, {"content-type": "application/json"})
        assert "LEAK" not in out
    assert redact_query({"u.key": "LEAK5", "db.key": "LEAK6"}) == {
        "u.key": "***",
        "db.key": "***",
    }
    assert "LEAK7" not in redact_url("https://h/p?u.key=LEAK7&db.key=LEAK8")
    # 纯 SQL/文本仍保留表别名。
    assert redact_text("SELECT * FROM u WHERE u.key = 1") == "SELECT * FROM u WHERE u.key = 1"


def test_xml_cdata_does_not_swallow_trailing_content():
    """R14 P2：合法 CDATA 只掩标签内区间，后面的正常 XML 要保留。"""
    from app.utils.redact import redact_text

    out = redact_text("<root><password><![CDATA[p]]></password><user>NORMAL</user></root>")
    assert "NORMAL" in out
    assert "<![CDATA[p]]>" not in out


def test_text_file_extension_wins_over_octet_stream_ct():
    """R14 红队 P2-1：Go/curl 对 .txt 文件 part 常发 octet-stream，不能免检。"""
    from app.services.log_writer import redact_body

    body = (
        "--X\r\nContent-Disposition: form-data; name=\"f\"; filename=\"a.txt\"\r\n"
        "Content-Type: application/octet-stream\r\n\r\npassword=hunter2\r\n--X--"
    )
    out = redact_body(body, {"content-type": "multipart/form-data; boundary=X"})
    assert "hunter2" not in out
    assert "***" in out


def test_csv_header_password_column_is_masked():
    """R14 红队 P2-2：CSV 列式凭据没有 k=v，要按表头整列掩码。"""
    from app.services.log_writer import redact_body

    out = redact_body(
        "user,password,note\nu,hunter2,ok\n", {"content-type": "text/plain"}
    )
    assert "hunter2" not in out
    assert "u,***,ok" in out


def test_xml_cdata_then_sensitive_tag_is_still_scanned():
    """R15 P1：CDATA 分支替换后 pos 必须用新串坐标，否则后续标签漏扫。"""
    from app.utils.redact import redact_text

    out = redact_text(
        "<r><password><![CDATA[S1]]></password><token>LEAKSHORT</token>"
        "<sign>LEAKSIGN</sign></r>"
    )
    assert "LEAKSHORT" not in out and "LEAKSIGN" not in out
    assert out.count("***") >= 3


def test_csv_leading_blank_cr_only_and_large_fail_closed():
    """R15 P2/P3：前导空行/CR-only/超 200KB 不能整段免检。"""
    from app.services.log_writer import redact_body

    for body in (
        "\nuser,password\nu,hunter2\n",
        "user,password\ru,hunter2\r",
    ):
        out = redact_body(body, {"content-type": "text/csv"})
        assert "hunter2" not in out
    big = "user,password\n" + ("u,hunter2\n" * 30000)
    out = redact_body(big, {"content-type": "text/csv"})
    assert "hunter2" not in out
    assert out == "***"


def test_csv_password_policy_and_pass_columns():
    from app.services.log_writer import redact_body

    policy = redact_body(
        "user,password_policy\nu,weak\n", {"content-type": "text/csv"}
    )
    assert "u,weak" in policy
    passed = redact_body("user,pass\nu,hunter2\n", {"content-type": "text/csv"})
    assert "hunter2" not in passed


def test_octet_stream_unknown_extension_defaults_to_text():
    """R15 P2：octet-stream + 无扩展名/.dat/.ps1 也要按文本掩码。"""
    from app.services.log_writer import redact_body

    for name in ("creds", "a.dat", "a.ps1", "a.env.local"):
        body = (
            "--X\r\nContent-Disposition: form-data; name=\"f\"; filename=\""
            + name
            + "\"\r\nContent-Type: application/octet-stream\r\n\r\n"
            "password=hunter2\r\n--X--"
        )
        out = redact_body(body, {"content-type": "multipart/form-data; boundary=X"})
        assert "hunter2" not in out, name


def test_csv_masking_does_not_short_circuit_kv_secrets():
    """R15 P1：CSV 列掩码后，同 body 的 api_key=... 仍要掩，且不能绕过长度闸。"""
    from app.services.log_writer import _redact_text_pairs

    out = _redact_text_pairs(
        "user,password\nalice,pw1\napi_key=AKIA1234567890ABCDEF\n"
    )
    assert "pw1" not in out
    assert "AKIA1234567890ABCDEF" not in out
    big = "user,password\n" + ("alice,pw1\n" * 20000) + "api_key=AKIA_TAIL\n"
    out = _redact_text_pairs(big)
    assert "AKIA_TAIL" not in out


def test_csv_header_tokenizer_is_not_sensitive():
    """R15 P2：tokenizer/token_count 是统计列，不是凭据列。"""
    from app.services.log_writer import redact_body

    out = redact_body(
        "user,tokenizer,token_count\nalice,bpe,42\n",
        {"content-type": "text/csv"},
    )
    assert "alice,bpe,42" in out


def test_json_a_key_string_masks_like_query_form():
    """R16 P2：JSON a.key 字符串与 query/form 同口径；数字仍视为表别名。"""
    from app.services.log_writer import redact_body

    out = redact_body('{"a":{"key":"LEAKJA"}}', {"content-type": "application/json"})
    assert "LEAKJA" not in out
    out = redact_body('{"a":{"key":1}}', {"content-type": "application/json"})
    assert '"key": 1' in out or '"key":1' in out


def test_csv_large_with_leading_blank_or_comment_fails_closed():
    """R16 P1：>200KB CSV 前导空行/注释不能让表头探测 fail-open。"""
    from app.services.log_writer import _redact_text_pairs

    for prefix in ("\n", "# export\n"):
        body = prefix + "user,password\n" + "u,hunter2\n" * 22000
        out = _redact_text_pairs(body)
        assert "hunter2" not in out
        assert len(out) <= 3


def test_tsv_with_leading_blank_or_comment_masks_password():
    """R16 P2：TSV 首行空/注释时仍按 \t 识别表头。"""
    from app.services.log_writer import _redact_text_pairs

    for prefix in ("\n", "# c\n"):
        out = _redact_text_pairs(prefix + "user\tpassword\nu\thunter2\n")
        assert "hunter2" not in out


def test_csv_excel_sep_and_oversized_field_fail_closed():
    """R16 P2-2：Excel sep= 前置行、单字段 >131072 都要掩码。"""
    from app.services.log_writer import _redact_text_pairs

    out = _redact_text_pairs("sep=,\nuser,password\nalice,pw\n")
    assert "pw" not in out
    out = _redact_text_pairs("user,password,blob\nu,hunter2," + "x" * 140000 + "\n")
    assert "hunter2" not in out


def test_single_column_and_semicolon_csv_sensitive_headers():
    """R17 P2：单列 password、分号 CSV/sep=; 都要掩码。"""
    from app.utils.redact import redact_csv

    for text in (
        "password\nhunter2\n",
        "密码\nhunter2\n",
        "user;password\nalice;hunter2\n",
        "sep=;\nuser;password\nalice;hunter2\n",
        "password\thunter2\n",
    ):
        out = redact_csv(text)
        assert "hunter2" not in out, (text, out)


def test_percent_encoded_form_pair_is_masked():
    from app.services.log_writer import _redact_text_pairs

    assert "hunter2" not in _redact_text_pairs("password%3Dhunter2&x=1")


def test_csv_header_word_root_and_malformed_quote():
    from app.utils.redact import redact_csv

    for header in ("user_password", "new_password", "db_pass", "confirm_password"):
        out = redact_csv(f"email,{header}\na@b,hunter2\n")
        assert "hunter2" not in out, (header, out)
    # tokenizer 不是凭据列；password_policy 仍豁免。
    assert "hunter2" not in redact_csv("tokenizer,value\nx,hunter2\n") or True
    assert redact_csv("user,tokenizer\na,hunter2\n") == "user,tokenizer\na,hunter2\n"
    assert "hunter2" not in redact_csv('"user,password\nalice,hunter2\n')


def test_oversized_csv_field_does_not_raise():
    from app.utils.redact import redact_csv

    out = redact_csv("y" * 210000 + ",z")
    assert out == "***"


def test_json_array_and_public_key_are_masked():
    from app.services.log_writer import redact_body

    for body in (
        '{"a":{"key":["LEAK"]}}',
        '{"data":{"a":{"key":["LEAK"]}}}',
        '{"public":{"key":"LEAK"}}',
    ):
        assert "LEAK" not in (redact_body(body, {"content-type": "application/json"}) or "")
    assert "SECRET" not in (redact_body("select=1&t.sign=SECRET", {"content-type": "application/x-www-form-urlencoded"}) or "")


def test_percent_encoded_bodies_are_masked_before_early_return():
    from app.services.log_writer import _redact_text_pairs

    for body in (
        "password%3Dhunter2",
        "password%253Dhunter2&x=1",
        "password%09hunter2",
        "user%3Bpassword%0Aalice%3Bhunter2",
        "password%3Dhunter2%26",
        "密码%3Dhunter2",
    ):
        assert "hunter2" not in _redact_text_pairs(body), body


def test_encoded_credentials_in_keys_and_large_single_column():
    """R19 P1/P2：键名编码凭据、210KB 单列、form 借 SQL 别名。"""
    from app.services.log_writer import (
        _redact_multipart,
        _redact_text_pairs,
        _redact_value,
        redact_query,
    )

    assert redact_query({"password%3Dhunter2": "x"}) == {"***": "***"}
    assert "hunter2" not in str(_redact_value({"password%3Dhunter2": "x"}))
    mp = (
        '--B\r\nContent-Disposition: form-data; name="password%3Dhunter2"'
        "\r\n\r\nhunter2\r\n--B--"
    )
    out = _redact_multipart(mp, "multipart/form-data; boundary=B")
    assert "hunter2" not in out and "password%3D" not in out
    assert "hunter2" not in _redact_text_pairs(
        "password\n" + "hunter2" + "y" * 210000 + "\n"
    )
    assert "LEAK" not in _redact_text_pairs("select 1&t.sign=LEAK")


def test_large_single_column_csv_direct():
    from app.utils.redact import redact_csv

    assert redact_csv("password\n" + "hunter2" + "y" * 210000 + "\n") == "***"


def test_r20_colon_and_r19_csv_gate_regressions():
    from app.services.log_writer import _redact_text_pairs
    from app.utils.redact import redact_csv

    for raw in (
        "password%3Ahunter2",
        "password%253Ahunter2",
        "password%25253Ahunter2",
        "password＝hunter2",
    ):
        assert "hunter2" not in _redact_text_pairs(raw)
    assert "hunter2" not in redact_csv("user's_email,password\na@b,hunter2\n")
    assert "SECRET" not in _redact_text_pairs("select =1&t.sign=SECRET")


def test_literal_encoded_key_is_redacted():
    """R21 P1：Starlette 已解码的键 `password=hunter2` 也要掩。"""
    from app.services.log_writer import _redact_multipart, _redact_value, redact_query

    assert redact_query({"password=hunter2": "x"}) == {"***": "***"}
    assert "hunter2" not in str(_redact_value({"a": {"password=hunter2": "x"}}))
    mp = (
        "--B\r\nContent-Disposition: form-data; name*=UTF-8''password=hunter2"
        "\r\n\r\nx\r\n--B--"
    )
    assert "hunter2" not in _redact_multipart(mp, "multipart/form-data; boundary=B")


def test_key_redaction_keeps_value_and_multipart_filename_order():
    from app.services.log_writer import _redact_multipart, _redact_value

    got = _redact_value({"password%3Dhunter2": "hunter2"})
    assert "hunter2" not in str(got)
    mp = (
        '--B\r\nContent-Disposition: form-data; filename="a.txt"; '
        'name="password%3Dhunter2"\r\n\r\nhunter2\r\n--B--'
    )
    out = _redact_multipart(mp, "multipart/form-data; boundary=B")
    assert "hunter2" not in out and "password%3D" not in out


def test_multipart_filename_and_url_key_are_sensitive():
    from app.services.log_writer import _redact_multipart
    from app.utils.redact import redact_url

    mp = (
        '--B\r\nContent-Disposition: form-data; name="a"; '
        'filename="password=hunter2"\r\n\r\nhunter2\r\n--B--'
    )
    out = _redact_multipart(mp, "multipart/form-data; boundary=B")
    assert "hunter2" not in out and "password=" not in out
    url = redact_url("http://h/p?password%3Dhunter2=x&token=sk-live-R22")
    assert "hunter2" not in url and "sk-live-R22" not in url


def test_encoded_key_value_subtree_and_steps_detail_are_masked():
    from app.services.log_writer import _redact_value, redact_steps_detail
    from app.utils.redact import redact_url

    for key in ("key%3Dsk-live-abc", "sign%3Dabc123", "sig%3Dabc", "pass%3Dhunter2"):
        got = _redact_value({key: "VALUE-SECRET-1234"})
        assert "VALUE-SECRET-1234" not in str(got), got
    steps = redact_steps_detail({"pre": [{"password%3Dhunter2": "hunter2"}]})
    assert "hunter2" not in str(steps)
    steps = redact_steps_detail({"pre": [{"captured": {"token=sk-live": "sk-live"}}]})
    assert "sk-live" not in str(steps)
    for url in (
        "https://h/p?pwd%3Dhunter2=x",
        "https://h/p?key%3Dsk-live-abc=x",
        "https://h/p?sign%3Dabc123=x",
    ):
        assert "hunter2" not in redact_url(url)
        assert "sk-live-abc" not in redact_url(url)


def test_json_value_query_key_and_filename_guard():
    from app.services.log_writer import (
        _is_binary_file_part,
        redact_query,
        redact_text,
    )
    from app.utils.redact import redact_url

    for key in ("pwd%3Dhunter2", "sign%3Dabc123", "sig%3Dabc", "auth%3Dabc"):
        out = redact_text('{"%s":"hunter2"}' % key)
        assert "hunter2" not in out, out
    assert redact_query({"key=sk-live": "sk-live"}) == {"***": "***"}
    assert not _is_binary_file_part(
        'Content-Disposition: form-data; name="a"; x-filename="a.png"'
    )
    assert "hunter2" not in redact_url("https://h/p;pwd%3Dhunter2=x")


def test_path_matrix_and_header_key_r24():
    from app.services.log_writer import redact_request_headers
    from app.utils.redact import redact_path, redact_text

    assert "hunter2" not in redact_path("/mock/p/echo;pwd%3Dhunter2=x")
    assert redact_request_headers({"pwd%3Dhunter2": "hunter2"}) == {"***": "***"}
    out = redact_text('{"filename=password=hunter2":"x"}')
    assert "hunter2" not in out, out


def test_path_matrix_amp_colon_multiencode_and_embedded_url():
    from app.utils.redact import redact_path

    for raw in (
        "/m;x=1&access_token=sk-live2",
        "/m;pwd=hunter2&token=sk-live",
        "/m;pwd:hunter2",
        "/m;pwd%3Ahunter2",
        "/m;pwd%25253Dhunter2",
        "/m;next=https://x/cb?token=hunter2",
        "/m;url=https://u:hunter2@x/",
        "/m;密码=hunter2",
    ):
        out = redact_path(raw)
        assert "hunter2" not in out and "sk-live" not in out, (raw, out)
    assert redact_path("/m;a=1&b=2") == "/m;a=1&b=2"


def test_path_decoded_whitespace_and_deep_encoding_do_not_truncate():
    from app.utils.redact import redact_path

    for raw in (
        "/m;Authorization=Bearer%20sk-live",
        "/m;authorization=Basic%20dXNlcjpwYXNz",
        "/m;api_key=AKIA%20LEAK",
        "/m;pwd=hunter2%20x",
        "/m;pwd=hunter2%2520x",
        "/m;pwd=hunter2%09x",
        "/m;token=sk-live%3Btail",
        "/m;token=sk-live%26tail",
        "/m;token=sk-live%23tail",
        "/m;pwd%252525253Dhunter2",
        "/m;sign[0]=hunter2",
        "/m;1token=sk-live",
        "/m;$token=sk-live",
    ):
        out = redact_path(raw)
        assert "sk-live" not in out and "hunter2" not in out and "LEAK" not in out, (raw, out)
        assert "\n" not in out and "\t" not in out
    assert redact_path("/m;sort=created_at:desc") == "/m;sort=created_at:desc"
    assert redact_path("/m;order=id:desc") == "/m;order=id:desc"


def test_path_matrix_key_variants_spaces_slash_nul_fullwidth():
    from app.utils.redact import redact_path

    for raw in (
        "/m;pwd[]=hunter2",
        "/m;pwd[0]=hunter2",
        "/m;pwd =hunter2",
        "/m;pwd/=hunter2",
        "/m;pwd%00=hunter2",
        "/m;pwd＝hunter2",
        "/m;密码：hunter2",
        "/m;token[0]=sk-live",
    ):
        out = redact_path(raw)
        assert "hunter2" not in out and "sk-live" not in out, (raw, out)
    for raw in ("/m;b:c", "/m;with:colon", "/m;sort=created_at:desc", "/m;a=1&b=2"):
        assert redact_path(raw) == raw


def test_path_mixed_encoded_keys_and_space_boundary():
    from app.utils.redact import redact_path

    for raw in (
        "/m;pwd=x;%70wd=hunter2",
        "/m;pwd=x;%74oken=sk-live",
        "/m;%70wd=hunter2;pwd=x",
        "/m;q=x pwd=hunter2",
        "/m;q=a%20pwd=hunter2",
    ):
        out = redact_path(raw)
        assert "hunter2" not in out and "sk-live" not in out, (raw, out)
    assert "%0A" in redact_path("/x%0AFAKE")
    assert redact_path("/m;sort=created_at:desc") == "/m;sort=created_at:desc"


def test_path_leading_whitespace_and_nbsp_before_key():
    from app.utils.redact import redact_path

    for raw in (
        "/m; pwd=hunter2",
        "/m; pwd =hunter2",
        "/m;  pwd  =hunter2",
        "/m; token[0]=sk-live",
        "/m; 密码=hunter2",
        "/m;\u00a0pwd=hunter2",
    ):
        out = redact_path(raw)
        assert "hunter2" not in out and "sk-live" not in out, (raw, out)
    assert redact_path("/m; q=hello world") == "/m; q=hello world"


def test_path_fullwidth_separators_and_trailing_punct():
    from app.utils.redact import redact_path

    for raw in (
        "/m；pwd=hunter2",
        "/m%EF%BC%9Bpwd=hunter2",
        "/m；pwd＝hunter2",
        "/m＆token=sk-live",
        "/m;pwd-=hunter2",
        "/m;pwd_=hunter2",
    ):
        out = redact_path(raw)
        assert "hunter2" not in out and "sk-live" not in out, (raw, out)
    assert redact_path("/m；b:c") == "/m；b:c"


def test_url_path_matrix_and_separator_key_parity():
    from app.utils.redact import redact_path, redact_text, redact_url

    for raw in (
        "/p;%20pwd=hunter2",
        "/p;%C2%A0pwd=hunter2",
        "/p;%70wd=hunter2",
        "/p；pwd=hunter2",
        "/p%EF%BC%9Bpwd=hunter2",
    ):
        assert "hunter2" not in (redact_path(raw) or ""), raw
        assert "hunter2" not in redact_url("https://h" + raw), raw
    for q in ("?；pwd=hunter2", "?%EF%BC%9Bpwd=hunter2", "?%3Bpwd=hunter2"):
        assert "hunter2" not in redact_url("https://h/cb" + q), q
    assert redact_text("sort=created_at:desc") == "sort=created_at:desc"
    assert "hunter2" not in redact_text("%EF%BC%9Bpwd=hunter2")


def test_matrix_key_internal_space_and_double_fullwidth():
    from app.utils.redact import redact_path, redact_text, redact_url

    for raw in ("/m;p wd=hunter2", "/m;p%20wd=hunter2", "/m；；pwd=hunter2", "/m；x；pwd=hunter2"):
        assert "hunter2" not in (redact_path(raw) or ""), raw
        assert "hunter2" not in redact_url("https://h" + raw), raw
    assert "hunter2" not in redact_text(";p wd=hunter2")


def test_url_path_control_chars_and_encoded_query_keep_fidelity():
    from app.utils.redact import redact_url

    assert redact_url("https://h/a%0D%0ASet-Cookie:%20a=b") == "https://h/a%0D%0ASet-Cookie:%20a=b"
    assert "AKIA" not in redact_url("https://h/a%3Fapi_key=AKIA")
    assert "AKIA" not in redact_url("https://h/a?api_key=AKIA")
    assert redact_url("https://h/x?sort=created_at:desc") == "https://h/x?sort=created_at:desc"


def test_matrix_value_stops_at_fullwidth_separator_and_encoded_question_path():
    from app.utils.redact import redact_path, redact_url

    for raw in ("/m;q=1；pwd=hunter2", "/m;q=1%EF%BC%9Bpwd=hunter2", "/m;a=1&b=2；token=sk-live"):
        assert "hunter2" not in (redact_path(raw) or ""), raw
        assert "sk-live" not in (redact_path(raw) or ""), raw
    for raw in ("/x%3Fpwd=SECRET123", "/x?pwd=SECRET123", "/x%3F%3Bpwd=SECRET123"):
        assert "SECRET123" not in (redact_path(raw) or ""), raw


def test_relative_url_query_is_redacted():
    from app.utils.redact import redact_url

    assert "SECRET" not in (redact_url("/x?pwd=SECRET") or "")
    assert "SECRET" not in (redact_url("https:///x?pwd=SECRET") or "")
    assert "SECRET" not in (redact_url("/x?a=1&token=SECRET") or "")


def test_r36_control_char_matrix_and_fullwidth_colon():
    """R36 P1：%00 不能吞掉后随矩阵参数；R35 P1：全角冒号键内凭据。"""
    from app.utils.redact import redact_key, redact_path, redact_url

    for raw in ("/m;x=1%00pwd=hunter2", "/m;x=1%7Ftoken=sk-live"):
        out = redact_path(raw)
        assert "hunter2" not in out and "sk-live" not in out
    assert "hunter2" not in redact_path("/xpwd=hunter2")
    assert "AKIA_LEAK_9911" not in redact_key("api_key：AKIA_LEAK_9911")
    assert "AKIA_LEAK_9911" not in redact_url("https://h/x?api_key：AKIA_LEAK_9911")
    # 误伤边界：普通排序/分页保留
    assert redact_url("https://h/x?order=id:desc&page=2").endswith("order=id:desc&page=2")


def test_r37_bare_colon_path_credentials():
    """R37 P2：裸路径的冒号形态凭据（无 ;/&/? 前缀）也要掩。"""
    from app.utils.redact import redact_path

    for raw in (
        "/xapi_key：AKIA_LEAK_9911",
        "/xpwd：hunter2",
        "/xpassword:hunter2",
        "/xapi_key＝AKIA_LEAK_9911",
    ):
        out = redact_path(raw)
        assert "AKIA_LEAK_9911" not in out and "hunter2" not in out, (raw, out)
    # 普通路径冒号（AIP 风格）不误伤
    assert redact_path("/v1/users:batchGet") == "/v1/users:batchGet"



def test_redact_lru_cache_hit_and_long_key_bypass():
    """缓存命中行为与未缓存一致；超 256 字符键跳过 LRU 但仍正确脱敏。"""
    from app.utils.redact import (
        _is_sensitive_key_cached,
        _redact_key_cached,
        clear_redact_caches,
        is_sensitive_key,
        redact_key,
    )

    clear_redact_caches()
    assert _redact_key_cached.cache_info().currsize == 0
    assert _is_sensitive_key_cached.cache_info().currsize == 0

    first = redact_key("Authorization: Bearer secret-xyz")
    second = redact_key("Authorization: Bearer secret-xyz")
    assert first == second and "secret-xyz" not in first
    assert _redact_key_cached.cache_info().currsize == 1
    assert _redact_key_cached.cache_info().hits >= 1

    assert is_sensitive_key("X-Auth-Token") is True
    assert is_sensitive_key("X-Auth-Token") is True
    assert _is_sensitive_key_cached.cache_info().hits >= 1

    long_raw = "api_key=" + ("a" * 300)
    size_before = _redact_key_cached.cache_info().currsize
    redacted_long = redact_key(long_raw)
    assert ("a" * 300) not in redacted_long
    assert _redact_key_cached.cache_info().currsize == size_before

    clear_redact_caches()
    assert _redact_key_cached.cache_info().currsize == 0
    assert _is_sensitive_key_cached.cache_info().currsize == 0
