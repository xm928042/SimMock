/**
 * Snippet menu (components/workbench/SnippetMenu.vue).
 *
 * Only labels and descriptions live here; snippet bodies cannot (vue-i18n would
 * parse JSON `{}` as interpolation). Human-readable payload copy (error text,
 * HTML page words) follows the UI language via an optional `snippetEn` field in
 * the .vue — the selection logic is `utils/snippetBody.ts` (2026-10-30: the old
 * "never translate bodies" rule was overturned by an English-UI screenshot).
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
