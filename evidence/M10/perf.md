# M10 性能基线证据：Q1 周报汇总（S1） / Q2 跟进清单（F2）

- run_id: m10-perf-review01-20261228T064414Z；生成时间 (UTC): 2026-12-28T06:44:14Z
- 实例: review01（状态 running；MySQL 8.4.7 @ 127.0.0.1:13326；Metabase v0.66.3.4 @ 127.0.0.1:13000）
- 数据: fixture big（seed 20260601，Big 规模夹具：8 个完整周 + 10,500 个随机 ticket key + golden/late 内嵌 + 手工边界单）；快照 v3，data_cutoff=2026-07-20T00:00:00+08:00；9 周 = 8 完整周 + 1 部分周（2026-07-20）
- 目标周（Q1/Q2 采集条件）: week=latest → 2026-07-20（2026-07-20~2026-07-26，部分周）；site=全部、team=全部
- 采集方法: 单个 bi_reader 连接顺序执行（ops_report 视图，与卡片同路径）；每条查询先 1 次 warm-up（记录但不计入），再 5 次计时（Python perf_counter，含 execute + fetchall，单位 ms）；另各做 1 次 SHOW SESSION STATUS 差值执行。EXPLAIN / EXPLAIN ANALYZE / EXPLAIN FORMAT=JSON 以 ops_migrate 执行（原因见“限制与备注”）。
- 结果校验: 对照 fixtures/big/expected.json（Q1 校验全体/站点守恒、首响达标率与合计；Q2 校验行数、超时未响应/待定计数、分站点行数与超时数、唯一性与排序）。

## 1. 核心耗时与结果

| 查询 | 说明 | 行数 | warm-up (ms) | 5 次耗时 (ms) | 中位数 | 均值 | 最小 | 最大 | 校验 |
| --- | --- | ---: | ---: | --- | ---: | ---: | ---: | ---: | --- |
| Q1-S1-weekly-summary | Q1 S1 周报汇总（全体+3 站点+3 团队） | 7 | 1340.8 | 1392.1 / 1845.5 / 1977.6 / 1875.8 / 1640.0 | **1845.5** | 1746.2 | 1392.1 | 1977.6 | pass（34/34） |
| Q2-F2-followup-list | Q2 F2 跟进清单（期末开放工单 4181 行） | 4181 | 114.2 | 103.6 / 108.2 / 86.4 / 97.5 / 97.2 | **97.5** | 98.6 | 86.4 | 108.2 | pass（13/13） |

- 结果 SHA-256（有序行规范化 JSON）: Q1 77e2cccce49154a3…，Q2 890ff8e8a98464d8…；计时各次结果 SHA 一致: Q1 True，Q2 True。
- Q1 结果摘要: 全体 期初/新增/解决/重开/期末 = 4180/1/0/0/4181，全体首响达标率 暂无到期样本（分子/分母 0/0）；7 行合计（全体+3 站点+3 团队）期初 12540。
- Q2 结果摘要: 首行 helpdesk:A，末行 email:T-00259；超时未响应=是 1473 行、待定 1 行；分站点 {"华东站点": 1428, "华北站点": 1383, "华南站点": 1370}。

## 2. 执行计划与瓶颈

### Q1-S1-weekly-summary — 主管周报汇总（S1）：站点/团队守恒校验与首响达标率

