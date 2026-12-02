/**
 * Response structure tree (components/common/JsonTreeView.vue).
 *
 * `truncatedDepth` renders inside a code-style summary (`// …`), so the English
 * stays a lowercase fragment.
 */
export default {
  expandAll: 'Expand all',
  collapseAll: 'Collapse all',
  expand: 'Expand',
  collapse: 'Collapse',

  expandTipItems: 'Click to expand ({n} items)',
  expandTipChildren: 'Click to expand ({n} children)',
  truncatedDepth: 'deeper levels truncated',

  noteTooLargeSlice: 'Content too large (over 1 MB); showing the first 200 KB of the raw text only',
  noteTooLargeRaw: 'Content too large (over 1 MB); showing the raw text only',
  noteDegraded: 'Structure too deep or unparsable; showing the raw text only',
  noteTooManyLines: 'Too many lines ({n}); showing the raw text only',
  noteTooManyNodes: 'Too many nodes ({n}); collapsed automatically — expand level by level',
  noteTooManyNodesBare: 'Too many nodes; collapsed automatically — expand level by level',
}
