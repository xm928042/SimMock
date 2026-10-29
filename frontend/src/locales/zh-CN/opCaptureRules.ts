/**
 * 数据银行操作的捕获规则校验（utils/opCaptureRules.ts）：变量名不合法时的三种指路，
 * 以及「正文不是 JSON、回填不了路径」。
 */
export default {
  guideIface: '请改填裸名 `{name}`（不要勾「全局」——它是接口级变量，只挂在本接口上，不写回项目级）',
  guideGlobal: '请改填裸名 `{name}`，要写回全局变量再勾上「全局」列',
  varsRef:
    '变量名 {raw} 不合法：`vars.{ns}.` 是模板里引用变量时的写法，不是变量名本身。{guide}',
  varsRefBare:
    '变量名 {raw} 不合法：`vars.{ns}.` 是模板里引用变量时的写法，不是变量名本身。请改填合法裸名（字母开头，仅字母数字下划线）',
  ifaceGuide:
    '请改填裸名 `{name}`——前缀是多余的：接口级变量不勾「全局」（只挂在本接口上，不写回项目级），项目级才勾',
  ifaceGuideBare:
    '请改填裸名（字母开头，仅字母数字下划线）——前缀是多余的：接口级变量不勾「全局」，项目级才勾',
  ifaceRef: '变量名 {raw} 不合法：`{prefix}` 是引用接口级变量时的写法，不是变量名本身。{guide}',
  bothPrefix: '（另外 `global.` 与 `interface.` 不能同时写）',
  globalRef: '变量名 {raw} 不合法：{prefix} 后须接裸名（字母开头，仅字母数字下划线）',
  plain: '变量名 {raw} 不合法：字母开头，仅字母数字下划线',
  textNotJson: '这段正文不是 JSON，没法自动回填路径；请在变量行手写 JSONPath 与正则',
}
