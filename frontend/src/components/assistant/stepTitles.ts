/**
 * 步骤展示名解析（计划步骤与依赖行同一口径）。
 *
 * step_key / tool_name。审批卡里所有"提到某一步"的地方都必须走这里，
 * 否则会把 make_project 这类内部标识直接展示给普通用户。
 */
export interface PlanStepLike {
  step_id?: string
  tool?: string
  title?: string
  preview?: string
  rationale?: string
  input?: unknown
  depends_on?: string[]
}

export interface StepLike {
  step_key: string
  tool_name?: string
  depends_on?: string[]
}

/** plan 不可信（列表接口会隐藏、旧任务可能为 null），统一取安全数组。 */
export function planStepsOf(plan: unknown): PlanStepLike[] {
  const steps = (plan as { steps?: unknown } | null | undefined)?.steps
  if (!Array.isArray(steps)) return []
  return steps.filter(
    (item): item is PlanStepLike => typeof item === 'object' && item !== null,
  )
}

/** 步骤标题：plan title 优先，缺 plan 回落 tool_name，再回落 step_key。 */
export function stepTitleOf(step: StepLike, plan: unknown): string {
  const found = planStepsOf(plan).find((s) => s.step_id === step.step_key)
  return found?.title || step.tool_name || step.step_key
}

/** 依赖行的展示名：与步骤标题同一解析口径，绝不直接暴露 step_key。
 *  依赖步骤不在 steps 列表（旧任务/截断）时仍先查 plan，最后才回落 key。 */
export function dependencyTitlesOf(
  step: StepLike,
  steps: StepLike[],
  plan: unknown,
): string[] {
  return (step.depends_on ?? []).map((key) => {
    const target = steps.find((item) => item.step_key === key)
    if (target) return stepTitleOf(target, plan)
    const found = planStepsOf(plan).find((item) => item.step_id === key)
    return found?.title || key
  })
}
