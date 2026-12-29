# 运行手册（Runbook）

> **状态（R2 复验，`review03`，2026-12-28/29；R1 归档见 `REVIEW.md` §0.2）**：本手册已按仓库最终实现与整改后R2 实测对齐（`src/runtime.py`、`src/load.py`、`src/snapshot.py`、`src/setup_metabase.py`、`src/setup_access.py`、`src/verify_permissions.py`、`src/verify_metabase.py`、`scripts/*.ps1`、`sql/`、`config/`），并完成独立验收报告整改：`snapshot_batch` 版本成员隔离（`003_snapshot_batch.sql`，发布继承父版本批次集、回滚不改、回滚后再导入不复活被回滚事件）；`ops_view_owner` 改为 10 表 SELECT 白名单（不再 `ops_dw.*` 通配）；`S1_conservation.sql` 改用 V10；`setup-metabase.ps1`/`verify-permissions.ps1`/`restore.ps1` 默认只写 `<home>`、`-WriteRepoEvidence` 才写仓库，入仓统一 `python -m src.collect_evidence`；`qa_browser` 普通截图 `fromSurface`+主区非白断言；看板列与布局调整（S1 由 12 列精简为 10 列、去“计算期末/差异”并保留“是否通过”；F1/F2/F3/F5/F6 各 9 列、F4 7 列，明细去“团队”列、以站点为主维度；F2 省“到期时间/首响时间”、F5 省“首响时间/周初状态”并可交叉查看；F3/F4、F5/F6 全宽堆叠；目标 1366×768 免横向滚动；团队筛选仍生效）；`validate` 对非官方外部 CSV 只做自洽 warning（不 fail）；`.gitattributes`（LF）、`LICENSE`（MIT）、`config/requirements.txt`（固定版本+hash）；Windows 停止 Metabase 增加 `CREATE_BREAKAWAY_FROM_JOB` 尽力而为。**R2 实测（`review03`，2026-12-28/29 收尾）**：离线单测 153 个用例 / 10.380 s OK（`evidence/tests/offline-unittest.txt`；`autocrlf=true` 新 clone 153 用例 / 13.885 s，`evidence/tests/autocrlf-clone.txt`）；夹具矩阵 13 组 0 失败；`validate` golden 376 / late 394 / big 1060（3 批）→ 7 批后 1175/0/0；`verify_permissions` 126/0（`review03` 与 `restore01`）、`--access-only` 110/110；`preflight` `review03` PASS=23/FAIL=0/WARN=1/INFO=5；恢复 `restore01` 终跑（`-WriteRepoEvidence`）168.32 s（R1 归档默认首跑 120.81 s（仅对照）；R2 终跑 `written=true`），`validate` 1175/0、`verify_permissions` 126/0、`verify_metabase` full 291/291、`restore-ui` 389/389（23 图、26 文件：23 图 + 3 文本）；备份 `review03` `backup_id=20261229T031433Z`、6.38 s；M09 浏览器终轮 `review03` 846/846（50 图非白 50/50、布局 110/110、`evidence/M09/` 50 图及报告）；M07 `m07` attempt16 1403/1403、662.17 s、8 偏差（回滚 3→2→1、`snapshot_log` 6 行 `log_id [1,2,4,5,6,7]`、回滚后再导入 v4=golden+EXTRA-1=12 事件/7 工单/3 周、06-01 保持 33.33%、06-08 期初4/新增2/解决0/重开0/期末6/首响 `0/1 = 0.00%`/待定1（EXTRA-1）/超时4（A,D,E,F）、`evidence/M07/` 70 文件）；M10 性能 `m10-perf-review03-20261229T031415Z`（Q1 latest 中位 663.41 ms、Q1b 显式 06-08 28.17 ms、Q2 106.37 ms）；B10 `review03` 34/34；证据终态 `evidence/` 201 文件（126 个 INDEX 收录文件 + 73 张 PNG + `INDEX.json` + `manifest.json`；`INDEX.json` `generated_at=2026-12-29T03:58:51Z`、files 数已回填，另含 PNG 图；连同 `INDEX.json`、`manifest.json`，目录共 201 文件；`redactions={paths:1102,secrets:0,fields:0}`），`SHA256SUMS.txt` 与 `evidence/manifest/manifest.json` 由 `make-manifest.ps1` 最终生成；实例 `m07`、`restore01`、`review03` 均已停止、无残留进程与端口监听。**独立验收记录（整改前，归档）**见 §11.1；整改后复验见 §11.2–§11.4 与 [uat.md](uat.md)；结论以 `REVIEW.md` 终稿为准。参数以 `README.md` 与脚本 `-?`/源码为准。
> **范围**：Windows 本机、仅 `127.0.0.1`、合成数据、单写入器。禁止对外部署、禁止复用旧数据目录、禁止把密码/密钥/原始数据/备份写入仓库。
> 相关文档：[scope.md](scope.md)、[metrics.md](metrics.md)、[dashboard.md](dashboard.md)、[uat.md](uat.md)、[third-party.md](third-party.md)、[runtime.md](runtime.md)、[fixtures.md](fixtures.md)、[../weekly-review.md](../weekly-review.md)。

## 1. 关键约定（先看这一节）

### 1.1 端口、目录与实例

| 项 | 约定 | 说明 |
|---|---|---|
| 业务端口（默认） | MySQL `13326`，Metabase `13000` | 仅绑定 `127.0.0.1`；冲突时改本项目配置或换端口并记录，**不要停止其他项目/系统已有服务**（系统 MySQL 8.0.42 在 3306/33060、系统 Java 17 均不受影响） |
| 恢复目标端口（默认） | MySQL `13327`，Metabase `13001` | 与运行实例隔离，证明读的是恢复库（见 §8） |
| 运行时根 `<home>` | `%LOCALAPPDATA%\ServiceOpsBI`（可用 `SERVICE_OPS_HOME` 覆盖） | 工具、JAR、MySQL 数据、日志、备份、凭据、实例记录均在仓库外受保护目录；仓库只存源码/合成夹具/SQL/文档/脱敏证据 |
| 仓库 | `service-ops-bi` | 不提交运行数据、备份、真实凭据；不推 GitHub |
| 数据库 | `mb_app`（Metabase 元数据）、`ops_dw`（业务仓库）、`ops_report`（报表视图） | 三库统一 `utf8mb4` / `utf8mb4_unicode_ci`；仅新建实例时建库 |
| 运行编号 `RunId` | 每次部署/验收一组唯一编号（如 `review01`）；恢复目标用新编号（如 `restore01`） | 由 `safe` 字符集校验；`instances/<RunId>/`、`backups/<RunId>/` 均按 RunId 隔离 |
| 时区 | MySQL 默认 `+00:00`，存 UTC `DATETIME(6)`；业务周按北京时间（`Asia/Shanghai`）；展示只在 Metabase 转一次 | 详见 [metrics.md](metrics.md) §1.1 |

### 1.2 账号与最小权限

| 账号 | 授权范围 | 用途 |
|---|---|---|
| `root@localhost` / `root@127.0.0.1` | 本机初始化/导入/备份恢复用管理员（带密，仅存在于 `<home>/secrets/credentials.json`）；不用于日常导入/报表/Metabase 连接 | `start` 引导、`backup`/`restore` 内部使用 |
| `mb_runtime@127.0.0.1` | 仅 `mb_app.*` ALL | Metabase 应用库连接；**不能读 `ops_dw`/`ops_report`** |
| `ops_migrate@127.0.0.1` | `ops_dw.*`/`ops_report.*` ALL WITH GRANT OPTION，另 `SET_ANY_DEFINER ON *.*`（用于创建 `DEFINER=ops_view_owner` 的视图） | 迁移、建视图、授权；恢复时先重建定义者与权限 |
| `ops_view_owner@127.0.0.1` | **无 `ops_dw.*` 通配**；仅按表 SELECT 白名单 10 表：`dim_site`、`dim_team`、`import_batch`、`ticket_event`、`snapshot_version`、`published_snapshot`、`weekly_period`、`weekly_ticket`、`snapshot_log`、`snapshot_batch`；另保留对 10 个 `ops_report` 视图的 `SELECT`（嵌套 definer 视图所需）；全部报表/质量视图的 `DEFINER`（`SQL SECURITY DEFINER`）。排除 `raw_event`、`reject_row`、`schema_migration` 与 `q_*` | 不用于登录；不能读审计/坏批/迁移表；恢复时需先重建 |
| `ops_loader@127.0.0.1` | 仅 `ops_dw.*` SELECT/INSERT/UPDATE/DELETE，**无 DDL** | 导入器连接 `ops_dw`；不能读 `ops_report`/`mb_app` |
| `bi_reader@127.0.0.1` | 仅 `ops_report` 的 10 个视图逐个 `SELECT`（无库级权限） | Metabase **分析源**连接；不能直读 `ops_dw` 底表/质量视图、不能写 |

> 真实口令只放 `<home>/secrets/credentials.json`（`start` 首次运行自动生成）；Metabase 管理员凭据在 `<home>/secrets/metabase_admin.json`（`setup-metabase` 生成）。**不要写进命令行、README、日志或证据**。

### 1.3 脚本与用途（参数已与 `scripts/*.ps1` 当前实现核对）

| 脚本 | 用途 | 典型调用 |
|---|---|---|
| `scripts/provision-runtime.ps1` | 下载/校验/解压固定版本运行时资产到 `<home>`（JDK 25、MySQL 8.4.7、Metabase JAR、PyMySQL/cryptography 装入 `<home>/pydeps`）；幂等，已有且哈希一致则跳过 | `./scripts/provision-runtime.ps1`；仅校验 `./scripts/provision-runtime.ps1 -VerifyOnly`（可选 `-Home -Python`） |
| `scripts/preflight.ps1` | 只读预检：机器、端口、工具/版本/哈希、路径、凭据、仓库是否混入运行数据；失败非零退出 | `./scripts/preflight.ps1 -RunId review01`（可选 `-DbPort -WebPort -Json -NoEvidence`） |
| `scripts/start.ps1` | 按 `RunId` 创建/复用实例并启动 MySQL 与 Metabase；首次自动初始化 datadir、建库建号、套用迁移/视图/授权；记录 PID/端口/UUID；等待健康 | `./scripts/start.ps1 -RunId review01`（可选 `-DbPort -WebPort -Fresh -ConfirmName review01 -Json`） |
| `scripts/status.ps1` | 查看单个/全部实例实时状态（进程/端口/健康/已发布版本/活跃导入/最近备份） | `./scripts/status.ps1 -RunId review01` 或 `./scripts/status.ps1` |
| `scripts/stop.ps1` | 按归属停止实例（先 Metabase 后 MySQL）；幂等 | `./scripts/stop.ps1 -RunId review01` |
| `scripts/import.ps1` | 导入夹具批次：校验、物化、对账、发布；失败/拒绝/中断有独立退出码 | `./scripts/import.ps1 -RunId review01 -Fixture golden` |
| `scripts/backup.ps1` | 一致性备份：停 Metabase（MySQL 保留）、`read_only=ON`、`mysqldump` 三库、生成授权/恢复包/manifest；默认备份后 Metabase 保持停止 | `./scripts/backup.ps1 -RunId review01`（可选 `-RestartMetabase -Json`） |
| `scripts/restore.ps1` | 从备份包恢复到全新实例/新端口：重建定义者与账号→导入三库→重放授权→启动 Metabase→重绑分析源→校验；默认只写 `<home>/evidence`，`-WriteRepoEvidence` 才写仓库脱敏副本 | `./scripts/restore.ps1 -From review01 -To restore01 -DbPort 13327 -WebPort 13001`（可选 `-BackupDir -VerifyExpect <夹具名> -SkipMetabaseRebind -WriteRepoEvidence -Json`） |
| `scripts/rollback.ps1` | 将 `published_snapshot` 切回旧版本并记录 `ROLLBACK`；不删事件、不改 `snapshot_batch`、不重写历史 `weekly_ticket`；回滚后再导入基于目标版本批次集合生成新版本 | `./scripts/rollback.ps1 -RunId m07 -ToVersion 2 -Actor m07-drill -Reason "回滚演练"`（可选 `-DbPort -ReportPath -Json`） |
| `scripts/qa-m07-rollback.ps1` | M07 中断与回滚演练入口：独立一次性实例（默认 RunId `m07`、端口 `13329/13003`），依次执行 started 中断、before_commit 中断与 hold 观察、回滚、改名副本、conflict、夹具矩阵并收集脱敏证据到 `evidence/M07/`；不触碰保留 RunId/端口 | `./scripts/qa-m07-rollback.ps1`（可选 `-RunId -DbPort -WebPort -Json -KeepOnFailure -NoCollect`） |
| `scripts/setup-metabase.ps1` | 经 Metabase HTTP API 初始化/重建管理员、设置、数据源、集合、20 张卡片、两张看板与角色/集合/数据权限；不直接改 `mb_app`；默认只写 `<home>/logs`，`-WriteRepoEvidence` 才写仓库 | `./scripts/setup-metabase.ps1 -RunId review01`（可选 `-DbPort -WebPort -SkipAccess -Timeout 300 -WriteRepoEvidence`） |
| `scripts/verify-permissions.ps1` | 核对 MySQL 授权（`verify_permissions.py`，含 `ops_view_owner` 白名单与负向用例）与 Metabase 角色/集合/数据权限（`verify_metabase.py --access-only`），两层都通过才退出 0；默认只写 `<home>/logs` | `./scripts/verify-permissions.ps1 -RunId review01`（可选 `-DbPort -WebPort -WriteRepoEvidence`） |
| `scripts/make-manifest.ps1` | 对交付仓库生成 `SHA256SUMS.txt` 与 `evidence/manifest/manifest.json` | `./scripts/make-manifest.ps1 -RunId review01`（可选 `-OutFile`） |

> 说明：`setup-metabase.ps1`、`verify-permissions.ps1`、`restore.ps1` 的 `-WriteRepoEvidence` 是阶段 3 整改统一口径（默认不写仓库）；脚本参数与 `README.md` 同步，如实现细节调整以脚本 `-?` 与源码为准。证据入仓统一由 `python -m src.collect_evidence` 完成（见 §11）。

### 1.4 凭据与环境变量（只列变量名/键名，值不落仓库）

- `<home>/secrets/credentials.json`：由 `start` 首次运行自动生成，含 `mysql_root`、`mysql_root_localhost`、`ops_migrate`、`ops_view_owner`、`ops_loader`、`bi_reader`、`mb_runtime`、`metabase_encryption_key`。`MB_ENCRYPTION_SECRET_KEY` 用于加密 Metabase 数据源凭据：**恢复时必须使用同一把密钥**（恢复脚本会比对密钥指纹与 JAR sha256）；密钥与备份分开保管，不写进证据。
- `<home>/secrets/metabase_admin.json`：`{email: admin@service-ops.local, password, first_name, last_name}`，由 `setup-metabase.ps1` 首次通过 `/api/setup` 创建合成管理员时生成；用于重建看板与恢复后重绑数据源。
- Metabase 子进程环境由 `start.ps1`（`runtime.py`）注入并记录在 `instances/<RunId>/metabase/env.json`（密码/密钥脱敏为 `***REDACTED***`）：`MB_DB_TYPE=mysql`、`MB_DB_CONNECTION_URI=jdbc:mysql://127.0.0.1:<db_port>/mb_app?useSSL=false&allowPublicKeyRetrieval=true&serverTimezone=UTC`、`MB_DB_HOST/PORT/DBNAME/USER/PASS`、`MB_JETTY_HOST=127.0.0.1`、`MB_JETTY_PORT=<web_port>`、`MB_ENCRYPTION_SECRET_KEY`、`MB_SITE_URL=http://127.0.0.1:<web_port>`、`MB_ANON_TRACKING_ENABLED=false`、`MB_CHECK_FOR_UPDATES=false`。
- 启动器会先清除继承的 `MB_*`、`JAVA_TOOL_OPTIONS`、`_JAVA_OPTIONS`、`JDK_JAVA_OPTIONS`，避免外部环境污染。
- 导入/回滚/校验脚本的数据库凭据由脚本从 `<home>/secrets/credentials.json` 读取；不要手工在命令行传密码。
- JVM 额外参数：`-Djdk.net.hosts.file=<home>/instances/<RunId>/metabase/hosts-java`。原因见 §10 已知限制（主机名含中文 + 系统 ANSI 代码页导致 JVM 取到乱码主机名、Quartz 启动失败）；只影响该 JVM，不改系统 hosts/DNS。

