# service-ops-bi 验收记录与复验证据（REVIEW）

> **记录约定**：本文记录每一轮验收的范围、环境、命令、预期/实际、证据与遗留；数字必须能在 `evidence/` 或运行根日志复算。本文不把设计意图当作实测结果；未测/未验签/未覆盖如实写入“偏差/遗留”。
> **当前轮次**：第二轮独立验收整改后复验（**R2**，集合 `review03`，2026-12-28/29；本轮验收报告位于上级目录 `独立验收报告/20261228-211550/`）。**R2 数据已全部回填**（映射见 §9.7），均来自 R2 证据；R1 数字仅作归档对照。
> **历史轮次**：首轮交付提交 `5a0ed1b`（集合 `review01`）、第一轮整改提交 `ce31b40`（集合 `review02`）。两轮全部实测数字与命令记录保存在本地 git 历史中；本文 §9.2 仅保留 R1→R2 的必要对照。
> **数据性质**：全部业务数据为合成夹具（`golden`/`late`/`big` 等，固定种子），不来自真实工单、真实客户或真实个人；所有指标只证明实现与口径一致，**不得据此推断任何真实团队或个人绩效**。
> **授权与隐私**：本地 git 提交，不推 GitHub、不配置 remote；不部署公网、仅监听 `127.0.0.1`；未改系统环境；仓库不含备份包、密钥、JAR、安装包与个人目录路径。

## 0. 结论摘要

### 0.1 当前轮 R2（`review03`）

| 验收项 | 结论 | 关键证据（R2 收尾入仓） |
|---|---|---|
| M01 环境、预检、启停与重启 | PASS（R2 实例已复验） | `evidence/M01/`（preflight `23 PASS / 0 FAIL / 1 WARN / 5 INFO`、`instance-review03.json`、`metabase-env-review03.json`、`my-review03.ini`） |
| M02 固定样本导入与金标准核对 | PASS（R2 已复验） | `review03`：golden 376/0/0、late 394/0/0、big 1060/0/0，M03/M06 后 1175/0/0；`verify_metabase --expect big` 291/291；`evidence/M02/` |
| M03 重复/冲突导入 | PASS（R2 已复验） | batch4 duplicate 11/11、batch5 renamed duplicate 11/11、batch6 conflict rejected 3/0/2/1；`evidence/M03/` |
| M04 迟到补录与重放 | PASS（R2 已复验） | `review03` late → v2（validate 394/0/0）；回滚后重导语义见 M07（`snapshot_batch`，v4 不复活旧事件） |
| M05 边界/待定/空态/跨周 | PASS（R2 已复验） | B10 `34/34`（`evidence/M05/m05-b10-filter-empty.json`）；矩阵 13 组见 M07 终轮 `evidence/qa/fixture-matrix.json` |
| M06 坏批次拒绝 | PASS（R2 已复验） | batch7 bad_mixed rejected 18/0/9/9（指针仍 v3）；`evidence/M06/` |
| M07 中断与回滚演练 | PASS（R2 终轮 `attempt16`） | `m07`（13329/13003）：checks `1403/1403`、耗时 `662.17` s；`evidence/M07/m07-summary.json` |
| M08 权限受控与角色 | PASS（R2 已复验） | `verify_permissions` 126/0 + `--access-only` 110/110（`review03`）；`evidence/M08/`（3 文件）；`restore01` 复验 `verify_permissions` 126/0 |
| M09 两视口三角色浏览器验收 | PASS（R2 重采完成） | `846/846` 检查、`50` 张截图；`evidence/M09/`（fromSurface + 非白像素 + K6/F0/F7 适配断言） |
| M10 性能、备份与恢复 | PASS（R2 复验完成） | Q1/Q1b/Q2 中位 `663.41`/`28.17`/`106.37` ms；备份 `20261229T031433Z`（`6.38` s）；恢复 `168.32` s；`restore-ui` `389/389` 项；`evidence/M10/` |

- R2 汇总：`PASS 10 / FAIL 0 / BLOCKED 0 / NOT_RUN 0`（最终以本节表格与 `docs/uat.md` §5.2/§8.2 回填结果为准）。
- 与 R1 的关系：R2 是在 R1 整改（`ce31b40`）基础上，按第二轮独立验收报告（P0/P1/P2=0、P3=5）对 3 项 NEW 与 3 项 CARRY 的整改复验；R2 未重新打开 DEF-01..10（均保持关闭，见 §9.1）。
- R2 复验入口见 §8；R2 逐项整改与终版数据映射见 §9。

### 0.2 历史轮次（归档）

- 首轮交付（`5a0ed1b`，`review01`）：首轮独立验收提出 DEF-01..10 / RISK-01..03；首轮结论按原报告为“有条件通过”，问题进入 R1 整改。
- R1 整改（`ce31b40`，`review02`）：DEF-01..10 全部关闭、RISK-01..03 部分关闭；R1 复验记录与证据归档于 git `ce31b40` 与 `evidence/` 历史。第二轮独立验收报告确认 P0/P1/P2=0、P3=5（NEW-01/NEW-02/CARRY-01..03），进入 R2。

## 1. 环境与版本

