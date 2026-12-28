# Metabase 服务工单运营分析平台（service-ops-bi）

本仓库是一套**本地可复现的 BI 交付**：用原版 Metabase OSS（不改源码）连接 MySQL 8.4 上的服务工单数据集，
提供「主管周报」与「跟进清单」两张看板、20 张已保存卡片、批次化导入与版本发布/回滚、质量校验、
备份恢复与完整验收证据。业务数据全部为合成数据（固定种子），不含真实客户信息。

- 规划与验收要求见上级目录 `02-Metabase-服务工单运营分析-部署与开发计划.md` 与 `02-Metabase-服务工单运营分析-独立验收指令.md`（只读输入）。
- 逐项验收结果、环境、命令、预期/实际与证据位置：见 [REVIEW.md](REVIEW.md)。
- 口径与数据字典：见 [docs/metrics.md](docs/metrics.md)；事件状态机：见 [docs/state-machine.md](docs/state-machine.md)。

## 1. 交付物地图

| 交付物 | 位置 |
|---|---|
| 范围与验收边界 | [docs/scope.md](docs/scope.md) |
| 版本锁定（版本/来源/SHA256/日期/验签状态） | [versions.lock](versions.lock) |
| 迁移、视图、质量检查 SQL | `sql/migrations/`、`sql/views/`、`sql/quality/` |
| 报表卡片 SQL（20 张）与卡片/看板配置 | `sql/cards/`、[config/cards.json](config/cards.json)、[config/settings.json](config/settings.json) |
| 合成数据生成器与 10 组固定样本 | [src/generate.py](src/generate.py)、`fixtures/`、[fixtures/README.md](fixtures/README.md)、[docs/fixtures.md](docs/fixtures.md) |
| 导入、校验、回滚、证据收集 | [src/load.py](src/load.py)、[src/validate.py](src/validate.py)、[src/snapshot.py](src/snapshot.py)、[src/collect_evidence.py](src/collect_evidence.py) |
| 运行时编排（启动/停止/备份/恢复/回滚/预检） | [src/runtime.py](src/runtime.py)、`scripts/*.ps1`、[docs/runtime.md](docs/runtime.md) |
| Metabase 首次设置与权限 | [src/setup_metabase.py](src/setup_metabase.py)、[src/setup_access.py](src/setup_access.py)、[src/verify_permissions.py](src/verify_permissions.py)、[src/verify_metabase.py](src/verify_metabase.py) |
| 看板与操作说明、对账表、重建步骤 | [docs/dashboard.md](docs/dashboard.md) |
| 指标口径与数据字典 | [docs/metrics.md](docs/metrics.md) |
| 事件状态图与隔离规则 | [docs/state-machine.md](docs/state-machine.md) |
| 运行手册、故障与限制 | [docs/runbook.md](docs/runbook.md)、[docs/runtime.md](docs/runtime.md) |
| 验收表（UAT）与周报样例 | [docs/uat.md](docs/uat.md)、[weekly-review.md](weekly-review.md) |
| 第三方组件与许可/验签 | [docs/third-party.md](docs/third-party.md) |
| 评审/面试追问笔记 | [docs/interview-notes.md](docs/interview-notes.md) |
| 脱敏证据、看板截图、性能数据 | `evidence/`（索引 [evidence/INDEX.json](evidence/INDEX.json)） |
| 典型脚本命令 | [README.md](README.md)（本文件）、[docs/runbook.md](docs/runbook.md) |
| 离线测试 | `tests/`（`python -m unittest discover -s tests`） |
| 完整性清单 | [SHA256SUMS.txt](SHA256SUMS.txt)、`evidence/manifest/manifest.json` |
| 仓库规范与依赖锁定 | [.gitattributes](.gitattributes)（文本统一 LF，避免 Windows 自动 CRLF 污染）、[LICENSE](LICENSE)（合成数据与交付代码的本地使用声明）、[config/requirements.txt](config/requirements.txt)（4 个 wheel 的版本与 SHA256） |

## 2. 环境与目录约定

- 目标系统：Windows 11（PowerShell 5.1 或 7 均可），仅监听 `127.0.0.1`。
- 运行时资产**不提交仓库**，全部位于运行时根 `<home>`，默认 `%LOCALAPPDATA%\ServiceOpsBI`，可用环境变量 `SERVICE_OPS_HOME` 或脚本 `-Home` 覆盖。
  `<home>` 下：`downloads/`（原始压缩包/JAR）、`tools/`（JDK 25、MySQL 8.4.7）、`metabase/`（`metabase.jar`）、`pydeps/`（PyMySQL、cryptography）、
  `instances/<run-id>/`（MySQL datadir、`my.ini`、`instance.json`、Metabase 配置）、`secrets/`（随机生成的口令与密钥，不入库）、`backups/`、`logs/`、`evidence/`。
