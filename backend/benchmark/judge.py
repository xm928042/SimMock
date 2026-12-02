"""探针判定 + 归因（基准 v2）。

口径版本（策略 v2 硬规则：判定代码改动 → +1 → 重跑基线，跨版本数字不可比）：
- v2.1：审计补强后（lookup_eq / fail-closed / 换值探针 / 形态强化）
- v2.2：新增 lint_unquoted_expression（裸表达式）—— 改了 assist() 的行为，故升版本
- v2.3：探针加固（all_items 全元素覆盖 / distinct_items / gt-gte-lt-lte /
  keys_subset-keys_eq）+ lint 按 mode 生效 + faker_locale 显式钉住。
  用例文件改了 → 跨版本数字不可比（审计 A1：v2.2 对「漏条件/差一边界」结构性失明）
- v4.0：**SQL 面补关系断言与成员集合断言 + 放开两处过严**（2026-10-16）——
  新增 cell_gt_cell（治 sql-14 的 MAX/MIN 写反）；sql-16 钉住 CASE 的 THEN 值；
  sql-10 的 IN 断言改为**顺序无关**并覆盖 OR 等价写法（原先只钉第一个成员，
  且把语义正确的 IN 换序 / OR 写法判失败——**过严会虚高真实失败率**）。
- v3.9：**补「字段省略」探针 + 修 4 个参考实现**（2026-10-16，第八轮现实威胁模型）——
  模板面漏判 9.1%（6/66）**全部集中在「可选字段没兜底」**，根因是 10/30 用例里
  有字段在条件里被读、却**没有任何探针省略过它**。补 10 条省略探针后，
  6 条精确变体（只去掉 default、其余一字不改）全部被 `render_fail:undefined_variable` 抓住。
  ⚠️ 其中 **4 条（adversarial-01/02/04、complex-05）的参考实现自己就没兜底**
  ——**A5 复发（第四次「我写的标准答案自己是错的」）**，已修。
- v3.8：**死分支剪枝扩到纯常量表达式**（2026-10-16）——原先只认字面原子
  （`false`/`0`/`none`），于是 `$if: "1 == 2"` 这种纯常量恒假分支没被剪，
  里面的死 `$switch`/`$set` 照样满足结构断言。现用**字符白名单**对
  不含标识符的短表达式静态求值。**`len([]) > 0` 这类含标识符的仍不剪**
  （不引入执行面），是已知限制。
- v3.7：**用例又变了**（2026-10-16，第七轮对抗审计实测 17/17 被骗后修）——
  SQL 面把「宽松界/成员判定」换成**钉住具体列/顺序/映射**（sql-14 加
  `GROUP BY project_id`、sql-16 加 `WHEN method='GET'`、sql-17 加
  `CONCAT(name,...)`、sql-20 加 `COUNT(DISTINCT path)`、sql-06 收紧界）；
  模板面收紧 adversarial-05 的短 uuid 正则、补 nested-07 同分支 distinct、
  新增 `distinct_count_gte` op（multidim-04 的「100 条同一个随机值」）。
- v3.6：**用例又变了**（2026-10-15，来自「复测」审计自己找出的 3 条）——
  nested-09 补 `id` 的短 uuid 形态正则（与 complex-01 同口径）+
  `name` 的 `distinct_items` 与跨探针 distinct（原先只有 `[\u4e00-\u9fa5]`，
  挡不住常量「张三」）；adversarial-01 补「以 t 开头但不等于 true」的探针
  （原先只有 true/false/yes，更宽的条件无法被区分）。
- v3.5：**用例又变了**（2026-10-15）——补 uuid 长短形态正则
  （complex-01 push_id 要短 uuid、complex-02 order_id 要完整 uuid；
  原先零形态断言或宽松到两者都放行）+ nested-08 补「维护态 × feature_flag=on」探针
  （原先 4 个探针没有一个覆盖该组合，分支顺序错可全绿通过）。
- v3.4：**SQL 面补值级断言**（2026-10-15）——新增 `cell_cmp` / `cell_regex` /
  `cell_all_in`，修掉「骨架对、值写错」这类候选 **100% 漏判**（实测 10/10）。
- v3.3：**两处生产提示词/lint 修了**（2026-10-15，均来自「审落地产物」的审计）——
  ① SQL 规则 6 删掉事实错误（`p.id` 的列名其实就是 `id`）与危险措辞
  （「GROUP BY 里用 AS」会让 MySQL 静默换分组语义）；
  ② `lint_request_double_dot` / `lint_request_quote` 改走屏蔽后的文本
  （原先对 `$${` 转义与 `$raw` 值误拒，与同位置另 4 条规则结论相反）。
- v3.2：**few-shot 示例改了**（2026-10-15）——三条示例原先直接取字段，
  字段/vars 缺失时整份渲染失败，与紧随其后的兜底段**自相矛盾**
  （用信号更强的 few-shot 教了尾段禁止的写法）。全部改用 default() 兜底，
  并加守卫 `test_few_shot_examples_survive_missing_fields`。
- v3.1：**SQL 用例 14 → 20 条**（2026-10-15）——补子查询(AVG) / CASE WHEN /
  CONCAT / 日期过滤 / LEFT JOIN / COUNT(DISTINCT)。每条都用**手写的正确 SQL**
  实测验证过断言可满足（6/6）。模板面用例与断言未改 → 模板面数字仍有效。
- v3.0：**SQL 提示词变了**（2026-10-15）——加第 6 条「列名就是需求里点名的那个名字」
  （针对实测三模型全挂的 sql-03 / sql-04：该用 AS 命名时不做、或加前缀）。
  注：反引号在 shell 里会被当命令替换吃掉，这类注释改用普通写法。
  ⚠️ **模板面提示词与用例均未改** → 2.8/2.9 的**模板面**数字仍有效；**SQL 面**被取代。
- v2.9：**SQL 面用例扩了**（2026-10-15）——6 条 → 14 条（补 DISTINCT / HAVING /
  LIKE / IN / 多列排序 / LIMIT+OFFSET / IS NOT NULL / 聚合嵌套）。每条都用**手写的
  正确 SQL** 实测验证过断言可满足。
  ⚠️ **模板面用例与断言一字未改** → 2.8 的**模板面**数字仍然有效；
  **SQL 面**的 2.8 数字被取代。
- v2.8：**生产提示词又变了**（2026-10-15）——落地实验 1 的 4 条 few-shot 示例
  （插在 knowledge 与 tail 之间，与测出来的形态逐字一致）。三模型 one_shot 全升、
  final 无一退化、token 中性偏降；Kimi +23.3pp 超噪声底、7 条翻转全正。
  ⚠️ 与 2.5/2.6 同样：版本号覆盖**被测配置**（判定层 + 生产提示词）。
- v2.7：**用例又变了**（2026-10-15）——补「字段省略」探针（A9：探针没变化过的
  维度判定层看不见，占现实威胁模型漏判的 73%）+ multidim-02 补 $.size 断言。
  加了一条结构守卫：intent 有条件句的用例，探针集必须至少省略一个输入字段。
- v2.6：**生产提示词又变了**（2026-10-15）——函数目录裁掉 faker 长尾
  （保留全部核心签名）。实测三模型通过率变化 +3.3/+3.3/−3.3pp（全在噪声底内），
  token 合计降 29~43%，提示词 16370 → 6927 字符（省 57.7%）。
  ⚠️ 与 2.5 同样：这个版本号覆盖**被测配置**（判定层 + 生产提示词）。
- v2.5：**生产提示词变了**（2026-10-15）——落地实验 2 验证有效的
  「请求字段的兜底」规则（尾段追加）+ 删掉自相矛盾的「也不要用 default 消掉报错」。
  ⚠️ 这个版本号覆盖的是**被测配置**（判定层 + 生产提示词），不只是判定层——
  提示词变了，2.4 的通过率就不再是生产配置的数字。跨版本不可比。
- v2.4：三轮独立审计修复**全量**（2026-10-15）——template_contains 改 AST 判 $ 指令
  （含死分支剪枝）、新增 exact_items / eq_request / contains_request / num_kind /
  near_now、asserts.py 27 条实现缺陷、$set 用例补 template_asserts、
  回显类用例补「前所未见取值」探针、随机/时间类字段补变异性断言、
  null 占位与 uuid 形态收紧。
  **用例文件改了** → 2.3 的基线数字与当前代码不再一致，跨版本不可比。
  ⚠️ 重跑基线前不得引用 2.3 的通过率。

渲染模板 → 逐探针断言 → 跨探针断言 → 用例级判定与归因码。
渲染用平台真实引擎（与生产同源）；断言用 asserts.py（纯机械）。

2026-10-15 对抗验证修复（subagent 审计发现，逐条有回归测试）：
- P2-3 空/缺失 probes 不再「真空通过」，归因 no_probes
- P1-3 断言配置写错转为归因码，不抛异常（原先校准测试会变 ERROR）
- P0-2 has_limit 先剥字符串字面量与注释；sql_regex 支持 literal
- P0-3 行数断言在 row_count 触顶时 fail-closed（inconclusive）
- P2-7 columns_* 的 value 必须是列表
"""

