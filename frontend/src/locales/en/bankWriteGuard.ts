/**
 * Write-gate copy for bank operations (utils/bankWriteGuard.ts).
 */
export default {
  unknownTable: 'unknown table',
  jsonParseFailed: 'Could not parse the JSON: {msg}',
  ctxMustBeObject:
    "The request context must be a JSON object, e.g. {'{'} \"query\": {'{'} \"id\": 1{'}'}{'}'}",

  ctxPrompt:
    'The SQL contains :request.* bind placeholders. A test run has no real request, so paste a request context (JSON); the shape is below — edit it to your real inputs; leave it empty to provide no context:\n{sample}',
  ctxPromptTitle: 'Request context',
  ctxPromptConfirm: 'Use these parameters',
  cancel: 'Cancel',

  countUnavailable: 'Unknown (this statement does not support a row-count preview, e.g. INSERT)',
  countRows: '{count} row(s)',
  countByParam: ' (previewed with your parameters)',

  confirmText: 'This operation writes to table {table}, affecting about {count}{noWhere}. Run it?',
  noWhere: ' (no WHERE clause)',
  confirmTitle: 'Confirm Write',
  confirmOk: 'Run it',
}
