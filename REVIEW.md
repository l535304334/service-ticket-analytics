# REVIEW — 独立验收审阅记录（M01–M10）

> 本文件按计划书 §6 与独立验收指令登记：每个验收项给出状态（PASS / FAIL / BLOCKED / NOT_RUN）、环境、命令或操作、预期、实际、证据位置与遗留问题；并分别报告 Python 离线测试、真实 MySQL、浏览器验收与恢复结果。所有结果来自本机 2026-12-28 的实际运行，不含推测性「已通过」。
> 首轮交付提交 `5a0ed1b` 的验收记录是历史基线；**本文为整改轮（独立验收问题清单 DEF-01..DEF-10 / RISK-01..RISK-03）修复后的最终复验记录**，全部数字取自整改后重新初始化（`-Fresh`）的新实例 `review02`、由其备份恢复的 `restore01`，以及独立中断/回滚演练实例 `m07`。证据文件已脱敏（`<SERVICE_OPS_HOME>` / `<REPO_ROOT>` / `<USERPROFILE>`，无口令/密钥/备份包）；原始运行产物在仓库外 `<home>/evidence/`，入库副本见 `evidence/`（清单位于 `evidence/INDEX.json` 与 `SHA256SUMS.txt`）。

## 0. 结论摘要

| 项 | 结果 | 关键证据 |
|---|---|---|
| M01 新环境启动、重启 | PASS | `evidence/M01/`、`evidence/M02/validate-*.json` |
| M02 导入 A～F 与两看板 | PASS | `evidence/M02/`、`evidence/M09/` |
| M03 重复文件/改名/同键异内容 | PASS | `evidence/M03/` |
| M04 乱序补录 D 重放 | PASS | `evidence/M02/validate-late.json`、`evidence/M03/` |
| M05 只待定/无数据/跨周边界 | PASS | `evidence/qa/fixture-matrix.json`、`evidence/M05/`、`evidence/M09/` |
| M06 未创建先解决/时区/缺字段 | PASS | `evidence/M06/`、`evidence/qa/fixture-matrix.json` |
| M07 切换前中断与重放/回滚 | PASS（独立实例 m07） | `evidence/M07/` |
| M08 查看者/维护者权限 | PASS | `evidence/M08/`、`evidence/permissions/` |
| M09 1366×768 与 1920×1080 浏览器验收 | PASS | `evidence/M09/`（808 项检查、48 图） |
| M10 万单数据、性能与空白实例恢复 | PASS | `evidence/M10/`（perf、backup、restore、restore-ui） |

- 统计：**PASS 10 / FAIL 0 / BLOCKED 0 / NOT_RUN 0**（共享开发机的环境波动与调试过程见 §4 如实记录）。
- 整改项：独立验收问题清单 13 项（DEF-01..DEF-10、RISK-01..RISK-03）全部落实并复验，对照表见 §2.5。
- 核心结论：原版 Metabase OSS v0.66.3（JAR 内部构建 v0.66.3.4）在独立 JDK 25 / MySQL 8.4.7 上运行，未改源码、未改系统环境；数据经批次导入后以不可变快照版本发布（`snapshot_batch` 记录每版成员批次，事件物理表只追加），迟到数据生成新版本而非改写旧版本；首响达标率、守恒、待定、超时与跟进清单口径与人工手算一致；角色与底表权限边界经真实登录与 API 探测验证，`ops_view_owner` 仅对白名单 10 张底表有 SELECT；备份→新实例恢复（先表级预授权再导入定义者视图）→重绑分析源→看板/版本/角色复核在空白数据目录上完成；性能目标达成（S1 周报汇总 latest 中位 572.14 ms < 1 s，显式周 24.58 ms；F2 明细 75.97 ms）。

## 1. 验收环境与版本

| 组件 | 实际值 | 证据 |
|---|---|---|
| 操作系统 | Windows 11（10.0.26200），i5-13500HX（20 线程），15.7 GiB RAM（共享开发机，运行期可用内存约 1.2–2.5 GiB）；系统 ANSI 代码页 CP932 且主机名含中文 | `evidence/M10/perf.md`、`evidence/M01/preflight.txt` |
| Metabase | 原版发布 JAR v0.66.3（JAR 内部构建 v0.66.3.4，hash 109866b，2026-12-24；JAR SHA256 `0118a2f1…ee3426`），源 URL 与 SHA256 见 `versions.lock`；官方未提供独立 SHA256/ASC 校验文件，已如实记录 | `evidence/M01/instance-review02.json`、`evidence/M01/preflight.txt` |
| JVM | Eclipse Temurin JDK 25.0.5.1+2（便携，未改系统 Java 17/8）；`-Xmx1400m`；因 CP932/中文主机名导致 Quartz 取不到 instance id，运行时对每个 JVM 加 `-Djdk.net.hosts.file=<instance>/metabase/hosts-java`（不改系统 hosts/DNS） | `evidence/M01/metabase-env-review02.json`、`evidence/M01/preflight.txt`、§4 |
| MySQL | 8.4.7 便携实例（`<home>/tools/mysql-8.4.7-winx64`，独立 datadir；两阶段引导：首次 `--initialize-insecure` 用不带 `skip-name-resolve` 的 `my.bootstrap.ini` 建账号，正式运行 `my.ini` 启用 `skip-name-resolve`；未触碰系统 MySQL 8.0.42） | `evidence/M01/my-review02.ini`、`evidence/M01/instance-review02.json` |
| Python | 3.13.4；PyMySQL 1.2.4（模块 `__version__` 兼容值 2.2.8）、cryptography 46.0.3、cffi 2.1.1、pycparser 3.12 装于 `<home>/pydeps`（`requirements.txt` 含版本与 wheel SHA256，`pip install --require-hashes --no-deps --index-url https://pypi.org/simple` 已实测重建；未改系统 Python） | `requirements.txt`、`evidence/M10/perf.md`、`evidence/tests/requirements-hash-install.txt`、`versions.lock` |
| 浏览器/Node | Chrome 159.0.8154.113（headless=new，CDP）；Node v24.21.0 内置 WebSocket/fetch，无 npm 依赖 | `evidence/M09/run.log`、`evidence/M09/browser-qa.json` |
| 节点 | 单机；全部服务仅监听 `127.0.0.1`；review02 = MySQL 13326 / Metabase 13000；restore01 = 13327 / 13001；m07 = 13329 / 13003 | `evidence/M01/preflight.txt`、`evidence/M10/`、`evidence/M07/` |
| 数据 | `golden`（11 行）、`late`（1 行）、`big`（29826 行；seed=20260601；10507 个不同 `(source,ticket_id)`；3 站点；8 完整周 + 07-20 部分周） | `fixtures/*/EXPECTED.md`、`evidence/M02/` |

> `review02`：实例 UUID `76eeffdb-49ec-4d2f-bf37-d729c24a3e1a`，MySQL `@@server_uuid` `c2242c3d-02a8-11f2-b3b8-644ed7084b60`（`<home>/instances/review02/instance.json`）。
> `restore01`：实例 UUID `6ad14024-c7e0-4883-92ea-7e46dd86b5ab`，MySQL `@@server_uuid` `da8d4ac6-02b6-11f2-8c7f-644ed7084b60`（与源实例不同，证明是全新空实例）。
> `m07`：独立演练实例（13329/13003），首次 `-Fresh` 初始化，用于 M07 中断/回滚/重放演练，不触碰其他实例与外部项目进程。

## 2. 测试分层结果

### 2.1 Python 离线测试（不依赖 MySQL/Metabase）

- 命令：`python -m unittest discover -s tests`（仓库根，`PYTHONUTF8=1`）
- 结果：**Ran 144 tests in 8.698 s — OK**（0 失败 0 跳过；最终代码收尾运行，共享机多次运行 8.7–11 s；证据文件即该次结果，captured 2026-12-28T12:57:04Z）。组成：`test_unit_core.py` 14（时间/周界/迁移切分/哈希/配置）、`test_offline_generate.py` 47（10 组夹具生成、确定性与自检、人工预期）、`test_rules_load.py` 48（批次规划/整批隔离/重复冲突/物化/聚合/守恒/校验器纯函数，跨 10 组夹具）、`test_remediation.py` 35（整改回归：snapshot_batch 成员、DEF-07 授权白名单、脱敏、列口径、死代码/异常路径等）。生成器与 SQL/视图不共享口径实现，人工预期独立手算。
- 证据：`evidence/tests/offline-unittest.txt`；`core.autocrlf=true` 全新 clone 复验 **Ran 144 tests in 12.814 s — OK**（exit 0；`README.md`/`src/runtime.py`/`S1_conservation.sql` 全部 LF、`scripts/start.ps1` 81 对 CRLF；`evidence/tests/autocrlf-clone.txt`）。

### 2.2 真实 MySQL（8.4.7）

| 检查 | 结果 | 证据 |
|---|---|---|
| 固定样本矩阵（13 组：golden、golden+late、重复重导、pending_only、boundary、custom_week、conflict 后置/独立、bad_mixed 空库、pending、edge、big 独立、golden+late+big；在整改后代码上、m07 实例 MySQL 执行，run_id=m07-matrix） | **13/13 组通过**，各组 validate 0 失败：golden **376**、golden_late **394**、duplicate_reimport **387**、pending_only **146**、boundary **256**、custom_week **261**、conflict_after_golden **401**、conflict_standalone（无发布断言通过）、bad_mixed_empty **88**、pending **146**、edge **263**、big_standalone **1024**、golden_late_big **1060** | `evidence/qa/fixture-matrix.json` |
| review02 导入链（golden→late→big）逐夹具 validate | golden **376**/0/0、late **394**/0/0、big **1060**/0/0（3 批）；M03/M06 的 4 个不发布批次（batch 4–7）之后复跑 big 为 **1175**/0/0（7 批） | `evidence/M02/validate-*.json`、`evidence/M03/m03-m06.json` |
| 质量视图（整改后每版本口径） | `q_conservation` 无 `ok=0` 行；`q_ticket_meta` 无不一致；每版本事件数按 `snapshot_batch` 成员统计并与 `snapshot_version.event_count` 一致；版本内 `(source,event_id)` 唯一；`ticket_event` 每行必属某版本、`snapshot_batch` 仅引用 committed 批次 | 各 validate 报告 `quality` 段 |
| 账号与授权矩阵（`verify_permissions.py`，DEF-07 后） | **126 项检查 0 失败**：root 仅 localhost；`ops_migrate` 仅 ops_dw/ops_report + `SET_ANY_DEFINER`；`ops_loader` 仅 ops_dw DML 无 DDL；**`ops_view_owner` 仅白名单 10 表 SELECT（dim_site/dim_team/import_batch/ticket_event/snapshot_version/published_snapshot/weekly_period/weekly_ticket/snapshot_log/snapshot_batch）+ 所定义 10 视图 SELECT，无库级/写/DDL/全局授权，且对 `raw_event`/`reject_row`/`schema_migration` 的 SELECT 被拒**；`bi_reader` 仅 10 个 ops_report 视图 SELECT（无底表/写/DDL）；`mb_runtime` 仅 mb_app；10 个视图 DEFINER=`ops_view_owner@127.0.0.1` | `evidence/M08/verify-permissions.json`、`evidence/M08/verify-metabase-access.json` |
| 数据质量/隔离（M06） | 未创建先解决、错误时区、缺字段、同键异内容、属性中途变更等行逐行给出 row_no + error_code；合法同行被整批阻断不发布；拒绝批不改变发布指针；空库坏批后仍为空态 | `evidence/M06/`、`evidence/qa/fixture-matrix.json` |

### 2.3 浏览器验收（真实 Chrome + 真实看板）

