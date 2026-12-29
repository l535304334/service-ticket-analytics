# 运行时与脚本说明（`src/runtime.py` + `scripts/*.ps1`）

本文档记录 service-ops-bi 的运行时生命周期实现、精确命令、实例目录/证据布局、备份恢复步骤、已知限制与实测中踩过的坑，供 README / `docs/runbook.md` 整合引用。**凭据、密钥、备份包、运行数据只存在于运行时根 `<home>`，绝不进入仓库。**

> **R2 复验（`review03`，2026-12-28/29；R1 归档（`ce31b40` / `review02`））**：`start.ps1` 迁移集合新增 `sql/migrations/003_snapshot_batch.sql`（版本成员表；发布继承父版本批次集合、回滚不改、回滚后再导入不复活被回滚事件）；两阶段引导失败时清理临时 datadir 与引导配置（DEF-09）；`setup-metabase.ps1`/`verify-permissions.ps1`/`restore.ps1` 默认只写 `<home>`、`-WriteRepoEvidence` 才写仓库（`restore` 对应 `runtime.py --write-repo-evidence`，原 `-NoRepoEvidence` 由 `-WriteRepoEvidence` 取代）；`ops_view_owner` 授权改为 10 表 SELECT 白名单；`qa_browser` 普通截图改 `fromSurface` + 主区非白断言；Windows 停止 Metabase 增加 `CREATE_BREAKAWAY_FROM_JOB` 尽力而为；`validate` 对非官方外部 CSV 只做自洽 warning。**R2 实测（`review03`，2026-12-28/29）**：离线 unittest 153 项 / 10.380 s OK（`autocrlf=true` 新 clone 153 项 / 13.885 s；`--require-hashes` 显式 PyPI 安装四包退出 0）；矩阵 13 组 0 失败；M09 `review03` 846/846（50 图非白 50/50、布局 110/110、50 图及报告）；M10 备份 `review03` `20261229T031433Z` 6.38 s；恢复 `restore01` 默认首跑仅作对照（R1 归档 120.81 s、`written=false`）与 `-WriteRepoEvidence` 终跑 168.32 s（入仓 `evidence/restore-restore01.json` 19,556 B）、full verify 291/291、`validate` 1175/0/0、`verify_permissions` 126/0、`--access-only` 110/110、精简 `restore-ui` 389/389（23 图）；M07 `m07` attempt16 1403/1403、662.17 s；`review03`/`restore01`/`m07` 均已停止、无残留。整改前实测归档见 `docs/runbook.md` §11.1。

默认运行时根：`%LOCALAPPDATA%\ServiceOpsBI`，可用环境变量 `SERVICE_OPS_HOME` 覆盖；仓库根由脚本以 `$PSScriptRoot` 推导（不依赖当前工作目录）。

## 1. 文件清单

| 文件 | 作用 |
| --- | --- |
| `src/runtime.py` | 全部生命周期逻辑（Python 标准库 + 仓库现有 `config.py`/`db.py`/`migrate.py`/`snapshot.py`）。子命令：`preflight`、`start`、`stop`、`status`、`backup`、`restore`、`rollback`。全局 `--json` 只输出 JSON。 |
| `scripts/_common.ps1` | 公共 PowerShell 助手：UTF-8 控制台、Python 3.13 发现、调用并流式回显子进程、解析 runtime 的 `===== RESULT (JSON) =====`、读取 `instance.json`/`settings.json`、退出码传递、摘要输出。 |
| `scripts/preflight.ps1` | 只读预检包装。 |
| `scripts/start.ps1` | 启动/初始化/复用实例。**内部已调用 `migrate.apply_migrations`（幂等）**，无需再手工 `python src/migrate.py apply`（手工再跑一次也安全）。 |
| `scripts/stop.ps1` | 停止实例（先 Metabase 后 MySQL），幂等。 |
| `scripts/status.ps1` | 查看单个/全部实例实时状态。 |
| `scripts/import.ps1` | 导入包装：调用 `src/load.py`。 |
| `scripts/backup.ps1` | 一致性备份（停 Metabase、暂停写入、mysqldump 三库、授权/恢复包/manifest）。 |
| `scripts/restore.ps1` | 从备份包恢复到全新实例（新端口）、重放授权、重绑数据源并重验。 |
| `scripts/rollback.ps1` | 回滚已发布快照：`runtime.py rollback` → `src/snapshot.py rollback`。 |
| `docs/runtime.md` | 本文件。 |

lead 维护的脚本（`scripts/setup-metabase.ps1`、`scripts/verify-permissions.ps1`、`scripts/make-manifest.ps1`）不在本文档交付范围内，仅记录其与运行时组合调用关系：首次启动后用 `setup-metabase.ps1` 建数据源/集合/卡片/看板与权限，用 `verify-permissions.ps1` 做 MySQL+Metabase 权限核对，交付前用 `make-manifest.ps1` 生成 SHA256 清单。

## 2. 前置条件与环境

- **Python 3.13**：脚本按 `$env:SERVICE_OPS_PYTHON` → PATH 上的 `python`（校验 3.13）→ `%LOCALAPPDATA%\Programs\Python\Python313\python.exe` 顺序查找；找不到即报错并提示设置 `SERVICE_OPS_PYTHON`。
- **运行时资产**（位于 `<home>`，由部署前准备）：
  - `<home>/tools/jdk-25.0.5.1+2`（Temurin 25；**不使用系统 Java 17**）
  - `<home>/tools/mysql-8.4.7-winx64`（**不使用系统 MySQL 8.0.42**；系统 MySQL 在 3306/33060，本项目实例端口 13326/13327 等，互不触碰）
  - `<home>/metabase/metabase.jar`（发布 tag `v0.66.3`，JAR 内部 `version.properties` 为 `v0.66.3.4`）
  - `<home>/pydeps`（PyMySQL 等；`runtime.py` 启动时经 `config.ensure_pydeps_on_path` 把 `<home>/pydeps` 加入 `sys.path`，`src/*.py` 脚本同样处理）