from __future__ import annotations

import json
from decimal import Decimal
import re
from typing import Any

from benchmark.reference import BENCH_FAKER_LOCALE
from benchmark.asserts import PathError, check_assert, check_cross_probe

#: 4.1（2026-10-16，第八轮独立对抗审计）——**SQL 面判定的值级化**。
#: 4.0 的 SQL 断言以文本骨架为主，审计实测 20 条里 18 条可被「骨架对、值/语义错」
#: 的候选攻破（26/32 = 81% 骗过率）。新增 `cell_eq`（精确相等，含字符串）、
#: `cell_set_eq`（集合相等，行序无关）、`cell_where`（按另一列定位行再比较）、
#: `sql_absent`（文本层负断言），并把全部宽松界换成钉死真值。
#: 同轮修掉 `$else` 单边剪枝（`$if` 恒真时恒假 `$else` 从未被剪）。
#: 4.2（2026-10-16）——**误杀修复**：4.1 把断言收紧之后，用一批「正确但写法不同」的
#: SQL 自测，20 条里 **14 条被误杀**——判据实际是「照参考实现抄」而非语义检查。
#: 这与漏判是**相反方向的同一类错误**，会让基线系统性偏低。
#: 修法：文本断言只钉**语义要素**（哪张表、哪个聚合、哪个连接谓词），
#: 不钉拼写（`id = 2` 接受 `id IN (2)`；`CASE` 接受 `IF()`；`ORDER BY id` 接受 `ORDER BY p.id`）；
#: 值断言在 intent 未定序时一律用 `cell_set_eq`（集合）而不是 `rows[0]`。
#: 守卫：`benchmark/tests/test_false_negatives.py` + `false_negative_corpus.json`（26 条）。
#: 4.3（2026-10-16，第九轮独立对抗审计）——**双向收口**：这一轮同时修了漏判与误杀。
#: 审计实测 15 条真漏网 + 6 条真误杀（其中 4 条 4.2 之后仍在）。
#: 漏判侧：sql-03/04 补 `rows_eq`（收窄/塞额外行/全硬编码）、sql-04 换回**有判别力**的
#: 行级锚点（我 4.2 换上的 `cell_all_in` 判别力为零，自反连接全过）、sql-15 补
#: `rows_eq`（`cell_set_eq` 对重复行天然失明，而 intent 明写「去重」）、
#: 模板面 `_literal_truth` 支持字面量关键字（`not true`/`0b0` 原先不剪）+
#: `$set` 增加「声明了但从未被读取」检查（惰性 `$set` 骗过纯存在性检查）。
#: 误杀侧：sql-06 接受 `COUNT(1)`/结尾分号、sql-13 接受 `NOT(… IS NULL)`、
#: sql-14 放宽 AVG 窄带、sql-09/12 接受 `INSTR`/`LIMIT 10,5`。
#: 健全性：集合类断言在结果被截断时 **fail-closed**（原先只看前 20 行采样）。
#: **删掉** sql-19 的 `sql_absent COUNT(*)`——它被等价拼写绕过，又误杀正确的
#: 相关子查询与含注释的 SQL；开发库 0 孤儿项目使该语义**原理上不可观测**，
#: 用例不再假装能测它，改为显式记录盲区。
#: 4.4（2026-10-16，第十轮终极独立对抗审计）——**静态求值器必须对真引擎 sound**。
#: 审计实测：`_const_falsy` 用 Python `eval`，而模板 `$if` 由 **Jinja2** 求值——
#: 两者对 `**` 的**结合性相反**（Jinja 左结合 / Python 右结合）：
#: `0**0**0` 在 Jinja 是 1(真)、在 Python 是 0(假)，于是静态判「恒假」→ **剪错分支**
#: → 死 `$else` 里的 `$switch` 被当成「使用了 $switch」。审计穷举 93012 条候选，
#: **980 条分歧全部含 `**`**。修法：含 `**` 直接不判（保守方向——判不出的代价
#: 是少剪一个死分支，判错的代价是把活分支当死分支）。
#: 同时：`_template_set_vars` 对齐剪枝逻辑（假读取藏死分支不再算读取）+ 递归进
#: `$set` 容器值（真读取落在数组/字典/键名里不再被误判未使用）+ 不再把 `$set`
#: 自己的键名当读取（否则每个变量自我满足）。
#: 截断守卫改看 `row_cap`（`row_count` 被 `fetchmany` 封顶，原条件是**死代码**）。
#: 删掉零覆盖且被证明可绕过的 `sql_absent`。
#: 用例侧：sql-04/12/16 的 intent 补定序（原「最多 N 条」欠定，把「未定序」当
#: 「定序」判会误杀合法写法）；sql-09/11/12/16 补值级锚点。
#: 4.5（2026-10-16，第十一轮验证审计）——**用引擎自己的求值器，别用 Python 猜语义**。
#: 审计实测 22 条真误杀 + 6 类漏判。最重要的一条修法不是「打补丁」而是「换求值器」：
#: `_const_falsy` 原用 Python `eval`，与模板引擎（Jinja2）语义不一致（`**` 结合性相反、
#: `~` 含义不同）。4.4 的权宜之计是「含 `**` 就不判」，把洞留在那里；4.5 直接改用
#: `app.template.sandbox._SAFE_ENV`（引擎同一个沙箱）求值——语义**按构造**一致，
#: `**` 盲区与 FP-1/FP-2 一并消失。标识符闸门仍然保留（只允许字面量关键字）。
#: 另修：`$raw` 不求值（里面的 `${x}` 是假读取）、键名只有含 `${` 才算表达式
#: （否则 `"n": "0"` 这个普通输出字段会伪装成「读过 n」）、`$switch` 活分支剪枝
#: （前面有恒真分支 → 后面全死）、`_cell_same` 用归一化键比（Decimal vs float）、
#: `row_cap` 截断守卫只对 `rows[*]` 生效（位置断言与截断无关）。
#: 用例侧：补 `ORDER BY` 断言（sql-12/16/17 的 intent 明说升序，原先只靠 InnoDB
#: 物理扫描序——表重建就会让参考实现自己变红）、`cell_set_eq rows[*].id`（只钉 method
#: 集合对「哪 6 行」失明，降序版行集完全不相交却全过）；放宽省略 `ASC`/`LIMIT 0,N`/
#: `ORDER BY 1`/`GROUP BY 1`/`COALESCE`/`CONCAT_WS`/秒粒度阈值/窗口分页。
JUDGE_VERSION = "4.5"