- 索引使用: ps → PRIMARY(—)，const，key_len=1，rows_est=1；p → PRIMARY(snapshot_version, week_start)，eq_ref，key_len=11，rows_est=1；wt → PRIMARY(snapshot_version, week_start, source, ticket_id)，ref，key_len=11，rows_est=3327；p → PRIMARY(snapshot_version, week_start)，ref，key_len=8，rows_est=9；w2 → PRIMARY(—)，ref，key_len=8，rows_est=5
- 会话计数增量（单次执行，bi_reader）: Innodb_rows_read=1275309，Handler_read_key=142162，Handler_read_next=1275273，Created_tmp_tables=14，Sort_scan=1，Sort_rows=7，Select_scan=4（未列出的计数为 0 或未变化；Handler_*/Select_*/Created_tmp_*/Sort_* 为会话级；Innodb_rows_read 为 InnoDB 全局计数，可能含同实例其他会话行读）
- 【medium】冗余执行：f 视图被 3 路 UNION ALL 各评估一次: S1 的 f CTE 是 ops_report.v_weekly_summary 的单周筛选，但 grp 的 3 个 UNION ALL 分支各自引用 f，MySQL 对 f 的视图评估重复 3 次（EXPLAIN 中 id=15/20/25 三组派生表各自物化 81 桶视图并各扫 wt rows_est=3327；EXPLAIN ANALYZE 每组 Materialize 81 行、Nested loop left join 实际约 4.7 万行）；单次视图评估+分组约 0.45-0.7s（单 base 探针实测），3 次叠加即构成约 1.5-2.0s 基线（本次 5 次中位数 1845 ms、范围 1.39-1.98s）。会话级计数 Handler_read_next=1275273（≈3× 单周 425k）、Select_scan=4；Innodb_rows_read（全局计数）=1275309，含实例其他会话并发，仅作量级参考。
  - 建议: 把 f 改为单次评估（单 base 聚合），grp 三路只做轻量输出；探针 V7 在 latest 周中位数约 582.7 ms（约 3.17×），06-08 完整周约 526.4 ms（约 2.87×），结果均与原 S1 逐行逐列一致。（预期收益: latest 约 3.17×（≈1.85s → ≈0.58s）；显式完整周配合下推约 56.92×（见下一条）；代价: 仅改 sql/cards/S1_conservation.sql 的 SQL 结构；不改 schema/索引/视图/卡片参数；需重跑夹具校验。）
- 【medium】周过滤未下推进视图：sel JOIN + 标量子查询/CASE 使 v_weekly_summary 全量 81 桶物化: sel JOIN 让优化器无法把 s.week_start 常量下推到视图内部；无论 week=latest 还是显式日期，视图都按全部 9 周 × 9 站点/团队组合物化后再过滤（EXPLAIN ANALYZE 显示 Materialize 81 行、Nested loop left join 实际扫描约 4.7 万行 weekly_ticket 级数据）。显式周时 S1 的 CASE/标量子查询谓词同样无法下推。
  - 建议: 显式周：把周谓词写成可下推的 DATE_SUB(DATE({{week}}), INTERVAL WEEKDAY(DATE({{week}})) DAY) 字面量表达式（OR 形式 V10），06-08 完整周从约 1510.2 ms 降到约 26.5 ms（约 56.92×）。latest：V10 约 463.6 ms（约 3.98×）、V7 约 582.7 ms（约 3.17×），二者差异在实例噪声内。推荐统一采用 V10（一套 SQL 同时覆盖 latest 与显式周；显式周收益极大，latest 与 V7 同量级、多次采集互有高低）；若只关心 latest 且希望结构最简/稳定，V7 为备选；两段式（应用层先解析 latest 为具体周）为备选方案。两种探针结果均与原 S1 逐行一致。（预期收益: 显式完整周约 56.92×（≈1.51s → ≈0.03s）；latest 约 3.2-4.0×（≈1.85s → ≈0.46-0.58s）；代价: 仅 S1 卡片 SQL 重写；若做两段式（应用层预解析 latest）需改卡片参数绑定（备选，不在本轮范围）。）
- 【low】视图内 weekly_ticket 的索引选择与中间结果物化（次要）: 视图在 81 桶全量评估时 weekly_ticket 走 PRIMARY 前缀 (snapshot_version, week_start)（完整列 snapshot_version, week_start, source, ticket_id；EXPLAIN: ref, key_len=11, rows_est=3327）再按 site/team 过滤；已存在的 ix_weekly_ticket_summary 未被选中。早前同实例 inline 等价索引提示实验显示强制 ix_weekly_ticket_summary 对 81 桶视图级 JOIN 仅约 20% 收益（200ms → 158ms），远小于消除 3× 冗余与周下推的收益。
  - 建议: 本轮不改视图/索引；现有 ix_weekly_ticket_summary 已覆盖 Q2，Q1 的 20% 级索引收益不值得引入视图变更与回归风险。若未来数据量 ×10 再评估。（预期收益: 约 20%（次要，非本轮建议）；代价: 需改视图定义并回归，收益有限）