- **凭据**：`<home>/secrets/credentials.json`（由 `start` 首次运行时经 `db.ensure_credentials(home)`/`ensure_databases_and_accounts` 生成；含 `mysql_root`、`mysql_root_localhost`、`ops_migrate`、`ops_view_owner`、`ops_loader`、`bi_reader`、`mb_runtime`、`metabase_encryption_key`）。Metabase 管理员凭据 `<home>/secrets/metabase_admin.json` 由 setup 阶段生成（`{email, password, first_name, last_name}`，email 固定 `admin@service-ops.local`）。
- **端口约定**（`config/settings.json`）：默认 `13326`（MySQL）/`13000`（Metabase）；恢复默认 `13327`/`13001`。所有监听只绑 `127.0.0.1`。
- **PowerShell**：脚本兼容 PowerShell 7（`pwsh`，实测 7.6.10）与 Windows PowerShell 5.1（实测 5.1.26100.9818）。含中文字符串的 `.ps1` 保存为 **UTF-8 with BOM**（PS 5.1 无 BOM 会按 ANSI 解析导致乱码）。
- **权限**：不修改系统环境/PATH/注册表，不停止或复用系统 MySQL/Java 进程。`stop`/`backup` 只按 `instance.json` 记录的 PID + 可执行路径/命令行归属校验操作本实例进程。

## 3. 命令速查

以下命令均在仓库根执行（脚本本身不依赖 cwd）：

```powershell
# 预检（只读；可随时运行）。默认写 <home>/evidence/preflight-<UTC>.json/.txt 和 preflight.json
./scripts/preflight.ps1
./scripts/preflight.ps1 -RunId review01 -DbPort 13326 -WebPort 13000 -NoEvidence -Json

# 启动（首次会初始化 datadir、建账号/库、套用迁移/视图/授权，再启动 Metabase 并等健康）
./scripts/start.ps1 -RunId review01
#   可选: -DbPort 13326 -WebPort 13000 -Fresh -ConfirmName review01 -Json
#   已存在且已停止的同 RunId 会复用 datadir 幂等重启；仍在运行则报错退出非零

# 状态（单实例或全部；含实时进程/端口/健康/已发布版本/活跃导入）
./scripts/status.ps1 -RunId review01
./scripts/status.ps1

# 导入（调用 src/load.py；端口默认取 instance.json）
./scripts/import.ps1 -RunId review01 -Fixture golden
./scripts/import.ps1 -RunId review01 -Fixture late -CsvPath <path> -Actor reviewer -CrashStage started -HoldSeconds 60

# 备份（默认停 Metabase，MySQL 继续运行；备份后 Metabase 保持停止）
./scripts/backup.ps1 -RunId review01
#   如希望备份后自动重启 Metabase: ./scripts/backup.ps1 -RunId review01 -RestartMetabase

# 恢复到全新实例（新 RunId + 新端口；不读源实例 datadir/DB；源实例无需在线）
./scripts/restore.ps1 -From review01 -To restore01 -DbPort 13327 -WebPort 13001
#   可选: -BackupDir <home>/backups/review01/<backup_id> -VerifyExpect <夹具名> -SkipMetabaseRebind -WriteRepoEvidence -Json

# 回滚已发布快照（ToVersion 为整数目标版本；默认从 instance.json 读 db_port）
./scripts/rollback.ps1 -RunId review01 -ToVersion 1 -Actor reviewer -Reason "回归演练"

# 停止（先 Metabase 后 MySQL；已停止时幂等成功）
./scripts/stop.ps1 -RunId restore01
./scripts/stop.ps1 -RunId review01
```

统一约定：`$ErrorActionPreference='Stop'`；保留并传递子进程退出码（`import.ps1` 原样传递 `load.py` 的 0/1/3）；人类可读摘要后附关键 JSON（`===== SUMMARY: <label> =====`）；`runtime.py` 完整结果以 `===== RESULT (JSON) =====` 输出。

## 4. 实例目录布局与 `instance.json`

```text
<home>/instances/<run_id>/
  instance.json
  mysql/
    data/                  # 本实例独立 datadir（绝不复用系统 datadir）
    my.bootstrap.ini       # 首次引导用（不含 skip-name-resolve，供 root@localhost 建号）
    my.ini                 # 正式配置（含 skip-name-resolve）
    mysql.log              # MySQL 错误日志
    mysqld.pid
  metabase/
    logs/metabase.out.log
    logs/metabase.err.log
    env.json               # 本次启动的 cmd/env（密码与密钥脱敏为 ***REDACTED***）/pid/日志路径
  logs/
    runtime.log            # runtime 生命周期事件（JSON 行）
    initialize.log         # mysqld --initialize-insecure 输出
```

`instance.json` 关键字段：`run_id`、`role`（`primary`/`restore`）、`source_run_id`、`instance_uuid`（uuid4）、`mysql_server_uuid`（`@@server_uuid`，用于证明 datadir 未替换）、`status`（`initializing`/`starting`/`running`/`mysql_only`/`stopped`/`failed`/`restoring`）、`created_at_utc`、`started_at_utc`、`stopped_at_utc`、`first_started_at_utc`、`started_count`、`host`（`127.0.0.1`）、`db_port`、`web_port`、`pids`（`mysqld`、`mysqld_launcher`、`metabase`，停止后置 `null`）、`versions`（`java`/`mysql`/`metabase`）、`java_version`、`mysql_version`、`mysql_version_comment`、`metabase_version`、`metabase_jar`、`metabase_jar_sha256`、`datadir`、`basedir`、`my_ini`、`jvm_hosts_override`（`<instance>/metabase/hosts-java`，见 §6）、`log_paths`（mysql/metabase/runtime/initialize 日志与 pid 路径）、`metabase_url`、`metabase_health`（`ok`、`startup_seconds`、`listener_pid`、`loopback_only`、`mb_app_table_count`、`version_api`、`anon_tracking_enabled`、`check_for_updates` 等）、`server_info`、`mysql_vars`、`migrations`、`metabase_stopped_for_backup`、`last_backup`、`last_backup_failure`、`restore`（仅恢复实例：来源、导入策略、校验摘要）。`status` 子命令会**实时**核对进程/端口/健康并输出（不只看记录值）。

`-Fresh` 会删除并重建 `<home>/instances/<run_id>`：必须先 `stop.ps1` 且传入 `-ConfirmName <run_id>` 精确确认（非交互下缺/错确认直接报错，不删除任何东西）。

## 5. MySQL 实例（8.4.7）