- 固定版本（详见 [versions.lock](versions.lock)）：
  - Metabase OSS 发布 JAR **v0.66.3**（JAR 内构建版本 **v0.66.3.4**，hash `109866b`），原样使用、不改源码；
  - Eclipse Temurin JDK **25.0.5.1+2**（独立便携，不替换系统 Java）；
  - MySQL Community Server **8.4.7**（独立便携实例，不触碰系统 MySQL 8.0.42，不使用旧数据目录）；
  - Python **3.13**（仅用标准库；PyMySQL 1.2.4 + cryptography 46.0.3 以 `pip --target` 装入 `<home>/pydeps`，不修改系统 Python）。
- 默认端口：MySQL `13326`、Metabase `13000`；恢复演练实例：MySQL `13327`、Metabase `13001`（均可用 `-DbPort`/`-WebPort` 覆盖）。

### 2.1 准备运行时（新机器/干净副本）

```powershell
./scripts/provision-runtime.ps1             # 下载 + SHA256 校验 + 解压/复制 + pip --target；幂等
./scripts/provision-runtime.ps1 -VerifyOnly  # 仅校验已有资产的 SHA256 与位置
```

下载地址与 SHA256 取自 [versions.lock](versions.lock)。Metabase 官方未提供独立校验文件（见 [docs/third-party.md](docs/third-party.md)），
故以 HTTPS 官方域 + GitHub Release 版本引用 + JAR 内 `version.properties` 核验，并在文档中如实标注。

## 3. 从零复现（独立验收者按此顺序）

所有脚本以仓库根为当前目录，失败非零退出；`-RunId` 请使用你自己的唯一 ID（小写字母、数字、连字符）。以下以本轮整改复验的 `review02` 为例（首轮交付集合为 `review01`，其证据保存在本地 git 提交 `5a0ed1b` 的历史中，当前 `evidence/` 为整改后复验证据）。

```powershell
# 0) 离线单元测试（不需要 MySQL/Metabase）
python -m unittest discover -s tests

# 1) 预检（只读；默认写 <home>/evidence/preflight-*.json/.txt）
./scripts/preflight.ps1 -RunId review02

# 2) 启动（首次：初始化空 datadir、建账号与三库、套用迁移/视图/授权、启动 Metabase 并等健康）
./scripts/start.ps1 -RunId review02
./scripts/status.ps1 -RunId review02

# 3) 导入固定样本（golden → late → big；big 需在 golden+late 之后以对齐夹具预期）
./scripts/import.ps1 -RunId review02 -Fixture golden
./scripts/import.ps1 -RunId review02 -Fixture late
./scripts/import.ps1 -RunId review02 -Fixture big

# 4) 首次 UI 设置（管理员、关闭非必要功能、时区 Asia/Shanghai、分析源、运营验收集合、20 卡、两看板、角色与权限；按名称幂等，可重跑）
./scripts/setup-metabase.ps1 -RunId review02

# 5) 数据与权限校验（报告写在 <home>/evidence/ 或 --report 指定处）
python -m src.validate --run-id review02 --fixture big
./scripts/verify-permissions.ps1 -RunId review02
python src/verify_metabase.py --run-id review02 --db-port 13326 --web-port 13000 --expect big --report <home>/evidence/verify-metabase-review02.json

# 6) 备份（默认暂停导入并经正常停 Metabase；备份后 Metabase 保持停止）
./scripts/backup.ps1 -RunId review02
./scripts/stop.ps1 -RunId review02      # 恢复前完全停止原实例（备份已停 Metabase；此处停 MySQL，restore 不读取原实例 DB）

# 7) 恢复到全新实例（原实例保持停止；新端口；先重建定义者/账号再导入；UI 重绑分析源并验证）
./scripts/restore.ps1 -From review02 -To restore01 -DbPort 13327 -WebPort 13001 -VerifyExpect big

# 8) 结束：按归属停止实例并核对端口/进程
./scripts/stop.ps1 -RunId restore01
./scripts/stop.ps1 -RunId review02
./scripts/status.ps1
```

