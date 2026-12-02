"""开发库种子脚本的硬护栏与演示数据契约（审计 P1 回归）。

脚本是本地演示工具，但「测试库 / 生产库 / 任意主机」必须在解析数据库连接
URL 后拒绝，不能靠 URL 里的子串放行；这条守卫用真实的 SQLAlchemy URL 解析
执行脚本顶层，并断言不同库名、主机、query 绕不过去。
"""
from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = [
    "seed_dev_dataset.py",
    "seed_grant_demo.py",
    "seed_dev_restore.py",
]


@pytest.mark.parametrize("name", SCRIPTS)
def test_seed_scripts_reject_non_dev_database(name):
    """用脚本自己的 Python 跑顶层护栏；不得连库、不得写库。"""
    path = ROOT / "scripts" / name
    # run_name 不是 __main__：只执行顶层硬护栏，绝不触发 main() 连库/写库。
    script = (
        "import os, runpy, sys; "
        f"sys.path.insert(0, {str(ROOT)!r}); "
        f"runpy.run_path({str(path)!r}, run_name='seed_script_top')"
    )
    cases = [
        ("mysql+aiomysql://u:p@127.0.0.1:13306/simmock_test", "测试库"),
        ("mysql+aiomysql://u:p@127.0.0.1:13306/simmock_prod", "带 simmock 前缀的生产库名"),
        ("mysql+aiomysql://u:p@db.internal:3306/simmock", "远程主机"),
        ("mysql+aiomysql://u:p%40localhost@db.internal:3306/simmock", "口令含本地地址"),
        ("mysql+aiomysql://u:p@db.internal:3306/simmock?localhost=1", "query 含本地地址"),
        ("mysql+aiomysql://u:p@[::1]:13306/simmock_test", "IPv6 测试库"),
        ("mysql+aiomysql://u:p@127.0.0.1:13306/", "空库名"),
        ("not-a-url", "不可解析连接串"),
        ("", "未设置连接串"),
    ]
    for url, label in cases:
        env = dict(os.environ, SIMMOCK_DB_URL=url, REFUSE_PROD="0")
        env.pop("PYTEST_CURRENT_TEST", None)
        got = subprocess.run(
            [sys.executable, "-I", "-c", script], cwd=ROOT, env=env,
            capture_output=True, text=True, timeout=10,
        )
        assert got.returncode == 2, f"{name} 对 {label} 的退出码应为 2: {got.returncode} {got.stderr[:200]}"
        assert "拒绝执行" in got.stderr, f"{name} 对 {label} 未给出拒绝提示"


@pytest.mark.parametrize("name", SCRIPTS)
def test_seed_scripts_accept_only_local_dev_db(name):
    """正向对照：解析后的本地 /simmock 能通过顶层护栏（不执行 main）。"""
    path = ROOT / "scripts" / name
    script = (
        "import os, runpy, sys; "
        f"sys.path.insert(0, {str(ROOT)!r}); "
        f"runpy.run_path({str(path)!r}, run_name='seed_script_top')"
    )
    env = dict(os.environ, SIMMOCK_DB_URL="mysql+aiomysql://u:p@localhost:13306/simmock")
    env.pop("PYTEST_CURRENT_TEST", None)
    got = subprocess.run(
        [sys.executable, "-I", "-c", script],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=10,
    )
    assert got.returncode == 0, (name, got.stdout, got.stderr)


def test_dev_restore_preserves_disabled_users_and_version_counter():
    """收口脚本只统一口令，不重启用账号；版本演示必须同步行级计数器。"""
    source = (ROOT / "scripts" / "seed_dev_restore.py").read_text(encoding="utf-8")
    assert "u.is_disabled = False" not in source
    assert "u.must_change_password = False" in source
    assert "max(example.latest_version_no or 0, highest, 1)" in source


@pytest.mark.parametrize("name", SCRIPTS)
def test_seed_scripts_do_not_reveal_credentials(name):
    """脚本里不写死真实本地库口令，运行日志也不回显演示明文口令。"""
    source = (ROOT / "scripts" / name).read_text(encoding="utf-8")
    for line in source.splitlines():
        if "print(" in line:
            assert "admin123" not in line and "DEMO_PASSWORD" not in line, (name, line)
    assert "root:root" not in source
    assert "mockuser:mockpass" not in source


def test_dev_seed_demo_http_operation_has_no_public_outbound_url():
    """演示外呼只指向本机 mock 引擎，且捕获规则按真实响应形状仍命中。"""
    from app.services.step_runner import capture_values

    source = (ROOT / "scripts" / "seed_dev_dataset.py").read_text(encoding="utf-8")
    assert "https://httpbin.org/get" not in source
    assert "http_url=f\"http://127.0.0.1:8000/mock" in source
    # 本机 mock 模板由种子按演示参数生成；把它套进 http_request 的包装形状，
    # 三条捕获规则要像 httpbin 形状一样全部命中，否则页面操作仍零捕获。
    url = "http://127.0.0.1:8000/mock/demo-alpha/ping?p=demo-alpha"
    wrapped = {
        "status": 200,
        "headers": {"Content-Type": "application/json"},
        "body": {
            "args": {"p": "demo-alpha"},
            "headers": {"Host": "127.0.0.1:8000"},
            "url": url,
        },
        "truncated": False,
    }
    # 和种子规则同口径，不另写一份词法器。
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "_seed_dataset_for_shape", ROOT / "scripts" / "seed_dev_dataset.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    from unittest.mock import patch
    with patch.dict("os.environ", {"SIMMOCK_DB_URL": "mysql+aiomysql://u:p@127.0.0.1:13306/simmock"}, clear=True):
        spec.loader.exec_module(mod)
    rules = mod.HTTP_DEMO_CAPTURE_RULES
    got = capture_values(wrapped, rules)
    assert all(v is not None for v in got.values()), got
    assert got["trace_id"] == url, got
    # 守卫不能只验一份手写的理想响应：从脚本 AST 取出真实 response_body，
    # 用真模板引擎按 /mock/{code}/ping 的请求上下文渲染，再验捕获规则命中。
    tree = ast.parse(source)
    bodies = [
        kw.value for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        and node.func.id == 'ApiExample'
        for kw in node.keywords
        if kw.arg == 'response_body' and isinstance(kw.value, ast.Call)
        and isinstance(kw.value.func, ast.Attribute)
        and kw.value.func.attr == 'dumps'
    ]
    assert len(bodies) == 1, '必须恰好定位一处演示 /ping 响应模板'
    template = json.dumps(ast.literal_eval(bodies[0].args[0]), ensure_ascii=False)
    from app.template import render_json
    from app.template.context import build_default_context
    ctx = build_default_context(
        method='GET', path='/ping',
        headers={'Host': '127.0.0.1:8000'}, query={'p': 'demo-alpha'},
    )
    rendered = json.loads(render_json(template, ctx))
    assert rendered['args']['p'] == 'demo-alpha', rendered
    assert rendered['headers']['Host'] == '127.0.0.1:8000', rendered
    # request.path 是 project_code 之后的 sub_path（真跑为 /ping），与外呼
    # URL 里「/mock/{code}」拼起来才是 trace_id；守卫用同一口径复算。
    assert rendered['url'] == 'http://127.0.0.1:8000/mock/ping?p=demo-alpha', rendered
    assert rendered['url'] == url.replace('/mock/demo-alpha', '/mock'), rendered
    assert all(v is not None for v in capture_values(
        {'status': 200, 'headers': {}, 'body': rendered, 'truncated': False},
        rules,
    ).values()), rendered