- 端口：`-DbPort` 或 `settings.default_db_port`（13326）；只绑 `127.0.0.1`。端口被占（且不属于该实例）时报错非零，不杀占用者。
- `my.ini`（`render_my_ini`）关键项：
  - `basedir=<home>/tools/mysql-8.4.7-winx64`、`datadir=<home>/instances/<run_id>/mysql/data`、`port=<db_port>`、`bind-address=127.0.0.1`
  - `mysqlx=OFF`（关闭 X Plugin，避免 33060 等冲突；8.4.7 实测接受）、`skip-log-bin`、`performance_schema=OFF`（省内存；不依赖它做 EXPLAIN/验收）、`innodb_buffer_pool_size=256M`、`max_connections=60`、`local_infile=OFF`、`secure_file_priv=NULL`、`log_error_verbosity=2`
  - `character-set-server=utf8mb4`、`collation-server=utf8mb4_unicode_ci`（实际采用 `utf8mb4_unicode_ci`，与三库/视图基线一致；非 `utf8mb4_0900_ai_ci`）、`default-time-zone='+00:00'`、`pid-file`、`log-error`、`skip-name-resolve`、`[client] default-character-set=utf8mb4`
- **两阶段引导**（规避 `skip-name-resolve` 下 `root@localhost` 无法经 127.0.0.1 登录的坑）：
  1. `mysqld --defaults-file=my.bootstrap.ini --initialize-insecure --console` 初始化空 datadir（datadir 非空拒绝）；
  2. 用 bootstrap 配置（无 `skip-name-resolve`）启动 → `db.ensure_databases_and_accounts(port)` 经 127.0.0.1 以 `root@localhost` 空密码建库与账号（`root@127.0.0.1`、`root@localhost`、`ops_migrate`、`ops_view_owner`、`ops_loader`、`bi_reader`、`mb_runtime`，业务账号均 `@127.0.0.1`）→ 关闭 → 写正式 `my.ini` → 重启 → 回读校验。
- 启动后回读 `SELECT VERSION(), @@version_comment, @@port, @@server_uuid, @@datadir, @@session.time_zone` 等并校验 `@@port`/`@@datadir` 与本实例一致、端口 listener PID 归属本实例。
- 视图 DEFINER 为 `'ops_view_owner'@'127.0.0.1'`；`migrate.apply` 会给 `bi_reader` 授予每个 `ops_report` 视图 SELECT。

## 6. Metabase 启动与停止

- 命令：`<home>/tools/jdk-25.0.5.1+2/bin/java.exe -Xms256m -Xmx1400m -Djdk.net.hosts.file=<instance>/metabase/hosts-java -jar <home>/metabase/metabase.jar`（`Xmx` 取 `settings.metabase.memory_mb`，默认 1400）。`hosts-java` 由 `java_hosts_override()` 每次启动生成，含 `127.0.0.1` 对 `localhost`、真实主机名及 ANSI 代码页往返别名的映射；仅对该 JVM 生效，**不改系统 hosts/DNS**。原因：本机主机名含中文且系统 ANSI 为 CP932 时，JVM 取到乱码主机名，Quartz `InetAddress.getLocalHost()` 失败并报 `Cannot run without an instance id`。
- 子进程环境（`metabase_env`，会先清除继承的 `MB_*`、`JAVA_TOOL_OPTIONS`、`_JAVA_OPTIONS`、`JDK_JAVA_OPTIONS`）：

| 变量 | 值 |
| --- | --- |
| `MB_DB_TYPE` | `mysql` |
| `MB_DB_CONNECTION_URI` | `jdbc:mysql://127.0.0.1:<db_port>/mb_app?useSSL=false&allowPublicKeyRetrieval=true&serverTimezone=UTC` |
| `MB_DB_HOST` / `MB_DB_PORT` / `MB_DB_DBNAME` | `127.0.0.1` / `<db_port>` / `mb_app` |
| `MB_DB_USER` / `MB_DB_PASS` | `mb_runtime` / `<credentials.mb_runtime>` |
| `MB_DB_CONNECTION_TIMEOUT_MS` | `10000` |
| `MB_JETTY_HOST` / `MB_JETTY_PORT` | `127.0.0.1` / `<web_port>` |
| `MB_ENCRYPTION_SECRET_KEY` | `<credentials.metabase_encryption_key>` |
| `MB_SITE_URL` | `http://127.0.0.1:<web_port>` |
| `MB_ANON_TRACKING_ENABLED` / `MB_CHECK_FOR_UPDATES` | `false` / `false` |

  说明：`MB_DB_CONNECTION_URI` 中的 `allowPublicKeyRetrieval=true` 用于解决 MySQL 8.4 caching_sha2_password 的 RSA public key 错误（仅配 `MB_DB_HOST/PORT/...` 且 `useSSL=false` 时会出现 `Public Key Retrieval is not allowed`）。`MB_ANON_TRACKING_ENABLED=false` 与 `MB_CHECK_FOR_UPDATES=false` 均实测被接受；健康后还会用 `GET /api/session/properties` 核对 `anon-tracking-enabled`、`check-for-updates` 与 `version` 并记入 `metabase_health`，必要时也可在 setup 阶段用 API 设置。
- stdout/stderr 直接重定向（`DETACHED_PROCESS`，无管道）到 `metabase/logs/metabase.out.log` / `metabase.err.log`，每次启动写 `===== launch <iso> run_id=<run> pid_pending web_port=<port> =====` 分隔标记。`metabase/env.json` 记录命令与环境（`MB_DB_PASS`、`MB_ENCRYPTION_SECRET_KEY` 为 `***REDACTED***`）。
- **健康等待（进度感知）**：每 2s `GET http://127.0.0.1:<web_port>/api/health`；若日志 **180s 无任何增长** 视为卡死失败（`HEALTH_TIMEOUT_SECONDS=180`），总上限 **900s**（`HEALTH_MAX_WAIT_SECONDS`）；进程提前退出立即失败并打印 stderr/stdout 尾部。首次启动 Liquibase 迁移可能超过 180s，因此以“日志仍在增长”续期而非固定 180s 硬超时。
- 健康后校验：web 端口只监听 `127.0.0.1` 且 listener PID 为本次启动进程；`mb_app` 中已生成 Metabase 元数据表（证明使用 MySQL 而非 H2）；读取 `/api/session/properties`。`metabase_health.startup_seconds` 记录耗时。
- **停止方式**：`taskkill /PID <pid>`（不带 `/F`，温和请求）→ 等待 15s；若仍存活，经归属校验后 `taskkill /PID <pid> /F` → 等待 30s；再等 web 端口释放 20s。`stop` 结果记录 `method`、`graceful_supported`、`force_used`、`alive_after`、`port_released`。**注意：Windows 上 `java.exe` 是控制台程序，`taskkill` 温和方式可能不被支持，实际通常走 `taskkill_force_after_graceful_unsupported`（强制终止），文档与证据中如实记录，不宣称“优雅关闭”。**
- **MySQL 停止**：`mysqladmin --protocol=TCP -h 127.0.0.1 -P <db_port> -u root shutdown`（`MYSQL_PWD` 经进程环境传入，依次尝试 `mysql_root`/`mysql_root_localhost`），等待 90s；失败仅在归属校验通过后 `taskkill /F`。正常走 `mysqladmin_shutdown`（`clean_shutdown=true`）。

