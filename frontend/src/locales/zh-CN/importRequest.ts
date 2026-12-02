/**
 * 粘贴导入（utils/importRequest.ts）：格式标签与每条 warning / 错误。
 *
 * ⚠️ `warnDataFile` 里的 `@` 必须写成批注转义：vue-i18n 把裸 `@` 当 linked-message
 * 前缀，写了会直接抛 "Invalid linked format"，且是运行时才炸。
 */
export default {
  format: {
    curl: 'cURL',
    wget: 'wget',
    powershell: 'PowerShell',
    fetch: 'fetch',
    http: 'HTTP 报文',
    url: 'URL',
    json: 'JSON（仅 body）',
    unknown: '未识别',
  },
  warnHostDropped: '已去掉目标 host，仅保留 path（试一试固定打 Mock 端点）',
  warnQueryDecode: 'query 参数 {k} 解码失败，已按原文填入',
  warnHeaderSkipped: '请求头无法解析已跳过：{v}',
  warnDataFile: 'data 引用了本地文件（{\'@\'}...），已忽略，请手动填 body',
  warnUnknownOption: '未知选项已忽略：{v}',
  warnExtraArg: '多余参数已忽略：{v}',
  errNoUrl: '没找到 URL，请检查命令是否完整',
  warnPostFile: '--post-file 引用了本地文件，已忽略，请手动填 body',
  warnBodyFile: '--body-file 引用了本地文件，已忽略，请手动填 body',
  errNoUri: '没找到 -Uri，请检查命令是否完整',
  warnHeadersNotHash: '-Headers 不是哈希表写法，已忽略',
  errNoFetchUrl: '没找到 fetch 的 URL，请检查片段是否完整',
  warnHeadersEmpty: 'headers 对象解析为空，已忽略',
  warnStringifyArg: 'body 的 JSON.stringify 参数无法解析，已忽略',
  warnBodyKept: '{method} 一般不带 body，已保留，如不需要可手动清空',
  errBadRequestLine: '首行不是合法的请求行，请检查格式',
  hintUrlOnly: '纯 URL 只带入 path 与 query，method / headers / body 保持不变',
  hintJsonOnly: '纯 JSON 只填入 body，其余字段保持不变',
  errUnrecognized: '内容无法识别，请粘贴 curl / wget / PowerShell / fetch / HTTP 报文 / URL / JSON',
  needContent: '请先粘贴内容',
}
