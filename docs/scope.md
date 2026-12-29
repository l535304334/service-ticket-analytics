# 范围与验收边界（Scope）

> 本文定义 **service-ops-bi** 首版“做什么、给谁用、做到什么算验收通过、明确不做什么”。
> 文中所有数字与结论为目标/口径或实测项。**当前轮次 R2（2026-12-28/29，集合 `review03`）**：第二轮独立验收整改（NEW-01/NEW-02/CARRY-01..03）已落地：requirements 路径统一 `config/requirements.txt`、`versions.lock` Node ≥22 双版本备注、`make-manifest` 纳入 `LICENSE`/`.gitattributes`/`.gitignore`；看板布局重排（主管周报 K1–K6 8×4、K7/K8 12×4、T1/T2 12×7、S1 19,0 24×8、V1 27,0 24×4；跟进清单 F0 0,0 24×4、V1 4,0、F1 8,0、F2 15,0、F3 23,0、F4 30,0、F5 37,0、F6 43,0、F7 48,0）、F7 列显示名精简为「时间」「目标数据截至」且初始发布行显示 `PUBLISH 初始发布 -> v1`；`src` 29 处静默 `except: pass` 清零并新增 `tests/test_r2_fixes.py`（9 项）；不拆 `generate.py`/`runtime.py`/`qa_m07_rollback.py`（交付冻结、审计/回归成本、行为等价优先）；客观限制与三主题提交（docs / fix / evidence）+ 冻结分支写入 `REVIEW.md` §9。**R2 已实测（`review03` 13326/13000，`big` v3；看板 ID 主管周报 8、跟进清单 9、集合 5，按名称发现）**：预检 23 PASS/0 FAIL/1 WARN（共享机内存 1025MB/16078MB 偏紧，不阻断）/5 INFO；离线 unittest 153 项 OK（10.380 s；精确 `10.380` s）；`m03-m06` 行为通过（duplicate/conflict/bad-mixed；v3 指针不变、`ticket_event` 29826、`weekly_ticket` 47241、`snapshot_log` 3；`validate` review03 big 1175/0，R1 归档 376/394/1060→1175 仅对照）；`verify_metabase --expect big` 291/291；`verify_permissions` 126/0、`--access-only` 110/110；B10 34/34；M09 `review03` 846/846、50 图（非白 50/50、布局 110/110、K6 不截断 10/10、F0 适配 10/10、F7 适配通过）。**R2 终版数据**：M07 终轮 attempt16（`1403/1403`/`662.17` s）、性能（`663.41`/`28.17`/`106.37` ms）、备份（`20261229T031433Z`/`6.38` s）、恢复（`168.32` s、`verify_permissions` 126/0、`389/389`、`23` 图）、证据与清单（`201`、`2026-12-29T03:58:51Z`、`331`、`331`）、提交（docs 主题提交（哈希见 `git log` 与交付说明）/fix 主题提交（哈希见 `git log` 与交付说明）/evidence 主题提交（哈希见 `git log` 与交付说明））。历史轮次（整改前 `review01`、R1 `review02`/`ce31b40`）归档于 `REVIEW.md` §0.2 与 git 历史，不再作为当前结论；独立验收由验收人另行复现。
> 口径细节见 [metrics.md](metrics.md)，事件规则见 [state-machine.md](state-machine.md)，操作步骤见 [runbook.md](runbook.md)。
> **文档状态（R2 文档整改，2026-12-28/29，已对齐当前实现与 R2 证据口径）**：三库统一 `utf8mb4_unicode_ci`；`sql/migrations/{001_schema,002_snapshot_log,003_snapshot_batch}.sql`、`ops_report` 10 个报表视图（全部 `SQL SECURITY DEFINER`，DEFINER=`ops_view_owner`）、`ops_dw` 5 个质量视图、20 张卡片 SQL（`sql/cards/`）、`config/cards.json`、`scripts/*.ps1` 均已落地；发布记录由 `snapshot_log` 承载，版本成员由 `snapshot_batch` 承载，`rollback.ps1` 已实现。**R2 实现要点**：回滚后增量导入以目标版本批次集合为基；`ops_view_owner` 无 `ops_dw.*` 通配、仅授 10 表白名单 SELECT；`S1_conservation.sql` 用 V10（单 `base` 聚合 + 周条件下推）并精简为 10 列；`setup-metabase.ps1`/`verify-permissions.ps1`/`restore.ps1` 默认只写 `<home>`、显式 `-WriteRepoEvidence` 才写仓库；`qa_browser` 普通截图 `fromSurface` 并加主区非白断言与 K6/F0/F7 适配断言；看板布局重排与列精简（S1 10 列、F1/F2/F3/F5/F6 各 9 列、F4 7 列，去团队列、以站点为主维度；F2/F5 省列交叉查看、F5 省周初状态；目标 1366×768 免横向滚动；团队筛选仍生效）；F7 列显示名精简与初始发布文案同步。历史归档结果仅作追溯；当前结论以 `REVIEW.md` §0.1、`docs/uat.md` §5.2/§8.2 与 `evidence/` 终版为准（R2 数字均已回填）；`review01`/`review02`/`restore01`/`m07` 为历史轮次实例，`review03` 在 R2 收尾后停止。

