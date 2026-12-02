"""P3 错误键批次 8：AI 助手 V2 工作流（任务/步骤/会话）的用户可见拒绝文案。

这些文案都是 V2 合并时新增的 400/403/404 响应，用户会在面板里直接看到；
没有键时英文界面会掉回中文 message（见 test_error_key_ratchet）。
"""

ENTRIES = [
    # ---- 任务规划与计划 ----
    ("AI 任务规划失败，请调整描述后重试", "errors.ai.workflowPlanningFailed",
     "AI task planning failed. Adjust the description and try again"),
    ("任务计划格式无效", "errors.ai.workflowPlanInvalid",
     "The task plan format is invalid"),
    ("任务计划无法保存，请检查步骤和输入", "errors.ai.workflowPlanUnsavable",
     "The task plan could not be saved; check the steps and inputs"),
    ("任务计划已被其他操作修改，请刷新后重试", "errors.ai.workflowRevisionConflict",
     "The task plan was changed by another action; refresh and try again"),

    # ---- 任务与步骤查找 ----
    ("任务不存在", "errors.ai.workflowTaskNotFound",
     "The task does not exist"),
    ("任务会话不存在", "errors.ai.workflowConversationNotFound",
     "The task conversation does not exist"),
    ("任务步骤不存在", "errors.ai.workflowStepNotFound",
     "The task step does not exist"),

    # ---- 任务状态机 ----
    ("任务当前无法执行", "errors.ai.workflowTaskNotExecutable",
     "The task cannot be executed right now"),
    ("当前任务无法取消", "errors.ai.workflowCannotCancel",
     "The task cannot be cancelled right now"),
    ("当前任务无法暂停", "errors.ai.workflowCannotPause",
     "The task cannot be paused right now"),
    ("当前任务无法恢复", "errors.ai.workflowCannotResume",
     "The task cannot be resumed right now"),
    ("任务当前无法补充信息", "errors.ai.workflowCannotSupplement",
     "The task cannot accept more information right now"),
    ("当前步骤无法重试", "errors.ai.workflowCannotRetryStep",
     "The current step cannot be retried"),
    ("驳回失败，请检查说明后重试", "errors.ai.workflowRejectFailed",
     "The rejection could not be processed; check the note and try again"),
    ("重新规划失败，请稍后重试", "errors.ai.workflowReplanFailed",
     "Replanning failed. Try again later"),
    ("确认新计划失败，请刷新后重试", "errors.ai.workflowReplanConfirmFailed",
     "The new plan could not be confirmed; refresh and try again"),
    ("放弃新计划失败，请刷新后重试", "errors.ai.workflowReplanRejectFailed",
     "The new plan could not be discarded; refresh and try again"),

    # ---- 步骤审批与授权 ----
    ("任务步骤审批失败", "errors.ai.workflowStepApprovalFailed",
     "The task step could not be approved"),
    ("步骤输入无法保存，请检查填写内容", "errors.ai.workflowStepInputUnsavable",
     "The step input could not be saved; check the values you entered"),
    ("该步骤不需要能力授权", "errors.ai.stepNeedsNoGrant",
     "This step does not require a capability grant"),
    ("无权授权该项目的 AI 操作", "errors.ai.cannotGrantProjectAi",
     "You are not allowed to grant AI permissions for this project"),
    ("无权访问指定项目", "errors.ai.noProjectAccess",
     "You do not have access to the specified project"),

    # ---- 配置与会话 ----
    ("所选 AI 配置已不可用，请重新选择", "errors.ai.selectedConfigUnavailable",
     "The selected AI configuration is no longer available; choose another one"),
    ("该 AI 配置未开放个人使用", "errors.ai.configPersonalUseDisabled",
     "This AI configuration is not available for personal use"),
    ("请先配置可用的 AI 模型", "errors.ai.noModelConfigured",
     "Configure an available AI model first"),
    ("补充信息无效，请检查必填项和输入格式：{}", "errors.ai.invalidSupplementInput",
     "The supplementary information is invalid; check required fields and input formats: {p1}"),
    ("补充信息无效，请检查必填项和输入格式", "errors.ai.invalidSupplementInputGeneric",
     "The supplementary information is invalid; check required fields and input formats"),
    ("请至少填写一项补充信息", "errors.ai.clarificationEmptyAnswer",
     "Fill in at least one piece of supplementary information"),
    ("请先填写{}，再填写{}", "errors.ai.clarificationDependencyMissing",
     "Fill in {p1_en} before {p2_en}"),
    ("会话标题不能为空", "errors.ai.conversationTitleRequired",
     "The conversation title cannot be empty"),
]
