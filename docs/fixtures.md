# Fixtures 与合成数据生成器（src/generate.py）

> 本文件由 `python src/generate.py --fixture all` 自动生成（生成器 v1.0.0；generated_at = 2026-12-28T00:00:00+08:00 为固定值；默认 seed = 20260601）；请勿手改。完整清单见 `fixtures/MANIFEST.json`，逐夹具可读预期见 `fixtures/<夹具>/EXPECTED.md`。

## 1. 种子与规模

- 随机种子：`seed = 20260601`（默认 20260601）。只影响 big 的随机工单/跨来源对/跨周重开/P2 边界样本；其余 9 个夹具是固定手写数据（seed 仅作调用参数记录）。重复生成字节一致（行序、LF、UTF-8 无 BOM、固定 generated_at 均确定）。
- big：29826 行、10507 个工单键（(source,ticket_id)）、10447 个 ticket_id；sha256 = `aeed786331eee348b36137827689d1fca8dfb36650239ae4d3cc7c02296d2859`（3767078 bytes）。
- big 物化周 = 9（8 个完整周 2026-05-25..2026-07-13 + 1 个部分周 2026-07-20，period_end = data_cutoff = 2026-07-20T00:00:00+08:00）；随机工单只在 2026-06-08..2026-07-13 六周内创建；站点 3 个（华东/华南/华北）、团队 3 个（一组/二组/三组）、来源 3 个（helpdesk/email/portal）、优先级 P1/P2 混合；含跨来源同号 60 对、跨周重开 150 张、P2 恰 4h 24 张、P2 超 1s 24 张、P2 周日晚未回复 25 张（含 golden E），并内嵌 golden 全部 11 行与 late 的 1 行。
- 其余夹具规模：golden 11 行 / 3 周；late 1 行（D 的迟到 REPLY）；pending 2 行 / 1 周；edge 15 行 / 2 周；场景 pending_only 1 行 / 1 周、boundary 2 行 / 2 周、custom_week 15 行 / 2 周、conflict 3 行（整批拒绝）、bad_mixed 18 行（整批阻断）。
- 合计 10 个夹具 events.csv 29894 行（big 占 29826 行）。

## 2. 如何再生成

```powershell
python src/generate.py --fixture all --out fixtures   # 全部夹具 + fixtures/MANIFEST.json + fixtures/README.md + docs/fixtures.md
python src/generate.py --fixture big --seed 20260601  # 只生成 big（默认写入 fixtures/big/）
python src/generate.py --list                         # 列出夹具名/目录
python -m unittest tests.test_offline_generate -v     # 离线测试（<20s，无需数据库/网络）
```

- 兼容 `--profile`（等价 `--fixture`）；`--fixture` 可重复；缺省 = 全部。单夹具 `--out DIR`：若 DIR 末段等于夹具名则直接写入 DIR，否则写入 DIR/<夹具相对目录>（例如 DIR/scenarios/conflict）。
- 生成器纯 Python 标准库；自检使用生成器内部的独立解析/合同校验/状态机重放/参考周聚合，不 import src/load.py、src/timeutil.py 或 sql/views。

## 3. 如何导入

```powershell
python src/migrate.py apply
# 周夹具：--fixture 只解析 fixtures/<name>/events.csv
python src/load.py --run-id 20260601-golden  --fixture golden
python src/load.py --run-id 20260601-late    --fixture late     # 需先导 golden（late 只有 D 的迟到 REPLY，单独导入被拒）
python src/load.py --run-id 20260601-big     --fixture big      # 独立可导；golden+late 已导时 12 行按重复跳过
python src/load.py --run-id 20260601-pending --fixture pending
python src/load.py --run-id 20260601-edge    --fixture edge
# 场景夹具：位于 fixtures/scenarios/<name>/，用 --file
python src/load.py --run-id sc-pending_only --file fixtures/scenarios/pending_only/events.csv
python src/load.py --run-id sc-boundary     --file fixtures/scenarios/boundary/events.csv
python src/load.py --run-id sc-custom_week  --file fixtures/scenarios/custom_week/events.csv
python src/load.py --run-id sc-conflict     --file fixtures/scenarios/conflict/events.csv     # golden 之后导入：整批 rejected，库不变
python src/load.py --run-id sc-bad_mixed    --file fixtures/scenarios/bad_mixed/events.csv    # 整批 blocked，0 行入库
```