## 1. 项目定位与交付物

面向软件服务商上线支持团队的**周度运营分析与跟进**演示项目：

- **平台能力（原版 Metabase OSS v0.66.3）**：数据源连接、集合与角色权限、SQL 卡片、看板、筛选器、图表渲染、只读查看。
- **自行实现部分**：合成数据生成与校验、CSV 导入器与质量门禁、工单事件状态机、周快照与版本发布/回滚、MySQL 迁移与报表视图、报表/卡片 SQL、看板配置脚本、备份恢复脚本、用户验收与证据。
- **不修改 Metabase 源码**，不依赖商业版功能；Metabase 以 AGPL-3.0 原版 JAR 运行。
- **运行边界**：首版只在 Windows 本机 `127.0.0.1` 运行，与主机上其它项目分时共用；使用独立 JDK 25、独立 MySQL 8.4 实例和专用数据目录，不替换系统 Java、不升级在用 MySQL、不复用旧数据目录。

交付物与位置（以仓库实际落地为准，缺失项以 `README.md` 与 `REVIEW.md` 的登记为准）：

| 交付物 | 典型位置 | 说明 |
|---|---|---|
| 运行与启停脚本 | `scripts/preflight.ps1`、`start.ps1`、`stop.ps1` | 校验实例归属、启停、健康检查；参数以 `README.md` 为准 |
| 导入与质量脚本 | `scripts/import.ps1`、`src/load.py`、`src/validate.py`、`sql/quality` | 整批原子导入、拒绝原因、候选版本与发布 |
| 数据与金标准 | `src/generate.py`、`fixtures/golden`、`fixtures/late`、`fixtures/pending` 等 | 固定种子与时间基准；A～F 人工可核对 |
| 迁移与报表 SQL | `sql/migrations`、`sql/views`、`sql/cards` | 三库结构、视图、卡片查询 |
| 看板配置与权限 | `scripts/setup-metabase.ps1`、`verify-permissions.ps1` | 集合、角色、数据源、卡片、两张看板 |
| 备份恢复与回滚 | `scripts/backup.ps1`、`restore.ps1`、`rollback.ps1`、`make-manifest.ps1` | 三库一致性备份、新实例恢复、版本指针回滚 |
| 文档与证据 | `docs/`、`weekly-review.md`、`evidence/`、`versions.lock` | 口径、运行、验收、脱敏证据；`REVIEW.md` 由 lead 维护 |

## 2. 使用者、职责与权限

### 2.1 业务使用者

| 角色 | 典型人员 | 典型任务 | 明确不做 |
|---|---|---|---|
| 值班主管 / 周会负责人 | 服务主管、项目助理 | 周会打开“主管周报”看本周数字与八周趋势；打开“跟进清单”定位超时未响应与积压工单；依据 `weekly-review.md` 决定优先处理哪几张单、责任人与下周复查指标 | 不直接改数据库、不改连接与权限；不依据合成数据推断真实团队绩效 |
| 分析维护者 | 运营分析/实施人员 | 在“运营验收”集合内修改卡片 SQL、图表、字段格式、看板布局与筛选映射；可在分析源（`ops_report` 只读视图）上运行 native SQL 做核对 | 不能修改管理员账号、站点设置、数据库连接与权限；不能读 `ops_dw` 底表/写库；不能访问未授权集合 |
| 只读查看者 | 一线支持、服务台、旁听周会人员 | 只读查看“运营验收”集合与两张看板、按周/站点/团队筛选（保存在集合内的卡片可正常执行） | 不能新建/修改卡片与看板、不能用 SQL 自助/临时查询（native 403、query-builder 400/403）、不能管理连接，不能访问 `ops_dw` 底表或写任何库 |
| 数据维护员（实施/运维） | 项目交付人员 | 执行 preflight/start/stop/import/backup/restore/rollback，处理坏批次、核对版本与发布记录 | 不直接用管理员连接给分析看板供数，不手改应用库元数据 |
| 管理员 | 项目负责人 | 安装、迁移、初始化 Metabase、创建角色与数据源、执行恢复与权限核验 | 不作为看板数据源；日常导入不使用管理员账号 |
| 独立验收/审阅者 | 未参与开发者 | 复跑 M01～M10、核查证据、复算 A～F、检查中断与恢复 | 不修改交付源码与已有证据（详见独立验收指令） |

### 2.2 数据库账号与最小权限