## 7. 备份（`backup.ps1` / `runtime.py backup`）

前置与流程：
1. 实例 MySQL 必须在跑；若 Metabase 不在跑，仅当实例已标记 `metabase_stopped_for_backup`/`status=mysql_only`（上一次备份后未重启）才允许；
2. **拒绝活跃导入**：`SELECT ... FROM ops_dw.import_batch WHERE status='started'` 必须为 0，否则报错退出非零并列出批次；
3. 先停 Metabase（保留 MySQL），记录停服方式；
4. 暂停写入：`SET GLOBAL read_only=ON` 并回读 `@@global.read_only=1`，再次确认无 `started` 批次；
5. 采集三库 inventory 与各账号 `SHOW GRANTS`；`mysqldump` 依次导出 `ops_dw`、`ops_report`、`mb_app`；
6. dump 完成后立即 `SET GLOBAL read_only=OFF` 并回读（随后才做耗时的恢复包/清单生成）；
7. 导出授权清单、恢复包、`manifest.json`、证据；
8. **备份完成后 Metabase 保持停止**（`instance.json`: `status=mysql_only`、`metabase_stopped_for_backup=true`），MySQL 继续运行；只有 `-RestartMetabase` 才会自动重启 Metabase。之后可直接 `restore.ps1`（源实例保持停止即可），或 `start.ps1 -RunId <id>` 重启 Metabase，或 `stop.ps1 -RunId <id>` 幂等收尾。

`mysqldump` 参数：`--single-transaction --routines --triggers --events --hex-blob --set-gtid-purged=OFF --no-tablespaces --default-character-set=utf8mb4 --result-file=<file> --databases <db>`（`--result-file` 避免 Windows 重定向编码问题；`--databases` 使 dump 自带 `CREATE DATABASE`/`USE`）；账号 `root@127.0.0.1`，密码经 `MYSQL_PWD` 传入。

备份包结构（`<home>/backups/<run_id>/<backup_id>/`，`backup_id` 为 UTC 时间戳，如 `20261228T053000Z`）：

```text
manifest.json                        # schema: service-ops-bi.backup.v1
dumps/ops_dw.sql
dumps/ops_report.sql
dumps/mb_app.sql
grants/grants.sql                    # 全部账号 SHOW GRANTS 汇总（无密码哈希）
grants/root_127.0.0.1.txt ...        # 每账号一份（@ 替换为 _）
recovery/credentials.backup.json     # 服务账号密码 + Metabase 加密密钥（不含 MySQL root 密码）
recovery/account_rebuild.md          # 账号重建说明：SQL 模板 + 授权清单 + 密码占位符
recovery/metabase_admin.backup.json  # 仅当备份时 secrets/metabase_admin.json 存在
```

`manifest.json` 记录：`run_id`、`backup_id`、`created_at_utc`/`completed_at_utc`、`instance_uuid`、`mysql_server_uuid`、`ports`、`versions`（mysql、mysqldump、java、metabase、`metabase_jar_sha256`）、`files`（每文件相对路径、role、database/account、字节数、sha256、耗时）、`databases`（每库表/视图/行数清单）、`row_counts`、`grants`、`quiesce`（read_only、活跃导入前后计数）、`metabase`（`stopped_for_backup`/`restart_requested`/`restarted`/停止方式）、`recovery`（文件与 sha256；`metabase_encryption_key_present` 与 `metabase_encryption_key_sha256` 指纹，不写密钥明文）、`admin_note`、`warnings`。失败时写 `ok:false` 的 fail manifest，释放 `read_only`、保留现场并报错非零。

证据：`<home>/evidence/backup-<run_id>-<backup_id>.json`（schema `service-ops-bi.backup-evidence.v1`）。备份包与恢复凭据**禁止**复制进仓库/报告包。

## 8. 恢复（`restore.ps1` / `runtime.py restore`）

参数：`-From <源run_id> -To <目标run_id> -DbPort <int> -WebPort <int>`（PS 脚本省略端口时默认 13327/13001）；`-BackupDir` 默认取 `<home>/backups/<from>/` 下按名称（UTC 时间戳）排序最新的、含 `manifest.json` 的备份目录；若最新包 `ok=false` 或完整性/密钥/JAR 校验失败则直接报错，**不会自动回退到更早备份**（用 `-BackupDir` 显式指定旧包）。

前置检查（均在动手前完成，失败不产生半成品）：`-From != -To`；目标端口不等于源实例端口且空闲；目标实例目录不存在或为空；备份包存在、schema 正确、所有文件 SHA256 与大小匹配 manifest、JAR sha256 与本机 `metabase.jar` 一致、本地 `credentials.json` 的 Metabase 加密密钥指纹与备份恢复包一致；**不读取源实例 datadir/数据库，也不要求源实例在线**（仅当 `instances/<from>/instance.json` 存在时读取其端口用于冲突检查）。

