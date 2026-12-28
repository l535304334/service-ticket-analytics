# Pending 待定周 2025-12-01（分母 0 → 暂无到期样本）

> 夹具 `pending`（kind = `clean`）的预期答案 · 可读版。机器可读版：同目录 `expected.json`；元数据与自检：同目录 `manifest.json`。
> 自动生成（`src/generate.py` v1.0.0；generated_at = 2026-12-28T00:00:00+08:00 为固定值；纯 Python 标准库，不 import 被测聚合代码）；请勿手改，口径变更请改生成器后重新生成。

## 1. 夹具与文件

| 项目 | 值 |
| --- | --- |
| 夹具 | `pending`（kind = clean；预期导入结果 = `committed`） |
| 说明 | Pending 待定样本：2 张 P2 周日深夜创建、周末未到期（分母 0） |
| CSV 文件 | `fixtures/pending/events.csv`（UTF-8 无 BOM、LF、逗号分隔、固定 9 列表头） |
| CSV 行数 | 物理数据行 2；独立解析成功 2 行 |
| CSV SHA-256 / 字节 | `0e4cc1c43677395c48f313b46f8e5d4db27eafca94579aef4dc1e6f72b9f507d` / 338 |
| 物化周 | 1 周：2025-12-01（完整 0、部分 1） |
| 完整周 / 部分周 | [] / [2025-12-01] |
| data_cutoff | 2025-12-07T23:30:00+08:00（= MAX(occurred_at) 换算到 +08:00） |
| 标签风格（label_style） | `ticket_id`（ticket_id） |
| seed | 20260601（固定手写夹具：events.csv 不由 seed 决定；seed=20260601 仅记录本次生成调用参数。） |
| applies_to | [pending] |
| computed_by | hand-computed by the fixture author from the plan / acceptance-instruction formulas (see notes and EXPECTED.md for the arithmetic); independent of src/load.py, src/timeutil.py and sql/views |

## 2. 计算口径（规则）

以下规则与 expected.json 的 rules 字段一致；判定细节、歧义与最合理解释见文末“合同歧义与最合理解释”。

- **week_window**：北京时间周一 00:00 至下周一 00:00，左闭右开 [start, end)
- **data_cutoff**：data_cutoff = MAX(occurred_at)；物化周 = 最早事件周 .. data_cutoff 所在周（含），空周不物化
- **period_end**：period_end = min(week_end, data_cutoff)；is_complete = (week_end <= data_cutoff)
- **ticket_key**：工单唯一键 = (source, ticket_id)；同 ticket_id 不同 source 是两张独立工单，绝不合并
- **opening_open**：opening_open = 周初 00:00 之前最后一个状态为 OPEN 的工单数（首事件为 CREATE 且状态机回放结果为 OPEN）
- **new_tickets**：new_tickets = 本周 [week_start, week_end) 内 CREATE 的工单数；REOPEN 不算新增
- **resolved**：resolved = 本周内 RESOLVE 事件次数（每张工单可多次解决）
- **reopened**：reopened = 本周内 REOPEN 事件次数
- **closing_open**：closing_open = period_end 时最后状态为 OPEN 的工单数；守恒：opening + new - resolved + reopened = closing
- **first_response**：首响 = 最早 REPLY 的 occurred_at（只取 occurred_at < week_end 的事件）；due = CREATE + 60min(P1) / 240min(P2)；分母 = 本周新建 ∧ (已回复 OR due <= period_end)；分子 = 本周新建 ∧ 已回复 ∧ first_reply <= due（相等算达标）；分母为 0 时显示“暂无到期样本”，rate_percent 为 null
- **pending**：待定 = 本周新建 ∧ 无 REPLY(occurred < week_end) ∧ due > period_end（与是否已解决无关）
- **overdue_unanswered**：超时未响应 = period_end 时 OPEN ∧ 无 REPLY(occurred < week_end) ∧ due <= period_end（含结转工单）；超时长度 = period_end - due；排序：优先级 P1 先，超时小时降序，ticket 升序；已回复但超 SLA 的工单只进首响分母，绝不进本清单
- **week_attribution**：事件归周只按 occurred_at（转成北京时间一次）判断；ingested_at 只影响是否已入库，不改变发生时间归属（迟到数据补录后按 occurred_at 回填历史周）
- **first_reopen**：重开不重置首响：首响始终是最早 REPLY；跨周重开的工单在重开周不是新增，已有回复 → 不进首响分母/待定/超时未响应清单

