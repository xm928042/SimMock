/**
 * English catalog.
 *
 * Typed as `MessageSchema`: a missing or misspelled key fails `vue-tsc`.
 * Extra keys are caught by `scripts/locales-parity.test.mts`.
 */
import type { MessageSchema } from './zh-CN.ts'
import common from './en/common.ts'
import auth from './en/auth.ts'
import shell from './en/shell.ts'
import projects from './en/projects.ts'
import errors from './en/errors.ts'

const en: MessageSchema = {
  common,
  auth,
  shell,
  projects,
  errors,
}

export default en