步骤（控制台按 `[restore 1/9]`… 输出，并记录 `steps_seconds`）：
1. `initialize_datadir_seconds`：全新 datadir `--initialize-insecure`；
2. `bootstrap_ready_seconds` + `provision_accounts_seconds`：bootstrap 配置启动 MySQL，`ensure_databases_and_accounts` 建库建号，并尝试给 `root@127.0.0.1` 授予 `SET_ANY_DEFINER`（失败仅 warning，导入时回退账号）；
3. `bootstrap_shutdown_seconds`：mysqladmin 正常关闭 bootstrap MySQL；
4. `mysql_start_seconds`：写正式 `my.ini`（`skip-name-resolve`）启动并回读校验；
5. `import_seconds`：用 `mysql.exe --protocol=TCP -h 127.0.0.1 -P <port> -u root --default-character-set=utf8mb4` 依次导入 `ops_dw`、`ops_report`、`mb_app`（视图 DEFINER 需 `SET_ANY_DEFINER`；若 root 导入失败则按库回退 `ops_migrate`/`mb_runtime` 并记 warning/导入策略）；
6. `verify_database_seconds`：重放备份中捕获的授权（`_replay_grants`），核对三库表/视图/行数与 manifest 完全一致、视图 definer/security_type 一致、服务账号授权与备份一致；
7. `metabase_start_seconds`：同 JAR、同 `MB_ENCRYPTION_SECRET_KEY`，`mb_app` 指向新端口启动 Metabase 并等健康；
8. `rebind_seconds`：以 `<home>/secrets/metabase_admin.json` 管理员登录，调用 `src/rebind_datasource.py --run-id <to> --web-port <web_port> --db-port <db_port> --report <home>/evidence/rebind-<to>.json`（脚本缺失时用内置回退）：找到 `ops_report` 数据源（name 含 `ops_report`/`服务工单运营分析（只读）`）→ `PUT /api/database/<id>` 以“保留现有 `details` 全字段、仅覆盖 `host=127.0.0.1`/`port=<DbPort>`/`dbname=ops_report`/`user=bi_reader`/`password`（取本机凭据，与新实例账号保持一致）/`ssl`”的方式更新（`PUT` 为整对象替换，不能把 `additional-options` 覆盖为空；若现有 `additional-options` 为空则默认写 `allowPublicKeyRetrieval=true`）→ `sync_schema` → 再 `GET /api/database/<id>` 独立核对 `details.port == 目标端口`；
9. `verify_metabase_seconds`：调用 `src/verify_metabase.py --db-port <db_port> --web-port <web_port> --run-id <to> --report <home>/evidence/verify-metabase-<to>.json [--expect golden|late]`（`-VerifyExpect` 为空时自动探测/不传）：版本/健康、当前用户角色必须为 `admin`、卡片数 `GET /api/card`、看板数 `GET /api/dashboard`、M02/M04 锚点（33.33%/66.67% 等）；另做独立 API 复核（`_builtin_verify`）。脚本缺失时回退为内置校验 + `src/validate.py` 直连新端口核对 M02/M04。

**管理员凭据缺失时**：若 `<home>/secrets/metabase_admin.json` 不存在（或传 `-SkipMetabaseRebind`），不失败：`rebind.status`/`verify.status` 标记为 `skipped_no_admin`（或 `skipped_flag`），仍完成建库导入、行数/视图/授权比对、Metabase 启动与健康检查；报告与摘要明确标注该状态。**有管理员凭据但 API 重绑/校验失败则报错非零**（保留现场、写失败报告）。

报告：完整版写 `<home>/evidence/restore-<to>.json`（含本机路径）；**默认不再写仓库**；需要入仓时加 `-WriteRepoEvidence`（`runtime.py --write-repo-evidence`）写脱敏副本 `<repo>/evidence/restore-<to>.json`，或由 `python -m src.collect_evidence` 统一收集。仓库副本经 `_sanitize_report` + 路径掩码（`<SERVICE_OPS_HOME>`、`<REPO_ROOT>`、`<USER_HOME>`），**不含密码/密钥/连接串口令/本地用户名/绝对路径**，并带 `sanitized:true`。报告字段：`report_schema: service-ops-bi.restore-report.v1`、`ok`、`status`、`from_run_id`、`to_run_id`、`restore_seconds`、`steps_seconds`、`backup{backup_id,backup_dir,manifest,manifest_sha256,...}`、`instance{run_id,instance_uuid,mysql_server_uuid,host,db_port,web_port,datadir,instance_json,metabase_url,versions,...}`、`source_instance{source_instance_db_read:false, source_instance_datadir_read:false, source_only_from_backup_package:true,...}`、`import{strategy,root_definer_probe,databases{db:{file,bytes,rc,seconds,account}},grants_replayed}`、`verification{db{ok,table_row_counts_match_manifest,views_match_manifest,view_definers_match_manifest,service_account_grants_match_backup,row_totals,table_counts,view_counts,views},metabase{admin_role,admin_email,card_count,dashboard_count,card_names,dashboard_names,datasource,datasource_port_after_rebind,verify_ok,verify_mode,verify_total,verify_passed,verify_failed,verify_anchors,verify_failures,verify_state,verify_report_path,independent_api_state,rebind,verify},ports{db_port,web_port,db_port_loopback_only,web_port_loopback_only,db_port_listener_pid,web_port_listener_pid,datasource_port_after_rebind,checks},metabase_api{health,startup_seconds}}`、`warnings`、`admin_note`。

**实测（`restore01`，`review03` 备份，2026-12-29 终版）**：首次恢复（归档，整改前）曾于 step 8 rebind 失败（`PUT /api/database/2` 报 `RSA public key is not available client side`，根因旧 `src/rebind_datasource.py` 覆盖 `details.additional-options` 丢弃 `allowPublicKeyRetrieval=true`；修复为保留 `existing_details` 全字段、空时默认 `allowPublicKeyRetrieval=true`）。整改后（DEF-07 白名单）首次恢复于 step 5 导入 `ops_report` 报 `ERROR 1356 (HY000) ... View 'ops_report.v_week_dim' references invalid table(s) ... or definer/invoker of view lack rights`，因 `ops_view_owner` 无库级 SELECT 且恢复先导 dumps 后重放 grants；修复为 `src/runtime.py` 新增 `_pregrant_view_owner_for_restore`，在导入 `ops_report` 前以 root 对 `ops_dw` 10 表逐表 `GRANT SELECT`（`import.pregrant_view_owner={ok:true,tables:10,granted:10,failures:[],seconds:0.07}`、`verification.db.view_owner_pregrant` PASS），清除失效 `instances/restore01` 后重跑成功。**终跑**：`./scripts/restore.ps1 -From review03 -To restore01 -DbPort 13327 -WebPort 13001 -VerifyExpect big -WriteRepoEvidence` 退出码 0，`ok=true`，`restore_seconds=168.32`（默认不带 `-WriteRepoEvidence` 的首跑为 R1 归档首跑 120.81 s，`repo_evidence.requested=false/written=false`；终跑分步：precheck 0.77 / initialize_datadir 5.30 / bootstrap_ready 2.29 / provision_accounts 0.13 / bootstrap_shutdown 2.74 / mysql_start 2.17 / import 21.76 / verify_database 0.47 / metabase_start 42.77 / rebind 3.23 / verify_metabase 83.49 s）；三库 root 导入、`root_definer_probe ok=true`、grants 重放 `ops_migrate 2 / ops_view_owner 20 / ops_loader 1 / bi_reader 10 / mb_runtime 1`（failures=[]）；DB 校验全通过（`table_row_counts_match_manifest`/`views_match_manifest`/`view_definers_match_manifest`/`service_account_grants_match_backup` 均 true；`row_totals` 107,018 / 0 / 6,329；表 13/0/201、视图 5/10/23）、`datasource_port_after_rebind=13327`、`source_instance_db_read=false`、`verify_ok=true` 291/291（v3 big：10507 工单/29826 事件/9 周）、`card_count=59`/`dashboard_count=3`（含 Metabase 自带样例与本项目 20 卡/2 看板）、`instance_uuid`/`mysql_server_uuid` 与源不同、warnings=1（bootstrap 未授 `root@127.0.0.1` `SET_ANY_DEFINER`，回退且 `root_definer_probe` 仍 ok）。独立复核：`validate` 1175/0/0（含 7 批次）、`verify_permissions` 126/0、`verify_metabase --access-only` 110/110；`restore-ui` 389/389、23 图（`evidence/M10/restore-ui/`）。`last_used_param_values` 随 `mb_app` 备份/恢复保留（R1 归档 `restore01` 实测初始 admin 无参打开继承备份中的 `week=2026-03-04`，显式 `?week=latest` 归位；R2 `restore-ui` 同样先显式归位再验）。11:22–11:23 `stop restore01` 成功：`residual_processes=[]`、端口释放、全机无残留。