| 项 | 本轮 R2（`review03`） | 说明 |
|---|---|---|
| 主机/系统 | Windows 11 本机，仅 `127.0.0.1` | 不部署公网；不动系统 MySQL 8.0.42 / Java 17 |
| Metabase | 原版 OSS JAR `v0.66.3`（内部构建 `v0.66.3.4`、hash `109866b`、2026-12-24；SHA256 `0118a2f1…ee3426`），不改源码 | 官方未提供独立校验文件；详见 `docs/third-party.md` |
| JVM | Eclipse Temurin JDK `25.0.5.1+2`，便携；`-Xmx1400m`；每 JVM `-Djdk.net.hosts.file` 规避 CP932/中文主机名 | 不改系统 Java；不宣称已做 PGP 验签 |
| MySQL | `8.4.7` 便携实例（`<home>/tools/mysql-8.4.7-winx64`），独立 datadir；两阶段引导（`my.bootstrap.ini` 无 `skip-name-resolve` → 正式 `my.ini` 启用）；MD5 与官方一致、`.asc` 未验签（无 gpg） | `utf8mb4_unicode_ci`；三库 `ops_dw`/`ops_report`/`mb_app` |
| Python 依赖 | Python `3.13.4`；`PyMySQL 1.2.4`、`cryptography 46.0.3`、`cffi 2.1.1`、`pycparser 3.12`（`config/requirements.txt` 固定版本 + wheel SHA256；`--require-hashes --index-url https://pypi.org/simple` 装入 `<home>/pydeps`） | 不修改系统 Python |
| 验收辅助工具 | Node.js `v24.21.0`（本机）/ `v22.19.0`（验收人环境，仅内置 `fetch`/WebSocket，无 npm 依赖，需 ≥22）；Chrome `159.0.8154.113`（headless=new + CDP）；curl / PowerShell | 不随仓库分发；`versions.lock` 记录 minimum_for_qa 与已验证版本 |
| 实例端口 | `review03` = MySQL `13326` / Metabase `13000`；恢复 `restore01` = `13327` / `13001`；演练 `m07` = `13329` / `13003` | 恢复与演练不触碰主实例 |
| 实例标识（`review03`） | 实例 UUID `995de57b-787a-4196-9450-d04b93ac0411`；MySQL `@@server_uuid` `d5e033b5-02ca-11f2-842f-644ed7084b60`；2026-12-28 22:31:23（北京时间，`14:31:23Z`）首次启动 | 见 `evidence/M01/instance-review03.json` |
| 证据收集（R2 收尾） | `python -m src.collect_evidence --run-id review03 --restore-run restore01` → `evidence/INDEX.json`（`generated_at=2026-12-29T03:58:51Z`，files=`201`） | 脱敏后入仓；备份包与密钥留在 `<home>` |

- 版本与哈希以 `versions.lock` 与 `config/requirements.txt` 为准；本文只写核对所需前缀。
- Node ≥22 与 `versions.lock` 的 `verified_on` 记录为 R2 NEW-01 整改项（原 R1 只记录本机 v24.21.0）。

## 2. 测试分层与 R2 复验

### 2.1 离线单元测试（无 DB/网络）

- 命令：`python -m unittest discover -s tests`。
- R2：`tests/` 含 `test_unit_core.py`、`test_offline_generate.py`、`test_rules_load.py`、`test_remediation.py` 与 R2 新增 `test_r2_fixes.py`（NEW-01 依赖路径/版本锁/清单、NEW-02 布局/F7、CARRY-01 静默异常清零，共 9 项），**共 153 用例**。
- 结果：**153 用例 OK**，耗时 `10.380` s（最终代码收尾重跑；`evidence/tests/offline-unittest.txt`，captured `2026-12-29T03:56:02Z`）。共享机多次运行有波动；以证据文件为准。
- `core.autocrlf=true` 全新 clone 复验：153 用例 OK（13.885 s，exit 0；`evidence/tests/autocrlf-clone.txt`）；验证 `.gitattributes` 对 `.ps1`（CRLF）与 `.md/.py/.sql/.json/.csv`（LF）的规范化生效。
- `--require-hashes` 安装：`python -m pip install --require-hashes --no-deps --index-url https://pypi.org/simple -r config/requirements.txt` 退出 0，四包按锁定 wheel SHA256 安装（`evidence/tests/requirements-hash-install.txt`；R1 已发现本机默认 pip 镜像缺 `PyMySQL==1.2.4`，故显式 PyPI）。

### 2.2 夹具矩阵（13 组）

- 入口：`python src/qa_fixture_matrix.py --run-id m07-matrix --port 13329 --out <home>/evidence/qa/fixture-matrix.json`，由 M07 终轮 `attempt16` 的 phase5 在独立实例 `m07` 上执行（破坏性重建 `ops_dw`，不触碰 `review03`/`restore01`）。
- 覆盖 13 组：`golden`、`golden_late`、`duplicate_reimport`、`pending_only`、`boundary`、`custom_week`、`conflict_after_golden`、`conflict_standalone`、`bad_mixed_empty`、`pending`、`edge`、`big_standalone`、`golden_late_big`。
- R2 结果：`evidence/qa/fixture-matrix.json`（由 R2 终轮重写；组数/逐组断言数以该文件与 `evidence/M07/m07-matrix.json` 为准）。R1 归档为 13 组 0 失败。

### 2.3 主实例导入链与对账（`review03`）

- 导入（2026-12-28 北京时间 22:31:52 / 22:32:05 / 22:32:06；UTC 14:31:52 / 14:32:05 / 14:32:06）：batch1 `golden` v1（11/11）→ batch2 `late` v2（补录 1）→ batch3 `big` v3（29826 事件；`big` 需在 golden+late 后导入以对齐夹具预期）。
- `validate`：golden **376/0/0**、late **394/0/0**（均为控制台过程记录，未单独入仓）、big **1060/0/0**（3 批）；M03/M06 的 4 个不发布批次后，big **1175/0/0**（`evidence/M02/validate-big.json`）；`restore01` **1175/0/0**。golden/late 终版佐证：`evidence/M07/m07-validate-golden.json`（391/0）、`m07-validate-late.json`（409/0）与矩阵 standalone（376/394）。
- `verify_metabase --expect big`：**291/291**（`review03`；状态 v3/big：10507 工单、29826 事件、9 周）；`restore01` 同样 291/291。
- 关键数字（`golden`/`big` 的 06-01 周）：新增 4、期初 1、解决 2、重开 1、期末 4、首响 `2/3 = 66.67%`、待定 1（E）、超时未响应 [A]（`big` v3，`late` 补录后）；`golden` 单独（v1）为 `1/3 = 33.33%`、超时 [A,D]；S1 守恒 7 行差异均 0；`latest` 2026-07-20 部分周为 `暂无到期样本`、期末 4181、超时 1473、待定 1。
- 证据：`evidence/M02/import-*`、`validate-big.json`、`verify-metabase-big.json`、`evidence/qa/fixture-matrix.json`、`evidence/M07/m07-validate-{golden,late}.json`、`evidence/M10/restore-restore01-validate-big.json`、`evidence/M08/`（以 R2 收尾采集为准）。

### 2.4 权限矩阵与角色访问

