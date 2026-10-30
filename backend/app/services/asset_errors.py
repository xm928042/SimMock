"""资源链路的用户可见错误：`ValueError` 的中英双语体（2026-10-30 i18n 第六批）。

## 为什么不是 `TemplateRenderError`
资源失败的三条出口（上传 400 / 预览 500 / mock 500）在历史上都用裸 `ValueError`
+ `str(e)`：路由层 `except ValueError` 统一转 400/500，文案就是那一句中文。
那条契约是规格 §9 钉住的，**不能改类型以外的任何东西** —— 所以这里用
`ValueError` 的子类，`str(e)` 仍是中文原文，只多一个 `en` 属性给英文界面。

## 为什么中文一个字都不能省
`knowledge_for_error()` 按中文关键词做 AI 修复归因；且这些消息会原样出现在
mock 500 的 `message` 字段（免认证调用者、脚本消费者都在读）。英文只走
`message_en`，与 `TemplateRenderError.message_en` 同一条约定：空串 = 没提供。
"""


class AssetError(ValueError):
    """带英文同义体的 `ValueError`。

    `message`（= `str(e)`）永远是中文原文；`en` 是给英文界面的同义句。
    英文为空的构造点视为「没提供」，前端按语言回落中文（不会出现半句英文）。
    """

    def __init__(self, message: str, en: str = "") -> None:
        super().__init__(message)
        self.en = en
