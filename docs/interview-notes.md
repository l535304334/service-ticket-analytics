# 评审/面试追问笔记：五个关键设计问题与证据线索

> **用途**：项目答辩、验收问答或面试时，用 2～3 分钟把“为什么这样设计、边界在哪、怎么证明”讲清楚。
> **边界声明**：本项目数据为**合成夹具**，数字来自计划 §5 金标准与固定夹具；**独立验收阶段（整改前）结果已归档**（M01–M10、B10 与 M07 旧演练，归档数字见 `docs/uat.md` §5.1/§8.1）；**R2 复验（`review03`）实测（2026-12-28/29）**：离线 unittest 153 项 / 10.380 s OK（`autocrlf=true` 新 clone 153 项 / 13.885 s；`--require-hashes` 显式 PyPI 安装四包退出 0）；矩阵 13 组 0 失败；`validate` golden 376 / late 394 / big 1060（3 批）→ 7 批后 1175/0/0；`verify_permissions` 126/0（`review03` 与 `restore01`）；`--access-only` 110/110；`preflight` `review03` PASS=23/FAIL=0/WARN=1/INFO=5；M09 `review03` 846/846（50 图非白 50/50、布局 110/110、50 图及报告）；M10 备份 `review03`（`20261229T031433Z`、6.38 s）；R1 归档默认首跑（120.81 s、`written=false`，仅对照）/ R2 终跑 `-WriteRepoEvidence` 168.32 s（入仓 `evidence/restore-restore01.json` 19,556 B）、full verify 291/291、`validate` 1175/0/0、`verify_permissions` 126/0、`restore-ui` 389/389（23 图、26 文件：23 图 + 3 文本）；M07 `m07`（13329/13003）attempt16 1403/1403、662.17 s、8 条偏差、70 文件；性能 Q1 663.41 / Q1b 28.17 / Q2 106.37 ms；`evidence/` 201 文件（126 个 INDEX 收录文件 + 73 张 PNG + `INDEX.json` + `manifest.json`；`INDEX.json` `2026-12-29T03:58:51Z`）；`REVIEW.md` 登记 PASS 10 / FAIL 0 / BLOCKED 0 / NOT_RUN 0（见 `docs/uat.md` §4–§8）。
> **证据原则**：回答先给结论，再给机制，最后给证据位置；引用实测时区分“归档（整改前）”与“终版（阶段 3 整改后）”，指向 `evidence/`、`REVIEW.md` 与 `docs/uat.md` 的具体条目，不用设计意图冒充实测结果；无独立截图/画面的三项（`pending` 周、golden-only v1、M07 回滚后 UI）说明其等价覆盖证据（见 `docs/uat.md` §6、`docs/runbook.md` §11）。
> **阶段 3 整改说明（2026-12-28/29）**：已按独立验收报告整改并同步文档——新增 `sql/migrations/003_snapshot_batch.sql`（版本成员隔离，回滚后再导入不复活旧事件）；`ops_view_owner` 改为 10 表 SELECT 白名单（不含 `raw_event`/`reject_row`/`schema_migration` 与 `q_*`）；`S1_conservation.sql` 采纳 V10（单 base 聚合 + 周条件下推）；`setup-metabase.ps1`/`verify-permissions.ps1`/`restore.ps1` 默认只写 `<home>`，显式 `-WriteRepoEvidence` 才写仓库，证据入仓由 `collect_evidence` 统一收集；`qa_browser.mjs` 改 `fromSurface` + 主区非白断言；`validate` 对外部 CSV 按自洽 warning；`.gitattributes`/`LICENSE`（MIT）/`config/requirements.txt` 补齐；看板布局与列精简（F3/F4、F5/F6 全宽堆叠；S1 12→10 列，去“计算期末/差异”改“是否通过”；明细 F1/F2/F3/F5/F6 各 9 列、F4 7 列，去团队列、以站点为主维度；F2 省到期/首响时间、F5 省首响时间/周初状态，可在 F1/F3 交叉查看；目标 1366×768 免横向滚动；团队筛选仍生效）。以上整改均已完成并终验（见上）。
> 相关文档：[state-machine.md](state-machine.md)、[metrics.md](metrics.md)、[runbook.md](runbook.md)、[uat.md](uat.md)、[dashboard.md](dashboard.md)、[third-party.md](third-party.md)、[../weekly-review.md](../weekly-review.md)。

## 0. 一分钟项目概览（开场用）

- **问题**：服务工单分散在工单系统导出中，主管每周要看“新增、积压、解决/重开、首响达标、待定、超时未响应”，还要能追到具体工单和版本。
- **做法**：原版 Metabase OSS v0.66.3 JAR 不改源码，本机独立 JDK 25 / MySQL 8.4 / Python 3.13；仅监听 `127.0.0.1`；数据全部落本机 `%LOCALAPPDATA%\ServiceOpsBI`，仓库只放源码、合成夹具、SQL、文档与脱敏证据。
- **数据流**：带偏移的原始导出 CSV → 批次校验（整批原子）→ 正式事件 `ticket_event` → 按北京时间自然周全量重算 `weekly_ticket`（按 `snapshot_version` 保留）→ 发布指针 `published_snapshot` + `snapshot_log`（PUBLISH/ROLLBACK）→ `ops_report` 10 个只读视图（`SQL SECURITY DEFINER`）→ Metabase 两张看板（主管周报、跟进清单）。
- **权限**：五类 MySQL 运行账号最小权限（`ops_migrate`、`ops_view_owner`、`ops_loader`、`bi_reader`、`mb_runtime`；`root@localhost`/`root@127.0.0.1` 仅本机引导初始化）+ 定义者 `ops_view_owner` 的 `SQL SECURITY DEFINER` 视图；Metabase 管理员 / 分析维护者 / 只读查看者三类角色，默认 All Users 与自定义组**取并集**；数据源连接用 `bi_reader`，不用管理员连接。
- **验收**：M01～M10 覆盖环境、金标准周、重复/冲突、迟到补录与重放、零分母/边界、坏批次、导入中断、权限受控、浏览器筛选、恢复演练；终版：离线 unittest 153 项 / 10.380 s、矩阵 13 组 0 失败、`validate` 多组（golden 376 / late 394 / big 1060→1175）、M09 `review03` 846/846、M07 `m07` 1403/1403（662.17 s）、`restore01` 终跑 168.32 s（R1 归档默认首跑 120.81 s，仅对照）、`verify_permissions` 126/0、`--access-only` 110/110；独立验收报告指出 DEF-01～DEF-10 与 RISK-02，已全部整改；`REVIEW.md` 登记 PASS 10 / FAIL 0 / BLOCKED 0 / NOT_RUN 0（详见 `docs/uat.md` §4.1/§5.2/§9.4）。

## 追问 1：迟到数据怎么处理？为什么不是“改一下旧数”？

### 1.1 30 秒回答

按**发生时间** `occurred_at` 归属，不按接收时间 `ingested_at` 归属；补录数据到达后，以“已发布历史 + 本批新增事件”**全量重算**受支持周，生成**新版本** `snapshot_version`，校验（守恒、首响、清单、对账）通过后在同一事务切换发布指针；**旧版本保留**，可查历史、可回滚。坏批次不发布、不对外可见。

### 1.2 机制与边界

