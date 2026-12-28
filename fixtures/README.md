# Fixtures — 确定性合成数据夹具（service-ops-bi）

> 本目录由 `src/generate.py` v1.0.0 自动生成（generated_at = 2026-12-28T00:00:00+08:00 固定值；默认 seed = 20260601）；请勿手改 events.csv / manifest.json / expected.json / EXPECTED.md。口径变更请改生成器后重新生成。

- 机器可读总清单：`fixtures/MANIFEST.json`（各文件 sha256/bytes、规模、自检、导入顺序）。
- 说明文档：`docs/fixtures.md`；每个夹具的可读预期：`fixtures/<夹具>/EXPECTED.md`（含逐周/逐站点/逐团队表与人工手算依据）。
- 离线测试：`tests/test_offline_generate.py`（unittest + 标准库，无数据库/网络依赖）。

## 1. 夹具总览

| 夹具 | 目录 | events.csv 行数 | 物化周（完整） | 预期导入结果 | 说明 |
| --- | --- | --- | --- | --- | --- |
| golden | fixtures/golden | 11 | 3（完整 2） | committed | Golden 周 2026-06-01（计划 §5 的 A–F） |
| late | fixtures/late | 1 | 3（完整 2） | committed | Late 补录：D 的迟到 REPLY（导入 golden 之后生效） |
| big | fixtures/big | 29826 | 9（完整 8） | committed | Big 规模夹具：8 个完整周 + 10,500 个随机 ticket key + golden/late 内嵌 + 手工边界单 |
| pending | fixtures/pending | 2 | 1（完整 0） | committed | Pending 待定周 2025-12-01（分母 0 → 暂无到期样本） |
| edge | fixtures/edge | 15 | 2（完整 1） | committed | Edge 边界样本：跨来源同号 / 跨周重开 / P2 4h 与 +1s / 待定 / 时区周界 |
| pending_only | fixtures/scenarios/pending_only | 1 | 1（完整 0） | committed | Scenario pending_only：唯一工单待定（部分周，分母 0） |
| boundary | fixtures/scenarios/boundary | 2 | 2（完整 1） | committed | Scenario boundary：周日 23:59:59 vs 周一 00:00:00（cutoff 恰为周一 00:00） |
| custom_week | fixtures/scenarios/custom_week | 15 | 2（完整 1） | committed | Scenario custom_week：09-07/09-14 两周手算样本（跨来源同号/跨周重开/P2 边界/待定） |
| conflict | fixtures/scenarios/conflict | 3 | 0（完整 0） | rejected | Batch conflict：golden 之后追加同键不同内容 + 合法新单 G → 整批拒绝 |
| bad_mixed | fixtures/scenarios/bad_mixed | 18 | 0（完整 0） | blocked | Batch bad_mixed：合法新单 H/I + 8 类坏行混在同一批 → 整批 blocked |

- 周夹具（默认导入 5 个）：golden, late, big, pending, edge，位于 `fixtures/<name>/`，可用 `python src/load.py --run-id <id> --fixture <name>` 导入。
- 场景夹具：pending_only, boundary, custom_week, conflict, bad_mixed，位于 `fixtures/scenarios/<name>/`；load.py 的 `--fixture` 只解析 fixtures/<name>/events.csv，场景夹具请用 `--file fixtures/scenarios/<name>/events.csv`。
- 批次拒绝夹具：conflict, bad_mixed（预期整批 rejected/blocked，0 行入库；属于场景夹具，不随默认 5 个夹具导入）。
- 全部 10 个夹具合计 events.csv 29894 行（可独立解析 29892 行）；big 一个夹具占 29826 行。

## 2. 如何再生成

```powershell
# 生成全部 10 个夹具到 fixtures/（同时写 fixtures/MANIFEST.json、fixtures/README.md、docs/fixtures.md）
python src/generate.py --fixture all --out fixtures

# 只生成一个夹具（默认写入 fixtures/<夹具相对目录>；--out 末段等于夹具名时直接写入该目录）
python src/generate.py --fixture golden
python src/generate.py --fixture big --seed 20260601

# 列出夹具名/目录；运行离线测试
python src/generate.py --list
python -m unittest tests.test_offline_generate -v
```