## 2. 前置条件与预检

### 2.1 机器与依赖

- Windows 本机；Python 3.13.4；独立 Temurin JDK 25.0.5.1+2（不替换系统 Java 17）；MySQL 8.4.7 便携版（不复用系统 MySQL 8.0.42 或旧数据目录）；原版 Metabase OSS v0.66.3 JAR（JAR 内部 `version.properties` 为 `v0.66.3.4`，sha256 以 `versions.lock` 为准）；PyMySQL 等装在 `<home>/pydeps`。版本/来源/哈希以 `versions.lock` 为准。
- 可选：Node 24.21.0 与 Chrome 159 仅用于本机验收/截图，不随仓库分发，不是运行时依赖。
- 无 Docker 依赖；不注册 Windows 服务；不全局安装。
- 磁盘：`<home>` 需容纳 MySQL 数据、备份、日志与 JAR；导入/备份/恢复前确认空间充足。
- 内存：单实例约 MySQL 0.4–0.5GB + Metabase JVM 堆上限 1400MB；如同时运行两个 Metabase 实例可能紧张，可先停源实例再恢复或调整 `config/settings.json` 的 `metabase.memory_mb`（以 README 为准）。

### 2.2 预检

```powershell
./scripts/preflight.ps1 -RunId review01
# 预期：退出码 0；逐项输出 PASS/FAIL/WARN/INFO 表与 JSON；任何 FAIL 非零退出
```

`preflight.ps1` 只读、不启动/不修改服务，检查项包括（以脚本为准）：

1. OS/架构、磁盘剩余、可用内存；
2. 默认/目标端口（`13326`/`13000` 及恢复用 `13327`/`13001`）状态：被本项目管理实例占用记 PASS 并注明归属，被其他进程占用报 FAIL；**不要杀占用端口的其他进程**，改本项目端口/RunId 并记录；
3. 工具存在与版本：Java 25（非系统 17）、`mysqld`/`mysql`/`mysqladmin`/`mysqldump` 8.4.7、`metabase.jar` 存在与哈希、`pydeps` 可 import `pymysql`；
4. 运行时目录可写、凭据存在或可生成（只报键名/变量名，不打印值）；
5. 仓库未混入运行数据/密钥（`instances/`、`backups/`、`secrets/` 等不进仓库）；系统已有 Java/MySQL 仅作信息报告。

证据：默认写 `<home>/evidence/preflight-<UTC>.json/.txt` 与 `preflight.json`；`-NoEvidence` 关闭。仓库内如需保留，按 [uat.md](uat.md) M01 摘录脱敏。

### 2.3 首次部署（新实例）

> 新实例的 MySQL 初始化、建库建号、迁移/视图/授权由 `start.ps1` 自动完成（内部调用 `migrate.apply_migrations`，幂等）；Metabase 管理员、设置、数据源、卡片、看板与权限由 `setup-metabase.ps1` 完成。禁止在非空目录初始化、禁止复用旧数据目录。

1. **准备受保护目录与依赖**：按 `versions.lock` 准备 `<home>/tools/jdk-25.0.5.1+2`、`<home>/tools/mysql-8.4.7-winx64`、`<home>/metabase/metabase.jar`、`<home>/pydeps`（PyMySQL 1.2.4、cryptography 46.0.3 等）；推荐直接运行 `./scripts/provision-runtime.ps1`（下载 + SHA256 校验 + 解压/复制 + `pip --target`，幂等），仅核对已有资产用 `./scripts/provision-runtime.ps1 -VerifyOnly`。仓库仅放源码/夹具/SQL/文档/脱敏证据。
2. **预检**：`./scripts/preflight.ps1 -RunId <id>` 通过（或明确记录告警项）。
3. **启动并初始化**：`./scripts/start.ps1 -RunId <id>`。脚本按两阶段引导初始化空 datadir（`my.bootstrap.ini` 无 `skip-name-resolve` 建 `root@localhost`/业务账号，再写正式 `my.ini` 并重启）：`--initialize-insecure` + 临时引导配置用于首次以空密码 TCP 连接建立账号/库，随后切换正式 `my.ini`（`skip-name-resolve`）；**任一步失败时清理临时 datadir 与引导配置**，不留下半初始化目录（以 `runtime.py` 实现为准，失败后重试用干净新实例）。自动建库 `mb_app`/`ops_dw`/`ops_report`（`utf8mb4_unicode_ci`）、建运行账号并授权（`ops_view_owner` 仅 10 表白名单）、套用 `sql/migrations/001_schema.sql`、`002_snapshot_log.sql`、`003_snapshot_batch.sql`、`sql/views/001_report_views.sql`、`sql/views/002_followup_views.sql`、`sql/quality/001_quality_views.sql`，再启动 Metabase 并等待健康。首次启动 Liquibase 迁移可能需数分钟（健康等待：180s 无日志增长失败、总上限 900s）。
4. **核对实例记录**：`<home>/instances/<id>/instance.json` 记录 PID/端口/`mysql_server_uuid`/JAR sha256/版本等；`./scripts/status.ps1 -RunId <id>` 实时核对回环监听与健康。
5. **Metabase 初始化/重建**：`./scripts/setup-metabase.ps1 -RunId <id>`（默认等待健康 300s）。脚本经 `/api/setup` 创建合成管理员、固化站点设置（站点名“服务工单运营分析”、时区 `Asia/Shanghai`、`site-locale=zh`、`start-of-week=monday`、关闭匿名统计/公共分享/邮件、`unaggregated-query-row-limit=10000`、`aggregated-query-row-limit=10000` 并读回校验）、创建数据源“服务工单运营分析（ops_report 只读）”（`bi_reader`、`ops_report`、`additional-options=allowPublicKeyRetrieval=true`）、集合“运营验收”、20 张卡片、两张看板及角色/集合/数据权限（含 `analyst@service-ops.local`、`viewer@service-ops.local` 测试账号与 magic groups）。报告默认写 `<home>/logs/setup-metabase-<run>.json`（不再直接写仓库）；需入仓时加 `-WriteRepoEvidence`（写脱敏副本到 `evidence/M08/setup-metabase.json`），或由 `collect_evidence` 统一收集。
6. **权限核对**：`./scripts/verify-permissions.ps1 -RunId <id>`（MySQL 矩阵含 `ops_view_owner` 白名单与负向用例 + Metabase 角色/集合/数据权限正反例；两层都通过退出 0；默认写 `<home>/logs`，`-WriteRepoEvidence` 才写仓库 `evidence/`）。
7. **首次导入与验收**：按 §4 导入 `golden`、`late` 等夹具，按 [uat.md](uat.md) M01–M10 执行并采集证据。
8. **记录环境**：RunId、端口、实例 UUID、工具/JAR 版本与哈希、数据摘要；作为 M01/M10 证据。

## 3. 启停与健康检查

### 3.1 启动

```powershell
./scripts/preflight.ps1 -RunId review01
./scripts/start.ps1 -RunId review01
./scripts/status.ps1 -RunId review01
Invoke-RestMethod http://127.0.0.1:13000/api/health
```

- 首次 `start` 创建 `<home>/instances/<RunId>/` 并初始化；同 RunId 已停止时幂等复用 datadir 重启；仍在运行时报错非零。
- `-Fresh` 会删除并重建 `<home>/instances/<RunId>`：必须先 `stop.ps1` 且传 `-ConfirmName <RunId>` 精确确认；非交互下缺/错确认直接报错、不删除任何东西。
- 启动校验：端口被占且不属于本实例时报错，不杀占用者；健康后核对 web 端口仅监听 `127.0.0.1` 且 listener PID 为本次启动进程、`mb_app` 已生成 Metabase 元数据表（证明使用 MySQL 而非 H2）。
- 健康失败：先查 Java 版本（需 25）、JAR 路径、`mb_runtime` 对 `mb_app` 的权限、MySQL 是否可达、端口占用、Metabase 日志 `metabase/logs/metabase.out.log`/`metabase.err.log`（脱敏后保存）；不要连续盲目重试。
- 已知启动坑：若日志报 `Cannot run without an instance id` / `UnknownHostException`，检查 `<instance>/metabase/hosts-java` 是否生成、JVM 命令是否带 `-Djdk.net.hosts.file`（见 §10）。
- 重启后必须复查：账户、集合、卡片、看板仍在（M01），说明元数据持久化到 `mb_app`；若丢失，检查是否误用 H2/临时目录。

### 3.2 停止

```powershell
./scripts/stop.ps1 -RunId review01
# 核对端口/进程/残留；按归属关闭，不误杀其他项目进程
```

- 正常顺序：先停 Metabase，再停 MySQL；`stop` 只操作 `instance.json` 中记录的 PID 且做归属校验，幂等。
- Metabase 停止：`taskkill /PID <pid>`（温和）→ 15s → 若仍存活则 `taskkill /F` → 30s；Windows 上 `java.exe` 通常温和方式无效，实际走强制终止，`stop` 结果记录 `force_used`，证据中如实记录，不宣称“优雅关闭”。MySQL 用 `mysqladmin shutdown`。
- 停止后核对端口已释放、无残留 Java/mysqld 子进程；如无法安全清理，记录位置与原因。
- 恢复目标实例独立停止（如 `./scripts/stop.ps1 -RunId restore01`）。

## 4. 导入（批次、重放、坏批次、中断）

### 4.1 正常导入

```powershell
./scripts/import.ps1 -RunId review01 -Fixture golden
./scripts/import.ps1 -RunId review01 -Fixture late
# 可选：-CsvPath <path> -Actor <name> -DbPort <int> -CrashStage started|before_commit -HoldSeconds <秒> -ReportPath <file> -NoReport
```

- 夹具（当前 10 个）：`golden`、`late`、`big`、`pending`、`edge`，以及 `fixtures/scenarios/` 下 `pending_only`、`conflict`、`bad_mixed`、`custom_week`、`boundary`；口径与逐周预期以 `fixtures/README.md`、各夹具 `EXPECTED.md` 与 [fixtures.md](fixtures.md) 为准。
- `import.ps1` 调用 `src/load.py`（单写入器：MySQL `GET_LOCK('service_ops_bi_import',30)`；先提交 `import_batch` 行 `started`，校验通过后在同一事务写事件/版本/指针/批状态；失败回滚并独立事务留痕）。
- 退出码（`scripts/import.ps1` 头注释约定，原样传递 `src/load.py`）：`0` = batch processed and recorded（`committed`/`duplicate`/`rejected` 均属已正确落账的导入结果）；`1` = runtime/argument error（运行目录/实例归属/参数/依赖等前置校验失败或未捕获运行错误）；`3` = injected interruption（`-CrashStage started|before_commit` 注入中断；提交前被杀则事务回滚）。摘要同时给出 `outcome`、`before_version`/`after_version`、`new`/`duplicate`/`rejected`/`blocked`、`batch_id`。
- 导入前：核对运行实例归属、当前发布版本、`published_snapshot`；保存导入前版本/指针作为对比基线。
- 导入后核对（看板 + SQL + 计数）：
  1. 批次计数：输入 = 新增 + 重复 + 拒绝（拒绝中含无效/冲突行与整批阻断的合法行；以 `import_batch`/`reject_row` 字段语义为准）；
  2. 正式事件新增数；`reject_row` 行号/原因；
  3. 发布版本/`PUBLISH` 记录（`snapshot_log`）；候选校验（守恒 diff=0、首响/清单）；
  4. **外部 CSV（阶段 3 整改，DEF-10）**：`-CsvPath <path>`（含与 `-Fixture` 混用，按外部 CSV 处理；`fixture_name` 仅保留标签）不套官方夹具 `expected.json`；`validate` 以 `sha256` 判定是否官方夹具，非官方文件只做自洽对账（守恒、计数、事件链、`snapshot_batch` 版本成员等）并给 `self-consistency warning`，不因与官方 expected 不符而 fail。官方夹具仍按 `expected.json` 严格校验。
  4. 周报 KPI 与清单同版本、同筛选、自洽；
  5. 把命令、退出码、输出、前后版本、证据路径记入证据（脱敏；由 lead 统一采集）。

### 4.2 重复、换文件名、重放

- 完全重复批次/换文件名：新增 0、无新版本、无 `PUBLISH`；旧版本保持；结果不变（`import_batch` 状态 `duplicate`，仍有独立批次记录）。
- 重放已发布批次：同上（幂等）；核对 `import_batch` 状态与 `snapshot_log` 无新增 `PUBLISH`、`snapshot_version` 行数未增。
- 同批次内同键同内容：后行按 duplicate 跳过；同键异内容：整批拒绝（`CONFLICT_KEY_CONTENT`）。跨来源同号工单独立。

### 4.3 冲突与坏批次

- 同键异内容：整批拒绝（`rejected`）；旧版本稳定；旧事件不被覆盖；`reject_row` 可定位冲突键/行号/原因；修正后**以新批次**重试。
- 含合法行的坏批次（如未创建先解决、无时区、缺字段、未知优先级/站点/团队、非法转换、同刻多事件 `AMBIGUOUS_ORDER`、属性变化 `ATTRIBUTE_CHANGE` 等）：整批拒绝；合法行标 `BLOCKED_BY_BATCH` 也不发布；`reject_row row_no=0` 记 `BATCH_REJECTED`；输出逐行原因。
- 失败记录在独立事务留痕；失败/拒绝批次不对外可见（视图只读当前发布版本）；`published_snapshot` 与旧版本不变。
- 重试：修正源文件生成新批次（新 `batch_id`）；不要手工改正式表或删失败记录。

### 4.4 中断后恢复（M07）

`import.ps1 -CrashStage` 支持两种受控注入（仅作用于本次导入进程）：

| 阶段 | 行为 | 现场 | 恢复/验证 |
|---|---|---|---|
| `started` | 在 `import_batch` 以 `started` 提交后立即 `os._exit(3)` | 旧指针与旧版本仍可见；留下 `status='started'` 批次；此时 `backup.ps1` 拒绝备份 | 下一次导入开始前自动把遗留 `started` 批次标 `rejected`/`INTERRUPTED_BEFORE_COMMIT` 并写 `reject_row row_no=0`，随后继续；重放同一夹具成功后新批次为 `committed` 且只发布一次 |
| `before_commit` | 候选版本已写入但未提交时持锁睡眠（`-HoldSeconds`）或被杀即回滚 | 旧指针与旧版本仍可见；候选不发布；批仍 `started` | 观察 `backup.ps1` 因活跃导入而拒绝；进程退出后按 `started` 遗留处理或重放 |

1. 注入前记录当前版本/指针与看板数字。
2. 注入后核对：`import_batch` 状态、`published_snapshot`、`snapshot_log`、`weekly_ticket` 版本行；用户所见看板仍是旧版；无半批数据可见。
3. 按上表处理遗留 `started` 批（下一次导入自动收尾）或重跑同一夹具；重跑成功后核对只发布一次（版本号 +1、`snapshot_log` 仅一条新 `PUBLISH`、任一版本无重复发布）。
4. 不要用“重跑两次看结果一样”代替“只发布一次”的证据；需查 `snapshot_log`/版本号/行数。
5. 若批状态为 `rejected`（`INTERRUPTED_BEFORE_COMMIT`/`COMMIT_FAILED`/`RECONCILIATION_FAILED` 等）：保留为历史留痕，不删记录；修正/重放成功后以新批次 `committed` 发布。