1. **归属**：事件进入 `occurred_at` 所在周（北京时间周一 00:00 至下周一 00:00，左闭右开；落库 UTC `DATETIME(6)`）；只处理 `occurred_at < 周末边界`。
2. **为什么全量重算**：周快照是累计状态。比如旧周补录一条 `RESOLVE`，不仅改变该周的期末，还会改变**其后各周的期初**（直到重开）；只重算当前周会让守恒与跨周结转错位。因此以旧周为起点重算全部受支持周，逻辑简单且可验证。
3. **版本**：`weekly_ticket` 按 `(snapshot_version, week, source, ticket_id)` 保留；`published_snapshot` 只指向当前版本；`snapshot_log`（`002_snapshot_log.sql`）记录每次 `PUBLISH` / `ROLLBACK`；看板视图按当前指针过滤。
4. **幂等与冲突**：同键同内容跳过；同键异内容整批拒绝；重复文件/换文件名不产生新版本；修订业务事实必须用新事件（新 `event_id`），不允许覆盖旧事件。
5. **坏批次**：候选校验失败则回滚，独立事务记录失败批次与拒绝行；指针不动、正式事件不写入、旧版本继续对外。
6. **跨周边界**：周日深夜创建、周一才发生的首次回复，因发生在下一周，旧周快照按“截至周末未回复”冻结（更早到期则不达标；更晚到期则待定）；不回溯旧周；首版按左闭右开定稿（若要回溯需另立口径并改测试）。

### 1.3 例子：M04 补录 D 的回复

- 首批（v1）：D 于 `06-04 09:00` 创建，到期 `10:00`，无回复；06-01 周首响 `1/3 = 33.33%`，超时未响应清单 A、D，积压 4（A,C,D,E）。（`review01` 实测：golden 发布 v1，见 `evidence/M02/import-golden-*.json` 与 `docs/uat.md` M02。）
- 补录（v2）：D 的 `REPLY` **发生时间** `06-04 09:30`（在旧周内），第二批才接收。`review01` 实测：导入 `late` → batch2 `committed`、发布 v2（`cutoff` 仍 `2026-06-08 00:00` 北京；v1 保留 `superseded`）、`validate --fixture late` 391/0、`weekly_ticket` v1 12 行 + v2 12 行并存（`evidence/M02/import-late-*.json`、`validate-late.json`）。
  - 首响：D 的 `09:30 ≤ 10:00` → 达标，分子 1→2，分母仍 3 → **2/3 = 66.67%**；
  - 清单：D 已有首响 → 移出超时未响应，仅 **A**；
  - 积压仍 **4**（`REPLY` 不改状态，D 仍开放）；守恒仍 `1+4−2+1=4`；
  - v1 保留；回滚实跑由 M07 独立实例覆盖（归档：`rollback 3→2` 于 08:31:08Z、`2→1` 于 08:31:27Z；`validate` 438/0、`verify_metabase` 343/343 与 352/352、`snapshot_log` #5/#6 ROLLBACK）。**阶段 3 整改（DEF-03）**：`snapshot_batch` 记录版本成员，回滚不改成员、不删事件；回滚后再导入生成 v4 时只含“被回滚到的版本成员 + 新批”——`golden`+`extra`=12 事件/7 工单/3 周（cutoff `2026-06-08 09:00` 北京）、06-01 保持 **1/3=33.33%**、D 迟到回复不复活；归档的“v4=golden+late+big+extra”旧语义作废。**整改后重跑已回填（`m07`，13329/13003；最终通过轮次 attempt16，前序调试轮次为演练脚本自身断言口径修正并归档 `<home>/logs/qa-m07/attemptN/`）**：回滚 3→2（late v2）→06-01 `2/3 = 66.67%`、超时 [A]、F1 1 行 A；回滚 2→1（golden v1）→06-01 `1/3 = 33.33%`、超时 [A,D] 2 行、F1 A,D、期初1/新增4/解决2/重开1/期末4/待定1（E）；`snapshot_log` 最终 6 行 `log_id [1,2,4,5,6,7]`（#1 PUBLISH None→1 batch2、#2 PUBLISH 1→2 batch3、#4 PUBLISH 2→3 batch5、#5 ROLLBACK 3→2 v2 actor `m07-drill`、#6 ROLLBACK 2→1 v1、#7 PUBLISH 1→4 batch9；#3 空号，`before_commit` 崩溃事务自增消耗后回滚；`ROLLBACK` 行 `batch_id=null`）；v4=golden+EXTRA-1 的 06-08 周（cutoff `2026-06-08 09:00` 北京）：期初 4（A,C,D,E）/新增 2（F、EXTRA-1）/解决 0/重开 0/期末 6/首响 `0/1 = 0.00%`（F 为唯一到期，met 0）/待定 1（EXTRA-1，due 13:00）/超时 4（A,D,E,F），F 到期未回复（overdue=1、pending=0、`last_status=开放`）、E 在 cutoff 已到期仍开放进入超时（非本周新增，不进分母/待定）；`v_followup_list` 06-08 6 行（A,C,D,E,EXTRA-1,F）、`v_pending_list` 仅 `helpdesk:EXTRA-1`、`v_ticket_timeline`/`v_event_detail` 06-08 仅 F（batch2，`introduced_version=1`）与 EXTRA-1（batch9，`introduced_version=4`）2 行；物理 `ticket_event` 29827 行（batch 2:11/3:1/5:29814/9:1）保留审计，视图仅暴露 batch 2+9=12 事件/7 工单/3 周（05-25、06-01、06-08）；R2 终轮断言 1403/1403、662.17 s、8 条偏差（`evidence/M07/m07-summary.json`）；矩阵 13 组全过（`evidence/qa/fixture-matrix.json`）（`docs/uat.md` §5.2 M07、B9）。
- 重放同一批：新增 0、无 PUBLISH、结果不变。归档实测：`late` 再次重导与改名副本重导均 `duplicate`（new=0、before=after、不发布，见 M07 演练）；`golden` 重导（矩阵 `duplicate_reimport` 387/0）及 `review01` batch4/5（输入 11/重复 11/新增 0、指针 v3 不变）同为 `duplicate`（`evidence/M03/`、`evidence/M07/`）；整改后 `m07` 已覆盖 duplicate/conflict/回滚后再导入路径（attempt16），m07 计数见 `evidence/M07/m07-summary.json`（1403/1403、662.17 s）与 `evidence/M07/` 70 文件。

### 1.4 追问与回答

- **“为什么不直接 UPDATE 旧事件/旧周数据？”** 破坏可追溯与可回滚；无法解释“上一次看到的数为什么变了”；同键异内容冲突也无法发现。事件不可变 + 版本化快照，才能对账、回滚、证明原子性。
- **“补录一个 REPLY 会不会让两周数字打架？”** 不会：该 REPLY 只改变其发生周（06-01 周）的首响/达标/超时清单；06-08 周的首响分母只含 06-08 周新建，不含旧周工单。跨周状态按累计状态自然结转。
- **“迟到事件是 RESOLVE/REOPEN 呢？”** 同样按发生时间重算；会改变旧周期末与其后各周期初/守恒，所以必须全量重算并做守恒校验。
- **“重算成本高吗？”** 合成数据量级小，全量重算换取正确性与可验证性；真实大数据量可优化为“从受影响最早周起增量重算”，但必须保持同一语义与守恒校验（改进方向，不在首版范围）。
- **“旧版本保留多久？”** 首版保留全部已发布版本便于追溯；仅在验收签字后按 `runbook.md` §9 清理旧目标/临时目录，不删发布版本证据。

### 1.5 证据线索

