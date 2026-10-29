/**
 * guessTableName 的断言（红框文案「该操作将写入表 X」的**唯一**输入源）
 *
 * 跑法（与同目录另两个脚本同款，跑法也抄在 bankWriteGuard.ts 头部注释里）：
 *   cd frontend && node --experimental-strip-types \
 *     --import ./scripts/register-guard-hook.mjs \
 *     scripts/bank-write-guard.table-name.test.mts
 *   预期末行「N passed, 0 failed」，退出码 0。
 *
 * ============================ 为什么单开一个文件 ============================
 * 2026-09-27 前本函数**零断言**（把源码变异成恒返回「未知表」，另两个脚本的
 * 61 条 + matchOps 的 53 条仍全绿）。它是「该操作将写入表 X」这句红框文案的
 * 唯一输入源，而那句话在本系列里刚被改过——文案改了、供值的地方没有任何证据，
 * 改错了只有用户点确认时才知道。单开文件是因为另两个脚本的头部注释各自记着
 * 自己的基线条数，混进去会让那两处基线对不上。
 *
 * ============================ 契约（来自函数自身的 docstring）====================
 *   "从 SQL 里猜表名（点分段 `db`.`t` / db.t / t 整体吞掉）；猜不出给「未知表」"
 * 即：① 表名段最多吞两段（库.表），多出来的截断；② 认不出的写操作动词、
 *   纯读、脏数据一律退化成「未知表」，**宁可说不知道，不可说错**。
 * 下面第 5 组是**已知的反例**（无表名时把紧跟关键字的 token 当成表名），
 * 单独隔离并标注：那几条 SQL 本身是语法非法的脏数据，过不了后端
 * _validate_operation_payload，此处按现状固化为基线，**不是期望行为**。
 *
 * ============================ 断言清单（6 组 / 50 条）============================
 *   1) 写入动词（15 条）  2) 引号与点分段（12 条）  3) 猜不出（8 条）
 *   4) 鲁棒性（5 条）      5) 已知反例（5 条）      6) 红框整句（5 条）
 * 逐条清单与判据来源抄在 src/utils/bankWriteGuard.ts 的文件头注释里。
 *
 * 变异验证（2026-09-29 实跑，11 个变异体**全部变红**）：去引号剥离 / 去 i 标志 /
 * 去 from 兜底 / 改兜底常量 / 去点分段 / \s+ 收紧成单空格 / 回退 String(sql??'') /
 * 恒返回「未知表」 / **改红框文案（两种改法）** / **把供值口换成硬编码**。
 * 其中"改红框文案"这一类第一版是**漏网**的——第 6 组当时在本文件里抄了一份模板串
 * 来渲染，改源码里的真模板串照样 EXIT=0。教训见第 6 组注释。
 * ===========================================================================
 */
import { readFileSync } from 'node:fs'
import { join, dirname } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const FE_ROOT = join(dirname(fileURLToPath(import.meta.url)), '..')
// 与另两个脚本同款：默认仓库内那份，变异验证时用 BANK_WRITE_GUARD_SRC 指向仓库外副本。
// 路径与 URL 都要留一份：第 6 组要从**源码文本**里抠出 confirmWriteRun 的模板串来渲染，
// 那样"改了红框文案"才会真的变红（只断函数返回值的话，改文案是隐形的）。
const GUARD_PATH = process.env.BANK_WRITE_GUARD_SRC
  || join(process.env.FE_SRC || join(FE_ROOT, 'src'), 'utils', 'bankWriteGuard.ts')
const GUARD = pathToFileURL(GUARD_PATH).href
const { guessTableName, draftWriteConfirmText } = await import(GUARD) as {
  guessTableName: (sql: string) => string
  draftWriteConfirmText: (sql: string, countText: string, hasWhere: boolean) => string
}

let pass = 0
let fail = 0
/** 任何输入都不得抛——与另两个被测函数同款契约（它们都专门有「鲁棒性」组） */
function name(sql: unknown, want: string, why: string) {
  let got: string
  try {
    got = guessTableName(sql as string)
  } catch (e: any) {
    fail++
    console.log(`FAIL  threw   ${JSON.stringify(sql) ?? String(sql)}  — ${why}  抛了 ${e?.message || e}`)
    return
  }
  if (got === want) {
    pass++
    console.log(`PASS  ${JSON.stringify(sql) ?? String(sql)}  ->  ${JSON.stringify(got)}  — ${why}`)
  } else {
    fail++
    console.log(`FAIL  want=${JSON.stringify(want)} got=${JSON.stringify(got)}  ${JSON.stringify(sql) ?? String(sql)}  — ${why}`)
  }
}

