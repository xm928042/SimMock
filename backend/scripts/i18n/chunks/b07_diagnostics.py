"""P3 诊断键：TemplateRenderError / ValidateIssue 的机器码。

只收**文案唯一**的码（`scripts/i18n/diagnostics.py` 判定 stable）：
同一个 code 有多种文案时按键翻译会丢掉本次的数字/成员名，那类一律回退中文
`message`（设计 §6.2）。前端按 `errors.template.<code>` / `errors.validate.<code>` 查。
"""

ENTRIES = [
    # ---- TemplateRenderError ----
    ("${repeat(...)} 后面必须跟至少一个模板元素", "errors.template.repeat_missing_template",
     "A ${repeat(...)} must be followed by at least one template element"),
    ("$set 的值必须是对象（变量名→表达式映射）", "errors.template.set_invalid",
     "The value of $set must be an object (variable name → expression)"),
    ("$switch 必须是数组", "errors.template.switch_invalid",
     "$switch must be an array"),
    ("模板里有过多未闭合的 `${`（重扫预算耗尽），已中止渲染 —— 继续扫描会把服务拖死。请先修掉这些未闭合的 `${`。",
     "errors.template.template_too_complex",
     "The template has too many unclosed `${` (the rescan budget was exhausted), so rendering "
     "was stopped — scanning on would drag the service down. Fix those unclosed `${` first."),

    # ---- ValidateIssue ----
    ("`$if` 的值是**字面量**（不是表达式字符串）：引擎按真值处理（`1`/`true` 为真，`0`/`null`/`[]` 为假）。要写条件请用字符串，如 `\"request.json.vip == true\"`",
     "errors.validate.if_literal_value",
     "The value of `$if` is a **literal** (not an expression string), so the engine treats it as "
     "a truth value (`1`/`true` are true; `0`/`null`/`[]` are false). Write the condition as a "
     "string instead, e.g. `\"request.json.vip == true\"`"),
    ("模板 JSON 嵌套过深，解析超出递归上限；请减少嵌套层数。", "errors.validate.json_too_deep",
     "The template JSON is nested too deeply and exceeds the recursion limit; reduce the nesting "
     "depth."),
    ("$repeat 不能作为对象 key 使用；请改写为数组首元素 \"${repeat(...)}\"",
     "errors.validate.repeat_misplaced",
     "$repeat cannot be used as an object key; rewrite it as the first array element "
     "\"${repeat(...)}\""),
    ("${repeat(...)} 后面必须跟至少一个模板元素", "errors.validate.repeat_missing_template",
     "A ${repeat(...)} must be followed by at least one template element"),
    ("`$switch` 的分支里写 `$set` 不会生效（分支对象不参与局部变量声明，与排在第几个键无关）：要声明变量请写进分支的 `$then` 里",
     "errors.validate.set_in_switch_branch",
     "`$set` inside a `$switch` branch has no effect (branch objects take no part in local "
     "variable declarations, regardless of key order): declare variables inside the branch's "
     "`$then`"),
    ("$set 的值必须是对象", "errors.validate.set_must_be_dict",
     "The value of $set must be an object"),
    ("$switch 的每个分支必须是 {\"$if\": 条件, \"$then\": 结果} 或 {\"$else\": 结果}",
     "errors.validate.switch_branch_shape",
     "Each `$switch` branch must be {\"$if\": condition, \"$then\": result} or "
     "{\"$else\": result}"),
    ("$switch 的值必须是数组", "errors.validate.switch_must_be_list",
     "The value of $switch must be an array"),
    ("模板里有过多未闭合的 `${`（重扫预算耗尽），静态校验已中止；请先修掉这些未闭合的 `${` 再校验。",
     "errors.validate.template_scan_truncated",
     "The template has too many unclosed `${` (the rescan budget was exhausted), so static "
     "validation stopped; fix those unclosed `${` and validate again."),
]