- 规则与示例：`docs/metrics.md` §5（迟到数据与版本）、§4.2（边界）；`docs/state-machine.md`（批次/版本状态机、隔离与重放）。
- 实现线索：`sql/migrations/{001_schema,002_snapshot_log,003_snapshot_batch}.sql`；`sql/views/001_report_views.sql`、`002_followup_views.sql`；`sql/quality/001_quality_views.sql`；`scripts/import.ps1` → `src/load.py`、`src/rules.py`、`src/snapshot.py`；`scripts/rollback.ps1`；`sql/cards/S1_conservation.sql`（整改后 V10）。
- 证据（归档，整改前）：M04 的 v1→v2 发布与数字由 `evidence/M02/`（`import-late-*.json`、`validate-late.json`、v1–v3 发布时间 14:04:15 / 14:04:29 / 14:04:31）与 `evidence/M09/` 06-01 周画面（`2/3 = 66.67%`、F1 仅 `helpdesk:A`、F2 4 行）承载；M07 `evidence/M07/` 的旧 v4 语义仅留档；整改后以 `snapshot_batch` 重跑（`m07` attempt16）为准：回滚 3→2 后 06-01 `2/3 = 66.67%`、超时 [A]、F1 1 行 A；回滚 2→1 后 `1/3 = 33.33%`、超时 [A,D] 2 行、F1 A,D、期初1/新增4/解决2/重开1/期末4/待定1（E）；`snapshot_log` 6 行 `log_id [1,2,4,5,6,7]`；v4 06-08 周五项与 `v_followup_list`/`v_pending_list`/时间线见 §1.3（R2 终轮断言 1403/1403、矩阵 13 组全过）。

## 追问 2：首响达标率的分母为什么是“已回复或已到期”，不是全部新建或已解决？

### 2.1 30 秒回答

分母只放**结果已经确定**的本周新建工单：截至周末**已回复**（无论达标与否）或**已到期**（未回复也算，属于不达标）。既没回复又没到期的工单，SLA 结果还没产生，单列“待定”，不进分母；否则会把“还来得及的”当成“已经失败的”，或者把“不知道”混进比率。零分母显示“暂无到期样本”，不显示 100%。

### 2.2 逐条理由与反例

| 备选分母 | 问题 | 结论 |
|---|---|---|
| 全部本周新建 | 把未到期的 E 也算进去：`1/4=25%`，把“尚未到期”当成“不达标”，且下周它可能达标 | 排除待定 |
| 已解决工单 | 只统计“已解决”会漏掉最该关注的**已到期未回复/已回复未解决**（如首批 D：已到期未回复；A：结转未回复）；且“解决”不等于“已回复” | 不用 |
| 已回复工单 | 只统计已回复会漏掉**超时未回复**（D 首批），达标率虚高（1/1=100%）；D 恰恰是最需要暴露的 | 不用 |
| 本周到期工单（`due ≤ 周末`） | 会把“已到期但已回复”的纳入，却漏掉“已回复但还没到期”的（按周内回复一定在到期前，通常都在分母；但若到期在周末之后，已回复是在周末前，仍应计结果）。且旧周结转 A 到期在周初，会混入本周新建口径 | 不完整 |
| 本周新建中**已回复或已到期** | 覆盖所有“截至周末结果已定”的样本：达标、超时达标失败、已到期未回复；待定单列 | **采用** |

### 2.3 细节与追问

- **旧周结转为什么不在本周分母？** 指标名是“本周新建的首响达标率”；A 是期初结转，不进分母，但因为它“期末开放、无回复、已到期”，会进“超时未响应清单”，不会被藏掉。
- **分母里“已到期未回复”算失败吗？** 算：进分母、不进分子。D 首批即如此；首响永远没发生，结果确定为不达标。
- **已解决但没有 REPLY 的工单？** 首响仍为空（`RESOLVE` 不代表人工回复）。若已到期：进分母、不进分子；若未到期：按最终待定口径计入待定（`is_new AND first_reply IS NULL AND due > period_end`，与是否已解决无关）；因已解决而期末不开放，故不进超时未响应清单（待定/超时口径见 `metrics.md` 与 `fixtures/README.md` §6）。
- **恰好到期算达标吗？** 算。`首响 <= 到期`；B 的 `01:00 <= 01:00` 是达标样例。晚 1 分钟即不达标（C：`11:01 > 11:00`）。
- **跨周才回复的待定单？** 旧周按 `occurred_at < 周末边界` 冻结；周一才发生的回复不改旧周（待定/已到期按旧周冻结），体现在下一周状态与跟进中。这是“按发生时间归属 + 左闭右开”的推论，首版接受并写入文档（若要回溯需改口径）。
- **汇总达标率为什么不是平均？** 汇总=总分子/总分母。各站点/团队分母不同，比率平均会失真（1/1 与 0/3 平均 50%，实际 1/4=25%）。KPI、趋势、分组都必须用同一分子分母重算。
- **零分母？** `2025-12-01` 周 2 张 P2 待定：新增 2、期末开放 2、待定 2、分母 0、超时 0 → 显示“暂无到期样本”，**不显示 100%**，也不显示 0%/空白。
- **筛选影响分母吗？** 站点/团队筛选只过滤样本，分子分母同步重算；周筛选决定周；汇总率仍为筛选后总分子/总分母，不是各组平均。

### 2.4 证据线索

- 定义、边界、示例：`docs/metrics.md` §3.6、§3.7、§3.10、§4.3、§4.4；`weekly-review.md` §2.3、§3.2。
- 卡片/视图：`ops_report` 10 个视图（`sql/views/`）与 `sql/cards/`（K1–K8、T1、T2、S1、V1、F0–F7）；归档 M02（`evidence/M02/`：`verify-metabase-big.json` 291/291、`import-*.json`；`evidence/M09/` 846/846 与 50 图）；整改后 S1 改 V10 并精简为 10 列（去“计算期末/差异”，保留“是否通过”）、明细去团队列并省列（F1–F6 分别 9/9/9/7/9/9 列；F2/F5 省列交叉查看、F5 省周初状态；团队筛选仍生效）；V10 性能最终实测 Q1 latest 中位 663.41ms（旧 12 列 1876.4ms→2.83×）、Q1b 06-08 中位 28.17ms（旧基线 1859.78ms→66.02×），公共 10 列逐行一致（`evidence/M10/perf.md`）；DEF-05 布局标定 `def05cal2` 247/247；终版 `review03` 重采 846/846、50 图非白 50/50、布局 110/110（`evidence/M09/`）。
- 测试：离线 unittest（`tests/test_unit_core.py`、`tests/test_offline_generate.py`、`tests/test_rules_load.py` 等，归档 153 项全通过，见 `evidence/tests/offline-unittest.txt`）覆盖首响/待定/达标边界（恰好到期、超 1 分钟、零分母、跨周）；真实 MySQL 集成用 `src/qa_fixture_matrix.py`（13 组）与 `src/validate.py`（`snapshot_batch` 版本成员校验 + 外部 CSV 自洽 warning）；终版离线 153 项 / 10.380 s（`evidence/tests/offline-unittest.txt`）；矩阵 13 组 0 失败（`evidence/qa/fixture-matrix.json`）；`.gitattributes` 强制 LF，`autocrlf=true` 新 clone 复验按 README 复现步骤在提交后执行；`preflight` `review03` 已 PASS=23/FAIL=0/WARN=1/INFO=5（唯一 WARN 为可用内存偏低）。

## 追问 3：“发布原子性”具体原子什么？中断 / 失败 / 并发怎么办？

