/**
 * 数据源预设表单的「密码是否必填」判据。
 *
 * 口径：
 * MySQL / PostgreSQL 必须有密码；
 * Redis 的密码可选，SQLite 没有密码字段；
 * 编辑已有预设时密码框留空表示「保持原密码」，所以只有当前行**还没有
 * 托管密码**时才要求必填，否则打开编辑弹窗就会凭空多出一条红字。
 *
 * 抽成纯函数供视图与 node 守卫共用，避免表单规则、占位符、清除密码开关
 * 各写一份类型清单（三处漂移过一次就够受了）。
 */

/** 该类型是否属于「密码必填」的数据库。 */
export function dsPresetNeedsPassword(dbType: string): boolean {
  return dbType === 'mysql' || dbType === 'postgres'
}

/**
 * 当前表单是否要求填密码。
 *
 * @param dbType 表单里选择的类型
 * @param hasStoredPassword 当前正在编辑的预设是否已托管密码（新建恒为 false）
 */
export function dsPresetPasswordRequired(dbType: string, hasStoredPassword: boolean): boolean {
  return dsPresetNeedsPassword(dbType) && !hasStoredPassword
}