// ---- 1) 三个写入动词分支：update / delete from / insert into ----
name('update users set a=1 where id=2', 'users', 'update 裸表名')
name('UPDATE  USERS  SET a=1 WHERE id=1', 'USERS', '大小写混写：关键字认、表名**原样**回显（红框要显示真名）')
name('UpDaTe UsErS SeT a=1 WhErE id=1', 'UsErS', '全大小写混写仍认（正则带 i 标志）')
name('delete from orders where id=1', 'orders', 'delete from 裸表名')
name('insert into logs (a) values (1)', 'logs', 'insert into 裸表名')
// 关键字与表名之间必须是**空白**（MySQL 自己也要 token 分隔），换行/缩进同样算
name('delete\nfrom orders where id=1', 'orders', 'delete 与 from 之间换行仍认')
name('insert\ninto logs (a) values (1)', 'logs', 'insert 与 into 之间换行仍认')
name('update\n  users\nset a=1 where id=1', 'users', '换行+缩进排版的 SQL 仍认')
// 关键字优先于 from 兜底：多表/子查询里 from 出现在后面，不能抢跑
name('update users set a=(select max(x) from logs) where id=1', 'users', '子查询里的 from 不抢 update 的表名')
name('insert into dst select * from src', 'dst', 'insert into 优先于 from（写的是 dst 不是 src）')
name('update t1, t2 set t1.a = t2.a where t1.id=1', 't1', '多表 update 取第一个（红框只需给个大概）')
name('update users set a=1;', 'users', '结尾分号不影响')
name('-- 说明\nupdate users set a=1 where id=1', 'users', '前置行注释不影响')
name('/* x */ update users set a=1', 'users', '前置块注释不影响')
name('insert into users (a) values (1) on duplicate key update a=2', 'users', 'on duplicate key update 不改判成别的表')

// ---- 2) 反引号 / 双引号 / 点分段：红框里要显示 `db`.`users` 而不是带引号的原样 ----
name('UPDATE `mydb`.`users` SET a=1 WHERE id=2', 'mydb.users', '反引号点分段（MySQL 标准写法）')
name('DELETE FROM `shop`.`orders` WHERE id=1', 'shop.orders', '反引号点分段 + delete from')
name('INSERT INTO `db`.`logs` (a) VALUES (1)', 'db.logs', '反引号点分段 + insert into')
name('update "mydb"."users" set a=1', 'mydb.users', '双引号点分段（ANSI_QUOTES 下的写法）')
name('update `db`."t" set a=1', 'db.t', '反引号+双引号混写')
name('update "users" set a=1', 'users', '裸双引号表名，引号要被剥掉')
name('update `users` set a=1', 'users', '裸反引号表名，引号要被剥掉')
name('select * from `db`.`users` where id=1', 'db.users', 'from 兜底分支同样吃反引号点分段')
name('select * from "db"."users"', 'db.users', 'from 兜底分支同样吃双引号点分段')
name('update user_2024 set a=1 where id=1', 'user_2024', '表名含下划线与数字（\\w 覆盖）')
name('update 2024_logs set a=1', '2024_logs', '段首是数字也照样吞（脏数据下不抛即可）')
name('update `db`. set a=1', 'db', '只有库名没有表名：吞到库名即止，不产出尾点')

// ---- 3) from 兜底 + 「猜不出给未知表」：宁可说不知道，不可说错 ----
name('SELECT * FROM users', 'users', '读操作走 from 兜底（guessTableName 是纯猜测，不管 is_write）')
name('select * from db.users where id=1', 'db.users', 'from 兜底 + 无引号点分段')
name('insert into backup_t select * from users', 'backup_t', 'insert into 命中，不落到 from 的 users')
name('select 1', '未知表', '无表名 → 未知表')
name('', '未知表', '空串 → 未知表')
name('   \n\t ', '未知表', '纯空白 → 未知表')
// TRUNCATE / REPLACE 都是 MySQL 的**写**操作（后端 is_write 会判真、红框会弹），
// 但动词不在白名单里：红框会退化成「未知表」。这是**安全降级不是错名**，钉住它，
// 免得日后有人以为漏支持而随手把动词加白名单、把整条正则改坏。
name('truncate table users', '未知表', 'truncate 是写操作但不在动词白名单 → 未知表（安全降级）')
name('replace into users (a) values (1)', '未知表', 'replace 是写操作但不在动词白名单 → 未知表（安全降级）')