- 环境：真实 review02 实例（13326/13000，v3 big；看板 ID：主管周报 **6** / 跟进清单 **7** / 集合「运营验收」5；脚本按名称发现，不硬编码 ID），Chrome 159.0.8154.113（headless=new，独立临时 profile，经 Node v24.21 内置 WebSocket 走 CDP），无需 npm 依赖；浏览器启动参数不再带 `--hide-scrollbars`（避免隐藏滚动条造成假性 15px 溢出）。
- 命令：`node src/qa_browser.mjs --web-port 13000 --run-id review02 --expect big --out evidence/M09 --clean`（只读浏览：不写数据、不改卡片/看板；admin/viewer/analyst 三个独立浏览器会话；1366×768 与 1920×1080 两视口；运行 19:36:20–19:42:22，约 6 分 02 秒）。
- 结果：**808 项检查全部通过（808/808，0 失败；admin 494、viewer 246、analyst 68；每视口 404）**；48 张截图（38 张常规视口图 + 10 张全看板 `-full.png`）；`shot_non_blank 48/48`、`shot_dashboard 40/40`、`shot_full_bottom 10/10`、`non_dashboard 8/8`（最低非白占比 0.65%）；布局断言 `layout_1366=34/34`、`layout_1920=34/34`、`layout_full_1366=21/21`、`layout_full_1920=21/21`（110 条，全部表 `scrollWidth==clientWidth`、无裁切；全宽容器 946px、`-full` 961px）；未捕获异常 = 0、可见错误文本 = 0；良性记录：console error 6 条（6 个登录场景登录前 `/api/user/current` 401 探测输出对象日志）、log error 88 条（CSP inline handler 54 + 401×6 + 403×28）、HTTP 4xx 34 条（401×6 + 403×28），均逐条归入良性类别，明细见 `evidence/M09/console-errors.json`。
- 锚点：06-01 全部 K1=4/K2=1/K3=2/K4=1/K5=4/K6="2/3 = 66.67%"/K7=1/K8=1；S1 10 列 7 行守恒（全体 期初1/新增4/解决2/重开1/期末4/是否通过=是/达标分子2/到期分母3/首响达标率 66.67%；站点华东 1/2/1/0/2/1/1/100.00%，华北 0/1/1/1/1/0/1/0.00%，华南 0/1/0/0/1/1/1/100.00%；团队一组同华东、二组同华北、三组同华南；差异=0 的校验保留在 SQL 注释与 `q_conservation` 质量视图中）；华南站点+实施三组 K1=1/K2=0/K3=0/K4=0/K5=1/K6="1/1 = 100.00%"/K7=0/K8=0；07-20 零分母 K1=1/K2=4180/K3=0/K4=0/K5=4181/K6="暂无到期样本"/K7=1/K8=1473；2026-03-04 无快照周为空态；K1/K5 数值点击跳转到跟进清单并携带同条件（`/dashboard/7?week=2026-06-01&site=全部&team=全部`；F0=4/1/4/1/1/2/1，F1 仅 helpdesk:A，F2 4 行，F3 4 行，F4 3 行，F5 1 行，F6 1 行，F7 3 行）；viewer 只读（无写入口、collection/看板 `can_write=false`、`/admin` 重定向、`POST /api/collection` 403）、analyst 可编辑（`EDIT_DASHBOARD=true`、`can_write=true`、可见编辑入口与「编辑问题」）；`last_used` 机制已记录并归位（见 §3.9）。
- 证据：`evidence/M09/browser-qa.json`（808 项检查、`api_crosscheck`、`table_layout`、`screenshot_analysis`、`last_used_initial`、`dashboard_ids`）、`evidence/M09/console-errors.json`、`evidence/M09/run.log`、`evidence/M09/screenshots/`（48 张，含 10 张 `-full.png`：主管周报 1366×1542 / 1920×1542；跟进清单 1366×2738 / 1920×2738）。

### 2.4 恢复结果（备份 → 空白实例 → 重绑 → 复核）

- 备份：`./scripts/backup.ps1 -RunId review02` → exit 0，备份 ID `20261228T114246Z`，总耗时 7.35 s（停 Metabase 3.51 / quiesce 0.12 / inventory 0.68 / dump 2.75 / unquiesce 0.09）；三库 dump 体积 ops_dw 27,112,457 B、ops_report 37,794 B、mb_app 4,177,345 B；manifest 文件 SHA256 校验通过；覆盖 13 表 + 5 视图 107,018 行（ops_dw）；含 7 账号 grants 快照、`recovery/account_rebuild.md`、`recovery/credentials.backup.json`（`root_password_included=false`）、`recovery/metabase_admin.backup.json` 与加密密钥指纹；备份包位于 `<home>/backups/review02/20261228T114246Z/`，不进入仓库/报告包；Metabase 停止后保持停止（`metabase_stopped_for_backup=true`，备份期间写已暂停、`active_imports=0`）。
- 恢复（DEF-07 回归修复后，两次）：
  - **默认模式首跑**（20:04，不带 `-WriteRepoEvidence`）：`./scripts/restore.ps1 -From review02 -To restore01 -DbPort 13327 -WebPort 13001 -VerifyExpect big` → exit 0，ok=true，总耗时 **120.81 s**；`repo_evidence.requested=false / written=false`（验证 DEF-08：默认不写仓库证据），报告仅在 `<home>/evidence/restore-restore01.json`。
  - **终跑（入仓证据）**（20:54–20:55，带 `-WriteRepoEvidence`）：同一命令追加 `-WriteRepoEvidence` → exit 0，ok=true，总耗时 **127.50 s**（precheck 0.70 / 初始化空 datadir 5.15 / 引导 2.20 / 建账号 0.12 / 引导停库 3.02 / 启动 MySQL 2.31 / 导入三库 24.71 / 数据库校验 0.40 / 启动 Metabase 21.77〔v0.66.3.4〕/ 重绑 2.80 / verify_metabase 62.15 / rebind_verify 62.27）；`repo_evidence.requested=true / written=true`，仓内副本 `evidence/restore-restore01.json`（19,552 B，路径已掩码；home 原报告 19,482 B）。
  - `verification.db ok=true`：`table_row_counts_match_manifest`、`views_match_manifest`、`view_definers_match_manifest`、`service_account_grants_match_backup` 均 true；`row_totals` ops_dw 107,018 / ops_report 0 / mb_app 5,979；`table_counts` 13/0/201、`view_counts` 5/10/23。`verification.metabase`：`admin_role=admin`、`card_count=59`（含 Metabase 自带样例；本项目 20 卡在内）、`dashboard_count=3`（含 E-commerce Insights；本项目 2 看板在内）、数据源 id 2 port 13327、`verify_ok=true`/full **291/291**、state v3 big（10,507 工单/29,826 事件/9 周）。
  - 原实例 review02 在恢复前已完全停止（`source_instance_db_read=false`）；使用同一 JAR 与同一加密密钥指纹；新实例 `@@server_uuid` 与源不同。
- 空白实例复核：三库行数/表/视图与 backup manifest 一致；view definer/security 匹配；`grants_replayed`（ops_migrate 2、ops_view_owner 20、ops_loader 1、bi_reader 10、mb_runtime 1）无失败；`_pregrant_view_owner_for_restore` 在导入 ops_report 前对 ops_dw 10 表预授 SELECT（10/10，0.07 s），`view_owner_pregrant` PASS；终跑后（20:55）在 `restore01` 上复跑 `validate --run-id restore01 --port 13327 --fixture big` **1175/0/0**、MySQL 权限矩阵 **126/0**、Metabase 访问边界 **110/110**、完整 `verify_metabase` **291/291**（state v3 big、10,507 工单/29,826 事件/9 周；证据 `evidence/M10/restore-restore01-{validate-big,verify-permissions,verify-metabase-access,verify-metabase}.json`）；重绑后数据源端口 13327；`stop restore01` exit 0，`residual_processes=[]`、端口全部释放；精简浏览器复核（`evidence/M10/restore-ui`，run_id=restore01-ui，1366×768、admin+viewer，20:06:53–20:09:33）**370/370 项通过**、22 张截图（17 常规 + 5 张 `-full`：1366×1542 / 1366×2738）、`layout_1366=33/33`、`layout_full_1366=21/21`、22/22 非白、锚点 06-01/华南+三组/07-20/03-04 空态/K1·K5 跳转/viewer 只读全部一致。
- 备份与恢复中的如实偏差：① Metabase 在 Windows 以 `taskkill` 强制停止（无优雅停 REST），MySQL 走 `mysqladmin shutdown` 干净停；② 引导时给 `root@127.0.0.1` 授 `SET_ANY_DEFINER` 的警告回退由 `ops_migrate` 建立定义者视图，结果正确（本次恢复 `root_definer_probe ok=true`，三库均 root 导入）；③ 首跑恢复因 DEF-07 后 `ops_view_owner` 无库级 SELECT 而 `CREATE VIEW` 报 1356，已加导入前表级预授权修复（详见 §4）；④ 备份中的 app db 保留用户 `last_used_param_values`（首轮备份曾含 2026-03-04），恢复后首次无参打开可能显示记忆周次，显式 `?week=latest` 即归位——属用户偏好随备份保留，非数据缺陷。

### 2.5 整改项（独立验收问题清单）落实与复验