| 账号 | 授权范围 | 不能做 | 验收动作 |
|---|---|---|---|
| `mb_runtime` | 仅 `mb_app`（Metabase 应用库）所需建表、迁移与读写 | 不能读 `ops_dw` / `ops_report` | 启动时完成 Metabase 迁移；越权查询被拒 |
| `ops_migrate` | `ops_dw`、`ops_report` 全部对象（`ALL ... WITH GRANT OPTION`）与 `SET_ANY_DEFINER ON *.*`，用于迁移、定义视图（`DEFINER=ops_view_owner`）与授权 | 日常运行不使用；不写业务数据；无 `mb_app` 权限 | 版本表与脚本摘要一致；视图 DEFINER 正确 |
| `ops_loader` | `ops_dw` 必需表的读写；无 DDL | 不能建/删/改表结构、不能访问 `mb_app`、不能写 `ops_report` | 导入成功；DDL 与越库访问被拒 |
| `bi_reader` | 仅 `ops_report` 的 10 个报表视图逐个 `GRANT SELECT`（无库级权限、无其它权限） | 不能读 `ops_dw` 原始表与质量视图、不能写报表库 | 看板查询成功；读原始表、写库被拒 |
| `ops_view_owner`（定义者） | **无 `ops_dw.*` 通配**；仅按表 `SELECT` 白名单 10 表：`dim_site`、`dim_team`、`import_batch`、`ticket_event`、`snapshot_version`、`published_snapshot`、`weekly_period`、`weekly_ticket`、`snapshot_log`、`snapshot_batch`；另保留对 10 个 `ops_report` 视图的 `SELECT`（嵌套 definer 视图所需）；视图 `SQL SECURITY DEFINER` | 不用于登录/日常操作；不能读 `raw_event`、`reject_row`、`schema_migration` 与 `q_*` 质量视图 | `SHOW GRANTS`、白名单矩阵与负向用例核对；恢复时先重建再导入 |

Metabase 侧权限模型要点（`scripts/setup-metabase.ps1` 与 `src/setup_access.py` 固化；实际行为以 `verify-permissions.ps1` 与 M08 的 `evidence/` 记录为准）：

- 管理员：全部管理能力。
- 分析维护者：经“运营验收”集合的**写权限**修改卡片/看板；可在分析源上运行 native SQL（仅能看到分析源视图）；不能改管理员、连接设置与全局权限。
- 只读查看者：仅“运营验收”集合只读；无 SQL 自助/临时查询；不能改卡片/看板/连接；不能读底表。Metabase 0.66 OSS 下只读组对分析源配置为 `view-data=unrestricted` + `create-queries=no`（已实测：`legacy-no-self-service` 连已保存卡片也会 403；`create-queries=no` 下已保存卡片可执行、adhoc 被拒），且 `GET /api/database` 不返回数据库元数据。
- **默认 All Users 组与自定义组叠加，实际权限取并集**。因此不能只靠“从某个自定义组移除”来收紧权限，必须在 All Users 与所有所属组上同时确认无额外授予，并用独立浏览器会话验证。
- 分析数据源 `ops_report` 使用 `bi_reader`，**不使用管理员连接**；看板只读 `ops_report` 视图，不直连 `ops_dw`。
- 本版**不开通按客户分行的行级隔离**；如需隔离，只能在数据库视图中排除敏感列或拆分视图（首版数据本身不含客户资料）。

## 3. 业务周界

### 3.1 时间周界

- 业务周：**北京时间（Asia/Shanghai, UTC+08:00）周一 00:00 至下周一 00:00，左闭右开** `[周一 00:00, 下周一 00:00)`。
- 例：周 `2026-06-01` 的区间为 `2026-06-01 00:00:00 +08:00`（含）至 `2026-06-08 00:00:00 +08:00`（不含），对应 UTC `2026-05-31 16:00:00`（含）至 `2026-06-07 16:00:00`（不含）。
- 事件按**发生时间 `occurred_at`** 归属周，而不是接收时间 `ingested_at`；数据库存 UTC `DATETIME(6)`，展示时转换为北京时间，**只转换一次**。
- 周快照只处理 `occurred_at < 周末边界`（UTC 比较）的事件；恰在周末边界发生的事件属于下一周（如 F 在 `06-08 00:00` 创建，只进下一周）。
- 迟到数据按接收批次发布新快照版本，允许修订历史周；旧版本保留。发布时刻与快照发布时间只用于“数据截至/版本”标识，不改变业务归属。

### 3.2 组织与数据周界

- 组织：**单一服务团队**（周会使用），覆盖 **3 个虚构站点**与多个团队/小组维度；看板支持“站点”“团队”两个筛选，默认“全部”。
- 数据格式：UTF-8 CSV，列为 `source,event_id,ticket_id,site,team,priority,event_type,occurred_at,ingested_at`；文件名不参与业务去重；无正文、姓名、联系方式或客户资料。
- 事件类型：`CREATE`（创建）、`REPLY`（人工回复）、`RESOLVE`（解决）、`REOPEN`（重开）；`priority` 仅 `P1`/`P2`。
- 工单身份：`(source, ticket_id)`；**跨来源同号独立**。事件物理唯一键：`(batch_id, source, event_id)`（允许回滚后重导旧事件跨批保留作审计）；同一发布版本内 `(source, event_id)` 唯一由导入计划保证。
- 属性：`site`、`team`、`priority` 由创建事件确定，首版禁止中途变更。
- 时效目标：P1 首次人工响应 60 分钟、P2 240 分钟；达标条件为“首次响应时间 ≤ 到期时间”（恰好等于达标）。
- 规模目标：首版合成数据覆盖 **8 个完整周**、**至少 1 万张不同工单**、**3 个站点**；固定随机种子与时间基准，记录摘要。
- 样本夹具：`golden`（A～F 人工对账周 `2026-06-01`）、`late`（补录 D 的回复并重放）、`pending`（周 `2025-12-01` 仅 2 张 P2 待定工单）、`edge`（跨周/边界/部分周）、`big`（万单容量）及 `scenarios/` 下 `pending_only`、`conflict`、`bad_mixed`、`custom_week`、`boundary`；无数据周可直接选择无快照的周（看板显示空态/零值）。口径见 [fixtures.md](fixtures.md) 与 `fixtures/README.md`。

