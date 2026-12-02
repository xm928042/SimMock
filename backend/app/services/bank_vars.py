"""渲染期银行变量装载（mock 路由与预览等读端共用的单一实现）。

从 ``routers/mock.py`` **整段搬迁**：函数体、docstring、谓词与分桶
逻辑一字未改，仅把私有名 ``_load_bank_vars`` / ``_load_global_vars`` 改成公开名
``load_bank_vars`` / ``load_global_vars``。``mock.py`` 保留同名别名导入，既有
调用点与测试的模块级引用零改动。

搬家的理由是**第二读端要同源**：变量名册（``routers/bank.py`` 的 names 端点）
与后续的匹配条件 / SQL / HTTP / 前端联想都要引用同一套「哪一层变量对这个接口
可见」的判据。两处各写一份 WHERE 必然漂移 —— ``_project_scope_clause`` 的
docstring 已经记着「渲染期只认 api_id 槽位、变量页取并集」这对**刻意**差异，
再复制一份等于把差异扩成四份。
"""

from __future__ import annotations

from sqlalchemy import select

from app.models.bank_variable import BankVariable
from app.services.project_var_writeback import coerce_var_value


async def load_bank_vars(
    session, project_id: int, api_id: int | None,
) -> tuple[dict, dict]:
    """一次查询读入两层持久值，返回 (global 桶, interface 桶)。

        global：`api_id IS NULL` 的项目级行（跨接口共享）
        interface：`api_id == api_id` 的本接口行（本次没捕到时的兜底值）

        ## 谓词与 Python 分桶**各承担一半，缺一不可**

        WHERE 的 `api_id IS NULL OR api_id == api_id` 与下面两个字典推导里的 `if`
        是**互补**的两半，不是冗余，删任一半都有一个明确后果：

        删/改 WHERE 里的 **`api_id IS NULL`** 那一半（例如只留 `api_id == api_id`）
          → 项目级行（api_id 为 NULL）根本进不了行集 → `vars.global` **整体为空**，
          生产表现为所有 `${vars.global.x}` 变 undefined（比泄漏更常见、更致命）；
        删/改 WHERE 里的 **`api_id == api_id`** 那一半 → 别的接口的行进不了行集 →
          本接口的兜底值凭空消失（值错但不报错）；
        删掉 Python 侧 global 桶的 **`if v.api_id is None`** → 接口级行泄进
          `vars.global`：WHERE 的 `OR` 恰好把本接口的接口行也放进了
          行集，只有这一半能挡住它们。
        **`api_id is None` 时必须显式把 interface 桶置空**：
          WHERE 里的 `api_id == api_id` 此时在 SQL 里退化成 `IS NULL`，只读项目级行
          （这是对的）；但 Python 的 `v.api_id == api_id` 变成 `None == None`，对同一批
          项目级行**恒真** —— 不短路就会把每个项目级行同时装进 interface 桶，
          `${vars.interface.x}` 静默取到 `vars.global.x` 的值，与 `/template/try`
          的 missing 判定分叉。函数开头的早返回就是这一半的守卫；
          `routers/bank.py::_load_vars_ctx` 丢弃第二桶是同一语义的另一处。

        一句话记法：**WHERE 负责"把该读的行读进来"，Python 分桶负责"把不该进桶的行
        挡在外面"**。改这个函数时请连同 `tests/test_vars_fallback_chain.py` 的三条隔离
        用例（`..._not_in_global_namespace` / `..._after_global_write_reload` /
        `test_other_api_interface_var_not_visible`）一起看。

        ## 分桶只认 `api_id`，不认 `scope` 列 —— 与变量页的并集口径**故意不同**

        `scope` 与 `api_id` 是**同一件事的两种写法**（scope='global' ⇔ api_id IS NULL），
        但两族读端**刻意**取了不同判据：

        | 读端 | 判据 | 位置 |
        |---|---|---|
        | 变量页 / 补全名册（`_project_scope_clause()` 的 3 处调用点） | **并集** `scope=='global' OR api_id IS NULL` | `bank.py::_project_scope_clause` |
        | 渲染期（本函数）/ 预览 | **只认 `api_id` 槽位** | 这里、`template_tools.py` |

        差异只在**脏行**（`scope='global'` 却带 api_id，或反之）上显现：同一行会被变量页
        判成项目级、被渲染期判成某接口的接口级。**这是刻意的，不是疏漏** —— 失败代价
        不对称：变量页漏掉一行**真**项目级变量的代价（页面看不见、模板引用了却渲染
        未定义）远大于多列一行脏数据；而渲染期认**槽位**是因为槽位是物理真相
        （唯一约束 = `COALESCE(api_id, 0)`），跟着 `scope` 列走等于让读端跟着脏写入端漂。

        **两族都不是脏数据的解法 —— 解法在写入端，且已落地**：
        `bank.py::create_variable` / `update_variable` 的 scope↔api_id 一致性校验，加上
        `project_var_writeback.py::upsert_project_writes` 的 `_WRITE_SCOPES` 白名单与
        「`scope=interface` 必带 api_id」的 loud 守卫。全仓写 `BankVariable` 只有这两条
        路径，所以**新脏行进不来**；存量脏行若存在，上述口径差异才会显形

        为什么一次查询读两层：同一次渲染两桶都要用，分两次查等于对同一张表扫两遍，
        且两次之间别人的写会让两桶来自不同时点。**全量读、无 limit**：加 limit 会让兜底不全，而且是按主键顺序
        截断，表现为「某些变量偶尔没有值」，比报错更难查。

        两层都过 `coerce_var_value`：库里存的是 `serialize_write_value` 的产物
        （标量→文本、结构→JSON 文本），不还原结构则 `${x.y}` 对着 JSON 字符串取字段、
        静默取空。
    """
    key_cond = (
        BankVariable.api_key == 0
        if api_id is None
        else BankVariable.api_key.in_((0, api_id))
    )
    rows = (await session.execute(
        select(BankVariable.name, BankVariable.value, BankVariable.api_id).where(
            BankVariable.project_id == project_id,
            key_cond,
        )
    )).all()
    global_bucket = {
        name: coerce_var_value(value)
        for name, value, row_api_id in rows
        if row_api_id is None
    }
    if api_id is None:
        # 第二半推导在 api_id=None 时是 `None == None`（恒真），会把上面这批
        # 项目级行原样再装进 interface 桶。没有 api 上下文就没有 interface
        # 命名空间 —— 显式置空，与 `/template/try` 同口径（docstring 第 4 条）。
        return global_bucket, {}
    return (
        global_bucket,
        {
            name: coerce_var_value(value)
            for name, value, row_api_id in rows
            if row_api_id == api_id
        },
    )


async def load_global_vars(session, project_id: int) -> dict:
    """重载**项目级**变量（含刚写回的行），供模板 vars.global 上下文使用。

        走 `_load_bank_vars(..., api_id=None)` 而不是自己再写一遍 WHERE：谓词与
        coercion 只有一份实现，重载路径就不可能漏掉 `api_id IS NULL` 而把接口级行
        的来源改了」）。api_id=None 时下面前半个谓词即 `api_id IS NULL`，后半个
        （`api_id == None`）在 SQL 里同样退化成 `IS NULL`，等价。
    """
    global_bucket, _ = await load_bank_vars(session, project_id, None)
    return global_bucket