- 去重键 (source, event_id)；工单键 (source, ticket_id)；文件名不参与去重。
- 各批次的 input/new/duplicate/rejected/blocked 与 reject_rows（row_no=物理 CSV 行号，表头=1；data_row=数据行号）见 fixtures/<夹具>/expected.json 的 batches / batch_views 与 EXPECTED.md。

## 4. 人工预期（速览）

### 4.1 golden（周 2026-06-01）

| 工单 | 站点 | 团队 | 优先级 | 事件 | 预期结论 |
| --- | --- | --- | --- | --- | --- |
| A | 华东站点 | 实施一组 | P1 | CREATE 05-31 22:00（周日，属 05-25 周）；无 REPLY | 05-25 周：新增 1、首响 0/1=0.00%、超时未响应 1（1.0h，due 05-31 23:00）、期末开放 1；06-01 周与 06-08 部分周：超时未响应（06-08 00:00 时超时 169.0h） |
| B | 华东站点 | 实施一组 | P1 | CREATE 06-01 00:00 / REPLY 01:00 / RESOLVE 02:00 | 06-01 周新增、首响 60min=due 达标；解决 1；期末不开放 |
| C | 华北站点 | 实施二组 | P1 | CREATE 06-02 10:00 / REPLY 11:01 / RESOLVE 12:00 / REOPEN 06-03 09:00 | 06-01 周新增 1、解决 1、重开 1、期末开放 1；首响 61min>60min 不达标（仍计入分母）；已回复故不进超时未响应清单 |
| D | 华南站点 | 实施三组 | P1 | CREATE 06-04 09:00（golden 中无 REPLY） | 06-01 周新增 1、期末开放 1、超时未响应（due 06-04 10:00 → 06-08 00:00 超时 86.0h）；06-08 部分周仍超时 86.0h；late 补 09:30 REPLY 后达标（30min） |
| E | 华东站点 | 实施一组 | P2 | CREATE 06-07 23:30（周日，无 REPLY） | 06-01 周待定（due 06-08 03:30 > period_end 06-08 00:00，不计首响分母）；06-08 部分周仍待定 |
| F | 华南站点 | 实施三组 | P1 | CREATE 06-08 00:00 | 属 06-08 部分周：新增 1、待定（due 01:00 > period_end 06-08 00:00）；06-01 周无 F |

- 2026-06-01 周：新增 4（B,C,D,E）、期初 1（A）、解决 2（B,C）、重开 1（C）、期末 4（A,C,D,E）、首响 1/3=33.33%、待定 1（E）、超时未响应 [A,D]；逐站点守恒：华东 1+2−1+0=2、华北 0+1−1+1=1、华南 0+1−0+0=1。
- 2026-05-25 周只有 A 新建（0/1=0.00%、超时 1、期末 1）；2026-06-08 部分周（period_end=cutoff=06-08 00:00）只有 F 新建（期末 A,C,D,E,F；0/0=暂无到期样本；待定 F；超时 [A,D]）。

### 4.2 周夹具与场景夹具逐周摘要