| 编号 | 问题 | 整改落实 | 复验证据 |
|---|---|---|---|
| DEF-01 | 普通截图白/空白 | `qa_browser.mjs` 截图改 `captureScreenshot({format:'png',fromSurface:true})`（不再用 clip），每张图加非白断言（主内容区 y>=52 非白像素≥0.5%），`-full` 另判底部留白≤260 px | review02 48/48 非白、restore-ui 22/22；`evidence/M09/browser-qa.json`（`screenshot_analysis`/`screenshot_health`） |
| DEF-02 | 仓库文本换行/授权/依赖可重建 | 新增 `.gitattributes`（`* text=auto eol=lf`、`*.ps1 text eol=crlf`、关键文本 eol=lf、二进制标记）、`LICENSE`（MIT，覆盖仓库原创；不覆盖第三方 JAR/工具）、`requirements.txt`（4 包==版本 + wheel SHA256，`--require-hashes` 可离线重建）；commit 前 `git add -A` 后 `git add --renormalize .`；`core.autocrlf=true` 新 clone 144 tests OK | 仓库根文件、`docs/runbook.md`、`versions.lock`、`evidence/tests/requirements-hash-install.txt`（`--require-hashes` 四包实测安装，退出 0）、`evidence/tests/autocrlf-clone.txt`（autocrlf clone 144 tests OK）、§6 |
| DEF-03 | 回滚后再导入污染旧版本（成员批次/唯一键） | 新迁移 `003_snapshot_batch.sql`：`snapshot_batch(snapshot_version,batch_id)` 成员表；`ticket_event` 唯一键改为 `(batch_id,source,event_id)`（增普通索引 `(source,event_id)`）；`load.py` 从当前指针版本成员加载历史事件并在发布时复制成员 + 新批；`v_ticket_timeline`/`v_event_detail` 按成员批次过滤、`v_weekly_*` 等派生视图天然按版本数据隔离；`validate.py` 改按成员校验每版本事件数/唯一性 | M07 v4=golden+EXTRA-1：**12 事件/7 工单/3 周**（物理 `ticket_event` 保留 29827、按批 11+1+29814+1），v1/v2/v3 视图不受影响；`evidence/M07/`、`sql/migrations/003_snapshot_batch.sql` |
| DEF-04 | 证据脱敏漏网（4 反斜杠转义路径） | `collect_evidence.py` 增加 raw/POSIX/2×/4×反斜杠/posix-escaped 变体与通用 `[A-Za-z]:<sep>Users<sep><name>` 正则→`<USERPROFILE>`；重洗旧 M07 两文件（`m07-interrupt-before-commit.json`、`m07-run.log`）；全 evidence 文本扫描用户目录路径 0 命中 | §5 隐私扫描、`evidence/INDEX.json` |
| DEF-05 | 1366 宽下表格右侧列裁切/F3–F6 半宽过窄 | `config/cards.json` followup 布局改 F3/F4/F5/F6 全宽（24 列）堆叠；SQL 精简：S1 12→10 列（删 计算期末/差异，差异公式留在注释与 `q_conservation`）、F2 12→9 列（去 团队/到期时间/首响时间）、F1/F3/F5/F6 9 列（去 团队；F5 再去 首响时间/周初状态）、F4 7 列（去 团队）；列名保持原中文名；同步 `verify_metabase.py`/`perf_probe.py`/`qa_browser.mjs`/`qa_b10_empty_filter.py` | 浏览器 808/808、布局 110 条全 ok（1366/1920×常规/-full：`scrollWidth==clientWidth`、无裁切、S1 首响达标率与 F2 是否待定 right=1302.9≤1303）；`evidence/M09/`、`evidence/M10/restore-ui/` |
| DEF-06 | S1 周报汇总性能瓶颈 | `sql/cards/S1_conservation.sql` 重写为 V10：`v_weekly_summary` 单次引用（`f` CTE）+ 周条件下推（OR 谓词），不再 3 路 UNION ALL 各评估一次；不改 schema/索引/视图 | Q1 latest 中位 **572.14 ms**（5 次 501.37–698.32，旧 12 列 1784.66 ms，3.12×）；Q1b 显式 2026-06-08 中位 **24.58 ms**（旧 2076.16 ms，84.47×）；Q2 75.97 ms；公共 10 列逐行与旧 12 列一致；`evidence/M10/perf.md`、`perf.json` |
| DEF-07 | `ops_view_owner` 持有 `ops_dw.*` 库级 SELECT 过宽 | `db.py` 删除库级授权、定义白名单 `OPS_VIEW_OWNER_TABLES` 10 表；`migrate.py` 在建视图前（1b 段）按表授 SELECT、其后授 ops_report 10 视图；`verify_permissions.py` 新增 10 表正例 + 3 张禁表（`raw_event`/`reject_row`/`schema_migration`）反例 + 白名单检查；`runtime.py` 恢复前 `_pregrant_view_owner_for_restore` 补表级 SELECT 再导入 ops_report | `verify_permissions` 126/0（review02 与 restore01）；restore `view_owner_pregrant` PASS；`evidence/M08/verify-permissions.json`、`evidence/M10/restore-restore01.json` |
| DEF-08 | 脚本默认把证据写进仓库 | `setup-metabase.ps1`/`verify-permissions.ps1`/`backup.ps1`/`restore.ps1` 默认只写 `<home>`，`-WriteRepoEvidence`（restore 为 `--write-repo-evidence`）才写仓库；仓库证据统一由 `python -m src.collect_evidence` 脱敏收集 | 实测默认运行 `repo_evidence_written=false`/`copied=[]`；`evidence/M08/` 来源为 collect；`src/collect_evidence.py` |
| DEF-09 | `--initialize-insecure` 原因与失败清理未说明 | 文档与运行时注释说明：首次引导仅监听 `127.0.0.1` 的空密码 root 仅在引导窗口存在、随即设随机强密码并停库，避免把初始密码写入脚本/日志；start 失败即清理进程与半成品实例（`bootstrap_shutdown` 2.73 s 实测）；bootstrap 与正式 `my.ini` 两阶段 | `docs/runtime.md`、`src/runtime.py`、`evidence/M01/` |
| DEF-10 | 死代码/异常路径/注释不一致 | 清理 `rules.py:205` 与 `_ticket_key/_ticket_events_map`（改用 `_load_existing`/`snapshot_batch`）、`setup_access.py` 空 if、`setup_metabase.py` `if False`、`qa_m03_m06.py` 改 `except (OSError, ValueError)`、`load.py` 4 处 `except: pass` 改显式 WARNING、F7 注释「参数：无」、V1 仅 `{{week}}`；新增 `tests/test_remediation.py` 35 用例 | 144 离线测试 OK；`tests/test_remediation.py` |
| RISK-01 | 依赖 wheel 完整性/离线重建 | `requirements.txt` 固定 PyMySQL 1.2.4、cryptography 46.0.3、cffi 2.1.1、pycparser 3.12 及 wheel SHA256；`provision-runtime.ps1` 可 `pip install --require-hashes --no-deps` 到 `<home>/pydeps`；`--VerifyOnly` 校验 | `requirements.txt`、`scripts/provision-runtime.ps1`（已改为 `--require-hashes --no-deps --index-url https://pypi.org/simple --target ... -r config/requirements.txt`）、`versions.lock`、`evidence/tests/requirements-hash-install.txt`（实测退出 0，四包按锁定哈希安装） |
| RISK-02 | 许可/Node 版本/进程创建受 Job 限制 | 增加 `LICENSE`；文档注明 Node 需 ≥22（本机 v24.21.0，验收人 v22.19.0 兼容全局 WebSocket/fetch）；Windows `CREATE_BREAKAWAY_FROM_JOB` 在受限 Job 下报 WinError 5 时记录 `fallback=True` 继续，不全局杀进程（stop 仅按本实例 PID/my.ini/端口归属） | `LICENSE`、`docs/runtime.md`、`evidence/M01/instance-review02.json`（`createflags` fallback） |
| RISK-03 | 提交历史/面试口径 | 首轮交付 `5a0ed1b`，整改另提交（本地 git，不推 GitHub）；面试追问口径（迟到数据/分母/发布原子性/权限叠加/恢复不读旧库）见 `docs/interview-notes.md` 与 `weekly-review.md` | `git log`、`docs/interview-notes.md` |

## 3. M01–M10 验收明细

> 约定：状态四态 PASS / FAIL / BLOCKED / NOT_RUN。命令中的 `<home>` 指运行时根；`review02` 为整改后的正式验收集合（`-Fresh` 全新建），`restore01` 为其备份恢复出的空白实例，`m07` 为独立中断/回滚演练实例。首轮 `review01` 的数字保留在提交 `5a0ed1b` 的 `REVIEW.md` 中，本节不混用。

### 3.1 M01 新环境启动、重启 — PASS

- **环境**：全新空 datadir；便携 JDK 25 / MySQL 8.4.7 / 原版 Metabase JAR / `<home>/pydeps`（`provision-runtime.ps1 -VerifyOnly` 校验四项全部 `[present]`，`RESULT: OK`）。
- **命令**：
  ```powershell
  ./scripts/provision-runtime.ps1 -VerifyOnly
  ./scripts/preflight.ps1 -RunId review02
  ./scripts/start.ps1 -RunId review02 -Fresh -ConfirmName review02 -DbPort 13326 -WebPort 13000 -Json
  ./scripts/status.ps1 -RunId review02
  ./scripts/stop.ps1 -RunId review02 ; ./scripts/start.ps1 -RunId review02 -DbPort 13326 -WebPort 13000 -Json   # 重启（复用 datadir）
  ```
- **预期**：预检无 FAIL；MySQL 用空 datadir 初始化并以两阶段引导建账号；仅监听 `127.0.0.1`；Metabase 首次初始化后 `/api/health` 200；重启后实例 UUID/账号/卡片仍在；版本与 `versions.lock` 一致。
- **实际**：
  - `preflight.ps1 -RunId review02`（19:36:11Z）：`ok=True`，**23 PASS / 0 FAIL / 1 WARN / 5 INFO**；唯一 WARN 为共享开发机可用内存偏低（约 1.2–2.1 GiB）；端口空闲、JDK/MySQL/JAR 版本与 SHA256、pydeps、回环全部通过。
  - 首次 `start.ps1 -Fresh`（18:23:47 起，exit 0）：MySQL 初始化 5.21 s、引导就绪 2.19 s、MySQL 启动 2.16 s（`@@server_uuid=c2242c3d-02a8-11f2-b3b8-644ed7084b60`，8.4.7，`@@port=13326`，`@@datadir` 在 `<home>/instances/review02/mysql/data`，`@@session.time_zone=+00:00`）；`migrate apply` 套用 3 个迁移（001/002/003）+ 2 个视图文件（11 语句）+ 1 个质量视图文件（5 语句）+ 30 条授权（10 张表 SELECT + 20 条视图/账号授权）；Metabase 首次 Liquibase 初始化 203.75 s（224 表），总 218.76 s，`/api/health` 200，版本 v0.66.3.4。
  - 重启（19:14:40 `stop.ps1` → 19:14:45 `start.ps1` 复用 datadir，exit 0）：MySQL ready 3.1 s、Metabase 健康 42.51 s（13 次健康探测）、总 48.31 s；迁移 0 applied / 3 skipped，视图与质量视图幂等重放（11 + 5 语句），授权 30 条重放；`started_count=2`、`first_started_at_utc=10:27:21Z`、`started_at_utc=11:15:31Z`；`mb_app` 224 表；实例 UUID `76eeffdb-49ec-4d2f-bf37-d729c24a3e1a` 不变；随后 `verify_metabase` 291/291、`validate big` 1175/0/0，20 卡 + 2 看板 + 权限图仍在。
  - 进程/端口：仅 `127.0.0.1:13326`（MySQL）与 `127.0.0.1:13000`（Metabase）；启动方式记录 `CREATE_BREAKAWAY_FROM_JOB` 在受限 Job 下报 WinError 5 → `fallback=true` 继续（RISK-02）；未触碰系统 MySQL 8.0.42 与其他项目进程；`stop.ps1` 后端口释放、无残留（MySQL `mysqladmin_shutdown` clean；Metabase 在 Windows 无优雅停入口，以 `taskkill` 强制，过程如实记录）。
  - 启动前的两次失败（views/001 报 1356、views/002 报 1064）均为整改引入的问题并已修复（§4）；最终 `-Fresh` 首启一次成功。
- **证据**：`evidence/M01/preflight.json`、`preflight.txt`、`instance-review02.json`、`metabase-env-review02.json`、`my-review02.ini`、`start-review02.log`、`restart-review02.log`、`runtime-log-review02.txt`。
- **遗留**：无。首启 3.4 分钟（Liquibase 建 224 表 + 慢盘/共享机波动）与重启 48 s 的差异已写入 `docs/runtime.md`；脚本使用进度感知等待（180 s 无新日志才失败）+ 900 s 硬上限。

### 3.2 M02 导入 A～F、两看板与人工答案一致 — PASS

- **环境**：review02（13326/13000）；`setup-metabase.ps1 -RunId review02`（19:16–19:17，exit 0）完成管理员/设置/数据源/集合/20 卡/两看板/跳转/角色；报告默认只写 `<home>/logs/setup-metabase-review02.json`（DEF-08）。
- **命令**：
  ```powershell
  ./scripts/setup-metabase.ps1 -RunId review02
  ./scripts/import.ps1 -RunId review02 -Fixture golden
  ./scripts/import.ps1 -RunId review02 -Fixture late
  ./scripts/import.ps1 -RunId review02 -Fixture big
  python -m src.validate --run-id review02 --fixture golden
  python -m src.validate --run-id review02 --fixture late
  python -m src.validate --run-id review02 --fixture big
  python src/verify_metabase.py --run-id review02 --db-port 13326 --web-port 13000 --expect big --report <home>/evidence/verify-metabase-review02.json
  ```
- **预期（人工手算，独立验收指令 §A–F）**：
  - `golden` 06-01 周：新增 4（B,C,D,E）、期初 1（A）、解决 2（B,C）、重开 1（C 06-03）、期末 4 = {A,C,D,E}、首响达标 1/3 = 33.33%、待定 1（E）、超时未响应 {A,D}（C 已回复但晚 1 分钟：进分母不达标、不在超时未响应清单）、积压 4；
  - 补录 D 回复（`late`，06-04 09:30）后 06-01：2/3 = 66.67%，超时清单仅 {A}，积压仍 4，且发布新版本 v2（v1 保留）；
  - `big`：8 个完整周（05-25..07-13）+ 07-20 部分周（期初 4180 / 新增 1 / 期末 4181 / 待定 1 / 超时 1473 / 达标率「暂无到期样本」），10507 个不同工单、29826 事件、3 站点；06-01 仍保持 golden+late 口径（2/3=66.67%，超时 [A]）。