## 5. 发布版本回滚（`rollback.ps1`）

> 适用：已发布的新版本需要撤回，看板切回旧版本；**不删除**事件、**不改 `snapshot_batch`**、不重写历史 `weekly_ticket`、不删除 `snapshot_log`；回滚后再导入以当前指针版本的批次集合为基生成新版本（被回滚批次不参与、不复活）。环境级回滚（恢复失败回旧实例）见 §8.5。

1. 确认目标旧版本存在（`weekly_ticket` 中该 `snapshot_version` 行完整）及当前指针/日志（`status.ps1` 或 `rollback` 前查询 `snapshot_version`/`published_snapshot`）。
2. 执行：

```powershell
./scripts/rollback.ps1 -RunId review01 -ToVersion 1 -Actor reviewer -Reason "回归演练"
# 可选：-DbPort <int>（未给时从 instance.json 读取；无实例记录时直接报错，不回退 13326）-ReportPath <file> -Json
```

3. 预期（`src/snapshot.py` 实现）：
   - 取导入锁并锁定当前指针与目标版本；目标不存在/等于当前版本/无指针时报错；
   - 当前版本置 `superseded`（记 `superseded_at_utc`），目标版本置 `published`（清 `superseded_at_utc`）；
   - `published_snapshot` 指向目标版本，`published_at_utc` 更新为**回滚时刻**，`published_by_batch` 为目标版本批次；
   - `snapshot_log` 追加 `ROLLBACK`（`from_version`、`to_version`、`actor`、`reason`、`batch_id=NULL`、`created_at_utc`）；旧版本原始 `PUBLISH` 时间仍保留在 `snapshot_log`；
   - `snapshot_version.status` 仅 `published`/`superseded`（**无 `rolled_back` 状态**）；事件、`weekly_ticket`、`import_batch`、`snapshot_batch` 均不删改。
4. 核对：视图按新指针过滤；KPI/清单/守恒与旧版本一致（如 `review01` 回滚到 v1 后 06-01 周回到 `1/3 = 33.33%`、超时未响应含 A、D；v1=`golden`、v2=`late` 补录、v3=`big` 的发布时刻分别为 2026-12-28 14:04:15/14:04:29/14:04:31，见 §5 表与 §11）；`bi_reader` 权限不变；`rollback` 报告默认写 `<home>/logs/rollback-<run>-to-v<N>-<UTC>.json`，记录 `from_version`/`to_version`/`rolled_back_at_utc`。**回滚实跑由 M07 独立实例覆盖**：`m07` 上 `rollback 3→2`（late）与 `rollback 2→1`（golden）均 rc=0，`snapshot_log` 追加 `ROLLBACK` 3→2 与 2→1（actor `m07-drill`、`batch_id=null`），`validate`/`verify` 通过（终版 `m07`：`validate late` 488/0、`verify --expect late` 343/343、`validate golden` 488/0、`verify --expect golden` 352/352；见 `evidence/M07/m07-validate-*.json`/`m07-verify-*.json`）。回滚后读数：3→2（late v2）06-01 `2/3 = 66.67%`、超时 [A]、F1 1 行 A；2→1（golden v1）06-01 `1/3 = 33.33%`、超时 [A,D] 2 行、F1 A,D、期初1/新增4/解决2/重开1/期末4/待定1（E）；`m07` `snapshot_log` 最终 6 行 `log_id [1,2,4,5,6,7]`（#1 PUBLISH None→1 batch2；#2 PUBLISH 1→2 batch3；#4 PUBLISH 2→3 batch5；#5 ROLLBACK 3→2 v2；#6 ROLLBACK 2→1 v1；#7 PUBLISH 1→4 batch9；#3 为空号，`before_commit` 崩溃事务自增消耗后回滚）。回滚后未单独截看板画面（browser 仅在 `review01` v3 上运行）；`review01` 本身保持 v3，未执行回滚（其 06-01 为 `2/3 = 66.67%`、超时仅 A）。
5. 回滚后再导入（`snapshot_batch` 版本成员，阶段 3 整改）：新版本号 = 当前最大版本 + 1，`snapshot_batch` 继承**当前指针版本**的批次集合并加入本批；被回滚（`superseded`）批次的事件不参与物化、不复活。`m07` 实测（回滚 `v3→v1` 后导入 `rollback_extra` 1 行新单）：v4 成员 = golden 11 事件 + 1 行 = **12 事件 / 7 工单 / 3 周**（cutoff `2026-06-08 09:00` 北京；`ticket_event` 物理表仍保留 29827 行旧批审计，batch 2/3/5/9；`v_ticket_timeline`/`v_event_detail` 06-08 周仅 2 行：F（batch2，`introduced_version=1`）与 EXTRA-1（batch9，`introduced_version=4`））；06-01 周保持 `1/3 = 33.33%`、超时 [A,D]、待定 1（E），v2 的 D 回复不复活；**v4 的 06-08 周**：期初 4（A,C,D,E）、新增 2（F、EXTRA-1）、解决 0、重开 0、期末 6、首响达标 `0/1 = 0.00%`（仅 F 进分母：06-08 00:00 创建、due 01:00、未回复）、待定 1（EXTRA-1，due 06-08 13:00）、超时未响应 4（A,D,E,F）；F 已到期未回复（overdue=1、pending=0、`last_status=开放`），E 在 cutoff 09:00 已到期仍开放无回复进入超时（非本周新增，不进分母/待定）；`v_followup_list` 06-08 共 6 行（A,C,D,E,EXTRA-1,F），`v_pending_list` 仅 `helpdesk:EXTRA-1`；05-25、06-01 与 golden v1 一致。不得覆盖旧版本或删除日志。
6. 看板 V1/F7 会显示“数据截至”为旧版本对应周期与当前发布时刻，动作列可区分 `PUBLISH`/`ROLLBACK`。

## 6. 备份（`backup.ps1`）

### 6.1 前置条件与流程

- 实例 MySQL 必须在跑；若 Metabase 不在跑，仅当实例已标记 `metabase_stopped_for_backup`/`status=mysql_only`（上次备份后未重启）才允许。
- **拒绝活跃导入**：`ops_dw.import_batch` 中存在 `status='started'` 时脚本报错退出非零并列出批次；先按 §4.4 收尾。
- `backup.ps1` 自动：停 Metabase（保留 MySQL，记录停服方式）→ `SET GLOBAL read_only=ON` 并回读（再次确认无 `started` 批）→ 采集三库 inventory 与各账号 `SHOW GRANTS` → `mysqldump` 依次导出 `ops_dw`、`ops_report`、`mb_app` → dump 完成即 `read_only=OFF` → 生成授权清单/恢复包/manifest/证据。
- 备份完成后 **Metabase 保持停止**（`instance.json`: `status=mysql_only`、`metabase_stopped_for_backup=true`），MySQL 继续运行；只有 `-RestartMetabase` 才自动重启 Metabase。之后可直接 `restore.ps1`（源实例保持停止即可），或 `start.ps1 -RunId <id>` 重启 Metabase，或 `stop.ps1 -RunId <id>` 幂等收尾。
- 备份目录位于 `<home>/backups/<run_id>/<backup_id>/`（仓库外）；备份文件与恢复凭据**禁止**复制进仓库/报告包。

### 6.2 备份包内容（`<home>/backups/<run_id>/<backup_id>/`）

```text
manifest.json                        # schema: service-ops-bi.backup.v1；version/uuid/ports/files sha256/row_counts/grants/quiesce/recovery 指纹
dumps/ops_dw.sql                     # mysqldump --databases，自带 CREATE DATABASE/USE
dumps/ops_report.sql
dumps/mb_app.sql
grants/grants.sql + grants/*.txt     # 全部账号 SHOW GRANTS（无密码哈希）
recovery/credentials.backup.json     # 服务账号密码 + Metabase 加密密钥（不含 MySQL root 密码明文）
recovery/account_rebuild.md          # 账号重建说明：SQL 模板 + 授权清单 + 密码占位符
recovery/metabase_admin.backup.json  # 仅当备份时 secrets/metabase_admin.json 存在
```

- `mysqldump` 参数：`--single-transaction --routines --triggers --events --hex-blob --set-gtid-purged=OFF --no-tablespaces --default-character-set=utf8mb4 --result-file=<file> --databases <db>`（避免 Windows 重定向编码问题）；账号 `root@127.0.0.1`，密码经 `MYSQL_PWD` 传入。
- 证据：`<home>/evidence/backup-<run_id>-<backup_id>.json`（schema `service-ops-bi.backup-evidence.v1`）；仓库不自动复制备份证据，按 UAT 摘录脱敏。
- 失败时写 `ok:false` 的 fail manifest、释放 `read_only`、保留现场并报错非零。

### 6.3 备份后验证（`review03` R2 实测，2026-12-29）

- **实测结果**：`./scripts/backup.ps1 -RunId review03` 退出码 0；`backup_id=20261229T031433Z`；`total_seconds=6.38`（`metabase_stop` 2.97 s、`quiesce` 0.16 s、`inventory` 0.59 s、`dump` 2.25 s、`unquiesce` 0.08 s、`manifest` 0.0 s）。Metabase 以 `taskkill /F` 停止（`graceful_unsupported=true`、`force_used=true`）；`active_imports_before=0`/`after=0`、`read_only_on=true`、`read_only_verified=true`、`read_only_released=true`；备份后 Metabase **保持停止**（`metabase_stopped_for_backup=true`、`restart_requested=false`、`status=mysql_only`），MySQL 保持运行。
- **包内容**：三库 `mysqldump --result-file`：`ops_dw` 27,112,457 B（sha256 `28827a9b…`）、`ops_report` 37,864 B（`75c76978…`）、`mb_app` 5,010,754 B（`805f264a…`）；`manifest.json` 与 `manifest_sha256=bef14f6a40c0d0d4fea1e4a3e1d9ea9de1be454f2cc9e3bbcd8842955b7cfe44`，包内 15 个文件（3 dump + 8 grants + 3 recovery + manifest）SHA256 全部核对一致；`grants/grants.sql` + 7 个账号 `SHOW GRANTS`（`root_localhost`、`root_127.0.0.1`、`ops_migrate`、`ops_view_owner`、`ops_loader`、`bi_reader`、`mb_runtime`）；`recovery/credentials.backup.json`（`root_password_included=false`，不含 MySQL root 明文口令）、`recovery/account_rebuild.md`、`recovery/metabase_admin.backup.json`；`metabase_encryption_key_present=true`、密钥 sha256 `a941aca04a8c890fa9fd4acac680fcd1e387552df306529a2b1912b958d43ffe`。
- **inventory 对照**：`ops_dw` 13 表 + 5 视图、107,018 行；`ops_report` 0 表 + 10 视图；`mb_app` 201 表 + 23 视图、6,329 行。
- **位置与证据**：备份包 `<home>/backups/review03/20261229T031433Z/`（运行区，不入仓库/报告包）；证据已入仓：`evidence/M10/backup-20261229T031433Z.json`、`backup-manifest.json`、`backup-grants-*.txt`（7 账号）与 `backup-grants.sql`；不含口令/密钥。
- **备份后收尾**：`./scripts/stop.ps1 -RunId review03` 成功（Metabase 已停，仅 `mysqladmin shutdown` 关闭 MySQL；`alive_after=false`、端口释放、`residual_processes=0`）。
- 校验文件存在、非空、SHA256 与 manifest 记录一致；能列出/解析备份对象（表、视图、DEFINER）；不把 `mb_app` 备份当可公开材料。
- 恢复演练使用独立目标与端口（§8），不得在正在运行的正式实例上试验；恢复演练结果与耗时见 §8.2.2（`restore01` 终跑 `-WriteRepoEvidence` `total_seconds=168.32`；默认首跑仅作对照（R1 归档 120.81 s、`written=false`）；完成后已于 2026-12-29 11:22–11:23 执行 `stop.ps1 -RunId restore01` 清理，端口释放、无残留）。

## 7. 权限校验、Metabase 重建与交付清单

### 7.1 权限校验（`verify-permissions.ps1`）

```powershell
./scripts/verify-permissions.ps1 -RunId review01
# 可选：-DbPort <int> -WebPort <int> -WriteRepoEvidence（默认只写 <home>/logs）
```

两步顺序执行，任一失败退出 1：

1. `python -m src.verify_permissions --run-id <id> --port <db_port> --report <home>/logs/verify-permissions-<id>.json`：
   - 账号集合与 `SHOW GRANTS`：`bi_reader` 仅 10 个 `ops_report` 视图 SELECT（无其他权限/库级权限）；`ops_loader` 仅 `ops_dw` DML；`ops_view_owner` **无 `ops_dw.*` 通配**、仅 10 表 SELECT 白名单（`dim_site`、`dim_team`、`import_batch`、`ticket_event`、`snapshot_version`、`published_snapshot`、`weekly_period`、`weekly_ticket`、`snapshot_log`、`snapshot_batch`）+ 10 个 `ops_report` 视图 SELECT；`mb_runtime` 仅 `mb_app`；`ops_migrate` 两业务库 ALL + `SET_ANY_DEFINER`、不涉 `mb_app`；
   - 视图 `DEFINER=ops_view_owner`、`SQL SECURITY DEFINER`（10 报表视图）；
   - 正反例探针：`bi_reader` 不能读 `ops_dw` 表与 5 个质量视图、不能写/DDL；`ops_loader` 无 DDL、不能读 `ops_report`/`mb_app`；`ops_view_owner` 读 `raw_event`/`reject_row`/`schema_migration` 与 `q_*` 被拒（新增负向用例）；`mb_runtime` 不能读两业务库；不存在 `ops_app` 库。整改后检查项数量随白名单/负向用例变化：`restore01` 独立复核 `verify_permissions` 为 126 项/0 失败（`<home>/logs/verify-permissions-restore01.json`，44,001 B；`review03` 主实例结果以 lead 入仓为准）。
2. `python src/verify_metabase.py --run-id <id> --db-port <db> --web-port <web> --access-only`：以合成测试账号 `analyst@service-ops.local`、`viewer@service-ops.local` 实际登录，核对集合/数据权限、All Users 组并集、被拒操作（改卡片/看板/连接/管理员/组、adhoc SQL、底表查询等）。

报告默认写 `<home>/logs/verify-permissions-<id>.json`、`verify-metabase-access-<id>.json`，不再直接写仓库；需要入仓时加 `-WriteRepoEvidence`（或由 `collect_evidence` 统一收集），仓库副本仅含账号名、SQL 文本、HTTP 状态码/错误码，无密码/个人路径。

### 7.2 Metabase 角色与集合（由 `setup-metabase.ps1` 固化）

