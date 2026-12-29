# 用户验收表（UAT）—— service-ops-bi

> **文档状态（R2 终稿，2026-12-28/29，集合 `review03`）**：本表区分三类记录——① 独立验收归档（整改前，`review01`，历史）；② R1 阶段 3 整改终版归档（`ce31b40`/`review02`，历史）；③ **R2 当前复验（`review03`）**。正文 §4.1/§5.2/§8.2 为 R2 当前口径，数字均来自 R2 证据（`evidence/`）与 `REVIEW.md`，不预填、不臆造；R1/整改前数字仅出现在明确标注“归档/历史对照”的 §4.2、§5.1、§8.1。
> **数据性质**：全部为合成夹具数据，不用于真实绩效评价。**不夸大校验**：第三方哈希/验签限制见 [third-party.md](third-party.md) §3（MySQL PGP 未验签、Metabase 无官方独立校验文件、Python 源包未记录安装包哈希）；不得写“全部验签通过”。
> 相关文档：[scope.md](scope.md)、[metrics.md](metrics.md)、[state-machine.md](state-machine.md)、[runbook.md](runbook.md)、[dashboard.md](dashboard.md)、[third-party.md](third-party.md)、[../REVIEW.md](../REVIEW.md)。

## 1. 验收信息

| 项 | 内容 |
|---|---|
| 项目 | service-ops-bi（Metabase 服务工单运营分析平台，本机回环、合成数据） |
| 验收轮次 | **R2 复验（2026-12-28/29）**；实例 `review03`（13326/13000，`big` v3）、`m07`（13329/13003）、`restore01`（13327/13001） |
| 执行人 | lead（数据/脚本/证据）；开发与文档并行 |
| 独立验收/复核 | 验收人另行复现；结论以 `REVIEW.md` 为准（本表供复核对照） |
| 通过标准 | 每项操作与预期一致；证据可定位且脱敏；`REVIEW.md` 登记 M01–M10 全部 PASS（10/10）、P0/P1/P2=0 |
| 结论登记 | `REVIEW.md` §0.1/§9；R1 归档在 §0.2 |

## 2. 环境与基线（R2）

| 项 | R2 取值 | 说明 |
|---|---|---|
| 运行时根 | `%LOCALAPPDATA%\ServiceOpsBI` | 凭据、备份、实例、日志只在运行时根；仓库仅源码/夹具/SQL/文档/脱敏证据 |
| 主实例 | `review03`：MySQL `13326` / Metabase `13000`（仅 `127.0.0.1`） | 启动 2026-12-28 22:28–22:31 CST；导入 22:31:52–22:32:24（v1 golden → v2 late → v3 `big`：10507 工单 / 29826 事件 / 9 周）；`setup-metabase` 22:55:51；M09 23:12:29–23:23:09；11:40:59 重启 → `validate big` 11:42:22 → 停止 11:42:48 |
| 回滚演练 | `m07`：`13329`/`13003` | R2 终轮 **attempt16**（2026-12-29 11:40:40–11:51:43 CST）：`-CrashStage started`/`before_commit`、回滚 3→2→1、回滚后再导入 v4 |
| 恢复演练 | `restore01`：`13327`/`13001` | 从 `review03` 备份恢复：`168.32` s、full verify 291/291、`validate` 1175/0、`verify_permissions` 126/0、`--access-only` 110/110、`restore-ui` 389/389（23 图） |
| 看板对象 | 按名称发现：主管周报 **8**、跟进清单 **9**、集合 **5** | 重建后 ID 变化，以脚本输出/名称发现为准 |
| 版本基线 | Temurin JDK 25.0.5.1+2、MySQL 8.4.7、Metabase v0.66.3、Python 3.13.4、pydeps 四包 | 版本与哈希以 `versions.lock`、`config/requirements.txt` 为准 |
| 浏览器/视口 | 本机 Chrome 159（验收工具，不随仓库分发）；1366×768 与 1920×1080 | M09 两视口 |

## 3. 判定与记录规则