// ---- 4) 鲁棒性：任何入参都不许抛（与另两个被测函数同款契约）----
// confirmWriteRun 传进来的 row.sql_text || '' 恒为字符串，所以抛异常在生产路径上
// 走不到；但同文件的 mayHaveBindPlaceholder（正则 .test 自动 toString）与
// parseRequestContextInput（显式 String(raw ?? '')）都保证不抛，
// 本函数用 `sql || ''`——truthy 的非字符串（{} / [] / 123 的包装体）会炸在
// s.match 上。这组断言要求三者口径一致。
name(null, '未知表', 'null 视为不猜（不绑 ctx 时 row.sql_text 可能为空）')
name(undefined, '未知表', 'undefined 视为不猜')
name(0, '未知表', '数字 0 假值不炸')
name(false, '未知表', '布尔 false 假值不炸')
name({}, '未知表', '**truthy 的非字符串**：sql||"" 放它过，s.match 直接抛——与同文件另两个函数口径不一致')

// ---- 5) 已知反例（characterization 基线，**不是期望行为**，改动前先想清楚）----
// 关键字后面紧跟的 token 会被无脑当成表名。这三条 SQL 都是**语法非法**的
// （`delete from where id=1` 连解析都过不去），走不到红框；此处固化现状是为了
// 有人日后改这条正则时能被告知"这里的行为变过了"，而不是悄无声息地换掉。
name('update set x=1', 'set', '已知瑕疵①：紧跟 update 的关键字被当成表名（非法 SQL，仅固化基线）')
name('delete from where id=1', 'where', '已知瑕疵②：同①，where 被当成表名（非法 SQL，仅固化基线）')
name('insert into values (1)', 'values', '已知瑕疵③：同①，values 被当成表名（非法 SQL，仅固化基线）')
// 三段截断到两段是 docstring **明写**的契约（"点分段 db`.`t` 整体吞掉"），不是瑕疵
name('update a.b.c set x=1', 'a.b', '三段表名截断到前两段（docstring 明写的契约上限）')
// 字符串字面量里的 update 会抢跑：只读语句走不到红框，固化基线
name("select 'update foo' from real_t", 'foo', '已知瑕疵④：字符串字面量里的动词被当真（只读语句走不到红框）')