- 组：`Administrators`、`All Users`、`分析维护者`、`只读查看者`；magic groups（`All tenant users`、`Data Analysts`）保留；测试账号 `analyst@service-ops.local`、`viewer@service-ops.local`（凭据在 `<home>/secrets/metabase_users.json`）。
- 集合权限：`Administrators` root/Examples/运营验收 write；分析维护者 root=read、运营验收=write、其它 none；只读查看者 root=read、运营验收=read、其它 none；`All Users` 无条目（=none）。
- 数据权限：分析维护者对分析源 `view-data=unrestricted` + `create-queries=query-builder-and-native`（仅 `ops_report` 视图；native SQL 编辑器需可读 `/api/database/:id*`）；只读查看者与 `All Users` 对分析源 `view-data=unrestricted` + `create-queries=no`（可跑已保存卡片/看板，不能 adhoc/SQL，`GET /api/database` 返回空）、其他库 `legacy-no-self-service` + `create-queries=no`；Metabase 0.66 OSS **不支持 blocked 高级权限**（`PUT` 返回 402），所以不能把查看者设为 legacy 或 blocked（legacy 连已保存卡片也 403，已实测）。
- 默认 `All Users` 组与自定义组**取并集**：用只读账号实际登录验证；`All Users` 不得带写/自助；只读查看者不可见未授权集合（`GET /api/database` 返回 `[]`）。
- 独立浏览器会话分别验证查看者与维护者（M08）。实际报告：`evidence/M08/verify-metabase-access.json`、`evidence/M08/verify-permissions.json`（`evidence/M08/` 共 3 文件：`setup-metabase.json`、`verify-metabase-access.json`、`verify-permissions.json`；含 20 卡 2 看板保留、canary 清理）。

### 7.3 看板重建（`setup-metabase.ps1`）

```powershell
./scripts/setup-metabase.ps1 -RunId review01
# 可选：-DbPort -WebPort -SkipAccess（只建卡片/看板，不动组与权限）-Timeout 300 -WriteRepoEvidence（默认只写 <home>/logs）
```

- 经 Metabase HTTP API 执行，**不直接修改 `mb_app` 元数据表**；步骤与验收细节见 [dashboard.md](dashboard.md) §重建步骤。
- 行为：等待健康→创建/登录合成管理员（`/api/setup`）→固化设置（站点名、时区、语言、周一为周首、关闭统计/公共分享/邮件、查询行数上限 10000 并读回校验）→按名称 upsert 数据源并 sync（最多等 150s，`allowPublicKeyRetrieval=true`）→创建/复用“运营验收”集合→按名称 upsert 20 张卡片（`sql/cards/*.sql` + `config/cards.json`）→**删除旧看板后新建**两张看板并设置筛选与点击行为（仅 K1–K8 数值卡跳转跟进清单、S1 不跳转）→默认执行 access 固化（`--skip-access` 跳过）。
- 注意：看板每次重建都会**删除旧看板后新建**，看板 ID/URL 与参数 UUID 会变化；卡片按名称复用。重建后需重新核对卡片数、筛选、空态、只读权限与 K1–K8 点击跳转，并记录证据（报告默认写 `<home>/logs/setup-metabase-<run>.json`；`-WriteRepoEvidence` 才写仓库 `evidence/M08/setup-metabase.json`，或由 `collect_evidence` 统一收集）。
- **筛选记忆**：Metabase 0.66 服务端按“用户+看板”记忆上次筛选值（`last_used_param_values`），无参打开时上次值覆盖默认值；仅全新用户/无使用记录时 `week=latest` 生效。验收与演示用显式 URL `?week=...&site=...&team=...`；管理员最后访问留 `?week=latest`（详见 [dashboard.md](dashboard.md) §2.1）。

### 7.4 生成交付清单

```powershell
./scripts/make-manifest.ps1 -RunId review01
# 可选：-OutFile <path>（默认 <repo>/SHA256SUMS.txt）
```

- 生成 `<repo>/SHA256SUMS.txt`（`<sha256>  <relpath>`）与 `<repo>/evidence/manifest/manifest.json`（`service-ops-bi/sha256-manifest/v1`，含 `file_count`/`total_bytes`/逐文件 sha256）。
- 覆盖 `README.md`、`REVIEW.md`、`versions.lock`、`weekly-review.md`（存在才纳入）与 `docs/`、`scripts/`、`src/`、`sql/`、`tests/`、`config/`、`fixtures/`、`evidence/`；排除 `SHA256SUMS.txt`、`evidence/manifest/manifest.json`、`.git/**`、`__pycache__`、`*.pyc`。
- 交付前重跑；做隐私检查：无真实数据、无密码/密钥、无备份、无未脱敏日志；清单不替代实际测试结果。

## 8. 恢复（`restore.ps1`）：到独立目标并证明不读旧库

### 8.1 目标与原则

- 恢复到**新实例/新数据目录/新端口**（默认 DB `13327`、Web `13001`），**不覆盖旧库**；只读备份包，不读取源实例 datadir/数据库，也不要求源实例在线（仅当 `instances/<From>/instance.json` 存在时读其端口做冲突检查）；旧实例保留至验收签字。
- **先重建定义者与最小权限，再导入**：新实例引导阶段建库建号（含 `ops_view_owner`、`ops_migrate`、`ops_loader`、`bi_reader`、`mb_runtime`）并授权，导入完成后重放备份捕获的授权并逐项校验。
- 使用与备份匹配的 MySQL 版本、**相同 JAR sha256**（与备份 manifest 记录一致）与**同一把 `MB_ENCRYPTION_SECRET_KEY`**（校验密钥指纹；否则 `mb_app` 中加密的数据源凭据无法解密）。换机器/换 home 恢复时需先对齐 `<home>/secrets/credentials.json`（含 `metabase_encryption_key`）与 JAR，再运行 `restore.ps1`。
- 备份与密钥不进仓库/报告包；仓库只放脱敏副本。

### 8.2 步骤

```powershell
# 0) 备份已完成且校验通过（§6）；源实例已停或保持 mysql_only
./scripts/backup.ps1 -RunId review03                 # 默认停 Metabase、MySQL 保持运行
./scripts/stop.ps1 -RunId review03                   # 需要彻底释放源端口时（可选）
# 1) 恢复到独立新实例/端口（默认 13327/13001；端口默认值来自 restore.ps1）
./scripts/restore.ps1 -From review03 -To restore01 -DbPort 13327 -WebPort 13001
#    可选：-BackupDir <home>/backups/review01/<backup_id>  # 显式指定备份包；默认取最新含 manifest 的包
#          -VerifyExpect <夹具名>  # 任意有 expected.json 的夹具（如 golden、late、big）；传给 verify_metabase.py 作期望锚点
#          -SkipMetabaseRebind -WriteRepoEvidence -Json   # 默认只写 <home>/evidence 与 <home>/logs；-WriteRepoEvidence 才写仓库脱敏副本
```

1. **前置检查（动手前完成，失败不产生半成品）**：`-From != -To`；目标端口不等于源实例端口且空闲；目标实例目录不存在或为空；备份包存在、schema 正确、所有文件 SHA256/大小与 manifest 匹配、JAR sha256 与本机一致、加密密钥指纹与备份恢复包一致。默认取 `<home>/backups/<from>/` 下按名称（UTC 时间戳）排序最新的、含 `manifest.json` 的备份目录；**最新包 `ok=false` 或校验失败时直接报错，不会自动回退到更早备份**（用 `-BackupDir` 显式指定旧包）。
2. **恢复流程（控制台按 `[restore 1/9]`… 输出，并记录 `steps_seconds`）**：
   1. 全新 datadir `mysqld --initialize-insecure`；
   2. bootstrap 配置启动 MySQL，`ensure_databases_and_accounts` 建库建号，并尝试给 `root@127.0.0.1` 授予 `SET_ANY_DEFINER`（失败仅 warning，导入时回退账号）；
   3. 正常关闭 bootstrap MySQL；
   4. 写正式 `my.ini`（含 `skip-name-resolve`）启动并回读校验；
   5. **导入前预授定义者**：因 DEF-07 后 `ops_view_owner` 无库级 SELECT，`restore` 在导入 `ops_report` 之前以 root 对 `ops_dw` 10 表白名单逐表 `GRANT SELECT ... TO ops_view_owner`（`runtime.py` 的 `_pregrant_view_owner_for_restore`，报告 `import.pregrant_view_owner`：`tables=10`、`granted=10`、`failures=[]`）；然后用 `mysql.exe` 依次导入 `ops_dw`、`ops_report`、`mb_app`（`--default-character-set=utf8mb4`）；视图 DEFINER 需 `SET_ANY_DEFINER`；若 root 导入失败则按库回退 `ops_migrate`/`mb_runtime` 并记 warning/导入策略（`ops_report` 视图依赖 `ops_view_owner` 底表权限，缺预授时回退同样会报 `ERROR 1356`，见 §8.2.2 与 §10）；
   6. 重放备份中的授权，核对三库表/视图/行数与 manifest 一致、视图 definer/security_type 一致、服务账号授权与备份一致；
   7. 用同 JAR、同 `MB_ENCRYPTION_SECRET_KEY` 启动 Metabase（`mb_app` 指向新端口），等待健康；
   8. 以 `<home>/secrets/metabase_admin.json` 管理员登录，调用 `src/rebind_datasource.py` 把 `ops_report` 数据源改到新端口并重设 `bi_reader` 密码、`sync_schema`，再独立 `GET /api/database/<id>` 核对端口；
   9. 调用 `src/verify_metabase.py --db-port <新库端口> --web-port <新 Web 端口> --run-id <to>` 校验管理员角色、卡片/看板数量、M02/M04 锚点（33.33%/66.67% 等）。
3. **管理员凭据缺失时**：若 `<home>/secrets/metabase_admin.json` 不存在或传 `-SkipMetabaseRebind`，不失败，`rebind.status`/`verify.status` 标为 `skipped_no_admin`/`skipped_flag`，仍完成建库导入、行数/视图/授权比对、Metabase 启动与健康检查；报告明确标注。**有管理员凭据但 API 重绑/校验失败则报错非零**（保留现场、写失败报告）。
4. **报告与证据**：完整版写 `<home>/evidence/restore-<to>.json`（含本机路径，不整份复制进仓库）；默认**只写 `<home>/evidence` 与 `<home>/logs`**，不再直接写仓库；需入仓时加 `-WriteRepoEvidence`（写脱敏副本 `<repo>/evidence/restore-<to>.json`，`sanitized:true`，路径掩码 `<SERVICE_OPS_HOME>`/`<REPO_ROOT>`/`<USER_HOME>`，不含口令/密钥/连接串口令/本地用户名/绝对路径），或由 `collect_evidence` 统一收集。另写 `<home>/evidence/rebind-<to>.json`、`verify-metabase-<to>.json`。失败时写 `ok:false` 报告并默认保留现场目录与日志，已启动的本实例进程按归属停止，不触碰其他实例/系统进程。
5. **记录**：恢复开始/结束时间、耗时（`restore_seconds`/`steps_seconds`）、异常、备份校验、验证结果。`restore01` 整改前实测见 §8.2.1（留档）；整改后实测（含 DEF-07 回归与修复）见 §8.2.2。

### 8.2.1 `restore01` 实测结果（2026-12-28，第三批；整改前记录，独立验收已归档）

> 以下是整改前（独立验收阶段）的实测记录，保留作独立验收留档；其中 `-NoRepoEvidence` 旧参数、`107/0` 检查数、旧 M09 截图断言等以当时实现为准。整改后实测（含 DEF-07 回归与修复）见 §8.2.2。

- **首次失败与修复**：首次执行在 step 8 rebind 失败：`PUT /api/database/2` 返回 `Could not connect ... RSA public key is not available client side (option serverRsaPublicKeyFile not set)`。根因：`src/rebind_datasource.py` 把 `details.additional-options` 覆盖为空串，丢失 `allowPublicKeyRetrieval=true`（`PUT` 为整对象替换）。修复：保留 `existing_details` 全字段后再覆盖 host/port/dbname/user/password/ssl，`additional-options` 为空时默认 `allowPublicKeyRetrieval=true`；清理失效 `instances/restore01` 后重跑成功。
- **成功命令与总耗时**：`./scripts/restore.ps1 -From review01 -To restore01 -DbPort 13327 -WebPort 13001 -VerifyExpect big` 退出码 0，`total_seconds=120.92`。分步：`initialize_datadir` 5.1 s；bootstrap ready 2.1 s；import 21.63 s（`ops_dw` 4.5 s / `ops_report` 0.5 s / `mb_app` 16.5 s）；`metabase_start` 21.61 s（healthy，Metabase pid 28036；MySQL pid 30340）；rebind 2.9 s；`verify_metabase` 59.19 s（291/291 ok）。
- **DB 校验**：`dump_import_rc0`、`table_row_counts_and_views_match_manifest`、`grant_replay`、`service_account_grants_match_backup`、视图 DEFINER/security 匹配均 PASS；`row_totals` 同备份（`ops_dw` 107,018 / `ops_report` 0 / `mb_app` 6,329）；`admin_role=admin`；`datasource_port_after_rebind=13327`；`source_instance_db_read=false`（备份后 `review01` 已停，restore 期间不在线）。
- **warnings=1（如实记录）**：`could not grant SET_ANY_DEFINER to root@127.0.0.1 during bootstrap; falls back to ops_migrate/mb_runtime accounts`（bootstrap 阶段无法给 `root@127.0.0.1` 授予全局权限；回退由 `ops_migrate` 导入视图定义者，结果成功）。
- **独立复核**：`python -m src.validate --run-id restore01 --port 13327 --fixture big` → 1171 checks / 0 fail / 0 warn / passed；`python -m src.verify_permissions --run-id restore01 --port 13327` → 107/0 passed；`python src/verify_metabase.py --run-id restore01 --db-port 13327 --web-port 13001 --access-only` → 110/110 ok（state v3 `big`、10507 工单 / 29826 事件 / 9 周）。
- **精简浏览器复核**（`evidence/M10/restore-ui/`）：`node src/qa_browser.mjs --web-port 13001 --base-url http://127.0.0.1:13001 --out evidence/M10/restore-ui --views 1366x768 --roles admin,viewer`，归档轮 `run_id=restore01-ui`，289/289 通过；截图数/图幅见归档 `restore-ui`（`evidence/M10/restore-ui/` 23 图含 5 张 `-full`），22 场景 unexpected console/log/http 全 0、未捕获异常 0；锚点：07-20 K1=1 / V1 部分周；06-01 全部 K1–K8=4,1,2,1,4,`2/3 = 66.67%`,1,1、S1 7 行、T1/T2、V1 v3 完整周；华南+三组 1,0,0,0,1,`1/1 = 100.00%`,0,0；07-20=1,4180,0,0,4181,暂无到期样本,1,1473；03-04 空态；K1/K5 点击穿透 F0=4/1/4/1/1/2/1、F1 仅 helpdesk:A；viewer 只读（无写入口、`/admin` 与 `/admin/settings` 重定向、POST /api/collection 403）；`-full` 截图经 Pillow 行墨迹校验内容到底（supervisor 1366×1542 `lastInkRow=1415`/DOM `maxBottom=1416`；followup 1366×2186 `lastInkRow=2059`/`maxBottom=2060`）；0 密码/密钥、0 个本机用户路径。
- **`last_used` 继承**：备份中 admin 的主管周报 `last_used=2026-03-04`（M09 收尾时最后访问 03-04 空态场景；`last_used_param_values` 按用户+看板存在 `mb_app`，随备份/恢复保留）；`restore01` 初始 admin 无参打开显示 03-04，viewer/analyst 为 `latest`；显式 `?week=latest` 归位后恢复。验收前用显式 `?week=latest` 或明确周起始归位；这是用户偏好持久化，不是数据错误。
- **证据**：运行根 `<home>/evidence/restore-restore01.json`（18,465 B）、`<home>/logs/{rebind-restore01.json,verify-metabase-restore01.json}`；仓库脱敏副本 `evidence/restore-restore01.json`（归档 18,612 B；R2 终版见 §8.2.2）与 `evidence/M10/restore-ui/`。清理与最终状态（整改前）：`stop.ps1 -RunId restore01` 于 2026-12-28 07:31:42Z 成功（`instances/restore01/logs/runtime.log`：`ok:true`、`metabase: taskkill_force_after_graceful_unsupported`、`mysqld: mysqladmin_shutdown`、`residual: []`；`instance.json` `status=stopped`、`stopped_at=07:31:42Z`）；15:47 核查 13327/13001 无监听、无残留 java/mysqld（`review01` 于 07:40:05Z 停止）。

