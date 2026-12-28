# Batch conflict：golden 之后追加同键不同内容 + 合法新单 G → 整批拒绝

> 夹具 `conflict`（kind = `rejected_batch`）的预期答案 · 可读版。机器可读版：同目录 `expected.json`；元数据与自检：同目录 `manifest.json`。
> 自动生成（`src/generate.py` v1.0.0；generated_at = 2026-12-28T00:00:00+08:00 为固定值；纯 Python 标准库，不 import 被测聚合代码）；请勿手改，口径变更请改生成器后重新生成。

## 1. 夹具与文件

| 项目 | 值 |
| --- | --- |
| 夹具 | `conflict`（kind = rejected_batch；预期导入结果 = `rejected`） |
| 说明 | 场景 conflict：golden 之后追加同键不同内容 + 合法新单 G → 整批拒绝 |
| CSV 文件 | `fixtures/scenarios/conflict/events.csv`（UTF-8 无 BOM、LF、逗号分隔、固定 9 列表头） |
| CSV 行数 | 物理数据行 3；独立解析成功 3 行 |
| CSV SHA-256 / 字节 | `841f731fd4e3d4d4151dfd3528b7aacd0312e15b01e080f25950aecc0a03772b` / 430 |
| 物化周 | 0 周：无（完整 0、部分 0） |
| 完整周 / 部分周 | [] / [] |
| data_cutoff | 2026-06-08T00:00:00+08:00（= MAX(occurred_at) 换算到 +08:00） |
| 标签风格（label_style） | `ticket_id`（ticket_id） |
| seed | 20260601（固定手写夹具：events.csv 不由 seed 决定；seed=20260601 仅记录本次生成调用参数。） |
| applies_to | [conflict, golden] |
| computed_by | — |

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

## 3. 预期导入结果（整批拒绝）

| 项目 | 值 |
| --- | --- |
| expected_result | `rejected` |
| published_rows | 0（整批原子拒绝，任何行都不入库） |
| 基线（baseline） | `fixtures/golden`；失败批次后的库内状态 = `fixtures/golden` |
| 原因 | 同批 3 行中有 2 行与已入库 golden 的同 (source, event_id) 事件内容冲突；整批原子拒绝，旧版本保持不变。 |
| 规则依据 | fixtures/golden/expected.json 的 rules（首响/待定/超时/守恒口径不变） |

- 状态说明：conflict 整批被拒绝后库内状态 = golden 导入完成后的状态（完全不变）。

### 如何应用 / 验收要点

- 先导入 fixtures/golden，得到 A–F 共 11 行基线（06-01：1/3=33.33%，超时 [A,D]，期末 4）。
- 再导入 fixtures/conflict 作为第二批：整批 3 行必须被拒绝，published_rows = 0。
- 核对失败原因：出现 EVT-HELPDESK-B-02 与 EVT-HELPDESK-E-01 的同键冲突错误（见 merged_with_golden.merged_validate_errors）。
- 核对拒绝后状态：库内仍为 golden 11 行；G 不存在；B 的首响仍为 01:00（达标）；E 仍为 P2；06-01 周指标与 golden expected 完全一致。

## 4. 行计划（row_plan）

| row | ticket | event_id | status |
| --- | --- | --- | --- |
| 1 | B | EVT-HELPDESK-B-02 | conflict:same_event_key_conflicting_content |
| 2 | G | EVT-HELPDESK-G-01 | valid_but_blocked_by_batch |
| 3 | E | EVT-HELPDESK-E-01 | conflict:same_event_key_conflicting_content |

row_no 语义：物理 CSV 行号（表头为第 1 行，数据行 i 对应 row_no = i + 1），与 load.py / rules.py 的 reject_row.row_no 一致；data_row 为数据行号（1..N）。

## 5. 缺陷明细（defects）

### 缺陷 1/3：same_event_key_conflicting_content

- **rows**：[1]
- **event_key**：[helpdesk, EVT-HELPDESK-B-02]
- **ticket_key**：[helpdesk, B]
- **incoming**：REPLY occurred 2026-06-01T01:05:00+08:00, ingested 01:05:30
- **existing**：golden 中同键事件为 REPLY occurred 2026-06-01T01:00:00+08:00, ingested 01:00:30
- **why_conflict**：同一 (source, event_id) 只允许一个版本；若按事件键覆盖，B 的首响会从 01:00（= due 01:00，达标）翻成 01:05（> due，未达标），06-01 周首响从 1/3=33.33% 变成 0/3=0.00%；必须报冲突并拒绝整批，不能 last-write-wins
- **detected_by**：duplicate (source, event_id) / conflicting row content
- **evidence**：
  - duplicate (source, event_id) ('helpdesk', 'EVT-HELPDESK-B-02') rows 3 and 4

