/**
 * AI 助手面板壳（components/common/AiPanelShell.vue）。
 *
 * 四态标签（closed/new/last/browse）的用词有讲究：`last` 是「最近会话」而不是
 * 「上次记录」—— 刚点发送时状态就从 new 翻成 last，那一秒之前根本没有「上次」。
 */
export default {
  title: 'AI 助手',
  newWindow: '新开窗口',
  loadingHistory: '载入历史…',
  generatingTip: '生成中，先等这一轮出来',
  unknownTime: '时间未知',
  turnCount: '{n} 轮',
  roleUser: '我',
  resumeEditing: '继续编辑',

  mode: {
    closed: '已关闭',
    new: '新会话',
    last: '最近会话',
    browse: '历史浏览',
  },
}
