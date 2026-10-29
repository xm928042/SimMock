/**
 * 响应模板级「预览/下载」三级开关（asset_delivery）的断言。
 *
 * 跑法（scripts/ 下无测试运行器，见 scripts/README.md）：
 *   cd frontend && node --experimental-strip-types scripts/asset-delivery-toggle.test.mts
 * 预期末行「N 条断言全部通过」，退出码 0。
 *
 * ============================ 断言清单（9 组 / 60 条）===========================
 *   ⚠️ 文件头声明的条数/组数由第 9 组**自己校验自己**（照 asset-library.test.mts
 *      的做法：那份清单漂过四次）。改断言忘了改这里会直接红。
 *
 *   1) api 类型（4）
 *   2) 三段控件存在且**恰好三个**选项（5）
 *   3) 默认是「跟随」+ 「（当前：X）」的 X 取自资源（11）
 *   4) 控件落在 `#format` 插槽内（4）
 *   5) 可见条件 / readonly 禁用（5）
 *   6) 「重置为跟随」**显式发 null**（4）
 *   7) 切离 asset 格式清空（4）
 *   8) 非位图 / url 型的禁用与文案（16）
 *   9) 非 asset 格式不发字段 + 切换 example 不带旧值 + 自校验（6）
 *
 * ========================== ⚠️ 本文件的判据宽度（必读）=========================
 *
 *   **`ExampleEditor.vue` 无法 import**（仓库没有 SFC 编译、没有 vitest/jsdom），
 *   所以本组断言全部是**源码形状断言**：`readFileSync` + 正则/子串。
 *
 *   这意味着：
 *   - ✅ 能钉住「有没有这个控件」「文案是什么」「条件表达式写没写对」
 *     「显式 null 有没有写出来」「用的是白名单函数还是自己写的 startswith」
 *   - ❌ **管不到运行时**：控件点下去有没有真的发请求、watch 有没有真的重新取、
 *     el-radio-button 的 disabled 传进去有没有生效 —— 那些只有浏览器实测。
 *   - ❌ **管不到语义**：把 `if (!isBinaryFormat)` 写成 `if (isBinaryFormat)`
 *     正则照样绿。凡是「条件表达式」类断言，本文件只钉**字面量存在**，
 *     不钉它求值后的真假 —— 想钉真假就得把它抽成可 import 的纯函数
 *     （本仓 `utils/assetLibrary.ts` 是零 import 的，那里才放得下）。
 *   - 与 `asset-library.test.mts` 第 8l 段同一局限，那里已经写明「它明确
 *     守不住什么」，照抄那份声明而不是假装这里是行为测试。
 *
 *   唯一能 import 的产品代码是 `utils/assetLibrary.ts`（零 import 硬约束），
 *   第 8 组用它的**真函数**跑等价类矩阵 —— 那几条是行为断言不是形状断言。
 *
 * ★ 本文件做过**变异测试：31 个变异，31 个全被捕获，0 逃逸**。第一轮只捕获
 *   19/31，那 12 个逃逸里有 **7 个是真断言缺陷**（不是变异写坏），已逐条修掉：
 *     - 「恰好三个选项」原按 value 值域统计 → 多加一段 value="extra" 数不到（M12）
 *     - 「v-if 用 isBinaryFormat」原全文件 grep → 被预览卡那处同名字段喂饱（M13）
 *     - 「（当前：X）的 X 取自资源」原只查字面量 → X 硬编码成「预览」照样绿（M22）
 *     - 「切换 example 时缺键归位」整条漏了 → 上一条模板的覆盖会跟着走（M21）
 *     - 「setter 旁写明 exclude_unset」窗口取错 → 被 onFormatChange 那处喂饱（M26）
 *     - getter 的窗口圈进了 `computed<...>` **类型标注** → 字面量恒在，
 *       getter 只放行一半（M14a/b/c）照样全绿
 *     - 「竞态序号守卫」「引用正则整串锚定」两条**整条漏了**（M28/M29）
 *   另 4 个是变异脚本的 perl 替换命中了文件头注释里的同名文本（变异本身写坏），
 *   改用行锚点后即捕获。
 *   **教训照抄 asset-library.test.mts 那句：写完形状断言一定要变异一轮**，
 *   否则很容易写出一批恒真断言而自己不知道。
 * ===========================================================================
 */
import { readFileSync } from 'node:fs'
import { isPreviewableImageMime, PREVIEWABLE_IMAGE_MIMES } from '../src/utils/assetLibrary.ts'

