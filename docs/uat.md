# 用户验收表（UAT）— 最终回填完成

> **状态（2026-12-28 收尾，终版）**：本表已按**整改后终版实测**回填完毕（`review02` 主实例、`restore01` 恢复实例、`m07` 独立中断/回滚演练实例）；所有占位均已清除。运行耗时、检查数、证据路径与 `evidence/` 终版一致；独立验收阶段（整改前）记录保留在明确标注“归档（整改前）”的段落，仅作历史对照。
> **数据性质**：全部业务数据为**合成夹具**（`golden`/`late`/`big` 等），不来自任何真实工单或真实绩效；M01–M10 的“实际结果”只证明实现与口径一致，不推断真实运营水平。
> **结论登记**：`REVIEW.md` 终稿登记 M01–M10 为 `PASS 10 / FAIL 0 / BLOCKED 0 / NOT_RUN 0`（见 `REVIEW.md` §0 与 §3.1–3.10）；本表提供可复现的操作、输入、预期、实际与证据位置，结论以 `REVIEW.md` 为准。
> **独立验收**：独立验收者另建目录与报告（独立 `RunId`、干净 `<home>`、按 `README.md` 从 `provision-runtime.ps1` 起复现），不改写本仓库证据；其最终复验门禁见已归档的 `独立验收报告/` 与 `REVIEW.md` §8。
> **证据与完整性**：`evidence/` 共 193 个文件（`INDEX.json` 收录 121 个非图片文件，另 70 张 PNG、`INDEX.json` 与 `manifest.json`；`INDEX.json` `generated_at=2026-12-28T13:38:29Z`，files=121，脱敏变更 92（`sanitized_files=122`），`redactions={paths:897,secrets:0,fields:0}`；`tests` 3 含新增 `requirements-hash-install.txt`、`autocrlf-clone.txt`）；`SHA256SUMS.txt` 与 `evidence/manifest/manifest.json` 由 `scripts/make-manifest.ps1 -RunId review02` 在收尾阶段生成，见 `REVIEW.md` §6。

## 1. 目的、角色与通过标准

| 项目 | 说明 |
| --- | --- |
| 目的 | 验证“服务工单运营分析平台”在真实 MySQL + 原版 Metabase OSS 上按已批准口径运行：周界与版本可追溯、KPI 可人工复算、清单可跟进、权限受控、备份可恢复、过程可复现。 |
| 执行人 | lead（AI 助手，按用户计划执行）：搭建环境、运行 M01–M10 与整改复验、生成证据、登记 `REVIEW.md`。 |
| 复核人 | 用户/主管：确认合成数据可用性与口径；独立验收人：按 `README.md` 另建环境复现并另建报告。 |
| 通过标准 | M01–M10 全部有操作、预期、实际结果与证据；关键数字与人工答案一致；守恒差异为 0；失败/中断场景旧版本稳定；权限正反例成立；恢复实例独立可查；无个人路径/口令/密钥入仓。 |
| 结论登记 | `REVIEW.md`：`PASS 10 / FAIL 0 / BLOCKED 0 / NOT_RUN 0`，总体结论**通过**（详见 §8）。 |

## 2. 环境、账号与运行标识

| 项目 | 终版配置 |
| --- | --- |
| 主实例 | `review02`：MySQL `127.0.0.1:13326`、Metabase `127.0.0.1:13000`；`big` v3（10,507 工单 / 29,826 事件 / 9 物料化周，cutoff 2026-07-20 00:00 北京时间）；看板 ID：主管周报 **6**、跟进清单 **7**、集合「运营验收」**5**（脚本按名称发现，不硬编码 ID）。 |
| 恢复实例 | `restore01`：MySQL `127.0.0.1:13327`、Metabase `127.0.0.1:13001`；从 `review02` 备份 `20261228T114246Z` 恢复，`big` v3；20:56 `stop.ps1 -RunId restore01` 已停止、端口释放、无残留。 |
| 演练实例 | `m07`：MySQL `127.0.0.1:13329`、Metabase `127.0.0.1:13003`；独立中断/回滚演练，与 `review02`/`restore01` 隔离；已停止。 |
| 运行时 | 原版 Metabase OSS JAR tag `v0.66.3`（JAR 内部 `v0.66.3.4`，hash `109866b`，date 2026-12-24）；Temurin JDK 25.0.5.1+2；MySQL 8.4.7；Python 3.13.4；仅 `127.0.0.1`；运行时根 `%LOCALAPPDATA%\ServiceOpsBI`。 |
| 浏览器 | Chrome 159.0.8154.113（headless=new，CDP）；Node v24.21.0 内置 WebSocket/fetch，无 npm 依赖；两视口 1366×768 与 1920×1080。 |
| 角色 | admin（管理员）、analyst@service-ops.local（分析维护者）、viewer@service-ops.local（只读查看者）；凭据在 `<home>/secrets/metabase_users.json`，不入库。 |
| 数据源 | 分析源“服务工单运营分析（ops_report 只读）”：`bi_reader@127.0.0.1`，`ops_report` 10 视图；`additional-options=allowPublicKeyRetrieval=true`。 |
| 时区/周界 | `Asia/Shanghai`；周一 00:00 至下周一 00:00 左闭右开；仅 `occurred_at < 周界` / `< cutoff` 参与。 |
| 筛选与记忆 | `week`（任意日归一化到周一，或空/`latest`）、`site`（`全部`/华东/华南/华北站点）、`team`（`全部`/实施一组/二组/三组）；`last_used` 为 Metabase 按用户+看板保存的上次筛选，会覆盖默认值；演示/验收请显式传 `?week=...&site=...&team=...`。 |