# SQL 里「不是可执行骨架」的部分：字符串字面量、标识符引号、三种注释
_SQL_NOISE_RE = re.compile(
    r"'(?:[^'\\]|\\.|'')*'"
    r'|"(?:[^"\\]|\\.|"")*"'
    r"|`[^`]*`"
    r"|--[^\n]*"
    r"|#[^\n]*"
    r"|/\*.*?\*/",
    re.S,
)


def _strip_sql_noise(sql: str) -> str:
    """剥掉字符串字面量与注释，只留可执行骨架。

    P0-2：不剥的话，`WHERE note = 'no limit'` 或 `-- 需要加 LIMIT` 会被
    has_limit 误判成「有 LIMIT」。
    """
    return _SQL_NOISE_RE.sub(" ", sql or "")


def render_probe(
    template: str, mode: str, context: dict | None, sample_vars: dict | None,
    faker_locale: str | None = None,
) -> tuple[bool, Any, str | None]:
    """按探针上下文渲染模板，返回 (ok, output, error)。

    json 模式：解析为 Python 对象（断言在对象上做，不受空白/键序影响）。
    text 模式：返回字符串。
    """
    from app.services.ai_assist import _build_validation_context
    from app.template.engine import render_text
    from app.template.errors import TemplateRenderError
    from app.template.json_ast import render_json

    ctx = _build_validation_context(context, sample_vars, faker_locale=faker_locale)
    try:
        if mode == "json":
            return True, json.loads(render_json(template, ctx)), None
        return True, render_text(template, ctx), None
    except TemplateRenderError as e:
        return False, None, f"[{e.code}] {e}"
    except Exception as e:  # noqa: BLE001 —— 判定层把一切异常转为可归因的失败
        return False, None, f"{type(e).__name__}: {e}"