- 【info】临时表与排序: S1 每次执行创建约 14 个临时表（3 路 CTE 分支 + 视图物化），无落盘临时文件迹象（Created_tmp_disk_tables=0）；结果仅 7 行，最终排序开销可忽略。
  - 建议: 无需单独处理；S1 重写后临时表数量会显著下降。（预期收益: 随重写自然减少；代价: 无）

### Q2-F2-followup-list — 跟进清单（F2）：期末开放工单明细（含超时未响应口径）

- 索引使用: ps → PRIMARY(—)，const，key_len=1，rows_est=1；s → uq_site_name(—)，index，key_len=258，rows_est=3；wt → ix_weekly_ticket_summary(snapshot_version, week_start, site_code, team_code)，ref，key_len=77，rows_est=1194；t → PRIMARY(—)，eq_ref，key_len=66，rows_est=1；p → PRIMARY(snapshot_version, week_start)，ref，key_len=8，rows_est=9；w2 → PRIMARY(—)，ref，key_len=8，rows_est=5
- 会话计数增量（单次执行，bi_reader）: Innodb_rows_read=10696，Handler_read_key=31，Handler_read_next=10691，Created_tmp_tables=3，Created_tmp_files=3，Sort_merge_passes=4，Sort_scan=1，Sort_rows=4181，Select_scan=1（未列出的计数为 0 或未变化；Handler_*/Select_*/Created_tmp_*/Sort_* 为会话级；Innodb_rows_read 为 InnoDB 全局计数，可能含同实例其他会话行读）
- 【none】计划合理：ix_weekly_ticket_summary 过滤 + 单周 4181 行排序: F2 以 ix_weekly_ticket_summary 过滤 weekly_ticket（EXPLAIN: ref, key_len=77, rows_est≈1194），派生 sel 仅 1 行、视图周过滤生效；会话级 Handler_read_next=10691、Handler_read_rnd_next=11（共约 1.07 万行）。5 次计时中位数 97.5 ms、最大 108.2 ms，远低于 500ms 阈值。
  - 建议: 无需额外索引/改写；保留基线。（预期收益: None；代价: None）
- 【info】filesort 落盘：4181 行排序产生多轮归并与临时文件（可接受）: F2 的 ORDER BY priority ASC, backlog_age_minutes DESC, ticket_code ASC 无法走索引（backlog_age_minutes 是基于 period_end 的派生值）；EXPLAIN 顶层 Using temporary; Using filesort，会话计数每次约 3 个临时文件、Sort_merge_passes=4，说明默认 sort_buffer_size=256.0 KiB 下发生多轮归并落盘。但服务端总耗时约 97.5 ms（4181 行），可接受。
  - 建议: 不调 sort_buffer_size、不改查询：4MB 档探针实测收益不稳定（约 97-131ms 噪声区间），且需全局/会话级配置变更；4181 行/约 98 ms 在可接受范围。若未来单周工单量 ×10 再评估。（预期收益: 不显著（实测噪声内）；代价: 改配置需重启/会话设置，收益不确定；本轮不改）

## 3. 优化探针（仅测量，未改仓库 SQL）

基线: Q1 latest 中位数 1845.5 ms；Q1 显式周 2026-06-08 原 S1 单次 1510.2 ms（结果校验 pass）。

| 变体 | 周参数 | 行数 | 与原 S1 逐行一致 | 3 次耗时 (ms) | 中位数 | 相对基线 | wt 访问（EXPLAIN，估算） |
| --- | --- | ---: | --- | --- | ---: | ---: | --- |
| P1-single-base | latest | 7 | True | 579.1 / 582.7 / 737.1 | 582.7 | 3.17× | PRIMARY / key_len=11 / rows_est=3327 / Using where |
| P1-single-base | 2026-06-08 | 7 | True | 766.1 / 526.4 / 477.3 | 526.4 | 2.87× | PRIMARY / key_len=11 / rows_est=3327 / Using where |
| P2-single-base-week-pushdown | latest | 7 | True | 443.2 / 463.6 / 550.8 | 463.6 | 3.98× | PRIMARY / key_len=11 / rows_est=3327 / Using where |
| P2-single-base-week-pushdown | 2026-06-08 | 7 | True | 22.1 / 26.5 / 27.0 | 26.5 | 56.92× | PRIMARY / key_len=11 / rows_est=3327 / Using where |

