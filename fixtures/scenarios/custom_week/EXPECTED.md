# Scenario custom_week：09-07/09-14 两周手算样本（跨来源同号/跨周重开/P2 边界/待定）

> 夹具 `custom_week`（kind = `clean`）的预期答案 · 可读版。机器可读版：同目录 `expected.json`；元数据与自检：同目录 `manifest.json`。
> 自动生成（`src/generate.py` v1.0.0；generated_at = 2026-12-28T00:00:00+08:00 为固定值；纯 Python 标准库，不 import 被测聚合代码）；请勿手改，口径变更请改生成器后重新生成。

## 1. 夹具与文件

| 项目 | 值 |
| --- | --- |
| 夹具 | `custom_week`（kind = clean；预期导入结果 = `committed`） |
| 说明 | 场景 custom_week：两周手工可核验（跨来源同号、跨周重开、P2 4h/+1s、待定、超时） |
| CSV 文件 | `fixtures/scenarios/custom_week/events.csv`（UTF-8 无 BOM、LF、逗号分隔、固定 9 列表头） |
| CSV 行数 | 物理数据行 15；独立解析成功 15 行 |
| CSV SHA-256 / 字节 | `18940f07f789e6ecb99ecea5c4014c0aeef6a91fef422b1b60bea8b9d0443a30` / 1961 |
| 物化周 | 2 周：2026-09-07, 2026-09-14（完整 1、部分 1） |
| 完整周 / 部分周 | [2026-09-07] / [2026-09-14] |
| data_cutoff | 2026-09-14T09:00:00+08:00（= MAX(occurred_at) 换算到 +08:00） |
| 标签风格（label_style） | `source`（source:ticket_id） |
| seed | 20260601（固定手写夹具：events.csv 不由 seed 决定；seed=20260601 仅记录本次生成调用参数。） |
| applies_to | [custom_week] |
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
| 2026-09-07 | 完整 | 2026-09-14T00:00:00+08:00 | 0 | 5 | 4 | 1 | 2 | 3/4 = 75.00% | 1 | [helpdesk:T-9004] | 0 | [] | OK |
| 2026-09-14 | 部分 | 2026-09-14T09:00:00+08:00 | 2 | 0 | 0 | 1 | 3 | 暂无到期样本 | 0 | [] | 1 | [helpdesk:T-9004] | OK |

## 4. 逐周答案

每个物化周逐项列出：守恒、首响、待定、超时未响应（含明细）、票据清单、逐站点守恒、逐团队守恒。所有列表均按标签升序；完整机器可读结构见 expected.json 的 weeks[week] 与 state.weeks。

### 周 2026-09-07（完整周；period_end = 2026-09-14T00:00:00+08:00 ≈ 2026-09-14 00:00 北京时间）

- 守恒：0 + 5 - 4 + 1 = 2 → 平衡
- 首响：**3/4 = 75.00%**（分子 3 / 分母 4；rate_percent = 75.0；待定 1；分母为 0 时显示“暂无到期样本”，不是 100%）
- 超时未响应：0 张 → []
- 待定票据：[helpdesk:T-9004]

| 本周指标 | 值 |
| --- | --- |
| 期初开放（opening_open） | 0 |
| 新增（new_tickets） | 5 |
| 解决（resolved） | 4 |
| 重开（reopened） | 1 |
| 期末开放（closing_open） | 2 |
| 守恒（期初 + 新增 − 解决 + 重开 = 期末） | 0 + 5 - 4 + 1 = 2（平衡） |
| 首响达标分子 / 分母 | 3 / 4 |
| 首响达标率 | 3/4 = 75.00% |
| 待定数（本周新建、无回复、到期晚于 period_end） | 1 |
| 超时未响应数（期末仍开放、无回复、已到期） | 0 |

| 票据清单 | 值 |
| --- | --- |
| 期末开放票据（closing_open_tickets） | [helpdesk:T-9001, helpdesk:T-9004] |
| 首响达标票据（numerator_tickets） | [email:T-9001, helpdesk:T-9001, helpdesk:T-9002] |
| 首响分母票据（denominator_tickets） | [email:T-9001, helpdesk:T-9001, helpdesk:T-9002, helpdesk:T-9003] |
| 待定票据（pending_tickets） | [helpdesk:T-9004] |
| 超时未响应票据（overdue_unanswered.tickets） | [] |