- `./scripts/verify-permissions.ps1 -RunId review03`：MySQL 授权矩阵 **126/0**（`ops_view_owner` 10 表白名单 + 3 禁表负向用例、`ops_loader` 仅 DML、`bi_reader` 仅 10 视图逐表 SELECT、`mb_runtime` 仅 `mb_app`、`ops_migrate` 含 `SET_ANY_DEFINER` 且不可访 `mb_app`）+ `verify_metabase --access-only` **110/110**。
- R2 复核：`review03` 已通过；`restore01` 复验 `verify_permissions` 126/0。
- 角色与权限（OSS 0.66 无 `blocked`，已实测 402）：Administrators 全写；分析维护者集合内可写、可对分析源跑 native SQL、不可改管理员/连接/全局权限；只读查看者仅“运营验收”只读 + 已保存卡片可运行、无自助查询、不可改卡片/看板/连接；All Users 全 none，与自定义组取并集。
- 证据：`evidence/M08/setup-metabase.json`、`verify-metabase-access.json`、`verify-permissions.json`（R2 最终 3 文件）。

### 2.5 备份与恢复

- 备份：`./scripts/backup.ps1 -RunId review03` → exit 0；备份 ID `20261229T031433Z`，总耗时 `6.38` s；暂停写入（`read_only` 双向校验）、先停 Metabase（MySQL 保持运行）、三库 `mysqldump --result-file` 与 grants/recovery/manifest 入包；备份包留在 `<home>/backups/`（不入仓库）。
- 恢复：`./scripts/restore.ps1 -From review03 -To restore01 -DbPort 13327 -WebPort 13001 -VerifyExpect big -WriteRepoEvidence` → 新空实例；先重建定义者/账号（`ops_view_owner` 预授 10 表）再导入三库；校验 JAR sha256 与加密密钥指纹；重绑分析源到 `13327`；full verify 291/291、`validate` 1175/0/0、`verify_permissions` 126/0、`--access-only` 110/110；总耗时 `168.32` s；`source_instance_db_read=false`。
- 恢复后精简 UI 复核：`evidence/M10/restore-ui/`（`389/389` 项、`23` 张截图）；06-01/07-20/华南+三组/03-04 空态锚点与 `review03` 一致。
- 证据（R2 收尾）：`evidence/restore-restore01.json`、`evidence/M10/backup-<R2 backup id>.json`、`backup-manifest.json`、`backup-grants-*`、`restore-ui/`；具体文件名、大小与分步耗时以 `evidence/INDEX.json` 与报告为准。
- 回归提示：R1 曾两次修复恢复链（首次 `rebind_datasource.py` 丢 `allowPublicKeyRetrieval` 导致 RSA 公钥错误；DEF-07 后首次导入 `ops_report` 报 `ERROR 1356`，由 `_pregrant_view_owner_for_restore` 预授 10 表修复）；R2 须保持这两项回归通过。

### 2.6 性能基线（R2 已采）

- 入口：`python src/perf_probe.py --db-port 13326 --run-id review03 --fixture big --out <home>/evidence/M10/perf.json`（只读；同轮对照“旧 12 列 S1 基线”）。
- R2 中位：Q1（S1 latest 2026-07-20 部分周，7 行）= `663.41` ms；Q1b（S1 显式完整周 2026-06-08）= `28.17` ms；Q2（F2 期末开放 4181 行）= `106.37` ms；同轮旧 12 列 latest 基线 `1876.4` ms（加速比 `2.83`×）。
- 当前 `evidence/M10/perf.json` 为 `review03` 运行（`run_id=m10-perf-review03-20261229T031415Z`）。
- 结论不变：无阻断瓶颈；Q1 latest 残余主要来自 81 桶视图物化，可选两段式优化留后续，不阻断验收。详细数字、EXPLAIN 与探针对照见 `docs/runbook.md` §11.3 与 `evidence/M10/perf.md`。

### 2.7 证据收集、脱敏与完整性清单

- 收集：`python -m src.collect_evidence --run-id review03 --restore-run restore01` → 白名单复制 `<home>` 产物到 `evidence/`、脱敏（路径/凭据）、写 `evidence/INDEX.json`；R2 收尾值：`files=201`、`generated_at=2026-12-29T03:58:51Z`、`redactions` 以 `INDEX.json` 为准（R1 为 paths=897/secrets=0/fields=0）。
- 清单：`./scripts/make-manifest.ps1 -RunId review03` → 仓库根 `SHA256SUMS.txt`（`331` 行）与 `evidence/manifest/manifest.json`（`331` 项）；R2 NEW-01 起纳入 `LICENSE`、`.gitattributes`、`.gitignore`。
- 隐私：`evidence/` 文本扫描个人用户目录路径与真实凭据 0 命中（R1 的 DEF-04 已关闭，R2 保持）；截图二进制不做字节级扫描，仅核验无个人路径文本写入。

## 3. 验收项 M01–M10（R2 实际与证据）

### 3.1 M01 环境、预检、启停与重启

- 环境：`review03`（13326/13000，`-Fresh` 全新建；实例 UUID `995de57b-…`、MySQL `d5e033b5-…`）；首次启动 2026-12-28 22:31:23（北京）。
- 预检：`./scripts/preflight.ps1 -RunId review03` → `23 PASS / 0 FAIL / 1 WARN / 5 INFO`（`evidence/M01/preflight.*`）；共享开发机可用内存偏低时按 INFO/WARN 记录，不阻断。
- 启动/停止：`start.ps1` 执行迁移（`001_schema`、`002_snapshot_log`、`003_snapshot_batch`）与视图/授权后启动 Metabase 等健康；`stop.ps1` 正常停 MySQL（`mysqladmin shutdown`）与 Metabase（优雅不可用时 `taskkill /F`，如实记录 `taskkill_force_after_graceful_unsupported`）。
- 证据：`evidence/M01/instance-review03.json`、`metabase-env-review03.json`、`my-review03.ini`、`preflight.json/.txt`；实例停止状态在收尾（`stop.ps1`）后核对端口/进程。

### 3.2 M02 固定样本导入与金标准核对

- 命令：`import.ps1 -RunId review03 -Fixture golden|late|big` → `python -m src.validate --run-id review03 --fixture golden|late|big`（仅终版 `big` 带 `--report <home>/evidence/validate-review03-big.json`）→ `python src/verify_metabase.py --run-id review03 --db-port 13326 --web-port 13000 --expect big`。
- 实际：golden 376/0/0、late 394/0/0（控制台过程记录；终版佐证为 `evidence/M07/m07-validate-golden.json` 391/0、`m07-validate-late.json` 409/0 与矩阵 standalone 376/394）、big 1060/0/0；M03/M06 后 1175/0/0（`evidence/M02/validate-big.json`）；`verify_metabase` 291/291（工单 10507、事件 29826、9 周，`evidence/M02/verify-metabase-big.json`）。
- 证据：`evidence/M02/import-*.json`、`validate-big.json`、`verify-metabase-big.json`；golden/late 的入仓佐证见 M07 与矩阵（见 §2.3）。