失败时写 `ok:false` 报告（`error`、`cleanup`、`instance_dir_kept`、`restore_seconds`、`steps_seconds`），默认保留现场目录与日志供排查；已启动的本实例进程由清理逻辑按归属停止，不触碰其他实例/系统进程。

## 9. 回滚（`rollback.ps1`）

`rollback.ps1 -RunId <id> -ToVersion <int> [-Actor ops_loader] [-Reason <text>] [-DbPort <int>] [-ReportPath <file>]` → `runtime.py rollback` → `src/snapshot.py rollback --to-version <n> --actor ... --reason ... --run-id ... --port ... --report ...`。`--port` 优先取 `-DbPort`，否则从 `instances/<run_id>/instance.json` 读取；**实例记录不存在且未显式给 `-DbPort` 时直接报错**，不会回退到 13326（避免 RunId 笔误改到其他实例的全局发布指针）。默认报告 `<home>/logs/rollback-<run>-to-v<N>-<UTC>.json`；摘要含 `from_version`/`to_version`/`rolled_back_at_utc`。

## 10. 预检（`preflight.ps1`）与状态（`status.ps1`）

`preflight.ps1` 只读、幂等，不启动/不修改服务，逐项输出 `PASS/FAIL/WARN/INFO` 表，随后 `Summary: {json}` 与完整 JSON；任何 `FAIL` 退出非零。检查项包括：OS/架构、磁盘剩余、可用内存、默认与目标端口（被本项目管理实例占用报 PASS 并注明归属，被其他进程占用报 FAIL/提示）、工具存在与版本（Java 25 非系统 17、`mysqld --version` 8.4.7、`mysql`/`mysqladmin`/`mysqldump` 同目录、`metabase.jar` 存在与哈希、`pydeps` 可 import `pymysql`）、运行时目录可写、凭据存在或可生成、仓库未含运行数据/密钥（`instances/`、`backups/`、`secrets/` 等不进仓库）、以及系统已有 Java/MySQL 仅作信息报告。证据：`<home>/evidence/preflight-<UTC>.json/.txt` 与 `preflight.json`（`-NoEvidence` 关闭）。

`status.ps1` 对每个实例实时核对：记录状态与实时状态（`running`/`mysql_only`/`stopped` 等）、角色、端口监听与 PID 归属、Metabase `/api/health`、MySQL 可达性、版本、表/视图数量、已发布版本（`snapshot_version`/批次/时间）、活跃导入计数、`metabase_stopped_for_backup`、最近备份。

## 11. 证据与脱敏

- `<home>/evidence/`：`preflight-*`、`backup-<run>-<backup_id>.json`、`restore-<to>.json`、`verify-metabase-*`（由 `src/verify_metabase.py` 产生）、`access-*` 等完整证据，含本机绝对路径，**不要整份复制进仓库**。
- 仓库 `evidence/`：只放脱敏精选。**阶段 3 整改（DEF-08）**：`setup-metabase.ps1`/`verify-permissions.ps1`/`restore.ps1` 默认只写 `<home>/logs` 或 `<home>/evidence`、不写仓库；显式 `-WriteRepoEvidence`（restore 为 `--write-repo-evidence`）才写脱敏副本（`sanitized:true`），或统一由 `python -m src.collect_evidence` 入仓并生成/更新 `evidence/INDEX.json`（含 `files` 的 bytes+sha256、脱敏计数）。仓库证据不得含口令、密钥、连接串密码、本地用户名或绝对路径。

## 12. 已知限制与注意事项

- **Metabase 停止不是优雅 shutdown**：Windows 无服务包装，`taskkill` 温和终止对 `java.exe` 通常无效，实际多为强制结束（`taskkill /F`）；阶段 3 增加 `CREATE_BREAKAWAY_FROM_JOB` 尽力而为，降低任务/容器结束时子进程被连带清理的风险，并在证据中记录结果。备份一致性由“先停 Metabase + `read_only=ON` + 无活跃导入 + `mysqldump --single-transaction`”保证，不依赖 Metabase 优雅落盘；日志/证据如实记录 `method` 与 `force_used`。
- **Metabase 首次启动慢**：Liquibase 初始化 `mb_app` 首次可能 60–240s+；健康等待为“180s 无日志进展失败 + 900s 硬上限”。恢复实例因 `mb_app` 已含元数据，通常快于首次空库初始化，但冷启动仍可能 1–2 分钟。
- **内存**：实测 16GB 机器在系统 MySQL 8.0.42 与系统 Java 进程运行时可用约 2.1–2.4GB（preflight 实测 available ≈ 2138MB）。单实例占用约：MySQL（buffer pool 256M + 连接）约 0.4–0.5GB，Metabase JVM 堆上限 1400MB（常驻约 0.8–1.3GB）。备份后源实例 Metabase 已停（仅 MySQL），恢复实例起 MySQL+Metabase 一般可并存；如同时保留两个 **Metabase 都在跑** 的实例，内存会非常紧张。内存不足时可降低 `config/settings.json` 的 `metabase.memory_mb`（如 1024）后重启实例，或先 `stop` 源实例再恢复。
- **`read_only=ON` 是流程性停写**：它阻止普通账号写入并配合“无活跃导入”检查实现停写窗口；拥有 `SUPER`/`SYSTEM_VARIABLES_ADMIN` 的 root 等仍可写，因此流程上仍要求在备份窗口内不运行 `import.ps1`。
- **不跨版本/跨 JAR 恢复**：恢复要求本机 `metabase.jar` 的 SHA256 与备份 manifest 记录一致，且本地 `credentials.json` 的 Metabase 加密密钥与备份恢复包指纹一致（否则 `mb_app` 中加密的数据源凭据无法解密）。换机器/换 home 恢复时需先对齐 `credentials.json`（含 `metabase_encryption_key`）与 JAR，再运行 `restore.ps1`。
- **不触碰系统 MySQL/Java**：所有启停只按实例记录的 PID 与路径/命令行归属校验操作；系统 MySQL 8.0.42（3306/33060 等）和系统 Java 17 不会被停止或复用。
- **RunId**：`config.validate_run_id` 限制为安全字符集；`start`/`restore`/`rollback`/`import` 均校验。`instance.json`、`backups/<run_id>/`、`instances/<run_id>/` 均以 RunId 隔离。
- **`import.ps1` 的退出码**：原样传递 `load.py`（`0` = batch processed and recorded：`committed`/`duplicate`/`rejected`；`1` = runtime/argument error（前置校验或运行错误）；`3` = injected interruption）；摘要同时给出 `outcome`、`before_version`/`after_version`、`new`/`duplicate`/`rejected`/`blocked` 与 `batch_id`。