逐站点守恒（期初 + 新增 − 解决 + 重开 = 期末）：

| 站点 | 期初 | 新增 | 解决 | 重开 | 期末 | 首响（达标率） | 待定 | 超时 | 守恒 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 华东站点 | 0 | 2 | 2 | 1 | 1 | 2/2 = 100.00% | 0 | 0 | OK |
| 华南站点 | 0 | 2 | 2 | 0 | 0 | 1/2 = 50.00% | 0 | 0 | OK |
| 华北站点 | 0 | 1 | 0 | 0 | 1 | 暂无到期样本 | 1 | 0 | OK |

逐团队守恒（state.per_team；团队与站点并非总是一一对应：golden 为 华东→一组、华北→二组、华南→三组，edge 额外出现 华北/三组、华南/二组）：

| 团队 | 期初 | 新增 | 解决 | 重开 | 期末 | 首响（达标率） | 待定 | 超时 | 守恒 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 实施一组（team1） | 0 | 2 | 2 | 1 | 1 | 2/2 = 100.00% | 0 | 0 | OK |
| 实施二组（team2） | 0 | 1 | 0 | 0 | 1 | 暂无到期样本 | 1 | 0 | OK |
| 实施三组（team3） | 0 | 2 | 2 | 0 | 0 | 1/2 = 50.00% | 0 | 0 | OK |

注：票据标签为 `source:ticket_id`（区分跨来源同号）；周表上的票据清单是全来源并集，逐站点/逐团队各桶的票据清单见 expected.json 的 weeks.2026-09-07.per_site。

### 周 2026-09-14（部分周；period_end = 2026-09-14T09:00:00+08:00 ≈ 2026-09-14 09:00 北京时间）

- 守恒：2 + 0 - 0 + 1 = 3 → 平衡
- 首响：**暂无到期样本**（分子 0 / 分母 0；rate_percent = —；待定 0；分母为 0 时显示“暂无到期样本”，不是 100%）
- 超时未响应：1 张 → [helpdesk:T-9004]

| 本周指标 | 值 |
| --- | --- |
| 期初开放（opening_open） | 2 |
| 新增（new_tickets） | 0 |
| 解决（resolved） | 0 |
| 重开（reopened） | 1 |
| 期末开放（closing_open） | 3 |
| 守恒（期初 + 新增 − 解决 + 重开 = 期末） | 2 + 0 - 0 + 1 = 3（平衡） |
| 首响达标分子 / 分母 | 0 / 0 |
| 首响达标率 | 暂无到期样本 |
| 待定数（本周新建、无回复、到期晚于 period_end） | 0 |
| 超时未响应数（期末仍开放、无回复、已到期） | 1 |

| 票据清单 | 值 |
| --- | --- |
| 期末开放票据（closing_open_tickets） | [email:T-9001, helpdesk:T-9001, helpdesk:T-9004] |
| 首响达标票据（numerator_tickets） | [] |
| 首响分母票据（denominator_tickets） | [] |
| 待定票据（pending_tickets） | [] |
| 超时未响应票据（overdue_unanswered.tickets） | [helpdesk:T-9004] |

超时未响应明细（排序：priority 升序、超时长度降序、ticket 升序）：

| 票据 | source | ticket_id | 优先级 | 站点 | 团队 | 创建（北京） | 到期（北京） | 超时 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| helpdesk:T-9004 | helpdesk | T-9004 | P2 | 华北站点 | 实施二组 | 2026-09-13 23:30 | 2026-09-14 03:30 | 5.5h |

逐站点守恒（期初 + 新增 − 解决 + 重开 = 期末）：

| 站点 | 期初 | 新增 | 解决 | 重开 | 期末 | 首响（达标率） | 待定 | 超时 | 守恒 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 华东站点 | 1 | 0 | 0 | 1 | 2 | 暂无到期样本 | 0 | 0 | OK |
| 华南站点 | 0 | 0 | 0 | 0 | 0 | 暂无到期样本 | 0 | 0 | OK |
| 华北站点 | 1 | 0 | 0 | 0 | 1 | 暂无到期样本 | 0 | 1 | OK |