### 3.3 M03 重复与冲突

- 入口：`python src/qa_m03_m06.py --run-id review03 --port 13326`（等价单步 `import.ps1 -RunId review03 -Fixture golden -CsvPath <改名副本>`、`-Fixture conflict`、`-Fixture bad_mixed`）。
- 实际（`home evidence/m03-m06.json`，`pointer_unchanged=true`，基线/最终指针均为 3）：batch4 duplicate golden 11/11 → 跳过（rc 0）；batch5 renamed duplicate 11/11 → 跳过（rc 0）；batch6 conflict rejected 3/0/2/1（rc 0）；batch7 bad_mixed rejected 18/0/9/9（rc 0）；`ticket_event=29826`、`weekly_ticket=47241`、`snapshot_log=3` 不变。
- 退出码口径：业务整批拒绝/重复是已落账的导入结果（`import_batch.status=rejected/duplicate`、`reject_row` 逐行、指针不变），`import.ps1` 退出 0；运行/参数/环境错误退出 1；注入中断退出 3。
- 证据：`evidence/M03/`、`evidence/M06/`（R2 收尾采集）。

### 3.4 M04 迟到补录与重放

- `review03`：`late` 在 golden 之后导入 → batch2 committed、v2（validate 394/0/0）；06-01 由 `1/3=33.33%`、超时 [A,D] 变为 `2/3=66.67%`、超时 [A]，积压仍 4；旧版本保留可回滚。
- 回滚后再导入不复活旧事件：由 M07 终轮（`m07`）验证——回滚 3→2→1 后导入 `rollback_extra.csv` 生成 v4，v4 成员 = golden + EXTRA-1（12 事件 / 7 工单 / 3 周，cutoff 2026-06-08 09:00 北京），05-25/06-01 与 golden 一致，06-01 为 `1/3=33.33%`、超时 [A,D]、待定 E；06-08 为 `0/1=0.00%`、超时 4（A,D,E,F）、待定 1（EXTRA-1）；`v_pending_list` 仅 EXTRA-1。
- 证据：`evidence/M02/import-late-*.json`、`evidence/M07/m07-extra-v4.json`、`evidence/M07/m07-summary.json`（R2 终轮）。

### 3.5 M05 边界、待定、空态与跨周

- 空态筛选（B10）：`python src/qa_b10_empty_filter.py --run-id review03 --web-port 13000` → `34/34`（`evidence/M05/m05-b10-filter-empty.json`）；症状：20 卡无错、K6=「暂无到期样本」、清单 0 行、F7 发布记录不受筛选影响。
- 矩阵 13 组：覆盖 `pending_only`（2025-12-01 部分周，仅 2 张 P2 待定、零分母）、`pending`、`boundary`（跨周边界）、`custom_week`、`edge`、`big`（07-20 部分周零分母 4181 行）等；结果见 `evidence/qa/fixture-matrix.json`。
- `pending` 周不单独截图：以矩阵 `pending_only` 断言语义 + `big` 07-20 零分母页面（K6/K7/F6）覆盖。
- 证据：`evidence/M05/`、`evidence/qa/fixture-matrix.json`、`evidence/M09/`。

### 3.6 M06 坏批次拒绝

- `bad_mixed`（18 数据行，SHA256 `8a90d87d…b795c6`）：整批 `rejected`（input 18 / new 0 / rejected 9 / blocked 9），无候选版本、指针保持 v3；`reject_row` 含 `row_no=0 BATCH_REJECTED`、逐行错误码与 `BLOCKED_BY_BATCH`；原始 CSV 入 `raw_event`（blocked）。
- 空库场景在矩阵 `bad_mixed_empty` 组。
- 证据：`evidence/M06/m06-bad-mixed-rejected.json`（R2 收尾）与 `evidence/M03/`。

### 3.7 M07 中断与回滚演练（R2 终轮 `attempt16`）

- 实例：`m07`（MySQL 13329 / Metabase 13003，独立、`-Fresh`，不触碰 `review03`/`restore01`）；脚本 `src/qa_m07_rollback.py` / `scripts/qa-m07-rollback.ps1`。
- 命令：`./scripts/qa-m07-rollback.ps1 -RunId m07 -DbPort 13329 -WebPort 13003 -Json`（R2 终轮 `attempt16`；默认自动收集脱敏证据；调试轮 `attempt11–15` 归档 `<home>/logs/qa-m07/`，仅修脚本自身断言，不改产品语义；R1 调试轮 `attempt1–10` 亦归档于同目录）。
- R2 结果：`ok=true`，checks `1403/1403`（0 失败 0 警告），耗时 `662.17` s，偏差 `8` 条，`evidence/M07/m07-summary.json`。
- 固定语义（与 R1 一致，R2 复验）：`-CrashStage started` 中断 → 遗留 `started` 批次被下一次导入标 `rejected/INTERRUPTED_BEFORE_COMMIT`（`row_no=0`）后重放成功；`before_commit` 持锁崩溃 → 旧指针不变、无未提交可见行；回滚 3→2→1 不改 `snapshot_batch`、不删事件；`snapshot_log` 含 PUBLISH/ROLLBACK（含 before_commit 自增空号）；v4 不复活旧事件（12 事件/7 工单/3 周，06-08 `0/1=0.00%`）。逐项 validate/verify/矩阵数字以 `evidence/M07/` 与 `evidence/qa/fixture-matrix.json` 为准。
- 已知局限：M07 不对回滚后的看板做浏览器截图；回滚状态由 `validate` + `verify_metabase --expect late|golden` + `snapshot_log`/`v_published_status` 断言验证，如实记录。

### 3.8 M08 权限受控与角色

