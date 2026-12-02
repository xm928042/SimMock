"""SimMock 命名统一守卫 —— 一文件一验证。

单一真源是 ``scripts/simmock-naming-audit.py`` 的 ``scan()``：
本文件把它的逐文件报告参数化成 pytest case（一个受管文件 = 一个用例），
另附少量固定断言钉住「规则本身」的 sound 性（双向穷举）与
「豁免/路由/附加路径」三个易腐机制。

跑法（纯逻辑，不碰 MySQL）：``pytest tests/test_simmock_naming_guards.py -q --noconftest``
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
SCRIPT_PATH = REPO_ROOT / "scripts" / "simmock-naming-audit.py"

# 脚本文件名带连字符（不能作为普通 import 目标），用 importlib 按路径加载；
# dataclass 的类型注解解析要求模块先注册进 sys.modules。
import importlib.util  # noqa: E402

_spec = importlib.util.spec_from_file_location("simmock_naming_audit", SCRIPT_PATH)
audit = importlib.util.module_from_spec(_spec)
sys.modules["simmock_naming_audit"] = audit
_spec.loader.exec_module(audit)

ROOT = REPO_ROOT

REPORTS = audit.scan(ROOT)
BY_PATH = {r.path: r for r in REPORTS}

# 逐文件报告数 = git ls-files 全量 + EXTRA_PATHS（backend/.env）
MANAGED_COUNT = len(REPORTS) - len(audit.EXTRA_PATHS)


# ---------------------------------------------------------------- 逐文件验证

def test_brand_rules_are_separate_and_exact() -> None:
    """品牌旧名不能借技术标识目录豁免或可插入数值区间洗白。"""
    assert hasattr(audit, "BRAND_TOKENS"), "品牌旧名必须与技术标识符分规则扫描"
    assert hasattr(audit, "BRAND_LINE_EXEMPTIONS"), (
        "品牌旧名必须使用精确行文本豁免，不能用可插入新行的数值区间"
    )


def test_brand_hits_fail_even_in_allowlisted_docs(tmp_path: Path) -> None:
    """历史 docs 只豁免旧技术标识；夹带品牌字面量的路径行必须 FAIL。"""
    import subprocess

    probe_dir = tmp_path / "docs/superpowers/plans"
    probe_dir.mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (probe_dir / "probe.md").write_text(
        "# 品牌自称 MockPlatfrom，部署路径 /path/to/Ww-MockPlatfrom/docs\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "docs/superpowers/plans/probe.md"], cwd=tmp_path, check=True)
    reports = {r.path: r for r in audit.scan(tmp_path)}
    assert reports["docs/superpowers/plans/probe.md"].status == "FAIL", (
        "同一行混入真实路径不得把整行品牌自称洗白"
    )


@pytest.mark.parametrize("report", REPORTS, ids=lambda r: r.path)
def test_per_file_clean(report: audit.FileReport) -> None:
    """每个受管文件 + backend/.env 各一个用例；豁免文件也应 PASS。"""
    assert report.status == "PASS", (
        f"{report.path}: 命中禁用 token {report.hits[:5]}（共 {len(report.hits)}）"
        f" reason={report.reason}"
    )


# ---------------------------------------------------------------- 规则 sound 性

@pytest.mark.parametrize(
    ("sample", "expect_hit"),
    [
        # 该拦：六种形态（字面量刻意保留旧名——规则必须拦住它们）
        ("mockplat_ghost", True),
        ("MOCKAPI_GHOST", True),
        ("mockapi:ghost", True),
        ("mockapi-ghost", True),
        ("mockapi.ghost", True),
        ("mockapi_00NNtmp", True),
        # 该拦：旧品牌字面量（含拼写错误 from / 正确 form）
        ("MockPlatfrom", True),
        ("MockPlatform", True),
        ("mockplatfrom", True),
        ("mockplatform", True),
        # 该放：不属于本族
        ("mockuser", False),
        ("mockpass", False),
        ("/mock/{code}", False),
        ("simmock_users", False),
        ("MockApiGhost", False),
    ],
)
def test_tokens_cover_all_families(sample: str, expect_hit: bool) -> None:
    """双向穷举：规则必须拦住该拦的、放过该放的。"""
    hit = any(p.search(sample) for p in audit.TOKENS + audit.BRAND_TOKENS)
    assert hit is expect_hit, f"{sample!r}: 期望命中={expect_hit}, 实际={hit}"


# ---------------------------------------------------------------- 白名单机制

RUNTIME_SUFFIXES = (".py", ".mts", ".ts", ".vue", ".sql", ".sh", ".yml", ".yaml", ".toml", ".json")


def test_allowlist_is_narrative_only() -> None:
    """豁免目录只允许 docs/ 下的叙述文档；运行时文件不得豁免。"""
    for entry in audit.ALLOWLIST_DIRS:
        assert entry.startswith("docs/"), f"豁免目录越界: {entry}"
        assert (ROOT / entry).is_dir(), f"豁免目录不存在: {entry}"
    for report in REPORTS:
        if report.status == "FAIL":
            assert report.path.endswith(".md") or report.path.endswith(".txt"), (
                f"FAIL 落在叙述文档之外（豁免机制越界）: {report.path}"
            )
            assert any(report.path.startswith(d) for d in audit.ALLOWLIST_DIRS), (
                f"FAIL 文件不在豁免目录: {report.path}"
            )


def test_new_docs_still_scanned() -> None:
    """现行核心文档必须出现在扫描报告里（不被漏扫）。"""
    for p in (
        "docs/user-manual.md",
        "DEPLOY.md",
        "DEPLOY.en.md",
    ):
        assert p in BY_PATH, f"现行文档必须被扫描: {p}"


# ---------------------------------------------------------------- 路由前缀

def test_route_prefix_preserved() -> None:
    """/mock/{code} 是对外 API 契约，改名不得波及。"""
    main_py = (ROOT / "backend/app/main.py").read_text(encoding="utf-8")
    assert "/mock/" in main_py, "main.py 丢失 /mock/ 路由前缀"
    assert "/simmock/" not in main_py, "main.py 出现了 /simmock/ 路由前缀"


# ---------------------------------------------------------------- 附加扫描路径

def test_extra_path_scanned() -> None:
    """backend/.env 不入库，但必须被扫描（否则换名后 dev server 静默崩）。"""
    assert "backend/.env" in BY_PATH, "backend/.env 不在扫描报告里"
    assert audit.EXTRA_PATHS == ("backend/.env",)


# ---------------------------------------------------------------- 安全面：清库保护与 env 前缀

def test_protected_db_names_retains_legacy() -> None:
    """conftest 的受保护开发库名必须新旧并存。

    有人 shell 里可能还挂着旧 .env（SIMMOCK_DB_URL=…/simmock），保护集若
    只认新名，旧串进来不会被拒 → 每用例清库打在开发库上（2026-10-15 事故）。
    """
    # --noconftest 下 pytest 不加载 conftest，按路径直接加载模块
    import importlib.util

    _spec = importlib.util.spec_from_file_location(
        "_conftest_under_test", Path(__file__).resolve().parent / "conftest.py"
    )
    _conftest = importlib.util.module_from_spec(_spec)
    import sys as _sys

    _sys.modules["_conftest_under_test"] = _conftest
    _spec.loader.exec_module(_conftest)
    names = _conftest._protected_dev_db_names()
    # 只收开发库名：mockapi_test/simmock_test 是测试库，绝不能进保护集
    # （否则 pytest 自己的库被拒，整套件秒退）。
    assert {"mockapi", "mockapi_dev", "simmock", "simmock_dev"} <= names, (
        f"保护集合缺新旧库名: 实际={sorted(names)}"
    )
    assert "simmock_test" not in names, "测试库不得进保护集"
    assert "mockapi_test" not in names, "旧测试库名不得进保护集"


def test_config_env_prefix() -> None:
    """Settings 的环境变量前缀换成 SIMMOCK_。"""
    from app.config import Settings

    prefix = Settings.model_config.get("env_prefix")
    assert prefix == "SIMMOCK_", f"env_prefix 实际为 {prefix!r}"


# ---------------------------------------------------------------- 手册 env 变量名对账

def test_manual_env_names_match_config() -> None:
    """两份手册里的 SIMMOCK_* 变量必须真实存在于 config.py（防改出拼错的变量名）。"""
    # 定义面 = 全 backend 源码 + DEPLOY.md（变量不一定都在 config.py：
    # cli.py 的 SIMMOCK_TOKEN/BASE_URL、sandbox.py 的 EXPR_CACHE 等都是合法定义点）
    defined = set(re.findall(r"\bSIMMOCK_[A-Z0-9_]+\b", (ROOT / "DEPLOY.md").read_text(encoding="utf-8")))
    for src in (ROOT / "backend/app").rglob("*.py"):
        defined |= set(re.findall(r"\bSIMMOCK_[A-Z0-9_]+\b", src.read_text(encoding="utf-8", errors="replace")))
    for manual in ("docs/user-manual.md", "docs/user-manual.en.md"):
        text = (ROOT / manual).read_text(encoding="utf-8")
        used = set(re.findall(r"\bSIMMOCK_[A-Z0-9_]+\b", text))
        unknown = used - defined
        assert not unknown, f"{manual} 出现未定义的变量名: {sorted(unknown)}"
        legacy = re.findall(r"\bMOCK" "API_[A-Z0-9_]+\b", text)
        assert not legacy, f"{manual} 残留旧前缀: {sorted(set(legacy))}"


# ---------------------------------------------------------------- 报告完整性

def test_scan_covers_all_managed_files() -> None:
    """扫描集 = git ls-files 全量 + EXTRA_PATHS，一个都不能少。"""
    import subprocess

    out = subprocess.run(
        ["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.splitlines()
    assert MANAGED_COUNT == len(out), (
        f"扫描 {MANAGED_COUNT} 个文件, git ls-files 有 {len(out)} 个"
    )


# ---------------------------------------------------------------- 行级豁免的窄与活

MAX_RANGE_WIDTH = audit.MAX_RANGE_WIDTH


def test_token_ranges_are_narrow_real_and_exact() -> None:
    """行级豁免必须是「精确文件 + 窄区间 + 区间内真有命中」。

    审计 P2-2：此前 ALLOWED_TOKEN_RANGES 无任何守卫，内存里塞一条
    ``(<任意文件>, 1, 9999)`` 就能把该文件的全部命中洗白。三条约束各堵一种
    滥用：整文件豁免（宽度上限）、目录/幽灵路径（is_file + 扫描集）、
    死豁免（区间内 0 命中说明旧名已消失，该删条目而不是留着开洞）。
    """
    for path, lo, hi, reason in audit.ALLOWED_TOKEN_RANGES:
        assert (ROOT / path).is_file(), f"行级豁免必须是精确文件: {path}"
        assert path in BY_PATH, f"行级豁免路径不在扫描集: {path}"
        assert reason.strip(), f"行级豁免缺理由: {path}"
        assert 1 <= lo <= hi, f"行级豁免区间非法: {path} {lo}-{hi}"
        assert hi - lo + 1 <= MAX_RANGE_WIDTH, (
            f"行级豁免区间过宽（{hi - lo + 1} > {MAX_RANGE_WIDTH}）: {path}"
        )
        lines = (ROOT / path).read_text(encoding="utf-8").splitlines()
        live = [
            n
            for n in range(lo, min(hi, len(lines)) + 1)
            if any(p.search(lines[n - 1]) for p in audit.TOKENS)
        ]
        assert live, f"行级豁免区间内 0 命中（死豁免，应删除）: {path} {lo}-{hi}"
        assert hi < len(lines), (
            f"行级豁免不得延伸到文件末尾（新增行会被静默洗白）: "
            f"{path} {lo}-{hi}, lines={len(lines)}"
        )


def test_missing_extra_path_is_skipped_not_failed(monkeypatch) -> None:
    """未入库的附加路径缺失时记 skipped-missing，而不是 FAIL。

    CI 的 frontend job 不生成 backend/.env；若缺失判 FAIL，把薄壳接进
    ``npm test`` 会让 CI 在干净 checkout 上永远红。缺失意味着没有文件可审、
    无旧名可查——不是命名缺陷。
    """
    probe = "backend/.env.absent-probe"
    monkeypatch.setattr(audit, "EXTRA_PATHS", ("backend/.env", probe))
    reports = {r.path: r for r in audit.scan(ROOT)}
    assert probe in reports, "附加路径必须仍出现在报告里"
    assert reports[probe].status == "PASS", (
        f"缺失的附加路径不该判 FAIL: {reports[probe].status}"
    )
    assert reports[probe].reason == "skipped-missing"


# ---------------------------------------------------------------- 报告可复现戳

def test_git_provenance_reports_commit_and_dirty(tmp_path: Path) -> None:
    """报告的「生成时 commit / 工作区」戳必须真实（审计 P2-1）。"""
    import subprocess

    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "f.txt").write_text("a\n", encoding="utf-8")
    subprocess.run(["git", "add", "f.txt"], cwd=tmp_path, check=True)
    subprocess.run(
        [
            "git", "-c", "user.email=t@t", "-c", "user.name=t",
            "commit", "-q", "-m", "init",
        ],
        cwd=tmp_path,
        check=True,
    )
    commit, dirty = audit._git_provenance(tmp_path)
    assert re.fullmatch(r"[0-9a-f]{7,40}", commit), f"commit 形态异常: {commit}"
    assert dirty is False, "刚提交的干净树必须报 clean"
    (tmp_path / "f.txt").write_text("b\n", encoding="utf-8")
    _, dirty = audit._git_provenance(tmp_path)
    assert dirty is True, "有未提交改动必须报 dirty"


def test_markdown_records_provenance(tmp_path: Path) -> None:
    """markdown 报告头部必须自带 commit/dirty/退出码（不再靠外部手写）。"""
    out = tmp_path / "audit.md"
    audit._write_markdown(REPORTS[:2], str(out), ROOT)
    text = out.read_text(encoding="utf-8")
    commit, dirty = audit._git_provenance(ROOT)
    assert f"生成时 commit：{commit}" in text
    assert f"工作区：{'dirty' if dirty else 'clean'}" in text
    assert "退出码：" in text


# ---------------------------------------------------------------- 豁免失效必须 fail-closed

def _probe_repo(tmp_path: Path, rel: str, text: str) -> None:
    import subprocess

    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    path = tmp_path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    subprocess.run(["git", "add", rel], cwd=tmp_path, check=True)


def test_legacy_range_touching_eof_fails_closed(tmp_path: Path, monkeypatch) -> None:
    """区间允许插到文件末尾时，追加空行即可静默洗白；扫描器必须自己拒绝。"""
    rel = "docs/superpowers/plans/probe.md"
    _probe_repo(tmp_path, rel, "mockpl" "at_ghost\n")
    monkeypatch.setattr(
        audit, "ALLOWED_TOKEN_RANGES", ((rel, 1, 1, "probe"),)
    )
    report = {r.path: r for r in audit.scan(tmp_path)}[rel]
    assert report.status == "FAIL", "区间贴到 EOF 时新增行会被静默洗白"
    assert any("range-touches-eof" in hit for hit in report.hits), report.hits


def test_brand_exemption_must_match_exact_text(tmp_path: Path, monkeypatch) -> None:
    """品牌豁免绑定的行号/文本一旦漂移，扫描器必须报错，而不是碰巧放行。"""
    rel = "backend/tests/test_ai_assistant_brand_and_scope.py"
    target = "        \"mock" + "platform-vue-verify-needs-build.md\""
    _probe_repo(tmp_path, rel, target + "\n")
    monkeypatch.setattr(
        audit, "BRAND_LINE_EXEMPTIONS", ((rel, 1, "wrong text"),)
    )
    report = {r.path: r for r in audit.scan(tmp_path)}[rel]
    assert report.status == "FAIL"
    assert any(
        hit.startswith("brand-exemption-mismatch") for hit in report.hits
    ), report.hits


def test_brand_predicate_strips_only_real_workspace_path() -> None:
    """真实 Ww- 路径可剔除；同行再夹带裸品牌旧名仍必须命中。"""
    path_brand = "Ww-Mock" "Platfrom"
    bare = "Mock" "Platfrom"
    assert audit.is_brand_hit("x", 1, path_brand) is False
    assert audit.is_brand_hit("x", 1, path_brand + " " + bare) is True
