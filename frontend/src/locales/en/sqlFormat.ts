/**
 * SQL prettifier guard errors (utils/sqlFormat.ts).
 *
 * All five say the same thing: on an unclosed comment / quote / paren / variable
 * placeholder the text is
 * left untouched and only the reason is reported. The closing-comment token and the
 * `)` stay verbatim so the user can map the message back to the source.
 * (They cannot be written literally here: the first would end this comment.)
 */
export default {
  unclosedComment: 'Unclosed block comment (missing */); the text was left untouched',
  unclosedQuote: 'Unclosed quote ({quote} has no match); the text was left untouched',
  unmatchedCloseParen:
    'Unbalanced parentheses: a closing ) has no opener; the text was left untouched',
  unbalancedParen:
    'Unbalanced parentheses: more openers than closers; the text was left untouched',
  unclosedVar: 'Unclosed variable placeholder (missing {\'}\'}); the text was left untouched',
}