- 每项记录：**操作/输入**、**预期**、**实际结果**（R2 实测数字）、**证据位置**（仓库 `evidence/...` 脱敏副本；完整证据在 `<home>/evidence/`）。
- 判定：`PASS` / `FAIL` / `BLOCKED` / `NOT_RUN`；本表 R2 各项均为 `PASS`，未测项为 0。
- 证据须脱敏：不得含口令、密钥、连接串密码、本地用户名或本机绝对路径；默认只写 `<home>`，显式 `-WriteRepoEvidence` 或 `collect_evidence` 才入仓。
- 不把“等价覆盖”（`validate`/`verify`/矩阵/API 断言）说成独立 UI 截图；未单独截图的项在 §6/§9 注明。

## 4. 分层测试总览

### 4.1 R2 当前（`review03`）

| 层 | 内容 | R2 结果 | 证据 |
|---|---|---|---|
| L0 预检 | `preflight.ps1 -RunId review03` | **23 PASS / 0 FAIL / 1 WARN / 5 INFO**（WARN=共享开发机可用内存 1025MB/16078MB 偏紧，采样时 `m07` 启动中，不阻断） | `evidence/M01/preflight.*` |
| L1 离线单测 | `python -m unittest discover -s tests`（无 DB） | **153 项 OK / 10.380 s**（wall 10.755 s，捕获 `2026-12-29T03:56:02Z`；分组 14+47+48+35+9，含 `tests/test_r2_fixes.py` 9 项）；`autocrlf=true` 新 clone **153 项 OK / 13.885 s**（exit 0）；`--require-hashes` 四包重装 RC=0 | `evidence/tests/offline-unittest.txt`、`evidence/tests/autocrlf-clone.txt`、`evidence/tests/requirements-hash-install.txt` |
| L2 数据库集成 | 夹具矩阵 13 组 + `validate.py` + `m03-m06` 行为 | `m03-m06` **通过**（duplicate/renamed/conflict/bad-mixed；指针 3 不变、`ticket_event` 29826、`weekly_ticket` 47241、`snapshot_log` 3）；矩阵 **13/13 组 0 失败**；`validate`：`review03` big 3 批 1060/0 → 7 批后 **1175/0**（`evidence/M02/validate-big.json`；golden 376/0、late 394/0 仅控制台过程记录、无单独文件；M07 矩阵 standalone 376/394 可引）；`restore01` big 1175/0；M07 逐项见 §5.2 | `evidence/M03/`、`evidence/M06/`、`evidence/M02/validate-big.json`、`evidence/M10/restore-restore01-validate-big.json`、`evidence/qa/fixture-matrix.json` |
| L2b 发布/视图核对 | `verify_metabase --expect big`、`verify-permissions` | `verify_metabase` **291/291**；`verify_permissions` **126/0**；`--access-only` **110/110**（`review03` 与 `restore01` 相同） | `evidence/M08/`、`evidence/M02/verify-metabase-big.json`、`evidence/M10/restore-restore01-verify-*.json` |
| L3 浏览器 M09 | `qa_browser.mjs` 两视口 × 三角色 | **846/846**（admin 528 / viewer 250 / analyst 68，0 失败）；**50 图**（42 看板 = 32 常规 + 10 `-full`；8 非看板；非白 50/50、看板 42/42、`-full` 底部 10/10、最小非白比例 0.65%）；布局 110/110（1366 常规 34/34、1366@full 21/21、1920 常规 34/34、1920@full 21/21）；K6 无截断 10/10、F0 适配 10/10、F7 表格布局 10/10；`console_errors=6`（benign）、`exceptions=0`、`log.error=90`（CSP 56 + 401×6 + 403×28）、`http 4xx=34`、unexpected 0；运行 2026-12-28 23:12:29–23:23:09 CST（约 10 分 40 秒） | `evidence/M09/`（`browser-qa.json`、`console-errors.json`、`run.log`、50 图） |
| L4 权限受控 | MySQL 白名单/负向 + Metabase 角色 | `review03` 与 `restore01` 均 **126/0**、`--access-only` **110/110**；M09 角色断言随 846/846 通过；`ops_view_owner` 仅 10 表白名单，`mb_runtime` 仅 `mb_app`，`bi_reader` 仅 `ops_report` 指定视图 | `evidence/M08/`（3 文件）、`evidence/M10/restore-restore01-verify-permissions.json`、`evidence/M10/restore-restore01-verify-metabase-access.json` |
| L5 备份与恢复 | `backup.ps1` + `restore.ps1` + `restore-ui` | 备份 `20261229T031433Z` / **6.38 s**（manifest 30,716 B）；恢复 **168.32 s**、full verify 291/291、`validate` 1175/0、`verify_permissions` 126/0、`--access-only` 110/110、`restore-ui` **389/389**（23 图、布局 54/54、K6 5/5） | `evidence/M10/`（45 文件）、`evidence/restore-restore01.json` |
| L6 性能 | Q1/Q1b/Q2（`big`，warm-up + 5 次） | **663.41 / 28.17 / 106.37 ms**（Q1 目标 <1000、Q1b <100 均达成；同轮旧 12 列基线 1876.4 / 1859.78 ms → 2.83× / 66.02×；行值一致 `all_equal=true`） | `evidence/M10/perf.json`、`evidence/M10/perf.md` |