- 命令：`./scripts/verify-permissions.ps1 -RunId review03`（+ `--access-only`）→ 126/0 与 110/110；`restore01` 复验 `verify_permissions` 126/0。
- 角色实测：viewer 不能改卡片/看板/集合/数据源/设置/组，`/admin`、`/admin/settings` 被拒，POST/PUT 被拒，`GET /api/database` 返回 `[]`，已保存卡片可运行但 native 403/query-builder 400-403；analyst 可编辑“运营验收”集合内卡片/看板、可对分析源跑 native SQL，不可改管理员/连接/全局权限；管理员全权。
- `ops_view_owner` 仅 10 表白名单 SELECT（无库级通配），`raw_event`/`reject_row`/`schema_migration` 读被拒（负向用例）。
- 证据：`evidence/M08/`（`setup-metabase.json`、`verify-metabase-access.json`、`verify-permissions.json`）；R2 收尾时重新生成。

### 3.9 M09 两视口三角色浏览器验收（R2 重采完成）

- 环境：`review03`（13326/13000，v3 big）；真实 Chrome `159.0.8154.113` headless=new + CDP（Node v24.21.0，独立临时 profile，无 npm 依赖）；三角色独立会话 admin / viewer / analyst；两视口 1366×768 + 1920×1080。
- 命令：`node src/qa_browser.mjs --web-port 13000 --run-id review03 --expect big --out evidence/M09 --clean`（只读：不写数据、不改卡片/看板；脚本按名称发现看板与集合，不硬编码 ID）。
- R2 改动：普通截图 `fromSurface`，全部截图加主内容区非白像素断言与 `-full` 底部留白断言；新增 K6 标量卡 / 卡片自适应断言（`scalar_fit`/`card_fit`/`fit_health`）与 F7 新列名/初始发布行断言；布局断言覆盖 followup 全宽堆叠与无横向滚动。
- 结果：`846/846` 项检查通过、`50` 张截图，`evidence/M09/`；关键锚点（06-01 全部 K1–K8=4/1/2/1/4/`2/3 = 66.67%`/1/1；S1 10 列 7 行；华南+三组 1/0/0/0/1/`1/1 = 100.00%`/0/0；07-20 零分母 1/4180/0/0/4181/「暂无到期样本」/1/1473；03-04 空态）、K1/K5 点击跳转、`last_used` 归位、viewer 只读与 analyst 可编辑 UI、控制台/HTTP 错误分类（CSP 内联警告、登录前 401、非管理员 403 均为良性；unexpected=0）以 `evidence/M09/browser-qa.json`、`console-errors.json`、`run.log` 为准。
- 已知 UI 行为：1366 宽下不出现表格横向滚动；看板 ID 本轮为 `8`/`9`（以 `evidence/M08/setup-metabase.json` 为准）；`last_used` 按用户+看板记忆并覆盖默认值；S1 不提供点击跳转（仅 K1–K8 数值卡跳转）。

### 3.10 M10 性能、备份与恢复（R2 已复验）

- 性能：见 §2.6（Q1 `663.41` ms、Q1b `28.17` ms、Q2 `106.37` ms；`evidence/M10/perf.json`/`perf.md`）。
- 备份：见 §2.5（`20261229T031433Z`、`6.38` s）。
- 恢复：见 §2.5（`168.32` s、`restore-ui` `389/389` 项/`23` 图、`restore01` 复验 `verify_permissions` 126/0）。
- 证据：`evidence/M10/`（`perf.*`、`backup-*`、`backup-manifest.json`、`backup-grants-*`、`restore-restore01*.json`、`restore-ui/`）、`evidence/restore-restore01.json`。

## 4. 偏差、环境事件与整改处理（如实记录）

### 4.1 R2 整改引入的变更（对应第二轮独立验收 NEW/CARRY）

1. **NEW-01**：依赖安装路径统一 `config/requirements.txt`（`docs/uat.md`、`README.md` 等无根目录 requirements 文件残留）；`versions.lock` 记录 Node `>=22` 与实测 `v24.21.0`/`v22.19.0`；`make-manifest` 纳入 `LICENSE`、`.gitattributes`、`.gitignore`（`SHA256SUMS.txt` 行数与清单项增加）。
2. **NEW-02**：看板布局调整——周报 K1–K6 改 8×4（K1 `0,0`、K2 `0,8`、K3 `0,16`、K4 `4,0`、K5 `4,8`、K6 `4,16`；K7 `8,0 12×4`、K8 `8,12 12×4`），K6 加宽后 1366 宽完整显示「暂无到期样本」；跟进清单 F0 改 `0,0 24×4`（消除多余滚动条），V1 `4,0`，F1 `8,0`、F2 `15,0`、F3 `23,0`、F4 `30,0`、F5 `37,0`、F6 `43,0`、F7 `48,0`（均 24 宽）；F7 首行显示「PUBLISH 初始发布 -> v1」，列显示名精简为「时间」「目标数据截至」（值仍北京时间）。
3. **CARRY-01**：`src/` 内 29 处静默 `except: pass` 清零（审计 12 + 额外 17），改为显式告警/记录；新增 `tests/test_r2_fixes.py`（9 项）；不拆 `generate.py`/`runtime.py`/`qa_m07_rollback.py`（理由见 §9.4）。
4. **CARRY-02**：客观限制如实保留（无 gpg、Metabase 无校验文件、Windows 强制停 Metabase、`CREATE_BREAKAWAY_FROM_JOB` fallback）。
5. **CARRY-03**：提交按主题拆分（文档 / 代码与配置 / 证据与清单），冻结分支与复验顺序见 §9.5。

### 4.2 环境与过程事件（跨轮保留）