| 夹具 | 周 | 类型 | 期初 | 新增 | 解决 | 重开 | 期末 | 首响 | 待定 | 超时 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| golden | 2026-05-25 | 完整 | 0 | 1 | 0 | 0 | 1 | 0/1 = 0.00% | 0 | 1 |
| golden | 2026-06-01 | 完整 | 1 | 4 | 2 | 1 | 4 | 1/3 = 33.33% | 1 | 2 |
| golden | 2026-06-08 | 部分 | 4 | 1 | 0 | 0 | 5 | 暂无到期样本 | 1 | 2 |
| late | 2026-05-25 | 完整 | 0 | 1 | 0 | 0 | 1 | 0/1 = 0.00% | 0 | 1 |
| late | 2026-06-01 | 完整 | 1 | 4 | 2 | 1 | 4 | 2/3 = 66.67% | 1 | 1 |
| late | 2026-06-08 | 部分 | 4 | 1 | 0 | 0 | 5 | 暂无到期样本 | 1 | 1 |
| pending | 2025-12-01 | 部分 | 0 | 2 | 0 | 0 | 2 | 暂无到期样本 | 2 | 0 |
| edge | 2026-09-07 | 完整 | 0 | 6 | 4 | 0 | 2 | 3/5 = 60.00% | 1 | 1 |
| edge | 2026-09-14 | 部分 | 2 | 0 | 0 | 1 | 3 | 暂无到期样本 | 0 | 1 |
| pending_only | 2026-06-01 | 部分 | 0 | 1 | 0 | 0 | 1 | 暂无到期样本 | 1 | 0 |
| boundary | 2026-06-01 | 完整 | 0 | 1 | 0 | 0 | 1 | 暂无到期样本 | 1 | 0 |
| boundary | 2026-06-08 | 部分 | 1 | 1 | 0 | 0 | 2 | 暂无到期样本 | 1 | 0 |
| custom_week | 2026-09-07 | 完整 | 0 | 5 | 4 | 1 | 2 | 3/4 = 75.00% | 1 | 0 |
| custom_week | 2026-09-14 | 部分 | 2 | 0 | 0 | 1 | 3 | 暂无到期样本 | 0 | 1 |

- late：补录后 06-01 首响 2/3=66.67%、超时 [A]（原 1/3=33.33%、[A,D]），期末仍 4（A,C,D,E）、解决 2、重开 1。
- pending：仅 2025-12-01 部分周（period_end=2025-12-07 23:30=cutoff），新增 2、期末 2、首响分母 0 显示“暂无到期样本”、待定 2、超时 0；2025-12-08 无事件不物化（空周）。
- edge：09-07 新增 6、解决 4、重开 0、期末 2、首响 3/5=60.00%、待定 1、超时 [portal:T-1001 133h]；09-14 期初 2+新增 0−解决 0+重开 1=期末 3（单张 T-1002 口径 0+0−0+1=1）、首响 0/0=暂无到期样本、待定 0、超时 [portal:T-1001 133h]。
- **pending_only**（1 行）：单张 P2 待定：helpdesk:T-7001（华东站点/实施一组/P2）CREATE 2026-06-07T23:30:00+08:00 无 REPLY；cutoff=06-07 23:30 → 仅 06-01 部分周（period_end=06-07 23:30）：新增 1、期末 1、首响 0/0=暂无到期样本、待定 1、超时 0。
- **boundary**（2 行）：周界：T-9101 在 06-07 23:59:59 创建（06-01 周），T-9102 在 06-08 00:00:00 创建（06-08 周）；cutoff 恰为周一 00:00:00，物化 06-01 完整周 + 06-08 部分周（各 1 张待定，首响 0/0）。
- **custom_week**（15 行）：两周手工可核验场景：跨来源同号 T-9001（helpdesk/email）、跨周重开（email:T-9001 于 09-14 09:00）、P2 恰 4h/超 1s（T-9002/T-9003）、周日晚待定（T-9004）转 09-14 部分周超时 5.5h；09-07 首响 3/4=75.00%。
- **conflict**（3 行）：golden 之后导入：3 行（B 的 REPLY 01:05 与 golden 01:00 同键冲突；E 的 CREATE priority=P1 与 golden P2 冲突；合法新单 G）。整批 rejected（0 行入库，库内状态保持 golden）；单独导入也 rejected（B 无 CREATE）。合并校验共 6 条错误，见 expected.json。
- **bad_mixed**（18 行）：18 数据行混入 8 类坏行（缺列、无时区、P3、未创建先 REPLY、同刻 RESOLVE+REOPEN、已解决后 REPLY、开放直接 REOPEN、属性中途变更）+ 合法新单 H/I → 整批 blocked（0 行入库，含 H/I 也不得入库）。解析错 2 条 + 校验错 6 条，见 expected.json。