### 3.3 状态与版本周界

- 工单聚合状态仅 `OPEN`（开放）与 `RESOLVED`（已解决）；`CREATE` 进入开放，`OPEN→RESOLVE→RESOLVED`，`RESOLVED→REOPEN→OPEN`；`REPLY` 不改变状态。
- 首次响应 = 最早的一条合法 `REPLY`；**重开不重置首响**；仅解决不代表已人工回复。
- 每个发布版本 `weekly_ticket` 按 `(snapshot_version, week, source, ticket_id)` 保留一行；`published_snapshot` 指向当前发布版本；`snapshot_log`（`002_snapshot_log.sql`）记录 `PUBLISH` / `ROLLBACK`（`from_version`、`to_version`、`actor`、`reason`、`batch_id`、`created_at_utc`）；`snapshot_batch`（`003_snapshot_batch.sql`）记录版本由哪些导入批次组成：发布 vN 时继承父版本批次集合并加入本批，回滚不改 `snapshot_batch`。`snapshot_version.status` 仅 `published`/`superseded`；回滚把目标旧版本置 `published`、原当前版本置 `superseded`，`published_at_utc` 更新为回滚时刻，旧版本原始 PUBLISH 时刻保留在 `snapshot_log`。
- 报表视图默认只展示**当前发布版本**（`ops_report` 10 个视图均按 `published_snapshot` 过滤；`v_ticket_timeline`/`v_event_detail` 通过 `JOIN snapshot_batch` 取当前版本批次集合的事件并限定 `occurred_at<=cutoff`）；旧版本可经 `v_snapshot_log` 发布记录、`ops_dw.q_*` 运维对账（不授 `bi_reader`）或 `rollback.ps1` 切回查看；回滚只切换指针与状态，不删除事件、不改 `snapshot_batch`、不重写历史 `weekly_ticket`。**回滚后再导入**：以当前指针版本的 `snapshot_batch` 批次集合为基生成新版本（版本号 = 当前最大版本 + 1），被回滚批次事件不参与、不复活。

## 4. 要回答的验收问题

| 编号 | 主管/验收者的问题 | 回答载体 | 验收项 |
|---|---|---|---|
| Q1 | 本周新增、期初、解决、重开、期末各多少？是否满足守恒？ | 主管周报 KPI 与守恒校验表 | M02、M04、M10 |
| Q2 | 本周首响达标率是多少？分子分母是什么？有没有“待定”与“暂无到期样本”？ | 主管周报 KPI、八周趋势、空态 | M02、M04、M05 |
| Q3 | 哪些单超时未响应？应先处理哪几张？责任人是谁？ | 跟进清单“超时未响应清单” + `weekly-review.md` | M02、M04、M09 |
| Q4 | 一个工单经历创建、回复、解决、重开时，状态与首响如何变化？非法转换如何处理？ | 状态图与验收记录 | M06 |
| Q5 | 为什么补录一条旧周回复后，达标率变了、积压却没变？旧版本还能否追溯？ | 版本对比、发布记录、回滚脚本 | M03、M04、M07 |
| Q6 | 重复文件、换文件名、同键异内容、整批含坏行时，会不会半批发布或改写旧数据？ | 导入计数、拒绝行、批次与版本记录 | M03、M06、M07 |
| Q7 | 查看者、维护者、管理员各自能做什么？能否防止越权读底表或写库？ | 权限矩阵、独立会话实测 | M08 |
| Q8 | 换一台干净实例恢复后，看板是否仍读恢复库而不是旧库？数据与权限是否一致？ | 恢复演练记录与对账 | M10 |
| Q9 | 在 1366×768 与 1920×1080 下筛选周/站点/团队，数字是否一致、是否可读？ | 浏览器实测证据 | M09 |
| Q10 | 屏幕上的数字能否追到具体工单、原始事件、批次与版本？ | 跟进清单、明细视图、批次/版本记录 | M02、M03、M04、M07 |

## 5. 范围内（首版交付）