let fails = 0
let pass = 0

function eq(actual: unknown, expected: unknown, label: string) {
  const a = JSON.stringify(actual), e = JSON.stringify(expected)
  if (a !== e) {
    console.error(`✗ ${label}\n    实际 ${a}\n    期望 ${e}`)
    fails++
  } else {
    pass++
    console.log(`✓ ${label}`)
  }
}
function yes(cond: boolean, label: string) {
  if (cond) { pass++; console.log(`✓ ${label}`) }
  else { console.error(`✗ ${label}`); fails++ }
}

const ed = readFileSync(
  new URL('../src/components/workbench/ExampleEditor.vue', import.meta.url), 'utf8')
/** 文案已迁到 locale 目录：模板断言「用了哪个 key」，目录断言「那个 key 说的还是这句话」 */
const edZh = readFileSync(new URL('../src/locales/zh-CN/exampleEditor.ts', import.meta.url), 'utf8')
const api = readFileSync(new URL('../src/api/examples.ts', import.meta.url), 'utf8')

/** 从某处起截一段（到 endMarker 或找不到就截到文末）。用来把断言窗口收窄到
 *  「控件那一块」，避免全文件里别的同名字符串把它凑绿。 */
function sliceFrom(src: string, startMarker: string, endMarker: string): string {
  const i = src.indexOf(startMarker)
  if (i < 0) return ''
  const j = src.indexOf(endMarker, i + startMarker.length)
  return j < 0 ? src.slice(i) : src.slice(i, j)
}

/**
 * 剥掉 HTML 注释与 JS 行注释，只留**可执行代码**。
 *
 * 理由：本文有多条断言是「某个危险写法**不能**出现」（如 `startsWith('image/')`、
 * `delete form.asset_delivery`）。而本仓的注释密度极高，且注释里**必须**写清
 * 这些写法为什么被禁 —— 于是「注释里提到了它」会让「代码里出现了它」恒真。
 * 那等于把最危险的一条断言写成了摆设。
 *
 * 局限（如实记）：不解析字符串字面量，所以「字符串里含 `//`」会被误当注释起点。
 * 本文件钉的几处都不含 `http://` 这类字面量；若将来加了带 URL 的字面量，
 * 这里的截断会开始误判，那时改成正经的 tokenizer。
 */
function codeOnly(src: string): string {
  return src
    .replace(/<!--[\s\S]*?-->/g, '')
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replace(/^[ \t]*\/\/.*$/gm, '')
}
/** 剥注释后的编辑器源码。所有「危险写法不许出现」的断言都用它，别用 ed。 */
const edCode = codeOnly(ed)

console.log('\n== 1) api/examples.ts 的类型（4） ==')
{
  // 缺陷 1：类型里没有这个字段 → 编辑器读写要靠 `as any`，拼错字面量也编译不过不了，
  // 而「重置为跟随 = null」这条语义（null 是有意义的取值，不是「没填」）在类型上
  // 完全看不出来 —— 少了 `| null` 之后，继承态会被 TS 逼成 `undefined`，
  // 而 undefined 与 null 在 `exclude_unset` 下是两件不同的事。
  yes(/\basset_delivery\??\s*:\s*'inline'\s*\|\s*'attachment'\s*\|\s*null\b/.test(api),
     "ApiExample 声明 asset_delivery?: 'inline' | 'attachment' | null（联合类型含 null）")
  yes(/\basset_delivery\??\s*:/.test(api), 'asset_delivery 挂在 ApiExample 字段位（不是散在别处）')
  // 缺陷 2：可选标记 ? 必须留着 —— 存量行与后端未上线时字段整体缺失，
  // 写成必填会让所有构造 ApiExample 字面量的地方（含别的 agent 在途改动）编译失败。
  yes(/\basset_delivery\?:/.test(api), 'asset_delivery 是可选字段（? 留着，后端未上线时不炸）')
  // 缺陷 3：写成 asset_delivery（模板级）之外的别的名字 → 前端读不到后端字段，
  // 控件永远显示「跟随」，且没有任何报错。
  yes((api.match(/asset_delivery/g) || []).length >= 1, '字段名拼写是 asset_delivery')
}