- 兼容参数：`--profile` 与 `--fixture` 等价（可重复）；`--all` 等价 `--fixture all`；缺省参数即生成全部到 fixtures/。
- 确定性：行序按 (occurred_at 瞬时, source, event_id) 升序；CSV 为 UTF-8 无 BOM、LF、末尾换行；generated_at 固定；JSON 以 UTF-8 + 2 空格缩进 + 末尾换行写出。重复运行字节一致（见 tests/test_offline_generate.py 的哈希稳定性测试）。
- seed 只影响 big 的随机部分；换 seed 后 big 的行数/工单数/样本结构与哈希会变化（自检会按 seed 调整期望）。默认 seed=20260601 是本仓库交付夹具所用的值。

## 3. 如何导入

```powershell
# 0) 初始化数据库对象（只需一次；见 docs/runbook.md）
python src/migrate.py apply

# 1) 默认 5 个周夹具（使用 --fixture）
python src/load.py --run-id 20260601-golden  --fixture golden
python src/load.py --run-id 20260601-late    --fixture late     # 必须在 golden 之后：late 只有 D 的 REPLY，单独导入会因 D 无 CREATE 被拒
python src/load.py --run-id 20260601-big     --fixture big      # 可独立导入；若已导 golden+late，内嵌的 12 行按重复事件跳过
python src/load.py --run-id 20260601-pending --fixture pending
python src/load.py --run-id 20260601-edge    --fixture edge

# 2) 场景夹具（使用 --file；fixture_name 取父目录名）
python src/load.py --run-id sc-pending_only --file fixtures/scenarios/pending_only/events.csv
python src/load.py --run-id sc-boundary     --file fixtures/scenarios/boundary/events.csv
python src/load.py --run-id sc-custom_week  --file fixtures/scenarios/custom_week/events.csv

# 3) 批次拒绝夹具：先导入 golden，再导入 conflict（预期整批 rejected，库内仍为 golden 状态）
python src/load.py --run-id sc-conflict --file fixtures/scenarios/conflict/events.csv
python src/load.py --run-id sc-bad_mixed --file fixtures/scenarios/bad_mixed/events.csv   # 预期整批 blocked，0 行入库
```

- 导入批次结果（新增/重复/拒绝/阻断、reject_rows 的 row_no/error_code/message）以各夹具 expected.json 的 batches 与 EXPECTED.md 为准；row_no 是物理 CSV 行号（表头为第 1 行，数据行 i 对应 row_no=i+1）。
- 去重键是 (source, event_id)，工单键是 (source, ticket_id)；文件名不参与去重。
- conflict 单独导入（不经 golden）同样被拒（B 的首条事件是 REPLY）；canonical 验收场景是 golden 之后导入。big 独立导入与 golden+late 之后导入均为合法场景，见 big/expected.json 的 batches。

## 4. 固定人工预期速览

### 4.1 golden — 计划 §5 的 A–F（周 2026-06-01）

| 工单 | 站点 | 团队 | 优先级 | 事件 | 预期结论 |
| --- | --- | --- | --- | --- | --- |
| A | 华东站点 | 实施一组 | P1 | CREATE 05-31 22:00（周日，属 05-25 周）；无 REPLY | 05-25 周：新增 1、首响 0/1=0.00%、超时未响应 1（1.0h，due 05-31 23:00）、期末开放 1；06-01 周与 06-08 部分周：超时未响应（06-08 00:00 时超时 169.0h） |
| B | 华东站点 | 实施一组 | P1 | CREATE 06-01 00:00 / REPLY 01:00 / RESOLVE 02:00 | 06-01 周新增、首响 60min=due 达标；解决 1；期末不开放 |
| C | 华北站点 | 实施二组 | P1 | CREATE 06-02 10:00 / REPLY 11:01 / RESOLVE 12:00 / REOPEN 06-03 09:00 | 06-01 周新增 1、解决 1、重开 1、期末开放 1；首响 61min>60min 不达标（仍计入分母）；已回复故不进超时未响应清单 |
| D | 华南站点 | 实施三组 | P1 | CREATE 06-04 09:00（golden 中无 REPLY） | 06-01 周新增 1、期末开放 1、超时未响应（due 06-04 10:00 → 06-08 00:00 超时 86.0h）；06-08 部分周仍超时 86.0h；late 补 09:30 REPLY 后达标（30min） |
| E | 华东站点 | 实施一组 | P2 | CREATE 06-07 23:30（周日，无 REPLY） | 06-01 周待定（due 06-08 03:30 > period_end 06-08 00:00，不计首响分母）；06-08 部分周仍待定 |
| F | 华南站点 | 实施三组 | P1 | CREATE 06-08 00:00 | 属 06-08 部分周：新增 1、待定（due 01:00 > period_end 06-08 00:00）；06-01 周无 F |