// ---- 6) 收尾：把**源码里那个**红框模板串抠出来渲染，钉死整句文案 ----
//
// 为什么非要从源码文本里抠，而不是在本文件里抄一份模板串渲染：
// 只断 guessTableName 的返回值时，**改红框文案是隐形的**——2026-09-29 第一版就是这么
// 写的，随后用「把 confirmWriteRun 里的『该操作将写入表』改成『将写入到』」做变异，
// npm test 仍然 EXIT=0（假绿灯）。改成从 GUARD_PATH 的文本里正则取出
// ElMessageBox.confirm 的第一个参数（那段模板串）再渲染，改文案立刻变红。
// 代价是这条断言与源码的排版耦合（模板串必须仍是 ElMessageBox.confirm 的第一个实参），
// 这正是它该报的警。
const SRC_TEXT = readFileSync(GUARD_PATH, 'utf8')
// 2026-09-29 任务 8：模板串从 `ElMessageBox.confirm(\`…\`)` 搬进了
// `draftWriteConfirmText`（草稿试运行的 preview 端点要弹同一句红框，
// 两处各写一遍模板串必然漂移）。断言跟着搬家，**强度不许降**：
// 仍从**源码文本**里抠出真模板串渲染，抠取点改成该函数的 return 语句。
// 另加 6a-2) 钉住「confirmWriteRun 确实经过 draftWriteConfirmText」——
// 否则把调用改成自己拼一句，本组照样全绿（这正是当初那个假绿灯的形态）。
// ⚠️ 2026-10-29（i18n 迁移）后红框句子搬进了目录（bankWriteGuard.confirmText），
//   源码里不再有模板串可抠。断言强度**保持不变**，判据换成两条：
//   ① 源码形态：函数仍 `return tr('bankWriteGuard.confirmText', …)`，且表名仍由
//      `guessTableName(sql)` 供值（供值口没被悄悄换掉）；
//   ② 整句比对：直接调这个导出函数渲染，与**写死的中文**逐字比对 —— 改目录里的
//      文案、或把供值换成别的东西，两条都会红。
const RET = SRC_TEXT.match(
  /export function draftWriteConfirmText\([\s\S]*?\{\s*\n\s*return tr\('([\w.]+)',\s*\{([\s\S]*?)\}\)/,
)
{
  if (!RET) {
    fail++
    console.log('FAIL  没能从源码里取出 draftWriteConfirmText 的 return 形态——'
      + '该函数的形态变了？本组断言已失效，请同步改这里（不要直接删断言）。')
  } else {
    const [, key, args] = RET
    // 6a-2) confirmWriteRun 必须经过这个共享函数（供值口 + 句子只有一份）
    if (/ElMessageBox\.confirm\(\s*\n?\s*draftWriteConfirmText\(/.test(SRC_TEXT)) {
      pass++
      console.log('PASS  confirmWriteRun 仍走 draftWriteConfirmText（红框句子只有一份实现）')
    } else {
      fail++
      console.log('FAIL  confirmWriteRun 没有调用 draftWriteConfirmText——'
        + '它自己拼了一句？那草稿试运行的红框会与这里漂移。')
    }
    // 6a) 句子来自目录键 + 供值口仍接在本文件上
    if (key === 'bankWriteGuard.confirmText' && args.includes('table: guessTableName(sql)')) {
      pass++
      console.log('PASS  红框句子走目录键 bankWriteGuard.confirmText，且表名仍由 guessTableName(sql) 供值')
    } else {
      fail++
      console.log(`FAIL  红框句子不再走目录键/供值口被换：key=${key} args=${JSON.stringify(args)}`)
    }
    // 6b) 用**实现里那条目录文案**渲染，逐字比对整句（有 WHERE / 无 WHERE 两种）
    const cases: [string, string, boolean, string][] = [
      ['有 WHERE：表名 + 行数', 'UPDATE `db`.`users` SET a=1 WHERE id=:request.query.id', '3 行（按你给的参数预览）', true,
        '该操作将写入表 db.users，预估影响 3 行（按你给的参数预览），确认执行？'],
      ['无 WHERE：必须带「（无 WHERE 条件）」', 'DELETE FROM `shop`.`orders`', '未知（该语句不支持行数预览，如 INSERT）', false,
        '该操作将写入表 shop.orders，预估影响 未知（该语句不支持行数预览，如 INSERT）（无 WHERE 条件），确认执行？'],
      ['猜不出表名：红框照样弹，名字写「未知表」而不是空', 'truncate table users', '未知（该语句不支持行数预览，如 INSERT）', false,
        '该操作将写入表 未知表，预估影响 未知（该语句不支持行数预览，如 INSERT）（无 WHERE 条件），确认执行？'],
    ]
    for (const [why, sql, countText, hasWhere, want] of cases) {
      const got = draftWriteConfirmText(sql, countText, hasWhere)
      if (got === want) {
        pass++
        console.log(`PASS  红框整句（${why}）：${JSON.stringify(got)}`)
      } else {
        fail++
        console.log(`FAIL  红框整句（${why}）\n        want=${JSON.stringify(want)}\n        got =${JSON.stringify(got)}`)
      }
    }
  }
}
{
  // 表名里绝不能残留引号——红框是给用户看的，`db`.`users` 这种原样回显等于没做
  const quoted = ['UPDATE `db`.`users` SET a=1', 'update "db"."users" set a=1',
    'update `db`."users" set a=1', 'update `users` set a=1', 'update "users" set a=1']
  const dirty = quoted.filter(s => /["`]/.test(guessTableName(s)))
  if (!dirty.length) {
    pass++
    console.log(`PASS  ${quoted.length} 种带引号形态的输出里都无引号残留（红框不暴露 SQL 原文）`)
  } else {
    fail++
    console.log(`FAIL  这些输入的输出里残留了引号：${JSON.stringify(dirty.map(s => guessTableName(s)))}`)
  }
}

console.log(`\n${pass} passed, ${fail} failed`)
if (fail > 0) process.exit(1)