## 3. 验收规则

| 规则 | 说明 |
| --- | --- |
| 状态取值 | `PASS` / `FAIL` / `BLOCKED` / `NOT_RUN`；终版由 `REVIEW.md` 登记为 `PASS 10 / FAIL 0 / BLOCKED 0 / NOT_RUN 0`。 |
| 操作可复现 | 每项给出命令/入口、输入夹具与预期；运行产物默认只写 `<home>/logs` 或 `<home>/evidence`；入仓统一由 `python -m src.collect_evidence --run-id review02 --restore-run restore01` 白名单复制+脱敏，再 `scripts/make-manifest.ps1 -RunId review02`。 |
| 数字来源 | 人工答案来自计划 §5 与 `fixtures/*/EXPECTED.md`；实际数字取自终版证据文件（`evidence/M02/validate-*.json`、`evidence/M07/m07-summary.json`、`evidence/M09/browser-qa.json` 等）；时间统一北京时间（UTC+8）。 |
| 退出码约定 | `import.ps1`：0=批次已处理并落账（`committed`/`duplicate`/`rejected`）；1=运行/参数/前置校验错误；3=注入中断（`-CrashStage`）。业务整批拒绝是已正确落账的导入结果，退出码 0。 |
| 责任边界 | 文档作者不代写 `REVIEW.md`；验收结论与偏差以 `REVIEW.md` 为准；本轮终版已消除整改前后回填状态混用，归档数字仅出现在明确标注“归档（整改前）”的上下文。 |

## 4. 测试分层（终版）

| 层 | 内容与命令 | 终版结果 | 证据 |
| --- | --- | --- | --- |
| L1 离线单测 | 无 DB：`python -m unittest discover -s tests`（`test_unit_core.py` 14、`test_offline_generate.py` 47、`test_rules_load.py` 48、`test_remediation.py` 35，合计 144） | **Ran 144 tests in 8.698 s — OK**（0 失败 0 跳过；captured 2026-12-28T12:57:04Z；共享机多次运行 8.7–11 s） | `evidence/tests/offline-unittest.txt` |
| L2 真实 MySQL 集成 | `python -m src.qa_fixture_matrix --run-id m07-matrix --port 13329`（独立实例，破坏性重建 `ops_dw`）；13 组夹具矩阵：golden 376、golden_late 394、duplicate_reimport 387、pending_only 146、boundary 256、custom_week 261、conflict_after_golden 401、conflict_standalone（无发布断言）、bad_mixed_empty 88、pending 146、edge 263、big_standalone 1024、golden_late_big 1060 | **13/13 组通过，`groups_failed=0`、`passed=true`** | `evidence/qa/fixture-matrix.json` |
| L2b 导入与对账 | `import.ps1` golden→late→big→M03/M06 四类批次；`python -m src.validate` 逐夹具与 `snapshot_batch` 版本成员对账；`python src/verify_metabase.py --expect big` | `review02`：golden **376/0/0**、late **394/0/0**、big（3 批）**1060/0/0**；batch4–7 后 big 7 批 **1175/0/0**；`verify_metabase` **291/291**；`restore01` validate **1175/0/0**、verify **291/291** | `evidence/M02/validate-*.json`、`evidence/M03/`、`evidence/M06/`、`evidence/M07/m07-*validate*.json`、`evidence/M10/restore-restore01-*.json` |
| L3 浏览器验收 | `node src/qa_browser.mjs --web-port 13000 --run-id review02 --expect big --out evidence/M09 --clean`（只读；三角色 admin/viewer/analyst × 两视口；含截图非白/底部断言与布局断言） | **808/808 通过**（admin 494、viewer 246、analyst 68；每视口 404）；48 图（38 常规 + 10 `-full`）**48/48 非白**；布局 **110/110**（`layout_1366 34/34`、`layout_1920 34/34`、`layout_full_1366 21/21`、`layout_full_1920 21/21`）；S1/F2 关键列右缘 1302.9 ≤ 内容右 1303；`unexpected` console/log/http=0、`exceptions=0` | `evidence/M09/browser-qa.json`、`console-errors.json`、`run.log`、`screenshots/`（51 文件） |
| L4 权限受控 | `./scripts/verify-permissions.ps1 -RunId review02 -WriteRepoEvidence`（MySQL 授权矩阵 + `verify_metabase --access-only`）；`restore01` 同跑 | 授权矩阵 **126/0**（含 `ops_view_owner` 10 表白名单正例 + `raw_event`/`reject_row`/`schema_migration` 3 禁表反例）；`--access-only` **110/110**；`restore01` 126/0、110/110 | `evidence/M08/verify-permissions.json`、`verify-metabase-access.json`、`setup-metabase.json`（3 文件） |
| L5 备份与恢复 | `./scripts/backup.ps1 -RunId review02`；`./scripts/restore.ps1 -From review02 -To restore01 -DbPort 13327 -WebPort 13001 -VerifyExpect big [-WriteRepoEvidence]`；恢复后精简浏览器 `--web-port 13001 --out evidence/M10/restore-ui --views 1366x768 --roles admin,viewer --expect big` | 备份 **7.35 s**（`backup_id=20261228T114246Z`、三库 dump 27,112,457/37,794/4,177,345 B、`manifest_sha256=e4ca27f0…`）；恢复默认首跑 **120.81 s**（`repo_evidence` 未写）、带 `-WriteRepoEvidence` 终跑 **127.50 s**（`repo_evidence.written=true`，`evidence/restore-restore01.json` 19,552 B）；三库行数/视图/DEFINER/授权核对一致、`pregrant_view_owner 10/10`、`source_instance_db_read=false`、`verify 291/291`、`validate 1175/0/0`、权限 126/0、access 110/110；恢复后浏览器 **370/370**、22 图非白 22/22、布局 33/33+21/21 | `evidence/M10/backup-20261228T114246Z.json`、`backup-manifest.json`、`backup-grants-*.txt`、`restore-restore01*.json`、`restore-ui/`（25 文件）、`evidence/restore-restore01.json` |
| L6 性能 | `python src/perf_probe.py --run-id review02 --db-port 13326 --out evidence/M10/perf.json`（`big` v3） | Q1=S1 周报汇总 latest（2026-07-20 部分周，7 行）中位 **572.14 ms**（5 次 501.37–698.32；旧 12 列 1784.66 ms，**3.12×**）；Q1b 显式完整周 2026-06-08 中位 **24.58 ms**（旧 2076.16 ms，**84.47×**）；Q2=跟进清单期末开放 F2（4181 行）中位 **75.97 ms**；超时 1473/待定 1/已响应 2704 | `evidence/M10/perf.json`、`perf.md` |