- 周 2026-06-01：新增 4、期初 1、解决 2、重开 1、期末 4（A,C,D,E）、首响达标 1/3 = 33.33%（B 达标；C、D 计入分母未达标）、待定 1（E）、超时未响应 [A,D]；逐站点守恒：华东（期初 1+新增 2−解决 1+重开 0=期末 2）、华北（0+1−1+1=1）、华南（0+1−0+0=1）。
- 另注：周 2026-05-25 只有 A 新建（0/1=0.00%、超时 1、期末开放 1）；周 2026-06-08（部分周，period_end=2026-06-08 00:00，cutoff 由 F 的 CREATE 决定）只有 F 新建（期末开放 A,C,D,E,F；首响 0/0 显示“暂无到期样本”；待定 F；超时 [A,D]）。

### 4.2 周夹具逐周摘要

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

- late（在 golden 之后导入）：06-01 首响 1/3=33.33% → 2/3=66.67%（D 补 09:30 REPLY，30min 达标）；超时未响应 [A,D] → [A]；期末仍 4（A,C,D,E）、解决 2、重开 1、新增 4、期初 1 不变；06-08 部分周超时 [A,D] → [A]。
- pending：周 2025-12-01 只有 1 个物化周（部分周，period_end=2025-12-07 23:30=cutoff）：新增 2（PEND-01 23:00、PEND-02 23:30 创建，均 P2 无回复）、期末 2、首响分母 0 显示“暂无到期样本”（不是 100%）、待定 2、超时未响应 0；周 2025-12-08 无事件、不物化（空周）。
- edge：周 2026-09-07（完整）新增 6、期初 0、解决 4、重开 0、期末 2（helpdesk:T-1005、portal:T-1001）、首响 3/5=60.00%、待定 1（helpdesk:T-1005）、超时 [portal:T-1001（P1，133.0h）]；周 2026-09-14（部分，period_end=2026-09-14 00:00）期初 2、新增 0、解决 0、重开 1（helpdesk:T-1002）、期末 3、首响 0/0=暂无到期样本、待定 0、超时 [portal:T-1001 133.0h]；09-14 全数据集守恒 2+0−0+1=3（单张 T-1002 口径 0+0−0+1=1）。

### 4.3 big — 8 个完整周 + 随机工单 + golden/late 内嵌

- seed = 20260601；events.csv 29826 行，sha256 = `aeed786331eee348b36137827689d1fca8dfb36650239ae4d3cc7c02296d2859`（3767078 bytes）；distinct ticket keys = 10507、distinct ticket_id = 10447。
- 物化 9 周（8 完整周 2026-05-25..2026-07-13 + 1 部分周 2026-07-20，period_end=2026-07-20 00:00；cutoff 由手工边界单 BIG-BND-01 的 CREATE 决定）；随机工单只在 06-08..07-13 六周内创建；3 站点（华东/华南/华北）、3 团队（一组/二组/三组）、3 来源（helpdesk/email/portal）、P1/P2 混合。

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

- 05-25 周只有 golden A；06-01 周只有 golden A–F + late 的 D REPLY（数字与 late 一致）；06-08 周期初 4（A,C,D,E）、新增 = F + 随机新建，之后 6 个随机周连续结转；07-20 部分周：期初 = 07-13 期末、新增 1（BIG-BND-01）、待定 1、首响 0/0=暂无到期样本、超时清单与 07-13 相同。
- 构造样本：跨来源同号 60 对（120 个 key，email+portal / email+helpdesk / portal+helpdesk 各 30/15/15 对）；跨周重开 150 张；P2 恰 4h 24 张；P2 超 1s 24 张；P2 周日晚未回复 25 张（24 随机 + golden E）。完整校验见 fixtures/big/EXPECTED.md 与 expected.json 的 big_profile.engineered_samples。