### 8.2.2 整改后恢复实测（`restore01`，2026-12-29，阶段 3）

- **命令**（默认只写 `<home>`，需要入仓再加 `-WriteRepoEvidence`）：`./scripts/restore.ps1 -From review03 -To restore01 -DbPort 13327 -WebPort 13001 -VerifyExpect big -WriteRepoEvidence` → 退出码 0、`ok=true`、`restore_seconds=168.32`（报告内 `total_seconds` 同值 168.32；`repo_evidence.requested=true/written=true`）；不带 `-WriteRepoEvidence` 的默认首跑（R1 归档首跑 120.81 s）、`repo_evidence.written=false`。备份来源为 `review03` 的 `backup_id=20261229T031433Z`（§6.3）。
- **DEF-07 回归与修复（首次恢复失败，随后成功）**：首次执行在 step 5 导入 `ops_report` 时失败：`ERROR 1356 (HY000) at line 538: View 'ops_report.v_week_dim' references invalid table(s) or column(s) or function(s) or definer/invoker of view lack rights to use them`；root 导入与 `ops_migrate` 回退导入均失败。根因：DEF-07 把 `ops_view_owner` 从库级 SELECT 改为 10 表白名单后，`restore` 仍按原顺序先导入 dumps、后重放 grants，导入 `ops_report` 视图时定义者尚无权读 `ops_dw` 底表。修复：`src/runtime.py` 新增 `_pregrant_view_owner_for_restore`，在导入 `ops_report` 前以 root 对 `ops_dw` 10 表逐表 `GRANT SELECT ... TO ops_view_owner`；清理失败残留的 `instances/restore01` 后重跑成功。报告新增 `import.pregrant_view_owner={ok:true,tables:10,granted:10,failures:[],seconds:0.07}`，`verification.db` 中 `view_owner_pregrant` PASS；未改 `src/db.py`/`src/migrate.py`，后续 `_replay_grants` 幂等重放不变。
- **分步耗时（终跑，R2）**：precheck 0.77 s / initialize_datadir 5.30 s / bootstrap_ready 2.29 s / provision_accounts 0.13 s / bootstrap_shutdown 2.74 s / mysql_start 2.17 s / import 21.76 s / verify_database 0.47 s / metabase_start 42.77 s / rebind 3.23 s / verify_metabase 83.49 s / rebind_verify 83.61 s / total 168.32 s。
- **恢复校验（全部 PASS）**：`import.strategy` 三库均 `root`；`root_definer_probe.ok=true`；`grants_replayed`：`ops_migrate` 2、`ops_view_owner` 20、`ops_loader` 1、`bi_reader` 10、`mb_runtime` 1，`failures=[]`；`db` 检查 `table_row_counts_and_views_match_manifest`、`views_match_manifest`、`view_definers_match_manifest`、`service_account_grants_match_backup` 与 `view_owner_pregrant` 全 PASS；端口 13327/13001 均仅回环且 listener PID 属 `restore01` 实例，`datasource_port_after_rebind=13327`；Metabase `admin_role=admin`、数据源 id=2 端口 13327、`verify_metabase` full 291/291、state v3 `big`（10507 工单/29826 事件/9 周）；`instance_uuid=6ad14024-c7e0-4883-92ea-7e46dd86b5ab`、`mysql_server_uuid=da8d4ac6-02b6-11f2-8c7f-644ed7084b60`（与源实例不同），`source_instance_db_read=false`。**warnings=1**：bootstrap 阶段未能给 `root@127.0.0.1` 授 `SET_ANY_DEFINER`（`root_definer_probe` 仍 `ok=true`、三库均 root 导入）。报告 `metabase.card_count=59`/`dashboard_count=3` 含 Metabase 自带示例；本项目看板仍为 20 卡 + 2 看板（在 59/3 之内）。
- **独立复核**：`python -m src.validate --run-id restore01 --port 13327 --fixture big` → `total=1175 failed=0 warnings=0`（含备份时已有的 7 批次）；`python -m src.verify_permissions --run-id restore01 --port 13327` → `total=126 failures=0 passed=true`；`python src/verify_metabase.py --run-id restore01 --db-port 13327 --web-port 13001 --access-only` → 110/110 ok。
- **精简浏览器复核**（`evidence/M10/restore-ui/`）：`node src/qa_browser.mjs --web-port 13001 --base-url http://127.0.0.1:13001 --out evidence/M10/restore-ui --views 1366x768 --roles admin,viewer --expect big`，`run_id=restore01-ui`，2026-12-29 11:19:52–11:22:47（约 2 分 55 秒），Chrome/159.0.8154.113，只读不改数据：`389` 项检查 / `389` 通过 / `0` 失败（admin 264、viewer 125）；`evidence/M10/restore-ui/` 26 文件 = 3 文本（`browser-qa.json`、`console-errors.json`、`run.log`）+ 23 张截图（含 5 张 `-full`）；`shot_non_blank 23/23`、看板 `19/19`、`full_bottom 5/5`、`layout_1366=33/33`、`layout_full_1366=21/21`（S1 末列“首响达标率”与 F2 末列“是否待定”`right=1302.9≤1303`；`cw=sw=946`、`-full` 961）；锚点：06-01 全部 K1–K8=4,1,2,1,4,`2/3 = 66.67%`,1,1、S1 10 列 7 行；华南站点+实施三组 1,0,0,0,1,`1/1 = 100.00%`,0,0；07-20 1,4180,0,0,4181,暂无到期样本,1,1473；03-04 空态；K1 点击跳转 `/dashboard/9?week=2026-06-01&site=全部&team=全部`（K1–K8 均指向跟进清单；恢复库中主管周报/跟进清单看板 ID 仍为 8/9）；viewer 只读；console 原始计数 2/34/11（2 console / 34 log / 11 http）均良性、unexpected=0；个人用户名路径 0、秘密值 0。
- **清理与证据**：结束后 `stop.ps1 -RunId restore01` 于 2026-12-29 11:22–11:23 退出 0（MySQL `mysqladmin_shutdown` clean、Metabase `taskkill_force_after_graceful_unsupported`、`residual_processes=[]`、`ports_listening_after` db/web 均空）。终跑运行根 `<home>/evidence/restore-restore01.json` 19,486 B（仓库脱敏副本 `evidence/restore-restore01.json` 19,556 B）；`evidence/M10/restore-restore01-{rebind,validate-big,verify-metabase,verify-metabase-access,verify-permissions}.json` 与 `evidence/M10/restore-ui/`（26 文件：23 图 + 3 文本）已入仓；`evidence/INDEX.json` `2026-12-29T03:58:51Z` `files=126`。`review03` 时间线（2026-12-29 CST）：11:14:33 备份开始（03:14:33Z）→ 约 6.38 s 完成 → 11:16–11:22 恢复终跑 `-WriteRepoEvidence` → 11:19:52–11:22:47 `restore-ui` → 11:40:40–11:51:43 M07 → 11:40:59 `review03` 重启 → 11:42:22 `validate big` → 11:42:48 停止 → 11:56:02 离线单测重跑（03:56:02Z）→ 11:58:51 最终 `collect_evidence`（`03:58:51Z`，`files=126`）。

### 8.3 如何证明没有读到旧库（必须做，不能只看界面）

1. **旧实例停止**：`review01` 的 MySQL/Metabase 已停（或至少 `13326`/`13000` 无监听）；`Get-NetTCPConnection` 确认恢复实例监听 `13327`/`13001`，且 listener PID 属恢复实例。
2. **连接可证**：在恢复库执行 `SELECT @@port, @@datadir, @@server_uuid, DATABASE();`，端口/UUID 与恢复实例 `instance.json` 一致；`restore` 报告含 `source_instance.source_instance_db_read=false`、`source_instance_datadir_read=false`、`source_only_from_backup_package=true`；Metabase 数据源端口字段 `datasource_port_after_rebind=13327`。
3. **数据一致**：三库表/视图/行数与备份 manifest 一致；`published_snapshot` 指针/版本、`snapshot_log`、关键聚合同备份前；M02/M04 锚点（06-01 周数字、补录后版本与清单）重验；筛选（周/站点/团队）与角色/卡片数一致。
4. **权限一致**：`verify-permissions.ps1 -RunId restore01` 通过；视图 `DEFINER=ops_view_owner`；`bi_reader` 仅 10 视图 SELECT；`ops_view_owner` 为 10 表白名单；恢复时在导入 `ops_report` 前已由 `_pregrant_view_owner_for_restore` 预授该 10 表（`import.pregrant_view_owner` 10/10、`verification.db.view_owner_pregrant` PASS）；查看者/维护者行为符合 M08。
5. **看板一致**：实际打开两张看板核对；任何数字来自恢复库（由 1/2 证明）。
6. **对照**：旧实例停后旧端口不可达，恢复版看板仍正常 → 不可能在读旧库。

### 8.4 恢复失败与回滚（原环境回退）

- 恢复失败时**保留现场**（日志、端口、目录、备份），不宣布恢复成功；不删除旧库/备份；查看 `<home>/evidence/restore-<to>.json` 的 `error`、`steps_seconds`、`cleanup`。
- 回退原环境：重新启动原实例（`./scripts/start.ps1 -RunId review01`，原 JAR/原密钥/原端口）；确认原库/看板/权限恢复；记录失败原因。
- 若恢复在导入 `ops_report` 时失败（`ERROR 1356` 视图 references invalid table(s)…）：检查 `import.pregrant_view_owner` 是否为 10/10、`verification.db.view_owner_pregrant` 是否 PASS；DEF-07 后 `ops_view_owner` 不再有库级 SELECT，恢复顺序必须是“先预授 10 表 → 再导入 `ops_report` → 最后重放 grants”（见 §8.2.2）；失败后清理半成品实例目录再重跑，不要在半成品上继续。
- 若只是分析源绑错端口：用 `rebind_datasource.py` 或按 README 改回原端口/恢复目标并重新验证；不要通过改数据制造“恢复成功”。实际经验：`rebind_datasource.py` 更新数据源时必须保留 `details` 原有字段（尤其 `additional-options=allowPublicKeyRetrieval=true`），整体替换会丢失参数导致连接报 RSA public key 错误；失败后清理失效目标实例目录再重跑，不要在半成品上继续。
- 只有验收签字后才清理旧实例/临时恢复目标；清理前再次核对绝对路径/归属。

## 9. 清理与交还

1. **按归属停止**本次启动的所有服务：`./scripts/stop.ps1 -RunId restore01`、`./scripts/stop.ps1 -RunId review01`；`./scripts/status.ps1` 核对均为 `stopped`/无进程；`Get-NetTCPConnection` 核对 `13326/13000/13327/13001` 无 LISTENING；确认系统 MySQL 8.0.42 与系统 Java 17 未受影响。
2. 保留证据与恢复点；临时目录/失败现场如需清理，先核对绝对路径与归属（不要删除其他项目或旧运行的数据）。
3. 隐私检查：证据/日志/截图/索引不含真实数据、凭据、密钥、备份；原始数据/备份不在仓库、不提交、不推送。
4. 交还清单：`README.md`、`REVIEW.md`、`versions.lock`、`docs/`（数据字典、指标口径、状态机、运行手册、看板说明、UAT、第三方）、`weekly-review.md`、迁移与导入工具（`src/`、`scripts/`）、固定夹具（`fixtures/`）、报表 SQL（`sql/`）、卡片配置（`config/`）、看板截图、恢复演练记录、脱敏日志、`SHA256SUMS.txt` 与 `evidence/manifest/manifest.json`（`make-manifest.ps1`）。
5. 记录清理结果与任何残留（位置/原因）；`REVIEW.md` 由 lead 填写，本手册不替代验收报告。

## 10. 故障排查（按症状）

