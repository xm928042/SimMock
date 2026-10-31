"""变异验证：auto 模式补对话探测 + 文案按状态码分流（2026-10-31）。

每条变异必须满足四件事，否则算「假绿」：
1. **基线先绿**：未变异的测试文件必须通过。没有这一步，「非零退出」既可能是
   变异被抓住，也可能是环境/笔误导致全红——旧脚本把两者当成同一件事。
2. 锚点在文件里**恰好出现一次**；
3. 替换后整文件内容确实变了（变异真的落盘）；
4. **指名的那条用例**变红（跑整个文件，但要求 FAILED 里出现它）。

还原放在 finally，脚本中途崩了也不会把污染态留在仓库里。
用 ``--noconftest`` 跑：这些用例是纯逻辑（monkeypatch 掉传输层），不碰数据库，
所以可以和别的 pytest 并行而不互相污染。
"""
from __future__ import annotations

import pathlib
import subprocess
import sys

BACKEND = pathlib.Path(__file__).resolve().parents[1]
SRC = BACKEND / "app/services/ai_assist.py"
T = "tests/test_ai_connectivity_probe.py"

_PREFIX = '        passed = "/models 通过，但对话探测失败：" if models_ok else ""'
_404_HINT = '''            if resp.status_code == 404:
                hint = (
                    # /models 过了就说明版本段是对的（同一前缀），别再叫用户改它
                    "同一前缀下 /models 已通过，版本段是对的；请确认该供应商的"
                    "对话端点是否就是 /chat/completions（有的网关只代理 /models）"
                    if models_ok else
                    "地址路径不存在：请核对 API 地址的版本段/后缀是否正确"
                    "（应与供应商文档中的 API Base URL 完全一致），注意不要多拼 /chat/completions"
                )
'''
_404_HINT_OLD = '''            if resp.status_code == 404:
                hint = (
                    "地址路径不存在：请核对 API 地址的版本段/后缀是否正确"
                    "（应与供应商文档中的 API Base URL 完全一致），注意不要多拼 /chat/completions"
                )
'''