1. **CP932/中文主机名**：JVM 原生主机名乱码致 Quartz 取不到 instance id；运行时为每 JVM 注入 `-Djdk.net.hosts.file` 局部 hosts（不改系统 hosts/DNS）。
2. **Windows 停 Metabase**：优雅停止不可用，使用 `taskkill /F` 并记录；R2 继续尝试 `CREATE_BREAKAWAY_FROM_JOB`（不允许时回退）；不宣称跨容器可靠存活。
3. **last_used 筛选记忆**：Metabase 0.66 按用户+看板保存 `last_used_param_values` 并覆盖默认值；验收/演示用显式 `?week=...`，脚本先显式 `?week=latest` 再测无参默认。
4. **OSS 权限能力边界**：0.66 OSS 无 `blocked`（402）；viewer 用 `view-data=unrestricted + create-queries=no` 以能运行已保存卡片，但 native/adhoc 被拒；此折中已写入限制。
5. **S1 跳转**：原生 SQL 表格单元格 `click_behavior` 在 0.66 OSS 未生效，已从 `config/cards.json` 移除；仅 K1–K8 数值卡跳转。
6. **row-limit 10000**：Metabase 默认 2000 行不足以显示 big 态 4181 行；设置并读回校验 10000。
7. **big 数据口径**：29826 事件、10507 个 `(source,ticket_id)`（跨来源同号 60 对）、9 个物化周（8 完整 + 2026-07-20 部分周）；`weekly_ticket` 按版本保留全部行（47241 行含跨版本重复）。
8. **M07 调试**：脚本自身断言口径经多轮修正（R1 `attempt1–10`、R2 `attempt11–15` 归档 `<home>/logs/qa-m07/`），不改产品语义；R2 终轮 `attempt16` 数字见 §3.7。
9. **恢复链回归**：`rebind_datasource` 保留 `additional-options`（`allowPublicKeyRetrieval=true`）；DEF-07 后恢复先预授 `ops_view_owner` 10 表再导入 `ops_report`（避免 `ERROR 1356`）；R2 复验需保持。
10. **共享机资源**：可用内存偏低时 preflight 产生说明性 WARN/INFO；性能与单测耗时随共享机波动，性能取 5 次中位、单测以证据文件为准。
11. **不拆大文件**：`generate.py`/`runtime.py`/`qa_m07_rollback.py` 作为可复现验收资产保留单文件，拆分收益低、回归面大，R2 仅做定向修复与静默异常清理（见 §9.4）。
12. **证据时序**：R2 收尾顺序为 恢复终跑（`-WriteRepoEvidence`）→ 复核（validate/权限/access）→ 停止实例 → `collect_evidence` → 刷新离线单测证据并 `--sanitize-only` → `make-manifest` → 提交；期间 `evidence/INDEX.json` 会短暂为上一轮版本，最终以收尾后为准。

## 5. 隐私、脱敏与授权

- **未推 GitHub、未配置 remote**；仅本地 git 提交（本地通用身份 `service-ops-bi <dev@service-ops.local>`，无个人 PII）。
- **未改系统环境**：使用便携 JDK/MySQL/Node/Chrome，Python 依赖装入 `<home>/pydeps`；仅 `127.0.0.1` 监听。
- **凭据**：随机生成，存 `<home>/secrets/` 与备份包 `recovery/`；不入仓库、不入报告包；仓库与证据中无真实口令/密钥/令牌字面。
- **脱敏**：`collect_evidence.py` 将运行时根/仓库根/用户目录绝对路径（含 JSON 与多反斜杠转义变体）替换为 `<SERVICE_OPS_HOME>`/`<REPO_ROOT>`/`<USERPROFILE>`；R2 收尾扫描结果以 `evidence/INDEX.json` 的 `redactions` 为准（R1 为 paths=897、secrets=0、fields=0）。
- **许可**：仓库根 `LICENSE`（MIT，`Copyright (c) 2026 service-ops-bi contributors`）；第三方许可/验签限制见 `docs/third-party.md`。

## 6. 交付物核对

| 交付物 | 位置 | 状态 |
|---|---|---|
| 计划与验收指令（只读输入） | 上级目录 `02-*.md` | 未修改 |
| README（部署/运行/复现/R2） | `README.md` | 已交付（含 R2 §8 入口与终版数据） |
| 验收记录 | `REVIEW.md` | 已交付（R2 当前轮 + R1 归档对照） |
| 用户验收表 | `docs/uat.md` | 已交付（R2 终版已回填） |
| 口径/状态机/看板/运行手册 | `docs/metrics.md`、`docs/state-machine.md`、`docs/dashboard.md`、`docs/runbook.md`、`docs/runtime.md`、`docs/scope.md`、`docs/third-party.md`、`docs/interview-notes.md`、`docs/fixtures.md` | 已交付；R2 变更已同步 |
| 周报样例 | `weekly-review.md` | 已交付（合成数据，不推断真实绩效） |
| 源码 | `src/`、`scripts/`、`sql/`、`config/`、`fixtures/` | 已交付；R2 定向修复（NEW-01/02、CARRY-01） |
| 测试 | `tests/`（5 个测试文件，153 用例；含 `tests/test_r2_fixes.py` 9 项） | 已交付；结果以 `evidence/tests/offline-unittest.txt` 为准 |
| 证据 | `evidence/`（`INDEX.json` `files=201`，`generated_at=2026-12-29T03:58:51Z`） | R2 收尾采集入仓 |
| 完整性清单 | `SHA256SUMS.txt`（`331` 行）、`evidence/manifest/manifest.json`（`331` 项） | 由 `make-manifest.ps1 -RunId review03` 生成 |
| 版本锁定与依赖 | `versions.lock`、`config/requirements.txt`（4 wheel 哈希）、`LICENSE`、`.gitattributes`、`.gitignore` | 已交付 |

## 7. 遗留与后续

1. **Q1 latest 残余性能**：81 桶视图物化使 latest 查询仍有数百毫秒，已留档两段式优化方案（显式周下推后约 24–28 ms），后续可实施，不阻断。
2. **viewer 权限折中**：OSS 0.66 无 `blocked` 高级权限，viewer 数据权限为 `unrestricted + create-queries=no`，以禁用自助查询弥补；升级付费版后可改为 blocked。
3. **S1 点击跳转**：0.66 OSS 原生 SQL 表不支持，已由 K1–K8 数值卡跳转覆盖，S1 不提供点击。
4. **last_used 行为**：产品级筛选记忆会覆盖默认值；验收脚本与 README 已明确显式参数用法，不修改 Metabase 源码。
5. **首启耗时**：首次 Liquibase 初始化约 2–4 分钟，属正常；脚本健康等待上限 900 s。
6. **大文件拆分**：`generate.py`/`runtime.py`/`qa_m07_rollback.py` 未拆（理由见 §9.4），后续如继续演进可按模块边界拆分并补充回归。
7. **验签限制**：MySQL `.asc` 未验签（无 gpg）、Metabase 无官方校验文件、Python 解释器无包哈希；PyPI 四包有 wheel 哈希但非发布者签名。

## 8. 复现入口