### 4.4 场景夹具要点

- **pending_only**（1 行）：单张 P2 待定：helpdesk:T-7001（华东站点/实施一组/P2）CREATE 2026-06-07T23:30:00+08:00 无 REPLY；cutoff=06-07 23:30 → 仅 06-01 部分周（period_end=06-07 23:30）：新增 1、期末 1、首响 0/0=暂无到期样本、待定 1、超时 0。
- **boundary**（2 行）：周界：T-9101 在 06-07 23:59:59 创建（06-01 周），T-9102 在 06-08 00:00:00 创建（06-08 周）；cutoff 恰为周一 00:00:00，物化 06-01 完整周 + 06-08 部分周（各 1 张待定，首响 0/0）。
- **custom_week**（15 行）：两周手工可核验场景：跨来源同号 T-9001（helpdesk/email）、跨周重开（email:T-9001 于 09-14 09:00）、P2 恰 4h/超 1s（T-9002/T-9003）、周日晚待定（T-9004）转 09-14 部分周超时 5.5h；09-07 首响 3/4=75.00%。
- **conflict**（3 行）：golden 之后导入：3 行（B 的 REPLY 01:05 与 golden 01:00 同键冲突；E 的 CREATE priority=P1 与 golden P2 冲突；合法新单 G）。整批 rejected（0 行入库，库内状态保持 golden）；单独导入也 rejected（B 无 CREATE）。合并校验共 6 条错误，见 expected.json。
- **bad_mixed**（18 行）：18 数据行混入 8 类坏行（缺列、无时区、P3、未创建先 REPLY、同刻 RESOLVE+REOPEN、已解决后 REPLY、开放直接 REOPEN、属性中途变更）+ 合法新单 H/I → 整批 blocked（0 行入库，含 H/I 也不得入库）。解析错 2 条 + 校验错 6 条，见 expected.json。

| 夹具 | 周 | 类型 | 期初 | 新增 | 解决 | 重开 | 期末 | 首响 | 待定 | 超时 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| custom_week | 2026-09-07 | 完整 | 0 | 5 | 4 | 1 | 2 | 3/4 = 75.00% | 1 | 0 |
| custom_week | 2026-09-14 | 部分 | 2 | 0 | 0 | 1 | 3 | 暂无到期样本 | 0 | 1 |
| boundary | 2026-06-01 | 完整 | 0 | 1 | 0 | 0 | 1 | 暂无到期样本 | 1 | 0 |
| boundary | 2026-06-08 | 部分 | 1 | 1 | 0 | 0 | 2 | 暂无到期样本 | 1 | 0 |
| pending_only | 2026-06-01 | 部分 | 0 | 1 | 0 | 0 | 1 | 暂无到期样本 | 1 | 0 |

## 5. 文件与校验

- 每个夹具目录：`events.csv`（输入）、`manifest.json`（规模/哈希/自检）、`expected.json`（机器可读预期：weeks/per_site/per_team/state/batches/reject_rows）、`EXPECTED.md`（可读预期与人工手算依据）。
- 根部：`fixtures/MANIFEST.json`（总清单，含各文件 sha256/bytes）、`fixtures/README.md`（本文件，其 sha256 记录在 MANIFEST.json）。
- 自检：生成时对每个夹具独立运行 self_check（1240 项检查，全部通过：True）；生成器不 import 被测聚合代码（src/load.py / src/timeutil.py / sql/views）。
- 离线测试：`python -m unittest tests.test_offline_generate -v`（重复生成字节一致/哈希稳定、CSV 合同、状态机、big 规模、golden/late 内嵌一致、pending/edge 专项、expected 字段、manifest 与实际统计一致）。

## 6. 口径与歧义（最合理解释）

以下口径按计划 §4.1/§4.2/§5 与验收指令实现；每份 EXPECTED.md 末尾也逐条列出。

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

---

文档结束；fixtures 总清单 v1；生成器 v1.0.0（2026-12-28T00:00:00+08:00）。
