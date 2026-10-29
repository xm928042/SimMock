/**
 * 错误与诊断：前端兜底文案。
 *
 * 先收「后端没起来 / 超时 / 空响应」这三类最常见、原先写死在 client.ts 的话；
 * 再把 422 明细映射（utils/errorText.ts）收进 `detail`。
 * 后端带来的 `message_key` 由 P3 补齐（设计 §6）。
 */
export default {
  network: {
    timeout: '请求超时，服务长时间没有响应，请稍后重试',
    unreachable: '无法连接服务器，请检查后端服务是否已启动',
  },
  request: {
    failed: '请求失败，请稍后再试',
  },
  /**
   * 后端 422（pydantic）明细 → 人话（utils/errorText.ts）。
   *
   * `withField` / `withBound` / `itemSep` / `moreItems` 是**拼接标点**，不是文案：
   * 英文要用半角冒号与空格（`Value must not be greater than: page_size (100)`），
   * 写死在代码里就会让英文界面出现全角「：」「（）」。
   */
  detail: {
    withField: '{head}：{field}',
    withBound: '{body}（{tail}）',
    itemSep: '；',
    moreItems: '（共 {n} 项）',

    outOfRange: '参数超出允许范围',
    le: '参数不能大于',
    ge: '参数不能小于',
    gt: '参数必须大于',
    lt: '参数必须小于',
    missing: '缺少必填参数',
    number: '参数需要填数字',
    integer: '参数需要填整数',
    text: '参数需要填文本',
    boolean: '参数只能填「true」或「false」',
    pattern: '参数格式不对',
    uuid: '参数不是合法的编号',
    url: '参数不是合法的链接',
    urlScheme: '链接协议不被允许',
    json: '请求内容不是合法的 JSON',
    datetime: '参数不是合法的时间',
    date: '参数不是合法的日期',
    tooShort: '参数太短',
    tooLong: '参数太长',
    atLeast: '参数至少要',
    atMost: '参数最多要',
    chars: '{n} 个字符',
    enumValue: '参数取值不在允许范围内',
    extra: '不支持的参数',
    extraBare: '请求里有多余的参数',
    invalid: '参数不合法',
    invalidAll: '请求参数不合法',
  },
}