1. **环境与部署**：预检、独立 MySQL 8.4 实例与三库、独立 JDK 25 运行 Metabase OSS JAR、回环绑定、健康检查、启停与归属校验；运行数据、日志、备份、密钥全部位于仓库外受保护目录 `%LOCALAPPDATA%\ServiceOpsBI`（具体子目录以 `README.md` 为准）。
2. **数据接入**：合成数据生成器、校验器、导入器、质量规则、坏批次与拒绝原因、原子发布、候选版本、重放幂等、中断恢复、回滚后再导入的版本成员隔离（`snapshot_batch`）；外部 CSV（`-CsvPath`）按外部数据对账（不套官方夹具 expected）。
3. **指标与版本**：`weekly_ticket` 周快照、`published_snapshot` 指针、`snapshot_log`、守恒校验、首响/待定/超时未响应/积压龄口径、迟到数据全量重算与旧版保留、回滚。
4. **两张看板**：主管周报、跟进清单；周/站点/团队筛选联动、空态、版本与数据截至展示、明细可追溯、只读与维护者权限。
5. **行动交付**：`weekly-review.md` 周报模板与 2026-06-01 周示例（含补录后对比）、优先工单、责任角色、下周复查指标。
6. **运维与恢复**：备份（三库一致性逻辑备份）、新实例恢复、重新绑定数据源、权限与版本核对、回滚、清理与故障排查。
7. **文档与证据**：`docs/` 下范围、口径、状态机、看板、运行、面试笔记、第三方；`docs/uat.md` 验收表；`evidence/` 脱敏证据；`versions.lock`、`LICENSE`（MIT，service-ops-bi contributors，2026）、`.gitattributes`（文本文件 LF 规则）、`config/requirements.txt`（固定版本+hash）；`README.md`、`REVIEW.md`（由 lead 维护）。证据入仓默认不写仓库，需显式 `-WriteRepoEvidence` 并由 `python -m src.collect_evidence` 统一收集。

## 6. 范围外（明确不做）

| 类别 | 不做内容 | 原因/边界 |
|---|---|---|
| 真实数据 | 不接入真实客服/工单系统；不使用真实客户、员工或公司数据；不导入真实资料 | 首版只用合成夹具与固定种子数据 |
| 身份与隔离 | 不做企业 SSO/LDAP、按客户分行的行级隔离、多租户 SaaS、对外公网注册 | 原版 OSS 能力与本机演示范围有限；只做集合/角色/视图层权限 |
| 通知与自动化 | 不自动外发邮件/IM/短信，不做自动回复、自动升级、AI 模型或智能摘要 | 计划明确排除；周报由主管人工使用 |
| 部署与发布 | 不部署到公网/云、不做 Docker、不注册系统服务、不替换系统 Java、不升级在用 MySQL、不复用旧数据目录、不推 GitHub | 仅本机 `127.0.0.1`；仓库只存源码/夹具/SQL/文档/脱敏证据 |
| 商业版功能 | 不使用付费导出、订阅邮件、高级嵌入、审计/沙箱等商业版能力 | 只用原版 OSS 功能 |
| 并发与规模 | 不做多写入器并发导入、实时流式/秒级 SLA、跨区域高可用、分库分表、毫秒级性能承诺 | 首版单写入器、批处理、万单级 |
| 指标外推 | 不依据合成数据推断真实团队绩效、客户满意度或效率提升；简历/演示不得宣称真实客户上线 | 合成数据仅验证流程与口径 |
| 变更管理 | 不做工单属性（站点/团队/优先级）中途变更、工单合并/转派/删除、SLA 日历/节假日/暂停计时 | 首版自然时间计时，属性由创建事件固定 |
| 其他 | 不提供法律/财务意义上的审计合规保证；不承诺旧周“待定”在后续周自动回写（见 metrics.md 边界） | 口径以周快照与发布版本为准 |

## 7. 验收与完成定义

### 7.1 验收项映射（M01～M10）