- **实际**：
  - 导入（review02 上先重置 ops_dw 后按序确定性执行；18:32:35 起）：batch1 golden committed（in 11 / new 11；121 ms）→ v1；batch2 late committed（in 1 / new 1；109 ms）→ v2；batch3 big committed（in 29826 / new 29814 / dup 12；cutoff 2026-07-19T16:00Z；9 周；10507 工单；29826 事件；47217 行 weekly_ticket；19.39 s）→ v3。
  - `validate`：golden **376/0/0**、late **394/0/0**、big **1060/0/0**（M03/M06 的 4 个不发布批次后复跑 big 为 **1175/0/0**），逐桶比对人工 expected：全站点/分站点/分团队守恒、达标分子分母、待定、超时、9 类清单（期初/新增/解决/重开/期末/待定/超时/达标/到期）ticket 集合全部一致；列表长度=计数；站点/团队合计=全体；守恒差 0；`snapshot_batch` 成员与 `event_count`/版本内唯一性一致。
  - `verify_metabase`：**291/291 通过**——设置（站点/时区/关闭外部分享与统计/行上限 10000 等）、分析源（ops_report/bi_reader/13326/sync complete）、20 卡 SQL 与模板标签（含 stages 格式）、两看板参数映射与 K1–K8 跳转配置、按 06-01（全/华南+三组）与 07-20 等锚点实跑卡片结果与直接 SQL 逐行一致、角色权限基线。
  - 浏览器实测 06-01 全部：K1=4、K2=1、K3=2、K4=1、K5=4、K6=`2/3 = 66.67%`、K7=1、K8=1；S1 10 列 7 行（全体 1/4/2/1/4/是/2/3/66.67%；华东/一组 1/2/1/0/2/是/1/1/100.00%；华北/二组 0/1/1/1/1/是/0/1/0.00%；华南/三组 0/1/0/0/1/是/1/1/100.00%）；跟进清单 F0=4/1/4/1/1/2/1、F1 仅 helpdesk:A、F2 4 行（A,C,D,E）；筛选 华南站点+实施三组：K1=1、K6=`1/1 = 100.00%`、K5=1、S1 仅全体/站点华南/团队三组。详见 §3.9。
- **证据**：`evidence/M02/import-*.json`、`validate-{golden,late,big}.json`、`verify-metabase-big.json`；`evidence/M08/setup-metabase.json`；`evidence/M09/screenshots/`；`fixtures/golden/EXPECTED.md`、`fixtures/late/EXPECTED.md`。
- **遗留**：无。

### 3.3 M03 重复文件、换文件名、同键异内容 — PASS

- **环境**：review02 已发布 v3（golden+late+big）；`python src/qa_m03_m06.py --run-id review02 --port 13326` 依次执行四类导入并核对指针与台账。
- **命令**：
  ```powershell
  python src/qa_m03_m06.py --run-id review02 --port 13326
  # 等价单步：import.ps1 -RunId review02 -Fixture golden / -Fixture golden -CsvPath <改名副本> / -Fixture conflict / -Fixture bad_mixed
  ```
- **预期**：完全重复批次与改文件名副本（内容 SHA256 相同）均判 duplicate、不发布新版本、指针不变；同键异内容整批拒绝（逐行原因、合法同行 BLOCKED_BY_BATCH）、不发布、指针不变；历史台账与既有版本视图不受影响。
- **实际**（`ok=true`，baseline_pointer=3 → final_pointer=3，`pointer_unchanged=true`）：
  - batch4 golden 重复：status=duplicate，input 11 / new 0 / duplicate 11，before=after=3；batch5 改名副本 `golden-renamed-copy.csv`：status=duplicate，11/11，before=after=3（按内容 SHA256 判定，非文件名）；两者 raw_event 全部 duplicate、无 reject、无新版本。
  - batch6 conflict（golden 后同键异内容）：status=rejected，input 3 / new 0 / rejected 2（row 2、row 4，`CONFLICT_KEY_CONTENT`）/ blocked 1（row 3，`BLOCKED_BY_BATCH`），reject_row 含 row 0 `BATCH_REJECTED`；before/after 为空（未进入发布）；指针仍 v3。
  - 指针未动：`ticket_event` 29826 行、`weekly_ticket` 47241 行（= v1 12 + v2 12 + v3 47217）、`snapshot_log` 3 行；随后 `validate --fixture big` → **1175/0/0**（7 批次：4 个不发布批次按状态/计数/拒绝行/无版本校验，不套官方 oracle）；既有三版看板数据不变。
- **证据**：`evidence/M03/m03-m06.json`、`m03-duplicate-golden.json`、`m03-renamed-golden.json`、`m03-conflict-rejected.json`；`evidence/M02/validate-big.json`；`fixtures/scenarios/conflict/EXPECTED.md`。
- **遗留**：无。

### 3.4 M04 乱序补录 D 重放 — PASS

- **环境**：review02 golden v1 之后导入 `late`（D 的 REPLY 06-04 09:30，occurred 早于 v1 cutoff 06-08 00:00 但 ingested 晚于其批次）。
- **命令**：`./scripts/import.ps1 -RunId review02 -Fixture late` → `python -m src.validate --run-id review02 --fixture late` → `verify_metabase --expect late`（M07 独立实例上以 `verify_metabase --expect late` 直接验证 v2 锚点 343/343）。
- **预期**：生成新版本 v2（不改写 v1 行）；06-01 周新增仍 4、期初仍 1、解决仍 2、重开仍 1、期末仍 4、积压仍 4；首响达标 1/3=33.33% → 2/3=66.67%；超时未响应 {A,D} → {A}；06-08 周新增仍 1（F）、期末 5；F2 期末开放 4 行不变（D 已回复仍在开放清单）；F1 超时清单由 2 行变 1 行。
- **实际**：batch2 committed（in 1 / new 1；109 ms；before=1 after=2）；`validate late` **394/0/0**；`snapshot_log` 追加 1→2（PUBLISH）；`weekly_ticket` v1 12 行保留 + v2 12 行新增；06-01 指标与人工答案一致（33.33%→66.67%、超时 [A,D]→[A]、F2 4 行不变、pening 1 不变）；M07 的 v2 锚点 `verify_metabase --expect late` 343/343；重复重放 `late` 得 duplicate 不发布（M07 batch8、矩阵 `duplicate_reimport` 组）。
- **证据**：`evidence/M02/import-*.json`、`validate-late.json`、`verify-metabase-big.json`（big 态 06-01 为 66.67%）；`evidence/M03/m03-m06.json`；`evidence/M07/`（v2 锚点）；`evidence/qa/fixture-matrix.json`。
- **遗留**：无。

### 3.5 M05 只待定/无数据/跨周边界、零分母与空态 — PASS

- **环境**：固定样本矩阵（10 夹具 + 组合组）覆盖只待定周、无数据周、跨周边界、零分母；review02 上另跑空态筛选探针 `src/qa_b10_empty_filter.py`。
- **命令**：`python src/qa_fixture_matrix.py --run-id m07-matrix --port 13329 --out <home>/evidence/qa/fixture-matrix.json`（在 m07 实例上，13 组，见 `evidence/qa/fixture-matrix.json`）；`python src/qa_b10_empty_filter.py --run-id review02 --web-port 13000`（见 `evidence/M05/`）；浏览器 07-20 与 03-04 场景见 §3.9。
- **预期**：零分母周首响达标率显示「暂无到期样本」（不显示 100%/0.00%），S1 同样显示文本；只待定周（`pending_only`：2025-12-01 部分周）新增 2、待定 2、超时 0、暂无到期样本；跨周边界事件归下一周（06-01 00:00 的 F 归 06-08 周、09-14 00:00 的 REOPEN 归 09-14 周，均不改变前一完整周）；无快照周（03-04）全部卡片空态/0；筛选值不存在时两看板空态一致。
- **实际**：
  - 矩阵 **13/13 组通过**（各组 validate 0 失败，数值见 §2.2 与 `evidence/qa/fixture-matrix.json`）：`pending_only`（2025-12-01 新增 2/待定 2/超时 0/暂无到期样本）、`boundary`（06-01 期初 0/新增 1/期末 1/待定 1/超时 0；06-08 期初 1/新增 1/期末 2/待定 1）、`custom_week`（09-07 3/4=75.00%、09-14 期初 2/重开 1/期末 3）、`edge`（09-07 3/5=60.00%、09-14 期初 2/重开 1〔T-1002 00:00〕/期末 3/超时 1）、`pending`（28 周序列）、`big_standalone`/`golden_late_big`（big 8 完整周 + 07-20 部分周）。
  - review02 big 态 07-20：K1=1、K2=4180、K3=0、K4=0、K5=4181、K6=`暂无到期样本`、K7=1、K8=1473；S1 全体 4180/1/0/0/4181/是/0/0/暂无到期样本（另 6 行站点/团队合计一致）；T2 最新点 null；2026-03-04 无快照周：K 卡全 0、K6 暂无到期样本、F0 全 0、F1–F6 0 行、F7 3 行、T1/T2 数据点均不在范围、V1 无快照。
  - 空态筛选（B10，DEF-05 后 10 列口径）：**34/34 通过**（nonexistent_team/nonexistent_site 各 17）——20 卡均 completed 无 error；K1–K5/K7/K8=0、K6=`暂无到期样本`；S1 全体 `[全体,0,0,0,0,0,是,0,0,暂无到期样本]`；T1 8 行 0、T2 8 行 null；F0 全 0、F1–F6 0 行、F7 3 行。
  - 零分母与跨周：`pending_only` 周 2025-12-01 达标率文本为「暂无到期样本」；F 于 06-08 00:00 创建归 06-08 周（06-01 新增仍 4）；09-14 00:00 REOPEN 归 09-14 周（09-07 完整周不变）。
- **证据**：`evidence/qa/fixture-matrix.json`、`evidence/M05/m05-b10-filter-empty.json`、`evidence/M09/screenshots/`（07-20 与 03-04 场景）、`fixtures/scenarios/{pending_only,boundary,custom_week,edge,pending}/EXPECTED.md`。
- **遗留**：未单独制作「只待定周」的浏览器截图专项（`pending_only` 周为 2025-12-01，不在 big 数据范围内）；以矩阵 `pending_only` 组（144 项检查）+ 07-20 零分母 UI 截图 + 03-04 空态 UI 截图 + B10 空态筛选覆盖，已在 `docs/uat.md` 注明。

### 3.6 M06 未创建先解决/错误时区/缺字段 — PASS

- **环境**：review02 已发布 v3；`bad_mixed` 场景（18 数据行，SHA256 `8a90d87d…b795c6`）经 `qa_m03_m06.py` 导入；空库场景在矩阵 `bad_mixed_empty` 组。
- **预期**：整批拒绝（all-or-nothing），逐行给出 row_no + error_code 并区分无效/冲突/被阻断；合法同行也被阻断不发布；拒绝批不改变发布指针；空库坏批后仍为空态（无版本、无事件）。
- **实际**：batch7 `bad_mixed` status=rejected，input 18 / new 0 / rejected 9 / blocked 9；`reject_row` 含 row 0 `BATCH_REJECTED` 与 9 行原因：row4 缺 `ingested_at`（`MISSING_FIELD`）、row5 无时区（`OCCURRED_AT` 类错误码）、row6 优先级 P3（`INVALID_PRIORITY`）、row7 M 首事件 RESOLVE（`MISSING_CREATE`）、row8/9 N 同刻 RESOLVE+REOPEN（`AMBIGUOUS_ORDER`）、row10 O 解决后 REPLY（`INVALID_TRANSITION`）、row11/12 P 开放状态 REOPEN（`INVALID_TRANSITION`）、row13/14 Q 中途变 site（`ATTRIBUTE_CHANGE`）；合法行 H/I 记 `BLOCKED_BY_BATCH`（`raw_event.parse_status=blocked` 且各有 reject_row）；指针仍 v3、`ticket_event` 29826 行不变；空库组 `bad_mixed_empty` 后指针仍为空、0 版本 0 事件（见矩阵）。
- **证据**：`evidence/M06/m06-bad-mixed-rejected.json`、`evidence/M03/m03-m06.json`、`evidence/qa/fixture-matrix.json`、`fixtures/scenarios/bad_mixed/EXPECTED.md`。
- **遗留**：无。

