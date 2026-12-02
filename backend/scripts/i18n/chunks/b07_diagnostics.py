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
    # 响应格式不是 JSON 却写了 JSON 指令（2026-11-03）。同一句中文在 template /
    # validate 两个命名空间各挂一个键（build_map 对 diag 命名空间开白）；
    # 两处调用点的 message 必须保持**字面量**，否则 diagnostics.py 判成 dynamic。
    ("当前响应格式不是 JSON：JSON 指令（$if / $switch / $set / $raw）"
     "不会被解析，会原样输出。请把响应格式改回 JSON，或改用 "
     "${条件 ? A : B} 表达式。",
     "errors.template.directives_require_json_format",
     "The response format is not JSON: JSON directives ($if / $switch / $set / $raw) "
     "are not interpreted and will be emitted as-is. Switch the response format back "
     "to JSON, or use a ${condition ? A : B} expression instead."),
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
    ("当前响应格式不是 JSON：JSON 指令（$if / $switch / $set / $raw）"
     "不会被解析，会原样输出。请把响应格式改回 JSON，或改用 "
     "${条件 ? A : B} 表达式。",
     "errors.validate.directives_require_json_format",
     "The response format is not JSON: JSON directives ($if / $switch / $set / $raw) "
     "are not interpreted and will be emitted as-is. Switch the response format back "
     "to JSON, or use a ${condition ? A : B} expression instead."),
    # ---- JSON 解析细分（2026-10-30 i18n，见 app/template/errors.py 的 _JSON_ERR_CN）----
    # 这 9 条原来共用 `json_parse_error` 一个 code，前端无法翻译（用户实测：
    # 英文界面下「缺少有效的 JSON 值（可能多了逗号…）」原样显示）。
    # 后端现在按 Python json.JSONDecodeError.msg 给细分 code `json_<细分>`，
    # 中文 message 与这里逐字一致（chunk 按中文模板建键，不一致会建不上）。
    ("缺少有效的 JSON 值（可能多了逗号、漏写内容或写了非法字符）",
     "errors.validate.json_expecting_value",
     "No valid JSON value here (an extra comma, missing content, or an illegal character)"),
    ("属性名必须用双引号包裹", "errors.validate.json_property_name_unquoted",
     "Property names must be wrapped in double quotes"),
    ("缺少逗号分隔符", "errors.validate.json_missing_comma",
     "Missing a comma separator"),
    ("缺少冒号", "errors.validate.json_missing_colon",
     "Missing a colon"),
    ("JSON 结束后还有多余内容", "errors.validate.json_extra_data",
     "Extra content after the end of the JSON"),
    ("字符串未闭合", "errors.validate.json_unterminated_string",
     "Unterminated string"),
    ("字符串中含有非法控制字符", "errors.validate.json_invalid_control_char",
     "The string contains an illegal control character"),
    ("非法的转义字符", "errors.validate.json_invalid_escape",
     "Illegal escape character"),
    ("无法解析为 JSON 对象", "errors.validate.json_not_json_object",
     "Cannot be parsed as a JSON object"),
    # 对象/数组两种尾随逗号共用一条中文与一个 code：对用户是同一件事
    #（"最后一项后面多了一个逗号"），分成两条会让 build_map 按重复键报错，
    # 而报错是对的 —— 同一句中文挂两个键，apply 时挑哪个都是偶然。
    ("最后一项后面多了一个逗号", "errors.validate.json_trailing_comma",
     "There is an extra comma after the last item"),
    # ---- 同一批 JSON 错误在**渲染**路径（template 命名空间）----
    # ★ 2026-10-30 用户实测第二轮：只在 validate 下建键不够。
    #   `app/template/json_ast.py` 抛 TemplateRenderError 时用的是同一个细分
    #   code，前端 `templateErrorText` 查的是 `errors.template.<code>` ——
    #   那个键不存在，于是英文界面下预览区仍显示
    #   「第 2 行第 9 列：缺少有效的 JSON 值（…）」整句中文。
    #   注意：渲染路径的 message **带「第 N 行第 M 列：」前缀**，所以中文模板
    #   与 validate 侧不同（不含前缀），键也不同 —— build_map 允许同一句中文
    #   挂两个 diag 键，但不允许同一键两种译文，这里两者都满足。
    ("缺少有效的 JSON 值（可能多了逗号、漏写内容或写了非法字符）", "errors.template.json_expecting_value",
     "No valid JSON value here (an extra comma, missing content, or an illegal character)"),
    ("属性名必须用双引号包裹", "errors.template.json_property_name_unquoted",
     "Property names must be wrapped in double quotes"),
    ("缺少逗号分隔符", "errors.template.json_missing_comma",
     "Missing a comma separator"),
    ("缺少冒号", "errors.template.json_missing_colon",
     "Missing a colon"),
    ("JSON 结束后还有多余内容", "errors.template.json_extra_data",
     "Extra content after the end of the JSON"),
    ("字符串未闭合", "errors.template.json_unterminated_string",
     "Unterminated string"),
    ("字符串中含有非法控制字符", "errors.template.json_invalid_control_char",
     "The string contains an illegal control character"),
    ("非法的转义字符", "errors.template.json_invalid_escape",
     "Illegal escape character"),
    ("无法解析为 JSON 对象", "errors.template.json_not_json_object",
     "Cannot be parsed as a JSON object"),
    ("最后一项后面多了一个逗号", "errors.template.json_trailing_comma",
     "There is an extra comma after the last item"),
    # ---- AI Assistant V2 plan validation ----
    ("计划没有可执行步骤或待回答的必填问题。", "errors.validate.empty_plan",
     "The plan has no executable steps or unanswered required clarifications."),
    ("澄清字段未在目标工具的输入结构中定义。", "errors.validate.invalid_clarification_field",
     "The clarification field is not declared in the target tool input schema."),
    ("任务计划在审查前发生了无效修改。", "errors.validate.invalid_plan_state",
     "The task plan was modified invalidly before review."),
    ("计划中有尚未回答的必填问题。", "errors.validate.required_clarification",
     "The plan contains an unanswered required clarification."),
    ("计划引用了未注册的工具。", "errors.validate.unknown_tool",
     "The plan references an unregistered tool."),
    ("工具已注册，但尚未启用可用的执行器。", "errors.validate.tool_not_ready",
     "The tool is registered, but its executor is not enabled."),
    ("步骤输出引用必须位于声明为 StepOutputReference 类型的字段中。",
     "errors.validate.untyped_step_output_reference",
     "Step-output references must use a field typed as StepOutputReference."),
    ("步骤缺少必填输入字段。", "errors.validate.missing_input",
     "A required tool input is missing."),
    ("工具输入不符合声明的参数结构。", "errors.validate.invalid_input",
     "The tool input does not match its declared schema."),
    ("步骤输出引用的目标步骤不存在。", "errors.validate.step_ref_target_missing",
     "The step-output reference points to a step that does not exist."),
    ("步骤输出引用指向目标步骤不会产生的字段。", "errors.validate.step_ref_field_missing",
     "The step-output reference points to a field the target step does not produce."),
    ("上游 id 为字面量时，正文不能包含步骤输出占位符。",
     "errors.validate.literal_upstream_with_step_marker",
     "When the upstream id is a literal, the body must not contain step-output placeholders."),
    ("重排需要更多信息，请补充说明后重试。", "errors.validate.replan_needs_input",
     "Replanning needs more information; add details and try again."),
    ("该步骤不能使用预填（prefill）模式。", "errors.validate.prefill_not_allowed",
     "This step cannot use prefill mode."),

]