## 5. M01–M10 验收主表（终版）

| 编号 | 操作 / 输入 | 预期 | 实际结果（终版） | 状态 | 证据 |
| --- | --- | --- | --- | --- | --- |
| **M01** | 干净 `<home>` 下 `provision-runtime.ps1 -VerifyOnly` → `preflight.ps1` → `start.ps1 -RunId review02` → `stop.ps1` → 再 `start`；检查端口/进程/日志/时区/版本 | 四项运行时 present；preflight 无 FAIL；仅 127.0.0.1 监听；首启完成 Metabase 迁移；启停无残留；`skip_name_resolve=1` | 预检 **26 项：PASS 24 / FAIL 0 / WARN 1 / INFO 4**（归档 `review01`）与 `review02` `preflight` **PASS 23 / FAIL 0 / WARN 1 / INFO 5**（低内存 WARN 为共享机提示、不阻断）；`review02` 全新空 datadir 启动成功（`mb_app` 222 表，v0.66.3.4）；`CREATE_BREAKAWAY_FROM_JOB` 受限 Job 下 `fallback=true`（`creationflags=520`）继续；启停后端口释放、无残留；`runtime.py` 只监听回环 | PASS（`REVIEW.md` §3.1） | `evidence/M01/preflight.json`、`instance-review01.json`、`runtime` 日志（归档）；`review02` 预检/启动日志在 `<home>/logs/` 与 `evidence/M10/restore-restore01*.json` |
| **M02** | `import.ps1 -RunId review02 -Fixture golden` → `-Fixture late` → `-Fixture big`；`validate`；打开主管周报/跟进清单，选 `2026-06-01`（或任意日）全部/站点/团队 | golden：06-01 新增 4、期初 1、解决 2、重开 1、期末 4（A,C,D,E）、首响 1/3=33.33%、待定 1（E）、超时未响应 A,D；`big` 06-01（v3）：2/3=66.67%、超时仅 A、待定 1；S1 守恒差 0；07-20 最新部分周 4180/1/0/0/4181、K6 暂无到期样本、超时 1473；03-04 空态 | 导入：v1 golden（11 事件/12 `weekly_ticket`）→ v2 late（+1 事件；06-01 1/3→2/3）→ v3 big（29,826 事件/10,507 工单/47,217 `weekly_ticket`/9 周；06-01 2/3=66.67%、超时 A、待定 E；07-20 1/4180/0/0/4181、暂无到期样本、超时 1473、待定 1；S1 10 列 7 行全“是”）；`validate` golden 376、late 394、big 1060（3 批）/1175（7 批），`verify_metabase` 291/291 | PASS（`REVIEW.md` §3.2） | `evidence/M02/import-*.json`、`validate-golden|late|big.json`、`verify-metabase-big.json`；`evidence/M09/` 06-01/07-20/03-04 页面 |
| **M03** | `python src/qa_m03_m06.py --run-id review02 --port 13326`：重复 golden、改名副本 `golden-renamed-copy.csv`、`conflict` 场景、跨来源同号 | 重复/改名：`duplicate`、0 新增、不发布；冲突：整批 `rejected`、0 入库、旧版本稳定；跨来源同号独立 | batch4 golden 重复 `duplicate`（input 11/new 0/dup 11，before=after=3）；batch5 改名副本 `duplicate`（11/11，按 SHA256 判定非文件名）；batch6 conflict `rejected`（in 3/new 0/rej 2/blk 1，before=after=3，`row0 BATCH_REJECTED`）；跨来源同号由矩阵/夹具覆盖；指针保持 v3 | PASS（`REVIEW.md` §3.3） | `evidence/M03/m03-m06.json`、`m03-duplicate-golden.json`、`m03-renamed-golden.json`、`m03-conflict-rejected.json`、`evidence/M02/validate-big.json` |
| **M04** | `late` 夹具：06-04 09:30 补录 D 的 REPLY；重放 `late`；对比 06-01；回滚由 M07 覆盖 | 补录后 06-01 2/3=66.67%、超时清单仅 A、积压仍 4、发布 v2 且 v1 保留；重放 `duplicate` 不再发布 | `review02`：v1→v2（06-01 2/3=66.67%、超时仅 A、积压 4、D 回复生效）；`late` 重放 `duplicate`（1/1、new 0、指针不变）；`m07` 改名副本重复/冲突/重放全部不发布；`review01` 归档 `validate-late` 391/0；`review02` `validate-late` 394/0/0 | PASS（`REVIEW.md` §3.4） | `evidence/M02/import-late-*.json`、`validate-late.json`、`verify-metabase-big.json`；`evidence/M07/`（v2 锚点） |
| **M05** | `pending`/`pending_only` 周（2025-12-01）、无数据周（03-04/2026-03-02）、F（06-08 00:00）跨周、无匹配筛选（B10） | 零分母显示“暂无到期样本”不显示 100%；F 只进下一周；无数据周空态/零值；不存在的站点/团队筛选仍完成不报错、K 值 0/S1 单行/F 清单空/F7 仍显示 | 矩阵 `pending_only` 146/0、`pending` 146/0（2025-12-01 部分周：新增 2/待定 2/超时 0/暂无到期样本）；`edge` 263/0、`custom_week` 261/0；big 07-20 部分周 K6=暂无到期样本、K7=1、F6 1 行；03-04 空态 K 卡 0/空、F0 全 0、F1–F6 0 行、F7 3 行；B10 空态筛选 **34/34**（两场景各 17 项，20 卡无 error，S1 全体 `[全体,0,0,0,0,0,是,0,0,暂无到期样本]`） | PASS（`REVIEW.md` §3.5） | `evidence/qa/fixture-matrix.json`、`evidence/M05/m05-b10-filter-empty.json`、`evidence/M09/` 03-04/07-20 页面 |
| **M06** | `bad_mixed` 场景（18 数据行，SHA256 `8a90d87d…b795c6`）经 `qa_m03_m06.py` 导入 | 整批 `rejected`、0 行入库（含合法 H/I 行）、`reject_row` 记录物理 CSV 行号与错误码、指针保持 v3、旧版本稳定；退出码 0（业务拒绝已落账） | batch7 `rejected`：input 18 / new 0 / rej 9 / blk 9；`reject_row`：`row0 BATCH_REJECTED`、`r5 MALFORMED_ROW`、`r6 INVALID_OCCURRED_AT`、`r7 INVALID_PRIORITY`、`r8 MISSING_CREATE`、`r10/r11 AMBIGUOUS_ORDER`、`r15/r17 INVALID_TRANSITION`、`r19 ATTRIBUTE_CHANGE`；blocked r2,3,4,9,12,13,14,16,18；before=after=3，0 行入库，指针保持 v3；退出码 0；矩阵 `bad_mixed_empty` 88/0 | PASS（`REVIEW.md` §3.6） | `evidence/M06/m06-bad-mixed-rejected.json`、`evidence/M03/m03-m06.json`、`evidence/qa/fixture-matrix.json` |
| **M07** | `./scripts/qa-m07-rollback.ps1 -RunId m07 -DbPort 13329 -WebPort 13003 -NoCollect -Json`：`started` 中断→backup 拒绝→重跑；`before_commit` 持锁 20 s 崩溃；回滚 3→2→1；重复/冲突/重放；回滚后导入 `EXTRA-1` 生成 v4；矩阵 13 组；隔离与停止 | 崩溃后旧版可见、无新版本、备份拒绝；重跑仅发布一次；回滚读数恢复旧版且 `snapshot_batch` 成员隔离；重复/冲突不发布；回滚后再导入 v4=当前成员+新批（不复活旧批）；矩阵 13 组通过；不触碰 `review01`/`restore01` | **1403/1403 通过，0 失败，0 警告**；`total_seconds=518.26`（phase0 213.10 / phase1 27.17 / phase2 17.66 / phase3 112.89 / phase4 68.77 / phase5 78.69）；回滚 3→2：validate 488/0、verify 343/343；回滚 2→1：validate 488/0、verify 352/352；改名副本 1101/0；conflict 1125/0；late-again 1136/0；`snapshot_log` 6 行 `log_id=[1,2,4,5,6,7]`（#1 PUBLISH None→1、#2 1→2、#4 2→3、#5 ROLLBACK 3→2、#6 ROLLBACK 2→1、#7 PUBLISH 1→4）；v4=golden+EXTRA-1=12 事件/7 工单/3 周（cutoff 06-08 09:00 北京）：06-08 期初 4、新增 2、解决 0、重开 0、期末 6、达标 0/到期 1（F）、待定 1（EXTRA-1）、超时 4（A,D,E,F）、`0/1 = 0.00%`；v4 物理 `ticket_event` 29,827 行、视图 12 事件；矩阵 13 组全过（见 §4 L2）；8 条偏差见 `m07-summary.json` | PASS（`REVIEW.md` §3.7） | `evidence/M07/`（68 文件：`m07-summary.json`、`m07-rollback.json`、`m07-hold-observation.json`、`m07-interrupt-*.json`、`m07-extra-v4.json`、`m07-snapshot-log.json`、validate/verify 文件、`rollback_extra.csv` 等）、`evidence/qa/fixture-matrix.json` |
| **M08** | `./scripts/verify-permissions.ps1 -RunId review02 -WriteRepoEvidence`；三角色独立会话：admin/analyst/viewer；检查集合/数据/卡片/看板/设置/自助查询 | 授权矩阵成立；viewer 仅“运营验收”只读、不能改卡片/看板/连接/管理员，不能自助 SQL；analyst 可改集合内卡片/看板、不能改管理员/连接/全局权限；All Users 与自定义组取并集且无写/自助；`ops_view_owner` 仅 10 表白名单 | 授权矩阵 **126/0**、`--access-only` **110/110**；viewer：`groups=[1,6]`、`collection_can_write=false`、`dashboard_can_write=false`、`/admin` 与 `/admin/settings` 被拒/重定向、`POST /api/collection` 403、native SQL 403、query-builder 400/403、`GET /api/database` 返回 `[]`；analyst：`groups=[1,5]`、`collection_can_write=true`、`dashboard_can_write=true`、对分析源可 native SQL、不能改管理员/连接/全局权限；admin：`groups=[1,2]`；`ops_view_owner` 10 表 SELECT 白名单 + 3 禁表被拒；`bi_reader` 仅 10 视图 SELECT；直连 MySQL 写 `ops_dw`/`ops_report` 被拒；`restore01` 同矩阵 126/0、110/110 | PASS（`REVIEW.md` §3.8） | `evidence/M08/verify-permissions.json`、`verify-metabase-access.json`、`setup-metabase.json`（3 文件）；`evidence/M09/` 角色 UI 断言；`evidence/M10/restore-restore01-verify-permissions.json` |
| **M09** | `node src/qa_browser.mjs --web-port 13000 --run-id review02 --expect big --out evidence/M09 --clean`：两视口 × 三角色；筛选、跳转、空态、last_used、只读 UI；截图非白/底部/布局断言 | 数字与 API/SQL 一致；K1–K8 点击数值跳转跟进清单并携带同筛选；S1 不跳转；1366 下无裁切、关键列可见；无未捕获异常/可见错误；截图非白；角色 UI 符合权限；空态/零分母正确 | **808/808 通过**（admin 494、viewer 246、analyst 68；每视口 404；较归档首轮 640 增加 168 项）；**48 图 48/48 非白**（`min_non_white_ratio=0.006485` ≥ 0.5%；`full_content_reaches_bottom 10/10`、`max_bottom_white_px=126` ≤ 260）；布局 **110/110**（1366/1920 与 `-full` 全过；S1 与跟进 9 表 `clientWidth=scrollWidth=946`、`@full 961`、`overflowX=0`）；06-01 全部 K1–K8=`4,1,2,1,4,"2/3 = 66.67%",1,1`、S1 10 列 7 行、华南+三组=`1,0,0,0,1,"1/1 = 100.00%",0,0`；07-20=`1,4180,0,0,4181,暂无到期样本,1,1473`；K1/K5 跳转 `/dashboard/7?...`（F0=`4,1,4,1,1,2,1`、F1 仅 `helpdesk:A`）；03-04 空态；viewer 只读、`/admin` 被拒；analyst 可编辑入口；`console_errors=6`（仅登录前 401）、`log_errors=88`、`http_errors=34`（401×6+403×28）、`exceptions=0`、unexpected 全 0；`last_used` 初始 admin 周报 `2026-03-04`/清单 `2026-06-01`、viewer/analyst 空=默认 `latest`；脚本先显式 `?week=latest` 归位再验无参默认 | PASS（`REVIEW.md` §3.9） | `evidence/M09/{browser-qa.json,console-errors.json,run.log,screenshots/}`（51 文件：48 图 + 3 记录） |
| **M10** | 备份 `./scripts/backup.ps1 -RunId review02`；恢复 `restore.ps1 -From review02 -To restore01 -DbPort 13327 -WebPort 13001 -VerifyExpect big -WriteRepoEvidence`；恢复后 validate/权限/access 复核 + 精简浏览器；性能 `perf_probe` | 备份三库+授权+恢复材料完整可校验；恢复独立实例不读旧库、先建定义者/账号再导入、同 JAR/同密钥、重绑数据源、看板数字一致；耗时如实记录；Q1/Q1b/Q2 达标 | 备份：`backup_id=20261228T114246Z`、**7.35 s**、`manifest_sha256=e4ca27f0…`、三库 dump 27,112,457/37,794/4,177,345 B、`ops_dw` 13 表+5 视图 107,018 行、`mb_app` 201 表+23 视图 5,979 行、quiesce 0/0、`read_only` on/verified/released、`metabase_stopped_for_backup=true`；恢复：默认首跑 **120.81 s**（不写仓库）、终跑 **127.50 s**（`repo_evidence.written=true`，`evidence/restore-restore01.json` 19,552 B；分步 precheck 0.70/初始化 5.15/引导 2.20/建账号 0.12/停引导 3.02/起 MySQL 2.31/导入 24.71/库校验 0.40/起 Metabase 21.77/重绑 2.80/verify 62.15/rebind_verify 62.27）；`pregrant_view_owner` 10/10；`root_definer_probe ok=true`；grants 重放 2/20/1/10/1、failures=[]；行数/视图/DEFINER 全 PASS；`source_instance_db_read=false`；`verify 291/291`、`validate 1175/0/0`、权限 126/0、access 110/110；浏览器 **370/370**（admin 247、viewer 123；22 图非白、布局 33/33+21/21；06-01/07-20/03-04/跳转锚点同 M09）；恢复后 `stop.ps1` 20:56 退出 0、无残留；性能：Q1 572.14 ms、Q1b 24.58 ms、Q2 75.97 ms | PASS（`REVIEW.md` §3.10） | `evidence/M10/`（43 文件：`backup-20261228T114246Z.json`、`backup-manifest.json`、`backup-grants-*.txt`、`restore-restore01*.json`、`perf.json`/`perf.md`、`restore-ui/` 25 文件等）、`evidence/restore-restore01.json`、`evidence/M10/restore-ui/` |