### 3.7 M07 候选生成后切换前中断、仍见旧版、重跑仅发布一次 — PASS

- **环境**：独立演练实例 `m07`（MySQL 13329 / Metabase 13003，`-Fresh` 空 datadir；与 `review02`、`restore01` 及外部项目进程隔离）；脚本 `src/qa_m07_rollback.py` + `scripts/qa-m07-rollback.ps1`；`start.ps1 -Fresh` 首次启动 MySQL 2.22 s / Metabase 176.02 s（77 次健康探测）/ 合计 190.58 s；preflight 26 PASS / 0 FAIL / 0 WARN / 4 INFO；setup-metabase 直调（`--report <home>/logs/qa-m07/`，避免覆盖主实例 M08 证据）。
- **命令**：`./scripts/qa-m07-rollback.ps1 -RunId m07 -DbPort 13329 -WebPort 13003 -NoCollect -Json`（2026-12-28 20:42:32–20:51:10，**518.26 s**；阶段耗时 phase0 213.10 / phase1 27.17 / phase2 17.66 / phase3 112.89 / phase4 68.77 / phase5 78.69 s）。
- **预期**：(1) `started` 阶段杀进程 → 批次留在 `started`、无发布版本、备份拒绝；重跑自动恢复（`INTERRUPTED_BEFORE_COMMIT`）且只发布一次；(2) `before_commit` 持有期间旧版可见、候选事务不可见；崩溃后旧版仍可见、无新版本；重跑只发布一次；(3) 回滚 3→2→1 恢复旧版数值且 `snapshot_batch` 不变；改名副本不发布、冲突整批拒绝不发布；回滚后再导入生成新版本 = 旧版成员 + 新批（DEF-03）；(4) 矩阵 13 组全通过；结束无残留。
- **实际**：**1403/1403 断言通过，0 失败，0 警告**（`m07-summary.json`）；8 条偏差如实记录（见下）。
  - **阶段 1（started 中断）**：`import.ps1 -Fixture golden -CrashStage started` exit 3 → batch1 `started`、`published_version=NULL`、`ticket_event` 0 行；`backup.ps1` exit 1 拒绝（`backup refused: 1 import batch(es) still in status='started'`）；重跑 golden → batch1 标记 `rejected`/`INTERRUPTED_BEFORE_COMMIT`，batch2 committed **v1**（before NULL→after 1，11 新）；validate golden **391/0/0**；verify_metabase `--expect golden` **352/352**。
  - **阶段 2（late）**：batch3 committed **v2**（before 1→after 2，1 新）；validate late **409/0/0**；verify late **343/343**（06-01 2/3=66.67%、超时仅 A、F1 1 行）。
  - **阶段 3（before_commit 中断，hold 20 s）**：后台跑 big（exit 3）；持有期间（12:47:06Z）第二连接快照：batch4 `started`（before/after NULL、counts NULL/0）、版本仅 [1,2]、`snapshot_log` 2 行、`ticket_event` 12 行（batch2 11 + batch3 1；候选 29814 行不可见）、`v_published_status` v2/late、06-01 2/3=66.67%、F1 [A,C,D,E]、pending E、`weekly_ticket` v1 12 行 / v2 12 行、`/api/health` 200、`active_imports=1`；崩溃后 batch4 仍 `started`、无 v3 可见行、`backup.ps1` 拒绝；重跑 big → batch4 `rejected` + batch5 committed **v3**（before 2→after 3；29826 输入 / 29814 新 / 12 重复；10507 工单、29826 事件、9 周；cutoff 2026-07-20 00:00 北京）；validate big **1090/0/0**；verify big **291/291**。
  - **阶段 4（回滚、重放与 DEF-03 新版本）**：回滚 3→2（actor `m07-drill`）→ validate late **488/0/0**、verify late **343/343**；回滚 2→1 → validate golden **488/0/0**、verify golden **352/352**；改名副本 late（batch6 duplicate 1/1，before=after=1）→ validate **1101/0/0**；冲突 CSV（batch7 rejected：in 3 / new 0 / rejected 2 / blocked 1；`reject_row` row0 `BATCH_REJECTED`、row2/row4 `CONFLICT_KEY_CONTENT`、row3 `BLOCKED_BY_BATCH`）→ validate **1125/0/0**；再导 late（batch8 duplicate 1/1）→ validate **1136/0/0**；生成 `rollback_extra.csv`（`helpdesk,EXTRA-CREATE-1,EXTRA-1,华东站点,实施一组,P2,CREATE,2026-06-08T09:00:00+08:00`）→ batch9 committed **v4**（before 1→after 4，PUBLISH 1→4）：v4 = golden + EXTRA-1 = **12 事件 / 7 工单 / 3 周**；cutoff 2026-06-08 09:00 北京；`snapshot_batch` v4=[batch2,batch9]；物理 `ticket_event` 29827 行（batch2 11 / batch3 1 / batch5 29814 / batch9 1，历史保留审计）；`weekly_ticket` v4 13 行；`v_ticket_timeline`/`v_event_detail` 仅暴露 batch2+batch9；**06-08 周**：期初 4、新增 2（F、EXTRA-1）、解决 0、重开 0、期末 6、达标 0、到期 1（F）、待定 1（EXTRA-1）、超时 4（A、D、E、F）、达标率 **0/1 = 0.00%**（E 于 06-08 03:30 到期进超时；F 于 06-08 01:00 到期计入分母并进超时、不再待定）；05-25 与 06-01 与 golden v1 一致（06-01 1/3=33.33%、超时 [A,D]、待定 E、F1 2 行）；`v_published_status` v4 × `extra`/`rollback_extra.csv`；v4 无官方 expected oracle，不跑 validate/verify（以 DB/视图直接断言覆盖，偏差）。
  - **`snapshot_log`**：6 行，`log_id=[1,2,4,5,6,7]`（log_id 3 空号：阶段 3 的 before_commit 崩溃事务消耗自增后回滚）：#1 PUBLISH None→1(batch2)、#2 PUBLISH 1→2(batch3)、#4 PUBLISH 2→3(batch5)、#5 ROLLBACK 3→2、#6 ROLLBACK 2→1（actor m07-drill）、#7 PUBLISH 1→4(batch9)；ROLLBACK 行 `batch_id=NULL`、带 actor/reason。
  - **阶段 5（矩阵与收场）**：矩阵 13 组在 `m07` MySQL（13329）执行并全部通过（见 §2.2）；`stop.ps1 -RunId m07` exit 0、二次 stop 幂等 exit 0、13329/13003 释放；隔离校验 `sys_before_ok/sys_after_ok=true`、`home_runtime_processes_after=[]`；未触碰其他实例与外部项目进程。
- **证据**：`evidence/M07/`（`m07-summary.json`（1403/1403）、`m07-rollback.json`、`m07-hold-observation.json`、`m07-interrupt-{started,before-commit}.json`、`m07-extra-v4.json`、`m07-snapshot-log.json`、12 份 validate/verify、各 status/log、`rollback_extra.csv` 等 ~70 文件）、`evidence/qa/fixture-matrix.json`（run_id `m07-matrix`）；setup 报告在 `<home>/logs/qa-m07/`（不入库，关键字段在 `m07-setup-metabase.json`）。
- **偏差（8 条，记录于 `m07-summary.json` deviations）**：① duplicate/conflict 检查在回滚前于 v3 上执行（DEF-03 后回滚到 v1 再导 late 会 commit 而非 duplicate；v3 上仍能对真实已发布行做重复/冲突检测，回滚步骤单独验证指针与视图回退）；② v4 = golden + EXTRA-1，不是原计划的单票 1 事件版本；v4 后不跑 validate/verify；③ 06-08 v4 口径按 cutoff 09:00 推导为 due 1 / pending 1 / overdue 4 / rate 0.00%（脚本 extra-v4 期望在 attempt9 后修正）；④ `snapshot_log` 6 行非 7（log_id 3 空号）；⑤ setup-metabase 直调代替脚本（避免覆盖 M08）；⑥ preflight 用 `-NoEvidence`（避免覆盖 M01）；⑦ 演练脚本对 `candidate_version` 做派生（committed→after_version、rejected/duplicate→before+1），未改 `load.py` 契约；⑧ 脚本自身断言口径经 attempt1–9 失败修正（每次失败归档于 `<home>/logs/qa-m07/attemptN/`），attempt10 全通过；均为测试期望修正，不改产品语义。
- **遗留**：无阻断遗留。v4 无官方 oracle（直接断言覆盖）；回滚后未单独重拍浏览器截图（B9 由 validate/verify、`v_published_status`、`snapshot_log`、视图成员隔离断言覆盖，见 §7）。

### 3.8 M08 查看者与维护者权限边界 — PASS

- **环境**：review02（13326/13000）；`setup-metabase.ps1` 内 `setup_access.py` 创建组「分析维护者」「只读查看者」与测试用户 `analyst@service-ops.local`、`viewer@service-ops.local`（密码随机生成并存于 `<home>/secrets/metabase_users.json`，不写入仓库/文档）。
- **命令**：`./scripts/verify-permissions.ps1 -RunId review02`（MySQL 授权矩阵 126 项 + `verify_metabase --access-only` 110 项；默认只写 `<home>`，DEF-08）；独立浏览器会话验收见 §3.9。
- **预期**：维护者经「运营验收」集合可改卡片/看板、可用原生 SQL 查询分析源，但不能改管理员/连接设置/全局权限/组，不能访问未授权集合，不能查 `ops_dw` 底表；只读查看者仅可看「运营验收」集合与两张看板、可运行已保存卡片，不能编辑卡片/看板/集合、无 SQL 自助查询、看不到未授权集合与数据库；`All Users` 默认组与自定义组取并集且 `All Users` 不带写/自助；数据源只用 `bi_reader`；`ops_view_owner` 仅白名单 10 表 SELECT + 视图 SELECT。
- **实际**：
  - MySQL 授权矩阵 **126/0**：root 仅 localhost；`ops_migrate` 仅 ops_dw/ops_report + `SET_ANY_DEFINER`；`ops_loader` 仅 ops_dw DML（无 DDL）；`ops_view_owner` 仅 10 张白名单表 SELECT + 10 个 ops_report 视图 SELECT，无库级/写/DDL/全局权限，且对 `raw_event`/`reject_row`/`schema_migration` 的 SELECT 被拒（DEF-07 新增正反例）；`bi_reader` 仅 10 视图 SELECT，查底表/写被拒；`mb_runtime` 仅 mb_app；10 视图 DEFINER=`ops_view_owner@127.0.0.1` SQL SECURITY DEFINER。
  - Metabase 访问边界 **110/110**：集合图（Administrators 全部 write；分析维护者 root read + 运营验收 write；只读查看者 root read + 运营验收 read；All Users 无条目=none；保留 Metabase 内部 magic groups 3/4）；数据图——OSS 版 PUT `blocked` 返回 402（高级权限未授权），实际采用：查看者对所有库 `view-data=unrestricted` + `create-queries=no`（0.66 OSS 下 `legacy-no-self-service` 连已保存卡片也无法运行，故此折中，见 §4/§7）；维护者对分析源 `view-data=unrestricted` + `create-queries=query-builder-and-native`、对其他库 `legacy-no-self-service` + `create-queries=no`；`All Users` 同查看者档（避免默认组叠加放权）。
  - 真实账号行为（`access-only` 与浏览器复测）：viewer 可看集合/看板并运行已保存卡片；`GET /api/collection/5`、`/api/dashboard/6`、`/api/dashboard/7` 均 `can_write=false`；`POST /api/collection` 403；`/admin` 重定向到 `/unauthorized`；`POST /api/card`、`PUT /api/card/40`、`POST /api/dashboard`、`PUT /api/dashboard/6`、`POST /api/dataset`（native）、`PUT /api/database/2`、`PUT /api/setting/...`、`PUT /api/permissions/graph`、`POST /api/group` 等被拒；`GET /api/database` 返回空。analyst：`GET /api/collection/5` `can_write=true`、`GET /api/dashboard/6` `can_write=true`、`GET /api/database` 仅分析源、`GET /api/database/2` 与 `/metadata` 200（native 编辑器需要）、native SQL 查询 `v_weekly_summary` 等成功；改连接/设置/组/图被拒；`ops_dw.ticket_event` 被 MySQL 拒绝；子集合建立/清理 canary 后收尾。
  - 说明：0.66 OSS 前端对 viewer 仍渲染「新建」「创建新集合」入口（点击后仅弹新建个人集合对话框），属 UI/服务端差异；服务端 `can_write=false` 与 403 为准，已写入 `docs/` 与 §4。
