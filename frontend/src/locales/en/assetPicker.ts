/**
 * Asset picker dialog (components/workbench/AssetPicker.vue).
 *
 * Column names, kinds and placeholders reuse the `assets` catalog (same words in
 * the same domain); only dialog-specific copy lives here.
 *
 * `hintPrefix` / `hintSuffix` carry no surrounding spaces: the gap comes from the
 * literal space text nodes beside the mustaches in the template, and writing it in
 * both places would double it. (We once believed vue-i18n trims message edges;
 * a probe measured that it does **not** — `'x; '` renders as `"x; "`.)
 */
export default {
  title: 'Choose an asset',
  total: '{n} in total',
  hintPrefix: 'Inserts',
  hintSuffix: 'into the response template; the body stays editable',
}