## 6. 边界与专项用例（B1–B10）

| 编号 | 用例 | 预期 | 终版覆盖 |
| --- | --- | --- | --- |
| B1 | 恰等于到期（P1 60 分、P2 240 分） | 达标（`<=`） | 离线单测 `test_rules_load.py`/`test_unit_core.py`；`validate` 逐桶 |
| B2 | 零分母周（`pending_only`/`pending` 2025-12-01） | “暂无到期样本”不显示 100%；待定 2、超时 0 | 矩阵 `pending_only` 146/0、`pending` 146/0 |
| B3 | 无数据周（03-04/2026-03-02） | K 卡 0/空、S1 单行 0、F0 全 0、F1–F6 0 行、F7 3 行；T1/T2 空范围提示 | `review02` M09 03-04 场景；矩阵 `boundary` 256/0 |
| B4 | F（06-08 00:00）跨周 | 只进 06-08 周，不进 06-01 | 矩阵 `boundary`/`custom_week`；`validate` 06-01 08 周集合 |
| B5 | 跨来源同号 | 各来源独立工单 | 夹具 `golden` 跨来源对；矩阵/`validate` |
| B6 | 外部 CSV（`-CsvPath`，SHA 非官方） | 不套官方 expected，按自洽对账 warning 不 fail | 离线 `test_remediation.py`（35 用例）；`validate` 逻辑 |
| B7 | 回滚后再导入不复活旧批 | v4=当前成员+新批（12 事件/7 工单/3 周） | `m07` attempt10 `m07-extra-v4.json`；06-08 周 0/1=0.00% |
| B8 | 只待定周专项浏览器截图 | 未单独制作；由矩阵 `pending_only` + 07-20 零分母 UI + 03-04 空态 + B10 覆盖 | `REVIEW.md` §3.5 遗留说明；`docs/uat.md` 本节 |
| B9 | 回滚实跑与页面读数 | 回滚 3→2→1 后旧版数字/清单恢复；`snapshot_batch` 不变；回滚后无独立 UI 截图 | `m07` attempt10：validate 488/0、verify 343/343 与 352/352；快照日志 #5/#6；UI 画面由 validate/verify/API 断言覆盖（`REVIEW.md` §3.7） |
| B10 | 无匹配站点/团队筛选 | 20 卡 `completed` 无 error；K 值 0、K6 暂无；S1 1 行；F1–F6 0 行；F7 3 行 | `evidence/M05/m05-b10-filter-empty.json`（34/34，两场景各 17） |

