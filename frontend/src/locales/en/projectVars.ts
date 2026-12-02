/**
 * Global variables page: query bar, batch action bar, variables table,
 * the selected-rows dialog and the create/edit dialog.
 */
export default {
  // ---- Page head / query bar ----
  pageTitle: 'Global variables',
  fieldVarName: 'Variable',
  searchVarPH: 'Search variable name',
  fieldSource: 'Source',
  sourceAll: 'All',
  reset: 'Reset',

  // ---- Action bar ----
  countTotal: '{n} in total',
  selectedCount: 'Selected {n} rows',
  clear: 'Clear',
  deleteSelected: 'Delete selected',
  newVar: 'New variable',

  // ---- Table ----
  colVarName: 'Variable',
  colValue: 'Value',
  colSource: 'Source',
  colUpdatedAt: 'Updated',
  colActions: 'Actions',
  cellClickExpand: 'Click to view enlarged',
  readonly: 'Read-only',

  // ---- Selected dialog ----
  selectedTitle: 'Selected variables',
  emptySelected: 'Nothing selected yet',
  remove: 'Remove',
  close: 'Close',

  // ---- Edit dialog ----
  dlgEdit: 'Edit variable',
  dlgNew: 'New variable',
  namePH: 'Start with a letter; letters, digits and underscores only',
  colNotes: 'Notes',
  readonlySuffix: ' (read-only)',

  // ---- Script messages ----
  expandTitle: 'Variable value: {name}',
  expandNotesTitle: 'Notes: {name}',
  nameRequired: 'Enter a variable name',
  saved: 'Variable saved',
  deleteConfirm: 'Delete variable “{name}”? Template references will no longer resolve.',
  deleteConfirmTitle: 'Confirm Delete',
  deleted: 'Deleted',
  batchConfirm: 'Delete the selected {n} variables? Template references to them will no longer resolve.',
  batchConfirmTitle: 'Confirm Batch Delete',
  batchDeleted: '{n} variables deleted',
  batchNoneDeleted: 'Nothing was deleted: {list}',
  batchPartial: 'Deleted {del}, {fail} failed: {list}',
}