### 缺陷 2/3：same_event_key_conflicting_content

- **rows**：[3]
- **event_key**：[helpdesk, EVT-HELPDESK-E-01]
- **ticket_key**：[helpdesk, E]
- **incoming**：CREATE priority=P1 occurred 2026-06-07T23:30:00+08:00, ingested 23:30:30
- **existing**：golden 中同键事件为 CREATE priority=P2 occurred 2026-06-07T23:30:00+08:00, ingested 23:30:30
- **why_conflict**：priority 由 CREATE 唯一确定（P1 due = +60min、P2 due = +240min）；同一 CREATE 事件出现两个 priority 版本，属性与工单内一致性同时被破坏，不能任选其一
- **detected_by**：duplicate (source, event_id) + attribute differs from CREATE + multiple CREATE
- **evidence**：
  - duplicate (source, event_id) ('helpdesk', 'EVT-HELPDESK-E-01') rows 12 and 13
  - ticket ('helpdesk', 'E'): events EVT-HELPDESK-E-01 and EVT-HELPDESK-E-01 share occurred_at 2026-06-07T23:30:00+08:00 (ambiguous order; two events of one ticket must have distinct occurred_at)
  - ticket ('helpdesk', 'E'): attribute differs from CREATE at row 13
  - ticket ('helpdesk', 'E'): multiple CREATE events
  - ticket ('helpdesk', 'E'): events EVT-HELPDESK-E-01 and EVT-HELPDESK-E-01 share occurred_at 2026-06-07T23:30:00+08:00 (ambiguous order; two events of one ticket must have distinct occurred_at)
  - ticket ('helpdesk', 'E'): illegal transition: CREATE while state=OPEN

### 缺陷 3/3：valid_row_must_not_publish

- **rows**：[2]
- **event_key**：[helpdesk, EVT-HELPDESK-G-01]
- **ticket_key**：[helpdesk, G]
- **incoming**：CREATE G 2026-06-05T10:00:00+08:00 华东站点/实施一组/P1, ingested 10:00:20
- **why_conflict**：G 本身完全合法（单独校验 0 错误），但同批另有冲突行 → 整批原子拒绝，G 不得入库；只丢冲突行而偷偷保留 G 是错误行为
- **detected_by**：batch atomicity (whole batch rejected when any row conflicts)
- **evidence**：[]

## 6. 同一文件单独导入 vs golden 之后合并导入

### 单独导入（standalone，不经 golden）

- **note**：未经 golden 直接解析/导入本文件：3 行均 9 列且时间带偏移，但 B 的首事件是 REPLY（缺 CREATE 上下文），单独校验即失败，同样不能入库。
- **parsed_rows**：3
- **parse_errors**：[]
- **validate_errors**：
  - ticket ('helpdesk', 'B'): first event is REPLY, expected CREATE
- **g_ticket_alone**：
    - **event_ids**：[EVT-HELPDESK-G-01]
    - **parse_errors**：[]
    - **validate_errors**：[]
    - **verdict**：G 单独导入是合法的（0 错误），但它不得随冲突批次一起入库

### golden 之后合并导入（merged_with_golden，canonical 场景）

- **note**：golden 11 行 + conflict 3 行（同 (occurred_at, source, event_id) 时现有 golden 行在前）= 14 行；校验在入库前的整批阶段失败。
- **golden_rows**：11
- **incoming_rows**：3
- **merged_rows**：14
- **merged_parse_errors**：[]
- **merged_validate_errors**：
  - duplicate (source, event_id) ('helpdesk', 'EVT-HELPDESK-B-02') rows 3 and 4
  - duplicate (source, event_id) ('helpdesk', 'EVT-HELPDESK-E-01') rows 12 and 13
  - ticket ('helpdesk', 'E'): attribute differs from CREATE at row 13
  - ticket ('helpdesk', 'E'): multiple CREATE events
  - ticket ('helpdesk', 'E'): events EVT-HELPDESK-E-01 and EVT-HELPDESK-E-01 share occurred_at 2026-06-07T23:30:00+08:00 (ambiguous order; two events of one ticket must have distinct occurred_at)
  - ticket ('helpdesk', 'E'): illegal transition: CREATE while state=OPEN
- **merged_error_count**：6
- **duplicate_event_keys**：
  - [1] [helpdesk, EVT-HELPDESK-B-02]
  - [2] [helpdesk, EVT-HELPDESK-E-01]