### 4.2 历史归档（仅对照，不作当前结论）

- **独立验收整改前（`review01`）**：离线 109 项（9.268 s）、矩阵 13 组、`validate` 374/391/1171、M09 640/640（48 图）、M07 旧演练 1187/1187（610.31 s）、恢复 `restore01` 120.92 s/291/291/`restore-ui` 289/289（23 图）、`evidence/` 124 文件（`INDEX.json` 08:56:02Z）；独立验收报告见 `独立验收报告/20261228-172809/`。
- **R1 阶段 3 整改终版（`ce31b40`/`review02`）**：离线 144 项 / 8.698 s（`autocrlf` 144 项 / 12.814 s）、矩阵 13 组、`validate` 376/394/1060→1175、`verify_permissions` 126/0、`access-only` 110/110、预检 23/0/1/5、M09 808/808（48 图、布局 110/110）、备份 `20261228T114246Z` 7.35 s、恢复 `restore01` 127.50 s（291/291、`restore-ui` 389/389、23 图）、M07 `m07` attempt10 1403/1403（518.26 s、8 偏差）、性能 572.14/24.58/75.97 ms、`evidence/` 193 文件（`INDEX.json` 13:38:29Z）。

## 5. 用例验收表（M01–M10）

### 5.1 历史归档登记（独立验收整改前 / R1）

独立验收（整改前）与 R1 阶段 3 整改终版的逐项结论已归档于 `REVIEW.md` §0.2 与 git 历史（`5a0ed1b`、`ce31b40`）；本表不再重复旧逐项表。旧数字只用于对照 R2 是否回归，不作为当前结论。

### 5.2 R2 当前验收表（`review03`）

> “实际结果”列均为 R2 终版实测事实，判定见 §8.2 与 `REVIEW.md` §0.1。

