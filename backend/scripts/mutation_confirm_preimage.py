"""变异验证：确认卡绑定 pre-image + 请求内锁内复核（审计 I-4）。

新测试是先实现后写的，所以必须证明「去掉修复后它们真的会红」——
否则它们可能只是在描述现状。

三条硬规则（每一条都对应一次踩过的假绿）：

1. **先跑基线**：未变异的测试文件必须是绿的。否则环境坏掉（MySQL 不可达、
   collection 失败）时每条变异都会「非零退出」，脚本却打印「全红」——
   把「没跑起来」当成「变异被抓住」。
2. **失败必须是指名的那条用例**：pytest 跑整个文件（单条会被同文件另一条
   兜住，造成假绿），所以要看 FAILED 列表里有没有它，而不是只看退出码。
3. **还原在 finally**：脚本中途崩掉也不能把污染态留在工作区。
"""
from __future__ import annotations

import pathlib
import subprocess
import sys

WA = pathlib.Path("app/services/ai_assistant/write_actions.py")
RT = pathlib.Path("app/routers/ai_assistant.py")
CT = pathlib.Path("app/services/confirm_token.py")

DB = "mysql+aiomysql://root:root@127.0.0.1:13306/simmock_test_t4"
T = "tests/test_ai_assistant_confirm_toctou.py"

_LOCK_BLOCK = '''    locked = (await session.execute(
        select(ApiExample)
        .where(ApiExample.id == ex.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )).scalars().first()
    if locked is None:
        return False, "目标模板不存在，可能已被删除，请重新生成", None
    if template_pre_image(locked, capability) != _pre_image:
        return False, _TEMPLATE_CHANGED, None
'''

_PRE_IMAGE_BLOCK = '''    if kind == "pre_steps":
        return {"pre_steps": ex.pre_steps}
    return {
        "response_body": ex.response_body,
        "response_headers": ex.response_headers,
    }
'''

MUTATIONS = [
    (
        # 三处**一致地**不绑旧值：摘要对得上，但并发修改不再露馅。
        # （单改一处只会让三处口径分裂，被正向对照 test_apply_succeeds 抓住，
        #  那证明的是「口径必须一致」，不是「必须绑 pre-image」。）
        "T1 template_pre_image 返回常量（三处一致地不绑旧值）",
        WA,
        _PRE_IMAGE_BLOCK,
        "    return {}\n",
        "test_apply_rejects_when_body_changed_after_token",
    ),
    (
        # 单改一处 → 三处口径分裂：正向对照（没人动过也得能执行）会红。
        # 注意不能指望 test_confirm_token_rejects... —— 它期望 400，而口径
        # 分裂会让它「因为错误的原因」拿到 400，照样绿（旧脚本就是这么骗人的）。
        "T2 preview 单独丢 pre-image（口径分裂）",
        RT,
        '        "payload_digest": template_payload_digest(built, ex),',
        '        "payload_digest": c4_payload_digest(built),',
        "test_apply_succeeds_when_nothing_changed",
    ),
    (
        "T3 签票单独丢 pre-image（口径分裂）",
        RT,
        "        digest = template_payload_digest(built, ex)",
        "        digest = c4_payload_digest(built)",
        "test_apply_succeeds_when_nothing_changed",
    ),
    (
        "T4 模板票据的文案退回 SQL 口径",
        WA,
        "        mismatch_message=_TEMPLATE_CHANGED,",
        "        mismatch_message=_SQL_CHANGED,",
        "test_rejection_message_names_the_right_subject",
    ),
    (
        "T5 文案退回写死「SQL 已变更」（模板用户被告知 SQL 变了）",
        CT,
        "        return False, mismatch_message",
        '        return False, "SQL 已变更，请重新试运行"',
        "test_rejection_message_names_the_right_subject",
    ),
    (
        "T6 pre_steps 载荷被当成 response_body（pre-image 取错列）",
        WA,
        '    if kind == "pre_steps":\n        return {"pre_steps": ex.pre_steps}\n',
        "",
        "test_apply_rejects_when_pre_steps_changed_after_token",
    ),
    (
        "T7 去掉锁内重读复核（请求内的窗口重新打开）",
        WA,
        _LOCK_BLOCK,
        "",
        "test_apply_rejects_when_body_changes_inside_the_request",
    ),
    (
        "T8 pre-image 不绑 response_headers（refs 会按旧 headers 重算）",
        WA,
        '    return {\n        "response_body": ex.response_body,\n'
        '        "response_headers": ex.response_headers,\n    }\n',
        '    return {"response_body": ex.response_body}\n',
        "test_apply_rejects_when_headers_changed_after_token",
    ),
]


def _run(env: dict[str, str]) -> tuple[int, str]:
    p = subprocess.run(
        # 跑**整个测试文件**而不是单条用例：T1/T2 实测过，单条用例会被同文件
        # 里另一条兜住，于是真正的洞显示成假绿。
        [sys.executable, "-m", "pytest", T, "-q", "-p", "no:randomly"],
        capture_output=True, text=True, env=env, timeout=900,
    )
    return p.returncode, p.stdout + p.stderr


def main() -> int:
    originals = {p: p.read_text(encoding="utf-8") for p in {WA, RT, CT}}
    env = {
        "SIMMOCK_TEST_DB_URL": DB,
        "PATH": "/usr/bin:/bin",
        "HOME": str(pathlib.Path.home()),
    }
    failures: list[str] = []
    try:
        # 1) 基线：未变异必须绿。没有这一步，「非零退出」既可能是变异被抓住，
        #    也可能是环境坏了 —— 两者在旧脚本里长得一模一样。
        code, out = _run(env)
        if code != 0:
            print("基线不绿，无法判定变异结果：")
            print(out[-2000:])
            return 2
        print("  [基线绿] 未变异时整个测试文件通过")

        for name, path, old, new, test in MUTATIONS:
            src = originals[path]
            n = src.count(old)
            if n != 1:
                failures.append(f"{name}: 锚点出现 {n} 次（要求 1）")
                print(f"  [锚点异常] {name}: {n} 次")
                continue
            mutated = src.replace(old, new, 1)
            if mutated == src:
                failures.append(f"{name}: 内容未变，变异没落盘")
                print(f"  [未落盘] {name}")
                continue
            path.write_text(mutated, encoding="utf-8")
            try:
                code, out = _run(env)
            finally:
                path.write_text(src, encoding="utf-8")
            # 2) 必须是指名的那条用例红了 —— 只看退出码会把「collection 失败」
            #    或「同文件别的用例红了」都算成通过。pytest -q 不会打印通过的
            #    用例名，所以「输出里出现 ::<test>」等价于「它失败了」。
            hit = f"::{test}" in out
            if code == 0 or "FAILED" not in out or not hit:
                failures.append(
                    f"{name}: 指定用例没红（exit={code}, hit={hit}）\n{out[-1200:]}"
                )
                print(f"  [假绿] {name}")
            else:
                print(f"  [红] {name} → {test}")
    finally:
        for path, src in originals.items():
            path.write_text(src, encoding="utf-8")

    for path, src in originals.items():
        if path.read_text(encoding="utf-8") != src:
            failures.append(f"还原失败：{path}")

    if failures:
        print("\n失败：")
        for f in failures:
            print(" -", f)
        return 1
    print(f"\n变异 {len(MUTATIONS)}/{len(MUTATIONS)} 全红（基线先绿），文件已还原")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