```powershell
# 离线单测（153 用例）
python -m unittest discover -s tests
# 主实例（示例 RunId=review03；自然周与端口按 docs/runbook.md）
./scripts/preflight.ps1 -RunId review03
./scripts/start.ps1 -RunId review03
./scripts/import.ps1 -RunId review03 -Fixture golden
./scripts/import.ps1 -RunId review03 -Fixture late
./scripts/import.ps1 -RunId review03 -Fixture big
./scripts/setup-metabase.ps1 -RunId review03
python -m src.validate --run-id review03 --fixture golden   # 逐夹具按序：golden → late → big
python -m src.validate --run-id review03 --fixture late
python -m src.validate --run-id review03 --fixture big
./scripts/verify-permissions.ps1 -RunId review03
python src/verify_metabase.py --run-id review03 --db-port 13326 --web-port 13000 --expect big
# 浏览器 / 性能 / B10 / 备份 / 恢复 / M07 / 证据与清单
node src/qa_browser.mjs --web-port 13000 --run-id review03 --expect big --out evidence/M09 --clean
python src/perf_probe.py --db-port 13326 --run-id review03 --fixture big --out <home>/evidence/M10/perf.json
python src/qa_b10_empty_filter.py --run-id review03 --web-port 13000
./scripts/backup.ps1 -RunId review03
./scripts/stop.ps1 -RunId review03
./scripts/restore.ps1 -From review03 -To restore01 -DbPort 13327 -WebPort 13001 -VerifyExpect big -WriteRepoEvidence
./scripts/qa-m07-rollback.ps1 -RunId m07 -DbPort 13329 -WebPort 13003 -Json
python -m src.collect_evidence --run-id review03 --restore-run restore01
./scripts/make-manifest.ps1 -RunId review03
```

- 每轮必须使用干净 `RunId` 与独立 `<home>`（或按 runbook 清理后重建）；不得复用旧 datadir；`qa_fixture_matrix.py` 会清空 `ops_dw`，只能在演练实例运行。
- 最小复验门禁（供独立验收者参考）：离线单测；`review03` 主链导入与 validate；verify-permissions + access；qa_browser 全量；B10；perf；备份与恢复（含 `-WriteRepoEvidence` 双向）；M07 终轮（中断/回滚/v4/矩阵）；`collect_evidence` + `make-manifest`；全仓路径/凭据扫描；`SHA256SUMS.txt` 校验。

## 9. 第二轮验收整改（R2）

### 9.1 第二轮独立验收报告与问题清单

- 报告：`独立验收报告/20261228-211550/`（总报告、需求追踪、问题清单与整改计划）。
- 问题分级：P0=0、P1=0、P2=0、P3=5；DEF-01..DEF-10 均保持关闭（R2 未回退）；RISK-01..03 部分关闭，R2 对 NEW-01/NEW-02/CARRY-01..03 逐项整改。
- 本轮不重开 DEF 清单；若 R2 复验发现回归，按新问题登记并在此追加。

### 9.2 NEW-01 依赖路径、版本锁与完整性清单

- 依赖安装路径统一为 `config/requirements.txt`（`docs/uat.md` 等处原根目录 requirements 文件引用已由 lead 修正，`tests/test_r2_fixes.py` 以正则 `(?<!config/)requirements\.txt` 扫描 `README.md`、`REVIEW.md`、`weekly-review.md`、`docs/*.md`，防止回退）。
- `versions.lock`：`node.minimum_for_qa=">= 22"`、`verified_on=["v24.21.0","v22.19.0"]`；本机 v24.21.0 与验收人 v22.19.0 均可运行（仅内置 `fetch`/WebSocket，无 npm 包）。
- `scripts/make-manifest.ps1`：顶层清单纳入 `LICENSE`、`.gitattributes`、`.gitignore`；R2 收尾生成 `SHA256SUMS.txt`（`331` 行）与 `evidence/manifest/manifest.json`（`331` 项）。
- 复验：`tests/test_r2_fixes.py` 的 `R2New01PathsAndLockTest`；`make-manifest` 产物检查；`evidence/tests/requirements-hash-install.txt`、`autocrlf-clone.txt`。

### 9.3 NEW-02 看板可读性与 F7 文案

- 布局（`config/cards.json`）：
  - 主管周报：K1 `(0,0) 8×4`、K2 `(0,8) 8×4`、K3 `(0,16) 8×4`、K4 `(4,0) 8×4`、K5 `(4,8) 8×4`、K6 `(4,16) 8×4`、K7 `(8,0) 12×4`、K8 `(8,12) 12×4`、T1 `(12,0) 12×7`、T2 `(12,12) 12×7`、S1 `(19,0) 24×8`、V1 `(27,0) 24×4`。
  - 跟进清单：F0 `(0,0) 24×4`、V1 `(4,0) 24×4`、F1 `(8,0) 24×7`、F2 `(15,0) 24×8`、F3 `(23,0) 24×7`、F4 `(30,0) 24×7`、F5 `(37,0) 24×6`、F6 `(43,0) 24×5`、F7 `(48,0) 24×6`。
- K6 加宽后 1366 宽不再截断「暂无到期样本」；F0 改 24×4 后消除右侧多余竖滚动条并使「重开次数」完整显示；F7 加宽后 1366 宽溢出 23 px → 精简两列显示名为「时间」「目标数据截至」（数据列名/API 不变，值仍北京时间），`scrollWidth=clientWidth=946`。
- F7 首发：`sql/views/002_followup_views.sql` 与 `sql/cards/F7_publish_log.sql` 对 `from_version IS NULL` 的 PUBLISH 显示「PUBLISH 初始发布 -> v1」（原先显示 `v-`）。
- 复验：`tests/test_r2_fixes.py` 的 `R2New02LayoutAndF7Test`；R2 布局 110/110（`evidence/M09/browser-qa.json`；阶段 3 单页标定 `def05cal2` 247/247 仅归档对照）；全量 M09 `846/846` 项的 `fit_health`/`layout_health`（`evidence/M09/browser-qa.json`）。

### 9.4 CARRY-01 静默异常清理、回归测试与不拆大文件