| 编号 | 验收项 | 操作 / 输入 | 预期 | 实际结果（R2） | 证据位置 |
|---|---|---|---|---|---|
| M01 | 新环境启停与隔离 | `preflight.ps1 -RunId review03`；`start.ps1 -RunId review03`；`status.ps1`；`stop.ps1` | 预检无 FAIL；仅 127.0.0.1；独立 datadir；系统 MySQL/Java 不受影响；可幂等启停 | **PASS**：预检 **23 PASS / 0 FAIL / 1 WARN（内存 1025/16078 MB，采样时 m07 启动中，不阻断）/ 5 INFO**；`review03` 22:28–22:31 启动、11:40:59 重启、11:42:48 停止，`stop` 后残余进程 0、端口释放；`m07` 隔离校验 `sys_before_ok/sys_after_ok=true`、`home_runtime_processes_after=[]` | `evidence/M01/`（12 文件：`preflight.*`、`instance-review03.json`、`metabase-env-review03.json`、`my-review03.ini` 等） |
| M02 | 导入 A–F 与 06-01 周数字 | `import.ps1 -RunId review03 -Fixture golden`；启动后 06-01 周报与清单 | v1 新增 4/期初 1/解决 2/重开 1/期末 4（A,C,D,E）/首响 1/3=33.33%/待定 1/超时未响应 A,D | **PASS**：v1 发布 batch 1（2026-12-28 22:31:52 CST，`PUBLISH 初始发布 -> v1`）；v2 late 22:32:05；v3 big 22:32:06；`m03-m06` 指针/行数一致（`ticket_event` 29826、`weekly_ticket` 47241、`snapshot_log` 3）；`verify_metabase --expect big` **291/291**；M09 `review03` 06-01 画面：K1–K8=4/1/2/1/4/`2/3 = 66.67%`/1/1、F1 仅 A、F2 4 行；v1 的 `1/3 = 33.33%`、超时 [A,D] 由 M07 回滚与 `validate` 覆盖 | `evidence/M02/`（5 文件：`import-golden-20261228T143152Z.json`、`import-late-20261228T143205Z.json`、`import-big-20261228T143206Z.json`、`validate-big.json`、`verify-metabase-big.json`）、`evidence/M09/` |
| M03 | 重复/改名/冲突/坏批 | `golden` 重导；改名副本；冲突批次（改内容）；坏混合批次 | 同键同内容 `duplicate`（新增 0、不发布）；同键异内容整批 `rejected`；坏批整批拒绝、独立事务留痕、不对外可见；指针不变 | **PASS**：`m03-m06` `duplicate_golden_outcome=duplicate`、`renamed_outcome=duplicate`、`conflict_outcome=rejected`、`bad_mixed_outcome=rejected`、`pointer_unchanged=true`；`rejects` 含 `CONFLICT_KEY_CONTENT`/`BLOCKED_BY_BATCH`/`BATCH_REJECTED`；M06 `bad_mixed` 阻断 9 行/拒绝 2 行/0 行入库；M07 conflict 1125/0、renamed 1101/0 | `evidence/M03/`、`evidence/M06/m06-bad-mixed-rejected.json`、`evidence/M07/m07-conflict-rejected.json` |
| M04 | 迟到补录与重放 | `import.ps1 -RunId review03 -Fixture late`；重放 late；回滚后增量导入（M07） | 补录后 06-01 首响 `2/3=66.67%`、超时清单仅 A、积压仍 4；重放不发布；回滚后再导入不复活被回滚事件 | **PASS**：late 发布 v2（batch 2，22:32:05）；06-01 补录 D 06-04 09:30 回复后 `2/3 = 66.67%`、F1 仅 `helpdesk:A`、F2 4 行、积压仍 4；`m03-m06` 重放 `duplicate`；M07 late-again 1136/0；回滚后增量导入 v4 由 M07 attempt16 覆盖（12 事件/7 工单/3 周，D 不复活） | `evidence/M02/`、`evidence/M09/`、`evidence/M07/`（70 文件） |
| M05 | 待定、无数据与跨周边界 | `pending` 夹具（2025-12-01）；无数据周 03-04；`F` 06-08 00:00 创建；`big` 07-20 零分母 | 零分母显示“暂无到期样本”不显示 100%；pending 周新增 2/待定 2/超时 0；F 仅进 06-08 周；无数据周空态/零值 | **PASS**：B10 空态筛选 **34/34**（`review03`）；矩阵 13 组含 `pending`（2025-12-01 仅 2 张 P2 待定、零分母显示“暂无到期样本”、超时 0）、`edge` 与 `pending_only`（standalone 376/394 可引）；M09 `review03` 两视口覆盖 07-20 零分母（“暂无到期样本”）、03-04 空态；F 06-08 00:00 仅进 06-08 周（M07 v4 06-08：期初 4/新增 2/解决 0/重开 0/期末 6/首响 `0/1 = 0.00%`/待定 1/超时 4） | `evidence/M05/m05-b10-filter-empty.json`、`evidence/qa/fixture-matrix.json`、`evidence/M09/`、`evidence/M07/` |
| M06 | 中断恢复与回滚 | `import.ps1 -CrashStage started`；`-CrashStage before_commit -HoldSeconds`；重跑；`rollback.ps1 -ToVersion 2/1`；回滚后再导入 | 遗留 started 批被恢复为 rejected/`INTERRUPTED_BEFORE_COMMIT`、backup 拒绝、重跑仅发布一次；持锁期间旧版可见；回滚后旧版数字/清单恢复；回滚后再导入 v4 仅含目标版本批次+新批 | **PASS**：M07 attempt16 覆盖 started/before_commit、backup 拒绝、回滚 3→2→1、`snapshot_log` 6 行 `log_id [1,2,4,5,6,7]`、v4=golden+EXTRA-1=12 事件/7 工单/3 周；回滚 3→2（late）06-01 `2/3 = 66.67%`、超时 [A]、F1 1 行；2→1（golden）`1/3 = 33.33%`、超时 [A,D]、F1 2 行；回滚后再导入不复活 D；`stop` 后残余 0；R2 `m03-m06` 覆盖坏批拒绝与指针不变 | `evidence/M07/m07-summary.json`、`evidence/M07/m07-snapshot-log.json`、`evidence/M03/`、`evidence/M06/` |
| M07 | 回滚链与回滚后再导入（独立实例） | 见 `docs/runbook.md` §11.3 与 `qa_m07_rollback.py` | 同 M06；`v_followup_list`/`v_pending_list`/`v_event_detail` 与物理行数一致；矩阵 13 组全过；验证/校验全过 | **PASS（终轮 attempt16）**：`ok=true`、**1403/1403** 检查（0 失败 0 警告）、**662.17 s**、**8 条偏差**（`summary.deviations` 已说明）、矩阵 13/13、隔离校验通过；`validate`：v1 golden 391/0、v2 late 409/0、v3 big 1090/0、回滚→v2 488/0、→v1 488/0、改名 1101/0、conflict 1125/0、late-again 1136/0；物理 `ticket_event` 29827 行保留审计、视图仅暴露 batch 2+9；回滚后无独立 UI 截图，由 `validate`/`verify`/`v_published_status`/`snapshot_log` 断言覆盖 | `evidence/M07/`（70 文件，含 `m07-summary.json`、`m07-snapshot-log.json`、`rollback_extra.csv` 等） |
| M08 | 权限受控 | `verify-permissions.ps1 -RunId review03`；`verify-metabase-access.ps1`；M09 角色断言；`restore01` 权限复验 | `ops_view_owner` 仅 10 表白名单、无 `ops_dw.*` 通配；底表/审计表对 `bi_reader` 拒绝；Metabase 管理员/分析维护者/只读查看者边界；`mb_runtime` 仅 `mb_app` | **PASS**：`review03` 与 `restore01` 均 `verify_permissions` **126/0**（`passed=true`；10 视图 + 白名单 + `raw_event`/`reject_row`/`schema_migration` 负向）、`--access-only` **110/110**、`ok=true`；M09 角色断言随 846/846 通过（viewer 只读、analyst 可编辑、admin 全量）；`mb_runtime` 仅 `mb_app` | `evidence/M08/`（3 文件：`setup-metabase.json`、`verify-metabase-access.json`、`verify-permissions.json`）、`evidence/M10/restore-restore01-verify-permissions.json`、`evidence/M10/restore-restore01-verify-metabase-access.json` |
| M09 | 两视口与角色浏览器验收 | `qa_browser.mjs --run-id review03 --web-port 13000 --out evidence/M09`（1366×768 与 1920×1080；admin/viewer/analyst） | 全场景断言通过；截图非白；布局/适配与列无截断；空态/零分母；筛选与跳转；无异常 | **PASS**：**846/846**（admin 528 / viewer 250 / analyst 68，0 失败）；**50 图**（42 看板 = 32 常规 + 10 `-full`；8 非看板；非白 50/50、看板 42/42、底部 10/10、最小非白比例 0.65%）；布局 110/110（1366 常规 34/34、1366@full 21/21、1920 常规 34/34、1920@full 21/21）；K6 无截断 10/10、F0 适配 10/10、F7 表格布局 10/10；`console_errors=6`（benign）、`exceptions=0`、`log.error=90`（CSP 56+401×6+403×28）、`http 4xx=34`；06-01/07-20/03-04 锚点通过；F7 三行顺序（v2→v3、v1→v2、初始发布→v1）；看板 ID 8/9/5 | `evidence/M09/`（53 文件：`browser-qa.json`、`console-errors.json`、`run.log`、50 图等） |
| M10 | 性能、备份与恢复 | Q1/Q1b/Q2 计时；`backup.ps1`；`restore.ps1 -From review03 -To restore01 -DbPort 13327 -WebPort 13001 -VerifyExpect big -WriteRepoEvidence`；`restore-ui`；`stop.ps1` | 性能可复现；备份一致性（停 Metabase + read_only + 无活跃导入）；恢复不读源实例 datadir/DB、新端口/新 UUID、同 JAR/密钥、权限/行数一致、数据源重绑；完成后无残留 | **PASS**：性能 **663.41 / 28.17 / 106.37 ms**（run `m10-perf-review03-20261229T031415Z`；旧 12 列 1876.4/1859.78 ms → 2.83×/66.02×；all_equal=true；36/36 与 14/14 校验通过）；备份 `20261229T031433Z` / **6.38 s**（manifest 30,716 B；dumps 27,112,457 / 37,864 / 5,010,754 B；行 107,018/0/6,329；quiesce 03:14:37–03:14:40Z）；恢复 **168.32 s**（03:15:49Z→03:18:35Z）、full verify 291/291、`validate` 1175/0、`verify_permissions` 126/0、`--access-only` 110/110、`restore-ui` **389/389**（23 图、布局 54/54、K6 5/5）；1 warning（bootstrap 未授 root `SET_ANY_DEFINER`，回退成功）；`source_instance_db_read=false`、重绑 13327；`stop` 后残余 0；R2 无默认首跑记录（首跑因 `restore01` 目录非空被拒），终跑 `written=true` | `evidence/M10/`（45 文件：19 顶层 + `restore-ui/` 26）、`evidence/restore-restore01.json` |