- **golden_alone_errors**：[]
- **golden_alone_parse_errors**：[]
- **published_rows**：0
- **result**：rejected
- **state_after**：与 fixtures/golden 导入完成后的状态完全一致（11 行不变、无 G、B 首响 01:00、E 为 P2）

## 7. 批次预期（batches）

按 load.py 语义（row_no = 物理 CSV 行号）给出的各导入场景结果：

| 场景 | canonical | file | input | new | dup | rejected | blocked | outcome | error_code |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| after_golden | True | fixtures/scenarios/conflict/events.csv | 3 | 0 | 0 | 2 | 1 | rejected | BATCH_REJECTED |
| standalone | False | fixtures/scenarios/conflict/events.csv | 3 | 0 | 0 | 1 | 2 | rejected | BATCH_REJECTED |

场景 `after_golden` 的 reject_rows：

| row_no | data_row | error_code | field_name | message |
| --- | --- | --- | --- | --- |
| 0 |  | BATCH_REJECTED |  | whole batch rejected: 2 invalid/conflicting row(s), 1 valid row(s) blocked, 0 duplicate row(s); no events or version were published |
| 2 | 1 | CONFLICT_KEY_CONTENT |  | event key helpdesk:EVT-HELPDESK-B-02 already exists with different content; overwriting is forbidden |
| 3 | 2 | BLOCKED_BY_BATCH |  | valid row withheld: the batch was rejected because of 2 invalid row(s); nothing was published |
| 4 | 3 | CONFLICT_KEY_CONTENT |  | event key helpdesk:EVT-HELPDESK-E-01 already exists with different content; overwriting is forbidden |

- 场景 `after_golden` 说明：推荐流程：先导入 golden，再导入 conflict。B-02 与 E-01 与库内同键事件内容冲突（2 行 rejected）；合法新单 G 被同批阻塞（1 行 blocked）；整批 rejected，published_rows=0，库内状态仍为 golden。

场景 `standalone` 的 reject_rows：

| row_no | data_row | error_code | field_name | message |
| --- | --- | --- | --- | --- |
| 0 |  | BATCH_REJECTED |  | whole batch rejected: 1 invalid/conflicting row(s), 2 valid row(s) blocked, 0 duplicate row(s); no events or version were published |
| 2 | 1 | MISSING_CREATE | event_type | REPLY for ticket helpdesk:B without an earlier CREATE event |
| 3 | 2 | BLOCKED_BY_BATCH |  | valid row withheld: the batch was rejected because of 1 invalid row(s); nothing was published |
| 4 | 3 | BLOCKED_BY_BATCH |  | valid row withheld: the batch was rejected because of 1 invalid row(s); nothing was published |

- 场景 `standalone` 说明：未导入 golden 时单独导入 conflict：3 行里 B 的首事件是 REPLY（缺 CREATE 上下文）被拒，G 与 E 行被阻塞；同样整批 rejected。

## 8. 入库后状态（expected.state）

- cutoff_utc：`2026-06-07T16:00:00Z`；cutoff_local：`2026-06-08 00:00`；ticket_count = 6；distinct_ticket_ids = 6；event_count = 11；materialized_weeks = [2026-05-25, 2026-06-01, 2026-06-08]

| 周 | 类型 | period_end_utc | 期初 | 新增 | 解决 | 重开 | 期末 | 首响 | 待定 | 超时 | 守恒 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 2026-05-25 | 完整 | 2026-05-31T16:00:00Z | 0 | 1 | 0 | 0 | 1 | 0/1 = 0.00% | 0 | 1 | OK |
| 2026-06-01 | 完整 | 2026-06-07T16:00:00Z | 1 | 4 | 2 | 1 | 4 | 1/3 = 33.33% | 1 | 2 | OK |
| 2026-06-08 | 部分 | 2026-06-07T16:00:00Z | 4 | 1 | 0 | 0 | 5 | 暂无到期样本 | 1 | 2 | OK |

state.weeks[*].per_site（键 east/south/north = 华东/华南/华北站点）与 per_team（键 team1/team2/team3 = 实施一组/二组/三组）的逐周计数与 expected.json 完全一致；state.weeks[*].per_site 的各桶字段与逐周章节的逐站点表相同。

- 状态说明：conflict 整批被拒绝后库内状态 = golden 导入完成后的状态（完全不变）。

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

文档结束：夹具 `conflict`；events.csv sha256 = `841f731fd4e3d4d4151dfd3528b7aacd0312e15b01e080f25950aecc0a03772b`；生成器 v1.0.0（2026-12-28T00:00:00+08:00）。
