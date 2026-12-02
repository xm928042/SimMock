"""变异验证：C6/C7/C8/undo 的 pre-image 绑定测试是否真的能抓缺陷。

每条变异必须：基线先绿 → 锚点恰好 1 次 → 内容确实变了 → **指名用例**变红。
还原在 finally，脚本中途崩了也不会把污染态留在仓库里。
"""
from __future__ import annotations

import os
import pathlib
import subprocess
import sys

BACKEND = pathlib.Path(__file__).resolve().parents[1]
SRC = BACKEND / "app/services/ai_assistant/write_actions.py"
T = "tests/test_ai_assistant_preimage_c6_c8.py"
DB = "mysql+aiomysql://root:root@127.0.0.1:13306/simmock_test_t4"

MUTATIONS = [
    (
        "M1 C8 update 不再复核 pre-image（签票后改成 C 仍写回 b）",
        "    if sql_operation_pre_image(op=locked_op) != _pre_image:\n"
        "        return False, _SQL_CHANGED, None\n",
        "    if False:  # mutation M1\n"
        "        return False, _SQL_CHANGED, None\n",
        "test_c8_update_rejects_concurrent_sql_change",
    ),
    (
        "M2 C8 create 不再复核 pre-image（确认 [] 实际追加到 [999]）",
        "        if sql_operation_pre_image(ex=locked_ex) != _pre_image:\n"
        '            return False, "示例的前置步骤已变更，请重新预览", None\n',
        "        if False:  # mutation M2\n"
        '            return False, "示例的前置步骤已变更，请重新预览", None\n',
        "test_c8_create_rejects_concurrent_pre_step",
    ),
    (
        "M3 C8 create 去掉 populate_existing（identity map 旧值覆盖 999）",
        "            .where(ApiExample.id == bind_example_id,\n"
        "                   Api.project_id == project_id)\n"
        "            .with_for_update()\n"
        "            .execution_options(populate_existing=True)\n",
        "            .where(ApiExample.id == bind_example_id,\n"
        "                   Api.project_id == project_id)\n"
        "            .with_for_update()\n",
        "test_c8_create_rejects_concurrent_pre_step",
    ),
    (
        "M4 C7 不再复核影响范围（预览后新增的示例被级联删除）",
        "    if await delete_impact_snapshot(session, payload, lock=True) != _impact:\n"
        '        return False, "影响范围已变更（关联数据有增删），请重新确认", None\n',
        "    if False:  # mutation M4\n"
        '        return False, "影响范围已变更（关联数据有增删），请重新确认", None\n',
        "test_c7_delete_rejects_example_added_after_preview",
    ),
    (
        "M5 undo 去掉 populate_existing（旧值 B 当成现值，覆盖并发写入的 C）",
        "    ex = (await session.execute(\n"
        "        select(ApiExample).where(ApiExample.id == example_id)\n"
        "        .with_for_update().execution_options(populate_existing=True)\n"
        "    )).scalars().first()\n",
        "    ex = (await session.execute(\n"
        "        select(ApiExample).where(ApiExample.id == example_id)\n"
        "        .with_for_update()\n"
        "    )).scalars().first()\n",
        "test_undo_template_rejects_concurrent_edit",
    ),
    (
        "M6 C6 不接 IntegrityError（并发同 code 裸 500）",
        "    except IntegrityError:\n",
        "    except ZeroDivisionError:  # mutation M6\n",
        "test_c6_duplicate_code_race_returns_friendly_error",
    ),
]


def _run() -> tuple[int, str]:
    env = dict(os.environ)
    env["SIMMOCK_TEST_DB_URL"] = DB
    p = subprocess.run(
        [sys.executable, "-m", "pytest", T, "-q", "-p", "no:randomly"],
        capture_output=True, text=True, cwd=BACKEND, timeout=900, env=env,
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
            # pytest -q 的失败摘要行形如「FAILED tests/...::test_x - ...」。
            # 不能用「输出里出现过 ::test」：warnings summary 也会带 node id，
            # 通过的用例照样命中（上一版就这样把 M4 判成 hit=True）。
            failed = [
                ln for ln in out.splitlines()
                if ln.startswith("FAILED ") or ln.startswith("ERROR ")
            ]
            hit = any(f"::{test}" in ln for ln in failed)
            if code == 0 or not hit:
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