### 3.1 30 秒回答

一次导入只有两种对外可见结果：**整批生效**或**完全没发生**。校验通过的候选版本，在**同一个数据库事务**里提交：正式事件 + 周快照行 + `published_snapshot` 版本指针 + 批次状态 + `snapshot_log` 的 PUBLISH；任一失败整体回滚。失败本身用**独立事务**记录（失败批次、错误、拒绝行），不影响已发布版本。坏批次不对外可见，旧版本继续服务。

### 3.2 事务上原子什么（示意，字段以迁移为准）

| 步骤 | 动作 | 失败时 |
|---|---|---|
| 1 | 读入 CSV、解析/校验列与时间偏移、规范化哈希、查重/查冲突、生成拒绝行 | 不写正式表；独立事务记失败批次 |
| 2 | 以“已发布历史 + 本批新事件”生成候选周快照，校验守恒/首响/清单/计数与站点/团队合计（`verify_materialization`/`aggregate`） | 回滚候选；旧指针不动；校验失败批次独立事务留痕（如 `RECONCILIATION_FAILED`） |
| 3 | **单事务**：写 `ticket_event`、raw/reject 行、`snapshot_version`、`weekly_period`、`weekly_ticket` 候选版本（`snapshot_version = N`）→ 更新 `published_snapshot` 指向 N（同事务追加 PUBLISH 到 `snapshot_log`）→ 批次状态 `committed` | 任一失败全部回滚；指针不动；旧版本不受影响；独立事务记失败（`COMMIT_FAILED`） |
| 4 | 提交后：`ops_report` 视图按指针读 N；旧版本行仍在 | — |

> 关键点：指针更新与数据写入在**同一事务**；不能先切指针再写快照，也不能先写快照再单独切指针。读事务看到的是旧版本或新版本，不会看到半成品。

### 3.3 失败、中断、重放、并发

- **校验失败/坏批次**：在步骤 1/2 就被拦；事务回滚；独立事务记录拒绝行（行号、原因）。旧版本不变；证据可查。
- **写入中途失败**（磁盘、约束、连接断开、提交失败）：事务回滚；指针不动；无 PUBLISH；独立事务把批次标 `rejected`/`COMMIT_FAILED` 留痕，候选行不残留。
- **进程被杀/断电**：未提交事务由数据库回滚；`import_batch` 可能停在 `started`。下一次导入先恢复：把遗留 `started` 批标 `rejected`/`INTERRUPTED_BEFORE_COMMIT` 并写 `reject_row row_no=0`，再继续；旧版本仍可读。M07 故障注入验证（`import.ps1 -CrashStage started|before_commit`）：归档 `m07` 1403/1403；**整改后已回填（`m07`，13329/13003；最终通过轮次 attempt16）**：回滚 3→2→1 与 `snapshot_log` 6 行 `log_id [1,2,4,5,6,7]`（#3 空号）一致；回滚后再导入 v4=golden+EXTRA-1=12 事件/7 工单/3 周（05-25、06-01、06-08，cutoff `2026-06-08 09:00` 北京）、06-01 保持 `1/3 = 33.33%`、D 不复活；v4 06-08 周期初 4/新增 2（F、EXTRA-1）/解决 0/重开 0/期末 6/首响 `0/1 = 0.00%`/待定 1（EXTRA-1）/超时 4（A,D,E,F）；`v_followup_list` 06-08 6 行、`v_pending_list` 仅 `helpdesk:EXTRA-1`；物理 `ticket_event` 29827 行保留审计、视图仅暴露 batch 2+9。R2 终轮断言 1403/1403、662.17 s、8 条偏差、70 文件（`evidence/M07/m07-summary.json`），矩阵 13 组全过。
- **重复导入/重放**：同键同内容 → 新增 0，批次 `duplicate`，不分配新版本、不写 PUBLISH；同键异内容 → 整批 `rejected`，原版本不变。
- **并发导入**：`src/load.py` 用 `GET_LOCK('service_ops_bi_import', 30)` 串行化导入；第二个导入等待锁或超时报错，不允许两个导入同时切指针；发布指针与快照同事务写入；回滚在锁内对指针与目标版本 `FOR UPDATE`。
- **失败记录为什么用独立事务？** 失败回滚后，若不独立记录，连“曾失败、失败在哪”都会丢；独立事务保证失败可审计且不影响正式数据。
- **外部副作用**：CSV、报告、日志不参与数据库事务；`import.ps1` 在事务结束后写报告；若报告与 DB 不一致，以 `import_batch`/`reject_row`/`snapshot_log` 为准。

### 3.4 可能的深挖

- **“事务隔离级别会不会读到旧指针 + 新数据？”** 指针与快照同事务提交，提交后原子可见；报表查询统一走“当前指针 → 版本”；若用 `REPEATABLE READ`，同一读事务内固定快照，不会混版本。
- **“视图是 DEFINER 的，会不会绕过权限？”** 视图只 SELECT 指定底表、只暴露 `ops_report`；`bi_reader` 只有视图 SELECT，不能直读 `ops_dw`；DEFINER 仅授予所需底表 SELECT。
- **“如果 PUBLISH 日志写失败？”** 同一事务，整体回滚，不出现“指针变了但无记录”。
- **“为什么不用‘先删后插’或‘单表 MERGE’？”** 无法保留旧版本与回滚，且中断时容易出现半成品；版本化 + 指针 + 单事务才能满足 M04/M07。

### 3.5 证据线索

- 机制：`docs/state-machine.md`（批次/发布/回滚状态机、中断重放场景）；`docs/metrics.md` §5、§7.5。
- 实现：`scripts/import.ps1` → `src/load.py`（事务边界、锁、崩溃恢复/故障注入、`snapshot_batch` 版本成员写入）、`src/rules.py`（校验/拒绝/物化/对账）、`src/snapshot.py`（发布/回滚，回滚不改 `snapshot_batch`）；`sql/migrations/001_schema.sql`、`002_snapshot_log.sql`、`003_snapshot_batch.sql`；`scripts/rollback.ps1`；`src/validate.py`。
- 证据（R2 复验）：M06 坏批次 `bad_mixed` 阻断 9 行/拒绝 2 行/0 行入库（`evidence/M06/m06-bad-mixed-rejected.json`、`evidence/M03/m03-m06.json`；退出码 0=业务拒绝已落账，见 `docs/uat.md` §9.3）；M04 late 补录/重放（`evidence/M02/import-*.json`）；M07 `m07` attempt16 终版（独立实例 13329/13003，11:40:40–11:51:43 UTC+8，`ok=true`、1403/1403、662.17 s、8 偏差；`evidence/M07/` 70 文件）覆盖中断重放、回滚 3→2→1、conflict、duplicate 与回滚后再导入（v4=12 事件/7 工单/3 周、06-08 期初4/新增2/解决0/重开0/期末6/首响 `0/1 = 0.00%`/待定1/超时4、`v_pending_list` 仅 EXTRA-1），`validate`/`verify` 逐项通过（golden 391/0 与 352/352、late 409/0 与 343/343、big 1090/0 与 291/291、回滚→v2 488/0 与 343/343、回滚→v1 488/0 与 352/352、改名 1101/0、conflict 1125/0、late-again 1136/0；矩阵 13 组 0 失败；见 `evidence/M07/m07-summary.json`）；主实例 `review03` 导入拒绝/对账：`validate` golden 376 / late 394 / big 1060 → 7 批后 1175/0/0（`evidence/M02/validate-big.json`）；B10 空态筛选 `review03` 34/34（`evidence/M05/m05-b10-filter-empty.json`）。