### 4.3 big

| 周 | 类型 | 期初 | 新增 | 解决 | 重开 | 期末 | 首响 | 待定 | 超时 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 2026-05-25 | 完整 | 0 | 1 | 0 | 0 | 1 | 0/1 = 0.00% | 0 | 1 |
| 2026-06-01 | 完整 | 1 | 4 | 2 | 1 | 4 | 2/3 = 66.67% | 1 | 1 |
| 2026-06-08 | 完整 | 4 | 1759 | 1059 | 0 | 704 | 1006/1752 = 57.42% | 7 | 251 |
| 2026-06-15 | 完整 | 704 | 1717 | 1047 | 12 | 1386 | 975/1709 = 57.05% | 8 | 491 |
| 2026-06-22 | 完整 | 1386 | 1737 | 1069 | 33 | 2087 | 1022/1728 = 59.14% | 9 | 754 |
| 2026-06-29 | 完整 | 2087 | 1754 | 1102 | 25 | 2764 | 1056/1751 = 60.31% | 3 | 973 |
| 2026-07-06 | 完整 | 2764 | 1791 | 1122 | 34 | 3467 | 1049/1785 = 58.77% | 6 | 1232 |
| 2026-07-13 | 完整 | 3467 | 1743 | 1076 | 46 | 4180 | 1027/1740 = 59.02% | 3 | 1473 |
| 2026-07-20 | 部分 | 4180 | 1 | 0 | 0 | 4181 | 暂无到期样本 | 1 | 1473 |

- 05-25 周只有 A；06-01 周只有 golden A–F + late 的 D REPLY（= late 数字）；06-08 周期初 A,C,D,E、新增 F + 随机单；07-20 部分周期初=07-13 期末、新增 1（BIG-BND-01）、待定 1、首响 0/0=暂无到期样本、超时清单同 07-13。
- 逐周逐站点/逐团队守恒、跨来源/重开/P2 边界样本核验详见 fixtures/big/expected.json 与 fixtures/big/EXPECTED.md。

## 5. 口径与歧义（最合理解释）

