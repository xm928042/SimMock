/**
 * Projects domain: project list page and create dialog.
 */
export default {
  title: 'Projects',
  scope: {
    all: 'All',
    mine: 'Created by me',
    joined: 'Joined',
    public: 'Public',
  },
  query: {
    keyword: 'Keyword',
    keywordPlaceholder: 'Code / name',
  },
  bar: {
    create: 'New Project',
  },
  empty: {
    loadFailed: 'Could not load the project list',
    noMatch: 'No projects match “{keyword}”',
    noMatchHint: 'Try another keyword, or clear the search to see all projects',
    joined: 'You have not joined any projects',
    joinedHint: 'Projects appear here once an owner adds you as a member',
    mine: 'You have not created any projects',
    mineHint: 'Use “New Project” above to create your first one',
    public: 'No public projects yet',
    publicHint: 'Projects appear here once an owner makes one public',
    fallback: 'No projects yet',
    fallbackHint: 'Use “New Project” above to create your first one',
  },
  columns: {
    code: 'Code',
    name: 'Name',
    basePath: 'Base Path',
    visibility: 'Visibility',
    status: 'Status',
    description: 'Description',
    actions: 'Actions',
  },
  visibility: {
    public: 'Public',
    private: 'Private',
  },
  status: {
    disabled: 'Disabled',
    normal: 'Active',
  },
  ops: {
    workbench: 'Open workbench',
    settings: 'Project settings',
  },
  create: {
    title: 'New Project',
    codePlaceholder: 'Letters/numbers/-_, 3–50 chars',
    namePlaceholder: 'Project name',
    basePathPlaceholder: '/{code}',
    publicText: 'Public',
    privateText: 'Private',
    codeRequired: 'Enter a project code',
    codeInvalid: 'Code must be 3–50 letters/numbers/-/_',
    nameRequired: 'Enter a project name',
    basePathRequired: 'Base Path is required — at least /',
    basePathInvalid: 'Base Path must start with / and use only letters/numbers/-/_',
    networkError: 'Network or backend service error',
    success: 'Project created',
  },
}