## 追问 4：权限怎么做到“最小”且“叠加不越权”？

### 4.1 30 秒回答

两层各自最小、叠加取并集后再验证：**数据库层**五类运行账号各管一摊（`ops_migrate`、`ops_view_owner`、`ops_loader`、`bi_reader`、`mb_runtime`；`root` 仅本机引导），查询只能走 `ops_report` 视图（`SQL SECURITY DEFINER`，定义者 `ops_view_owner` 仅底表 SELECT）；**Metabase 层**用管理员/分析维护者/只读查看者三种角色 + 集合级写权限，数据源连接用 `bi_reader` 而不是管理员连接；默认 All Users 组与自定义组叠加时按**并集**生效，所以必须把默认组也纳入最小化与验证。最后用权限受控测试（M08）做正反例，而不只看界面。

### 4.2 数据库层

| 账号 | 权限 | 不能做 |
|---|---|---|
| `root@localhost` / `root@127.0.0.1` | 仅本机引导/初始化用（带密码；`root@127.0.0.1` 可授权） | 不作为 Metabase 数据源或日常查询账号；不暴露到非回环 |
| `ops_migrate` | 迁移/定义视图：`ops_dw`、`ops_report` 两库 `ALL PRIVILEGES ... WITH GRANT OPTION` + `SET_ANY_DEFINER ON *.*`（用于 `DEFINER=ops_view_owner` 的视图） | 不访问 `mb_app`；不用于日常查询/加载 |
| `ops_loader` | 仅 `ops_dw` 的 SELECT/INSERT/UPDATE/DELETE，无 DDL | 不能改结构/定义视图；不能读 `ops_report`/`mb_app` |
| `bi_reader` | 仅 `ops_report` 10 个指定视图逐个 `SELECT`（无库级权限） | 不能直读 `ops_dw` 底表/质量视图、不能写、不能 DDL |
| `ops_view_owner` | 仅 10 表 SELECT 白名单（`dim_site`、`dim_team`、`import_batch`、`ticket_event`、`snapshot_version`、`published_snapshot`、`weekly_period`、`weekly_ticket`、`snapshot_log`、`snapshot_batch`）+ 10 个报表视图 SELECT；报表视图的 DEFINER | 不作登录/数据源账号；不授予 `raw_event`、`reject_row`、`schema_migration`、`q_*` 质量视图或写权限；不读 `mb_app` |
| `mb_runtime` | 仅 `mb_app`（Metabase 元数据库）`ALL PRIVILEGES` | 不能碰 `ops_dw`/`ops_report` |

- 视图全部 `SQL SECURITY DEFINER`、`DEFINER=ops_view_owner`；这样 `bi_reader` 不需要底表权限，只通过视图暴露的列读数据。
- 数据源连接使用 `bi_reader`，**不用管理员/root 连接**；Metabase 应用库连接用 `mb_runtime`（仅 `mb_app`），与数据仓库隔离。
- 恢复时先重建 `ops_view_owner` 与最小权限、各账号与授权，再导入——否则 DEFINER 视图可能失效或权限漂移（见追问 5）。

### 4.3 Metabase 层与“并集”陷阱

| 角色 | 能 | 不能 |
|---|---|---|
| 管理员 | 管理用户/组/连接/设置；建集合；分配权限 | —（但日常分析不应共用管理员账号；数据源仍用 `bi_reader`） |
| 分析维护者 | 经集合写权限修改卡片/看板；在授权集合内维护 | 不能改管理员/连接设置；不能越出授权集合 |
| 只读查看者 | 仅“运营验收”集合只读；查看两张看板与结果 | 无自助查询（native/ad-hoc）；不能改卡片/看板/连接；不能看其他集合 |

- **叠加取并集**：Metabase 权限是用户所属各组的并集；默认 `All Users` 组与自定义组叠加。实际配置：`All Users` 对所有集合 `none`，数据权限为分析源 `view-data=unrestricted` + `create-queries=no`、其他库 `legacy-no-self-service`；只读查看者在此基础上对 `root`/`运营验收` 有 read，分析维护者 `root` read + `运营验收` write；因此“默认组只读 + 自定义组只读”不会叠加出写权限。阶段 3 未改角色与集合模型，只改 `ops_view_owner` 底表白名单与校验矩阵。
- 数据源连接权限（`bi_reader`）与 Metabase 角色权限是两套：前者决定“能读哪些表/视图”，后者决定“能看哪些集合、能否改卡片/跑 SQL”。只读查看者能执行已保存卡片（0.66 OSS 需对分析源 `view-data=unrestricted` + `create-queries=no`；若用 `legacy-no-self-service`，连已保存卡片都报 403 `missing-required-permissions`，已实测），但不能 adhoc/自助 SQL，也不能通过数据源直读底表；`GET /api/database` 返回 `[]`（元数据不可见）。
- 集合权限（由 `setup-metabase.ps1` 固化）：`Administrators` 全 write；`运营验收` 对分析维护者 write、对只读查看者 read、对 All Users none；分析维护者另有 `root` read、只读查看者另有 `root` read；未授权集合均 none。OSS 0.66 不支持 `blocked` 高级权限（PUT 402）。终版 `verify_permissions` 126/0（`review03` 与 `restore01`，含白名单 10 表与 `raw_event`/`reject_row`/`schema_migration` 负向用例；`evidence/M08/verify-permissions.json`）。

### 4.4 验证（M08）与常见误区

- **正向**：只读账号 `viewer@service-ops.local` 能登录、能看“运营验收”集合与两张看板、能筛选、能执行已保存卡片；分析维护者 `analyst@service-ops.local` 能改授权集合内卡片/看板、能对分析源运行 native SQL；管理员能管理。
- **反向**：只读账号不能跑自助 SQL（native 403、query-builder 400/403）、不能编辑卡片/看板/集合、不能改连接/设置/组/权限、不能看未授权集合、不能看数据库元数据；分析维护者不能改管理员/连接/全局权限、不能访问未授权集合；`bi_reader` 查 `ops_dw` 底表/质量视图失败、写失败、DDL 失败；`ops_loader` DDL 失败；`mb_runtime` 无法访问 `ops_dw`；直连 MySQL 写 `ops_dw`/`ops_report` 被拒；`verify-permissions.ps1` 两层输出与 `SHOW GRANTS` 一致。
- **误区**：只验证“界面按钮灰了”不验证底层授权；只测自定义组不测 All Users；只读账号用了管理员连接；用 `legacy-no-self-service` 导致已保存卡片 403；恢复后没重跑权限校验；只看 Metabase 角色不看 MySQL 账号。
- **记录（R2 复验）**：`verify-permissions.ps1` 两层输出、`SHOW GRANTS`、M08 证据 `evidence/M08/` 3 文件（`setup-metabase.json`、`verify-metabase-access.json`、`verify-permissions.json`）；`verify_permissions` `review03` 与 `restore01` 均 126/0 `passed=true`（含 `ops_view_owner` 10 表白名单与 `raw_event`/`reject_row`/`schema_migration` 负向用例），`--access-only` 110/110（`docs/uat.md` §4 L4）；浏览器侧 viewer/analyst UI 见 `evidence/M09/`（`review03` 846/846、两视口 × 三角色；看板 ID 8/9）；`preflight` `review03` PASS=23/FAIL=0/WARN=1/INFO=5（`preflight` 不校验权限矩阵）；归档（整改前）`verify_permissions` 107/107、`--access-only` 110/110。