| 编号 | 验收主题 | 预期要点（摘要） | 主要证据 | 验收表 |
|---|---|---|---|---|
| M01 | 新环境启动、重启 | 回环监听、健康响应、账户与卡片仍在 | 启动/健康/进程/端口记录、重启前后截图 | `docs/uat.md` |
| M02 | 导入 A～F（golden） | CSV、SQL、两张看板与人工答案一致：新增 4、期初 1、解决 2、重开 1、期末 4（A,C,D,E）、首响 1/3=33.33%、待定 1、超时未响应 A,D | 导入计数、查询结果、看板截图、人工复算 | `docs/uat.md`、`weekly-review.md` |
| M03 | 重复文件、换文件名、同键异内容 | 前两者无新增；冲突批整批拒绝；旧版本稳定 | 导入计数、拒绝原因、版本指针 | `docs/uat.md` |
| M04 | 乱序补录 D 并重放；回滚后增量导入 | 新版本首响 2/3=66.67%、超时清单仅 A、积压仍 4；重放不再发布；回滚后再导入不复活被回滚事件 | `evidence/M02/`（`import-*.json`、`validate-big.json`，v1→v2；late 394/0 为控制台过程记录，入仓佐证见 `evidence/M07/m07-validate-late.json` 409/0 与 `evidence/qa/fixture-matrix.json` standalone 394/0）、`evidence/M09/`（`review03` 06-01 周 `2/3 = 66.67%`、F1 仅 `helpdesk:A`、F2 4 行）；M07 回滚验证（终轮 attempt16）：回滚 3→2、2→1 后旧版数字/清单恢复，`snapshot_log` 6 行，v4=golden+EXTRA-1=12 事件/7 工单/3 周、06-01 保持 `1/3 = 33.33%`、不复活 D、06-08 期初4/新增2/解决0/重开0/期末6/首响 `0/1 = 0.00%`/待定1（EXTRA-1）/超时4（A,D,E,F）（`1403/1403`/`662.17` s，`evidence/M07/`）；`restore01` 恢复后复验见 `docs/runbook.md` §8.2.2 与 `evidence/M10/` | `docs/uat.md`、`weekly-review.md` |
| M05 | 只有待定、无数据、跨周边界 | 零分母显示“暂无到期样本”不显示 100%；F 不进本周；空态/零值 | 夹具矩阵 13 组（R2 终轮以 `evidence/qa/fixture-matrix.json` 为准；R1 归档各组 golden 376、golden_late 394、duplicate_reimport 387、pending_only 146、boundary 256、custom_week 261、conflict_after_golden 401、conflict_standalone、bad_mixed_empty 88、pending 146、edge 263、big_standalone 1024、golden_late_big 1060）；`pending_only`/`pending` 2025-12-01 新增 2/待定 2/超时 0/暂无到期样本；`edge` 09-07 `3/5 = 60.00%`；M09 `review03` 两视口空态/零分母（07-20 显示“暂无到期样本”、03-04 空态）；`pending` 周以矩阵与 07-20 界面/03-04 空态等价覆盖（未单独截图）；B10 空态筛选 `review03` 34/34（`evidence/M05/m05-b10-filter-empty.json`） | `docs/uat.md` |
| M06 | 未创建先解决、错误时区、缺字段 | 拒绝行号与原因准确，合法同行未发布 | `evidence/M06/m06-bad-mixed-rejected.json`（batch 7：input 18/new 0/rej 9/blk 9、0 行入库、指针保持 v3、物理 CSV 行号含 r0 `BATCH_REJECTED`）；`evidence/M03/`（batch 4–5 duplicate 11/11、batch 6 conflict in3/new0/rej2/blk1）；退出码口径：业务拒绝 0、运行/参数错误 1、注入中断 3 | `docs/uat.md` |
| M07 | 候选生成后、切换前中断；回滚链与回滚后再导入 | 用户仍见旧版；重跑仅发布一次；回滚后增量导入基于目标版本批次集合 | `m07`（13329/13003，**R2 终轮 attempt16**；`evidence/M07/m07-summary.json`：`1403/1403`、`662.17` s、偏差 `8`；前序调试轮次为调试/前轮记录，归档 `<home>/logs/qa-m07/attemptN/`，不改产品语义）：`-CrashStage started` 遗留 started 批被下一次导入恢复为 rejected/`INTERRUPTED_BEFORE_COMMIT` + `reject_row row_no=0`、backup 拒绝、重跑仅发布 v1 一次；`before_commit` 持锁期间旧指针/旧版本仍可见、崩溃后无未提交行、backup 拒绝、重跑发布 v3；回滚 3→2→1 与 `snapshot_log` 6 行 `log_id [1,2,4,5,6,7]`（#3 空号）；回滚后再导入 v4=golden+EXTRA-1=12 事件/7 工单/3 周（05-25、06-01、06-08，cutoff `2026-06-08 09:00` 北京）、06-01 33.33%、D 不复活、06-08 期初4/新增2/解决0/重开0/期末6/首响 `0/1 = 0.00%`/待定1（EXTRA-1）/超时4（A,D,E,F）；`v_followup_list` 06-08 6 行、`v_pending_list` 仅 EXTRA-1；物理 `ticket_event` 29827 行保留审计；各阶段 `validate`/`verify` 由终轮 `m07-summary.json` 与 `evidence/M07/` 记录（R1 归档 golden 391/0、late 409/0、big 1090/0、rollback 488/0 仅作对照）；矩阵 13 组；回滚后无独立 UI 截图，由 `validate`/`verify`/`v_published_status`/`snapshot_log` API 断言覆盖 | `docs/uat.md`、`evidence/M07/` |
| M08 | 查看者与维护者分别登录 | 允许项可用；修改/底表访问受限；记录实际权限；`ops_view_owner` 白名单外被拒 | `evidence/M08/` 3 文件（`setup-metabase.json`、`verify-metabase-access.json`、`verify-permissions.json`）；`verify_permissions` `review03` 126/0 `passed=true`（10 表白名单 + 10 视图 + `raw_event`/`reject_row`/`schema_migration` 负向用例）、`--access-only` 110/110；恢复流程以 `_pregrant_view_owner_for_restore` 预授 10 表修复 DEF-07 回归（`view_owner_pregrant` PASS，R2 `restore01` 复验 `verify_permissions` 126/0）；浏览器 `review03` M09 角色断言（viewer 只读/`/admin` 被拒、analyst 可编辑入口）；`preflight` `review03` PASS=23/FAIL=0/WARN=1/INFO=5 | `docs/uat.md` |
| M09 | 1366×768 与 1920×1080 筛选 | 周/站点/团队筛选数字一致、长字段可读、无关键控制台错误 | 双视口截图、控制台记录 | `docs/uat.md` |
| M10 | 万单数据与空白实例恢复 | 行数、关键聚合、配置、权限和实际看板一致 | 备份/恢复日志、对账、恢复后截图 | `docs/uat.md` |