MUTATIONS = [
    (
        "M1 auto 在 /models 200 后直接返回（旧行为）",
        "                            models_ok = True\n",
        "                            models_ok = True\n"
        "                            if mode == \"auto\":\n"
        "                                return {\"ok\": True, \"url\": models_url,\n"
        "                                        \"models\": models_list, \"tried\": tried,\n"
        "                                        \"detail\": \"\"}\n",
        "test_auto_mode_verifies_chat_even_when_models_ok",
    ),
    (
        "M2 删掉 openai_chat 的 429 分支",
        '            if resp.status_code == 429:\n'
        '                # 429 与地址无关：旧逻辑落到下面的通用分支，文案指向"控制台地址"。\n',
        '            if False:  # mutation M2\n',
        "test_auto_mode_reports_quota_exhausted",
    ),
    (
        # 真正兜住「models 模式不烧 token」的是这一处提前返回，不是 want_chat：
        # 第一版变异改的是 want_chat，结果用例照绿——变异打在了不设防的地方。
        "M3 models 模式不再提前返回（落到对话探测）",
        "        if mode == \"models\":\n            # 仅模型列表模式",
        "        if False:  # mutation M3\n            # 仅模型列表模式",
        "test_models_mode_still_costs_nothing",
    ),
    (
        "M4 去掉「/models 通过」前缀（管理员被引去改地址）",
        _PREFIX,
        '        passed = ""',
        "test_auto_mode_reports_quota_exhausted",
    ),
    (
        "M5 400 分支文案改回不提模型名",
        # 400 文案在多协议分支里也有一份，锚点必须带上 `passed + (` 才唯一
        '                    "detail": passed + (\n'
        '                        f"路径可达但请求被拒（400）：请检查模型名「{effective_model}」是否正确。"',
        '                    "detail": passed + (\n'
        '                        f"路径可达但请求被拒（400）。"',
        "test_auto_mode_reports_bad_model_name",
    ),
    (
        "M6 对话探测通过后丢掉模型列表",
        '                        "ok": True, "url": chat_url, "models": models_list,',
        '                        "ok": True, "url": chat_url, "models": [],',
        "test_auto_mode_verifies_chat_even_when_models_ok",
    ),
    (
        # 前缀写回长句：401/403 时会和「请检查 API Key」自相矛盾
        "M7 前缀写回「地址与 Key 可达，问题出在该模型上」（与鉴权失败矛盾）",
        _PREFIX,
        '        passed = ("/models 通过，但对话探测失败：地址与 Key 可达，'
        '问题出在该模型上。\\n" if models_ok else "")',
        "test_auto_mode_auth_failure_after_models_ok",
    ),
    (
        "M8 404 文案退回「请核对版本段」（/models 已证明版本段没问题）",
        _404_HINT,
        _404_HINT_OLD,
        "test_auto_mode_404_points_at_the_chat_endpoint",
    ),
    (
        "M9 429 分支丢掉 /models 的失败备注",
        # 只换条件、保留块体：整块替换会留下空 if，变成 IndentationError
        # （那不是「用例变红」，是收集失败——上一版就被脚本的严格检查抓住了）。
        "                if models_note:\n"
        "                    # 通用分支会追加这一行；提前 return 不能把它弄丢\n",
        "                if False:  # mutation M9\n"
        "                    # 通用分支会追加这一行；提前 return 不能把它弄丢\n",
        "test_quota_keeps_the_models_failure_note",
    ),
    (
        "M10 上游摘要不脱敏（Key 原样透给项目成员）",
        "        return _mask_secret(_summarize_upstream_body(r), api_key)",
        "        return _summarize_upstream_body(r)",
        "test_upstream_echoed_key_is_masked",
    ),
    (
        "M11 删掉原生协议的 429 分支（落回「地址是否与协议匹配」）",
        "            if resp.status_code == 429:\n"
        "                # 与 openai_chat 分支同口径：429 是额度/限流，不是「地址填错了」。\n",
        "            if False:  # mutation M11\n",
        "test_native_protocol_429_reports_quota",
    ),
    (
        "M12 200 不再校验响应体（错误 JSON / 登录页都算连通）",
        '                body = _json_body(resp)\n'
        '                if isinstance(body, dict) and body.get("error"):\n'
        '                    return {\n'
        '                        "ok": False, "url": chat_url, "models": [], "tried": tried,\n'
        '                        "detail": passed + f"返回 200 但上游返回错误：{_summary(resp)}",\n'
        '                    }\n'
        '                valid, why = _completion_body_ok("openai_chat", body)\n'
        '                if not valid:\n'
        '                    return {\n'
        '                        "ok": False, "url": chat_url, "models": [], "tried": tried,\n'
        '                        "detail": passed + f"返回 200 但{why}，请检查接入地址是否被网关/登录页拦截",\n'
        '                    }\n',
        '                body = _json_body(resp)\n'
        '                valid, why = True, ""\n',
        "test_chat_200_with_error_body_is_not_success",
    ),
    (
        "M13 恢复 len(secret) < 8 放行（短 Key 泄露）",
        "    if not secret:\n        return text\n    import base64 as _b64\n",
        "    if not secret or len(secret) < 8:\n        return text\n"
        "    import base64 as _b64\n",
        "test_short_key_is_still_masked",
    ),
    (
        "M14 去掉 AppError 捕获（SSRF 拒绝漏成 400 异常）",
        '            except AppError as e:\n'
        '                return {\n'
        '                    "ok": False, "url": "", "models": [], "tried": tried,\n'
        '                    "detail": passed + f"API 地址不可用：{e.message}",\n'
        '                }\n',
        "",
        "test_ssrf_rejection_becomes_a_result_not_an_exception",
    ),
    (
        "M15 /models 200 不校验响应体（HTML 也算模型列表）",
        "                    data = _json_body(resp)\n",
        "                    data = _json_body(resp)\n"
        "                    models_ok = True  # mutation M15\n",
        "test_models_200_html_is_not_success",
    ),
]


def _run() -> tuple[int, str]:
    p = subprocess.run(
        [sys.executable, "-m", "pytest", T, "-q", "-p", "no:randomly",
         "--noconftest"],
        capture_output=True, text=True, cwd=BACKEND, timeout=600,
    )
    return p.returncode, p.stdout + p.stderr


def main() -> int:
    original = SRC.read_text(encoding="utf-8")
    failures: list[str] = []
    try:
        code, out = _run()
        if code != 0:
            print("基线不绿，无法判定变异结果：")
            print(out[-2000:])
            return 2
        print("  [基线绿] 未变异时整个测试文件通过")

        for name, old, new, test in MUTATIONS:
            count = original.count(old)
            if count != 1:
                failures.append(f"{name}: 锚点出现 {count} 次（要求恰好 1 次）")
                print(f"  [锚点异常] {name}: {count} 次")
                continue
            mutated = original.replace(old, new, 1)
            if mutated == original:
                failures.append(f"{name}: 替换后内容未变化，变异没落盘")
                continue
            SRC.write_text(mutated, encoding="utf-8")
            try:
                code, out = _run()
            finally:
                SRC.write_text(original, encoding="utf-8")
            # pytest -q 不打印通过的用例名，「输出里出现 ::<test>」即它失败了。
            hit = f"::{test}" in out
            if code == 0 or "FAILED" not in out or not hit:
                failures.append(
                    f"{name}: 指定用例没红（exit={code}, hit={hit}）\n{out[-1200:]}"
                )
                print(f"  [假绿] {name}")
            else:
                print(f"  [红] {name} → {test}")
    finally:
        SRC.write_text(original, encoding="utf-8")

    if SRC.read_text(encoding="utf-8") != original:
        failures.append("还原失败：源文件与原始内容不一致")

    if failures:
        print("\n变异验证失败：")
        for f in failures:
            print(" -", f)
        return 1
    print(f"\n变异 {len(MUTATIONS)}/{len(MUTATIONS)} 全红（基线先绿），源文件已还原")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