| 症状 | 可能原因 | 检查/处理 |
|---|---|---|
| `preflight.ps1` 非零退出 | 端口占用；工具/哈希不符；运行根/归属不对；缺依赖（`pymysql`）；仓库混入运行数据 | 看输出 PASS/FAIL/WARN 项；`Get-NetTCPConnection`；核对 `versions.lock` 与 `README.md`；**不要杀占用端口的其他进程**，改本项目端口/RunId 并记录 |
| `start.ps1` 启动 Metabase 失败/健康超时 | Java 非 25；JAR 路径错；`mb_runtime` 权限/`mb_app` 不可达；端口占用；H2 误用；首次 Liquibase 迁移慢或日志无进展 | 查 `metabase/logs/metabase.out.log`/`metabase.err.log`（脱敏）；确认 `MB_DB_TYPE=mysql` 与外层 `MB_*` 未被继承污染；首次迁移允许数分钟（180s 无日志增长才失败、总上限 900s）；核对 `mb_app` 元数据表 |
| Metabase 日志报 `Cannot run without an instance id` / `UnknownHostException` | 本机主机名含中文且系统 ANSI 代码页无法表示，JVM 取到乱码主机名，Quartz `InetAddress.getLocalHost()` 失败 | 确认 `<instance>/metabase/hosts-java` 已生成且 JVM 命令行含 `-Djdk.net.hosts.file=...`（`runtime.py` 自动处理；仅该 JVM 生效，不改系统 hosts/DNS）；重跑 `start.ps1` |
| 重启后账户/卡片丢失 | 连到临时/H2 或新 `mb_app`；元数据未持久化 | 查 `MB_DB_CONNECTION_URI` 与实际应用库；核对 `mb_app` 表；不要用“重新建一遍”掩盖持久化问题 |
| 数据源连接失败/无表 | 用了管理员连接或错库/错端口；未同步；`bi_reader` 授权未生效；视图 DEFINER 失效；MySQL 8.4 public key 错误 | 核对数据源为 `ops_report` + `bi_reader` + `allowPublicKeyRetrieval=true`；`SHOW GRANTS`；查视图 `DEFINER`；`sync_schema`；跑 `verify-permissions.ps1` |
| `setup-metabase.ps1` 失败 | 实例未启动/端口错；管理员凭据缺失或无法登录；数据源同步超时；卡片 SQL 错误；访问权限 API 被拒 | 看 `<home>/logs/setup-metabase-<run>.json` 与 `report` 中失败阶段；确认 `/api/health`；卡 SQL 可先离线校验；`-SkipAccess` 可隔离 access 阶段问题；不要直接改 `mb_app` |
| 导入被拒（坏批次） | 缺字段/无时区/未知优先级/非法转换/同键异内容/同刻多事件/属性变化 | 看 `reject_row` 行号与 `error_code`；修正源文件；以新批次重试；确认合法同行未发布、旧版本稳定 |
| 导入报“校验/守恒失败” | 事件排序/边界/时区错；重复计数；版本/事件混用；候选 SQL 与快照不一致 | 停止发布（应自动回滚，`RECONCILIATION_FAILED`）；核对候选对账输出；查 `reject_row`/事件索引/版本过滤；不要手工改指针；修复后重跑 |
| 导入中断/卡在“处理中” | 进程被杀/断电/连接断（含 M07 注入） | 查 `import_batch`、`published_snapshot`、`snapshot_log`；确认旧版仍可见；下次导入会自动把遗留 `started` 批标 `INTERRUPTED_BEFORE_COMMIT` 并继续；按 §4.4 重放并核对只发布一次；`backup.ps1` 此时会拒绝，先收尾 |
| 重放后多出版本/重复发布 | 去重/冲突/锁/唯一约束缺陷；重跑逻辑错误 | **停止继续导入**；保留现场；核对 `snapshot_log`、`weekly_ticket` 版本、`snapshot_batch`；排查后按流程处理，不删日志掩盖 |
| 外部 CSV 导入后 `validate` 报 `self-consistency warning` | 文件 sha256 与任何官方夹具 `expected.json` 不匹配（`-CsvPath` 外部数据，或用 `-CsvPath` 与 `-Fixture` 混用）；按自洽对账处理，不是错误 | 看 `validate` 输出：只校验守恒/计数/事件链/`snapshot_batch` 版本成员并给 warning，不因与官方 expected 不符而 fail；官方夹具（sha256 匹配）仍严格按 `expected.json`；`fixture_name` 仅标签 |
| Windows `autocrlf=true` 新 clone 后离线单测失败 | 仓库 `.gitattributes` 未生效或缺失，文本文件被 CRLF 化；CSV/JSON/SQL/PY 按字节/哈希/换行敏感断言 | 确认 `.gitattributes` 已强制 `text eol=lf`（`*.ps1` 等按规则 CRLF）；`git config core.autocrlf`；重新 clone 后跑 `python -m unittest discover -s tests`（终版 153 用例 OK，10.380 s，见 `evidence/tests/offline-unittest.txt`；`autocrlf=true` 新 clone 复验按 `README.md` 提交后执行） |
| 跑脚本后仓库 `evidence/` 被意外写入 | 默认只写 `<home>/logs`/`<home>/evidence`；旧版脚本或显式 `-WriteRepoEvidence` 才写仓库；`restore.ps1` 旧参数 `-NoRepoEvidence` 已改为 `-WriteRepoEvidence` | 核对脚本版本与参数；默认不产生仓库文件；证据入仓统一走 `python -m src.collect_evidence`；`git status` 确认未污染 |
| 回滚后再导入事件数/工单数异常，或想确认“旧版本事件是否复活” | `snapshot_batch` 版本成员规则：新版本 = 当前指针版本批次集合 + 本批；被 `superseded` 批次事件不参与物化；`ticket_event` 物理表保留旧批审计行（同一 `(source,event_id)` 可跨批存在） | 查 `snapshot_batch`、`v_published_status`、`snapshot_log`、`v_event_detail`/`v_ticket_timeline`；核对当前版本事件数=版本批次数之和（如 v4=golden 11+extra 1），旧批不复活；不要手工删事件 |
| 初始化失败后目录残留/重试报错 | 两阶段引导（`--initialize-insecure` + 临时 `my.ini`）失败未清理；或旧实例目录未清 | 用干净新 `RunId`，确认失败自动清理临时 datadir/引导配置；不要把半初始化目录当正常实例继续用 |
| 达标率显示 100% 而非“暂无到期样本” | 零分母分支/卡片格式化错；待定被计入 | 查分母、待定分类；核对 K6 `CASE WHEN due=0` 输出；修 SQL/卡片；勿用 0/1 伪装 |
| 周筛选数字不一致 | 周归一化/时区二次偏移；趋势窗口错；筛选未传同一参数 | 选同周不同天应一致；核对 `week_start/week_end` UTC 与 `CONVERT_TZ` 是否重复；核对卡片筛选映射与跳转参数 |
| 查看者能改卡片/看板/跑 SQL | 只读用户被放入错误组或 `All Users` 带写/自助；集合/数据权限过宽 | 查用户组并集与集合/数据权限；`All Users` 不得带写/自助；分析源只读组应为 `view-data=unrestricted`+`create-queries=no`；跑 `verify-permissions.ps1`；用独立只读会话复验（M08） |
| 维护者能改管理员/连接 | 角色分配错（给了管理员）；连接/设置权限未限制 | 核对 Metabase 角色与组；修改测试账号；记录实际权限范围（版本能力有限时如实记录） |
| 备份失败/还原异常 | 存在 `started` 批；实例未运行/状态不对；磁盘满；服务未停；路径权限；备份包校验失败或密钥/JAR 不一致 | 先收尾活跃导入；确认 `status.ps1`；停 Metabase/暂停导入；查磁盘/路径；核对 manifest sha256、JAR sha256 与密钥指纹；失败不进入恢复；最新包失败需 `-BackupDir` 指定旧包 |
| 恢复后看板仍像旧数据 | 旧实例未停；分析源未绑到恢复端口；连接串/密钥错；读错库 | 停旧实例；查 `@@port/@@datadir` 与 `datasource_port_after_rebind`；`SELECT` 恢复库对账；跑 `verify-permissions.ps1`；见 §8.3 |
| 恢复后视图报错/权限错；导入 `ops_report` 报 `ERROR 1356 (HY000) ... View 'ops_report.v_week_dim' references invalid table(s) ...` | 未先建 `ops_view_owner`/DEFINER 权限；导入顺序错；DEF-07 后 `ops_view_owner` 无库级 SELECT 而恢复仍先导 dumps、后重放 grants（首次 `restore01` 整改后实测即此失败，root 与 `ops_migrate` 回退均失败）；授权过宽；root 无法授 `SET_ANY_DEFINER`（回退 `ops_migrate` 并记 warning） | 查看 `restore` 报告 `import.pregrant_view_owner`（应为 `ok=true,tables=10,granted=10,failures=[]`）、`import.strategy`/`grants_replayed`/`verification.db`；确认导入前已预授 10 表；清理半成品目录后重跑恢复；查 `SHOW CREATE VIEW`/`SHOW GRANTS`（见 §8.2.2） |
| 页面加载/筛选慢 | 查询未命中索引；浏览器控制台错误；Metabase 版本/缓存 | 查 `EXPLAIN` 与 M10 查询耗时（§11.3：整改后最终基线 Q1 latest 中位 663.41ms、Q1b 显式完整周 28.17ms、Q2 106.37ms；整改前归档 Q1 1845.5ms、Q2 97.5ms）；查浏览器控制台；必要时评估索引并保留前后结果 |
| 无参打开看板显示的不是最新周 | Metabase 0.66 按“用户+看板”记忆上次筛选（`last_used_param_values`）覆盖默认值；不是数据/参数错误；该值随 `mb_app` 备份/恢复保留 | 看 `GET /api/dashboard/:id` 的 `last_used_param_values`；用显式 URL `?week=2026-06-01&site=全部&team=全部` 或 `?week=latest` 归位；管理员最后访问留 `?week=latest` |
| 清单只显示 2000 行（如 `big` 态 F2 应为 4181 行） | `unaggregated-query-row-limit`/`aggregated-query-row-limit` 未生效或回落到默认 2000；未重跑 setup | 查 `/api/setting/unaggregated-query-row-limit` 与 `aggregated-query-row-limit` 应为 10000；重跑 `setup-metabase.ps1`；`verify_metabase.py` 会校验这两项 |
| 数据源连接报 public key / caching_sha2 错误 | `additional-options` 缺 `allowPublicKeyRetrieval=true`（MySQL 8.4 `caching_sha2_password`）；或应用库连接串缺同参数；或 `rebind_datasource.py` 整体覆盖 `details` 丢失该参数（恢复演练首次失败原因） | 查数据源 `details.additional-options` 与 `MB_DB_CONNECTION_URI` 是否都带 `allowPublicKeyRetrieval=true`；`setup-metabase.ps1` 重建数据源；恢复重绑时保留 `existing_details` 全字段（已修复） |
| 数据权限 API 报 402 / 想用 blocked 权限 | Metabase 0.66 OSS 不支持 blocked 高级权限 | 按 §7.2 最小可行配置：分析源 `view-data=unrestricted` + `create-queries=no`（查看者）/`query-builder-and-native`（维护者），其他库 `legacy-no-self-service`；用 `verify-permissions.ps1` 验证正反例 |

> 任何失败都先保留现场、记录退出码/日志/证据，再决定重试或回退；不要通过手工改正式表/指针、删失败批次或放宽权限来“修好”。

## 11. 运行记录与证据

- 每次运行记录：RunId、命令、退出码、时间、实例端口/UUID、版本、结果摘要、异常；日志脱敏后存证据目录。
- **证据写入约定（阶段 3 整改，DEF-08）**：`setup-metabase.ps1`、`verify-permissions.ps1`、`restore.ps1` 默认只写 `<home>/logs` 或 `<home>/evidence`，**不写仓库 `evidence/`**；需要入仓时显式加 `-WriteRepoEvidence`（对应 `runtime.py --write-repo-evidence`），或统一用 `python -m src.collect_evidence` 收集脱敏副本与 `INDEX.json`。
- 仓库 `evidence/` 终版：201 文件（126 个 INDEX 收录文件 + 73 张 PNG + `INDEX.json` + `manifest.json`；`INDEX.json` `generated_at_utc=2026-12-29T03:58:51Z`、`files=126`，另含 73 张 PNG；连同 `INDEX.json`、`manifest.json`，目录共 201 文件；`sanitized_files=126`、`redactions={paths:1102,secrets:0,fields:0}`；新增 `evidence/tests/requirements-hash-install.txt`、`autocrlf-clone.txt`）；`SHA256SUMS.txt` 与 `evidence/manifest/manifest.json` 由 `scripts/make-manifest.ps1` 最终生成；独立验收阶段（整改前）记录见 §11.1（归档），整改后R2 实测见 §11.2–§11.4；最终结论以 `REVIEW.md` 终稿为准。

### 11.1 独立验收阶段记录（整改前，归档）

以下为独立验收（2026-12-28 17:28 报告）所依据的运行记录，**已归档**；其中被整改项影响的部分（旧 M07 `v4` 语义、旧截图、旧检查数、旧 109 用例耗时）仅作历史对照，终版见 §11.2–§11.4。

- **`review01`（主实例 13326/13000，归档）**：`evidence/M01/` 8 文件；`evidence/M02/` 7 文件（`import-golden|late|big-*.json`、`validate-golden|late|big.json`、`verify-metabase-big.json` 291/291）；`evidence/M03/` 4 文件、`evidence/M06/` 1 文件；`evidence/M08/` 归档 5 文件；`evidence/tests/offline-unittest.txt`（归档 109 用例）；`evidence/qa/fixture-matrix.json`（13 组 0 失败）；`evidence/M09/`（归档 `review01` 终轮 640/640、48 图及报告，其中 26/40 张看板图因旧 `captureBeyondViewport+clip` 主区纯白被 DEF-01 记录，已由终轮 `review03` 覆盖）；`evidence/M10/`（归档 44 文件：`backup-20261228T072342Z.json` 等备份证据、`restore-ui/` 289/289 23 图、`perf.*` 旧基线）；`evidence/restore-restore01.json`；`evidence/INDEX.json` 归档版 `2026-12-28T08:56:02Z`（`files=124`、`redactions.paths=922`）。
- **M03/M06 实测（归档）**：重复导入 `golden` → batch 4 `duplicate`（11/11）；改名副本 → batch 5 `duplicate`（11/11）；`conflict` → batch 6 `rejected`（输入 3、新增 0、拒绝 2、阻断 1）；`bad_mixed` → batch 7 `rejected`（输入 18、拒绝 9、阻断 9，含 `row_no=0`）；指针保持原版本、0 行入库；终版复验见 §11.2。**退出码（已核定）**：batch 4–7 退出 0（业务性整批拒绝是正确落账的结果）；前置/参数/依赖等运行错误退出 1；`-CrashStage` 注入中断退出 3（`scripts/import.ps1` 头注释）。
- **M04/M05 实测（归档）**：M04——golden v1（06-01 达标 1/3=33.33%、超时 A,D）→ 导入 `late` 发布 v2（06-01 变 2/3=66.67%、超时仅 A；`weekly_ticket` v1/v2 各 12 行并存；`snapshot_log` PUBLISH 1→2）；重导/改名副本均 `duplicate` 不发布；归档 `validate late` 391/0、`golden` 374/0。M05——归档 `review01` 矩阵 13 组 0 失败（`pending_only`/`pending` 2025-12-01 新增 2/待定 2/超时 0/暂无到期样本；`boundary` 06-08 部分周；`custom_week` 09-07 3/4=75.00%；`edge` 09-07 3/5=60.00%；零分母 K6 与 S1“暂无到期样本”；03-04 空态）。终版复验见 §11.2 与 [uat.md](uat.md) M04/M05。
- **M09 归档轮（`review01`，2026-12-28 15:32:28–15:38:52 UTC+8，约 6 分 24 秒）**：两视口 × admin/viewer/analyst，640 项检查/640 通过/0 失败；48 图；06-01 全部 K1–K8=4/1/2/1/4/`2/3 = 66.67%`/1/1、华南+三组 1/0/0/0/1/`1/1 = 100.00%`/0/0、07-20 1/4180/0/0/4181/暂无到期样本/1/1473、03-04 空态；`last_used` 归位与 viewer/analyst 权限 UI；已知限制：旧 12 列布局 1366 下 F3/F5/F6 横向滚动、S1 不跳转。**归档记录；终版见 §11.4 终轮 `review03`。**
- **M10 性能/恢复（归档）**：性能归档基线 Q1 中位 1845.5 ms、Q2 97.5 ms（仅对照，终版见 §11.3）；恢复 `restore01` 归档轮 `-From review01`、`total_seconds=120.92`、`verify_metabase` 291/291、`validate` 1171/0、`verify_permissions` 107/0、`restore-ui` 289/289 23 图、`backup_id=20261228T072342Z`、6.17 s（旧 12 表 inventory 107,011 行）；终版见 §8.2.2 与 §11.2。
- **M07 演练（归档轮，`m07` 独立实例 13329/13003，2026-12-28 08:23:32Z–08:33:42Z，610.31 s，1187/1187、exit 0）**：覆盖 started 崩溃/backup 拒绝/回收重放、before_commit 持锁 20 s 崩溃、回滚链 `3→2→1`、duplicate/conflict 重导、`rollback_extra` 生成旧 `v4`、矩阵 13/13、stop 幂等、隔离校验。**旧 `v4` 语义为“golden+late+big+extra=29827 事件/10508 工单/9 周”，独立验收 DEF-03 指出回滚后旧事件复活；阶段 3 已实现 `snapshot_batch` 版本成员隔离，旧 `v4` 段落作废，新语义与新实测见 §11.2。**
- **B10 与 `pending` 口径（归档）**：归档 B10 为 `review01` 旧 12 列口径（20 卡 `completed` 无 error、K6 暂无到期样本、S1 1 行、F7 3 行）；终版 B10 见 §11.4。`pending` 周未单独截图，以矩阵 `pending_only` + 07-20 零分母 + 03-04 空态覆盖；golden-only v1（1/3=33.33%）未单独截图，由 `validate golden` 与 M07 `verify --expect golden` 覆盖。
- **收尾（归档）**：`restore01` 07:31:42Z、`review01` 07:40:05Z、`m07` 08:33Z 后均已停止；全机无端口监听与进程残留。

### 11.2 整改后复验（阶段 3，R2 实测）

以下为按独立验收报告整改后的最终复验记录（2026-12-28/29 收尾）；命令与检查项按当前实现（以脚本、`README.md` 为准）；终版结果均取自仓库 `evidence/` 对应文件。

