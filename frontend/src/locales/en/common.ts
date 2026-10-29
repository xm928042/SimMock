/**
 * Common copy shared across pages.
 *
 * Keep the same key shape as `zh-CN/common.ts` — parity is enforced by
 * `scripts/locales-parity.test.mts`.
 */
export default {
  action: {
    save: 'Save',
    cancel: 'Cancel',
    submit: 'Submit',
    delete: 'Delete',
    edit: 'Edit',
    create: 'Create',
    close: 'Close',
    confirm: 'Confirm',
    copy: 'Copy',
    refresh: 'Refresh',
    search: 'Search',
    reset: 'Reset',
    retry: 'Retry',
  },
  state: {
    loading: 'Loading…',
    normal: 'Active',
    disabled: 'Disabled',
    public: 'Public',
    private: 'Private',
  },
  count: {
    items: '{n} item | {n} items',
    total: '{n} total',
  },
  unsavedCount: '{n} unsaved | {n} unsaved',
  noChanges: 'No changes',
  actions: 'Actions',
  copy: {
    success: 'Mock endpoint copied',
    failed: 'Copy failed — please copy manually',
  },
  password: {
    ruleLength: '8–128 characters',
    ruleUpper: 'Uppercase letter',
    ruleLower: 'Lowercase letter',
    ruleDigit: 'Number',
    ruleNoSpace: 'No spaces',
    needLength: 'Password must be 8–128 characters',
    needUpper: 'Password must include an uppercase letter',
    needLower: 'Password must include a lowercase letter',
    needDigit: 'Password must include a number',
    needNoSpace: 'Password must not contain spaces',
    mustBeString: 'Password must be a string',
  },
}