### 4.5 证据线索

- 设计：`docs/scope.md`（角色与权限）、`docs/runbook.md`（初始化与权限校验）、`docs/metrics.md` §7.4。
- 实现：`scripts/verify-permissions.ps1`（`src/verify_permissions.py` + `src/verify_metabase.py --access-only`；默认只写 `<home>/logs`，`-WriteRepoEvidence` 写仓库）、`scripts/setup-metabase.ps1`（`src/setup_metabase.py`、`src/setup_access.py`）、`sql/migrations/003_snapshot_batch.sql` 与 `001_report_views.sql` 的 `v_ticket_timeline`/`v_event_detail` 版本成员过滤。

## 追问 5：“恢复不读旧库”怎么保证？恢复步骤为什么先建定义者与权限？

### 5.1 30 秒回答

恢复必须指向**独立目标**：`restore.ps1` 在全新实例/数据目录/端口（默认 DB `13327`、Web `13001`）恢复，**不覆盖旧库、不读源实例 datadir/数据库**；先重建 `ops_view_owner` 与最小权限、再导入数据与视图；校验通过后把 Metabase 数据源切到恢复目标（重设 `bi_reader` 密码并重绑端口）。证明“读的是新库”不能只看界面：要在**恢复实例**上查 `@@port`、`@@datadir`、`@@server_uuid`、行数、指针/版本、权限，并停掉或隔离旧实例，让看板只能从恢复库出数。

### 5.2 为什么“先重建定义者与最小权限”

- 视图是 `DEFINER=ops_view_owner` 的 `SQL SECURITY DEFINER`：定义者必须存在且拥有底表 SELECT；若先导入视图、后建用户，视图创建/访问可能失败，或用了错误的 DEFINER。
- `bi_reader` 只有视图 SELECT；若不先重建授权，恢复后要么读不到，要么被临时放大权限。
- 先建账号/角色与最小授权，再导入 schema/data/视图，可以把“DEFINER 是否存在、权限是否最小”作为导入前置检查，避免恢复出一套“能跑但权限过大”的库。
- 顺序（`restore.ps1` 9 步，以脚本为准）：全新 datadir → bootstrap 建库与账号（`ops_view_owner`、`ops_migrate`、`ops_loader`、`bi_reader`、`mb_runtime`）与最小授权（`ops_view_owner` 按 10 表白名单）→ 导入 `ops_dw`、`ops_report`、`mb_app`（含 `003_snapshot_batch` 与 `snapshot_batch` 行；DEF-07 白名单后由 `_pregrant_view_owner_for_restore` 在导入 `ops_report` 前以 root 对 `ops_dw` 10 表逐表 `GRANT SELECT`，防 `ERROR 1356`）→ 重放备份授权并核对结构/行数/DEFINER/权限 → 启动 Metabase → 重绑分析源端口并重设 `bi_reader` 密码 → 校验。任何一步失败停止，旧环境保持可用。

### 5.3 “不读旧库”的验证设计

1. **物理隔离**：恢复实例使用独立端口（`13327`/`13001`）与独立数据目录（`instances/restore01/...`），不覆盖旧库；旧实例保留不覆盖，便于比对。
2. **连接可证**：`restore` 报告记录 `source_instance.source_only_from_backup_package=true`、`source_instance_datadir_read=false` 等字段；Metabase 数据源端口字段 `datasource_port_after_rebind=13327`；在恢复库执行 `SELECT @@port` 等；默认报告只写 `<home>/evidence`，`-WriteRepoEvidence` 才写仓库脱敏副本（阶段 3 整改，归档的 `-NoRepoEvidence` 旧参数不再使用）。
3. **数据对账**：库表行数、版本号、`published_snapshot` 指针、`snapshot_version` 状态/计数、`import_batch`、`snapshot_log`、聚合结果与备份前一致；M02/M04 锚点（06-01 周数字、补录后版本与清单）重验；若用“旧库没关”验证，停旧库后数字应不变。
4. **权限复核**：恢复后重跑 `verify-permissions.ps1 -RunId restore01`，确认 `bi_reader` 仍只能读 `ops_report` 视图、`ops_view_owner` 仅 10 表白名单且 DEFINER 仍为 `ops_view_owner`，没有因恢复放宽；归档 `restore01` 为 107/0、110/110；整改后 `restore01`（`review03` 备份）上 `verify_permissions --run-id restore01 --port 13327` **126/0 `passed=true`**（白名单矩阵 + `raw_event`/`reject_row`/`schema_migration` 负向用例），`verify_metabase --access-only` 110/110；恢复流程以 `_pregrant_view_owner_for_restore` 预授 `ops_dw` 10 表修复 DEF-07 回归（`ERROR 1356`，`view_owner_pregrant` PASS）。
5. **切换与回滚**：验证通过才把“正式连接”指向恢复目标；失败则切回旧库（旧库未动）；清理旧库前留存证据与签字。

### 5.4 恢复流程与失败处理（摘要，详见 `runbook.md`）

- 备份：`backup.ps1` 拒绝存在 `started` 批次的实例，默认**停 Metabase、MySQL 保持运行**（`status=mysql_only`、`metabase_stopped_for_backup=true`，`-RestartMetabase` 才重启），用 `mysqldump` 导三库（含 `snapshot_batch`、`snapshot_log`）到 `<home>/backups/<run>/<backup_id>/`（`dumps/`、`grants/`、`recovery/`、`manifest.json`），恢复包/密钥不入仓库；终版 `review03` 备份：`backup_id=20261229T031433Z`、6.38 s、`manifest_sha256=bef14f6a…`、dumps ops_dw 27,112,457 B / ops_report 37,864 B / mb_app 5,010,754 B、行数 107,018/0/6,329（13 表/0 表/201 表）、quiesce 0/0、read_only on/verified/released、密钥 sha256 `a941aca0…`、`root_password_included=false`、`metabase_stopped_for_backup=true`、包在 `<home>/backups/review03/20261229T031433Z/`；证据 `evidence/M10/backup-20261229T031433Z.json`、`backup-manifest.json`、`backup-grants-*.txt` 已入仓；R2 恢复 `restore01`：默认首跑仅作对照（R1 归档 120.81 s、`written=false`），`-WriteRepoEvidence` 终跑 `restore_seconds=168.32`（三库 root 导入、grants 2/20/1/10/1、full verify 291/291、`validate` 1175/0/0、`verify_permissions` 126/0、`access-only` 110/110、`restore-ui` 389/389 23 图、`stop` 残余 0）、`evidence/restore-restore01.json` 19,556 B 已入仓。
- 恢复：`restore.ps1` 取最新含 `manifest.json` 的备份（或 `-BackupDir` 指定），校验文件 SHA256/大小、JAR sha256 与密钥指纹后恢复到独立目标；先重建定义者与账号再导入；任一步失败停止并不切换正式环境，旧库保持可用；`-SkipMetabaseRebind`/管理员凭据缺失时重绑与校验标 `skipped_*` 不失败。阶段 3 起默认只写 `<home>/evidence`，`-WriteRepoEvidence` 才写仓库脱敏副本（归档为 `-NoRepoEvidence` 旧参数）。
- 验证：行数、聚合、版本/指针/`snapshot_log`/`snapshot_batch`、权限、看板；记录恢复耗时与备份校验结果。归档（整改前）`restore01` 实测 `total_seconds=120.92`（`-From review01`；`verify_metabase` 291/291、`validate` 1171/0、`verify_permissions` 107/0、`access-only` 110/110、精简浏览器 289/289）；终版 `restore01` 实测终跑 `restore_seconds=168.32`（默认首跑仅作对照（R1 归档 120.81 s、`written=false`）；三库 root 导入、grants 重放 2/20/1/10/1 无失败、行数/视图/definer/授权检查全 PASS、`datasource_port_after_rebind=13327`、`source_instance_db_read=false`、full verify 291/291（v3/big：10507 工单/29826 事件/9 周）、`card_count=59`/`dashboard_count=3` 含 OSS 示例、warnings=1（root `SET_ANY_DEFINER` 回退成功）、`validate` 1175/0/0、`verify_permissions` 126/0、`access-only` 110/110、精简 `restore-ui` 389/389 23 图（`layout_1366 33/33`、`full_bottom 5/5`、`shot_non_blank 23/23`、锚点与 06-01/S1 7 行/07-20/03-04/K1→`/dashboard/9?week=2026-06-01&site=全部&team=全部` 一致、viewer 只读）、`stop` 残余 0、全机无残留）。
- 清理：仅在验收签字后清理旧目标/临时目录；清理脚本与范围以 README 为准，先核对路径再删除。