console.log('\n== 2) 三段控件存在且恰好三个选项（6） ==')
{
  // 缺陷（本题的核心设计风险）：做成两态开关（预览/下载）时，「我在继承」这个状态
  // 无处安放 —— 滑块位置必然是镜像资源库的值，于是「继承」与「显式设成了和库里
  // 一样的值」在界面上**分不开**。而这两者行为不同：将来有人在资源库改了设置，
  // 继承的模板跟着变，显式覆盖的不变，而两个界面长得一模一样。
  const block = sliceFrom(ed, 'v-model="assetDelivery"', 'tpl-delivery-note')
  yes(/el-radio-group/.test(block) && /tpl-delivery-switch/.test(block),
     '存在 delivery 三段控件的 el-radio-group（绑 assetDelivery，带 tpl-delivery-switch 类）')
  // 「恰好三个」——钉死不是两态：少一段是上面那个缺陷，多一段（本仓历史上出现过
  // 「图片/资源」两个平行格式并存）同样是缺陷：用户必须先想清要哪种才能选对，
  // 而这两件事在界面上长得一模一样。
  //
  // ⚠️ **统计窗口必须是这个控件块，不是全文件**：变异实测过，全文件统计会被
  // 两件事骗过 —— (a) 格式单选组那 5 个 json/xml/html/text/asset 按钮；
  // (b) 更隐蔽的：**只统计 value 属于三个合法值域的按钮**，于是「多加一段
  // value="extra"」这种改动一个都统计不到（变异 M12 曾因此逃逸）。
  // 所以这里数的是块内**全部** el-radio-button，值域合法性另由下面三条断言管。
  const all = (block.match(/<el-radio-button\b/g) || [])
  eq(all.length, 3, `控件块内恰好三个选项按钮（实测 ${all.length} 个）`)
  yes(/value="inherit"/.test(block), '有「继承」这一段（value="inherit"）')
  yes(/value="inline"/.test(block), '有「预览」这一段（value="inline"）')
  yes(/value="attachment"/.test(block), '有「下载」这一段（value="attachment"）')
  // 三段文案
  yes(/跟随资源库（当前：/.test(ed), '「跟随资源库（当前：X）」文案存在（X 动态取自资源库）')
}