## 13. 实测中遇到的坑与解决

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| `ERROR 1130 (HY000): Host '127.0.0.1' is not allowed to connect`（首次 `ensure_databases_and_accounts`） | 正式 `my.ini` 启用了 `skip-name-resolve`，`root@localhost` 无法经 TCP 127.0.0.1 登录 | 两阶段引导：先用 `my.bootstrap.ini`（不含 `skip-name-resolve`）建号，再写正式 `my.ini` 并重启；**阶段 3（DEF-09）**：保留 `--initialize-insecure` + 临时引导配置，任一步失败清理临时 datadir/引导配置，重试用干净新实例 |
| Metabase 启动报 `Public Key Retrieval is not allowed` / RSA public key 错误 | MySQL 8.4 `caching_sha2_password` 且 `useSSL=false` | 注入 `MB_DB_CONNECTION_URI=jdbc:mysql://127.0.0.1:<port>/mb_app?useSSL=false&allowPublicKeyRetrieval=true&serverTimezone=UTC`（同时保留 `MB_DB_HOST/PORT/DBNAME/USER/PASS`） |
| 首次启动超时误判失败 | Liquibase 初始化首次耗时 >180s 但日志仍在输出 | 健康等待改为“180s 无日志增长失败 + 900s 硬上限” |
| 无 `mysqlx=OFF` 时 33060 冲突风险 | MySQL 8.4 默认启用 X Plugin | `my.ini` 设 `mysqlx=OFF`（8.4.7 实测接受） |
| `status.py` JSON 序列化报错 `Object of type datetime is not JSON serializable` | `published_at_utc` 为 `datetime` | 输出层 `json.dumps(..., default=str)`，并在 `_status_one` 统一格式化为 `YYYY-MM-DDTHH:MM:SSZ` |
| `rollback` 对不存在 RunId 误用默认 13326 | 回退默认端口可能改到别的实例 | 无实例记录且未显式 `--db-port` 时直接报错 |
| 仓库 `evidence/restore-*.json` 含本机绝对路径/用户名 | 完整报告含本机路径 | 仓库副本用 `_sanitize_report` + 路径掩码重写，仅 `<home>/evidence/` 保留完整路径 |
| PS 5.1 下脚本中文乱码/解析失败 | 无 BOM 的 UTF-8 被按 ANSI 读取 | 含中文的 `.ps1` 统一保存为 UTF-8 with BOM；已用 pwsh 7.6.10 与 PS 5.1 双端解析验证 |
| `taskkill` 温和终止后进程仍在 | `java.exe` 控制台程序常不支持无 `/F` 的关闭消息 | 15s 后经归属校验用 `/F`；`method` 如实记为 `taskkill_force_after_graceful_unsupported` |
| 启动 Metabase 后端口/进程归属不一致 | 端口被其他进程占用或未真正绑定回环 | 健康后校验所有 listener `local_host` 为 `127.0.0.1` 且 PID 等于本次启动 PID，否则报错 |
| 视图导入失败（DEFINER 权限） | `CREATE VIEW ... DEFINER='ops_view_owner'@'127.0.0.1'` 需要 `SET_ANY_DEFINER`/`SUPER` | 引导时给 `root@127.0.0.1` 授予 `SET_ANY_DEFINER`；若仍失败自动按库回退 `ops_migrate`/`mb_runtime` 并记 warning |

## 14. 版本基线（实测输出）

| 组件 | 版本/标识 |
| --- | --- |
| Python | 3.13.4（`%LOCALAPPDATA%\Programs\Python\Python313\python.exe`） |
| Java（运行时） | Temurin `25.0.5.1+2`（`<home>/tools/jdk-25.0.5.1+2`；系统 Java 17 仅报告不使用） |
| MySQL / mysqld / mysql / mysqladmin / mysqldump | `8.4.7`（`<home>/tools/mysql-8.4.7-winx64`；系统 MySQL 8.0.42 仅报告不使用） |
| Metabase JAR | 发布 tag `v0.66.3`，JAR 内部 `version.properties` 为 `v0.66.3.4`（build hash `109866b`，date `2026-12-24`）；下载地址 `https://downloads.metabase.com/v0.66.3.x/metabase.jar`；sha256 `0118a2f1e7af3f6ae3ae2f8b53f24ce096407721c0724fe45014768aafee3426`；大小 757MB 级（以 `versions.lock` 为准） |
| PyMySQL | 1.2.4（`<home>/pydeps`；模块 `__version__` 报 `2.2.8` 为兼容值，发行版与 `versions.lock` 以 `1.2.4` 为准） |
| cryptography | 46.0.3（`<home>/pydeps`） |
| PowerShell | pwsh 7.6.10；Windows PowerShell 5.1.26100.9818 |
| 服务端配置 | `character_set_server=utf8mb4`、`collation_server=utf8mb4_unicode_ci`、`default_time_zone=+00:00`、`skip_name_resolve=ON`、`mysqlx=OFF`、`performance_schema=OFF` |

## 15. 正式验收（M07/M10）与 M07 中断注入

