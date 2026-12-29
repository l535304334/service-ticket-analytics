# M10 性能证据（DEF-06 整改后 + DEF-05 最终列）：Q1 周报汇总（S1 10 列） / Q1b 显式完整周 / Q2 跟进清单（F2 9 列）

- run_id: m10-perf-review03-20261229T031415Z；生成时间 (UTC): 2026-12-29T03:14:15Z
- 实例: review03（状态 running；MySQL 8.4.7 @ 127.0.0.1:13326；Metabase v0.66.3.4 @ 127.0.0.1:13000）
- 数据: fixture big（seed 20260601，Big 规模夹具：8 个完整周 + 10,500 个随机 ticket key + golden/late 内嵌 + 手工边界单）；快照 v3，data_cutoff=2026-07-20T00:00:00+08:00；9 周 = 8 完整周 + 1 部分周（2026-07-20）
- 采集条件: Q1/Q2 week=latest → 2026-07-20（2026-07-20~2026-07-26，部分周）；Q1b 与旧基线对照 week=2026-06-08 → 2026-06-08（2026-06-08~2026-06-14，完整周）；site=全部、team=全部
- 采集方法: 单个 bi_reader 连接顺序执行（ops_report 视图，与卡片同路径）；新 S1 与 Q2 各先 1 次 warm-up（记录不计入）再 5 次计时（Python perf_counter，含 execute + fetchall，ms），另各 1 次 SHOW SESSION STATUS 差值执行；旧 S1 同参数对照先测（warm-up 1 次 + 3 次计时 + 会话计数 1 次 + EXPLAIN/EA/FORMAT=JSON）。EXPLAIN / EXPLAIN ANALYZE / EXPLAIN FORMAT=JSON 以 ops_migrate 执行（原因见第 7 节）。
- 结果校验: 对照 fixtures/big/expected.json；Q1/Q1b 各 36 项 = 35 项业务校验 + 1 项与旧基线 S1 同参数公共 10 列逐行一致校验；Q2 14 项。
- DEF-05 最终列: S1 10 列（分组、期初、新增、解决次数、重开次数、期末、是否通过、达标分子、到期分母、首响达标率，去掉 计算期末/差异，守恒由“是否通过”表达）；F2 9 列（工单代号、站点、优先级、创建时间、是否已响应、最后状态、积压时长、是否超时未响应、是否待定，去掉 团队/到期时间/首响时间）；旧 12 列 S1 仅作公共 10 列基线对照。

## 1. 核心耗时与结果（新 S1 / Q2，5 次计时）

| 查询 | 说明 | 行数 | warm-up (ms) | 5 次耗时 (ms) | 中位数 | 均值 | 最小 | 最大 | 校验 |
| --- | --- | ---: | ---: | --- | ---: | ---: | ---: | ---: | --- |
| Q1-S1-weekly-summary | Q1 S1 周报汇总 latest（新 SQL） | 7 | 711.6 | 663.4 / 573.6 / 658.6 / 692.6 / 693.3 | **663.4** | 656.3 | 573.6 | 693.3 | pass（36/36） |
| Q1b-S1-weekly-summary-full-week | Q1b S1 周报汇总 显式周 2026-06-08（新 SQL） | 7 | 28.9 | 28.2 / 25.8 / 32.2 / 25.7 / 32.0 | **28.2** | 28.8 | 25.7 | 32.2 | pass（36/36） |
| Q2-F2-followup-list | Q2 F2 跟进清单 期末开放工单 4181 行 | 4181 | 112.4 | 114.0 / 108.2 / 84.2 / 104.5 / 106.4 | **106.4** | 103.5 | 84.2 | 114.0 | pass（14/14） |

- 结果 SHA-256（有序行规范化 JSON）: Q1 e6ce83748fa8e9ef…，Q1b dce017d8d45d34b4…，Q2 2c9290ada61f9e76…；计时各次结果 SHA 一致: Q1 True，Q1b True，Q2 True。
- Q1 结果摘要: 全体 期初/新增/解决/重开/期末 = 4180/1/0/0/4181，全体首响达标率 暂无到期样本（分子/分母 0/0）；7 行合计（全体+3 站点+3 团队）期初 12540。
- Q1b 结果摘要: 全体 期初/新增/解决/重开/期末 = 4/1759/1059/0/704，全体首响达标率 57.42%（分子/分母 1006/1752）；7 行合计期初 12。
- Q2 结果摘要: 首行 helpdesk:A，末行 email:T-00259；超时未响应=是 1473 行、待定 1 行；分站点 {"华东站点": 1428, "华北站点": 1383, "华南站点": 1370}。

## 2. DEF-06 整改 + DEF-05 列精简：新旧 S1 SQL 对比

- 问题: DEF-06：S1 守恒查询 3× 冗余评估 + 周过滤未下推。旧 S1 的 f（v_weekly_summary 单周筛选）被 grp 的 3 路 UNION ALL 各评估一次，且 sel JOIN 使周过滤无法下推（每次执行 3× 视图评估）。
- 新 SQL: sql/cards/S1_conservation.sql（sha256 5e551efd99af48f7e63f70738f7cfe4d4643519515132765122fb4a90e4de700）。结构: f（仅引用 v_weekly_summary 一次；周条件为 OR 可下推谓词）→ base 按站点×团队聚合一次 → grp 三路仅对轻量 base 汇总 → 10 列输出（DEF-05 最终列）。
- 旧 SQL: <runtime-home>/tmp/S1_conservation.old.sql（整改前 sql/cards/S1_conservation.sql 备份）（embedded sha256 b7860b3d378ee7e1893693816ffe3739a3573753d2fa6892ac5cd003fef9cd46）。结构: sel 解析周 → f（v_weekly_summary JOIN sel）→ grp 三路 UNION ALL（全体/站点/团队）各自引用 f（视图被评估 3 次）→ 12 列输出（含 计算期末/差异）。
- 周谓词: ((COALESCE(NULLIF({{week}}, ''), 'latest') IN ('', 'latest') AND s.week_start = (SELECT MAX(wd0.week_start) FROM ops_report.v_week_dim wd0)) OR s.week_start = DATE_SUB(DATE({{week}}), INTERVAL WEEKDAY(DATE({{week}})) DAY))。
- 变更要点:
  - f 只引用一次 v_weekly_summary：删除 sel CTE 与 grp 中 3 路各自引用 f 的结构（3× 视图评估 → 1×）。
  - 周过滤改为可下推的 OR 谓词：latest/空走 s.week_start=(SELECT MAX(wd0.week_start) FROM ops_report.v_week_dim wd0)；显式周走 s.week_start = DATE_SUB(DATE({{week}}), INTERVAL WEEKDAY(DATE({{week}})) DAY) 字面量表达式（06-08 下推进视图，仅物化单周 9 桶）。
  - base 按 (site_code, site_name, team_code, team_name) 聚合一次；grp 三路（全体/站点/团队）仅对 base 做 SUM/MIN 与 CONCAT，ORDER BY sort_group, sort_order, sort_name、零分母“暂无到期样本”与 {site}/{team} 过滤语义与原版一致。
  - DEF-05 最终列（lead 落盘）：S1 由 12 列精简为 10 列，去掉“计算期末”“差异”两列（守恒判断由“是否通过”表达：期末 == 期初+新增-解决次数+重开次数）；F2 跟进清单同步精简为 9 列（去掉 团队/到期时间/首响时间）；公共 10 列列名/顺序/值与原 12 列基线逐行一致。