### 5.5 可能的深挖

- **“如果恢复脚本默认恢复到原库名怎么办？”** 当前实现不是同库恢复：`restore.ps1` 使用新实例/新端口（默认 `13327`/`13001`）与新 datadir，且只读备份包；验收时停旧实例/确认旧端口不可达后再刷新看板，证明不读旧库（见 `runbook.md` §8.3）。
- **“恢复后 Metabase 还是旧的连接？”** 这是典型假恢复：`restore.ps1` 第 8 步用 `src/rebind_datasource.py` 显式改数据源端口并重设 `bi_reader` 密码，再独立 `GET /api/database/<id>` 核端口；证据中记录 `datasource_port_after_rebind` 与恢复库 `@@port`。
- **“密码/密钥怎么处理？”** 数据库/Metabase 凭据与 `MB_ENCRYPTION_SECRET_KEY` 保存在运行根 `<home>/secrets/`（`credentials.json`、`metabase_admin.json`、`metabase_users.json`），恢复要求相同 JAR 与同一密钥（校验密钥指纹）；备份的 `recovery/credentials.backup.json` 不含 MySQL root 明文；均不写进仓库/证据。
- **“为什么不直接 `DROP DATABASE` 后导入？”** 破坏旧库、无法比对、失败没有退路；独立目标 + 验证后切换更安全，也满足“恢复不读旧库”的证明要求。

### 5.6 证据线索（R2 复验）

- 步骤：`docs/runbook.md`（备份/恢复/回滚/清理）；`docs/third-party.md`（版本与来源）。
- 步骤：`docs/runbook.md`（备份/恢复/回滚/清理）；`docs/third-party.md`（版本与来源）。
- 实现：`scripts/backup.ps1`、`scripts/restore.ps1`（默认不写仓库，`-WriteRepoEvidence` 写仓库）、`src/rebind_datasource.py`、`src/verify_metabase.py`、`scripts/verify-permissions.ps1`、`scripts/setup-metabase.ps1`；归档 `evidence/restore-restore01.json`（18,612 B，整改前）与 `evidence/M10/restore-ui/`；终版：`evidence/restore-restore01.json`（19,556 B，`-WriteRepoEvidence` 终跑 168.32 s）、`evidence/M10/backup-20261229T031433Z.json`、`backup-manifest.json`、`evidence/M10/restore-ui/`（389/389、23 图、26 文件：23 图 + 3 文本）、`evidence/M02/validate-big.json`（1175/0/0）、`evidence/M08/verify-permissions.json`（126/0）；`-WriteRepoEvidence` 双向已验（默认不写、显式写入；`scripts/restore.ps1` 默认只写 `<home>/evidence`）。

## 附加追问（高概率被问到，简短答法）

| 追问 | 一句话回答 | 证据 |
|---|---|---|
| 为什么守恒恒成立？ | 开放数只在 `CREATE`(+1)/`REOPEN`(+1)/`RESOLVE`(−1，且仅 OPEN 合法) 时变化，`REPLY` 不变；周内状态事件全部计入、边界外排除，故 `期末=期初+新增−解决+重开` 对每个分组恒成立；任何差异都指向排序/边界/非法转换/重复/版本混用。 | `state-machine.md` 守恒证明；`metrics.md` §6；守恒校验表 |
| 为什么不用纯 SQL 视图直接从原始事件算，而要多一层快照？ | 版本保留、回滚、发布原子性、历史可追溯需要按版本物化；看板性能与一致性也更稳；视图负责“按当前版本展示”。 | `metrics.md` §1.3、§5；迁移与视图 |
| 时区怎么保证不乱？ | 输入带偏移→统一 UTC `DATETIME(6)` 存储；周界按北京时间周一 00:00 定义后换算 UTC；展示转北京时间且只转一次；用显式 `+08:00`/`+00:00` 偏移避免依赖时区表。 | `metrics.md` §1.1、§10.2；边界测试 |
| 为什么固定 Metabase v0.66.3 且不改源码？ | 满足“原版 OSS、可信版本、不引入二次开发风险”；配置与看板通过 `setup-metabase.ps1` 重建；升级需重新验证。 | `third-party.md`；`runbook.md` |
| 为什么只监听 127.0.0.1？ | 本机单机演示/验收，减少暴露面；运行数据不落仓库；如需远程访问是范围外，需另做安全评估。 | `scope.md`；`runbook.md` |
| 真实性能/测试通过了吗？ | **终版（2026-12-28/29）**：离线 153 项 / 10.380 s（`evidence/tests/offline-unittest.txt`；`autocrlf=true` 新 clone 13.885 s，`evidence/tests/autocrlf-clone.txt`；`--require-hashes` 四包安装 `evidence/tests/requirements-hash-install.txt`）、矩阵 13 组 0 失败、`validate` golden 376 / late 394 / big 1060→1175、`verify_permissions` 126/0、`--access-only` 110/110、M09 `review03` 846/846（50 图非白 50/50、布局 110/110）、M07 `m07` 1403/1403（662.17 s）、`restore01` 终跑 168.32 s（R1 归档默认首跑 120.81 s，仅对照）、`restore-ui` 389/389（23 图）。性能：`S1` 改 V10（单 base 聚合+周下推）并精简 10 列；Q1 `latest` 中位 **663.41 ms**（旧 12 列同窗口 1876.4 ms→2.83×）、Q1b 显式 06-08 中位 **28.17 ms**（旧基线 1859.78 ms→66.02×）、Q2 `F2` 4181 行中位 **106.37 ms**（`m10-perf-review03-20261229T031415Z`，`evidence/M10/perf.md`/`perf.json`，Q1/Q1b 36/36、Q2 14/14）。归档（整改前）旧基线 1845.5/97.5 ms、M09 `review01` 640/640、M07 旧 1187/1187 仅作对照。 | 归档 `evidence/tests/offline-unittest.txt`（旧）、`evidence/qa/fixture-matrix.json`；终版 `evidence/tests/`（3 文件：`offline-unittest.txt`、`requirements-hash-install.txt`、`autocrlf-clone.txt`）、`evidence/qa/fixture-matrix.json`、`evidence/M10/perf.*`、`evidence/M05/m05-b10-filter-empty.json`、`evidence/M09/`、`evidence/M07/`、`evidence/restore-restore01.json`、`REVIEW.md` |
| 第三方 JAR 验签了吗？ | Metabase 官方未提供独立校验文件（多个官方路径 404），仅按官方下载地址、JAR 内部版本信息与记录 SHA256；MySQL MD5 与官方一致，PGP `.asc` 已下载但本机无 gpg，**未验签**；JDK SHA256 与 Adoptium API 摘要一致（未做签名验证）；均已如实记录。 | `third-party.md`；`versions.lock` |
| 合成数据能说明什么/不能说明什么？ | 能验证口径、边界、守恒、版本、权限、恢复与 UI 流程；不能推断真实团队/个人绩效，也不代表生产数据规模下的性能。 | `weekly-review.md`；`scope.md` |

