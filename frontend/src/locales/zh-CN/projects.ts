/**
 * 项目域：项目列表页与新建项目弹窗。
 */
export default {
  title: '项目',
  scope: {
    all: '全部',
    mine: '我创建的',
    joined: '我加入的',
    public: '公开',
  },
  query: {
    keyword: '关键字',
    keywordPlaceholder: '编码 / 名称',
  },
  bar: {
    create: '新建项目',
  },
  empty: {
    loadFailed: '项目列表加载失败',
    noMatch: '没有匹配「{keyword}」的项目',
    noMatchHint: '换个关键字，或清空搜索后查看全部',
    joined: '你还没有加入任何项目',
    joinedHint: '项目负责人把你加为成员后，这里会出现',
    mine: '你还没有创建项目',
    mineHint: '点上方「新建项目」创建第一个',
    public: '还没有公开项目',
    publicHint: '项目负责人把项目设为公开后，这里会出现',
    fallback: '暂无项目',
    fallbackHint: '点上方「新建项目」创建第一个',
  },
  columns: {
    code: '编码',
    name: '名称',
    basePath: '路径前缀',
    visibility: '可见性',
    status: '状态',
    description: '描述',
    actions: '操作',
  },
  visibility: {
    public: '公开',
    private: '私有',
  },
  status: {
    disabled: '已禁用',
    normal: '正常',
  },
  ops: {
    workbench: '进入工作台',
    settings: '项目设置',
  },
  create: {
    title: '新建项目',
    codePlaceholder: '字母/数字/-_, 3-50 字符',
    namePlaceholder: '项目名称',
    basePathPlaceholder: '/{code}',
    publicText: '公开',
    privateText: '私有',
    codeRequired: '请输入项目编码',
    codeInvalid: '编码须为 3-50 位字母/数字/-/_',
    nameRequired: '请输入项目名称',
    basePathRequired: 'Base Path 不能为空，至少填 /',
    basePathInvalid: 'Base Path 需以 / 开头，仅允许字母/数字/-/_',
    networkError: '网络或后端服务异常',
    success: '创建成功',
  },
}