## 6. 边界与一致性核对（B1–B10）

| 编号 | 核对项 | 预期/口径 | R2 结果 | 证据 |
|---|---|---|---|---|
| B1 | 守恒（全体/站点/团队） | 期末=期初+新增−解决次数+重开次数，差异 0 | **PASS**：06-01 周 S1 7 行“是否通过”全“是”（M09 `review03` 覆盖）；M07 回滚后各版与 `validate` 逐项覆盖站点/团队守恒 | `evidence/M09/`、`evidence/M07/`、`evidence/M02/validate-big.json` |
| B2 | 汇总达标率 | 总分子/总分母，不是比率平均 | **PASS**：`verify_metabase` 291/291 覆盖 06-01/06-08/07-20 等锚点；S1 10 列含分子/分母 | `evidence/M02/verify-metabase-big.json`、`evidence/M09/` |
| B3 | 分母与待定 | 已回复或截至期末已到期；未回复且未到期=待定 | **PASS**：06-01 v1 `1/3`、v2 `2/3`；07-20 零分母显示“暂无到期样本”；`pending` 周 2 张 P2 待定、零分母；M09 07-20 画面 1/4180/0/0/4181/暂无到期样本/1/1473 | `evidence/M02/`、`evidence/M09/`、`evidence/qa/fixture-matrix.json` |
| B4 | 首响边界 | 首次响应=最早 REPLY；达标=首响≤到期（恰好等于达标） | **PASS**：B 恰好等于到期=达标；C 晚 1 分钟不达标；重开不重置首响；06-01 首响 `1/3`→`2/3` 由 D 补录验证 | `evidence/M02/`、`evidence/M07/` |
| B5 | 周界与归属 | 北京时间周一 00:00 至下周一 00:00 左闭右开；只处理 `occurred_at < 周末边界`；按发生时间归属 | **PASS**：F 06-08 00:00 仅进 06-08 周；M07 v4 06-08 期初 4/新增 2/解决 0/重开 0/期末 6/首响 `0/1 = 0.00%`/待定 1/超时 4 | `evidence/M07/`、`evidence/qa/fixture-matrix.json` |
| B6 | 超时未响应清单 | 期末仍开放、无人工回复且已到期（含结转）；按优先级、超时长度（截至周末）排序 | **PASS**：06-01 v1 超时 [A,D]；v2 仅 [A]；`big` latest F1 1473 行（`verify_metabase` 与 M09 覆盖） | `evidence/M02/`、`evidence/M09/`、`evidence/M07/` |
| B7 | 迟到数据与版本 | 旧版本保留；`published_snapshot` 指向当前；`snapshot_log` 记 PUBLISH/ROLLBACK；不删事件、不重写旧快照 | **PASS**：v1/v2/v3 并存（`weekly_ticket` 12/12/47241）；M07 `snapshot_log` 6 行 `log_id [1,2,4,5,6,7]`、回滚 3→2→1、回滚后再导入 v4；物理 `ticket_event` 29827 行保留审计 | `evidence/M07/m07-snapshot-log.json`、`evidence/M03/` |
| B8 | 导入原子性与坏批隔离 | 候选校验通过后同事务提交事件+版本指针+批状态；失败回滚并独立事务留痕；坏批不对外可见 | **PASS**：`m03-m06` conflict/bad-mixed 整批 `rejected`、指针不变、`rejects` 留痕；M07 started/before_commit 中断恢复、backup 拒绝、重跑仅发布一次 | `evidence/M03/`、`evidence/M06/`、`evidence/M07/` |
| B9 | 旧版追溯（回滚后 UI） | 回滚后看板/清单恢复旧版；可经发布记录/脚本切回 | **PASS（等价覆盖）**：M07 attempt16 回滚链断言（`validate` 488/0、`verify` 343/343 与 352/352、`v_published_status`、`snapshot_log`）；无独立 UI 截图，不称独立截图 | `evidence/M07/` |
| B10 | 空态与无匹配筛选 | 空态/零值/零分母；“暂无到期样本”不显示 100%；筛选无匹配有明确空态 | **PASS**：**34/34**（`review03`，`m05-b10-filter-empty.json`，`ok=true`）；M09 03-04 空态与 07-20 零分母覆盖；F7 发布记录不受筛选影响 | `evidence/M05/m05-b10-filter-empty.json`、`evidence/M09/` |