### 7.2 完成定义（Definition of Done）

同时满足以下条件才算验收通过（最终判定由独立验收/lead 作出）：

1. 计划第 5 节 A～F 人工答案与 M02/M04 在 CSV、SQL、两张看板三处一致，且独立复算可得；M01～M10 都有可复核证据，不以截图替代数据核对。
2. 离线 unittest（无 DB，`python -m unittest discover -s tests`，R2 153 项 OK，10.380 s；精确 `10.380` s，`evidence/tests/offline-unittest.txt`）与真实 MySQL 集成测试（`src/qa_fixture_matrix.py` 13 组夹具矩阵 + `src/validate.py`）、浏览器 M08/M09（`review03` 846/846、50 图非白、布局 110 项）、权限受控测试（`scripts/verify-permissions.ps1`，126/0）、恢复验证（`backup.ps1`/`restore.ps1`，`restore01` `168.32` s、`verify_permissions` 126/0、`restore-ui` `389/389`/`23` 图）分别报告并留证；R2 结果见 `docs/uat.md` §4.1/§5.2/§8.2、`REVIEW.md` §0.1 与 `evidence/`（`201` 文件；`INDEX.json` `2026-12-29T03:58:51Z`；`SHA256SUMS.txt` `331` 行；manifest `331` 条）。历史归档（独立验收整改前与 R1）见 `REVIEW.md` §0.2。
3. 质量与可靠性：坏批次不对外可见、未出现半批发布、重放不重复发布、候选切换前中断用户仍见旧版、迟到数据可修订且旧版可追溯、守恒逐站点/团队/全体成立、零分母不显示 100%。
4. 权限与安全：三库账号最小权限与视图 DEFINER 经实测；查看者/维护者行为符合 §2；仓库无密钥、无真实数据、无备份/数据库文件；日志与截图脱敏；备份在仓库外受保护目录。
5. 交付物完整：`README.md`、`versions.lock`、迁移、导入/校验工具、固定样本、报表 SQL、卡片配置、看板截图、验收表、恢复演练、脱敏日志、SHA256 清单；`REVIEW.md` 由 lead 按 M01～M10 登记 PASS/FAIL/BLOCKED/NOT_RUN。
6. 清理与归属：结束按归属关闭本轮所有服务与连接，核对端口/进程/残留；恢复演练后原环境可只启动原实例与原 JAR 恢复。
7. 文档诚实：未执行、未验证、被阻塞的事项明确标注；第三方版本、许可与未验签限制如实说明（见 [third-party.md](third-party.md)）。

### 7.3 当前状态声明

- 本文档与配套文档已按当前仓库实现（迁移、视图、卡片 SQL、脚本、权限配置）与 R2 证据口径对齐（**R2 文档整改**）；脚本参数以 `scripts/` 实际实现和 `README.md` 为准（`setup-metabase.ps1`/`verify-permissions.ps1`/`restore.ps1` 的 `-WriteRepoEvidence` 等以 README 与脚本 `-?` 为准）。
- **R2 当前结论口径（2026-12-28/29，`review03`）**：`REVIEW.md` §0.1 登记 M01–M10 结论（`REVIEW.md` 与 `docs/uat.md` §5.2/§8.2 登记 `PASS 10 / FAIL 0 / BLOCKED 0 / NOT_RUN 0`）；R2 已实测：离线 unittest 153 项 OK（10.380 s，`10.380` s）、`m03-m06` 行为通过（指针 3 不变；`validate` review03 big 1175/0）、`verify_permissions` 126/0、`--access-only` 110/110、`verify_metabase --expect big` 291/291、B10 34/34、M09 `review03` 846/846/50 图（非白 50/50、布局 110/110）；终版数据：M07 终轮 attempt16（`1403/1403`/`662.17` s）、性能 `663.41`/`28.17`/`106.37` ms、备份 `20261229T031433Z`/`6.38` s、恢复 `168.32` s、`evidence/` `201` 文件/`INDEX.json` `2026-12-29T03:58:51Z`、`SHA256SUMS.txt` `331` 行、manifest `331`、三提交 docs 主题提交（哈希见 `git log` 与交付说明）/fix 主题提交（哈希见 `git log` 与交付说明）/evidence 主题提交（哈希见 `git log` 与交付说明）。
- **归档对照**：独立验收报告记录整改前结果（旧 M07 1187/1187、`review01` 640/640、旧恢复 120.92 s、旧 `INDEX.json` 124 文件等）与 8 项 P2/RISK 问题；这些旧数字仅作整改前后对照，不再作为当前结论。
- `docs/uat.md` 区分“独立验收归档（整改前）”“R1 归档（`ce31b40`/`review02`）”与“R2 当前复验（`review03`，终版已回填）”；`REVIEW.md` 由 lead 维护，最终验收结论以 `REVIEW.md` 为准，独立验收由验收人另行复现。

## 8. 关键假设、约束与风险