- V7 = 单次 base + COALESCE(CASE, 标量子查询) 周谓词；V10 = 单次 base + OR 形式（latest 走标量子查询、显式周走 DATE_SUB(DATE({{week}}), INTERVAL WEEKDAY(DATE({{week}})) DAY) 可下推表达式）；两者 SELECT 列/顺序/排序与 S1 完全一致，以 bi_reader 执行。

## 4. 结论与建议

**结论**: Q1 周报汇总存在明确但非阻断的瓶颈（S1 基线中位数 1845 ms：3× 冗余视图评估 + 周过滤未下推）；Q2 跟进清单计划合理、延迟低（中位数 98 ms，走 ix_weekly_ticket_summary，filesort 落盘但可接受）。结论：Q2 满足 <500ms 预期；Q1 约 1.85s 超出 500ms 但为纯只读分析卡片，无需新增索引/改视图，仅重写 S1 卡片 SQL 即可显著改善（探针 latest ≈464-583 ms、完整显式周 ≈27 ms，逐行一致）。

- Q1 瓶颈: S1 的 f（v_weekly_summary 单周筛选）被 3 路 UNION ALL 各评估一次；sel JOIN + 标量子查询/CASE 使周过滤无法下推进视图，单周也要物化 81 桶（9 周 × 9 站点/团队）。二者叠加构成 1845 ms 基线（会话级 Handler_read_next≈1275273 ≈ 3× 单周 425k 行；Innodb_rows_read 为全局计数≈1275309，含其他会话并发）。
- Q2: 无明确瓶颈：ix_weekly_ticket_summary 过滤单周，会话级 Handler_read_next≈10691、Handler_read_rnd_next≈11（共约 1.07 万行）；4181 行 filesort 有落盘归并（Sort_merge_passes≈4）但耗时约 98 ms，可接受。
- 无需新增索引: 本轮只记录基线，未新增/修改任何索引、视图、schema、卡片 SQL 或服务配置。Q2 计划合理、无需额外索引；Q1 的唯一明确瓶颈是 S1 查询结构（3× 视图评估 + 周过滤未下推），优化方式是改写 S1 卡片 SQL（无需新索引）。
- Q1 建议（仅 SQL 重写，待 lead 决定）: 单次评估 f（单 base 聚合 + 3 路输出）；显式周使用可下推的字面量周表达式。推荐统一采用 V10（一套 SQL 覆盖 latest 与显式周）；若只关心 latest 且希望结构最简，V7 为备选。 探针: latest → V7 中位数 582.7 ms（3.17×）；显式完整周 → V10 中位数 26.5 ms（56.92×）；latest → V10 中位数 463.6 ms（3.98×）。显式周必须用可下推表达式（V10：显式周 ≈0.03s，约 56.92×；V7 显式周仍 ≈0.53s，约 2.87×）。latest：V10 ≈0.46s（3.98×）、V7 ≈0.58s（3.17×），二者差异在实例噪声内。推荐统一用 V10（显式周收益极大；latest 同量级，多次采集互有高低）；若只关心 latest 且偏好最简结构可选 V7；两段式（应用层先解析 latest 为具体周）为备选。
- Q2 建议: 无需额外索引/改写，保留基线（中位数 97.5 ms，4181 行，走 ix_weekly_ticket_summary）。
- 次要观察（本轮不做）: 视图内 weekly_ticket 在 81 桶全量评估时走 PRIMARY 而非 ix_weekly_ticket_summary：强制索引约 20% 收益，需改视图，不建议本轮做。；调整 sort_buffer_size 对 Q2 filesort 收益不稳定且需全局配置变更，不建议。；绕过视图直接聚合 ops_dw.weekly_ticket：探针显示并不更快（≈282-475ms 且需迁移/新授权），不支持。
- 待 lead 决定: 是否在 M10 之后单独立项重写 S1 卡片 SQL（推荐统一 V10；仅 latest 场景可用更简的 V7）？本任务不自行修改；如需立即改，请 lead 指示与验收口径。