- **证据**：`evidence/M08/verify-permissions.json`、`verify-permissions.txt`、`verify-metabase-access.json`、`setup-metabase.json`、`setup-metabase.log`；`evidence/permissions/`；`evidence/M09/browser-qa.json`（角色检查）。
- **遗留**：查看者 `view-data=unrestricted` 是 Metabase 0.66 OSS 无 `blocked` 权限下运行已保存卡片的必要折中；其边界由 `create-queries=no`、集合只读、`bi_reader` 仅视图 SELECT、`ops_view_owner` 白名单表共同保证；若升级到带高级权限的版本可改为 `blocked`。

### 3.9 M09 1366×768 与 1920×1080 浏览器验收 — PASS

- **环境**：review02（13326/13000，v3 big，看板「主管周报」6 /「跟进清单」7）；真实 Chrome 159 + CDP（Node v24.21，独立临时 profile，无 npm 依赖）；三角色独立会话：admin / viewer / analyst；两视口 1366×768 与 1920×1080。
- **命令**：`node src/qa_browser.mjs --web-port 13000 --run-id review02 --expect big --out evidence/M09 --clean`（运行 19:36:20–19:42:22，约 6 分 02 秒）。
- **预期**：两视口下筛选周/站点/团队数字与 API/SQL 一致；长字段可读、关键控制可见、无横向裁切；无未捕获异常与可见错误；全看板截图非白（DEF-01）；角色入口符合权限；空态/零分母/跳转正确。
- **实际**：**808/808 项通过**（admin 494、viewer 246、analyst 68；每视口 404；较首轮 640 项新增 168 项 = 截图非白/底部断言、布局断言 110 条、DEF-05 列与空态检查）。
  - 截图：48 张（38 常规 + 10 `-full`）；`shot_non_blank 48/48`、`shot_dashboard 40/40`、`shot_full_bottom 10/10`、`non_dashboard 8/8`（最低非白占比 0.65%）；`-full` 底部留白检查通过（监管周报 1366×1542 / 1920×1542；跟进清单 1366×2738 / 1920×2738）。
  - 布局（DEF-05）：`layout_1366=34/34`、`layout_1920=34/34`、`layout_full_1366=21/21`、`layout_full_1920=21/21`（110 条）；`--hide-scrollbars` 已移除，真实滚动条占位下全宽容器 946 px、`-full` 961 px；全部表 `scrollWidth==clientWidth`、表头/单元格均在容器内、`overflowX=0`；S1 首响达标率右缘 1302.9 ≤ 内容右 1303、F2 是否待定右缘 1302.9；F3–F6 为 24 列全宽堆叠。
  - 锚点：06-01 全部 K1..K8 = 4,1,2,1,4,`2/3 = 66.67%`,1,1；S1 10 列 7 行（全体 1/4/2/1/4/是/2/3/66.67%；三站点与三团队按 §3.2）；华南站点+实施三组 K1..K8 = 1,0,0,0,1,`1/1 = 100.00%`,0,0、S1 3 行；07-20 K1..K8 = 1,4180,0,0,4181,`暂无到期样本`,1,1473；03-04 空态（K 全 0、K6 暂无、F0 全 0、F1–F6 0 行、F7 3 行、T1/T2 数据点均不在范围、V1 无快照）；K1 点击 → `/dashboard/7?week=2026-06-01&site=全部&team=全部`，F0=4/1/4/1/1/2/1，F1 仅 helpdesk:A，F2 4 行（A,C,D,E），F3 4 行，F4 3 行（B 解决、C 解决、C 重开），F5 1 行（A），F6 1 行（E），F7 3 行；K5 点击同条件跳转通过；S1 不提供点击跳转（计划中「返回清单」由 K1–K8 数值卡承担，已写入看板描述与 `docs/dashboard.md`）。
  - 角色：viewer 无写入口（`write_controls=[]`，排除 revision-history）、卡片菜单仅下载、`/admin` 与 `/admin/settings` → `/unauthorized`、`POST /api/collection` 403、collection/看板 `can_write=false`；analyst `EDIT_DASHBOARD=true`、可见「编辑仪表板」与 dashcard 菜单「编辑问题」、`group=[1,5]`、`can_write=true`（未改动看板）。
  - 控制台：未捕获异常 0、可见错误 0；良性记录 console error 6、log error 88、HTTP 4xx 34，分类同 §2.3。
  - `last_used`：Metabase 0.66 服务端按用户+看板记忆 `last_used_param_values` 并覆盖参数默认值；脚本先显式 `?week=latest` 归位再验证「无参默认=latest」；viewer/analyst 首次访问按默认 latest；记录于 `browser-qa.json` 的 `last_used_initial`。
- **证据**：`evidence/M09/browser-qa.json`、`console-errors.json`、`run.log`、`screenshots/`（48 张 + 10 张 `-full`；共 51 文件 7.48 MB）；`evidence/M10/restore-ui/`（恢复后精简复核 370/370、22 图）。
- **遗留**：① S1 守恒表不提供点击跳转（K1–K8 已满足「从汇总进入同条件清单」）；② 0.66 OSS 下 viewer 界面仍显示「新建/创建新集合」入口（服务端拒绝，见 §3.8）；③ `last_used` 使用户首次无参打开可能显示其上次周次（非缺陷，运行手册已说明显式 `?week=latest` 归位）。

### 3.10 M10 万单数据、性能与空白实例恢复 — PASS

- **环境**：review02（big v3：10507 个不同 `(source,ticket_id)`、10447 个不同 ticket_id、29826 事件、3 站点、8 完整周 + 07-20 部分周）；性能探针只读运行于 review02；备份→恢复在停止源实例后于全新空实例 restore01（13327/13001）完成；浏览器复核于 restore01（1366×768）。
- **数据规模（不以事件行数替代工单数）**：`fixtures/big/events.csv` 行数 29826（CREATE 10507 / REPLY 12691 / RESOLVE 6477 / REOPEN 151），distinct `(source,ticket_id)` = **10507**、distinct `ticket_id` = 10447（60 个跨来源同号 T-00001..T-00060）、3 站点、3 团队；seed=20260601；物化 9 周（05-25..07-13 完整 8 周 + 07-20 部分周）；数据摘要与 SHA256 见 `fixtures/big/EXPECTED.md` 与 `fixtures/MANIFEST.json`。
- **性能（DEF-06 后；`python src/perf_probe.py --run-id review02 --db-port 13326 --out evidence/M10/perf.json`，19:33:36Z）**：
  - Q1 = `S1_conservation` 周报汇总，latest 周（2026-07-20，全部/全部）：7 行；warm-up 684.92 ms；5 次 **621.75 / 501.37 / 572.14 / 553.63 / 698.32 ms** → 中位 **572.14 ms**（均值 589.44，min 501.37，max 698.32），**< 1 s 目标达成**；同窗口旧 12 列基线 3 次 1784.66 / 1635.67 / 1838.57 ms → 中位 1784.66 ms，**3.12×**；校验 36/36（10 列列名/顺序、7 行、守恒、达标率、站点/团队合计、公共 10 列与旧 12 列逐行一致）。
  - Q1b = 同卡显式周 2026-06-08：warm-up 28.81 ms；5 次 **29.59 / 22.29 / 24.58 / 23.65 / 29.09 ms** → 中位 **24.58 ms**（旧基线 2076.16 ms，**84.47×**）；全体 4/1759/1059/0/704、首响 57.42%（1006/1752）；校验 36/36。
  - Q2 = `F2_open_at_end_list` 期末开放明细，latest 全部/全部：4181 行；warm-up 84.27 ms；5 次 **108.12 / 75.97 / 78.64 / 72.15 / 71.00 ms** → 中位 **75.97 ms**（min 71.00，max 108.12）；校验 14/14（超时 1473、待定 1、已响应 2704、华东 1428〔超时 509〕/华北 1383〔462〕/华南 1370〔502〕、P1 2503/P2 1678、首行 helpdesk:A、末行 email:T-00259）。
  - EXPLAIN/EXPLAIN ANALYZE：Q1 `weekly_ticket` 走 `PRIMARY(snapshot_version,week_start,source,ticket_id)` ref（key_len=11，rows_est=3002）；`v_weekly_summary` 单次物化 81 桶 → base 9 → grp 7；EA：`Nested loop left join` 实际内表 5246 行 × 81 loops（425,331 次 Handler_read_next，较旧 3 路评估的 1,275,273 降约 3×）；`Created_tmp_tables=11`、`Sort_rows=7`、无落盘临时文件。Q1b 下推生效：`wd` 1 行，物化 9 行（Handler_read_next=15967）。Q2 走 `ix_weekly_ticket_summary` ref（key_len=77，rows_est=1077），`Using temporary; filesort` 4181 行（`Created_tmp_files=3`、`Sort_merge_passes=4`、Handler_read_next=10691）。
  - 瓶颈评估与结论：无阻断瓶颈，不改 schema/索引/视图。Q1 latest 残余为 81 桶的一次性物化（约 0.43 s）；可选后续优化为「两段式」（latest 先解析为显式周再下推 JOIN，探针同条件约 0.46–0.54 s；显式周 24.58 ms）；Q2 无需改动。环境：MySQL 8.4.7（port 13326，uuid c2242c3d…，buffer pool 256 MiB，sort_buffer 256 KiB）、Metabase v0.66.3.4、PyMySQL 1.2.4、Win11 26200 / i5-13500HX / 15.7 GiB。
- **备份与恢复**：见 §2.4（备份 7.35 s；恢复默认模式 120.81 s〔不写仓库〕、`-WriteRepoEvidence` 终跑 127.50 s〔入仓报告 19,552 B〕；三库行数/视图/授权核对、`_pregrant_view_owner_for_restore` 10/10、重绑 13327、verify 291/291、validate 1175/0/0、权限 126/0、access 110/110、restore-ui 370/370）。`source_instance_db_read=false` 证明恢复不读源实例数据库；同 JAR、同加密密钥指纹；备份/密钥/恢复包不入仓库（`evidence/M10/` 仅含 manifest、grants（仅 GRANT 语句）、脱敏报告与截图）。
- **证据**：`evidence/M10/perf.json`、`perf.md`、`backup-manifest.json`、`backup-grants-*.{txt,sql}`、`backup-20261228T114246Z.json`、`restore-restore01*.json`、`restore-restore01-{rebind,verify-metabase,validate-big,verify-permissions,verify-metabase-access}.json`、`restore-restore01-run.log`、`restore-ui/`（25 文件 3.16 MB）；`evidence/M02/validate-big.json`；`fixtures/big/EXPECTED.md`。
- **遗留**：① Q1 latest 因 `v_weekly_summary` 的 81 桶物化仍有约 0.57 s 的固定开销（已达标；后续两段式可降至约 25 ms）；② Metabase 0.66 原生查询默认 2000 行上限，已通过设置 `unaggregated-query-row-limit` / `aggregated-query-row-limit` = 10000 解决（F2 4181 行完整返回）；③ 恢复后 app db 保留 `last_used` 偏好（§2.4 偏差④）。

## 4. 环境事件与偏差（如实记录）