## 回答红线（避免过度承诺）

1. **不编造实测**：只引用 `docs/uat.md` 与 `evidence/` 终版记录；区分“归档（整改前）”与“终版（阶段 3 整改后）”；无独立截图/画面的三项说明等价覆盖证据（`pending` 周→矩阵 `pending_only` 与 07-20/03-04 界面；golden-only v1→`validate golden` 与 M07；M07 回滚后 UI→`validate`/`verify`/`snapshot_log` API 断言）。
2. **区分设计 vs 已实现**：脚本名、参数、路径以 `README`/仓库实际为准（阶段 3：默认不写仓库、`-WriteRepoEvidence`、`collect_evidence`、`ops_view_owner` 10 表白名单、`snapshot_batch`、V10）；已实现处给文件/入口与证据路径；验收结论以 `REVIEW.md` 登记为准（终版 PASS 10 / FAIL 0 / BLOCKED 0 / NOT_RUN 0），独立验收由验收人另行复现。
3. **不夸大安全**：Metabase JAR 未独立验签、MySQL `.asc` 未验签、仅本机监听；如实说明限制与补偿（官方来源、记录哈希、本机范围）。
4. **不混淆口径**：首响≠解决；重开不重置首响；积压龄≠超时长度；解决/重开是次数；旧周结转不进本周首响分母但进超时清单；零分母不写 100%。
5. **不把合成当真实**：所有示例数字均标注合成夹具，不用于绩效评价。
6. **不越权/不改数据**：权限结论以正反例实测为准；发现权限或数据问题，走修复/重导入/回滚流程，不手改正式表或绕过权限。

## 证据索引（归档证据 + 终版）

| 追问 | 主要文档 | 代码/SQL（实际路径） | 验收项 | 证据 |
|---|---|---|---|---|
| 迟到数据/版本 | `state-machine.md`、`metrics.md` §5、`weekly-review.md` §3 | `scripts/import.ps1`、`scripts/rollback.ps1`、`src/load.py`、`src/snapshot.py`、`src/rules.py`、`sql/migrations/{001_schema,002_snapshot_log,003_snapshot_batch}.sql`、`sql/views/` | M04、M07 | 归档 `evidence/M02/`、`evidence/M07/`（旧 v4 语义留档）；终版 `m07` attempt16：回滚 3→2→1、`snapshot_log` 6 行 `log_id [1,2,4,5,6,7]`、v4=12 事件/7 工单/3 周、06-08 期初4/新增2/解决0/重开0/期末6/首响 `0/1 = 0.00%`/待定1（EXTRA-1）/超时4（A,D,E,F）、validate/verify 逐项通过（`evidence/M07/m07-summary.json` 等 70 文件） |
| 分母/首响 | `metrics.md` §3.6–3.7、§4；`weekly-review.md` §2.3 | `sql/views/`、`sql/cards/`（K1–K8、T1、T2、S1）、`tests/`、`src/qa_fixture_matrix.py`、`src/validate.py`、`src/perf_probe.py` | M02、M05、M10 | 归档 `evidence/M02/`、`evidence/M05/`、`evidence/M09/`；终版 `evidence/M10/perf.md`/`perf.json`（V10 最终基线 Q1 663.41 ms、Q1b 28.17 ms、Q2 106.37 ms）、`evidence/M05/m05-b10-filter-empty.json`（B10 `review03` 34/34）、`evidence/M09/`（`review03` 846/846、50 图非白 50/50、布局 110/110）、`evidence/qa/fixture-matrix.json`（13 组 0 失败）、`evidence/M02/validate-{golden,late,big}.json`（376/394/1060） |
| 发布原子性 | `state-machine.md`、`metrics.md` §5、§7.5 | `scripts/import.ps1`、`src/load.py`、`src/rules.py`、`src/snapshot.py`、`sql/migrations/{001_schema,002_snapshot_log,003_snapshot_batch}.sql` | M03、M04、M06、M07 | 归档 `evidence/M02/`、`evidence/M03/`、`evidence/M06/`、`evidence/M07/`；终版 `m07` attempt16 中断/回滚/回滚后再导入（1403/1403，`evidence/M07/` 70 文件）；主实例 `review03`：`validate` golden 376 / late 394 / big 1060 → 7 批后 1175/0/0（`evidence/M02/validate-big.json`）、batch 4–7 拒绝/重复（`evidence/M03/`、`evidence/M06/`） |
| 权限叠加 | `scope.md`、`metrics.md` §7.4、`runbook.md` | `scripts/verify-permissions.ps1`、`scripts/setup-metabase.ps1`、`src/setup_access.py`、`src/verify_permissions.py`、`src/verify_metabase.py` | M08 | 归档 `evidence/M08/`（整改前 5 文件）；终版 `evidence/M08/` 3 文件（`setup-metabase.json`、`verify-metabase-access.json`、`verify-permissions.json`）：`verify_permissions` `review03` 与 `restore01` 均 126/0、`--access-only` 110/110；`evidence/M09/` 与 `evidence/M10/restore-ui/` 页面侧 viewer 只读（846/846、389/389） |
| 恢复不读旧库 | `runbook.md`、`third-party.md` | `scripts/backup.ps1`、`scripts/restore.ps1`、`src/rebind_datasource.py`、`src/verify_metabase.py`、`src/setup_metabase.py` | M10 | 归档 `evidence/restore-restore01.json`（18,612 B）、`evidence/M10/`（归档备份/恢复/restore-ui）；终版：`evidence/M10/backup-20261229T031433Z.json`、`backup-manifest.json`、`backup-grants-*.txt`（`review03`，`20261229T031433Z`、6.38 s）、`evidence/restore-restore01.json`（19,556 B，终跑 168.32 s；默认首跑仅作对照（R1 归档 120.81 s、`written=false`））、`evidence/M10/restore-ui/`（389/389、23 图、26 文件：23 图 + 3 文本）、`evidence/M10/restore-restore01-*.json` 与 `perf` 同目录；full verify 291/291、`validate` 1175/0/0、`verify_permissions` 126/0、`access-only` 110/110、`stop` 残余 0、`source_instance_db_read=false`；含 DEF-07 回归 `ERROR 1356` 与预授修复 |
| 第三方与许可 | `third-party.md`、`versions.lock`、`LICENSE`、`.gitattributes`、`config/requirements.txt` | 版本锁定、哈希、行尾规则、依赖哈希 | M01 | `versions.lock`、`evidence/M01/`（`preflight` `review03` PASS=23/FAIL=0/WARN=1/INFO=5）、`LICENSE`（MIT）、`.gitattributes`、`config/requirements.txt`（四包固定版本 + wheel sha256）、`provision-runtime.ps1`（`--require-hashes` 重建/`--VerifyOnly`）；`REVIEW.md` RISK-01 |