## 7. 证据规范与最终入仓状态

| 项目 | 终版状态 |
| --- | --- |
| 证据写入约定 | `setup-metabase.ps1`、`verify-permissions.ps1`、`restore.ps1`、`backup.ps1` 默认只写 `<home>/logs` 或 `<home>/evidence`（不写仓库）；显式 `-WriteRepoEvidence`（restore 为 `--write-repo-evidence`）才写仓库；入仓统一由 `collect_evidence.py` 白名单复制+脱敏，再 `make-manifest.ps1` 生成 `SHA256SUMS.txt` 与 `evidence/manifest/manifest.json`。 |
| 收集 | `python -m src.collect_evidence --run-id review02 --restore-run restore01`：copied=109、scanned=122、changed=92、`redactions={paths:897,secrets:0,fields:0}`；新增两文件 `evidence/tests/requirements-hash-install.txt`、`evidence/tests/autocrlf-clone.txt`（`tests` 1→3）已纳入；`--sanitize-only` 将 `evidence/M07/rollback_extra.csv` 纳入扫描后 changed=0。 |
| 入仓计数（193 文件） | `evidence/M01` 8、`M02` 7、`M03` 4、`M05` 1、`M06` 1、`M07` 68（67 个 `m07-*` + `rollback_extra.csv`）、`M08` 3、`M09` 51、`M10` 43（18 顶层 + `restore-ui/` 25）、`qa` 1、`tests` 3（`offline-unittest.txt`、`requirements-hash-install.txt`、`autocrlf-clone.txt`），加根 `evidence/restore-restore01.json` = **121**（`INDEX.json` 只列非图片清单）；加 70 张 PNG（M09 48 + restore-ui 22）、`INDEX.json` 与 `manifest.json`，目录共 **193** 个文件。 |
| 索引与完整性 | `evidence/INDEX.json`：`generated_at_utc=2026-12-28T13:38:29Z`、run_id=review02、restore_run=restore01、files=121、sanitized_files=122、`self_entry=false`；`SHA256SUMS.txt` 与 `evidence/manifest/manifest.json` 由 `make-manifest.ps1 -RunId review02` 生成（`REVIEW.md` §6）。 |
| 隐私 | 全 evidence 文本扫描用户目录路径 0 命中；M08 仅 `setup-metabase.json`/`verify-metabase-access.json`/`verify-permissions.json` 3 个文件（整改后不再写 `.log` 证据文件）；`docs/` 与 `weekly-review.md` 无个人用户名路径、无口令/密钥/nonce 字面值。 |
| 脱敏表示 | 证据中运行时根写作 `<SERVICE_OPS_HOME>`、仓库根写作 `<REPO_ROOT>`、用户目录写作 `<USERPROFILE>`；不包含备份包、`credentials.backup.json` 中的明文口令、加密密钥或管理员口令。 |