- 输出契约: DEF-05 最终 10 列列名/顺序/格式、ORDER BY sort_group, sort_order, sort_name、零分母文案“暂无到期样本”、模板变量 {week}/{site}/{team}、site/team 过滤语义、顶部注释（原 3 行保留并追加 DEF-06 3 行 + DEF-05 2 行说明）；旧版 12 列中的“计算期末/差异”已去掉（守恒由“是否通过”表达）。
- 校验列（按列名逐一断言，共 10 列）: 分组、期初、新增、解决次数、重开次数、期末、是否通过、达标分子、到期分母、首响达标率；另校验：输出列==10 列且顺序一致；守恒公式（是否通过==是 且 期末==期初+新增-解决次数+重开次数）；首响达标率==达标分子/到期分母（2 位小数，零分母“暂无到期样本”）；其余数值校验 expected 与站点/团队合计。
- 模板变量实际值: {"week": "latest", "site": "全部", "team": "全部"}（Q1）; {"week": "2026-06-08", "site": "全部", "team": "全部"}（Q1b）；新旧 SQL 均按相同实际值渲染后比较。
- SQL 文本: 新 S1 渲染后全文见 queries[0].sql（Q1 latest）/ queries[1].sql（Q1b 显式周）；旧 S1 渲染后全文见 old_baseline.latest.sql / old_baseline.full_week.sql；未渲染模板见 d6.new_sql（新）与 d6.old_sql.sql（旧）。

| 场景 | 周参数 | 旧 S1 3 次 (ms) | 旧中位 | 新 S1 5 次 (ms) | 新中位 | 加速比 | 行数 旧/新 | 公共列逐行一致 | 目标 | 目标达成 |
| --- | --- | --- | ---: | --- | ---: | ---: | --- | --- | --- | --- |
| latest | latest → 2026-07-20 | 1883.1 / 1876.4 / 1865.9 | 1876.4 | 663.4 / 573.6 / 658.6 / 692.6 / 693.3 | **663.4** | 2.83× | 7/7 | True（公共列=True，公共列SHA=True；列名=False，全列SHA=False） | 中位 <1000 ms | True |
| full_week | 2026-06-08 → 2026-06-08 | 1793.3 / 1859.8 / 2045.1 | 1859.8 | 28.2 / 25.8 / 32.2 / 25.7 / 32.0 | **28.2** | 66.02× | 7/7 | True（公共列=True，公共列SHA=True；列名=False，全列SHA=False） | 中位 <100 ms | True |

- 历史参考（同一 review02 实例、同一 big v3 快照，DEF-06 整改后 / DEF-05 列精简前，2026-12-28T10:40:09Z 采集，18:48 服务中断前；备份 <runtime-home>/tmp/perf_12col_1840.json（本轮覆盖前备份）；run_id m10-perf-review02-20261228T104009Z）: 旧 12 列基线 latest 3 次 1398.6 / 1386.6 / 1582.6 → 中位 **1398.6 ms** vs 新 S1 12 列 5 次 425.9 / 434.9 / 436.4 / 428.9 / 417.2 → 中位 **428.9 ms**（3.26×）；full-week 旧中位 1384.7 ms vs 新 17.9 ms（77.14×）；Q2 12 列版本中位 77.1 ms；公共 12 列与旧基线逐行一致（SHA 77e2cccce49154a3… / 4f6f8b78cd41bb0f…）。
- 跨轮对照: 本轮（DEF-05 10 列最终证据）同窗口重测旧 12 列基线 latest 中位 1876.4 ms（较 10:40Z 基线 1398.6 ms +34.2%）vs 新 10 列 **663.4 ms**（2.83×）、full-week 1859.8 ms（较 10:40Z +34.3%）vs 28.2 ms（66.02×）；新 10 列 latest/06-08 较 10:40Z 新 12 列 428.9 / 17.9 ms 为 +54.7% / +56.9%，Q2 106.4 ms（较 10:40Z 77.1 ms +37.9%）；采集时可用内存 0.74 GiB、共享主机负载/并发与实例缓存状态；同窗口加速比与 10:40Z 的 3.26× / 77.14× 同一量级；10 列仅少输出 2 列（计算期末/差异）、SQL 执行计划不变，差异来自环境噪声；最终口径以本轮 10 列为准。
- 三轮趋势（跨实例/跨窗口参考，备份 <runtime-home>/tmp/perf_review02_10col_1933.json/.md（review03 覆盖前备份））: ① review01 整改前旧 S1 基线（2026-12-28T06:44:14Z）Q1 latest 中位 **1845.5 ms**、Q2 **97.5 ms**；② review02 10 列首轮（DEF-05 最终列，2026-12-28T19:33:36Z）Q1 latest 5 次 621.8 / 501.4 / 572.1 / 553.6 / 698.3 → 中位 **572.1 ms**、Q1b 06-08 中位 **24.6 ms**、Q2 中位 **76.0 ms**（同轮旧 12 列基线 1784.7 / 2076.2 ms，加速 3.12× / 84.47×）；③ 本轮 review03（R2 复采；M03/M06 4 个不发布批次后发布指针仍 v3）：Q1 latest 中位 **663.4 ms**（较 review02 +16.0%）、Q1b 中位 **28.2 ms**（+14.6%）、Q2 中位 **106.4 ms**（+40.0%）；同轮旧 12 列基线 1876.4 / 1859.8 ms、加速 2.83× / 66.02×。三轮绝对值随共享主机负载、并发（review02 与 M09 并发；本轮 R2 复采在 review03 重启后的空窗采集，无 M07/浏览器并发，review03 仍服务 Metabase、可能有其他只读会话）与实例缓存状态波动，但量级与目标达成一致（Q1 latest <1s、Q1b <100ms、Q2 <500ms），以同轮旧/新对照与结果校验为准。
- 旧基线校验: latest 36/36 pass；full-week 36/36 pass（旧 12 列，含 差异==0 与 计算期末 校验）。新 S1 校验: Q1 36/36、Q1b 36/36（含输出列契约、公式复算与公共 10 列逐行一致项）。
- DEF-05 列变化: 旧 12 列 → 新 10 列，丢弃列 ['计算期末', '差异']（站点/团队/全体分组、期初/新增/解决次数/重开次数/期末/是否通过/达标分子/到期分母/首响达标率 10 列保持原列名、原顺序、原值）；公共列逐行一致=True，公共列 SHA-256 一致=True（old e6ce83748fa8e9ef… / new e6ce83748fa8e9ef…）；全列 SHA-256 因列集合不同而不相等（旧 77e2cccce49154a3… / 新 e6ce83748fa8e9ef…）。
- 全列 SHA-256（旧 12 列 / 新 10 列）: latest 77e2cccce49154a3… / e6ce83748fa8e9ef…；full-week 4f6f8b78cd41bb0f… / dce017d8d45d34b4…。
- 提示: SHA256SUMS.txt 与 docs/REVIEW 的最终哈希/数值由 lead 在本轮证据落盘并完成复核后统一更新（本探针只读采集、不写这些文件）。历史参考：① DEF-06 整改前旧证据（2026-12-28T06:44:14Z：Q1 latest 中位 1845.49 ms、Q2 中位 97.54 ms）早期已被覆盖；② DEF-06 整改后 12 列旧证据（2026-12-28T10:40:09Z：旧 12 列基线 latest 中位 1398.60 ms / full-week 1384.73 ms，新 12 列 428.89 / 17.95 ms，Q2 77.13 ms）已备份于 <runtime-home>/tmp/perf_12col_1840.json；③ DEF-05 10 列首轮（review02，2026-12-28T19:33:36Z：Q1 latest 572.14 ms / 06-08 24.58 ms / Q2 75.97 ms，同轮旧 12 列 1784.66 / 2076.16 ms）备份于 <runtime-home>/tmp/perf_review02_10col_1933.json/.md，汇总见 historical_rounds_reference 与 perf.md 第 2 节三轮趋势；本轮 review03 为 R2 复采（M03/M06 4 个不发布批次后发布指针仍 v3），同窗口重测旧 12 列基线见 old_baseline 与 comparison。

