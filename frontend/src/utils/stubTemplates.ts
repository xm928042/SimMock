/**
 * 新建响应模板的三选一示例载荷（REQ-006：空 JSON / 列表分页 / 错误体）。
 *
 * 为什么有英文版：正文是**仿后端响应体的示例数据**（不是界面文案），但语言
 * 要跟界面走 —— 英文界面点「Error body」得到 `"message": "参数错误"`，用户
 * 会以为英文没生效（2026-10-30 用户实测截图）。设计 §173「代码示例不翻译」
 * 的本意是别把 JSON 键名/占位符翻掉，不是让示例值永远说中文。
 *
 * 为什么不进 locale 目录：vue-i18n 的 message 语法会把 JSON 的 `{` 当插值
 * 解析（`{"code": 0}` 会被当成占位符），整段正文放目录必须逐字符转义，
 * 维护成本远高于两个常量。中文界面仍是中文示例，两种语言并排维护。
 *
 * 抽成纯函数（而不是留在 .vue 里）：守卫 `scripts/sample-payload-i18n.test.mts`
 * 直接 import 本函数真跑，钉住「英文三件套都不含中文」与「输出总是合法 JSON」。
 */
export interface StubTemplate {
  status_code: number
  body: string
}

export type StubTemplateKind = 'blank' | 'page' | 'error'

export function stubTemplates(isEn: boolean): Record<StubTemplateKind, StubTemplate> {
  return {
    blank: { status_code: 200, body: '{\n  "ok": true\n}' },
    page: {
      status_code: 200,
      body:
        '{\n  "code": 0,\n  "message": "ok",\n  "data": {\n    "list": [],\n' +
        '    "total": 0,\n    "page": 1,\n    "page_size": 20\n  }\n}',
    },
    error: {
      status_code: 400,
      body: isEn
        ? '{\n  "code": 40001,\n  "message": "Invalid parameters"\n}'
        : '{\n  "code": 40001,\n  "message": "参数错误"\n}',
    },
  }
}