## 7. 证据规范与交付物

- **仓库 `evidence/`**：只放脱敏精选（R2 终版 **201 文件** = 126 个 INDEX 收录非图片文件 + 73 张 PNG + `INDEX.json` + `manifest/manifest.json`；`INDEX.json` `generated_at_utc=2026-12-29T03:58:51Z`、`files=126`、`copied=110`、`scanned=127`、`changed=93`、`redactions={paths:1102, secrets:0, fields:0}`；`SHA256SUMS.txt` **331 行**；`evidence/manifest/manifest.json` **331 项 / 24,226,966 B**）。目录计数：`M01` 12、`M02` 5、`M03` 4、`M05` 1、`M06` 1、`M07` 70、`M08` 3、`M09` 53、`M10` 45（19 顶层 + `restore-ui/` 26 = 23 图 + 3 文本）、`qa` 1、`tests` 3、根 `restore-restore01.json` 1、`INDEX.json` 1、`manifest` 1。完整证据在 `<home>/evidence/` 与 `<home>/logs/`。
- **脱敏**：`collect_evidence` 负责复制/脱敏/更新 `INDEX.json`；仓库副本不得含口令、密钥、连接串密码、本地用户名或绝对路径；默认只写 `<home>`，`-WriteRepoEvidence` 显式写仓库。
- **不编造**：R2 数字全部来自实测证据；不把 R1 数字写成 R2 结论；不把独立验收归档写成当前轮次。
- **交付物**：源码/脚本/SQL/夹具/文档/脱敏证据；不推 GitHub；不入仓二进制、凭据、备份、运行数据。
- **清单**：`make-manifest.ps1` 生成 `SHA256SUMS.txt`（331 行）与 `evidence/manifest/manifest.json`（331 项）；三主题提交 docs → fix → evidence（哈希见 `git log` 与交付说明）+ 冻结分支 `acceptance-r2` 见 `REVIEW.md` §9（CARRY-03）。

