/**
 * AI assistant panel shell (components/common/AiPanelShell.vue).
 *
 * `last` reads "Recent chat" rather than "Last record": the state flips from new to
 * last the moment the user hits send, and a second earlier there was no "last".
 */
export default {
  title: 'AI assistant',
  newWindow: 'New window',
  loadingHistory: 'Loading history…',
  generatingTip: 'Generating — wait for this turn to finish',
  unknownTime: 'time unknown',
  turnCount: '{n} turn(s)',
  roleUser: 'Me',
  resumeEditing: 'Keep editing',

  mode: {
    closed: 'Closed',
    new: 'New chat',
    last: 'Recent chat',
    browse: 'History',
  },
}
