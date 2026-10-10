<!--
  常用模板片段下拉菜单。

  设计：
  - 一组手工挑选的"高频"模板段（分页、循环、分支、随机对象等），
    点中后通过 @insert 抛回父组件（ExampleEditor 调 editorRef.insert）
    把片段写到光标位置。
  - 全部用中文标签 + 短描述；snippet 本身保持 ASCII 标点，避免 JSON
    里出现中文引号导致解析失败。
  - 这里**不**走后端：片段是 UI 资产，纯前端常量；用户不需要登录
    也能浏览。
-->
<template>
  <el-dropdown trigger="click" @command="onPick">
    <el-button size="small">
      <el-icon><document-add /></el-icon>
      <span class="snip-label">片段</span>
    </el-button>
    <template #dropdown>
      <el-dropdown-menu>
        <el-dropdown-item
          v-for="s in SNIPPETS"
          :key="s.key"
          :command="s.key"
        >
          <div class="snip-row">
            <span class="snip-name">{{ s.label }}</span>
            <span class="snip-desc">{{ s.description }}</span>
          </div>
        </el-dropdown-item>
      </el-dropdown-menu>
    </template>
  </el-dropdown>
</template>

<script setup lang="ts">
import { DocumentAdd } from '@element-plus/icons-vue'

interface Snippet {
  key: string
  label: string
  description: string
  snippet: string
}

/**
 * 片段集合。新增片段时把高频场景放前面；keep simple JSON，
 * 用户拿到后再按自己接口字段调整。
 */
const SNIPPETS: Snippet[] = [
  {
    key: 'list',
    label: '列表对象',
    description: '$repeat 循环 N 条带 id/name 的对象',
    snippet:
      `{\n` +
      `  "code": 0,\n` +
      `  "data": [\n` +
      `    "\${repeat(random_int(3, 5))}",\n` +
      `    {\n` +
      `      "id": "\${uuid_v4()}",\n` +
      `      "name": "\${faker.name()}",\n` +
      `      "created_at": "\${now_iso()}",\n` +
      `      "index": "\${index}"\n` +
      `    }\n` +
      `  ]\n` +
      `}`,
  },
  {
    key: 'pagination',
    label: '分页结构',
    description: '统一 code/data/page/total 包装',
    snippet:
      `{\n` +
      `  "code": 0,\n` +
      `  "msg": "ok",\n` +
      `  "page": \${request.query.page | default(1) | int},\n` +
      `  "page_size": \${request.query.size | default(10) | int},\n` +
      `  "total": \${random_int(50, 200)},\n` +
      `  "data": [\n` +
      `    "\${repeat(request.query.size | default(10) | int)}",\n` +
      `    { "id": "\${uuid_v4()}", "name": "\${faker.name()}" }\n` +
      `  ]\n` +
      `}`,
  },
  {
    key: 'branch',
    label: '条件分支',
    description: '按 header.X-User-Role 分支返回',
    snippet:
      `{\n` +
      `  "$if": "request.headers['X-User-Role'] == 'admin'",\n` +
      `  "$then": { "code": 0, "data": "admin payload" },\n` +
      `  "$else": { "code": 403, "msg": "forbidden" }\n` +
      `}`,
  },
  {
    key: 'switch',
    label: '多分支',
    description: '按 query.type 选择分支',
    snippet:
      `{\n` +
      `  "$switch": "request.query.type",\n` +
      `  "branches": {\n` +
      `    "a": { "kind": "alpha" },\n` +
      `    "b": { "kind": "beta" },\n` +
      `    "$default": { "kind": "unknown" }\n` +
      `  }\n` +
      `}`,
  },
  {
    key: 'set',
    label: '局部变量',
    description: '$set 声明，后续字段引用',
    snippet:
      `{\n` +
      `  "$set": { "uid": "\${uuid_v4()}", "ts": "\${now_ms()}" },\n` +
      `  "user_id": "\${uid}",\n` +
      `  "timestamp": "\${ts}"\n` +
      `}`,
  },
  {
    key: 'echo',
    label: '原样回显',
    description: '把请求 body 反射回响应',
    snippet:
      `{\n` +
      `  "code": 0,\n` +
      `  "received": "\${request.body}",\n` +
      `  "from_ip": "\${request.client_ip}"\n` +
      `}`,
  },
  {
    key: 'xml_resp',
    label: 'XML 响应',
    description: '标准 XML 体，带动态字段',
    snippet:
      `<response>\n` +
      `  <code>0</code>\n` +
      `  <msg>ok</msg>\n` +
      `  <data>\n` +
      `    <id>\${uuid_v4()}</id>\n` +
      `    <name>\${faker.name()}</name>\n` +
      `    <created_at>\${now_iso()}</created_at>\n` +
      `  </data>\n` +
      `</response>`,
  },
  {
    key: 'html_page',
    label: 'HTML 页面',
    description: '最小可用 HTML 页，带动态标题',
    snippet:
      `<!DOCTYPE html>\n` +
      `<html lang="zh-CN">\n` +
      `<head>\n` +
      `  <meta charset="UTF-8" />\n` +
      `  <title>\${faker.name()} 的主页</title>\n` +
      `  <style>body{font-family:sans-serif;padding:24px}h1{color:#333}</style>\n` +
      `</head>\n` +
      `<body>\n` +
      `  <h1>Hello, \${faker.name()}!</h1>\n` +
      `  <p>当前时间：\${now_iso()}</p>\n` +
      `  <p>追踪 ID：\${uuid_short()}</p>\n` +
      `</body>\n` +
      `</html>`,
  },
  {
    key: 'error',
    label: '错误响应',
    description: '标准错误体',
    snippet:
      `{\n` +
      `  "code": 400,\n` +
      `  "error": "bad_request",\n` +
      `  "message": "缺少必填参数",\n` +
      `  "trace_id": "\${uuid_short()}"\n` +
      `}`,
  },
]

const emit = defineEmits<{ (e: 'insert', snippet: string): void }>()

function onPick(key: string) {
  const s = SNIPPETS.find((x) => x.key === key)
  if (s) emit('insert', s.snippet)
}
</script>

<style scoped>
.snip-label { margin-left: 4px; }
.snip-row {
  display: flex;
  align-items: baseline;
  gap: 10px;
  min-width: 220px;
}
.snip-name { font-weight: 600; color: #303133; }
.snip-desc { color: #909399; font-size: 12px; }
</style>
