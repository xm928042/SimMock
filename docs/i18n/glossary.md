# i18n 术语表

设计 §9 要求本文件存在，且 locale key 与用户手册共用同一套译名。
**它此前从未被创建** —— 2026-10-29 审计时才发现只有设计文档里的表格，
没有可执行文件，于是「接口 / Stub / Response Template」在英文目录里各译各的。

## 用法

- 改 `src/locales/en/*.ts` 或用户手册英文版时，下表左侧的中文概念必须用右侧英文。
- 拿不准时先 grep 本表关键词，看仓库里已有的写法，不要自创。
- 新增概念请先加进本表再写文案（否则下一个人又会自创一个译名）。

## 核心术语

| 中文 | English | 备注 |
|---|---|---|
| 项目 | Project | |
| 目录 | Directory | 不要用 Folder |
| 接口 | API | **不要用 endpoint 指「接口」**；endpoint 仅用于 AI 服务地址等真实 URL 概念 |
| Stub / 响应模板 | Stub / Response Template | 同一概念两种长度：列表标题等正式处用 Response Template，摘要行内用 Stub |
| 匹配条件 | Match Rule | |
| 模板 | Template | |
| 模板语法 | Template Syntax | |
| 内置函数 | Built-in Function | |
| 数据银行 | Data Bank | |
| 数据源 | Data Source | |
| 操作资产 | Operation Asset | |
| 变量 | Variable | |
| 接口变量 | Interface Variable | |
| 全局变量 | Global Variable | |
| 调用日志 | Call Log | |
| 调用统计 | Call Stats | |
| 审计日志 | Audit Log | |
| 变更历史 | Change History | |
| 项目负责人 | Owner | |
| 项目管理员 | Project Admin | |
| 平台管理员 | Platform Admin | |
| 成员 | Member | |
| 访客 | Viewer | |
| 路人 | Public Viewer | |
| 公开项目 | Public Project | |
| 试一试 | Try It | |
| 导入 / 导出 | Import / Export | |

## 已知的边界情况

- **`mock endpoint` 不是「接口」**：它指 mock 服务对外暴露的地址
  （如 `https://host/mock/abc123`），是域名词，保留 endpoint。
  判据：能否替换成 URL —— 能的就是地址，不能的就是接口。
- **`endpointUnavailable` 等错误码**指 AI 服务地址，同样保留 endpoint。