## 5. 环境

| 项目 | 值 |
| --- | --- |
| OS | Windows-11-10.0.26200-SP0 |
| CPU | 13th Gen Intel(R) Core(TM) i5-13500HX（20 逻辑核，标称 2688 MHz） |
| 内存 | 15.7 GiB 总 / 2.44 GiB 可用 |
| Python | 3.13.4（CPython；PyMySQL 1.2.4） |
| MySQL | 8.4.7 / MySQL Community Server - GPL；port 13326；server_uuid cf5e53be-0283-11f2-8a11-644ed7084b60 |
| MySQL 关键变量 | innodb_buffer_pool_size=268435456（256.0 MiB，1 instances）；max_connections=60；tmp_table_size=16.0 MiB；max_heap_table_size=16.0 MiB；sort_buffer_size=256.0 KiB；join_buffer_size=256.0 KiB |
| Metabase | v0.66.3.4（hash 109866b, date 2026-12-24）；/api/health → HTTP 200 {"status": "ok"} |
| 数据快照 | snapshot_version 3；published [{"singleton_id": 1, "snapshot_version": 3, "published_at_utc": "2026-12-28T06:04:31.771755", "published_by_batch": 3}]；data_cutoff=2026-07-20T00:00:00+08:00；周数 9（完整 8 + 部分 1） |
| 表行数 | ticket_event=29826；weekly_ticket=47241；weekly_period=15；snapshot_version=3；distinct 工单键=10507；weekly_ticket 最新周 2026-07-20 行数 10507，SUM(open_at_end)=4181 |

索引（SHOW INDEX）

| 表 | 索引 | 列（按顺序） | 唯一 | 类型 |
| --- | --- | --- | --- | --- |
| weekly_ticket | PRIMARY | snapshot_version, week_start, source, ticket_id | 是 | BTREE |
| weekly_ticket | fk_wt_site | site_code | 否 | BTREE |
| weekly_ticket | fk_wt_team | team_code | 否 | BTREE |
| weekly_ticket | ix_weekly_ticket_followup | snapshot_version, week_start, is_overdue_unreplied, site_code, team_code, priority | 否 | BTREE |
| weekly_ticket | ix_weekly_ticket_pending | snapshot_version, week_start, is_first_reply_pending, site_code, team_code | 否 | BTREE |
| weekly_ticket | ix_weekly_ticket_summary | snapshot_version, week_start, site_code, team_code | 否 | BTREE |
| weekly_period | PRIMARY | snapshot_version, week_start | 是 | BTREE |
| weekly_period | ix_period_week | week_start | 否 | BTREE |
| ticket_event | PRIMARY | event_pk | 是 | BTREE |
| ticket_event | fk_event_site | site_code | 否 | BTREE |
| ticket_event | fk_event_team | team_code | 否 | BTREE |
| ticket_event | ix_ticket_event_batch | batch_id | 否 | BTREE |
| ticket_event | ix_ticket_event_ticket_time | source, ticket_id, occurred_at_utc, event_id | 否 | BTREE |
| ticket_event | ix_ticket_event_time | occurred_at_utc | 否 | BTREE |
| ticket_event | uq_ticket_event_key | source, event_id | 是 | BTREE |

- 快照一致性: {"ticket_event_rows": 29826, "expected_event_count": 29826, "event_count_matches_expected": true, "ticket_keys_distinct": 10507, "expected_ticket_count": 10507, "ticket_count_matches_expected": true, "latest_week_matches_expected": true}

## 6. 产物与复现