def judge_case(template: str, case: dict) -> dict:
    """对一条用例执行全部探针，返回判定结果。

    attribution 取值：
      no_probes                       —— 用例没写断言（写坏用例，fail-closed）
      ok
      render_fail:<detail>            —— 某探针渲染失败
      assert_fail:<probe>#<idx>:<op>  —— 某探针的第 idx 条断言不匹配
      cross_fail:<detail>             —— 跨探针断言失败
    """
    mode = case.get("mode", "json")
    probes = case.get("probes") or []
    cross = case.get("cross_probes") or []
    # P2-3：没有可执行断言的用例必须 fail-closed，否则键名写错会静默全绿
    if not probes or not any(isinstance(p, dict) and p.get("expect") for p in probes) and not cross:
        return {
            "case_id": case.get("id"),
            "render_ok": False,
            "semantic_ok": False,
            "attribution": "no_probes",
            "probes": [],
        }

    probes_out: list[dict] = []
    outputs: dict[str, Any] = {}
    render_ok = True
    semantic_ok = True
    attribution = "ok"

    for probe in probes:
        if not isinstance(probe, dict):
            # H2：probe 不是对象（用例写坏）——fail-closed，不抛异常
            semantic_ok = False
            if attribution == "ok":
                attribution = "no_probes"
            continue
        name = probe.get("name")
        if name is None:
            semantic_ok = False
            if attribution == "ok":
                attribution = "no_probes"
            continue
        ok, out, err = render_probe(
            template, mode, probe.get("context"), probe.get("sample_vars"),
            faker_locale=case.get("faker_locale") or BENCH_FAKER_LOCALE,
        )
        entry: dict[str, Any] = {"name": name, "render_ok": ok, "asserts": []}
        if not ok:
            entry["error"] = err
            probes_out.append(entry)
            render_ok = False
            semantic_ok = False
            if attribution == "ok":
                attribution = f"render_fail:{err}"
            continue
        outputs[name] = out
        for idx, spec in enumerate(probe.get("expect") or []):
            op_name = spec.get("op") if isinstance(spec, dict) else None
            try:
                if not isinstance(spec, dict):
                    raise ValueError(f"断言项必须是对象，实际 {type(spec).__name__}")
                # 传请求上下文：eq_request / contains_request 靠它判「是否真的回显了请求里的值」
                a_ok, detail = check_assert(out, spec, ctx=probe.get("context"))
            except Exception as e:  # noqa: BLE001 —— P1-3/H2：配置错误转归因，不抛
                a_ok, detail = False, f"断言配置错误：{type(e).__name__}: {e}"
            entry["asserts"].append(
                {"index": idx, "op": op_name, "ok": a_ok, "detail": detail}
            )
            if not a_ok:
                semantic_ok = False
                if attribution == "ok":
                    attribution = f"assert_fail:{name}#{idx}:{op_name}"
        probes_out.append(entry)

    if semantic_ok:
        for spec in cross:
            try:
                c_ok, detail = check_cross_probe(outputs, spec)
            except Exception as e:  # noqa: BLE001 —— P1-3
                c_ok, detail = False, f"跨探针断言配置错误：{type(e).__name__}: {e}"
            if not c_ok:
                semantic_ok = False
                attribution = f"cross_fail:{detail}"
                break

    return {
        "case_id": case.get("id"),
        "render_ok": render_ok,
        "semantic_ok": semantic_ok,
        "attribution": attribution,
        "probes": probes_out,
    }


