/**
 * Snippet menu (components/workbench/SnippetMenu.vue).
 *
 * Only the labels and descriptions are translated; the snippet bodies are code
 * examples and stay as authored (design §173).
 */
export default {
  tooltip: 'Snippets: insert a common template fragment at the cursor',
  insertSnippet: 'Insert snippet',

  list: {
    label: 'List of objects',
    description: 'repeat(...) loops N objects with id/name',
  },
  pagination: {
    label: 'Pagination wrapper',
    description: 'Unified code/data/page/total envelope',
  },
  branch: {
    label: 'Conditional branch',
    description: 'Branch on header.X-User-Role',
  },
  switch: {
    label: 'Multi-branch',
    description: 'Pick a branch by query.type',
  },
  set: {
    label: 'Local variables',
    description: '$set declaration, referenced by later fields',
  },
  echo: {
    label: 'Echo request',
    description: 'Reflect the request body into the response',
  },
  xmlResp: {
    label: 'XML response',
    description: 'Standard XML body with dynamic fields',
  },
  htmlPage: {
    label: 'HTML page',
    description: 'Minimal HTML page with a dynamic title',
  },
  error: {
    label: 'Error response',
    description: 'Standard error body',
  },
}