| 项 | 命令/入口 | 复验要点与终版结果 | 证据落点 |
|---|---|---|---|
| 离线单测（DEF-02） | `python -m unittest discover -s tests`；`git -c core.autocrlf=true clone <repo> <tmp>` 后在新 clone 内执行 | **153 用例 OK，10.380 s（exit 0）**；`core.autocrlf=true` 全新 clone **153 用例 OK，13.885 s（exit 0）**（README/PY/SQL 为 LF、`*.ps1` 81 对 CRLF、日志原字节）；`.gitattributes` 强制 LF/CRLF 规则；离线单测证据采集于 `2026-12-29T03:56:02Z` | `evidence/tests/offline-unittest.txt`、`evidence/tests/autocrlf-clone.txt` |
| 夹具矩阵（DEF-03/10） | `python -m src.qa_fixture_matrix --run-id m07-matrix --port 13329`（独立实例；`m07` phase5） | 13 组 0 失败（`groups_total=13`、`groups_failed=0`、`passed=true`）；逐组检查数：golden 376、golden_late 394、duplicate_reimport 387、pending_only 146、boundary 256、custom_week 261、conflict_after_golden 401、conflict_standalone（无发布断言）、bad_mixed_empty 88、pending 146、edge 263、big_standalone 1024、golden_late_big 1060 | `evidence/qa/fixture-matrix.json` |
| 主实例导入/对账（DEF-03/07/10） | `start.ps1` → `import.ps1` golden/late/big → `validate` / `verify_metabase` | `003_snapshot_batch` 迁移；`validate` 按 `snapshot_batch` 校验 event_count、版本内唯一与每行必属某版本；`review03` 对账：`golden` 376/0、`late` 394/0、`big`（3 批）1060/0，补入 4 个拒绝/重复批次后 `validate big` **1175/0/0**（含 7 批次）；`verify_metabase --expect big` 291/291 | `evidence/M01/preflight.json`、`preflight.txt`；`evidence/M02/validate-big.json`、`verify-metabase-big.json` |
| 导入拒绝/重复（M03/M06） | `import.ps1` 重复/改名/conflict/bad_mixed；外部 CSV `-CsvPath` | 退出码约定不变（0=已处理并落账，1=运行/参数错误，3=注入中断）；外部 CSV 只做自洽 warning（不 fail）；`m07` 实测：`conflict` `rejected`（in3/new0/rej2/blk1）、改名副本与 `late` 再导 `duplicate`，`validate` 逐次 1101/0、1125/0、1136/0；M03/M06 明细见 [uat.md](uat.md) M03/M06 | `evidence/M03/`（4 文件）、`evidence/M06/m06-bad-mixed-rejected.json` |
| 权限（DEF-07） | `verify-permissions.ps1 -RunId <id> -WriteRepoEvidence`（默认只写 `<home>`） | `ops_view_owner` 10 表白名单 + 10 视图；读 `raw_event`/`reject_row`/`schema_migration`/`q_*` 被拒负向用例；**126 项/0 失败（`passed=true`）**，`review03` 与 `restore01` 均一致；`--access-only` 110/110；`preflight` `review03` PASS=23/FAIL=0/WARN=1/INFO=5 | `evidence/M08/verify-permissions.json`、`verify-metabase-access.json`、`setup-metabase.json` |
| 浏览器（DEF-01/05） | `node src/qa_browser.mjs --web-port 13000 --run-id review03 --out evidence/M09 --clean` | 终轮 `review03`（2026-12-28 23:12:29–23:23:09 UTC+8，约 10 分 40 秒）：**846/846/0**（admin 528、viewer 250、analyst 68；两视口 1366×768、1920×1080 × admin/viewer/analyst）；50 图 = 42 看板（32 常规 + 10 `-full`）+ 8 非看板（collection/admin 路由），`non_blank 50/50`（dashboard 42/42、non_dashboard 8/8）、`full_bottom 10/10`、`max_bottom_white_px=126`（阈值 260）、最小非白比例 0.65%（`min_ratio=0.0065`，阈值 0.005）；`layout_health` 110 项（1366/1920 常规 34/34、`-full` 21/21；S1 与跟进 9 表 `clientWidth=scrollWidth=946`、`-full` 961、`overflowX=0`、无裁切）；`-full` 图幅 1366/1920×1542 与 1366/1920×2738、单图 37.6–284 KB；`console_errors=6`（仅登录前 401）、`log_errors=90`=CSP 56+401×6+403×28、`http_errors=34`=401×6+403×28、`exceptions=0`、unexpected 全 0；API 发现 collection=5、主管周报 id=8、跟进清单 id=9；`evidence/M09/` 50 图及报告（`browser-qa.json` 1,366,131 B、`run.log` 98,675 B、`console-errors.json` 88,043 B）；DEF-05 标定记录 `<home>/tmp/qa_def05c`（247/247） | `evidence/M09/`；标定记录 `<home>/tmp/qa_def05c` |
| M07 回滚/回滚后再导入（DEF-03） | `scripts/qa-m07-rollback.ps1 -RunId m07 -DbPort 13329 -WebPort 13003 -Json`（独立实例；`src/qa_m07_rollback.py`；默认自动收集脱敏证据） | **终版 `m07`（13329/13003，2026-12-29 11:40:40–11:51:43 UTC+8；attempt16 为最终通过轮次，前序调试轮次为演练脚本断言口径修正并归档 `<home>/logs/qa-m07/attemptN/`，不改产品语义）**：`ok=true`、`exit_code=0`、**1403/1403 检查（0 失败 0 警告）**、`total_seconds=662.17`、8 条偏差（写入 `m07-summary.json`）；阶段耗时 phase0_bootstrap 251.87 / phase1_interrupt_started 30.74 / phase2_late 21.09 / phase3_before_commit 166.84 / phase4_rollback_and_extra 99.23 / phase5_matrix_and_stop 92.39 s。`snapshot_log` 6 行 `log_id [1,2,4,5,6,7]`（#1 PUBLISH None→1 batch2；#2 PUBLISH 1→2 batch3；#4 PUBLISH 2→3 batch5；#5 ROLLBACK 3→2 v2 actor `m07-drill`；#6 ROLLBACK 2→1 v1；#7 PUBLISH 1→4 batch9；#3 空号，`before_commit` 崩溃事务自增消耗后回滚）。`validate`/`verify` 逐项：golden 391/0 与 352/352；late 409/0 与 343/343；big 1090/0 与 291/291；回滚→v2 488/0 与 343/343；回滚→v1 488/0 与 352/352；改名副本 1101/0；conflict 1125/0；late-again 1136/0；v4 不跑 validate（无官方 oracle，直接 DB/视图断言）。回滚读数：3→2（late v2）06-01 `2/3 = 66.67%`、超时 [A]、F1 1 行 A；2→1（golden v1）06-01 `1/3 = 33.33%`、超时 [A,D] 2 行、F1 A,D、期初1/新增4/解决2/重开1/期末4/待定1（E）。回滚后再导入 `rollback_extra` 生成 v4（golden+EXTRA-1=**12 事件/7 工单/3 周**，cutoff `2026-06-08 09:00` 北京；`ticket_event` 物理 29827 行保留审计，batch 2/3/5/9；`v_ticket_timeline`/`v_event_detail` 06-08 仅 F（`EVT-HELPDESK-F-01`，batch2，`introduced_version=1`，00:00）与 EXTRA-1（`EXTRA-CREATE-1`，batch9，`introduced_version=4`，09:00）2 行；`weekly_ticket` 13 行；`reconciliation=[]`；`v_published_status` v4/extra/rollback_extra.csv/latest_week 06-08/latest_is_complete 0）。**v4 06-08 周**：期初 4（A,C,D,E）、新增 2（F、EXTRA-1）、解决 0、重开 0、期末 6、首响达标 `0/1 = 0.00%`（仅 F 进分母）、待定 1（EXTRA-1，due 06-08 13:00）、超时未响应 4（A,D,E,F）；`v_followup_list` 06-08 共 6 行（A,C,D,E,EXTRA-1,F），`v_pending_list` 仅 `helpdesk:EXTRA-1`（1 行）；05-25、06-01 与 golden v1 一致。phase5 矩阵 13/13 组（见上行）；stop `ok=true`（Metabase `taskkill_force_after_graceful_unsupported`、MySQL `mysqladmin_shutdown` clean）、`residual_processes=[]`、端口释放、二次 sto... (line truncated to 2000 chars)
| 性能（DEF-06/05） | `python -m src.perf_probe --db-port 13326 --run-id review03 --out evidence/M10/perf.json --md-out --fixture big` | **已复验**（`m10-perf-review03-20261229T031415Z`，2026-12-29 11:14:15 CST）：V10 + S1 10 列；Q1 latest 中位 663.41ms、Q1b 显式完整周 28.17ms、Q2（F2 9 列）106.37ms；Q1/Q1b 36/36、Q2 14/14；公共 10 列与旧 12 列基线逐行一致（详见 §11.3） | `evidence/M10/perf.md`、`evidence/M10/perf.json`（52,113 B / 402,213 B） |
| 恢复（DEF-03/07/08） | `./scripts/restore.ps1 -From review03 -To restore01 -DbPort 13327 -WebPort 13001 -VerifyExpect big -WriteRepoEvidence`（默认只写 `<home>`；`-WriteRepoEvidence` 才写仓库脱敏副本） | **终版**（2026-12-29 11:16–11:22，`ok=true`、`restore_seconds=168.32`；默认首跑仅作对照：R1 归档 120.81 s、`repo_evidence.written=false`）：分步 precheck 0.77 / initialize_datadir 5.30 / bootstrap_ready 2.29 / provision_accounts 0.13 / bootstrap_shutdown 2.74 / mysql_start 2.17 / import 21.76 / verify_database 0.47 / metabase_start 42.77 / rebind 3.23 / verify_metabase 83.49 / rebind_verify 83.61 s；三库 root 导入、`root_definer_probe ok=true`、`pregrant_view_owner` tables=10/granted=10/failures=[]（0.07 s）、grants 重放 `ops_migrate 2 / ops_view_owner 20 / ops_loader 1 / bi_reader 10 / mb_runtime 1`、failures=[]；DB 校验全 PASS（`table_row_counts_match_manifest`/`views_match_manifest`/`view_definers_match_manifest`/`service_account_grants_match_backup`；row_totals 107,018/0/6,329；表 13/0/201；视图 5/10/23）；`datasource_port_after_rebind=13327`、`source_instance_db_read=false`、full verify 291/291（v3 big：10507 工单/29826 事件/9 周）、`card_count=59`/`dashboard_count=3`（含 OSS 示例，本项目 20 卡+2 看板在内）、warnings=1（bootstrap 未授 `root@127.0.0.1` `SET_ANY_DEFINER`，回退且 `root_definer_probe ok=true`）；独立复核 `validate` 1175/0/0、`verify_permissions` 126/0、`verify-metabase --access-only` 110/110；精简浏览器 `restore-ui` 389/389、23 图非白 23/23、布局 1366 33/33 与 `-full` 21/21、S1 10 列 7 行；`stop.ps1` 清理成功（2026-12-29 11:22–11:23，residual 0、端口释放）。**DEF-07 回归**：首次在导入 `ops_report` 报 `ERROR 1356`（`ops_view_owner` 无库级 SELECT 且先导 dumps 后重放 grants），修复为导入前 `_pregrant_view_owner_for_restore` 预授 10 表后重跑成功；详见 §8.2.2 | `evidence/restore-restore01.json`（19,556 B，仓库脱敏副本；home 19,486 B）、`evidence/M10/restore-restore01-*.json`（rebind、validate-big、verify-metabase、verify-metabase-access、verify-permissions）、`evidence/M10/restore-ui/`（26 文件：23 图 + 3 文本） |
| 证据入仓与完整性（DEF-04/08） | `python -m src.collect_evidence --run-id review03 --restore-run restore01` → `python scripts/make-manifest.ps1 -RunId review03` | `copied=110`、`scanned=127`、`changed=93`、`redactions={paths:1102,secrets:0,fields:0}`；`evidence/INDEX.json` `generated_at_utc=2026-12-29T03:58:51Z`、`files=126`（另含 PNG 图；连同 `INDEX.json`、`manifest.json`，目录共 201 文件）、`sanitized_files=126`、`restore_run=restore01`；新增两文件 `evidence/tests/requirements-hash-install.txt`、`autocrlf-clone.txt`（`tests` 3）已纳入；`evidence/M07/rollback_extra.csv` 副本纳入 `--sanitize-only` 扫描（`changed=0`）；`SHA256SUMS.txt` 与 `evidence/manifest/manifest.json` 由 `make-manifest.ps1` 生成；全仓隐私/秘密扫描 0 命中 | `evidence/INDEX.json`、`SHA256SUMS.txt`、`evidence/manifest/manifest.json` |

> 注：§11.1 为独立验收阶段（整改前）归档记录；R2 数字与状态以 §11.2–§11.4、[uat.md](uat.md) 与 `REVIEW.md` 终稿为准。RISK-01 依赖哈希安装实测：`python -m pip install --require-hashes --no-deps --index-url https://pypi.org/simple -r config/requirements.txt` 退出 0（本机默认 pip 镜像缺 PyMySQL 1.2.4，故显式指定 PyPI；四包按锁定 wheel SHA256 安装，`evidence/tests/requirements-hash-install.txt`），`provision-runtime.ps1` 已带 `--index-url https://pypi.org/simple`。
### 11.3 性能基线（M10）

- **最终基线（阶段 3 整改后，`big` v3，`review03`）**：run `m10-perf-review03-20261229T031415Z`（2026-12-29 11:14:15 CST 采集）；环境 `review03`（MySQL 8.4.7 @ 13326、Metabase v0.66.3.4 @ 13000、`big` v3、cutoff 2026-07-20 00:00 北京、9 周=8 完整+1 部分）；单个 `bi_reader` 连接顺序执行（`ops_report` 视图，与卡片同路径），新 S1 与 Q2 各先 1 次 warm-up（不计入）后 5 次计时（`perf_counter`，含 execute+fetchall）；Q1b 与旧基线对照用 `week=2026-06-08` 完整周；证据 `evidence/M10/perf.md`（52,113 B）与 `evidence/M10/perf.json`（402,213 B，最终版已覆盖旧基线）。OS Windows 11、i5-13500HX 20 逻辑核、15.7GiB、`innodb_buffer_pool_size=256MiB`、`sort_buffer_size=256KiB`、`tmp_table_size=16MiB`；共享主机负载高（采集时可用内存约 1.6GiB），只代表本次基线，不是 SLA。
- **Q1 = 主管周报汇总 S1（`latest` 2026-07-20，10 列）**：7 行；warm-up 684.9ms；5 次 621.75 / 501.37 / 663.41 / 553.63 / 698.32ms；中位 **663.41ms**、均值 589.4ms；36/36 校验；全体 `期初 4180 / 新增 1 / 解决 0 / 重开 0 / 期末 4181`、是否通过=是、首响达标率“暂无到期样本”；同窗口旧 12 列基线 3 次 1784.7/1635.7/1838.6ms（中位 1876.4ms）→ **2.83×**；目标 `<1000ms` 达成。
- **Q1b = S1 显式完整周 2026-06-08（10 列）**：7 行；warm-up 28.8ms；5 次 29.59 / 22.29 / 28.17 / 23.65 / 29.09ms；中位 **28.17ms**、均值 25.8ms；36/36；全体 `4 / 1759 / 1059 / 0 / 704`、首响达标率 `1006/1752 = 57.42%`；旧 12 列基线中位 1859.78ms → **66.02×**；目标 `<100ms` 达成；显式周谓词下推生效（仅物化 06-08 单周）。
- **Q2 = 跟进清单期末开放 F2（9 列，`latest`）**：4181 行；warm-up 84.3ms；5 次 108.12 / 106.37 / 78.64 / 72.15 / 71.00ms；中位 **106.37ms**、均值 81.2ms；14/14 校验；超时未响应=是 1473、待定 1、已响应 2704；分站点 华东 1428（其中超时 509）/ 华北 1383（462）/ 华南 1370（502）；P1 2503 / P2 1678；首行 `helpdesk:A`、末行 `email:T-00259`；走 `ix_weekly_ticket_summary`，4181 行 filesort 落盘归并可接受（Sort_merge_passes≈4）；无需新索引。
- **一致性**：新 S1 10 列与原 12 列公共 10 列逐行一致（公共列 SHA-256 相同：latest `e6ce8374…`、06-08 `dce017d8…`；全列哈希因去掉“计算期末/差异”而不同）；守恒公式与达标率复算通过；Q1/Q1b/Q2 各次计时结果 SHA 一致。
- **EXPLAIN 与索引**：`EXPLAIN`/`EXPLAIN ANALYZE`/`FORMAT=JSON` 用 `ops_migrate`（`bi_reader` 无底表权限，报 `ERROR 1345`），计时用 `bi_reader`。Q1 `latest` 残余单次全视图物化（81 桶 = 9 周 × 9 站点/团队组合；wt 走 PRIMARY 仅用 `snapshot_version,week_start`，site/team 后置过滤，约 9× 周行读）约 663ms，满足 `<1s` 目标、非阻断；两段式或视图/JOIN 层优化列为后续可选（本轮不做）。
- **归档基线（整改前 `review01`，仅对照）**：Q1 中位 1845.5ms、Q2 中位 97.5ms；DEF-06 整改前旧证据已被覆盖；历史 12 列参考（10:40Z：旧 12 列 1398.6ms → 新 12 列 428.9ms、3.26×；full-week 77.14×；Q2 77.1ms）见 `perf.md` 第 2 节。
- **复现命令**：`python -m src.perf_probe --db-port 13326 --run-id review03 --out evidence/M10/perf.json --md-out --fixture big`（默认 `--runs 5 --probe-runs 3 --week latest --full-week 2026-06-08`；参数以脚本/`README.md` 为准）。

