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