_SQL_OPS = {"run_ok", "columns_include", "columns_eq", "rows_eq", "rows_lte", "rows_gte",
            "sql_regex", "has_limit", "capture_max", "capture_path_prefix"}

# generate_sql 调 run_db_query 时传的 max_rows（app/services/ai_assist.py）
# 该值由 generate_sql 通过 result["row_cap"] 回传，这里是兜底默认。
_DEFAULT_ROW_CAP = 20



_CELL_CMP = {"gt": lambda a, v: a > v, "gte": lambda a, v: a >= v,
             "lt": lambda a, v: a < v, "lte": lambda a, v: a <= v,
             "eq": lambda a, v: a == v, "ne": lambda a, v: a != v}


def _resolve_cells(rows: list, path: str) -> tuple[list, str]:
    """`rows[0].col` → 该格的值；`rows[*].col` → 该列所有行的值。

    返回 (值列表, 错误说明)。**取不到就是失败**——不返回空列表让调用方误判成通过。
    """
    m = re.fullmatch(r"rows\[(\d+|\*)\]\.(.+)", str(path or ""))
    if not m:
        return [], f"cell 路径必须是 rows[i].列名 或 rows[*].列名，实际 {path!r}"
    idx, col = m.group(1), m.group(2)
    if not rows:
        return [], "无返回行，cell 断言无法判定（fail-closed）"
    picked = rows if idx == "*" else [rows[int(idx)]] if int(idx) < len(rows) else []
    if not picked:
        return [], f"行号 {idx} 越界（实际 {len(rows)} 行）"
    out = []
    for r in picked:
        if not isinstance(r, dict) or col not in r:
            return [], f"结果里没有列 {col!r}（实际列 {sorted(r.keys()) if isinstance(r, dict) else r}）"
        out.append(r[col])
    return out, ""


def _cell_same(a: Any, b: Any) -> bool:
    """精确相等，但**数字类型统一**（MySQL 的 DECIMAL/AVG 返回 `Decimal`，
    与 int/float 直接 `==` 会因精度/类型判不相等，把**正确的** SQL 判失败）。

    `bool` 与数字**不互认**：`True == 1` 在 Python 里成立，但那通常意味着
    SQL 写成了布尔表达式而非取数，属于要抓的错。
    """
    if isinstance(a, bool) != isinstance(b, bool):
        return False
    if isinstance(a, (int, float, Decimal)) and isinstance(b, (int, float, Decimal)):
        # ⚠️ 用**归一化键**比，不能用裸 `==`：`Decimal('8.0667') == 8.0667` 是精确
        # 比较 → False，而 `_cell_key` 认为同一个成员（第十一轮审计 FN-9）。
        # 注释写着「数字类型统一」但代码没做——注释与代码不一致最容易被下轮审计抓到。
        return _cell_key(a) == _cell_key(b)
    return a == b


def _cell_key(v: Any) -> str:
    """集合比较用的规范化键（类型+值），让 `Decimal('6')` 与 `6` 视为同一个成员。"""
    if isinstance(v, bool):
        return f"bool:{v}"
    if isinstance(v, (int, float, Decimal)):
        return f"num:{Decimal(str(v)).normalize()}"
    if isinstance(v, str):
        return f"str:{v}"
    return f"{type(v).__name__}:{v!r}"