## 8. 结论

### 8.1 历史归档（仅对照）

- 独立验收（整改前，`review01`）：`REVIEW.md` §0.2 / 独立验收报告 `独立验收报告/20261228-172809/`；旧数字 109 项、`validate` 374/391/1171、M09 640/640、M07 1187/1187 等仅作对照。
- R1 阶段 3 整改终版（`ce31b40`/`review02`）：PASS 10 / FAIL 0 / BLOCKED 0 / NOT_RUN 0（旧结论），数字见 §4.2 与 `REVIEW.md` §0.2。

### 8.2 R2 复验结论（`review03`）

| 项 | R2 状态 | 说明 |
|---|---|---|
| M01–M10 | **PASS 10 / FAIL 0 / BLOCKED 0 / NOT_RUN 0** | M01–M10 全部通过；P0/P1/P2=0（P3 为独立验收报告 20261228-211550 的 5 条，已在本轮整改：NEW-01/NEW-02/CARRY-01..03） |
| B1–B10 | **PASS 10/10** | B1–B10 全部通过；B9 与 M07 回滚后 UI 为等价覆盖（无独立截图） |
| 证据入仓 | **201 文件** / `2026-12-29T03:58:51Z` / **331 行** / **331 项** | `collect_evidence` 与 `make-manifest` 已执行；`SHA256SUMS.txt` 与 `evidence/manifest/manifest.json` 已生成 |
| 提交与冻结 | docs → fix → evidence（哈希见 `git log` 与交付说明） | 三主题提交 + 冻结分支 `acceptance-r2`（CARRY-03），复验顺序见 `REVIEW.md` §9 |
| 结论登记 | **PASS 10 / FAIL 0 / BLOCKED 0 / NOT_RUN 0** | 以 `REVIEW.md` §0.1 为准；独立验收由验收人另行复现 |

