/**
 * 可拾取正文框（PickableBodyBox）：note 条的推导状态、模式切换，以及各种
 * 「为什么这次推导给不出正则」的说明。这些文案是最后的失败兜底 —— 一条都不许静默。
 */
export default {
  // ---- note 条 ----
  docTarget: '作用对象：整段规范正文',
  selectedLabel: '选中',
  prefixLabel: '前缀',
  none: '（无）',
  modeLabel: '模式',
  shape: '容错',
  shapeTip: '容错：把连续的同类字符整段包进来，用字符类匹配。token 内容每次变（JWT、时间戳）时用它',
  literal: '精确',
  literalTip: '精确：组内逐字锁死你框的那段。值固定时用它；连写无分隔符的数据（如 AV123IBV123I）也只能用它',
  derivedRegex: '推导正则',
  guess: '猜的',
  guessTip: '框选推出的正则可能猜错：同一段文字在结果里出现多次时无法区分',
  testFirst: '先测这条正则，通过后才能应用',
  test: '测试',
  apply: '应用',
  wholeValue: '用整值',
  empty: '（空）',

  // ---- 推导失败：原因 + 下一步 ----
  failNext: '；可改为框住整个值，或直接点该值整值回填',
  lineNotSource: '这一行是原文展示，坐标系对不上原正文，无法推导',
  displayMismatch: '选中的是重排后的展示文本，与原文不一致，无法推导',
  emptySelection: '选段为空，无法推导',
  notString: '该值不是字符串，无法按子串推导（数字/布尔/null 没有可抠的子串）',
  renderedMismatch: '该值的展示文本与原值不一致，无法推导',
  invalidJsonFragment: '选段从开引号起或切在引号/转义中间，不是合法的 JSON 片段，无法推导',
  escapeBoundary: '选段切在转义中间，无法换算回原值',
  decodeMismatch: '选段与原值对不上，无法推导',
  truncatedDragOff: '正文已截断，拖选推导已禁用（只填正则模式同样禁：拿截断视图推导，匹配的是全文）',
  docNotJson: '这段正文不是 JSON，跨行推导只支持 JSON 预览；可在变量行手写正则',
  docNoTree: '这段正文没有按结构渲染，无法按行推导；可在变量行手写正则',
  selectionOutside: '选区边界不在预览正文里（多半选到了行号列或盒外），无法推导',
  collapsedNode: '选区不在规范正文里（多半跨过了收起的节点），无法推导；请先展开再框选',
  regexSynthFailed: '选段无法合成正则',
  boundaryOutsideValue: '选区边界不在这个值内部，无法推导',
  emptyRange: '选区是空的（起点落在终点之后），无法推导',
  deriveFailed: '推导失败（选段与原值对不上），未生成正则；可改为框住整个值，或直接点该值整值回填',
  modeDeriveFailed: '这个选段在「{mode}」模式下推不出正则；可改为框住整个值，或直接点该值整值回填',
  modeSwitched: '模式已切换，请重新测试这条正则',

  // ---- 后端上限 ----
  valueTooLong: '所选值 {len} 字符，超出后端正则捕获上限（{max}）',
  regexTooLong: '推导的正则 {len} 字符，超出后端上限（{max}）',

  // ---- 测试闸门 ----
  noTestChannel: '这个预览没有可用的测试通道，正则只能手写',
  testOk: '测试通过',
  testFail: '测试没有通过',
  testError: '测试没跑成，请重试',
  staleSelection: '这个选段已经推不出正则了（多半是底下的预览变了）；请重新框选或手写正则',
  gateClosed: '这条正则还没测过（或没命中），先点「测试」通过后再应用',
  cutSuffix: '…（共 {n} 字符）',

  // ---- 提示条（hintText）----
  emptyBody: '正文为空，无法按值回填；可在变量行手写正则',
  notJsonBody: '此响应不是 JSON，无法按值回填；可在变量行手写正则',
  xmlBody: '正文是 XML/HTML，不支持按值回填；可在变量行手写正则',
  noLeaf: '此响应里没有可拾取的值（空结构或全部收起）；可展开后再点值，或在变量行手写正则',
  docTruncated: '本行只填正则：正文已截断，拖选推导已禁用',
  docHint: '本行只填正则：拖选（可跨行、跨节点）推导出正则，跑在整段规范正文上；点值仍然回填路径',
  clickBackfill: '点击回填：{path}',
  clickBackfillTruncated: '（正文已截断，拖选已禁用）',
  dragOff: '正文已截断，拖选推导已禁用',
}
