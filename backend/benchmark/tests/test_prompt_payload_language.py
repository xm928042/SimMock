"""英文模式的系统提示词里，**示例载荷**必须是英文（2026-10-31 D20）。

背景：英文界面下 AI 生成的模板会把提示词里的示例载荷抄进用户模板。审计实测
`ui_lang='en'` 的 system prompt 里仍有 `欢迎贵宾`/`欢迎新客`（协议区）与整页中文
登录示例（text 模式），而同一份提示词第 4 行写着 "Respond entirely in English"
—— 自相矛盾，模型照抄即输出中文。

判据只判**示例载荷**，不判提示词骨架（骨架整篇是中文，见 D20 的 defer 说明）：
  1) en 提示词里不出现中文示例载荷的固定 token；
  2) zh 提示词里**仍然出现**（正样本：防止把中文示例删光、两种语言都变英文）；
  3) 两份登录页示例结构逐行一致（只翻文案，不改占位符/标签）；
  4) `normalize_ui_lang` 把 'zh-CN'/'en-US' 归一 —— 后端内部曾有三种判法，
     传 'zh-CN' 会被其中一部分判成英文（2026-10-30 审计实测）。
"""
import re

import pytest

from app.services import ai_assist as A

#: 只属于**示例载荷**的中文 token（提示词骨架里不会出现，见文件头）
ZH_PAYLOAD_TOKENS = [
    "欢迎贵宾",
    "欢迎新客",
    "欢迎回来",
    "用户名",
    "请输入账号密码",
    "登录即代表同意服务条款",
]


@pytest.mark.parametrize("mode", ["json", "text"])
def test_en_prompt_has_no_chinese_sample_payload(mode):
    prompt = A.build_system_prompt(intent="", ui_lang="en", mode=mode)
    leaked = [t for t in ZH_PAYLOAD_TOKENS if t in prompt]
    assert not leaked, f"en/{mode} 提示词里仍有中文示例载荷：{leaked}"


@pytest.mark.parametrize("mode,expected", [
    ("json", ["欢迎贵宾", "欢迎新客"]),
    ("text", ZH_PAYLOAD_TOKENS),
])
def test_zh_prompt_keeps_chinese_sample_payload(mode, expected):
    """正样本：中文模式的示例载荷不能被一起翻成英文。"""
    prompt = A.build_system_prompt(intent="", ui_lang="zh", mode=mode)
    missing = [t for t in expected if t not in prompt]
    assert not missing, f"zh/{mode} 提示词丢了中文示例载荷：{missing}"


def test_login_page_examples_are_structurally_identical():
    """两份登录页示例只允许**文案**不同：行数、标签、非文案占位符必须一致。"""
    zh, en = A._LOGIN_PAGE_EXAMPLE_ZH, A._LOGIN_PAGE_EXAMPLE_EN
    assert zh.count("\n") == en.count("\n")
    tag_re = re.compile(r"<[a-z][^>]*>")
    assert tag_re.findall(zh) == tag_re.findall(en)
    # 占位符去掉 default(...) 的兜底文案后应一一对应
    ph_re = re.compile(r"\$\{([^}]*)\}")
    def norm(placeholders):
        return [re.sub(r'"[^"]*"', '"<copy>"', p) for p in placeholders]

    assert norm(ph_re.findall(zh)) == norm(ph_re.findall(en))


@pytest.mark.parametrize("mode", ["json", "text"])
def test_login_page_examples_pass_own_lint(mode):
    """示例必须能过平台自己的 lint（text 模式整段即页面）。"""
    for name in ("_LOGIN_PAGE_EXAMPLE_ZH", "_LOGIN_PAGE_EXAMPLE_EN"):
        tpl = getattr(A, name)
        assert not A.lint_template(tpl, mode="text"), f"{name} 被自己的 lint 拒：{A.lint_template(tpl, mode='text')}"


@pytest.mark.parametrize("raw,expected", [
    ("zh", "zh"), ("zh-CN", "zh"), ("zh_TW", "zh"), ("", "zh"), (None, "zh"),
    ("en", "en"), ("en-US", "en"), ("EN", "en"), ("en_GB", "en"),
])
def test_normalize_ui_lang(raw, expected):
    assert A.normalize_ui_lang(raw) == expected


def test_ui_lang_normalized_end_to_end():
    """'zh-CN' 必须被当成中文（历史 bug：被 `== "zh"` 判成英文）。"""
    zh = A.build_system_prompt(intent="", ui_lang="zh-CN", mode="json")
    en = A.build_system_prompt(intent="", ui_lang="en-US", mode="json")
    assert "全程使用简体中文" in zh and "欢迎贵宾" in zh
    assert "Respond entirely in English" in en and "welcome, vip" in en