## 3. 关键答案速览（按周）

首响列格式：`达标分子/分母 = 达标率`；分母为 0 时显示“暂无到期样本”（rate_percent=null，不显示 100%）。

| 周 | 类型 | period_end | 期初 | 新增 | 解决 | 重开 | 期末 | 首响 | 待定 | 待定票据 | 超时 | 超时未响应票据 | 守恒 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 2025-12-01 | 部分 | 2025-12-07T23:30:00+08:00 | 0 | 2 | 0 | 0 | 2 | 暂无到期样本 | 2 | [PEND-01, PEND-02] | 0 | [] | OK |

## 4. 逐周答案

每个物化周逐项列出：守恒、首响、待定、超时未响应（含明细）、票据清单、逐站点守恒、逐团队守恒。所有列表均按标签升序；完整机器可读结构见 expected.json 的 weeks[week] 与 state.weeks。

### 周 2025-12-01（部分周；period_end = 2025-12-07T23:30:00+08:00 ≈ 2025-12-07 23:30 北京时间）

- 守恒：0 + 2 - 0 + 0 = 2 → 平衡
- 首响：**暂无到期样本**（分子 0 / 分母 0；rate_percent = —；待定 2；分母为 0 时显示“暂无到期样本”，不是 100%）
- 超时未响应：0 张 → []
- 待定票据：[PEND-01, PEND-02]

| 本周指标 | 值 |
| --- | --- |
| 期初开放（opening_open） | 0 |
| 新增（new_tickets） | 2 |
| 解决（resolved） | 0 |
| 重开（reopened） | 0 |
| 期末开放（closing_open） | 2 |
| 守恒（期初 + 新增 − 解决 + 重开 = 期末） | 0 + 2 - 0 + 0 = 2（平衡） |
| 首响达标分子 / 分母 | 0 / 0 |
| 首响达标率 | 暂无到期样本 |
| 待定数（本周新建、无回复、到期晚于 period_end） | 2 |
| 超时未响应数（期末仍开放、无回复、已到期） | 0 |

| 票据清单 | 值 |
| --- | --- |
| 期末开放票据（closing_open_tickets） | [PEND-01, PEND-02] |
| 首响达标票据（numerator_tickets） | [] |
| 首响分母票据（denominator_tickets） | [] |
| 待定票据（pending_tickets） | [PEND-01, PEND-02] |
| 超时未响应票据（overdue_unanswered.tickets） | [] |

逐站点守恒（期初 + 新增 − 解决 + 重开 = 期末）：

| 站点 | 期初 | 新增 | 解决 | 重开 | 期末 | 首响（达标率） | 待定 | 超时 | 守恒 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 华东站点 | 0 | 2 | 0 | 0 | 2 | 暂无到期样本 | 2 | 0 | OK |
| 华南站点 | 0 | 0 | 0 | 0 | 0 | 暂无到期样本 | 0 | 0 | OK |
| 华北站点 | 0 | 0 | 0 | 0 | 0 | 暂无到期样本 | 0 | 0 | OK |

逐团队守恒（state.per_team；团队与站点并非总是一一对应：golden 为 华东→一组、华北→二组、华南→三组，edge 额外出现 华北/三组、华南/二组）：

| 团队 | 期初 | 新增 | 解决 | 重开 | 期末 | 首响（达标率） | 待定 | 超时 | 守恒 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 实施一组（team1） | 0 | 2 | 0 | 0 | 2 | 暂无到期样本 | 2 | 0 | OK |
| 实施二组（team2） | 0 | 0 | 0 | 0 | 0 | 暂无到期样本 | 0 | 0 | OK |
| 实施三组（team3） | 0 | 0 | 0 | 0 | 0 | 暂无到期样本 | 0 | 0 | OK |

## 5. 空周说明（2025-12-08）

