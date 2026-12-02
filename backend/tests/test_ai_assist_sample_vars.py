"""AI 自校验的 sample_vars **双键**（interface + global）。

背景（P0）：抽屉只发 `sample_vars: { global: {...} }` 一个键时，`${vars.interface.x}`
在本地试运行里就是「变量未定义」——AI 于是把**本来正确**的接口级模板当成写错的
"修"掉（改写成 global、或加一层 default 兜底），用户拿到的模板与真实运行语义不符。
这是「教了却 undefined」平台缺陷的 AI 版：引擎支持 `vars.interface`，喂给校验器的
样例值里却没有这一半。

三层断言：
  ① 双键时 interface 样例值**真的参与渲染**（值落到输出里，不是"没报错就算过"）；
  ② 反证：只发 global 键时 interface 引用判未定义 —— 钉住引擎语义，说明前端
     **必须**把 interface 键发出来，而不是指望校验器去猜；
  ③ system prompt 必须教到 `${vars.interface.xxx}`（只教 global 的 prompt 会让
     AI 把 undefined 读成"用户写错了"，于是"修"坏正确模板）。③ 是本任务的红点。

不依赖数据库/网络：被测的是纯函数（validate_template / build_system_prompt），
与 AI 生成闭环里真实调用的那两个入口同一份实现（见 services/ai_assist.py
的 `validate_template` 与 `build_system_prompt` 调用点）。
"""

from __future__ import annotations

import json

from app.services.ai_assist import build_system_prompt, validate_template


def test_interface_sample_value_participates_in_validation():
    """双键：`${vars.interface.tok}` 取到的是 interface 桶里的样例值。"""
    ok, out, err, _state = validate_template(
        json.dumps({"t": "${vars.interface.tok}"}),
        "json",
        None,
        {"interface": {"tok": "iv"}, "global": {}},
    )
    assert ok is True, err
    assert json.loads(out) == {"t": "iv"}


def test_global_only_sample_vars_flags_interface_undefined():
    """反证：只发 global 键时 interface 引用判「变量未定义」。

    这不是误判——那一刻 interface 桶确实是空的（库里真没有该接口的持久值）。
    本用例固定住因果：只有双键才能救回正确模板。它红了说明引擎语义变了，
    前端 payload 与校验器的双键契约要一起重看。
    """
    ok, _, err, _state = validate_template(
        json.dumps({"t": "${vars.interface.tok}"}),
        "json",
        None,
        {"global": {}},
    )
    assert ok is False
    assert "未定义" in (err or "")


def test_system_prompt_teaches_interface_namespace():
    """system prompt 必须同时教两个命名空间。

    只教 `${vars.global.xxx}` 时，AI 看到 `${vars.interface.x}` 的"未定义"会
    得出"用户引错了命名空间"的结论，于是把模板改成 global —— 而用户的接口级
    规则本来就是对的。global 那条是既有教学，不许被顶掉。
    """
    prompt = build_system_prompt()
    assert "${vars.interface." in prompt
    assert "${vars.global." in prompt
