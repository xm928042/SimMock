/**
 * Asset picker dialog (components/workbench/AssetPicker.vue).
 *
 * Column names, kinds and placeholders reuse the `assets` catalog (same words in
 * the same domain); only dialog-specific copy lives here.
 *
 * `hintPrefix` / `hintSuffix` carry no surrounding spaces: vue-i18n trims message
 * edges, so a leading space would vanish and the words would run together. The
 * gap comes from the literal space text nodes beside the mustaches in the template.
 */
export default {
  title: 'Choose an asset',
  total: '{n} in total',
  hintPrefix: 'Inserts',
  hintSuffix: 'into the response template; the body stays editable',
}
