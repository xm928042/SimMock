# scripts/ —— 前端纯函数测试（无测试运行器）

本仓前端**没有测试运行器**（无 vitest/jest，为几个纯函数引入框架是本末倒置）。
按既有约定（`docs/superpowers/plans/2026-09-27-preview-unify.md`「纯函数测试怎么跑」）
用 node 的类型剥离（`--experimental-strip-types`）直接 import **真实源文件**。

## 为什么放在这里而不是 /tmp

`src/utils/matchOps.ts` 的头部写着「脚本本身不入仓」——那是 2026-09-27 的状态：
脚本在 /tmp，一次清理或重启就归零，而断言清单是**这个文件唯一的防回归证据**。
三个月后没人能回答「这条不变量到底钉了哪些串」。所以本目录的脚本**入库**，
断言清单同时抄进被测源文件的头部注释（那边才是改代码时一定会看到的地方）。

放在 `scripts/` 而不是 `src/`：`tsconfig.json` 的 `include` 只有 `src/**/*`，
本目录**不在 vue-tsc 的编译范围**（`vue-tsc --noEmit` 验证过），也不会被 vite 打包。

## 跑法

```bash
cd frontend
node --experimental-strip-types \
  --import 'data:text/javascript,import{register}from"node:module";register("./scripts/bank-write-guard-alias-hook.mjs")' \
  scripts/bank-write-guard.placeholder.test.mts
node --experimental-strip-types \
  --import 'data:text/javascript,import{register}from"node:module";register("./scripts/bank-write-guard-alias-hook.mjs")' \
  scripts/bank-write-guard.parse.test.mts
# matchOps 那组不需要 hook（源文件零 import），只需告诉它源文件在哪：
MATCHOPS_SRC="$PWD/src/utils/matchOps.ts" \
  node --experimental-strip-types scripts/match-ops.test.mts
```

预期末行分别是 `N passed, 0 failed` 与「全部通过」，退出码都 0。
基线见 `src/utils/bankWriteGuard.ts` 与 `src/utils/matchOps.ts` 的头部注释
（各自记着断言清单，改代码时一定会看到的地方）。

## 那个 `--import` 是干什么的

`bank-write-guard-alias-hook.mjs` 是 node 的解析钩子，替 vite 补三件事：
`@/` 别名、无扩展名相对路径（`./client`）、以及变异副本写在仓库外时的
`element-plus`。没有它，node 连 `bankWriteGuard.ts` 都 import 不进来。

## 改这两个被测函数时

1. 先改源码，**不要改断言去迁就实现**——先判断是实现错还是断言错
  （`bankWriteGuard.ts` 头部记录了一次教训：断言写反了，若照错误断言改代码
  会漏问 `:request.path`，那是个完全合法的占位）
2. 两条命令都要跑，退出码都要 0
3. 顺手做一次**变异验证**（把源码改坏，确认测试变红），把变异与失败数记进任务报告