## 9. 遗留、限制与说明

1. **R2 无默认首跑成功记录**：`restore01` 首次默认参数运行因目录非空被拒，清理后带 `-WriteRepoEvidence` 重跑成功（168.32 s，`written=true`）；“默认不写仓库/显式才写”由代码、`tests/` 与 R1 归档默认首跑 120.81 s（`written=false`）证明。
2. **无独立 UI 画面的等价覆盖**：`pending` 周、golden-only v1、M07 回滚后 UI —— 由夹具矩阵/`validate`/`verify`/`v_published_status`/`snapshot_log` 等价覆盖，不称独立截图；`review03` M09 覆盖 06-01（v3）/07-20/03-04 两视口。
3. **M07 回滚后无独立看板截图**：B9 以 API/DB 断言覆盖（`validate` 488/0、`verify` 343/343 与 352/352）；终轮证据见 `evidence/M07/`。
4. **内存 WARN**：预检 1 条 WARN 为共享开发机可用内存 1025MB/16078MB 偏紧（`m07` 启动中采样），属环境提示，不阻断；验收/恢复时如内存紧张，先 `stop` 源实例或降低 `metabase.memory_mb`。
5. **CARRY-01（R2 整改）**：12 处 `except: pass` 已全部替换为显式 warning/continue/store（静态扫描 `except...: pass` = 0；涉及 `src/db.py`、`mb_client.py`、`setup_metabase.py`、`snapshot.py`、`verify_metabase.py`、`qa_m07_rollback.py`）；三个大脚本仍偏大——`src/generate.py` 5,780 行、`src/runtime.py` 4,477 行、`src/qa_m07_rollback.py` 2,952 行——作为遗留重构项登记（拆分需跨模块回归且不改变验收结论，后续重构）。详见 `REVIEW.md` §4.1/§9.2–§9.5。
6. **CARRY-02 客观限制保留**：MySQL PGP 未验签（本机无 gpg，`.asc` 已下载但未验签；MD5 与官方一致）、Metabase 无官方独立校验文件（JAR sha256 由 Metabase 自身校验/记录并在启动时复算）、Windows 下 Metabase 无优雅停接口（`taskkill` 强制停止）、breakaway 仅兜底；替代控制：本地固定版本 + sha256 lock + 离线/VPN、先备份再操作、幂等检查。详见 [third-party.md](third-party.md) §3/§7 与 `REVIEW.md` §7。
7. **CARRY-03 提交与复验顺序**：三次分主题提交（docs → fix → evidence）+ 冻结分支 `acceptance-r2`；复验顺序与冻结规则见 `REVIEW.md` §9 与 `docs/runbook.md` §11.5；不引用提交哈希。
8. **历史归档保留**：R1/独立验收的 DEF/RISK 整改结论与旧数字保留在 `REVIEW.md` §0.2 与 git 历史，仅作追溯；当前以 R2 为准。

## 10. 签署与复核

| 角色 | 姓名/日期 | 结论 |
|---|---|---|
| 执行人（lead） | 2026-12-29 | 见 `REVIEW.md` §0.1（M01–M10 全部 PASS，10/10） |
| 复核/验收人 | 验收人另行复现后签署 | 独立复现后按 `REVIEW.md` 与 `独立验收报告` 登记 |
| 备注 | 合成数据，不用于真实绩效评价；本表不替代 `REVIEW.md` 与独立验收报告 | — |