console.log('\n== 3) 默认是「跟随」+「（当前：X）」的 X 取自资源（11） ==')
{
  // 缺陷：默认态落在 inline/attachment 上 = 每个存量模板一打开就被判成有覆盖，
  // 「我明明没设过」→ 保存后行为却变了。默认必须是继承。
  //
  // 判据钉的是**取值口的收敛行为**：只有 inline / attachment 两个字面量被放行，
  // 其余（undefined、null、后端塞进来的脏字面量）一律归成 inherit。
  // 实现选了显式比较而不是 `|| 'inherit'` —— 后者对脏数据挡不住：
  // 一个 `'Inline'`（大写 I）会被原样带进 UI 值域，与三个 option 都不匹配 → 三段全不亮。
  //
  // ⚠️ **窗口是箭头之后的函数体**，两个坑都是变异实测踩出来的：
  //   (a) 从 `const assetDelivery = computed` 起会把 `computed<'inherit' | ...>`
  //       这个**类型标注**圈进来，字面量恒在 → getter 只放行 inline 也照样全绿
  //       （M14a/M14b/M14c 三个变异都从这里逃出去过）；
  //   (b) 用「全文件第一个 `get: ()`」会落到 match_mode 那个 computed 上。
  const adBlock = sliceFrom(ed, 'const assetDelivery = computed', '\n/**')
  const getterHead = adBlock.slice(adBlock.indexOf('get:'))
  const getterBody = getterHead.slice(getterHead.indexOf('=>') + 2)
  yes(/assetDelivery\s*=\s*computed/.test(ed)
     && /===\s*'inline'/.test(getterBody)
     && /===\s*'attachment'/.test(getterBody)
     && /:\s*'inherit'/.test(getterBody),
     "缺值/非法值都归一成 'inherit'（默认跟随资源库；两个字面量都被显式放行）")
  // 缺陷：控件的 v-model 绑到一个初值为 null 的 ref 上时，el-radio-group 会显示
  // **一个都没选中**（null 不匹配任何 value）→ 用户看不出当前是什么。
  yes(/v-model="assetDelivery"/.test(ed), '控件 v-model 绑 assetDelivery（三段值域，与 inherit 同域）')
  // 缺陷：setter 只写后端值域（inline/attachment），没把 UI 的第三态映射回去 ——
  // 选「跟随资源库」在库里留下一个非法字面量。
  yes(/set:\s*\(v\)\s*=>/.test(ed) && /asset_delivery\s*=\s*v\s*===\s*'inherit'\s*\?\s*null\s*:\s*v/.test(ed),
     "setter 把 'inherit' 映射成 null（而不是把 UI 的第三态塞进库里）")
  // 缺陷：`assetDelivery` 若在两条路径上各读各的源（控件读 ref、保存读 form），
  // 用户改了控件但保存没带 —— 改动丢失且无报错。
  yes(/get:\s*\(\)\s*=>/.test(ed) && /\(form as any\)\.asset_delivery/.test(ed)
     && /toRaw\(form\)/.test(ed),
     '单一真源是 form.asset_delivery（控件与保存 payload 同源，不会各读各的）')

  // ★ 「跟随资源库（当前：X）」的 X 必须真的取自**资源那一级**，不能是硬编码。
  // 缺陷（变异 M19 曾逃逸）：X 写死成「预览」，那么资源库实际是「下载」时，
  // 用户看到的括号是**反的** —— 而这正是这段文案存在的唯一理由（让用户在
  // 改动资源库之前看出自己这条会不会跟着动）。它比「没有括号」更坏。
  // 这里钉的是「模板里引用了 libraryDeliveryText 这个取自资源的量」。
  yes(/const libraryDeliveryText\s*=\s*computed/.test(ed)
     && /const libraryDeliveryText[\s\S]{0,200}?\.delivery/.test(ed),
     '★X 取自 referencedAsset.delivery（资源库那一级），不是硬编码字面量')
  yes(/inheritDeliveryLabel\s*=\s*computed\(\(\)\s*=>\s*t\('exampleEditor\.inheritFollow',\s*\{\s*cur: libraryDeliveryText\.value\s*\}\)\)/.test(ed)
      && edZh.includes("inheritFollow: '跟随资源库（当前：{cur}）'"),
     '★括号里插的是 libraryDeliveryText.value（跟着资源库变）')
  // 缺陷：取不到资源时 X 若猜一个值（「预览」），用户会以为自己在继承预览。
  // 查不到就必须说「未知」。
  yes(/if\s*\(!a\)\s*return\s*t\('exampleEditor\.unknown'\)/.test(ed)
      && edZh.includes("unknown: '未知'"), "取不到资源时 X 落到「未知」而不是猜一个值")
  // 缺陷：X 是**按引用**取的，就得跟着引用变化重取，否则改引用后括号显示上一个资源的值。
  yes(/watch\(\s*\[referencedAssetId/.test(ed)
     && /listAssets\(props\.projectId,\s*\{\s*assetId:\s*id\s*\}\)/.test(ed),
     '★按 id 定向取资源且跟随引用变化重取（listAssets({ assetId }) + watch）')

  // 缺陷（变异 M29 曾逃逸）：引用正则写成宽松的 `/asset:(\d+)/` 就会从
  // `{"body":"asset:7"}` 这种**后端根本解析不出**的正文里取到 id 7，
  // 于是界面给出一套关于资源 7 的禁用/括号说明，而运行时压根不认这个引用。
  // 必须与后端 `_STRICT_RE` 一样**整串锚定**。
  const reLine = /const STRICT_ASSET_REF_RE\s*=\s*(\S+)/.exec(ed)?.[1] ?? ''
  yes(/^\/\^\\s\*asset:\(\[1-9\]\\d\{0,9\}\)\\s\*\$\/$/.test(reLine),
     '★引用正则整串锚定（^…$），与后端 _STRICT_RE 同形态，不做宽松子串匹配')
  // 缺陷：竞态 —— 连续改两次引用时，先发的请求后到，会把**旧**的资源覆盖成新的。
  // 序号守卫是唯一的解（`if (seq !== refSeq) return`）。
  yes(/const seq = \+\+refSeq/.test(ed) && /if \(seq !== refSeq\) return/.test(ed),
     '★有请求序号守卫（连着改两次引用，慢的旧响应不会覆盖新的）')
}

console.log('\n== 4) 控件落在 `#format` 插槽内（4） ==')
{
  // 缺陷：控件散落在卡片外/插槽外 → 打开「资源」格式时看不到它，
  // 而它恰恰只在该格式下有意义。位置错 = 功能等于不存在。
  const fmtSlot = sliceFrom(ed, '<template #format>', '</template>')
  yes(fmtSlot.length > 0, '能定位 #format 插槽')
  yes(/tpl-delivery-switch/.test(fmtSlot), '★控件在 #format 插槽内')
  // 紧跟格式选择控件之后（需求原文）。
  // 第 53 轮：格式从 5 个 el-radio-button 药丸改成 `.ee-dark-sel` 下拉，
  // 锚点随之换成「格式下拉结束」——否则这条断言会因为控件不存在而永远失败。
  // 第 58 轮：格式控件从原生 <select> 换成 el-select（原生下拉在 macOS 上仍是白底），
  // 锚点随之改为 `</el-select>`。
  const fmtSelEnd = fmtSlot.indexOf('</el-select>')
  const at = fmtSlot.indexOf('tpl-delivery-switch')
  yes(fmtSelEnd >= 0 && at > fmtSelEnd, '★控件在格式下拉 **之后**（紧跟格式选择控件）')
  // 控件不能跑到 actions 插槽里（那是全局动作区，放专属设置会串味）
  const actionsSlot = sliceFrom(ed, '<template #actions>', '</template>')
  yes(!/tpl-delivery-switch/.test(actionsSlot), '控件不在 #actions 插槽里（不是图标按钮区）')
}

console.log('\n== 5) 可见条件 / readonly 禁用（5） ==')
{
  // 缺陷：条件写成 `isBinaryFormat` 之外的等价物本身没错，但**换成别的格式下也显示**
  // 就会给 JSON 模板挂一个毫无意义的开关。字面量断言（不钉求值真假，见文件头声明）。
  //
  // ⚠️ **窗口必须是控件块那一行**：变异实测过，全文件 grep `v-if="isBinaryFormat"`
  // 会被**另一处**（预览卡 `preview-output` 的 v-if）喂饱，于是把控件自己的
  // v-if 删掉照样全绿（变异 M13 曾因此逃逸）。这里只取包裹控件的那个标签。
  const wrapTag = /<div[^>]*class="tpl-delivery-wrap"[^>]*>/.exec(ed)?.[0] ?? ''
  yes(wrapTag.length > 0, '能定位包裹控件的那个标签')
  yes(/v-if="isBinaryFormat"/.test(wrapTag),
     "★控件自己的标签上有 v-if=\"isBinaryFormat\"（不是靠别处那个同名字段凑绿）")
  yes(/isBinaryFormat\s*=\s*computed\(\(\)\s*=>\s*responseFormat\.value\s*===\s*'asset'\)/.test(ed),
     "isBinaryFormat 就是 responseFormat === 'asset'（换别的格式控件消失）")
  // 缺陷：只读态下控件可点 → 公开项目访客能改别人的模板设置。
  // 判据钉「disabled 绑的是一个把 readonly 算进去的判据」，不钉判据里 readonly
  // 与别的条件怎么组合（那是运行时求值，形状断言钉不住，见文件头声明）。
  yes(/:disabled="deliveryControlDisabled"/.test(ed)
     && /deliveryControlDisabled\s*=\s*computed\(\(\)\s*=>\s*!!props\.readonly/.test(ed),
     'readonly 时控件禁用（整组 disabled 绑的是含 props.readonly 的判据）')
  // 缺陷：整组 disabled 但「预览」段又单独绑一个不看 readonly 的判据，
  // 用户能点「重置为跟随」却改不动 → 状态自相矛盾。
  yes(/deliveryPreviewDisabled\s*=\s*computed\(\(\)\s*=>\s*deliveryControlDisabled\.value/.test(ed),
     '「预览」段的禁用建立在整组禁用之上（不会出现整组禁了却还能点某一段）')
}

console.log('\n== 6) 「重置为跟随」显式发 null（4） ==')
{
  // ★★★ 本组是全文件最容易漏、且漏了**不报错**的一条 ★★★
  // 后端 update 是 `body.model_dump(exclude_unset=True)`（routers/examples.py:253）：
  //   - 不发这个 key  = 「这次请求没改它」→ 库里原来的 inline/attachment 原样留着
  //   - 显式发 null    = 「把它设成继承」
  // 两者是**不同的事**。若「重置为跟随」走的是 delete / 不写 / undefined，
  // 界面显示回到「跟随」而库里的覆盖还在 —— 用户刷新后又被改回去，且全程无报错。
  yes(/asset_delivery\s*=\s*v\s*===\s*'inherit'\s*\?\s*null\s*:\s*v/.test(ed),
     '★重置为跟随写的是显式 null（asset_delivery = v === \'inherit\' ? null : v）')
  // ⚠️ 同上，查的是**代码**不是注释：注释里写着「不能用 delete」是必须的。
  yes(/delete\s+\(?form[^\n]*asset_delivery/.test(edCode) === false,
     '★代码里没有 delete 删字段（delete 在 exclude_unset 下等于「没改」，重置会失效）')
  // 缺陷：把 null 当成 undefined 传给 axios —— axios 的 JSON.stringify 会**丢掉**
  // undefined 这个 key，于是「显式发 null」在序列化那一步又被退回成「省略」。
  yes(/asset_delivery[^=]*=\s*undefined/.test(edCode) === false,
     '★写入的是真 null 而不是 undefined（undefined 会被 JSON.stringify 丢成「省略 key」）')
  // 缺陷：整段逻辑不解释「省略 vs null」的差别。后来者读到 `= null` 觉得多余，
  // 「清理」成 delete 或去掉这行 —— 没有任何测试会红（前端这层看不见 exclude_unset），
  // 而「重置为跟随」从此静默失效。所以把理由钉在注释里。
  //
  // ⚠️ **窗口必须是 setter 那段注释**：变异实测过，全文件 grep `exclude_unset`
  // 会被**另一处**（onFormatChange 里的同一术语）喂饱，于是删掉 setter 旁的
  // 解释照样全绿 —— 而那正是最容易被「清理」掉的那一处。
  // 窗口 = 从 `set: (v)` 到 setter 结束那行赋值（含其内部注释）。
  // ⚠️ 不能拿「computed 到 set: 之间的注释」当窗口 —— setter 的解释在**函数体内**，
  // 那是唯一会被「顺手清理掉」的位置。
  const setterDoc = sliceFrom(ed, 'set: (v) =>', "asset_delivery = v === 'inherit'")
  yes(/exclude_unset/.test(setterDoc),
     '★setter 函数体内的注释写明 exclude_unset 语义（省略 ≠ 设为 null）')
}

console.log('\n== 7) 切离 asset 格式清空（4） ==')
{
  // 缺陷：切到 JSON/Text 后 form 里还留着 asset_delivery='inline'，保存就把这个
  // 无意义的字段写进一条 JSON 模板；将来切回资源格式时它又「复活」成一个用户
  // 早就忘掉的覆盖。
  yes(/onFormatChange[\s\S]{0,2000}?asset_delivery\s*=\s*null/.test(ed),
     'onFormatChange 里有把本地 asset_delivery 清成 null 的分支')
  // 判据钉「条件里 fmt !== 'asset' **与** 非空判断**同时**在」——
  // 两个都是真需要：漏掉前半，清空会在切**进**资源格式时也触发（覆盖被抹掉）；
  // 漏掉后半，存量 JSON 模板每次切格式都被凭空写一个 null 出去。
  const clearIf = /if\s*\(\s*fmt\s*!==\s*'asset'[\s\S]{0,120}?asset_delivery\s*!=\s*null\s*\)[\s\S]{0,120}?asset_delivery\s*=\s*null/
    .exec(edCode)
  yes(clearIf !== null,
     "★清空条件同时含 fmt !== 'asset'（只切离时清）与 != null（不给存量 JSON 模板凭空写 null）")
  // ⚠️ 切**进**资源格式不能清：那会把用户刚设好的覆盖抹掉（他可能只是
  // 切到 JSON 看了一眼响应头又切回来）。这个反向闸门与上面那条成对。
  yes(/fmt\s*===\s*'asset'[^=]{0,200}?asset_delivery\s*=\s*null/.test(edCode) === false,
     '★切**进**资源格式时不清空（否则用户切走再切回会丢掉自己的设置）')
  // ★ 清空**只清前端 state，绝不立刻发请求**：
  //   - 发请求 = 用户还没点保存就被写库，取消编辑也回滚不了；
  //   - 只清 state 时真正落库要等用户点保存（onSave 把整个 form 原样 PUT）。
  // 注释必须写明这个区别，否则下一个人会「顺手补个立即保存」。
  const onFmt = sliceFrom(ed, 'function onFormatChange', '\nfunction ')
  yes(/只清|不发请求|不立即保存|等保存/.test(onFmt) && /asset_delivery\s*=\s*null/.test(onFmt),
     '★注释写明「只清 state 不发请求」（落库靠用户点保存）')
}

console.log('\n== 8) 非位图 / url 型的禁用与文案（15） ==')
{
  // —— 8a 行为断言：直接跑 utils 的**真函数**（不是形状断言）——
  //
  // 缺陷（**存储型 XSS 面**）：把判据写成 `mime.startsWith('image/')` 会把
  // `image/svg+xml` 划进「可内联」那一侧。`X-Content-Type-Options: nosniff`
  // 只禁止浏览器「纠正 CT」，**不禁止**它按 CT 去执行 SVG 里的 <script>；
  // 预览卡渲染在平台自己的域名下，那一步就是存储型 XSS。
  // 所以「预览」段能不能点，必须走与后端白名单同一个函数。
  yes(isPreviewableImageMime('image/svg+xml') === false, '★svg 判为非位图（预览段必须禁用它）')
  yes(isPreviewableImageMime('application/pdf') === false, 'pdf 判为非位图')
  for (const m of PREVIEWABLE_IMAGE_MIMES) {
    yes(isPreviewableImageMime(m), `白名单位图可预览：${m}`)
  }
  // —— 8b 形状断言：编辑器用的是那个函数，不是自己写的 startswith ——
  yes(/import\s*\{[\s\S]*?isPreviewableImageMime[\s\S]*?\}\s*from\s*'@\/utils\/assetLibrary'/.test(ed),
     '★编辑器 import 了 isPreviewableImageMime（与后端白名单同一份）')
  // ⚠️ 这条查的是**剥掉注释后的代码**（edCode），不是 ed：
  //   注释里恰恰**必须**写清「为什么不能用 startsWith」，用 ed 查这条会
  //   因为自己的注释而恒真 —— 等于把最危险的一条断言写成摆设。
  yes(/startsWith\(\s*['"]image\//.test(edCode) === false,
     "★代码里没有 mime.startsWith('image/')（前缀判定会把 svg 放进来 = 存储型 XSS）")
  // 判据真的用在了 delivery 控件的「预览」禁用上（不是 import 了却没用，
  // 也不是用在别处而 delivery 控件另写一套）
  yes(/deliveryIsBitmap\s*=\s*computed\(\(\)\s*=>[\s\S]{0,200}?isPreviewableImageMime\(/.test(ed),
     '★isPreviewableImageMime 参与了 deliveryIsBitmap（决定「预览」段能不能点）')
  yes(/deliveryPreviewDisabled\s*=\s*computed\(\(\)\s*=>[\s\S]{0,120}?!deliveryIsBitmap\.value/.test(ed),
     '★非位图时「预览」段不可选（deliveryPreviewDisabled 含 !deliveryIsBitmap）')
  // —— 8c url 型：运行时固定 302，delivery 完全不生效 ——
  // 缺陷：url 型资源（kind==='url'）后端只回指针、绝不代抓（代抓就是 SSRF 原语），
  // 运行时固定 302 跳转。控件若可点，用户设了也白设 → 控件在骗用户。
  yes(/deliveryIsUrlKind\s*=\s*computed\(\(\)\s*=>[\s\S]{0,120}?kind\s*===\s*'url'/.test(ed),
     "判据覆盖 kind === 'url'（外链型 delivery 不生效）")
  yes(/deliveryControlDisabled\s*=\s*computed\(\(\)\s*=>\s*!!props\.readonly\s*\|\|\s*deliveryIsUrlKind\.value/.test(ed),
     '★url 型时整组控件禁用（外链固定跳转，选了也不生效）')
  yes(/deliveryIsUrlKind\.value\)\s*return\s*t\('exampleEditor\.noteUrlKind'\)/.test(ed)
      && edZh.includes("noteUrlKind: '外部链接固定跳转，不受预览/下载影响'"),
     '★url 型有说明文案「外部链接固定跳转」')
  // 非位图的说明文案（否则「预览」段被禁用而用户不知道为什么）
  // ⚠️ 原判据 `/不是位图/` 曾被文件里的**注释**凑绿（注释里写着「mime 不是位图时强制下载」），
  //    等于没断实现。改为 key + 目录文案两半，注释再怎么写也凑不绿。
  yes(/!deliveryIsBitmap\.value\)\s*\{[\s\S]{0,120}?t\('exampleEditor\.noteNotBitmap'/.test(ed)
      && edZh.includes("noteNotBitmap: '「{mime}」不是位图，运行时一律强制下载，预览不生效'"),
     '非位图有说明文案（说明为什么预览不生效）')
  // ⚠️ 2026-10-09 **浏览器实测发现的分支**：接口通、但返回空集（资源不存在，
  // 或它**不属于当前项目** —— listAssets 带项目 id，跨项目查不到，运行时同样取不到）。
  // 那一支下 referencedAsset 是 null 而 refState 是 ready，上面几条都不匹配，
  // 于是会给一个「点不动又不解释」的「预览」。这条钉住它必须开口说话。
  yes(/!referencedAsset\.value\)\s*return\s*t\('exampleEditor\.noteRefMissing'\)/.test(ed)
      && edZh.includes("noteRefMissing: '引用的资源不存在或不属于当前项目，预览/下载判断不可用'"),
     '★查到资源但为空集时有说明文案（跨项目/不存在的引用不是无声禁用）')
}

console.log('\n== 9) 非 asset 格式不发字段 + 切模板不带旧值 + 自校验（5） ==')
{
  // 缺陷：把 asset_delivery 无条件写进 payload → 每一条 JSON/XML/HTML/Text 模板
  // 都多带一个与它无关的字段。后端 422 之前是「存进去的库里全是垃圾字段」，
  // 之后是「全部保存失败」。
  const onFmt = sliceFrom(ed, 'function onFormatChange', '\nfunction ')
  const deliveryLines = onFmt.split('\n').filter((l) => /asset_delivery\s*=/.test(l))
  eq(deliveryLines.length, 1, 'onFormatChange 里只有一处写 asset_delivery（就是清空那处）')
  // 2026-10-22：原来写 `/onSave[\s\S]{0,600}?updateExample/`，靠"600 字符窗口"蹭距离。
  // 277b5df 在 onSave 里插了几段注释，把 onSave → updateExample 撑到 808 字符，
  // 这条断言就**假红**了（HEAD 上实测 58/59）——守卫假红同样有害：它让 `npm test`
  // 整条 && 链断在这里，后面所有脚本（含 icon-imports）在 CI 里根本不跑。
  // 改成先切出 onSave 的函数体再断言，与注释长度解耦。
  const onSaveBody = sliceFrom(ed, 'async function onSave(', '\n}\n')
  yes(
    onSaveBody.length > 200 && onSaveBody.length < 20000,
    `前置：切到了 onSave 的函数体（实得 ${onSaveBody.length} 字符，切空则下一条永真）`,
  )
  yes(/updateExample\(/.test(onSaveBody), 'onSave 走 updateExample（payload = toRaw(form)）')

  // ★ 另一条独立的泄漏路径（变异 M21 曾逃逸）：`Object.assign(form, next)`
  // **不会删除**目标上多出来的键。从一条 asset 模板（asset_delivery='inline'）
  // 切到一条后端没返这个键的 JSON 模板 → 上一条的覆盖**跟着走**，保存时写进
  // 一条与资源无关的模板。它与 onFormatChange 那条清空是**两个不同的入口**，
  // 只堵一个仍会漏。
  const onModel = sliceFrom(ed, '() => props.modelValue,', 'savedSnapshot = snapshotOf')
  yes(/asset_delivery\s*===\s*undefined/.test(onModel)
     && /\(form as any\)\.asset_delivery\s*=\s*null/.test(onModel),
     '★切换 example 时缺键归位成 null（Object.assign 不删键，上一条的覆盖会跟着走）')
}

{
  const self = readFileSync(new URL(import.meta.url), 'utf8')
  const declared = /断言清单（\s*(\d+)\s*组\s*\/\s*(\d+)\s*条\s*\）/.exec(self)
  const declaredGroups = Number(declared?.[1])
  const declaredCount = Number(declared?.[2])
  const actualGroups = (self.match(/^console\.log\('\\n== /gm) || []).length
  const SELF_CHECK_COUNT = 2
  // ⚠️ **条数自查必须排在组数自查之前**（asset-library.test.mts 也是这个顺序）。
  // 每条 yes() 都会给 pass 加一，所以后跑的那条看到的 pass+fails 已经包含了
  // 先跑那条的结果 —— 两条都按 SELF_CHECK_COUNT 补 2 就会多算一次。
  yes(Number.isFinite(declaredCount) && declaredCount === pass + fails + SELF_CHECK_COUNT,
     `★文件头声明 ${declaredCount} 条 = 实测 ${pass + fails} + 本组 ${SELF_CHECK_COUNT} 条`)
  yes(Number.isFinite(declaredGroups) && declaredGroups === actualGroups,
     `★文件头声明 ${declaredGroups} 组 = 实测 ${actualGroups} 个 == 段（防清单漂移）`)
}

console.log(`\n${pass + fails} 条断言：${pass} 通过 / ${fails} 失败`)
if (fails > 0) {
  console.log('有断言失败')
  process.exit(1)
}
console.log('全部通过')
