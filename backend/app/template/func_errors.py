"""内置函数参数错误的双语体（2026-10-30 审计 P0-1）。

## 为什么单独一个模块
`app/template/__init__.py` 会先导入 `engine`、`functions` 等一堆子模块。
把 `FuncError` 放进 `errors.py` 会让 `functions/*.py` 反过来 import 包内的
重模块，形成初始化顺序上的循环风险。这个模块**零依赖**，谁都能安全导入。

## 契约
- `str(e)` 永远是中文 —— `ai_knowledge.knowledge_for_error()` 按中文关键词做
  归因，且旧调用方只看 `message`。
- `.en` 是英文同义句；`sandbox.en_of()` 会在生成 `message_en` 时优先取它，
  于是英文界面能拿到**带细节**的英文，而不是「function rejected its arguments」。
"""


from app.bilingual import BilingualValueError


class FuncError(BilingualValueError):
    """内置函数参数错误：中文给 `str(e)`，英文给 `.en`。"""
