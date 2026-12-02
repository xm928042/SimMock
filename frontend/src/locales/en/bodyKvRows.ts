/**
 * Body / query key-value row editor (components/workbench/BodyKvRows.vue).
 *
 * `n` is the 1-based row number; screen-reader users cannot see the visual row,
 * so "row {n}" must stay in every label.
 */
export default {
  type: 'Type',
  enableRow: 'Enable row {n}',
  keyAria: 'Row {n} field name',
  typeAria: 'Row {n} type',
  valueAria: 'Row {n} field value',
  deleteAria: 'Delete row {n}',

  typeText: 'Text',
  typeFile: 'File',
  replaceFile: 'Replace',
  pickFile: 'Choose file',

  addField: 'Add field',
  addParam: 'Add parameter',

  urlAssetRejected:
    '{name} is an external link; it stores no file content and cannot be used as a request body',
}