## 3. 执行计划与瓶颈

### Q1-S1-weekly-summary — 主管周报汇总（S1，DEF-06 整改后）：站点/团队守恒校验与首响达标率

- 索引使用: ps → PRIMARY(—)，const，key_len=1，rows_est=1；p → PRIMARY(snapshot_version, week_start)，eq_ref，key_len=11，rows_est=1；wt → PRIMARY(snapshot_version, week_start, source, ticket_id)，ref，key_len=11，rows_est=3789；p → PRIMARY(snapshot_version, week_start)，ref，key_len=8，rows_est=9；w2 → PRIMARY(—)，ref，key_len=8，rows_est=5
- 会话计数增量（单次执行，bi_reader）: Innodb_rows_read=425337，Handler_read_key=47441，Handler_read_next=425331，Created_tmp_tables=11，Sort_scan=1，Sort_rows=7，Select_scan=7（未列出的计数为 0 或未变化；Handler_*/Select_*/Created_tmp_*/Sort_* 为会话级；Innodb_rows_read 为 InnoDB 全局计数，可能含同实例其他会话行读）
- 旧 S1(latest) 同参数会话计数增量: Innodb_rows_read=1275273，Handler_read_key=142162，Handler_read_next=1275273，Created_tmp_tables=14，Sort_scan=1，Sort_rows=7，Select_scan=4
- EXPLAIN ANALYZE（原文）:
~~~text
-> Sort: grp.sort_group, grp.sort_order, grp.sort_name  (cost=5.21..5.21 rows=1) (actual time=730..730 rows=7 loops=1)
    -> Table scan on grp  (cost=5.11..5.11 rows=1) (actual time=730..730 rows=7 loops=1)
        -> Materialize union CTE grp  (cost=2.6..2.6 rows=1) (actual time=730..730 rows=7 loops=1)
            -> Aggregate: sum(base.due), sum(base.met), sum(base.open_end), sum(base.reo_cnt), sum(base.res_cnt), sum(base.new_cnt), sum(base.open_start)  (cost=2.5..2.5 rows=1) (actual time=730..730 rows=1 loops=1)
                -> Table scan on base  (cost=2.5..2.5 rows=0) (actual time=730..730 rows=9 loops=1)
                    -> Materialize CTE base if needed  (cost=0..0 rows=0) (actual time=730..730 rows=9 loops=1)
                        -> Table scan on <temporary>  (actual time=730..730 rows=9 loops=1)
                            -> Aggregate using temporary table  (actual time=730..730 rows=9 loops=1)
                                -> Index lookup on s using <auto_key0> (week_start=(select #5))  (cost=0.35..239 rows=682) (actual time=730..730 rows=9 loops=1)
                                    -> Materialize  (cost=0..0 rows=0) (actual time=730..730 rows=81 loops=1)
                                        -> Table scan on <temporary>  (actual time=729..729 rows=81 loops=1)
                                            -> Aggregate using temporary table  (actual time=729..729 rows=81 loops=1)
                                                -> Nested loop left join  (cost=3438 rows=34106) (actual time=0.125..386 rows=47271 loops=1)
                                                    -> Inner hash join (no condition)  (cost=2.4 rows=9) (actual time=0.115..0.274 rows=81 loops=1)
                                                        -> Table scan on t  (cost=0.184 rows=3) (actual time=0.0021..0.0098 rows=3 loops=1)
                                                        -> Hash
                                                            -> Inner hash join (no condition)  (cost=1.25 rows=3) (actual time=0.0995..0.104 rows=27 loops=1)
                                                                -> Table scan on s  (cost=0.55 rows=3) (actual time=0.0038..0.0048 rows=3 loops=1)
                                                                -> Hash
                                                                    -> Nested loop inner join  (cost=0.7 rows=1) (actual time=0.0727..0.0835 rows=9 loops=1)
                                                                        -> Filter: ((ops_report.wd.snapshot_version is not null) and (ops_report.wd.week_start is not null))  (cost=0.35..0.35 rows=1) (actual time=0.0692..0.0713 rows=9 loops=1)
                                                                            -> Index lookup on wd using <auto_key2> (snapshot_version='3')  (cost=2.4..2.4 rows=1) (actual time=0.0682..0.0697 rows=9 loops=1)
                                                                                -> Materialize  (cost=2.05..2.05 rows=9) (actual time=0.0667..0.0667 rows=9 loops=1)
                                                                                    -> Index lookup on p using PRIMARY (snapshot_version='3')  (cost=1.15 rows=9) (actual time=0.0055..0.0065 rows=9 loops=1)
                                                                                    -> Select #17 (subquery in projection; dependent)
                                                                                        -> Aggregate: max(w2.week_start)  (cost=1.25 rows=1) (actual time=0.00347..0.00348 rows=1 loops=9)
                                                                                            -> Covering index lookup on w2 using PRIMARY (snapshot_version=p.snapshot_version)  (cost=0.753 rows=5) (actual time=0.00146..0.00271 rows=9 loops=9)
                                                                        -> Filter: (p.snapshot_version = '3')  (cost=0.35 rows=1) (actual time=0.00113..0.00117 rows=1 loops=9)
                                                                            -> Single-row covering index lookup on p using PRIMARY (snapshot_version=ops_report.wd.snapshot_version, week_start=ops_report.wd.week_start)  (cost=0.35 rows=1) (actual time=978e-6..0.001 rows=1 loops=9)
                                                    -> Filter: ((wt.team_code = t.team_code) and (wt.site_code = s.site_code) and (wt.snapshot_version = '3'))  (cost=44.9 rows=3790) (actual time=2.88..4.72 rows=583 loops=81)
                                                        -> Index lookup on wt using PRIMARY (snapshot_version=ops_report.wd.snapshot_version, week_start=ops_report.wd.week_start)  (cost=44.9 rows=3790) (actual time=0.105..3.91 rows=5246 loops=81)
            -> Table scan on <temporary>  (actual time=0.0603..0.0608 rows=3 loops=1)
                -> Aggregate using temporary table  (actual time=0.0594..0.0594 rows=3 loops=1)
                    -> Table scan on base  (cost=2.5..2.5 rows=0) (actual time=0.0026..0.0046 rows=9 loops=1)
                        -> Materialize CTE base if needed (query plan printed elsewhere)  (cost=0..0 rows=0) (never executed)
            -> Table scan on <temporary>  (actual time=0.0497..0.0502 rows=3 loops=1)
                -> Aggregate using temporary table  (actual time=0.0491..0.0491 rows=3 loops=1)
                    -> Table scan on base  (cost=2.5..2.5 rows=0) (actual time=0.0014..0.003 rows=9 loops=1)
                        -> Materialize CTE base if needed (query plan printed elsewhere)  (cost=0..0 rows=0) (never executed)
~~~
- 【none】DEF-06 已整改：单次视图评估（消除 3× 冗余）: 新 S1 的 f 只引用 ops_report.v_weekly_summary 一次，base 按站点×团队聚合一次，grp 的全体/站点/团队三路只汇总轻量 base；旧 S1 的 grp 三路各自引用 f，同一视图物化与 JOIN 执行 3 次。新 S1 单次物化视图：v_weekly_summary 内部把 9 周 × 9 站点/团队组合（81 桶）与 weekly_ticket 做 LEFT JOIN，wt 走 PRIMARY (snapshot_version, week_start) 后再过滤 site/team；EXPLAIN ANALYZE 显示 81 次循环 × 约 5246 行/次 ≈ 42.5 万次索引读取（≈ 9 × 47,217 行 v3 weekly_ticket），聚合后物化 81 行，S1 外层再过滤到最新周并输出 7 行。会话级证据（bi_reader 单次执行）：旧 S1 Handler_read_next=1275273、Select_scan=4、Created_tmp_tables=14；新 S1 Handler_read_next=425331、Select_scan=7、Created_tmp_tables=11。latest（2026-07-20）中位数 1876.4 ms → 663.4 ms（约 2.83×），7 行结果与旧基线公共 10 列逐行一致（旧 12 列去掉 DEF-05 的 计算期末/差异），目标 <1000 ms 达成。
  - 建议: 保持当前单 base 结构；无需新增索引。（预期收益: latest 约 2.83×（1.88s → 0.66s）；代价: 已改 sql/cards/S1_conservation.sql（DEF-06 单 base 结构；DEF-05 最终 10 列；守恒/首响/排序/零分母/过滤口径不变）+ 本探针脚本；需 lead 侧回归 S1 相关 QA 并更新 SHA256SUMS。）
- 【low】残余观察（非阻断）：latest 分支仍单次全视图物化: latest 分支依赖标量子查询 (SELECT MAX(wd0.week_start) FROM ops_report.v_week_dim wd0)，优化期并非常量，视图仍按全部 9 周 × 9 站点/团队组合（81 桶）物化一次再过滤到最新周；物化时每个站点/团队组合都按 (snapshot_version, week_start) 走 PRIMARY 读取整周（EA: 81 loops × 约 5246 行 = 约 42.5 万次索引读取 ≈ 9 × 47,217 行），聚合为 81 行后再由 S1 过滤。显式周 Q1b 只物化单周（9 loops × 1764 行 = 15,876 次读取）。这解释了 latest 中位 663.4 ms 与显式周 28.2 ms 的差距。单次全视图评估已是当前 S1 结构下界（旧 S1 为 3 次），latest 中位 663.4 ms 已满足 <1000 ms 目标。
  - 建议: 本轮不做；若未来数据量增长需进一步降低 latest 延迟，有两个候选：(1) 两段式——调用方先把 latest 解析为具体周，再以显式周跑 S1，预期 latest 约 0.66s → ≈0.03s（约 23.6×）；代价是改 latest 绑定语义/卡片参数与调用约定并回归。(2) 视图/JOIN 层——v_weekly_summary 的 LEFT JOIN 键已含 (snapshot_version, week_start, site_code, team_code)，与现有 ix_weekly_ticket_summary 列一致，但优化器选了 PRIMARY（仅前两列，site/team 后置过滤），导致 9× 行读；可验证改写视图/索引提示能否命中该索引或消除 9× 读（理论行读 42.5 万 → 4.7 万；代价是改视图并迁移+回归，且汇总 10 列需回表，收益需实测）。两者均超出本轮范围，本轮未改视图/索引/schema。（预期收益: 候选(1) latest 约 0.66s → ≈0.03s（两段式）；候选(2) 理论 9× 行读 → 1×，收益待实测；均非本轮范围；代价: 两段式需改 latest 参数解析/调用约定并回归；视图/索引优化需迁移与回归，收益不确定）
- 【info】临时表与排序（已随重写下降）: 新 S1 每次执行 Created_tmp_tables=11（旧 S1=14）、Created_tmp_disk_tables=0（旧 S1=0）、Created_tmp_files=N/A（旧 S1=N/A）；结果仅 7 行，最终 ORDER BY sort_group, sort_order, sort_name 开销可忽略；未发现落盘临时表或大 filesort。
  - 建议: 无需处理。（预期收益: 已随重写自然下降；代价: 无）

### Q1b-S1-weekly-summary-full-week — 主管周报汇总（S1，DEF-06 整改后，显式完整周 2026-06-08）：周过滤下推验证

- 索引使用: ps → PRIMARY(—)，const，key_len=1，rows_est=1；p → PRIMARY(snapshot_version, week_start)，const，key_len=11，rows_est=1；wt → PRIMARY(snapshot_version, week_start, source, ticket_id)，ref，key_len=11，rows_est=3789；p → PRIMARY(snapshot_version, week_start)，ref，key_len=8，rows_est=9；w2 → PRIMARY(—)，ref，key_len=8，rows_est=5
- 会话计数增量（单次执行，bi_reader）: Innodb_rows_read=15981，Handler_read_key=1828，Handler_read_next=15967，Created_tmp_tables=8，Sort_scan=1，Sort_rows=7，Select_scan=7（未列出的计数为 0 或未变化；Handler_*/Select_*/Created_tmp_*/Sort_* 为会话级；Innodb_rows_read 为 InnoDB 全局计数，可能含同实例其他会话行读）
- 旧 S1(显式周 06-08) 同参数会话计数增量: Innodb_rows_read=1275183，Handler_read_key=142152，Handler_read_next=1275183，Created_tmp_tables=13，Sort_scan=1，Sort_rows=7，Select_scan=4
- EXPLAIN ANALYZE（原文）:
~~~text
-> Sort: grp.sort_group, grp.sort_order, grp.sort_name  (cost=5.21..5.21 rows=1) (actual time=17.9..17.9 rows=7 loops=1)
    -> Table scan on grp  (cost=5.11..5.11 rows=1) (actual time=17.9..17.9 rows=7 loops=1)
        -> Materialize union CTE grp  (cost=2.6..2.6 rows=1) (actual time=17.9..17.9 rows=7 loops=1)
            -> Aggregate: sum(base.due), sum(base.met), sum(base.open_end), sum(base.reo_cnt), sum(base.res_cnt), sum(base.new_cnt), sum(base.open_start)  (cost=2.5..2.5 rows=1) (actual time=17.8..17.8 rows=1 loops=1)
                -> Table scan on base  (cost=2.5..2.5 rows=0) (actual time=17.7..17.7 rows=9 loops=1)
                    -> Materialize CTE base if needed  (cost=0..0 rows=0) (actual time=17.7..17.7 rows=9 loops=1)
                        -> Table scan on <temporary>  (actual time=17.7..17.7 rows=9 loops=1)
                            -> Aggregate using temporary table  (actual time=17.7..17.7 rows=9 loops=1)
                                -> Table scan on s  (cost=2.5..2.5 rows=0) (actual time=17.7..17.7 rows=9 loops=1)
                                    -> Materialize  (cost=0..0 rows=0) (actual time=17.7..17.7 rows=9 loops=1)
                                        -> Table scan on <temporary>  (actual time=17.6..17.6 rows=9 loops=1)
                                            -> Aggregate using temporary table  (actual time=17.6..17.6 rows=9 loops=1)
                                                -> Nested loop left join  (cost=3438 rows=34106) (actual time=1.11..9.75 rows=1770 loops=1)
                                                    -> Inner hash join (no condition)  (cost=2.05 rows=9) (actual time=0.101..0.111 rows=9 loops=1)
                                                        -> Table scan on t  (cost=0.184 rows=3) (actual time=0.002..0.0053 rows=3 loops=1)
                                                        -> Hash
                                                            -> Inner hash join (no condition)  (cost=0.9 rows=3) (actual time=0.0919..0.0934 rows=3 loops=1)
                                                                -> Table scan on s  (cost=0.55 rows=3) (actual time=0.0032..0.004 rows=3 loops=1)
                                                                -> Hash
                                                                    -> Filter: ((ops_report.wd.week_start = '2026-06-08') and (ops_report.wd.snapshot_version = '3'))  (cost=0.35..0.35 rows=1) (actual time=0.0795..0.0798 rows=1 loops=1)
                                                                        -> Index lookup on wd using <auto_key0> (snapshot_version='3', week_start=(cast('2026-06-08' as date) - interval weekday(cast('2026-06-08' as date)) day))  (cost=2.4..2.4 rows=1) (actual time=0.0789..0.0792 rows=1 loops=1)
                                                                            -> Materialize  (cost=2.05..2.05 rows=9) (actual time=0.0769..0.0769 rows=9 loops=1)
                                                                                -> Index lookup on p using PRIMARY (snapshot_version='3')  (cost=1.15 rows=9) (actual time=0.0061..0.007 rows=9 loops=1)
                                                                                -> Select #17 (subquery in projection; dependent)
                                                                                    -> Aggregate: max(w2.week_start)  (cost=1.25 rows=1) (actual time=0.00396..0.00399 rows=1 loops=9)
                                                                                        -> Covering index lookup on w2 using PRIMARY (snapshot_version=p.snapshot_version)  (cost=0.753 rows=5) (actual time=0.00153..0.00309 rows=9 loops=9)
                                                    -> Filter: ((wt.team_code = t.team_code) and (wt.site_code = s.site_code) and (wt.week_start = '2026-06-08') and (wt.snapshot_version = '3'))  (cost=44.9 rows=3790) (actual time=0.665..1.06 rows=196 loops=9)
                                                        -> Index lookup on wt using PRIMARY (snapshot_version=ops_report.wd.snapshot_version, week_start=ops_report.wd.week_start)  (cost=44.9 rows=3790) (actual time=0.0795..0.86 rows=1764 loops=9)
            -> Table scan on <temporary>  (actual time=0.0397..0.0402 rows=3 loops=1)
                -> Aggregate using temporary table  (actual time=0.0392..0.0392 rows=3 loops=1)
                    -> Table scan on base  (cost=2.5..2.5 rows=0) (actual time=0.0014..0.0029 rows=9 loops=1)
                        -> Materialize CTE base if needed (query plan printed elsewhere)  (cost=0..0 rows=0) (never executed)
            -> Table scan on <temporary>  (actual time=0.0374..0.0377 rows=3 loops=1)
                -> Aggregate using temporary table  (actual time=0.037..0.037 rows=3 loops=1)
                    -> Table scan on base  (cost=2.5..2.5 rows=0) (actual time=500e-6..0.0016 rows=9 loops=1)
                        -> Materialize CTE base if needed (query plan printed elsewhere)  (cost=0..0 rows=0) (never executed)
~~~
- 【none】显式周下推生效：06-08 完整周单周评估: 显式周参数下，周谓词 DATE_SUB(DATE(...), INTERVAL WEEKDAY(DATE(...)) DAY) 为优化期常量，可下推进 v_weekly_summary：EXPLAIN 中 wt 走 PRIMARY（ref, key_len=11, rows_est=3789）；旧 S1 同参数 wt 为 PRIMARY（key_len=11, rows_est=3789，3 路各一次）。EA 显示视图仅物化 06-08 单周：wd 过滤为 1 行（该周 weekly_ticket 1764 行），但站点×团队 9 组合各读整周一次（9 次循环 × 1764 行 = 15,876 次索引读取 ≈ 9 × 1764），聚合为 9 行后由 S1 输出 7 行。06-08 中位数 1859.8 ms → 28.2 ms（约 66.02×），7 行结果与旧基线公共 10 列逐行一致，目标 <100 ms 达成。
  - 建议: 保持显式周下推谓词；无需额外索引。（预期收益: 显式完整周约 66.02×（1.86s → 0.03s）；代价: 已包含在 S1 重写内，无额外代价。）

### Q2-F2-followup-list — 跟进清单（F2）：期末开放工单明细（含超时未响应口径）

- 索引使用: ps → PRIMARY(—)，const，key_len=1，rows_est=1；s → uq_site_name(—)，index，key_len=258，rows_est=3；wt → ix_weekly_ticket_summary(snapshot_version, week_start, site_code, team_code)，ref，key_len=77，rows_est=1360；t → PRIMARY(—)，eq_ref，key_len=66，rows_est=1；p → PRIMARY(snapshot_version, week_start)，ref，key_len=8，rows_est=9；w2 → PRIMARY(—)，ref，key_len=8，rows_est=5
- 会话计数增量（单次执行，bi_reader）: Innodb_rows_read=10696，Handler_read_key=31，Handler_read_next=10691，Created_tmp_tables=3，Created_tmp_files=3，Sort_merge_passes=4，Sort_scan=1，Sort_rows=4181，Select_scan=1（未列出的计数为 0 或未变化；Handler_*/Select_*/Created_tmp_*/Sort_* 为会话级；Innodb_rows_read 为 InnoDB 全局计数，可能含同实例其他会话行读）
- 旧 S1 无（Q2 为 F2 跟进清单，非 S1，无需对照）
- EXPLAIN ANALYZE（原文）:
~~~text
-> Sort: ops_report.f.`优先级`, ops_report.f.backlog_age_minutes DESC, ops_report.f.`工单代号`  (actual time=91.6..92.2 rows=4181 loops=1)
    -> Stream results  (cost=5168 rows=3673) (actual time=0.912..67.2 rows=4181 loops=1)
        -> Nested loop inner join  (cost=5168 rows=3673) (actual time=0.897..52.1 rows=4181 loops=1)
            -> Nested loop inner join  (cost=4699 rows=3673) (actual time=0.888..49.4 rows=4181 loops=1)
                -> Inner hash join (no condition)  (cost=5.35 rows=27) (actual time=0.19..0.207 rows=3 loops=1)
                    -> Covering index scan on s using uq_site_name  (cost=0.55 rows=3) (actual time=0.0069..0.0128 rows=3 loops=1)
                    -> Hash
                        -> Index lookup on wd using <auto_key0> (snapshot_version='3', week_start='2026-07-20')  (cost=2.4..2.4 rows=1) (actual time=0.17..0.17 rows=1 loops=1)
                            -> Materialize  (cost=2.05..2.05 rows=9) (actual time=0.168..0.168 rows=9 loops=1)
                                -> Index lookup on p using PRIMARY (snapshot_version='3')  (cost=1.15 rows=9) (actual time=0.0131..0.0156 rows=9 loops=1)
                                -> Select #6 (subquery in projection; dependent)
                                    -> Aggregate: max(w2.week_start)  (cost=1.25 rows=1) (actual time=0.00846..0.00849 rows=1 loops=9)
                                        -> Covering index lookup on w2 using PRIMARY (snapshot_version=p.snapshot_version)  (cost=0.753 rows=5) (actual time=0.00352..0.00648 rows=9 loops=9)
                -> Filter: (wt.open_at_end = 1)  (cost=345 rows=136) (actual time=0.643..16.3 rows=1394 loops=3)
                    -> Index lookup on wt using ix_weekly_ticket_summary (snapshot_version='3', week_start='2026-07-20', site_code=s.site_code)  (cost=345 rows=1360) (actual time=0.642..16 rows=3502 loops=3)
            -> Single-row index lookup on t using PRIMARY (team_code=wt.team_code)  (cost=0.25 rows=1) (actual time=415e-6..442e-6 rows=1 loops=4181)
~~~
- 【none】计划合理：ix_weekly_ticket_summary 过滤 + 单周 4181 行排序（DEF-05 仅精简输出列为 9 列，索引/过滤/排序未变）: F2 按 DEF-05 精简为 9 列（去 团队/到期时间/首响时间），索引/过滤/排序未改动；以 ix_weekly_ticket_summary 过滤 weekly_ticket（EXPLAIN: ref, key_len=77, rows_est≈1360），派生 sel 仅 1 行、视图周过滤生效；会话级 Handler_read_next=10691、Handler_read_rnd_next=11。5 次计时中位数 106.4 ms、最大 114.0 ms，远低于 500 ms 阈值。
  - 建议: 无需额外索引/改写；保留基线。（预期收益: None；代价: None）
- 【info】filesort 落盘：4181 行排序产生多轮归并与临时文件（可接受）: F2 的 ORDER BY priority ASC, backlog_age_minutes DESC, ticket_code ASC 无法走索引（backlog_age_minutes 为基于 period_end 的派生值）；EXPLAIN 顶层 Using temporary; Using filesort，会话计数每次约 3 个临时文件、Sort_merge_passes=4，说明默认 sort_buffer_size=256.0 KiB 下发生多轮归并落盘；但服务端总耗时约 106.4 ms（4181 行），可接受。
  - 建议: 不调 sort_buffer_size、不改查询：4181 行/约 106 ms 在可接受范围；若未来单周工单量 ×10 再评估。（预期收益: 不显著（历史探针在噪声内）；代价: 改配置需重启/会话设置，收益不确定；本轮不改）

## 4. 结论与建议

**结论**: DEF-06 整改 + DEF-05 最终列验证通过：新 S1（单 base + 显式周下推 + 10 列）latest 中位数 663 ms（旧 12 列基线 1876 ms，约 2.83×，目标 <1000 ms 达成）；显式完整周 06-08 中位数 28 ms（旧基线 1860 ms，约 66.02×，目标 <100 ms 达成）；两周 7 行结果的公共 10 列与旧 12 列基线逐行一致（公共列 SHA-256 一致；全列哈希因去 计算期末/差异 而不同），守恒公式（是否通过 = 期初+新增-解决+重开==期末）与首响达标率复算均成立；Q2 保持中位数 106 ms（F2 9 列 4181 行，走 ix_weekly_ticket_summary，filesort 落盘可接受）。历史参考（10:40Z 12 列证据，旧 12 列基线中位 1398.60 ms → 新 12 列 428.89 ms，3.26×）；三轮趋势：review01 整改前旧 S1 基线 latest 中位 1845.49 ms / Q2 97.54 ms → review02 10 列首轮 572.14 / 24.58 / 75.97 ms → 本轮 663 / 28 / 106 ms（较 review02 +16.0% / +14.6% / +40.0%；绝对值受共享主机负载/并发/缓存状态影响，同轮旧/新加速比 2.83× / 66.02× 与 review02 的 3.12× / 84.47× 同一量级，目标达成与结果校验不变；最终口径以本轮同窗口对照与 10 列证据为准）。结论：无阻断瓶颈，无需新增索引/改 schema/改视图；保留新基线，latest 残余单次全视图物化（约 9× weekly 行读）记为后续可选优化。

- DEF-06 目标: latest 中位 663.4 ms < 1000 ms → True；显式周 06-08 中位 28.2 ms < 100 ms → True；公共 10 列逐行一致 → True（快照/实例/参数相同；旧 12 列去 计算期末/差异，公共列 SHA-256 相同）。
- 历史基线对照（12 列 V10，10:40:09Z）: 旧 12 列 Q1 latest 3 次中位 1398.6 ms vs 新 12 列 5 次中位 428.9 ms（3.26×）；full-week 旧中位 1384.7 ms vs 新 17.9 ms（77.14×）；Q2 12 列中位 77.1 ms；本轮同窗口重测旧 12 列基线 latest 1876.4 ms / full-week 1859.8 ms vs 新 10 列 663.4 / 28.2 ms。
- 三轮趋势对照: review01 旧 S1 基线 latest 中位 1845.5 ms / Q2 97.5 ms → review02 10 列首轮 latest 572.1 ms / 06-08 24.6 ms / Q2 76.0 ms → 本轮 latest 663.4 ms / 06-08 28.2 ms / Q2 106.4 ms（较 review02 +16.0% / +14.6% / +40.0%）；波动来自共享主机负载/并发/实例缓存状态，目标达成、公共列逐行一致与“无阻断瓶颈、保留基线”的结论不变。
- Q1: 已消除 3× 冗余：单次视图评估（旧 3× → 新 1×），latest 中位 663.4 ms；会话级 Handler_read_next≈425331（旧≈1275273）、Created_tmp_tables=11（旧=14）。残余：latest 分支单次全视图 81 桶物化（标量子查询非常量、无法下推；81 loops × 约 5246 行 ≈ 42.5 万次索引读取 ≈ 9 × 47,217，wt 走 PRIMARY 仅用 snapshot_version,week_start，site/team 后置过滤；聚合 81 行后外层过滤），约 663 ms 已满足 <1s 目标，非阻断；可选优化见 recommendation。
- Q1b: 显式周下推生效：中位 28.2 ms；Handler_read_next≈15967（旧≈1275183）、Created_tmp_tables=8（旧=13）；目标 <100 ms 达成。
- Q2: 无明确瓶颈：ix_weekly_ticket_summary 过滤单周，Handler_read_next≈10691；4181 行 filesort 有落盘归并（Sort_merge_passes≈4）但中位 106.4 ms，可接受。
- 建议: DEF-06 已按 lead 指示落地：sql/cards/S1_conservation.sql 重写为单 base 单次视图评估 + 显式周字面量下推；DEF-05 最终列已由 lead 落盘（S1 10 列：去 计算期末/差异；F2 9 列：去 团队/到期时间/首响时间；看板/config/SQL 同步）。本轮为 R2 复采（review03 实例，big v3；M03/M06 4 个不发布批次后发布指针仍 v3，S1/F2 与 schema/索引/视图/数据未变）：探针按最终 10 列/9 列断言与公式复算校验，并与同窗口旧 12 列基线对照后重采 evidence/M10/perf.json、perf.md；未改 SQL/视图/schema/索引/服务配置，仅更新性能探针文案与 M10 证据文件。Q2 索引/过滤/排序无需改动。
- 残余可选优化: latest 分支仍为单次全视图（81 桶 = 9 周 × 9 站点/团队组合）物化（约 663 ms）；视图中 wt 走 PRIMARY (snapshot_version, week_start)，再由 site/team 后置过滤，每个组合各读整周一次（EA: 81 loops × 约 5246 行 ≈ 42.5 万次索引读取 ≈ 9 × 47,217 行），聚合为 81 行后外层再过滤。当前已满足 <1s 目标，本轮不继续优化。若未来数据量增长，有两个候选：(1) 两段式——调用方先把 latest 解析为具体周，再以显式周跑 S1，预期 latest ≈663 ms → ≈28 ms（约 23.6×），代价是改 latest 绑定语义/卡片参数与调用约定并回归；(2) 视图/JOIN 层——LEFT JOIN 键 (snapshot_version, week_start, site_code, team_code) 与现有 ix_weekly_ticket_summary 列一致，但优化器选了 PRIMARY，可验证改写视图/索引提示能否把 9× 行读降为 1×（理论 42.5 万 → 4.7 万行读），代价是改视图/迁移+回归且 10 个汇总列需回表、收益需实测。两者均非本轮范围。
- Q2 建议: 无需额外索引/改写，保留基线（中位数 106.4 ms，4181 行，F2 DEF-05 9 列，走 ix_weekly_ticket_summary）。
- 需 lead 侧回归: S1/F2 卡片 SQL 已按 DEF-06 + DEF-05 落地并在 review03 复核（setup_metabase 同步、verify_metabase 291/291、fixtures 回归 golden/late/big 及 B10/pending_only/edge 通过）；SHA256SUMS.txt 与 docs/REVIEW 的最终数值由 lead 在本轮证据落盘后统一更新；若后续再调整 S1/F2 SQL 或列，需同步更新探针常量并重跑。
- 本轮未做: 未改 SQL/视图/schema/索引/服务配置；未启动/重启/停止实例（复用运行中的 review03 只读采集）；未写 git；仅更新性能探针文案与 evidence/M10/perf.json、perf.md；SHA256SUMS.txt/docs/REVIEW 由 lead 在证据落盘后统一更新。

## 5. 环境

| 项目 | 值 |
| --- | --- |
| OS | Windows-11-10.0.26200-SP0 |
| CPU | 13th Gen Intel(R) Core(TM) i5-13500HX（20 逻辑核，标称 2688 MHz） |
| 内存 | 15.7 GiB 总 / 0.74 GiB 可用 |
| Python | 3.13.4（CPython；PyMySQL 1.2.4） |
| MySQL | 8.4.7 / MySQL Community Server - GPL；port 13326；server_uuid d5e033b5-02ca-11f2-842f-644ed7084b60 |
| MySQL 关键变量 | innodb_buffer_pool_size=268435456（256.0 MiB，1 instances）；max_connections=60；tmp_table_size=16.0 MiB；max_heap_table_size=16.0 MiB；sort_buffer_size=256.0 KiB；join_buffer_size=256.0 KiB |
| 时区 | MySQL time_zone=+00:00；system_time_zone=Windows 本地时区（中文时区名经 utf8mb4 结果集返回时被 MySQL 以 ? 占位、无法还原；以 Windows 系统时区 Asia/Singapore 为准；原始占位值见 environment.mysql.system_time_zone_raw） |
| Metabase | v0.66.3.4（hash 109866b, date 2026-12-24）；/api/health → HTTP 200 {"status": "ok"} |
| 数据快照 | snapshot_version 3；published [{"singleton_id": 1, "snapshot_version": 3, "published_at_utc": "2026-12-28T14:32:08.021840", "published_by_batch": 3}]；data_cutoff=2026-07-20T00:00:00+08:00；周数 9（完整 8 + 部分 1） |
| 表行数 | ticket_event=29826；weekly_ticket=47241；weekly_period=15；snapshot_version=3；distinct 工单键=10507；weekly_ticket 最新周 2026-07-20 行数 10507，SUM(open_at_end)=4181 |
- 表行数说明: weekly_ticket=47241 为全部快照版本合计（v1=12、v2=12、v3=47217）；当前发布快照 v3 为 47217 行（fixture big 预期 47217），其余为 schema 003 保留的 superseded 历史快照行（golden/late 导入遗留）；业务查询均按发布快照过滤（v_weekly_summary / v_followup_list 自动取 published）。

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
| ticket_event | ix_ticket_event_key | source, event_id | 否 | BTREE |
| ticket_event | ix_ticket_event_ticket_time | source, ticket_id, occurred_at_utc, event_id | 否 | BTREE |
| ticket_event | ix_ticket_event_time | occurred_at_utc | 否 | BTREE |
| ticket_event | uq_ticket_event_batch_key | batch_id, source, event_id | 是 | BTREE |

- 快照一致性: {"ticket_event_rows": 29826, "expected_event_count": 29826, "event_count_matches_expected": true, "ticket_keys_distinct": 10507, "expected_ticket_count": 10507, "ticket_count_matches_expected": true, "latest_week_matches_expected": true}

## 6. 产物与复现

- 脚本: src/perf_probe.py（仅标准库 + 运行时 PyMySQL；只读；内嵌整改前 S1 基线 SQL 仅作对照，不写库、不修改仓库其他文件）
- 证据: evidence/M10/perf.json（完整机器可读结果，含新旧 SQL 全文、EXPLAIN/EA、公共 10 列逐行一致与公式复算校验、前后耗时对比）、evidence/M10/perf.md（本文件）
- 复现（仓库根目录，PowerShell）: $env:PYTHONUTF8='1'; python src/perf_probe.py --db-port 13326 --run-id review03 --out evidence/M10/perf.json
- 前提: review03 实例运行中（MySQL 127.0.0.1:13326、Metabase 127.0.0.1:13000），已发布快照 v3（fixture big），runtime home 含 secrets/credentials.json 与 pydeps。
- 复现参数: --runs 5 --old-runs 3 --week latest --full-week 2026-06-08 --fixture big（默认值即本次运行）。

## 7. 限制与备注

- 只读采集：未写库、未改 schema/索引/视图/服务配置、未启动/重启实例、未写 git；本轮为 R2 复采（review03 实例，big v3；M03/M06 4 个不发布批次后发布指针仍 v3），DEF-06 新 S1（单 base + 显式周下推）与 DEF-05 最终列（S1 10 列/F2 9 列）保持不变，探针更新跨轮趋势参考/文案后重采 evidence/M10/perf.json、perf.md；未改其他仓库文件。
- 计时口径：单客户端 bi_reader 顺序执行；新 S1（Q1/Q1b）与 Q2 各 1 次 warm-up（记录、不计入 stats）+ 5 次计时（perf_counter；含 execute + fetchall；毫秒）；会话计数增量单独执行 1 次（不计入 timings_ms）。
- 旧基线对照口径：同一实例、同一 bi_reader 连接、同参数（site/team=全部；latest 与 2026-06-08）；先测旧 S1 SQL（warm-up 1 次 + 3 次计时 + 会话计数 1 次 + EXPLAIN/EXPLAIN ANALYZE/FORMAT=JSON），再测新 S1（warm-up 1 次 + 5 次计时 + 会话计数 1 次 + EXPLAIN/EA/FORMAT=JSON）；新旧均已有 warm-up 预热缓存；旧 SQL 计时 3 次、新 SQL 5 次；耗时为共享实例同窗口参考值。
- EXPLAIN 角色：bi_reader 对视图底层表无 EXPLAIN 权限（ERROR 1345: EXPLAIN/SHOW can not be issued; lacking privileges for underlying table），EXPLAIN / EXPLAIN ANALYZE / EXPLAIN FORMAT=JSON 以 ops_migrate 执行（同 SQL/实例/快照）；实际计时与结果校验以 bi_reader 执行。EXPLAIN ANALYZE 的耗时含 instrumentation 且会预热缓存，不用于耗时统计。
- 结果校验：对照 fixtures/big/expected.json；Q1/Q1b 各 36 项 = 35 项业务校验 + 1 项与旧 12 列基线 S1 SQL 同参数公共 10 列逐行一致校验（列名/顺序/行数/值/公共列 SHA-256）；旧 12 列基线本身按 expected 36 项校验（含差异==0、计算期末）；Q2 14 项（输出列 9 列契约、行数、分站点计数、超时/待定计数、唯一性、优先级排序、取值域；big 夹具 lists_included=false，不逐行比对工单清单）。
- DEF-06/DEF-05 验证目标：S1 latest 中位数 < 1000 ms、显式完整周 2026-06-08 中位数 < 100 ms、公共 10 列与旧 12 列基线逐行一致且守恒/首响达标率公式成立；Q2 维持 < 500 ms 且无额外索引。
- Q1 目标周为 latest（2026-07-20 部分周，按 task 约定）；Q1b 使用 2026-06-08（big 最大完整周）；site=全部、team=全部。
- 新旧 S1 差异：旧 S1 的 f（v_weekly_summary 单周筛选）被 grp 的 3 路 UNION ALL 各评估一次，且 sel JOIN 使周过滤无法下推；新 S1 单次引用 f、按站点×团队聚合一次，显式周用 DATE_SUB(DATE({week}), INTERVAL WEEKDAY(DATE({week})) DAY) 字面量下推；latest 分支用标量子查询 MAX(week_start)（非常量，仍单次全视图物化）。DEF-06 保持原 12 列列名/顺序/格式、ORDER BY、零分母文案、模板变量与 site/team 过滤；DEF-05 最终列在此基础上将 S1 精简为 10 列（去 计算期末/差异），公共 10 列与旧 12 列基线逐行一致，守恒由“是否通过”表达且公式成立，首响达标率按 达标分子/到期分母 复算成立。
- 旧基线备份：<runtime-home>/tmp/S1_conservation.old.sql（整改前仓库文件全文备份）；旧 S1 全文亦记录在 def06.old_sql.sql。
- SHA256SUMS.txt 与 docs/REVIEW 的最终哈希/数值由 lead 在本轮证据落盘并完成复核后统一更新（本探针只读采集、不写其他仓库文件）；若后续重跑 setup_metabase/verify_metabase/fixtures QA，以最终仓库记录与 evidence/INDEX.json 为准（详见 recommendation.verification_required）。
- Q2 选择 F2（期末开放工单明细，4181 行，DEF-05 最终 9 列）作为跟进清单核心读路径；F1（超时未响应清单，1473 行）是同一视图加 is_overdue_unreplied=1 的子集，Q2 已校验该 1473 行计数，未单独计时。
- 脱敏：落盘前递归替换绝对路径（runtime home/仓库/用户目录/TEMP/盘符路径）为 <runtime-home>/<repo>/<user-home>/<temp>/<path>；未写密码、凭据、token、连接串。
- Innodb_rows_read 口径：MySQL 8.4 的 Innodb_rows_read 为 InnoDB 全局计数（实测另一会话执行 47241 行查询会使本会话差值增加），含实例其他会话并发，仅作量级参考；会话级行读证据以 Handler_read_next 为准。
- 环境噪声：开发机与 Metabase 共享；采样非受控空闲窗口；耗时仅代表本实例本次运行，用于前后对照与基线，不作为 SLA。
- 历史参考：① 整改前旧证据（run m10-perf-review01-20261228T064414Z，2026-12-28T06:44:14Z 采集）Q1 latest 中位 1845.49 ms、Q2 中位 97.54 ms，已被后续证据覆盖；② DEF-06 整改后 / DEF-05 列精简前 12 列旧证据（run m10-perf-review02-20261228T104009Z，2026-12-28T10:40:09Z 采集，18:48 服务中断前；备份 <runtime-home>/tmp/perf_12col_1840.json 与 .md）：旧 12 列基线 latest 3 次 [1398.60, 1386.60, 1582.62] 中位 1398.60 ms、full-week 3 次 [1473.45, 1384.73, 1325.76] 中位 1384.73 ms；新 S1 12 列 latest 5 次中位 428.89 ms、full-week 中位 17.95 ms（3.26× / 77.14×）；Q2 12 列中位 77.13 ms；见 def06.historical_12col_reference 与 perf.md 第 2 节历史参考；③ DEF-05 最终 10 列首轮证据（run m10-perf-review02-20261228T113336Z，2026-12-28T19:33:36Z，与 M09 并发窗口；备份 <runtime-home>/tmp/perf_review02_10col_1933.json 与 .md）：Q1 latest 5 次 [621.75, 501.37, 572.14, 553.63, 698.32] 中位 572.14 ms、Q1b 06-08 5 次 [29.59, 22.29, 24.58, 23.65, 29.09] 中位 24.58 ms、Q2 5 次 [108.12, 75.97, 78.64, 72.15, 71.00] 中位 75.97 ms（同轮旧 12 列基线 1784.66 / 2076.16 ms，3.12× / 84.47×；S1 10 列/F2 9 列、Q2 4181 行、36/36/36/36/14/14 pass）；见 summary.historical_rounds_reference 与 perf.md 第 2 节三轮趋势；本轮 review03 为 R2 复采。
- 跨轮对照与负载说明：采集窗口——review03 于 2026-12-29 11:09（UTC+8）重启完成后、M07 与浏览器验收均未运行的空窗采集（AC 供电、无并发压测、无活跃浏览器会话；review03 Metabase 在线）；主机单次采样可用内存 0.74 GiB。三轮中位（Q1 latest / Q1b 06-08 / Q2）为 review01 旧 S1 基线 1845.49 / — / 97.54 ms（整改前）→ review02 10 列首轮 572.14 / 24.58 / 75.97 ms（与 M09 并发窗口；同轮旧 12 列基线 1784.66 / 2076.16 ms，3.12× / 84.47×）→ 本轮 663.41 / 28.17 / 106.37 ms（R2 复采；较 review02 +16.0% / +14.6% / +40.0%；同窗口重测旧 12 列基线 1876.40 / 1859.78 ms，较 review02 的 1784.66 / 2076.16 ms +5.1% / -10.4%）；同窗口旧/新加速比 2.83× / 66.02× 与 review02 的 3.12× / 84.47× 同一量级，10 列仅少输出 2 列、执行计划不变；绝对值受共享主机负载/并发（review02 与 M09 并发；本轮 R2 复采在 review03 重启后的空窗采集，无 M07/浏览器并发，review03 仍服务 Metabase、可能有其他只读会话）与实例缓存状态影响，以同轮旧/新对照与目标达成为准。
- DEF-05 最终列说明：当前 S1 为 10 列（去 计算期末/差异，守恒由“是否通过”表达），F2 为 9 列（去 团队/到期时间/首响时间）；探针以 S1_EXPECTED_COLUMNS / F2_EXPECTED_COLUMNS 断言列名与顺序；旧 12 列基线仅用于公共 10 列逐行一致对照（全列 SHA 不同、列名相等为 False）；若后续再调整列，需同步更新常量并重跑本探针、刷新证据。