- **P1 / P2 首响 SLA**：P1 due = CREATE + 60 分钟；P2 due = CREATE + 240 分钟。首响 = 该工单最早一条 REPLY 的 occurred_at。first_reply <= due 即达标（相等算达标；P2 恰好 4h 达标、4h+1s 不达标）。
- **首响分子 / 分母 / 零分母**：分母 = 本周新建 且（已回复 或 due <= period_end）；分子 = 本周新建 且 已回复 且 first_reply <= due。分母为 0 时显示“暂无到期样本”，rate_percent 为 null，绝不显示 100%。
- **pending（待定）口径**：pending = 本周新建 且 无 REPLY 且 due > period_end（与是否已解决无关；采用 lead 最终口径 A）。待定工时不计入首响分母（未到期），也不计入超时未响应清单。
- **overdue_unreplied（超时未响应）口径**：只统计 period_end 时仍为 OPEN 且从未 REPLY、且 due <= period_end 的工单；已回复但首响超过 SLA 的工单（如 golden 的 C）不计入该清单。超时长度 = period_end - due（按小时，保留 1 位小数）。排序：priority(P1<P2) 升序、超时长度降序、ticket 升序。
- **重开不重置首响**：首响始终取该 ticket 最早一条 REPLY；REOPEN 之后的新 REPLY 不改变首响，也不把该单算作新单。跨周重开只增加 REOPEN 所在周的 reopened 与期末开放数（edge 的 helpdesk:T-1002、custom_week 的 helpdesk:T-9001）。
- **物化周与空周**：物化周 = 最早事件所在周 .. data_cutoff 所在周（含）；data_cutoff = MAX(occurred_at)；period_end = min(week_end, data_cutoff)；is_complete = (week_end <= data_cutoff)。无任何事件的周不物化（例如 pending 的 2025-12-08 周：无数据/空周，不产生全 0 行）。
- **golden/late 的期初与 A 的超时小时**：A 于 2026-05-31 22:00（周日，属 2026-05-25 周）创建，P1 due 23:00，周末未回复 → 2026-05-25 周首响 0/1 = 0.00%、超时 1.0h、期末开放 1 张。到 2026-06-01 周 A 是期初开放工单，超时长度按 period_end（2026-06-08 00:00）− due（2026-05-31 23:00）= 169.0h；到 2026-06-08 部分周仍为 169.0h（早期草稿的 145h 系笔误，已更正）。
- **edge 2026-09-14 周守恒的两种口径**：全数据集守恒：期初 2（helpdesk:T-1005、portal:T-1001）+ 新增 0 − 解决 0 + 重开 1（helpdesk:T-1002）= 期末 3。任务书原文“期初 0 + 新增 0 − 解决 0 + 重开 1 = 期末 1”是单张重开工单 T-1002 的口径。两者在 expected/EXPECTED.md 中并列说明；按站点拆分后守恒同样成立。
- **big 的 8 个完整周与 9 个物化周**：任务要求 8 个完整周 2026-05-25..2026-07-13；额外手工边界单 BIG-BND-01 的 CREATE 恰为 2026-07-20T00:00:00+08:00，使 data_cutoff = 07-20 00:00:00，因此物化周多出 2026-07-20 部分周（period_end=cutoff，期初=07-13 期末、新增 1、待定 1、首响 0/0 显示“暂无到期样本”），共 9 个物化周（8 完整 + 1 部分）。所有随机事件 occurred_at 均 < 2026-07-20T00:00:00+08:00。
- **跨来源同号**：工单主键是 (source, ticket_id)，不是 ticket_id。同一 ticket_id 在不同 source 下是两张独立工单，各自维护状态机、首响与守恒。clean 夹具中 golden/late/pending/boundary/pending_only 的票据标签用 ticket_id；edge/custom_week 与 big 用 source:ticket_id 以区分同号。
- **整批拒绝 / 阻断语义**：conflict 与 bad_mixed 均按整批原子处理：任何一行冲突/非法都会使整批 rejected/blocked，合法行也不得入库（0 行发布）。row_no 采用物理 CSV 行号（表头为第 1 行，数据行 i 对应 row_no=i+1），与 load.py/rules.py 的 reject_row.row_no 一致；data_row 为数据行号（1..N）。
- **事件发生时间与周归属**：周归属只看 occurred_at 换算到北京时间后的瞬时，且只转换一次；ingested_at 只要求 >= occurred_at（或按计划及时入库），不改变周归属。CSV 中 occurred_at/ingested_at 必须带显式偏移（+08:00、Z、+00:00、-05:00 等），同一工单的事件按实际瞬时排序且不得同刻。

## 6. 自检与测试

- 生成器 self_check：10 个夹具全部通过 = True（共 1240 项检查、失败 0）；逐项见各 fixtures/<夹具>/manifest.json 的 self_check.checks。
- 独立离线测试：`tests/test_offline_generate.py`（unittest + 标准库）：重复生成字节一致/哈希稳定、CSV 表头/列数/时区偏移、event_id 唯一、状态机合法、big 周数/规模/3 站点/golden+late 内嵌一致、pending 仅 1 周、edge 专项、expected.json 字段齐全、manifest 统计与 events.csv 实际统计一致。
- 根清单：`fixtures/MANIFEST.json`（含各文件 sha256/bytes 与自检汇总）；可读总览：`fixtures/README.md`。

---

文档结束；生成器 v1.0.0（2026-12-28T00:00:00+08:00）。