逐团队守恒（state.per_team；团队与站点并非总是一一对应：golden 为 华东→一组、华北→二组、华南→三组，edge 额外出现 华北/三组、华南/二组）：

| 团队 | 期初 | 新增 | 解决 | 重开 | 期末 | 首响（达标率） | 待定 | 超时 | 守恒 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 实施一组（team1） | 1 | 0 | 0 | 1 | 2 | 暂无到期样本 | 0 | 0 | OK |
| 实施二组（team2） | 1 | 0 | 0 | 0 | 1 | 暂无到期样本 | 0 | 1 | OK |
| 实施三组（team3） | 0 | 0 | 0 | 0 | 0 | 暂无到期样本 | 0 | 0 | OK |

注：票据标签为 `source:ticket_id`（区分跨来源同号）；周表上的票据清单是全来源并集，逐站点/逐团队各桶的票据清单见 expected.json 的 weeks.2026-09-14.per_site。

## 5. 逐工单结论

### helpdesk:T-9001

- 同周重开：09-07 周新增、达标、解决、重开（09-09），期末 OPEN；09-14 周期初 1，首响仍为 09-08 09:30（不重置），不进 09-14 首响分母/待定/超时清单。

### email:T-9001

- 跨周重开：09-07 周新增、达标、09-08 10:30 解决 → 09-14 00:00 前为 RESOLVED，不计 09-14 期初；09-14 09:00（= cutoff）REOPEN → 09-14 周重开 1、期末 OPEN；非 09-14 新增，不进 09-14 首响分母/待定/超时清单；首响仍为 09-08 09:40。

### helpdesk:T-9002

- P2 恰好 4h：09-08 09:00 创建、13:00 回复（= due）→ 达标；14:00 解决；09-07 周期末关闭。

### helpdesk:T-9003

- P2 超 1s：09-08 09:00 创建、13:00:01 回复（due 13:00:00 + 1s）→ 未达标（进分母）；14:30 解决；09-07 周期末关闭。

### helpdesk:T-9004

- 未回复未到期：09-13 23:30 创建，P2 due 09-14 03:30 > period_end 09-14 00:00 → 09-07 周待定 1；到 09-14 09:00（cutoff）仍 OPEN、无回复且 due 已过 → 09-14 周超时未响应 5.5h（非 09-14 新增，不计 09-14 首响分母/待定）。

## 6. 跨来源同号样本（custom_week）

- **ticket_id**：T-9001
- **keys**：[helpdesk:T-9001, email:T-9001]
- **note**：同 ticket_id 不同 source → 两张独立工单（各有自己的 CREATE/REPLY/RESOLVE/REOPEN 与首响）；不得合并。

## 7. 人工手算依据与备注