### 11.4 阶段 3 布局/截图与空态标定（DEF-01/05、B10、preflight）

- **DEF-05 布局标定（阶段 3 归档：`def05cal2`，1366×768，admin，`<home>/tmp/qa_def05c`）**：247 项检查 / 247 通过 / 0 失败；`layout_1366=23/23`（S1×4 + 跟进 9 表×2）、`layout_full_1366=12/12`、`shot_non_blank=15/15`、`full_bottom=4/4`；全部表 `clientWidth=scrollWidth=946`（`-full` 961）、`overflowX=0`、无裁切；`S1` 首响达标率 `right=1302.9`/内容右 `1303`、`F2` 是否待定 `right=1302.9`/`1303`。**回归原因**：`qa_browser` 原带 `--hide-scrollbars` 使 1366 下卡片多 15px 导致“假溢出”；已移除该参数并把可见性判定改为内容区右边界；`LAYOUT_SPEC` 扩为 9 表（F0/V1/F1–F7）+ S1。**正式 M09 终轮 `review03` 已完成**（2026-12-28 23:12:29–23:23:09 UTC+8，约 10 分 40 秒；846/846/0；两视口 × 三角色）：50 图 = 42 看板（32 常规 + 10 `-full`）+ 8 非看板（collection/admin 路由），`non_blank 50/50`（dashboard 42/42 = 常规 32/32 + `-full` 10/10、non_dashboard 8/8）、`full_bottom 10/10`、`max_bottom_white_px=126`（阈值 260）、最小非白比例 0.65%（`min_ratio=0.0065`，阈值 0.005）；`layout_health` 110 项：1366×768 34/34、1366@full 21/21、1920×1080 34/34、1920@full 21/21；S1 与跟进 9 表 `clientWidth=scrollWidth=946`（`-full` 961）、`overflowX=0`、无 `clippedHeaders`/`clippedCells`；S1 首响达标率 `right=1302.9`/内容右 `1303`、F2 是否待定 `right=1302.9`/`1303`；`-full` 图幅：主管周报 1366/1920×1542（3 张/视口：latest-explicit、06-01-all、filter-south3），跟进清单 1366/1920×2738（2 张/视口：admin followup-06-01-all、viewer followup-06-01-all）；单图 37.6–284 KB；`console_errors=6`（仅登录前 `/api/user/current` 401 探测）、`log_errors=90`=CSP inline handler 56 + 401×6 + 403×28、`http_errors=34`=401×6+403×28、`exceptions=0`、unexpected 全 0；`last_used` 初始 admin 主管周报 `week=2026-03-04`、跟进清单 `week=2026-06-01`，viewer/analyst 为空（=默认 `latest`），脚本先显式 `?week=latest&site=全部&team=全部` 归位后再验无参默认；API 发现 collection=5、主管周报 id=8、跟进清单 id=9；`evidence/M09/` 50 图及报告（`browser-qa.json` 1,366,131 B、`run.log` 98,675 B、`console-errors.json` 88,043 B）；归档 50 图中 26/40 张主区纯白问题不再复现，独立验收 DEF-01 由非白断言与 `full_bottom` 复核覆盖。
- **B10 空态筛选（`review03`，`src/qa_b10_empty_filter.py`，`evidence/M05/m05-b10-filter-empty.json`）**：`ok=True`、`total=34`、`failed=0`；两场景 `nonexistent_team`（`week=latest,site=全部,team=不存在的团队`）与 `nonexistent_site`（`week=latest,site=不存在的站点,team=全部`）各 17/17 通过；20 张卡片均 `completed` 无 error：K1–K5=0、K6=`暂无到期样本`、K7=0、K8=0；S1 10 列 `["全体",0,0,0,0,0,"是",0,0,"暂无到期样本"]`；F0 全 0；F1–F6 0 行；F7 3 行（不受筛选影响）；T1 8 行 `[week,0,0]`、T2 8 行 `[week,null]`。注：归档 `review01` 版为旧 12 列 S1 行；R2 证据 `evidence/M05/m05-b10-filter-empty.json`。
- **preflight（`review03`，`-RunId review03`）**：`ok=True`，`PASS=23 / FAIL=0 / WARN=1 / INFO=5`；唯一 WARN 为可用内存偏低（1025MB/16078MB，共享主机负载高），其余全 PASS；证据 `<home>/evidence/preflight-*.json/.txt` 与 `preflight.json`；已入仓 `evidence/M01/preflight.json`、`preflight.txt`。
- **恢复后精简浏览器（`restore-ui`，`review03` 恢复实例 `restore01`，11:19:52–11:22:47 CST，约 2 分 55 秒）**：`node src/qa_browser.mjs --web-port 13001 --base-url http://127.0.0.1:13001 --out evidence/M10/restore-ui --views 1366x768 --roles admin,viewer --expect big`，`run_id=restore01-ui`；389/389/0（admin 264、viewer 125）；23 图（含 5 张 `-full`），`shot_non_blank 23/23`、看板 19/19、`full_bottom 5/5`、`layout_1366=33/33`、`layout_full_1366=21/21`（S1 首响达标率与 F2 是否待定 `right=1302.9≤1303`；`cw=sw=946`、`-full` 961）；锚点 06-01 全部 4,1,2,1,4,`2/3 = 66.67%`,1,1、S1 10 列 7 行，华南+三组 1,0,0,0,1,`1/1 = 100.00%`,0,0，07-20 1,4180,0,0,4181,暂无到期样本,1,1473，03-04 空态；K1 点击跳转 `/dashboard/9?week=2026-06-01&site=全部&team=全部`（K1–K8 均指向跟进清单；看板落库 ID 仍 8/9）；viewer 只读；console 2/34/11（2 console / 34 log / 11 http）均良性、unexpected 0；个人用户名路径 0、秘密 0；`evidence/M10/restore-ui/` 26 文件：23 图 + 3 文本。

## 12. 已知限制与说明

1. **运行结果与耗时**：独立验收阶段（整改前）记录见 §11.1、[uat.md](uat.md) §5/§6 与 `REVIEW.md` §3（M01–M10 PASS 10 / FAIL 0 / BLOCKED 0 / NOT_RUN 0，归档）；**整改后终版**（2026-12-28/29 收尾，§11.2–§11.4）：离线单测 153 用例/10.380 s、夹具矩阵 13 组 0 失败、`validate` golden 376 / late 394 / big 1060（3 批）→ 7 批后 1175/0/0、`verify_permissions` 126/0、`--access-only` 110/110、`preflight` 23/0/1/5、恢复 `restore01` 终跑 168.32 s（`validate` 1175/0、`verify_permissions` 126/0、`verify_metabase` 291/291、`restore-ui` 389/389）、备份 `review03` 6.38 s、M09 浏览器 `review03` 846/846、M07 `m07` 1403/1403/662.17 s、性能 Q1 663.41 ms / Q1b 28.17 ms / Q2 106.37 ms、B10 34/34、DEF-05 标定 247/247；证据入仓 `evidence/` 201 文件（126 个 INDEX 收录文件 + 73 张 PNG + `INDEX.json` + `manifest.json`；`INDEX.json` `2026-12-29T03:58:51Z`、`files=126`，另含 73 张 PNG；连同 `INDEX.json`、`manifest.json`，目录共 201 文件），`SHA256SUMS.txt` 与 `evidence/manifest/manifest.json` 由 `make-manifest.ps1` 生成。独立验收报告已归档（2026-12-28 17:28 目录），DEF-01–DEF-10/RISK-02 的整改与复验见 §11.2/§11.4 与 [uat.md](uat.md) §9.4，结论以 `REVIEW.md` 终稿为准。
2. **Metabase 停止不是优雅 shutdown**：Windows 下 `java.exe` 通常只能 `taskkill /F`；阶段 3 增加 `CREATE_BREAKAWAY_FROM_JOB` 尽力而为（避免任务/容器结束连带清理子进程），一致性仍由“先停 Metabase + `read_only=ON` + 无活跃导入 + `mysqldump --single-transaction`”保证，不依赖优雅落盘；证据如实记录 `force_used`/`graceful_unsupported`。
3. **`read_only=ON` 是流程性停写**：阻止普通账号写入并配合“无活跃导入”检查；root 仍可写，因此备份窗口内不得运行 `import.ps1`。
4. **内存/双实例**：两个 Metabase 同时运行可能内存紧张；可降低 `metabase.memory_mb` 或先停源实例。
5. **看板重建会换 ID/URL**：`setup-metabase.ps1` 每次删除旧看板后新建，卡片按名称 upsert；重建后需重新核对并记录；布局与列清单以 `config/cards.json` 与 `sql/cards/` 最终版为准（S1 10 列、F1/F2/F3/F5/F6 9 列、F4 7 列；明细去团队列、以站点为主维度；F2/F5 省列交叉查看；F5 省周初状态）。
6. **筛选与筛选值（含 last_used）**：`week` 默认 `latest`，为空/`latest` 取最近物化周；`site`/`team` 静态下拉为中文名（全部+3 站点/3 团队），SQL 同时匹配 code/name；详见 [dashboard.md](dashboard.md)。Metabase 0.66 按“用户+看板”记忆上次筛选（`last_used_param_values`），无参打开会用上次值覆盖默认值；验收/演示用显式 URL，管理员最后访问留 `?week=latest`；该值存于 `mb_app`，随备份/恢复保留，属用户偏好持久化。
7. **`v_pending_list` 状态列**：已新增 `open_at_end` 与 `last_status_text`（按 `open_at_end` 输出“开放/已解决”），`has_reply_text` 恒为“否”；F6 以“最后状态”派生显示，若需直接核对期末状态可查 `open_at_end` 或 F2/`v_weekly_summary`（见 [dashboard.md](dashboard.md) §4.7）。
8. **S1 不提供点击跳转**：0.66 OSS 原生 SQL 表单元格 `click_behavior` 未生效；仅主管周报 K1–K8 数值卡点击跳转到跟进清单并携带相同筛选。`config/cards.json` 已移除 S1 `link_to`；重建后由 `setup-metabase-access.json` 记录 `click_behavior_dashcards`（K1–K8=8、跟进清单=0）。
8.1 **查询行数上限**：`setup-metabase.ps1` 设置 `unaggregated-query-row-limit=10000`、`aggregated-query-row-limit=10000`（默认 2000），由 `verify_metabase.py` 读回校验；若为 2000，`big` 态 4181 行清单会被截断。
8.2 **数据源连接参数**：分析源 `additional-options=allowPublicKeyRetrieval=true`、应用库 `MB_DB_CONNECTION_URI` 同参数；MySQL 8.4 `caching_sha2_password` 下 MariaDB JDBC 连接所需。
8.3 **数据权限能力边界**：0.66 OSS 不支持 blocked 高级权限（`PUT` 402）；只读查看者为分析源 `view-data=unrestricted`+`create-queries=no`，其他库 `legacy-no-self-service`；详见 §7.2。
8.4 **版本成员与回滚后导入（DEF-03）**：发布/回滚维护 `snapshot_batch`（新版本继承当前指针版本批次集合 + 本批；回滚不改 `snapshot_batch`）；`ticket_event` 保留所有批次物理行作审计，唯一键 `(batch_id,source,event_id)`，版本内唯一由导入计划保证；被回滚批次事件不参与视图/周报，回滚后再导入不复活。`validate` 按 `snapshot_batch` 校验每版本事件数、版本内唯一与“每行必属某版本”。
8.5 **权限白名单（DEF-07）**：`ops_view_owner` 仅 10 表 SELECT（`dim_site`、`dim_team`、`import_batch`、`ticket_event`、`snapshot_version`、`published_snapshot`、`weekly_period`、`weekly_ticket`、`snapshot_log`、`snapshot_batch`）+ 10 个 `ops_report` 视图 SELECT；`raw_event`/`reject_row`/`schema_migration` 与 `q_*` 不可读，由 `verify_permissions` 正反例校验。
8.6 **外部 CSV 与自洽对账（DEF-10）**：`-CsvPath` 外部 CSV 不套官方 `expected.json`；`validate` 按 `sha256` 判定官方夹具，非官方只做自洽对账并给 `self-consistency warning`（不 fail）；官方夹具仍严格按 `expected.json`。
8.7 **证据默认不写仓库（DEF-08）**：`setup-metabase.ps1`/`verify-permissions.ps1`/`restore.ps1` 默认只写 `<home>`；`-WriteRepoEvidence` 才写仓库；入仓统一 `collect_evidence`；`SHA256SUMS.txt`/`evidence/manifest/manifest.json` 由 `make-manifest.ps1` 生成。
9. **任意日归一化**：`week` 参数接受 `YYYY-MM-DD` 任意一天，按北京时间归一化到所在周周一；非法格式或不在物化范围时返回空态/零值（以 SQL 实现为准）。
10. **无历史报表视图**：旧版本追溯依赖 `snapshot_log`/F7 与 `rollback.ps1` 切回，不提供“同时查看历史版本”的报表视图；回滚将 `published_at_utc` 更新为回滚时刻，原始 PUBLISH 时间保留在 `snapshot_log`。
11. **证据与限制说明**：本文命令来自脚本实现与 `docs/runtime.md`；R2 证据覆盖 M01–M10、B10、M07 中断/回滚与恢复演练（`evidence/` 201 文件126 个 INDEX 收录文件 + 73 张 PNG + `INDEX.json` + `manifest.json`、`INDEX.json` `2026-12-29T03:58:51Z`、另含 73 张 PNG；连同 `INDEX.json`、`manifest.json`，目录共 201 文件；`SHA256SUMS.txt` 与 `evidence/manifest/manifest.json` 由 `make-manifest.ps1` 生成）。§11.1 为独立验收阶段（整改前）归档记录，§11.2–§11.4 为整改后R2 实测；M01–M10 结论由 lead 在 `REVIEW.md` 登记（PASS 10 / FAIL 0 / BLOCKED 0 / NOT_RUN 0）；未单独截图/未跑 UI 的项（旧版追溯回滚后 UI 画面、`pending` 周与 golden-only v1 专项截图）在 §11、[uat.md](uat.md) §9 与 `REVIEW.md` §4 如实说明；若脚本参数/`README.md` 调整，以最终实现为准；独立验收由验收人另建目录复现。