典型正式序列（lead 执行，保存退出码与证据）：

```powershell
./scripts/preflight.ps1 -RunId review01
./scripts/start.ps1 -RunId review01
./scripts/status.ps1 -RunId review01
./scripts/import.ps1 -RunId review01 -Fixture golden
./scripts/import.ps1 -RunId review01 -Fixture late
./scripts/backup.ps1 -RunId review01                 # 停 Metabase，MySQL 保持运行
./scripts/restore.ps1 -From review01 -To restore01 -DbPort 13327 -WebPort 13001 -VerifyExpect big
#   默认只写 <home>/evidence 与 <home>/logs；需要入仓加 -WriteRepoEvidence 或由 collect_evidence 收集
#   → 检查 <home>/evidence/restore-restore01.json 中 metabase_admin_role=admin、datasource_port_after_rebind=13327、verify_ok 等（R2 实测：exit 0、ok=true、restore_seconds=168.32（R1 归档默认首跑 120.81 s（仅对照）；R2 终跑 `written=true`）、三库 root 导入、grants 重放 2/20/1/10/1 无失败、full verify 291/291、`validate` 1175/0/0、`verify_permissions` 126/0、`access-only` 110/110、精简 `restore-ui` 389/389 23 图（`evidence/M10/restore-ui/` 26 文件：23 图 + 3 文本）、`stop` 残余 0；首次导入 `ops_report` 报 `ERROR 1356`（DEF-07 回归），由 `_pregrant_view_owner_for_restore` 预授 `ops_dw` 10 表给 `ops_view_owner` 修复后重跑成功；warning 1 条（bootstrap 未授 root `SET_ANY_DEFINER`，回退成功）；入仓报告 `evidence/restore-restore01.json` 19,556 B）
./scripts/stop.ps1 -RunId restore01
./scripts/stop.ps1 -RunId review01                   # 幂等；释放 13326/13000/13327/13001
./scripts/status.ps1
```

M07 坏批次注入（`import.ps1` 透传 `load.py` 参数）：`-CrashStage started` 在批次标记 `started` 后中断（留下 `started` 批次，用于验证 `backup.ps1` 拒绝与恢复流程）；`-CrashStage before_commit -HoldSeconds <秒>` 在提交前暂停（供并发观察 `backup.ps1` 的活跃导入拒绝）。`-HoldSeconds` 默认值由 `load.py` 决定；`-ReportPath` 指定导入报告路径（默认 `<home>/logs/import-<run>-<fixture>-<UTC>.json`）。

收尾核对：`status.ps1` 应显示两个实例均为 `stopped`/无进程；`Get-NetTCPConnection` 核对 13326/13327/13000/13001 无 LISTENING；确认系统 MySQL 8.0.42 与系统 Java 17 未受影响。

**实测状态（2026-12-28/29，终版）**：`review03` 实例完成 M01–M03/M04/M06/M08/M09/M10 性能与备份（v1→v2→v3；`evidence/M09/` 846/846、50 图非白 50/50；备份 `20261229T031433Z` 6.38 s）；`restore01` 恢复演练终跑 168.32 s（R1 归档默认首跑 120.81 s（仅对照）；R2 终跑 `written=true`）、full verify 291/291、独立 `validate` 1175/0/0、`verify_permissions` 126/0、`verify_metabase --access-only` 110/110、精简 `restore-ui` 389/389、23 图；M07 独立实例演练 `m07`（13329/13003）attempt16 通过（`m07-summary.json`：1403/1403、0 失败 0 警告、662.17 s、8 条偏差、70 文件；覆盖 `-CrashStage started`/`before_commit`、`backup` 拒绝、回滚链 `3→2→1`、重放/冲突、v4=golden+EXTRA-1=12 事件/7 工单/3 周、13/13 矩阵；回滚后无独立 UI 截图，由 `validate` 488/0、`verify` 343/343 与 352/352、`snapshot_log`/API 断言覆盖）；`review03`、`restore01`（11:22–11:23 `stop.ps1 -RunId restore01`，`residual_processes=[]`、端口释放）、`m07`（11:51 停止）均已停止、无残留；`evidence/` 终版 201 文件（126 个 INDEX 收录文件 + 73 张 PNG + `INDEX.json` + `manifest.json`；`INDEX.json` `2026-12-29T03:58:51Z`；`tests` 3 含新增 `requirements-hash-install.txt`、`autocrlf-clone.txt`），`SHA256SUMS.txt`/`evidence/manifest/manifest.json` 由 `make-manifest.ps1` 生成，`M01–M10` 结论见 `REVIEW.md`（PASS 10 / FAIL 0 / BLOCKED 0 / NOT_RUN 0）。

**R2 复验（`review03`，2026-12-28/29；R1 归档（`ce31b40` / `review02`））**：`snapshot_batch` 版本成员、`ops_view_owner` 10 表白名单、V10 的 S1、默认不写仓库与 `collect_evidence`、`fromSurface`+非白断言与看板图重采、跟进清单布局与列精简（S1 10 列、F1–F6 9/9/9/7/9/9 列，去团队列；1366×768 免横向滚动）、`.gitattributes`/`LICENSE`/`config/requirements.txt`、外部 CSV 自洽 warning、`CREATE_BREAKAWAY_FROM_JOB` 均已落地；复验结果：离线 unittest 153 项 / 10.380 s OK（`autocrlf=true` 新 clone 153 项 / 13.885 s，`evidence/tests/autocrlf-clone.txt`；`--require-hashes` 四包安装 `evidence/tests/requirements-hash-install.txt`）；矩阵 13 组 0 失败；`validate` golden 376 / late 394 / big 1060（3 批）→ 7 批后 1175/0/0；`verify_permissions` 126/0（`review03` 与 `restore01`）；`--access-only` 110/110；M09 `review03` 846/846（50 图非白 50/50、布局 110/110）；M07 `m07` 1403/1403（662.17 s、回滚 3→2→1、v4=12 事件/7 工单/3 周）；恢复 `restore01` 终跑 168.32 s、full verify 291/291、`validate` 1175/0/0、`restore-ui` 389/389（23 图）；性能 Q1 663.41 ms / Q1b 28.17 ms / Q2 106.37 ms；`evidence/` 201 文件（126 个 INDEX 收录文件 + 73 张 PNG + `INDEX.json` + `manifest.json`；`INDEX.json` `2026-12-29T03:58:51Z`）。命令与检查范围见 `docs/runbook.md` §11.2–§11.4。