def _eval_sql_assert(op: str, value: Any, spec: dict, result: dict,
                     cap: int) -> tuple[bool, str, dict]:
    """执行单条 SQL 断言，返回 (ok, detail, extra)。

    配置错误（value 类型不对/缺失）**抛 ValueError**，由 judge_sql 兜底成干净的失败——
    不能让它冒泡出去，否则校准脚本整轮中断（M1）。
    """
    extra: dict = {}
    if op == "run_ok":
        ok = bool(result.get("run_ok"))
        return ok, ("" if ok else f"未跑通：{result.get('error')}"), extra
    if op in ("columns_include", "columns_eq"):
        if not isinstance(value, (list, tuple)):
            raise ValueError(f"{op} 的 value 必须是列表，实际 {type(value).__name__}")
        rows = result.get("sample_rows") or []
        if not rows:
            # 审计发现（2026-10-15）：0 行时原行为是「跳过、算通过」——
            # 于是「WHERE 值写错 → 查不到任何行」反而能过。改为 fail-closed：
            # 0 行意味着查询结果为空，此时列断言无法证明正确性，不能算通过。
            extra["skipped"] = True
            return False, "无返回行，列断言无法判定（fail-closed）", extra
        cols = set(rows[0].keys())
        if op == "columns_include":
            missing = [c for c in value if c not in cols]
            return (not missing), ("" if not missing else f"缺列：{missing}（实际 {sorted(cols)}）"), extra
        ok = cols == set(value)
        return ok, ("" if ok else f"列集不等：期望 {sorted(value)}，实际 {sorted(cols)}"), extra
    if op in ("rows_eq", "rows_lte", "rows_gte"):
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"{op} 的 value 必须是整数，实际 {value!r}")
        n = result.get("row_count")
        if isinstance(n, bool) or not isinstance(n, int):
            return False, f"row_count 不是整数（{n!r}）", extra
        if n >= cap:
            # P0-3：触顶说明真实行数未知。只有 rows_gte 且阈值已被满足时可确认。
            if op == "rows_gte" and value <= n:
                return True, "", extra
            extra["inconclusive"] = True
            return False, f"行数达到 max_rows 上限 {cap}，真实行数未知，无法判定 {op} {value}", extra
        ok = {"rows_eq": n == value, "rows_lte": n <= value, "rows_gte": n >= value}[op]
        return ok, ("" if ok else f"行数 {n} 不满足 {op} {value}"), extra
    if op == "sql_regex":
        if not isinstance(value, str) or not value:
            raise ValueError(f"sql_regex 的 value 必须是非空字符串，实际 {value!r}")
        # M2：默认匹配**原始** SQL——骨架会把反引号标识符与字符串字面量替换成空格，
        # 使「FROM `t`」「status='active'」这类断言永远不可能命中。
        sql = result.get("sql") or ""
        target = _strip_sql_noise(sql) if spec.get("on") == "skeleton" else sql
        pattern = re.escape(value) if spec.get("literal") else value
        try:
            ok = re.search(pattern, target, flags=re.I) is not None
        except re.error as e:
            raise ValueError(f"sql_regex 的 value 不是合法正则：{value!r}（{e}）") from e
        return ok, ("" if ok else f"SQL 未匹配 {value!r}：{target[:200]}"), extra
    if op == "has_limit":
        # 骨架匹配（LIMIT 出现在字面量/注释里不算）
        sql = _strip_sql_noise(result.get("sql") or "")
        ok = re.search(r"\bLIMIT\b", sql, flags=re.I) is not None
        return ok, ("" if ok else f"SQL 缺 LIMIT：{sql[:200]}"), extra
    if op == "capture_max":
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"capture_max 的 value 必须是整数，实际 {value!r}")
        n = len(result.get("capture_suggestions") or [])
        return (n <= value), ("" if n <= value else f"捕获建议 {n} 条超过上限 {value}"), extra
    if op == "cell_gt_cell":
        # 两个单元格之间的**关系**断言（如 `max_cnt > min_cnt`）。
        # 审计实测：sql-14 把 MAX/MIN 的别名写反，而两个宽松的界（6 和 11）都满足，
        # 没有关系断言就抓不到。
        a, why_a = _resolve_cells(result.get("sample_rows") or [], spec.get("path"))
        b, why_b = _resolve_cells(result.get("sample_rows") or [], spec.get("value_path"))
        if why_a: return False, why_a, extra
        if why_b: return False, why_b, extra
        if len(a) != len(b): return False, "cell_gt_cell 两侧取值个数不同（配置错误）", extra
        for x, y in zip(a, b):
            if isinstance(x, bool) or not isinstance(x, (int, float, Decimal)) or \
               isinstance(y, bool) or not isinstance(y, (int, float, Decimal)):
                return False, f"cell_gt_cell 只用于数字：{x!r} vs {y!r}", extra
            if not x > y:
                return False, f"{x!r} 不大于 {y!r}", extra
        return True, "", extra
    if op in ("cell_eq", "cell_set_eq"):
        # 结果被 `max_rows` 截断时**只看得到前 N 行** → 集合/全列断言不可判定，
        # 必须失败而不是拿部分行下结论（2026-10-16 第九轮审计：18 行的结果把
        # 6 个成员全塞进 20 行采样窗口，集合相等就成立了）。
        # ⚠️ 判据是 `row_count >= row_cap`，不是 `row_count > len(sample_rows)`：
        # `step_runner` 里 `row_count = len(fetchmany(max_rows))`，被 cap 封顶，
        # 后者**恒为假**（第十轮审计实测：121 行的查询回传 row_count=20）。
        # 到达 cap 就说明可能还有更多行没取到 → 集合类断言只看得到前 N 行。
        # ⚠️ 只对 `rows[*]`（全列断言）生效：截断与 `rows[0]` **位置**断言无关
        # （第一行永远是第一行），对位置断言 fail-closed 是**过度收口**（第十一轮审计 Q2）。
        _rows_all = result.get("sample_rows") or []
        _rc, _cap = result.get("row_count"), result.get("row_cap")
        _all_rows = str(spec.get("path") or "").startswith("rows[*]")
        if (_all_rows and isinstance(_rc, int) and isinstance(_cap, int)
                and _cap > 0 and _rc >= _cap):
            return False, (f"结果触到采样上限（{_rc} 行 / cap {_cap}），可能被截断，"
                           f"{op} 无法判定（fail-closed）"), extra
        # 精确相等 / 集合相等。`cell_cmp` 只收数字，字符串列（name/path/method/
        # kind/label）此前**没有任何精确相等断言**——这正是审计里「列选错、
        # 列互换」那一族 7 条全过的直接原因。
        vals, why = _resolve_cells(result.get("sample_rows") or [], spec.get("path"))
        if why:
            return False, why, extra
        want = spec.get("value")
        if op == "cell_eq":
            for v in vals:
                if not _cell_same(v, want):
                    return False, f"{v!r} 不等于 {want!r}", extra
            return True, "", extra
        if not isinstance(want, (list, tuple)):
            raise ValueError(f"cell_set_eq 的 value 必须是列表，实际 {type(want).__name__}")
        got, exp = {_cell_key(v) for v in vals}, {_cell_key(v) for v in want}
        if got != exp:
            miss, extra_v = sorted(exp - got, key=repr), sorted(got - exp, key=repr)
            return False, (f"{spec.get('path')} 集合不等："
                           f"少了 {miss}，多了 {extra_v}"), extra
        return True, "", extra
    if op == "cell_where":
        # 按另一列定位行，再比较目标列。GROUP BY 类用例的行序**不确定**，
        # `rows[0].cnt` 钉不住任何东西——审计用 `COUNT(*)-5` 把整列偏移，
        # `rows[0].cnt lte 30` 照样过（它断的是「某个项目 ≤30」而非「项目 2 = 6」）。
        rows = result.get("sample_rows") or []
        key = spec.get("key")
        if not isinstance(key, str) or not key:
            raise ValueError(f"cell_where 的 key 必须是非空列名，实际 {key!r}")
        if "key_value" not in spec:
            raise ValueError("cell_where 必须给 key_value")
        want_key = spec["key_value"]
        path = spec.get("path")
        if not isinstance(path, str) or not path:
            raise ValueError(f"cell_where 的 path 必须是非空列名，实际 {path!r}")
        if not rows:
            return False, "无返回行，cell_where 无法判定（fail-closed）", extra
        hit = [r for r in rows if isinstance(r, dict) and r.get(key) == want_key]
        if not hit:
            # **fail-closed**：定位行不在结果里就是失败（GROUP BY 写错、过滤条件
            # 写错都会导致它不在），不能跳过——否则断言静默通过。
            got = sorted({r.get(key) for r in rows if isinstance(r, dict)}, key=repr)
            return False, f"结果里没有 {key}={want_key!r} 的行（实际 {got}）", extra
        if not all(isinstance(r, dict) and path in r for r in hit):
            return False, f"结果里没有列 {path!r}", extra
        vals = [r[path] for r in hit]
        if "cmp" in spec:
            cmp_name = spec["cmp"]
            if cmp_name not in _CELL_CMP:
                raise ValueError(f"cell_where 的 cmp 必须是 {sorted(_CELL_CMP)}，实际 {cmp_name!r}")
            want = spec.get("value")
            for v in vals:
                if isinstance(v, bool) or not isinstance(v, (int, float, Decimal)):
                    return False, f"cell_where 用 cmp 时该列必须是数字：实际 {v!r}", extra
                if not _CELL_CMP[cmp_name](v, want):
                    return False, (f"{key}={want_key!r} 的 {path} 是 {v!r}，"
                                   f"不满足 {cmp_name} {want!r}"), extra
            return True, "", extra
        if "value" not in spec:
            raise ValueError("cell_where 必须给 cmp 或 value")
        want = spec["value"]
        for v in vals:
            if v != want:
                return False, f"{key}={want_key!r} 的 {path} 是 {v!r}，期望 {want!r}", extra
        return True, "", extra
    if op in ("cell_cmp", "cell_regex", "cell_all_in"):
        # 2026-10-15 终极审计：SQL 面「骨架对、值/语义错」的候选 **100% 漏判**
        # （10/10）——因为断言只匹配文本骨架（`\bMAX\s*\(`、`\bCASE\b`…），
        # 没有任何值级校验。这三个 op 补上值级。
        vals, why = _resolve_cells(result.get("sample_rows") or [], spec.get("path"))
        if why:
            return False, why, extra
        if op == "cell_cmp":
            cmp_name = spec.get("cmp")
            if cmp_name not in _CELL_CMP:
                raise ValueError(f"cell_cmp 的 cmp 必须是 {sorted(_CELL_CMP)}，实际 {cmp_name!r}")
            want = spec.get("value")
            for v in vals:
                # ⚠️ 必须接受 `Decimal`：MySQL 的 DECIMAL/AVG 返回它，只认 int|float
                # 会把**正确的** SQL 判失败（实测 sql-14 的 avg_cnt 是 Decimal('8.0667')）。
                if isinstance(v, bool) or not isinstance(v, (int, float, Decimal)):
                    return False, f"cell_cmp 只用于数字：实际 {v!r}", extra
                if not _CELL_CMP[cmp_name](v, want):
                    return False, f"{v!r} 不满足 {cmp_name} {want!r}", extra
            return True, "", extra
        if op == "cell_regex":
            pat = spec.get("value")
            if not isinstance(pat, str) or not pat:
                raise ValueError(f"cell_regex 的 value 必须是非空字符串，实际 {pat!r}")
            for v in vals:
                if not isinstance(v, str) or re.search(pat, v) is None:
                    return False, f"{v!r} 不匹配 {pat!r}", extra
            return True, "", extra
        allow = spec.get("value")
        if not isinstance(allow, (list, tuple)):
            raise ValueError(f"cell_all_in 的 value 必须是列表，实际 {type(allow).__name__}")
        for v in vals:
            if v not in allow:
                return False, f"{v!r} 不在 {list(allow)!r} 中", extra
        return True, "", extra
    if op == "capture_path_prefix":
        if not isinstance(value, str) or not value:
            raise ValueError(f"capture_path_prefix 的 value 必须是非空字符串，实际 {value!r}")
        bad = [s for s in (result.get("capture_suggestions") or [])
               if not str(s.get("path", "")).startswith(value)]
        return (not bad), ("" if not bad else f"path 前缀不是 {value}：{bad}"), extra
    raise ValueError(f"未知 SQL 断言 op：{op!r}")