## 8. 验收结论表

| 项目 | 填写 |
| --- | --- |
| 执行人 | lead（AI 助手，按用户计划执行） |
| 日期 | 2026-12-28 |
| 环境 | `review02`（13326/13000，big v3）；`restore01`（13327/13001）；`m07`（13329/13003）；三实例均已于收尾停止 |
| 用例统计 | **PASS 10 / FAIL 0 / BLOCKED 0 / NOT_RUN 0**（M01–M10；`REVIEW.md` §0、§3.1–3.10） |
| 结论 | **通过**：M01–M10 全部满足预期，整改项 DEF-01..10/RISK-01..03 落实并复验；关键数字与人工答案一致，守恒差 0，权限正反例成立，恢复实例独立可查。 |
| 遗留与限制 | ① Q1 latest 残余 81 桶物化约 0.57 s（达标，两段式优化留后续）；② Windows 无优雅停 Metabase 入口，`taskkill /F` 为实测方式（`CREATE_BREAKAWAY_FROM_JOB` 受限时回退并记录）；③ viewer 在 OSS 0.66 采用 `view-data=unrestricted`+`create-queries=no` 折中（已保存卡片可跑、自助被拒）；④ S1 不提供点击跳转；⑤ `last_used` 记忆上次筛选；⑥ 首次启动完成迁移约 2–4 分钟；⑦ 回滚后无独立 UI 截图（由 validate/verify/`snapshot_log`/API 覆盖）；⑧ 首次恢复因 DEF-07 报错 1356，已由 `_pregrant_view_owner_for_restore`（10 表预授权）修复并复验；详见 `REVIEW.md` §4/§7。 |
| 用户/主管确认 | 仅确认合成数据可用性与口径；不推断真实绩效。 |
| 复核 | 待用户确认与独立验收人另建报告（独立环境按 `README.md` 复现；`REVIEW.md` §8 为复现入口）。 |
| 关联记录 | `REVIEW.md`（终稿）、`evidence/INDEX.json`、`evidence/manifest/manifest.json`、`SHA256SUMS.txt`、`evidence/M09/`、`evidence/M07/`、`evidence/M10/`、`evidence/restore-restore01.json`。 |

