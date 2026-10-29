/**
 * 错误与诊断：前端兜底文案。
 *
 * 后端带来的 `message_key` 由 P3 补齐（设计 §6）；本文件先收
 * 「后端没起来 / 超时 / 空响应」这三类最常见、原先写死在 client.ts 的话。
 */
export default {
  network: {
    timeout: '请求超时，服务长时间没有响应，请稍后重试',
    unreachable: '无法连接服务器，请检查后端服务是否已启动',
  },
  request: {
    failed: '请求失败，请稍后再试',
  },
}