| 类别 | 内容 | 影响/应对 |
|---|---|---|
| 单机单写入器 | 仅一个导入进程写 `ops_dw`；不并发导入 | 并发场景不支持；导入前确认无其它运行实例 |
| 本机回环 | MySQL `13326`、Metabase `13000`（恢复演练 `13327`/`13001`），仅 `127.0.0.1` | 端口冲突时改本项目配置，不停止主机上已有服务；以 `README.md` 为准 |
| 首次初始化 | 管理员账号、关闭匿名统计、邮件与公共分享、时区 `Asia/Shanghai`、数据源绑定（`bi_reader`）、集合/组/权限、20 张卡片与两张看板 | 由 `scripts/setup-metabase.ps1` 通过 HTTP API 自动完成并留报告（见 `dashboard.md` 重建步骤）；无需手工 UI 设置 |
| OSS 能力边界 | 无按客户分行级隔离、无企业 SSO、无自动订阅外发；默认组权限叠加 | 权限以集合+组+视图最小权限实现；M08 记录实际可访问范围 |
| 合成数据 | 8 周、≥1 万工单、3 站点；A～F 与 pending 为人工可验小样本 | 不据此推断真实绩效；不宣称真实客户上线或效率提升 |
| 口径边界 | 周快照按周末边界冻结；跨周后才发生的回复不回写旧周（仅 `occurred_at < 周末边界` 的事件进本版）；到期时刻 `<= period_end` 视为已到期、`> period_end` 为待定 | 见 [metrics.md](metrics.md) §3/§9 与 `v_weekly_summary` 定义 |
| 证据回填 | 测试/浏览器/权限/恢复结果由 lead 统一收集并脱敏；默认不写仓库 `evidence/`，显式 `-WriteRepoEvidence` 后由 `collect_evidence` 入仓 | R2 收尾由 lead 执行 `collect_evidence`/`make-manifest`（`201` 文件、`INDEX.json` `2026-12-29T03:58:51Z`、`SHA256SUMS.txt` `331` 行、manifest `331`、evidence 主题提交（哈希见 `git log` 与交付说明））；本文不预填结论，R2 结果见 `docs/uat.md`、`REVIEW.md` 与 `evidence/`；未验证事项在 `REVIEW.md` §7 如实列示 |

## 9. 术语表

| 术语 | 含义 |
|---|---|
| 周（Week） | 北京时间周一 00:00 至下周一 00:00，左闭右开 |
| 发生时间 `occurred_at` | 事件在业务上发生的时刻（带偏移，落库 UTC） |
| 接收时间 `ingested_at` | 数据被接收/入库标注的时刻；不用于周归属 |
| 快照版本 `snapshot_version` | 每次成功发布生成的周快照版本；`weekly_ticket` 按版本保留 |
| 发布指针 `published_snapshot` | 指向当前对外可见的版本；报表视图默认按它过滤 |
| 期初积压 | 周开始前已创建且在周开始时仍开放的工单数 |
| 期末积压 | 周末边界时仍开放的工单数（含结转） |
| 首响（首次人工响应） | 工单最早一条合法 `REPLY` 的发生时间；`RESOLVE` 不替代首响 |
| 达标 | 首响时间 ≤ 到期时间（`created_at + P1 60min / P2 240min`），恰好等于达标 |
| 待定 | 本周新建、截至周末无首响且尚未到期，单列不进入达标率分母 |
| 超时未响应 | 期末仍开放、无人工回复且已到期；含结转，按优先级与超时长度排序 |
| 积压龄 | 按创建时间计算：`周末边界 - created_at`（周快照口径） |
| 超时长度 | 从到期时间到周末边界：`周末边界 - due_at` |
| 守恒 | `期末 = 期初 + 新增 - 解决次数 + 重开次数`，逐站点/团队/全体成立 |
| 隔离 | 非法行、冲突行或无法定序的状态冲突导致整批拒绝，不进入正式事件与发布版本 |
| 回滚（Rollback） | 将 `published_snapshot` 切回历史版本并记录 `ROLLBACK`；不删除事件、不改 `snapshot_batch`、不重写历史 `weekly_ticket`；回滚后再导入基于目标版本批次集合生成新版本 |
| 恢复（Restore） | 在新空实例上导入三库备份并重绑数据源；与回滚不同 |

## 10. 相关文档

- [metrics.md](metrics.md) — 指标口径、边界、守恒、对账与 SQL 思路
- [state-machine.md](state-machine.md) — 事件状态机、非法转换与隔离规则
- [dashboard.md](dashboard.md) — 两张看板卡片说明、筛选映射、空态与重建
- [runbook.md](runbook.md) — 部署、启停、导入、备份、恢复、回滚、清理、排障
- [uat.md](uat.md) — M01～M10 用户验收表（独立验收记录 + 阶段 3 整改后复验回填；独立验收由验收人复现）
- [third-party.md](third-party.md) — 第三方版本、来源、许可与验签限制
- [../weekly-review.md](../weekly-review.md) — 主管周报模板与示例
- [interview-notes.md](interview-notes.md) — 五个面试追问与证据线索