说明：
- `start.ps1` 首次会执行 `src/migrate.py apply`（幂等）并等待 Metabase 健康（首次 Liquibase 初始化可能需要 2–5 分钟）。
- 第 5 步的 `verify_metabase.py` 也可用 `scripts/verify-permissions.ps1` 内的访问校验（`--access-only`）；完整校验报告默认写到 `<home>/logs/`（`--report` 可指定路径）。`setup-metabase.ps1`、`verify-permissions.ps1`、`backup.ps1`、`restore.ps1` 默认只写 `<home>` 下的日志/证据（`-WriteRepoEvidence` 才额外写仓库 `evidence/`），仓库证据由第 9 步统一收集。
- 浏览器验收（M09，需要本机 Chrome；脚本只读、不改数据）：`node src/qa_browser.mjs --web-port 13000 --run-id review02 --expect big --clean`（默认 1366×768 + 1920×1080 两视口、admin/viewer/analyst 三角色；`--views`/`--roles`/`--out`/`--base-url` 可裁剪），产出 `evidence/M09/`（截图含 `-full.png` 全看板 + 机器可读结果；截图采用 `fromSurface` 并做非白像素/底部留白断言；`--hide-scrollbars` 已移除，表格横向滚动断言按真实页面纵向滚动条下的内容区宽度判定）。
- 恢复后精简 UI 复核：`node src/qa_browser.mjs --web-port 13001 --base-url http://127.0.0.1:13001 --out evidence/M10/restore-ui --views 1366x768 --roles admin,viewer`。
- 性能复采（M10）：`python src/perf_probe.py --db-port 13326 --run-id review02 --out evidence/M10/perf.json`（只读；输出 `perf.json` + `perf.md`；也可用实例端口）。
- 批次矩阵（M02–M06，会清空 `ops_dw` 后逐组重放，**勿在要保留数据的实例上运行**！请在演练实例/独立端口上执行，例如 M07 独立实例 `m07` 的 13329）：`python src/qa_fixture_matrix.py --run-id m07-matrix --port 13329 --out <home>/evidence/qa/fixture-matrix.json`。
- 中断与回滚演练（M07）：`./scripts/qa-m07-rollback.ps1`（独立实例 `m07`，端口 13329/13003；或按 [docs/runbook.md](docs/runbook.md) §4.4/§5 手工执行）。
- 空态筛选校验（M05/B10，只读，需运行中的实例）：`python src/qa_b10_empty_filter.py --run-id review02 --web-port 13000`（`site`/`team` 填不存在的值，校验 20 张卡全部无错返回空态、K6 显示「暂无到期样本」、清单 0 行；报告写 `<home>/evidence/m05-b10-filter-empty.json`）。

### 3.1 收尾：证据收集与完整性清单

```powershell
# 9) 证据收集、脱敏与完整性清单（在最终验收全流程结束后；<home> 的备份/密钥不入库）
python -m src.collect_evidence --run-id review02 --restore-run restore01   # 白名单复制 <home> 产物 → evidence/ 并脱敏；写 evidence/INDEX.json
./scripts/make-manifest.ps1 -RunId review02                                 # 写 SHA256SUMS.txt 与 evidence/manifest/manifest.json
```

## 4. 访问入口与凭据

- 主管周报：`http://127.0.0.1:<web-port>/dashboard/<id>`；跟进清单：`http://127.0.0.1:<web-port>/dashboard/<id>`。实际看板/卡片 ID 记录在 `<home>/logs/setup-metabase-<run>.json` 与 `evidence/M08/setup-metabase.json`（脚本按名称查找，不硬编码 ID）。
- 筛选：两张看板共用 `week`（周一日期 YYYY-MM-DD，或 `latest`）、`site`（全部/华东站点/华南站点/华北站点）、`team`（全部/实施一组/实施二组/实施三组）。
  **注意**：Metabase 0.66 会按「用户+看板」记住上次筛选值（`last_used_param_values`）并覆盖默认值；全新用户首次无参打开才走默认 `latest`。验收/演示请使用显式参数（如 `?week=2026-06-01&site=全部&team=全部`）。
- 用户与密码随机生成，位于 `<home>/secrets/`（**不入仓库、不入报告包**）：
  `credentials.json`（MySQL 各账号与 `metabase_encryption_key`）、`metabase_admin.json`（管理员 `admin@service-ops.local`）、`metabase_users.json`（维护者 `analyst@service-ops.local`、查看者 `viewer@service-ops.local`）。
- 角色：**分析维护者**可编辑「运营验收」集合内卡片/看板、可用分析源 native SQL；**只读查看者**仅可查看该集合与已保存卡片/看板，不能自助查询、不能改卡片/连接/设置/组、看不到未授权集合；**Administrators** 为管理员。
- 数据库账号最小权限：`mb_runtime` 仅 `mb_app`；`ops_migrate` 迁移+视图定义（`SET_ANY_DEFINER`）；`ops_view_owner` 视图定义者（仅 `ops_dw` 中 10 张业务/元数据表 SELECT，不含 `raw_event`/`reject_row`/`schema_migration`；另含其所定义 `ops_report` 视图 SELECT）；`ops_loader` 仅 `ops_dw` 读写无 DDL；`bi_reader` 仅 `ops_report` 视图 SELECT；`root` 仅 localhost 管理用。

## 5. 数据、口径与两张看板（速览）