1. **CP932 中文主机名与 Quartz**：本机系统 ANSI 代码页为 CP932 且主机名含中文，JVM 原生 `gethostname()` 得到乱码，`InetAddress.getLocalHost()` 抛 `UnknownHostException`，导致 Metabase Quartz `SimpleInstanceIdGenerator` 失败（`Cannot run without an instance id`）。运行时对每个 JVM 加 `-Djdk.net.hosts.file=<instance>/metabase/hosts-java`（含 localhost、真实主机名与 ANSI 乱码别名的 127.0.0.1 映射）解决，不改系统 hosts/DNS；已在 `docs/runtime.md` 与 `versions.lock` 注明。
2. **外部环境干扰（首轮）**：首轮 review01 的 mysqld 于 14:19 左右无日志消失，同时段另一并发项目（Karate 验收）在运行；经查其脚本仅按自身 my.ini/PID 停止，无 13326/13000 引用，事件来源无法确证，记录为共享机环境事件；重启后状态完整。整改轮所有演练在 m07 上单独进行，并在结束后做隔离校验（全机无残留本实例进程、端口释放、非本 run 进程未受影响）。
3. **review02 首次启动两次失败（已修复）**：① `views/001_report_views.sql` 报 1356——DEF-07 改为表级授权后，`ops_view_owner` 在建视图时还没有底表 SELECT；修复为 `migrate.py` 在迁移后、建视图前增加「1b 表级 SELECT 授权」段；② `views/002_followup_views.sql` 报 1064——补丁误删 `v_ticket_timeline` 的 `CREATE OR REPLACE DEFINER ... AS SELECT` 头；恢复头部。第三次 `-Fresh` 一次成功。
4. **review02 重置重跑**：首次导入（18:31）后为按序 `validate golden → late → big`（`validate` 以当前发布态对比 expected，若先导 big 会与 golden/late 的期望不符），重置 `ops_dw` 并重跑 golden→late→big 与三次 validate；首次导入的 3 个日志归档到 `<home>/logs/archive/`，不入证据。最终数字以重置后为准（376/394/1060；7 批后 1175）。
5. **DEF-07 恢复回归（已修复）**：整改后首次 `restore.ps1` 在导入 `ops_report` 时 `CREATE VIEW` 报 1356（`ops_view_owner` 无底表 SELECT，且 `root`/`ops_migrate` 回退分别因 SQL SECURITY DEFINER 与 `SYSTEM_USER` 失败）。修复：`runtime.py` 新增 `_pregrant_view_owner_for_restore`，在导入 `ops_report` 前对 10 张白名单表逐表授予 `ops_view_owner` SELECT；重跑成功（`view_owner_pregrant` 10/10，0.07 s）。该回归也验证了 DEF-07 的授权确实收窄到表级。
6. **restore01 目标目录非空**：首次尝试因 `instances/restore01` 残留被 precheck 拒绝（保护已有数据）；确认无监听、无进程后清理该目录重跑成功。
7. **M07 演练脚本调试（attempt1–9）**：脚本自身断言口径经多轮修正后 attempt10 全通过（1403/1403；attempt1–9 均失败并归档，含 attempt9 发现 extra-v4 06-08 期望沿用 golden 口径、修正为 cutoff 09:00 推导的 due 1/pending 1/overdue 4/rate 0.00%），每次失败归档在 `<home>/logs/qa-m07/attemptN/`：① committed 报告无 `candidate_version`（改用 `candidate_version→after_version→before+1` 派生，不改 `load.py` 契约）；② `verify_metabase --expect late` 的 06-01 K8 锚点误写 2（应为 1，`late` 超时仅 A）；③ `before_commit` 持有期间 `import_batch.before_version` 恰为 NULL（该列在最终 UPDATE 才写），断言改为 NULL 契约；④ 持有期间可见批次 4 行（崩溃 started + 历史），恢复后新建批次为 5；⑤ EXTRA-1 事件字段 `site_code/team_code` 存编码 `east/team1`（非中文名）；⑥ DEF-03 后 v4 `snapshot_batch` 除 `(4,extra)` 外还应含复制的 `(4,2)`（v1 成员），断言补全；⑦ `cutoff_utc` 在报告中为 ISO `Z` 形式。均为测试断言修正，未改变产品语义。
8. **M07 v4 语义（DEF-03 修复后的预期行为）**：回滚到 v1 后再导入新批 EXTRA-1 发布为 v4 = v1 成员批次（golden）复制 + 新批，即 12 事件 / 7 工单 / 3 周（golden 11 + EXTRA-1 1）；物理 `ticket_event` 保留 29827 行（11+1+29814+1），v1/v2/v3 视图只读各自成员批次，互不污染。v4 无官方 expected oracle，不跑 `validate`/`verify_metabase`，由直接 DB/视图断言（成员、事件数、06-08 周含 EXTRA-1、F 视图隔离、pending/overdue 清单、due 时间等）覆盖；已写入 `docs/state-machine.md`/`docs/runbook.md`/`docs/metrics.md`。
9. **首轮恢复的 rebind 缺陷（保留修复）**：首轮 `rebind_datasource.py` 覆盖 `details.additional-options` 为空导致丢失 `allowPublicKeyRetrieval=true`（JDBC 报 RSA public key not available）；修复为保留既有连接选项、空时默认 `allowPublicKeyRetrieval=true`、仅覆盖 host/port/dbname/user/password。整改轮恢复未再出现。
10. **备份期间 Metabase 停止方式**：Windows 无优雅停 METABASE 的官方 REST，`stop.ps1`/`backup.ps1` 对 Metabase 用 `taskkill`（记录 `taskkill_force_after_graceful_unsupported`），MySQL 用 `mysqladmin shutdown` 干净停；备份后 Metabase 默认保持停止（`metabase_stopped_for_backup=true`）直到显式 `-RestartMetabase` 或后续 `start.ps1`。
11. **`SET_ANY_DEFINER` 警告**：引导时给 `root@127.0.0.1` 授 `SET_ANY_DEFINER` 在某些路径失败并回退（`root_definer_probe ok=true`、三库仍以 root 导入并建立定义者视图）；恢复报告 `warnings=1` 如实记录，结果正确。
12. **`last_used` 产品行为**：Metabase 0.66 服务端按用户+看板记忆 `last_used_param_values` 并优先于参数默认值；首轮 admin 因历史访问 2026-03-04 导致无参打开显示无快照周，曾误判为缺陷；整改轮脚本先显式 `?week=latest` 归位并记录机制；首轮备份中残留的 `last_used` 亦随备份恢复（§2.4 偏差④）。
13. **Metabase 0.66 OSS 权限限制**：PUT `blocked` 返回 402（需 advanced-permissions token），故只读查看者采用 `view-data=unrestricted` + `create-queries=no`（0.66 下 `legacy-no-self-service` 连已保存卡片也不能运行）；维护者仅分析源 `query-builder-and-native`；`All Users` 与查看者同档；magic groups 3/4 读取保留但 PUT 回写时按 API 行为省略。
14. **原生查询行上限**：Metabase 0.66 默认 2000 行截断（big 态 F2 4181 行、F5 4180 行、F3 06-08 1759 行曾截断/不可见），已设 `unaggregated-query-row-limit=10000`、`aggregated-query-row-limit=10000` 并写入 `verify_metabase` 与文档。
15. **浏览器验收修正**：① `--hide-scrollbars` 隐藏滚动条使 Metabase 预留的 15 px 槽变成假性 `scrollWidth>clientWidth` 溢出，移除后真实滚动条占位下全部适配；② CDP `captureBeyondViewport+clip` 在 SPA 内部滚动容器下只截首屏，`-full` 改为临时扩视口高度后截当前视口；③ 表格列虚拟化使 1366 下只渲染首屏 9 列，经 DEF-05 精简列/全宽堆叠后全部列可渲染。
16. **进程创建受 Job 限制**：`CREATE_BREAKAWAY_FROM_JOB` 在本机受限 Job 下报 `[WinError 5] 拒绝访问`，运行时记录 `fallback=true` 并以 `CREATE_NEW_PROCESS_GROUP | DETACHED_PROCESS` 继续（`creationflags=520`），不要求系统级改动。
17. **证据脱敏补漏（DEF-04）**：整改前 M07 两个文件中的 4 反斜杠转义用户目录路径未被收集器清洗；升级正则/变体后重洗 2 文件，最终全仓扫描用户目录路径 0 命中。
18. **共享机资源**：可用内存 1.2–2.5 GiB，preflight 产生 1 条低内存 WARN（INFO 级不阻断）；离线单测耗时 8.7–11 s 波动（终跑 8.698 s）；性能数字为共享机实测，Q1 多轮采集中位数 0.57–0.70 s，均在 1 s 目标内。
19. **恢复重跑与 `-WriteRepoEvidence` 验证**：`restore01` 首次默认运行（120.81 s）验证了默认不写仓库（`repo_evidence.requested=false/written=false`）；为产出与 DEF-08 一致的入仓恢复证据，删除 `instances/restore01` 与旧恢复证据后带 `-WriteRepoEvidence` 终跑（127.50 s），`repo_evidence.written=true`、`evidence/restore-restore01.json` 19,552 B，随后复核 validate 1175/0/0、权限 126/0、access 110/110 并 stop（residual 0）。两次数字差异来自首启速度波动（Metabase 25.29→21.77 s、verify 55.82→62.15 s 等），非逻辑差异。
20. **证据目录最终形态**：`collect_evidence` 复制 109 文件、扫描 122、改写 92、redactions paths=897/secrets=0/fields=0；`evidence/` 共 193 文件（`INDEX.json` 收录 121 个非图片文件：M01 8、M02 7、M03 4、M05 1、M06 1、M07 68、M08 3、M09 51、M10 43、qa 1、tests 3 + 根 `restore-restore01.json`；另 70 张 PNG、`INDEX.json` 与 `manifest.json`，目录共 193 文件），`INDEX.json` generated_at `2026-12-28T13:38:29Z`。DEF-08 后 M08 仅 3 个 JSON 报告，运行 stdout 日志留在 `<home>/logs/`（不入库）。`tests/` 下 3 个文件为 `offline-unittest.txt`（captured 2026-12-28T12:57:04Z）、`requirements-hash-install.txt`、`autocrlf-clone.txt`。
21. **`--require-hashes` 与 pip 镜像**：本机全局 `pip config` 的 `global.index-url` 为镜像 `https://pypi.douban.com/simple/`，首次 `pip install --require-hashes --no-deps -r config/requirements.txt` 报 `No matching distribution found for PyMySQL==1.2.4`；显式 `--index-url https://pypi.org/simple` 后退出 0，四包（PyMySQL 1.2.4、cryptography 46.0.3、cffi 2.1.1、pycparser 3.12）按 `config/requirements.txt` 的 wheel SHA256 校验安装成功，证据 `evidence/tests/requirements-hash-install.txt`。`provision-runtime.ps1` 已改为 `--require-hashes --no-deps --index-url https://pypi.org/simple --target ... -r config/requirements.txt`，`docs/third-party.md` 已注明镜像差异。
22. **行尾规范化与 `--renormalize`**：Git 2.54 下 `git add -A --renormalize .` 因工作区已删除的历史证据文件报 `fatal: unable to stat ... No such file or directory`（rc=128）；改为先 `git add -A`（登记删除/新增/重命名）再 `git add --renormalize .`（按 `.gitattributes` 重写索引行尾）成功（237 项）。提交后以 `git -c core.autocrlf=true clone` 全新克隆复验：`README.md`/`src/runtime.py`/SQL 为 LF、`scripts/start.ps1` 为 CRLF、日志保持原字节，离线 144 tests OK（`evidence/tests/autocrlf-clone.txt`）。
23. **克隆态哈希一致性（收尾发现并修复）**：首次 `autocrlf=true` clone 中校验 `SHA256SUMS.txt` 发现 62 项失配——工作区有 42 个 JSON、8 个普通日志、2 个 `.py`、2 个 `.txt` 为 CRLF（由 PowerShell/工具输出采集），而 Git 按 `.gitattributes` 在索引/克隆中规范为 LF，`make-manifest` 当时按工作区 CRLF 字节计算；另有 29 个 CRCRLF 审计日志被 Git 判为二进制保持原字节。修复：清空受跟踪文件后 `git checkout -- .` 按索引+属性重建规范工作区（仅 14 个 `.ps1` 为 CRLF、29 个 CRCRLF 日志原样），重新运行 `make-manifest.ps1 -RunId review02`（319 文件），并把 `evidence/INDEX.json` 中 47 个受影响文件的 `bytes`/`sha256` 刷新为规范字节（`generated_at_utc` 与计数不变，仍为 `2026-12-28T13:38:29Z`/121 个非图片文件）。最终提交后再次以 `git -c core.autocrlf=true clone` 全新克隆验证：`SHA256SUMS.txt` 319/319 项与克隆文件一致（0 失配）、`evidence/INDEX.json` 121 项哈希与克隆文件一致（0 失配）、离线 144 tests OK。