- 脚本: src/perf_probe.py（仅标准库 + 运行时 PyMySQL；只读；不修改仓库 SQL/视图/索引）
- 证据: evidence/M10/perf.json（完整机器可读结果）、evidence/M10/perf.md（本文件）
- 复现（仓库根目录，PowerShell）: $env:PYTHONUTF8='1'; python src/perf_probe.py --db-port 13326 --run-id review01 --out evidence/M10/perf.json
- 前提: review01 实例运行中（MySQL 127.0.0.1:13326、Metabase 127.0.0.1:13000），已发布快照 v3（fixture big），runtime home 含 secrets/credentials.json 与 pydeps。
- 复现参数: --runs 5 --probe-runs 3 --week latest --full-week 2026-06-08 --fixture big（默认值即本次运行）。

## 7. 限制与备注

- 只读采集：未写库、未改 schema/索引/视图/卡片 SQL、未重启服务；仅写 src/perf_probe.py 与 evidence/M10/perf.json、perf.md。
- 计时口径：单客户端 bi_reader 顺序执行；每条查询 1 次 warm-up（记录、不计入 stats）+ 5 次计时（perf_counter；含 execute + fetchall；毫秒）；会话计数增量单独执行 1 次（不计入 timings_ms）。
- EXPLAIN 角色：bi_reader 对视图底层表无 EXPLAIN 权限（ERROR 1345: EXPLAIN/SHOW can not be issued; lacking privileges for underlying table），EXPLAIN / EXPLAIN ANALYZE / EXPLAIN FORMAT=JSON 以 ops_migrate 执行（同 SQL/实例/快照）；实际计时与结果校验以 bi_reader 执行。EXPLAIN ANALYZE 的耗时含 instrumentation 且会预热缓存，不用于耗时统计。
- 结果校验：对照 fixtures/big/expected.json；big 夹具 lists_included=false，Q2 采用行数/分站点计数/超时计数/待定计数/唯一性/优先级排序校验收敛，不逐行比对工单清单。
- Q1 目标周为 latest（2026-07-20 部分周，按 task 约定）；另对 2026-06-08 完整周运行一次原 S1 基线（单次）并校验，用于与 V7/V10 探针逐行对比。
- 探针 V7/V10 为 src/perf_probe.py 内联的测量用 SQL，SELECT 列/顺序/排序与原 S1 一致；未修改 sql/cards/S1_conservation.sql。探针结果仅用于支撑 recommendation，不改变基线。
- Q2 选择 F2（期末开放工单明细，4181 行）作为跟进清单核心读路径；F1（超时未响应清单，1473 行）为同一 v_followup_list 视图加 is_overdue_unreplied=1 过滤的子集，Q2 已覆盖并校验该 1473 行计数，故未单独计时。
- 脱敏：落盘前对所有字符串递归替换绝对路径（runtime home/仓库/用户目录/盘符路径）为 <runtime-home>/<repo>/<user-home>/<path>；未写入密码、凭据、token、连接串。
- 共享实例噪声：同实例多次完整采集（14:39Z-14:45Z，共 4 次）波动明显（共享开发机负载影响）：Q1 基线中位数约 1.4-1.9s、Q2 约 78-98 ms；V7 latest 约 0.46-0.67s、V10 latest 约 0.45-0.69s、V10 显式完整周约 0.018-0.030s（V7 显式周约 0.48-0.53s）。多次采集方向一致：单 base 重写 latest 约 2-4×、显式周下推约 47-125×；latest 的 V7/V10 差异在实例噪声内。
- Innodb_rows_read 口径：MySQL 8.4 的 Innodb_rows_read 为 InnoDB 全局计数（实测另一会话执行 47241 行查询会使本会话差值增加 47241），个别采集窗口 Q1 的该值会高于会话级 Handler_read_next（如 1,592,313 vs 1,275,273），含实例其他会话并发；本文件 Q1 该值 1,275,309 ≈ Handler_read_next=1,275,273，与会话级一致。会话级行读证据以 Handler_read_next（≈3× 单周 425k 行）为准。
- 环境噪声：开发机与 Metabase 共享；采样非受控空闲窗口；耗时仅代表本实例本次运行，用于基线对照而非 SLA。