- **week**：2025-12-08
- **week_start**：2025-12-08T00:00:00+08:00
- **week_end**：2025-12-15T00:00:00+08:00
- **has_events**：False
- **materialized**：False
- **reason**：2025-12-08 周没有任何事件，且晚于 data_cutoff（2025-12-07 23:30）所在周；物化周 = 最早事件周..cutoff 所在周，故该周不物化（无数据/空周）。
- **expected_display_if_rendered_as_empty_week**：
    - **opening_open**：0
    - **new_tickets**：0
    - **resolved**：0
    - **reopened**：0
    - **closing_open**：0
    - **first_response**：暂无到期样本
    - **pending**：0
    - **overdue_unanswered_count**：0

## 6. 人工手算依据与备注

- 人工手算依据（独立推导，未调用被测聚合逻辑）。
- 事件：PEND-01 CREATE 2025-12-07(周日) 23:00:00 +08:00，P2，due = 12-08 03:00:00；PEND-02 CREATE 2025-12-07 23:30:00 +08:00，P2，due = 12-08 03:30:00；二者均无 REPLY；site=华东站点、team=实施一组、source=helpdesk。
- data_cutoff = MAX(occurred_at) = 2025-12-07T23:30:00+08:00；最早事件周 = 2025-12-01；物化周只有 2025-12-01（部分周，period_end = cutoff = 2025-12-07 23:30）。
- 2025-12-01 周：期初 0；新增 2（PEND-01 23:00、PEND-02 23:30，均在 [12-01 00:00, 12-08 00:00) 内）；解决 0；重开 0；期末 2（0+2-0+0=2），两张均 OPEN。
- 首响：分母 = 本周新建 ∧ (已回复 OR due <= period_end)。两张均无回复；PEND-01 due 12-08 03:00 > period_end 12-07 23:30；PEND-02 due 12-08 03:30 > 12-07 23:30（即使按自然周末 12-08 00:00 也未到期）→ 分母 0、分子 0 → rate_percent 为 null，显示“暂无到期样本”（不得显示 100% 或 0%）。
- 待定：两张均 本周新建 ∧ 无 REPLY ∧ due > period_end → 待定 2（清单 [PEND-01, PEND-02]）。
- 超时未响应：要求 due <= period_end；两张均未到期 → 0，清单为空 []。
- 逐站点：仅华东站点（2 张均华东/一组）：期初 0 新增 2 解决 0 重开 0 期末 2 [PEND-01, PEND-02] 首响 0/0 暂无到期样本 待定 2 超时 []；华南站点、华北站点全 0（首响 0/0 暂无到期样本）。
- 另注：周 2025-12-08 无任何事件（空周），且不早于也可晚于 cutoff 所在周；物化范围只到 2025-12-01 周，因此周 2025-12-08 不物化、无数据（查询空周态：全 0，首响显示暂无到期样本）。

## 7. 批次预期（batches）

按 load.py 语义（row_no = 物理 CSV 行号）给出的各导入场景结果：

| 场景 | canonical | file | input | new | dup | rejected | blocked | outcome | error_code |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| standalone | True | fixtures/pending/events.csv | 2 | 2 | 0 | 0 | 0 | committed |  |

- 场景 `standalone` 说明：独立夹具：在空库单独导入，全部行新增入库。

## 8. 入库后状态（expected.state）

- cutoff_utc：`2025-12-07T15:30:00Z`；cutoff_local：`2025-12-07 23:30`；ticket_count = 2；distinct_ticket_ids = 2；event_count = 2；materialized_weeks = [2025-12-01]

| 周 | 类型 | period_end_utc | 期初 | 新增 | 解决 | 重开 | 期末 | 首响 | 待定 | 超时 | 守恒 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 2025-12-01 | 部分 | 2025-12-07T15:30:00Z | 0 | 2 | 0 | 0 | 2 | 暂无到期样本 | 2 | 0 | OK |

state.weeks[*].per_site（键 east/south/north = 华东/华南/华北站点）与 per_team（键 team1/team2/team3 = 实施一组/二组/三组）的逐周计数与 expected.json 完全一致；state.weeks[*].per_site 的各桶字段与逐周章节的逐站点表相同。

## 9. 合同歧义与最合理解释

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

文档结束：夹具 `pending`；events.csv sha256 = `0e4cc1c43677395c48f313b46f8e5d4db27eafca94579aef4dc1e6f72b9f507d`；生成器 v1.0.0（2026-12-28T00:00:00+08:00）。