- 静默 `except: pass` 清零：`src/` 内审计 12 处 + 额外 17 处，共 **29 处** 改为显式告警/记录（`except_pass=0`）；`tests/test_r2_fixes.py` 的 `R2Carry01CleanupTest` 以静态扫描防止回退，并验证显式 warning 字符串与 `extract_json` 行为。
- 回归测试：`tests/test_r2_fixes.py` 共 9 项（NEW-01 3、NEW-02 4、CARRY-01 2），总离线用例 153；`package` 层次与 `tests/test_unit_core.py`、`test_offline_generate.py`、`test_rules_load.py`、`test_remediation.py` 并列由 `unittest discover` 自动发现。
- **不拆大文件的理由**：`src/generate.py`（约 5.8k 行）、`src/runtime.py`（约 4.5k 行）、`src/qa_m07_rollback.py`（约 2.9k 行）是本项目“从零可复现 + 证据可复算”的单文件验收资产，与 `REVIEW.md`/`docs/runbook.md` 的逐步命令一一对应；R2 时点已进入最终复验，拆分收益低、回归面大（会触动导入/恢复/演练全部路径），故只做定向修复、静默异常清理与回归测试；后续演进可按模块边界拆分并保留现有命令兼容层。

### 9.5 CARRY-03 多主题提交拆分与冻结分支

- 提交按主题拆分，互不混杂（顺序：docs → fix → evidence；哈希见 `git log` 与交付说明）：
  1. `docs: align documentation with R2 remediation`（README/REVIEW/weekly-review/docs/*）→ 提交 1（docs）；
  2. `fix: R2 remediations (NEW-01, NEW-02, CARRY-01)`（config/cards.json、src/*、sql/*、scripts/*、tests/*、versions.lock）→ 提交 2（fix）；
  3. `evidence: R2 verification records and integrity manifest`（evidence/*、SHA256SUMS.txt）→ 提交 3（evidence；哈希见 `git log` 与交付说明）。
- **冻结分支建议**：最终复验通过后打标签/切冻结分支（如 `acceptance-r2`），冻结期间只允许证据与清单补录、不改代码与配置；后续优化在独立分支进行，避免复验期间并发收尾（第二轮验收报告曾指出 R1 验收期并发收尾的问题）。
- **面试讲解要点**：不要只展示最终数字，要能讲清“每项整改对应哪个观察现象、如何用测试/布局断言防止回归、如何在复验前冻结代码与证据”；提交边界即复验边界。

### 9.6 CARRY-02 客观限制（不夸大）

- 校验边界：MySQL `.asc` 已下载但本机无 gpg 未验签；Metabase 官方无独立校验文件；JDK 仅与 Adoptium 资产摘要一致未做 PGP；PyPI wheel 哈希由 `pip download` 本地计算并与 PyPI JSON API 交叉核对，属于完整性校验而非发布者签名。
- 进程边界：Windows 上 Metabase 优雅停止不可用，`taskkill /F` 是实际手段；`CREATE_BREAKAWAY_FROM_JOB` 为尽力而为，受限时记录 fallback，不宣称跨容器/任务对象可靠存活。
- 权限边界：OSS 0.66 无 `blocked` 高级权限，viewer 折中为 `view-data=unrestricted + create-queries=no`；S1 单元格跳转不生效。
- 性能边界：数字采自共享开发机合成 `big` 数据，不能外推生产规模；Q1 latest 残余为 81 桶物化。
- 上述边界均写入 `docs/third-party.md` §7、`docs/runtime.md` §12、`docs/runbook.md` §12 与 `docs/scope.md`，不因 R2 而改写成“全部已解决”。

### 9.7 R2 终版数据与回填映射（已回填）

| 数据项 | 含义 | 来源/回填位置 |
|---|---|---|
| docs / fix / evidence 三主题提交（哈希见 `git log` 与交付说明） | R2 三次提交哈希 | `git log`（文档 / 代码与配置 / 证据与清单） |
| `10.380` | R2 离线单测耗时 | `evidence/tests/offline-unittest.txt` |
| `153`、`13.885` | `autocrlf=true` 新 clone 用例数与耗时 | `evidence/tests/autocrlf-clone.txt` |
| `23 PASS / 0 FAIL / 1 WARN / 5 INFO` | `review03` 预检汇总（PASS/FAIL/WARN/INFO） | `evidence/M01/preflight.*` |
| `34/34` | B10 检查数 | `evidence/M05/m05-b10-filter-empty.json` |
| `846/846`、`50` | M09 R2 检查数、截图数 | `evidence/M09/browser-qa.json`、`screenshots/` |
| `true`、`1403/1403`、`662.17`、`8` | M07 `attempt16` 结果 | `evidence/M07/m07-summary.json` |
| `663.41`、`28.17`、`106.37`、`1876.4`、`2.83` | R2 性能中位数/旧基线/加速比 | `evidence/M10/perf.json`、`perf.md` |
| `20261229T031433Z`、`6.38` | R2 备份 ID 与耗时 | `evidence/M10/backup-*.json` |
| `168.32`、`verify_permissions` 126/0 | R2 恢复总耗时、`restore01` 权限复验 | `evidence/restore-restore01.json`、`evidence/M10/` |
| `389/389`、`23` | 恢复后精简 UI 检查数、截图数 | `evidence/M10/restore-ui/browser-qa.json`、`screenshots/` |
| `201`、`2026-12-29T03:58:51Z` | R2 `INDEX.json` 文件数与生成时间 | `evidence/INDEX.json` |
| `331`、`331` | `SHA256SUMS.txt` 行数、manifest 项数 | 仓库根 `SHA256SUMS.txt`、`evidence/manifest/manifest.json` |
| `PASS 10 / FAIL 0 / BLOCKED 0 / NOT_RUN 0` | R2 UAT 最终结论（PASS/FAIL/BLOCKED/NOT_RUN 计数） | `docs/uat.md` §8.2 与本节 |

- **回填规则**：R2 收尾已执行 `collect_evidence` 与 `make-manifest` 并按上表回填；全仓已无未回填的 R2 模板标记；R2 数字均来自实测证据。
- **最终证据状态**：R2 全部实测证据已完成采集并入仓（`evidence/M10/perf.json` 为 `review03` 实测中位 663.41 / 28.17 / 106.37 ms，旧 12 列基线 1876.4 / 1859.8 ms；`evidence/M09/`、`evidence/M07/`、`evidence/M01..M08` 均已汇总至 `evidence/INDEX.json` 共 201 文件，`SHA256SUMS.txt` 与 `evidence/manifest/manifest.json` 共 331 项一致）。