- 人工手算依据（独立推导）。
- 事件（15 行，均 +08:00）：
-   helpdesk/T-9001  华东/一组/P1：CREATE 09-08 09:00，REPLY 09:30（<= due 10:00 → 达标），RESOLVE 10:00，REOPEN 09-09 09:00（同周重开）。
-   email/T-9001     华东/一组/P1：CREATE 09-08 09:10，REPLY 09:40（<= due 10:10 → 达标），RESOLVE 10:30，REOPEN 09-14 09:00（跨周重开；= cutoff）。
-   helpdesk/T-9002  华南/三组/P2：CREATE 09-08 09:00，REPLY 13:00（= due 13:00 → 达标），RESOLVE 14:00。
-   helpdesk/T-9003  华南/三组/P2：CREATE 09-08 09:00，REPLY 13:00:01（= due + 1s → 未达标），RESOLVE 14:30。
-   helpdesk/T-9004  华北/二组/P2：CREATE 09-13(周日) 23:30，无 REPLY，due 09-14 03:30。
- data_cutoff = MAX(occurred_at) = 2026-09-14T09:00:00+08:00（email/T-9001 REOPEN）；物化周 09-07（完整，period_end 09-14 00:00）与 09-14（部分，period_end = cutoff = 09-14 09:00）。
- 09-07 周：期初 0；新增 5（helpdesk/T-9001、email/T-9001、T-9002、T-9003、T-9004）；解决 4（helpdesk/T-9001 10:00、email/T-9001 10:30、T-9002 14:00、T-9003 14:30）；重开 1（helpdesk/T-9001 09-09 09:00）；期末 2（helpdesk/T-9001 重开后再未解决、T-9004 未回复；0+5-4+1=2）。
- 09-07 首响：helpdesk/T-9001 09:30 <= 10:00 达标；email/T-9001 09:40 <= 10:10 达标；T-9002 13:00 = 13:00 达标；T-9003 13:00:01 > 13:00 未达标（进分母）；T-9004 无回复且 due 09-14 03:30 > period_end 09-14 00:00 → 待定、不进分母。分母 4、分子 3 → 75.00%；待定 1（T-9004）；超时 0（[]）。
- 09-14 周：09-14 00:00 时开放工单：helpdesk/T-9001（09-09 重开后 OPEN）、T-9004（09-13 23:30 创建 OPEN）→ 期初 2；email/T-9001 在 09-14 00:00 为 RESOLVED（10:30 解决），不计期初。新增 0；解决 0；重开 1（email/T-9001 09-14 09:00，= cutoff）；期末 3（email/T-9001、helpdesk/T-9001、T-9004；2+0-0+1=3）。
- 09-14 首响：无新增 → 0/0 暂无到期样本；待定 0；超时未响应：T-9004（华北/二组/P2，created 09-13 23:30，due 09-14 03:30，period_end 09-14 09:00 → 超时 5.5h = 09:00 - 03:30；期末 OPEN、无回复、due 已到）；portal 类无；T-9001 两张均已回复 → 不进清单。
- 逐站点：09-07 华东 期初0 新增2(email/T-9001,helpdesk/T-9001) 解决2 重开1 期末1(helpdesk/T-9001) 首响 2/2=100%；华南 期初0 新增2(T-9002,T-9003) 解决2 期末0 首响 1/2=50.00%；华北 期初0 新增1(T-9004) 期末1 待定1。09-14 华东 期初1 重开1 期末2(email/T-9001,helpdesk/T-9001)；华南 0；华北 期初1 期末1 超时 [T-9004]（5.5h）。

## 8. 批次预期（batches）

按 load.py 语义（row_no = 物理 CSV 行号）给出的各导入场景结果：

| 场景 | canonical | file | input | new | dup | rejected | blocked | outcome | error_code |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| standalone | True | fixtures/scenarios/custom_week/events.csv | 15 | 15 | 0 | 0 | 0 | committed |  |

- 场景 `standalone` 说明：独立场景夹具：可在空库单独导入（--file 指向该文件）；所有行均合法并新增入库。

## 9. 入库后状态（expected.state）

- cutoff_utc：`2026-09-14T01:00:00Z`；cutoff_local：`2026-09-14 09:00`；ticket_count = 5；distinct_ticket_ids = 4；event_count = 15；materialized_weeks = [2026-09-07, 2026-09-14]

| 周 | 类型 | period_end_utc | 期初 | 新增 | 解决 | 重开 | 期末 | 首响 | 待定 | 超时 | 守恒 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 2026-09-07 | 完整 | 2026-09-13T16:00:00Z | 0 | 5 | 4 | 1 | 2 | 3/4 = 75.00% | 1 | 0 | OK |
| 2026-09-14 | 部分 | 2026-09-14T01:00:00Z | 2 | 0 | 0 | 1 | 3 | 暂无到期样本 | 0 | 1 | OK |

state.weeks[*].per_site（键 east/south/north = 华东/华南/华北站点）与 per_team（键 team1/team2/team3 = 实施一组/二组/三组）的逐周计数与 expected.json 完全一致；state.weeks[*].per_site 的各桶字段与逐周章节的逐站点表相同。

## 10. 合同歧义与最合理解释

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

文档结束：夹具 `custom_week`；events.csv sha256 = `18940f07f789e6ecb99ecea5c4014c0aeef6a91fef422b1b60bea8b9d0443a30`；生成器 v1.0.0（2026-12-28T00:00:00+08:00）。
