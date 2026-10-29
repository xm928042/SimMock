/**
 * 试一试请求卡的 Headers 文本框解析错误（utils/tryRequestCard.ts）。
 *
 * ⚠️ 第二句里的示例对象必须转义花括号：裸 `{"Content-Type": …}` 会被当成
 * 占位符而抛 "Invalid token in placeholder"。
 */
export default {
  invalidJson: 'Headers 不是合法 JSON：{msg}',
  mustBeObject:
    "Headers 必须是 JSON 对象，例如 {'{'}\"Content-Type\": \"application/json\"{'}'}",
}