## 5. 隐私、安全与合规

- **数据**：全部为合成数据（工单代号、站点、团队、时间均为构造），不含真实客户信息或个人信息。
- **机密保管**：MySQL 账号密码、`metabase_admin.json`、`metabase_users.json`、加密密钥仅存于仓库外 `<home>/secrets/`（权限仅当前用户），不入仓库、不入证据、不入备份的明文恢复文件（`credentials.backup.json` 标记 `root_password_included=false`；恢复密钥只留指纹）；测试用户密码随机生成且不写入文档。
- **证据脱敏**：`collect_evidence.py` 按白名单复制，文本文件统一替换 `<home>`/`<repo>`/`<USERPROFILE>`（含 JSON 双/四反斜杠与正斜杠变体）、实际机密值、JSON 中 password/secret/token 字段、ENV 密码；复制后全量扫描：用户目录路径 **0**、真实密码/密钥值 **0**（仅 `mysql_host=127.0.0.1` 之类假阳性）。备份包、JAR、JDK/MySQL 二进制、下载物、`secrets/` 均不入库（`.gitignore` + 白名单）。
- **网络**：所有服务仅监听 `127.0.0.1`；无公网暴露、无匿名分享、无外部邮件、无统计上报（`MB_ANON_TRACKING_ENABLED=false`、`enable-public-sharing=false`、`email-smtp-host` 空）；仅下载依赖时访问官方源（记录于 `versions.lock`）。
- **数据库最小权限**：`bi_reader` 仅 10 个 `ops_report` 视图 SELECT；`ops_view_owner` 仅 10 张白名单底表 SELECT + 所定义视图 SELECT（DEF-07）；`ops_loader` 仅 `ops_dw` DML；`ops_migrate` 仅 `ops_dw`/`ops_report` + `SET_ANY_DEFINER`；`mb_runtime` 仅 `mb_app`；root 仅 localhost。Metabase 只通过分析源（`ops_report`/`bi_reader`）读数据，不直连 `ops_dw`，不改应用库元数据做业务变更。
- **授权与发布**：未上传 GitHub，未配置 remote；本地 git 提交（首轮 `5a0ed1b` + 整改提交），本地通用身份 `service-ops-bi <dev@service-ops.local>`（无个人 PII）；未改系统环境（系统 Java/MySQL/hosts/DNS 均未动，全部依赖在 `<home>` 便携目录）。
- **隐私扫描证据**：全仓扫描 `C:[\\/]+Users[\\/]+`、真实密码/密钥值、邮箱（仅 `admin/analyst/viewer@service-ops.local` 与 `internal@metabase.com` 占位）结果记录于最终交付说明与 `evidence/INDEX.json`（终局复查 0 命中）。

## 6. 交付物核对

| 交付物（计划书 §交付清单） | 位置 | 状态 |
|---|---|---|
| README（部署/运行/复现） | `README.md` | 已交付（含 review02 整改后命令与性能基线） |
| 版本锁文件 | `versions.lock` | 已交付（JDK 25.0.5.1+2、MySQL 8.4.7、Metabase v0.66.3 / JAR 构建 v0.66.3.4、Python 3.13.4、PyMySQL 1.2.4、cryptography 46.0.3、cffi 2.1.1；含来源/SHA256/日期/端口/授权说明） |
| 依赖与许可 | `requirements.txt`（4 包 + wheel SHA256）、`LICENSE`、`.gitattributes` | 已交付（DEF-02/RISK-01/RISK-02） |
| 数据源/口径/状态机/看板/运行手册/UAT/第三方/面试/周复盘 | `docs/scope.md`、`metrics.md`、`state-machine.md`、`dashboard.md`、`runbook.md`、`uat.md`、`third-party.md`、`interview-notes.md`、`runtime.md`、`fixtures.md`、`weekly-review.md` | 已交付（占位清零、与实现一致） |
| 环境与端口预检、启动/停止/状态 | `scripts/preflight.ps1`、`start.ps1`、`stop.ps1`、`status.ps1`、`scripts/provision-runtime.ps1` | 已交付并实测 |
| 固定样本 | `fixtures/`（10 夹具 × 4 文件 + `MANIFEST.json` + `README.md`）、`src/generate.py` | 已交付（seed=20260601；big 10507 工单/29826 行；人工 expected 独立手算） |
| 迁移/视图/质量/报表 SQL | `sql/migrations/{001,002,003}*.sql`、`sql/views/{001,002}*.sql`、`sql/quality/001_quality_views.sql`、`sql/cards/`（20 卡） | 已交付（DEF-03/05/06/07 整改后） |
| 卡片与看板配置 | `config/cards.json`、`config/settings.json`、`src/setup_metabase.py`、`src/setup_access.py`、`scripts/setup-metabase.ps1` | 已交付（20 卡、2 看板、K1–K8 跳转、角色/权限图） |
| 导入/校验/权限/浏览器/性能/回滚演练 | `src/{load,validate,snapshot,migrate,db,rules,mb_client,verify_permissions,verify_metabase,rebind_datasource,qa_m03_m06,qa_b10_empty_filter,qa_fixture_matrix,qa_browser.mjs,perf_probe,collect_evidence}.py`、`src/qa_m07_rollback.py`、`scripts/{import,backup,restore,rollback,verify-permissions,make-manifest,qa-m07-rollback}.ps1` | 已交付并实测 |
| 测试 | `tests/test_unit_core.py`、`test_offline_generate.py`、`test_rules_load.py`、`test_remediation.py`（144 用例） | 已交付并全通过 |
| 备份/恢复 | `scripts/backup.ps1`、`restore.ps1`、`src/runtime.py`、`src/rebind_datasource.py`、`src/snapshot.py`（回滚） | 已交付并实测（review02 → restore01） |
| 验收记录与证据 | `REVIEW.md`、`evidence/`（M01–M10、qa、tests、INDEX.json；`INDEX.json` 收录 121 个非图片文件 + 70 张 PNG + 索引/清单，共 193 文件）、`evidence/manifest/manifest.json`、`SHA256SUMS.txt` | 已交付（终局重生成） |
| 看板截图 | `evidence/M09/screenshots/`（48 张，含 10 张 `-full`）、`evidence/M10/restore-ui/screenshots/`（22 张，含 5 张 `-full`） | 已交付（非白/底部断言通过） |
| 脱敏日志与恢复演练 | `evidence/M01/`、`M02/`、`M07/`、`M10/`（manifest、grants、restore 报告、restore-ui） | 已交付（备份包/密钥不入库） |
| UAT 与周复盘 | `docs/uat.md`（§8 验收结论表 PASS 10/0/0/0）、`weekly-review.md` | 已交付 |
| 独立验收 | 报告由独立验收人另建 `独立验收报告/<时间戳>/`（含问题清单与整改计划）；本仓仅响应整改并复验 | 不在本仓代写 |

## 7. 遗留问题与后续建议

1. **Q1 残余物化开销**：`v_weekly_summary` 在 latest 周仍需把 81 个周×站点×团队桶物化一次（约 0.57 s，已达标）；若需进一步降至约 25 ms，可把 S1 改为两段式（先解析 latest 为显式周再下推 JOIN）。perf 探针已给出同条件对照（V7/V10 约 0.46–0.54 s latest、26.53 ms 显式周），本轮按 DEF-06 采纳 V10 后未再加两段式。
2. **查看者数据权限折中**：0.66 OSS 无 `blocked` 权限（PUT 402），查看者为 `view-data=unrestricted` + `create-queries=no`；实际边界由集合只读、`bi_reader` 仅视图 SELECT、`ops_view_owner` 白名单 10 表、`create-queries=no` 共同保证。若升级到带高级权限的版本可改为 `blocked`。
3. **S1 不提供点击跳转**：计划中「从汇总进入同条件清单」由 K1–K8 数值卡承载（实测通过）；S1 表格单元格未实现 click_behavior（0.66 原生表单元格行为），已在看板描述与文档说明。
4. **`last_used` 产品行为**：首次无参打开可能显示该用户上次周次；入口使用 `?week=latest` 可强制最新。文档已说明。
5. **待定周专项截图**：未单独制作 2025-12-01 只待定周的浏览器截图；由矩阵 `pending_only` 组、07-20 零分母 UI、03-04 空态与 B10 空态筛选覆盖（`docs/uat.md` 已注明）。
6. **第三方校验**：Metabase 官方未提供独立 SHA256/ASC；采用 HTTPS 官方域 + GitHub release tag + JAR 内 `version.properties` 核对（v0.66.3.4 / hash 109866b / 2026-12-24），已在 `versions.lock`/`docs/third-party.md` 如实说明；Temurin JDK 与 MySQL 有官方校验（SHA256/MD5/ASC，无 gpg 未验签 ASC）。
7. **物理事件表随版本增长**：DEF-03 后 `ticket_event` 只追加、历史版本事件不删除（由 `snapshot_batch` 隔离）；演示/验收规模（万级）无影响，长期运行可按保留策略归档旧版本成员批次（本轮未实施，避免破坏不可变审计语义）。
8. **Metabase 停止方式与首启耗时**：Windows 下 Metabase 以 `taskkill` 停止（无优雅停 REST）；首启 Liquibase 建 224 表需约 3.4 分钟（共享机/慢盘），重启约 48 s。脚本已进度感知等待。

## 8. 复现入口

- 从零复现（新 run id，例如 `review03`）：`./scripts/provision-runtime.ps1`（首次）→ `./scripts/preflight.ps1 -RunId review03` → `./scripts/start.ps1 -RunId review03 -Fresh -ConfirmName review03 -DbPort 13326 -WebPort 13000` → `./scripts/setup-metabase.ps1 -RunId review03` → `import.ps1` golden/late/big → `validate` → `verify-permissions.ps1` → `verify_metabase --expect big` → `qa_browser.mjs --web-port 13000 --run-id review03 --out evidence/M09 --clean` → `perf_probe.py` → `backup.ps1` → `stop.ps1` → `restore.ps1 -From review03 -To restore01 -DbPort 13327 -WebPort 13001 -VerifyExpect big` → 复跑 restore 端 validate/verify → `stop.ps1 -RunId restore01`。完整命令与参数见 `README.md` §3；逐步验收说明见 `docs/uat.md`、`docs/runbook.md`。
- M07 中断/回滚演练：`./scripts/qa-m07-rollback.ps1 -RunId m07 -DbPort 13329 -WebPort 13003 -NoCollect -Json`（独立实例，约 8–9 分钟；详见 `docs/runbook.md` §回滚与 `evidence/M07/`）。
- 证据与哈希：`python -m src.collect_evidence --run-id review02 --restore-run restore01` → `./scripts/make-manifest.ps1 -RunId review02` 生成 `SHA256SUMS.txt` 与 `evidence/manifest/manifest.json`（排除自身与备份/密钥）；逐文件校验命令见 `README.md` §3.1。
- 已有采集物：`evidence/INDEX.json`（文件→大小→SHA256）、`evidence/M10/perf.md`（性能表）、`evidence/M09/browser-qa.json`（808 项检查）、`evidence/qa/fixture-matrix.json`（13 组）、`evidence/M07/m07-summary.json`（M07 断言语义与阶段耗时）。