## 9. 收尾与已核定事项

### 9.1 已核定的口径与偏差（归档说明）

1. **`import.ps1` 退出码**：0=批次已处理并落账（`committed`/`duplicate`/`rejected`）；1=运行/参数/前置校验等失败；3=注入中断（`-CrashStage`）。M03/M06 的业务拒绝退出码为 0，与“失败非零退出”计划口径的差异已在 `REVIEW.md` 如实登记。
2. **配置侧**：`config/cards.json` 无 S1 `link_to`、`click_behavior_dashcards=8`（仅 K1–K8）；`docs/dashboard.md` 与实现一致。
3. **`ops_view_owner` 白名单**：`dim_site`、`dim_team`、`import_batch`、`ticket_event`、`snapshot_version`、`published_snapshot`、`weekly_period`、`weekly_ticket`、`snapshot_log`、`snapshot_batch` 共 10 表 SELECT；排除 `raw_event`、`reject_row`、`schema_migration` 与 `q_*`；另保留对 10 个 `ops_report` 视图 SELECT。
4. **M07 `v4` 语义（DEF-03）**：回滚到 v1 后再导入 `EXTRA-1` → v4 = v1 成员批次（golden 11 事件）+ EXTRA-1（1 事件）= 12 事件 / 7 工单 / 3 周；物理 `ticket_event` 保留 29,827 行（旧批审计）；06-08 周 `0/1 = 0.00%`（F 到期未回复）、待定 1（EXTRA-1）、超时 4（A,D,E,F）；旧实现“回滚后 v4 含 29,827 事件/06-01 D 回复复活”已作废。
5. **`snapshot_log` 6 行 `log_id=[1,2,4,5,6,7]`**：`log_id=3` 空号因 `before_commit` 崩溃事务内自增被回滚消耗；属正常自增语义。
6. **恢复首次失败与修复**：DEF-07 后首次 `restore` 导入 `ops_report` 报 `ERROR 1356`（`ops_view_owner` 无底表 SELECT）；修复为 `runtime.py` `_pregrant_view_owner_for_restore` 在导入 `ops_report` 前以 root 对 10 表逐表 GRANT SELECT（10/10）；重跑成功。归档首次 rebind 失败 `RSA public key is not available client side` 因 `rebind_datasource.py` 覆盖 `additional-options` 丢失 `allowPublicKeyRetrieval=true`，已修复为保留既有 details 并在空时默认该参数。
7. **`last_used`**：Metabase 0.66 按用户+看板保存 `last_used_param_values` 并覆盖默认值；`review02` 终轮初始 admin 周报 `2026-03-04`/清单 `2026-06-01`，viewer/analyst 为空（=默认 `latest`）；先显式 `?week=latest` 归位后再验无参默认；`restore01` 继承备份时点（07:23:42Z 前）admin 的 `2026-03-04`。属产品行为，非数据错误；验收/演示请显式传参。
8. **M09 首轮失败归档**：整改前首轮 `M09-20261228065633` 曾 309/295/14（14 项失败由 DEF-01/05 等导致）；整改后终轮 `review02` 808/808 不再出现；首轮仅作归档。
9. **实例收尾**：`review02` 备份后已停止；`restore01` 20:56 停止、端口释放、无残留；`m07` 20:51 停止、无残留；收尾时 13326/13000/13327/13001/13329/13003 全空闲。
10. **README 与脚本参数**：以仓库 `README.md` 与脚本 `-?` 为准；本轮统一了 `-WriteRepoEvidence` 默认不写仓库的表述。

### 9.2 DEF/RISK 整改映射（终版）