def judge_sql(result: dict, case: dict) -> dict:
    """判定 SQL 生成结果（S2）。断言对象是 generate_sql 的执行结果形态。

    attribution: no_expect | ok | sql_fail:#<idx>:<op>
    无返回行时列断言记 skipped（不算失败）——空结果集无法判定列。
    行数断言在 row_count 触顶（>= max_rows）时 fail-closed（P0-3）。
    """
    expect = case.get("expect")
    # H1：与 judge_case 同款 fail-closed 守卫——expect 写错键名或清空不能真空通过
    if not isinstance(expect, list) or not expect:
        return {"case_id": case.get("id"), "run_ok": bool(result.get("run_ok")),
                "semantic_ok": False, "attribution": "no_expect", "asserts": []}

    asserts: list[dict] = []
    semantic_ok = True
    attribution = "ok"
    cap = result.get("row_cap") or _DEFAULT_ROW_CAP
    for idx, spec in enumerate(expect):
        op = spec.get("op") if isinstance(spec, dict) else None
        value = spec.get("value") if isinstance(spec, dict) else None
        entry: dict[str, Any] = {"index": idx, "op": op, "ok": True, "detail": ""}
        try:
            if not isinstance(spec, dict):
                raise ValueError(f"断言项必须是对象，实际 {type(spec).__name__}")
            ok, detail, extra = _eval_sql_assert(op, value, spec, result, cap)
            entry.update(extra)
            entry["ok"], entry["detail"] = ok, detail
        except Exception as e:  # noqa: BLE001 —— M1：配置错误干净失败，不冒泡
            entry["ok"] = False
            entry["detail"] = f"断言配置错误：{type(e).__name__}: {e}"
        asserts.append(entry)
        if not entry["ok"] and semantic_ok:
            semantic_ok = False
            attribution = f"sql_fail:#{idx}:{op}"
    return {
        "case_id": case.get("id"),
        "run_ok": bool(result.get("run_ok")),
        "semantic_ok": semantic_ok,
        "attribution": attribution,
        "asserts": asserts,
    }