- 时间：事件时间戳必须带显式偏移，统一存 UTC；展示与周归属按北京时间（Asia/Shanghai，UTC+8）。业务周 = 周一 00:00:00 至下周一 00:00:00（左闭右开）。
- 快照与版本：一次成功导入生成一个不可变快照版本并原子切换发布指针；`published_snapshot` 只有一个当前版本，`snapshot_batch` 记录每个版本包含的批次（成员集合），`snapshot_log` 记录 PUBLISH/ROLLBACK。迟到数据不改旧版本：重放后生成新版本，旧版本仍可回滚；回滚只移动发布指针并追加 `snapshot_log`，不回删 `ticket_event`，视图按 `snapshot_batch` 成员过滤，因此回滚后不会看到被排除批次的事件。
- 首响达标率：分子 = 当周新增且首次回复时间 ≤ 到期时间；分母 = 当周新增且（已首响或到期时间 ≤ 期末）；零分母显示 `暂无到期样本`；汇总达标率 = 总分子 ÷ 总分母（不得对分组率求平均）。
- 周守恒：期初 + 新增 − 解决次数 + 重开次数 = 期末（S1 逐站点/逐团队校验）。
- 关键样本：`golden`（06-01 周：新增 4 / 期初 1 / 解决 2 / 重开 1 / 期末 4 / 达标 1/3=33.33% / 待定 1 / 超时 [A,D]）；`late` 补录 D 回复后 06-01 达标 2/3=66.67%、超时仅 [A]，积压与明细不变但仍发布新版本 v2；`big`（seed 20260601，8 个完整周 + 部分周，10507 张不同工单、29826 事件、3 站点）。
- 完整定义、边界与对账表见 [docs/metrics.md](docs/metrics.md)、[docs/dashboard.md](docs/dashboard.md)、[docs/fixtures.md](docs/fixtures.md)。

## 6. 已知行为与限制（如实记录）

- Metabase 0.66 OSS 无 `blocked` 数据权限（高级权限需付费 token）：只读查看者实际权限为 `view-data=unrestricted` + `create-queries=no`，可看已保存卡片但不能 adhoc/SQL；详见 [docs/scope.md](docs/scope.md) 与 [REVIEW.md](REVIEW.md) M08。
- 原生 SQL 表格（S1）的单元格点击跳转在 0.66 未生效：跨看板跳转由 K1–K8 指标卡数值提供（点击数值带 `week/site/team` 跳转到同条件「跟进清单」）；S1 不提供点击。
- Metabase 0.66 默认查询行上限 2000；本平台在设置中将未聚合/聚合行上限设为 10000（读回校验），以完整显示 big 态的 4181 行清单。
- 本机环境特殊性：系统 ANSI 代码页为 CP932 且主机名含中文，JVM 原生主机名乱码导致 Metabase Quartz 初始化失败；运行时为每个 Metabase JVM 注入 `-Djdk.net.hosts.file=<instance>/metabase/hosts-java` 局部 hosts 覆盖（不改系统 hosts/DNS）。其他机器无此问题时不生效也不影响。
- 性能基线（review02 / big v3，单机共享开发机；DEF-06 重写 S1 为单次视图引用 + 可下推周谓词，DEF-05 列精简后 10 列）：Q1=S1 周报汇总 latest（2026-07-20 部分周，7 行）中位数 **572.1 ms**（5 次 501.4–698.3 ms；同窗口旧 12 列 SQL 基线中位 1784.7 ms，3.12×）；Q1b 显式完整周 2026-06-08 中位数 **24.6 ms**（旧基线 2076.2 ms，84.47×）；Q2=跟进清单期末开放 4181 行中位数 **76.0 ms**。latest 残余耗时主要来自 81 桶视图物化（后续可两段式优化，本轮不改 schema/索引/视图）。详见 `evidence/M10/perf.md`。
- 证据与隐私：脚本默认只写 `<home>`（`logs/`、`evidence/`、`backups/`、`secrets/`）；入仓证据由 `src/collect_evidence.py` 按白名单复制并脱敏（运行时根/仓库/用户目录绝对路径 → `<SERVICE_OPS_HOME>`/`<REPO_ROOT>`/`<USERPROFILE>`，含 JSON 转义变体；密码/密钥/令牌 → `<REDACTED>`）。备份包（`<home>/backups/`）、密钥（`<home>/secrets/`）、JAR 与安装包**不入仓库、不入报告包**，`evidence/` 全量扫描 `Users/<name>` 路径与真实凭据命中为 0。
- 其他限制见 [docs/runtime.md](docs/runtime.md) §12 与各文档末尾「已知限制/待确认」。

## 7. 验收结果

逐项结果（PASS/FAIL/BLOCKED/NOT_RUN、环境、命令、预期、实际、证据、遗留）见 [REVIEW.md](REVIEW.md)；用户验收表见 [docs/uat.md](docs/uat.md)；
机器可读索引见 [evidence/INDEX.json](evidence/INDEX.json) 与 [evidence/manifest/manifest.json](evidence/manifest/manifest.json)。