| 编号 | 问题 | 终版落实与复验 | 证据 |
| --- | --- | --- | --- |
| DEF-01 | 普通截图纯白/无像素断言 | `qa_browser.mjs` 改 `fromSurface` + 非白断言 + `-full` 底部断言；`review02` 48/48 非白、`restore-ui` 22/22；`-full` 10/10 底部达标 | `evidence/M09/browser-qa.json`（`screenshot_analysis`）、`evidence/M10/restore-ui/browser-qa.json` |
| DEF-02 | 行尾/许可/依赖可重建 | `.gitattributes`（`* text=auto eol=lf`，PS1 CRLF，关键文本 LF，二进制标记）、`LICENSE`（MIT）、`config/requirements.txt`（4 包版本 + wheel SHA256）；提交前 `git add -A` 后 `git add --renormalize .`（Git 2.54 合并写法遇已删除文件报 stat 错误，见 `REVIEW.md` §4 第 22 条）；`core.autocrlf=true` 全新 clone 复验 **144 tests OK**（12.814 s，exit 0；LF/CRLF 抽查符合规则）；`--require-hashes` 四包实测安装退出 0 | `.gitattributes`、`LICENSE`、`config/requirements.txt`、`evidence/tests/autocrlf-clone.txt`、`evidence/tests/requirements-hash-install.txt`、`REVIEW.md` §2.5/§4/§6 |
| DEF-03 | 回滚后再导入污染旧版本 | `003_snapshot_batch.sql` 成员表 + `ticket_event` 唯一键 `(batch_id,source,event_id)` + 视图按成员批次过滤；`m07` v4=12 事件/7 工单/3 周、06-08 `0/1=0.00%`；`validate` 校验每版本成员与版本内唯一 | `sql/migrations/003_snapshot_batch.sql`、`evidence/M07/m07-extra-v4.json`、`evidence/M07/m07-summary.json`、`evidence/qa/fixture-matrix.json` |
| DEF-04 | 证据脱敏漏网（4 反斜杠转义路径） | `collect_evidence.py` 增 raw/POSIX/2×/4× 反斜杠与通用用户目录正则；重洗旧 M07 两文件；终版全 evidence 文本扫描用户目录路径 0 命中 | `evidence/INDEX.json`、`REVIEW.md` §5 |
| DEF-05 | 1366 宽表格裁切与窄列 | `config/cards.json` F3/F4/F5/F6 全宽堆叠；SQL 精简：S1 12→10 列、F1/F2/F3/F5/F6 9 列、F4 7 列（明细省团队列、团队筛选仍生效）；`review02` 布局 110/110、S1/F2 右缘 1302.9 ≤ 1303 | `config/cards.json`、`sql/cards/*.sql`、`evidence/M09/browser-qa.json` |
| DEF-06 | S1 性能瓶颈 | `S1_conservation.sql` 改 V10（单次 `v_weekly_summary` + 周条件下推）；Q1 latest 572.14 ms（旧 1784.66 ms，3.12×）、Q1b 24.58 ms（84.47×）、Q2 75.97 ms | `evidence/M10/perf.json`、`perf.md` |
| DEF-07 | `ops_view_owner` 库级 SELECT 过宽 | 10 表白名单 SELECT + 3 禁表反例；恢复时 `_pregrant_view_owner_for_restore` 10/10；`verify_permissions` 126/0、`restore01` 126/0 | `src/db.py`、`src/migrate.py`、`evidence/M08/verify-permissions.json`、`evidence/M10/restore-restore01.json` |
| DEF-08 | 脚本默认写仓库证据 | `setup-metabase.ps1`/`verify-permissions.ps1`/`backup.ps1`/`restore.ps1` 默认只写 `<home>`；`-WriteRepoEvidence` 双向验证（默认 `written=false`、显式 `written=true`）；入仓统一 `collect_evidence` | `evidence/restore-restore01.json`（`repo_evidence`）、`evidence/M08/setup-metabase.json`、`REVIEW.md` §2.5 |
| DEF-09 | `--initialize-insecure` 原因与失败清理 | 文档与运行时说明：空密码 root 仅引导窗口、仅监听 127.0.0.1、随即设随机强密码并停库；`bootstrap_shutdown` 2.73 s；失败即清理半成品实例 | `docs/runtime.md`、`src/runtime.py`、`evidence/M10/restore-restore01.json` |
| DEF-10 | 死代码/异常路径/注释不一致 | 清理 `rules.py:205`、`_ticket_key`、`setup_access.py` 空 if、`setup_metabase.py` `if False`、`qa_m03_m06.py` 异常类型、`load.py` 4 处 `except: pass` 改显式 WARNING；外部 CSV 自洽 warning（不 fail）由 `test_remediation.py` 与 runbook §4.1 覆盖 | `REVIEW.md` §2.5、`tests/test_remediation.py`、`docs/runbook.md` §4.1 |
| RISK-01 | 依赖 wheel 完整性/离线重建 | `requirements.txt` 固定 4 包版本 + wheel SHA256；`provision-runtime.ps1` 改为 `pip install --require-hashes --no-deps --index-url https://pypi.org/simple --target ... -r config/requirements.txt`（本机默认 pip 镜像缺 PyMySQL 1.2.4，故显式 PyPI）并支持 `-VerifyOnly`；实测四包按哈希安装退出 0；最终 pydeps 四项 present | `config/requirements.txt`、`scripts/provision-runtime.ps1`、`evidence/tests/requirements-hash-install.txt`、`evidence/M01/`、`REVIEW.md` §2/§4 |
| RISK-02 | 许可/Node 版本/Job 限制 | `LICENSE`（MIT）；Node ≥22（本机 v24.21.0、验收人 v22.19.0 兼容内置 WebSocket/fetch、无 npm 依赖）；`CREATE_BREAKAWAY_FROM_JOB` 受限时 `fallback=true` 用 `CREATE_NEW_PROCESS_GROUP|DETACHED_PROCESS` 继续，不全局杀进程 | `LICENSE`、`REVIEW.md` §2.5/§4、`docs/runtime.md` |