def judge_template(template: str, case: dict) -> dict:
    """**与生产链路一致**的模板判定：先 lint，再逐探针判定。

    为什么要这一层：`assist()` 里 lint 先于渲染，而 `judge_case` 直接渲染、绕过 lint。
    只调 `judge_case` 会把「lint 拦下的错误」显示成「渲染错误」，归因分析因此误导。
    `judge_case` 保持纯函数（不 import app.*），lint 感知放在这一层。
    """
    from app.services.ai_assist import lint_template

    # mode 必须传：JSON 专属规则（lint_unquoted_expression）用在 text 模板上全量误报
    err = lint_template(template or "", mode=case.get("mode") or "json")
    if err:
        return {"case_id": case.get("id"), "render_ok": False, "semantic_ok": False,
                "attribution": f"render_fail:{err}", "probes": [], "lint_hit": True}
    # case 级模板结构断言（intent 明说「必须用 $switch」这类，行为判定看不见）
    from benchmark.asserts import check_template_assert

    for spec in case.get("template_asserts") or []:
        ok_t, detail = check_template_assert(template or "", spec)
        if not ok_t:
            return {"case_id": case.get("id"), "render_ok": True, "semantic_ok": False,
                    "attribution": f"template_assert_fail:{spec.get('op')}: {detail}",
                    "probes": [], "template_assert_hit": True}
    return judge_case(template, case)
