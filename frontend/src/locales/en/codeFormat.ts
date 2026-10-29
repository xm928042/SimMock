/**
 * Code formatting (utils/codeFormat.ts): three result messages only.
 *
 * `done` is shared by seven branches — the user's action is "format", so success has
 * exactly one wording.
 */
export default {
  empty: 'Nothing to format',
  done: 'Formatted',
  failed: 'Formatting failed: {msg}',
}
