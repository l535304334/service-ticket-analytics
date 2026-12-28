# Batch bad_mixed：合法新单 H/I + 8 类坏行混在同一批 → 整批 blocked

> 夹具 `bad_mixed`（kind = `rejected_batch`）的预期答案 · 可读版。机器可读版：同目录 `expected.json`；元数据与自检：同目录 `manifest.json`。
> 自动生成（`src/generate.py` v1.0.0；generated_at = 2026-12-28T00:00:00+08:00 为固定值；纯 Python 标准库，不 import 被测聚合代码）；请勿手改，口径变更请改生成器后重新生成。

## 1. 夹具与文件

| 项目 | 值 |
| --- | --- |
| 夹具 | `bad_mixed`（kind = rejected_batch；预期导入结果 = `blocked`） |
| 说明 | 场景 bad_mixed：合法新单 H/I + 8 类坏行混在同一批 → 整批 blocked |
| CSV 文件 | `fixtures/scenarios/bad_mixed/events.csv`（UTF-8 无 BOM、LF、逗号分隔、固定 9 列表头） |
| CSV 行数 | 物理数据行 18；独立解析成功 16 行 |
| CSV SHA-256 / 字节 | `8a90d87d6df67b994a8e54b9554a02403299323cbd4ef89cc4cfad8a84b795c6` / 2153 |
| 物化周 | 0 周：无（完整 0、部分 0） |
| 完整周 / 部分周 | [] / [] |
| data_cutoff | —（= MAX(occurred_at) 换算到 +08:00） |
| 标签风格（label_style） | `ticket_id`（ticket_id） |
| seed | 20260601（固定手写夹具：events.csv 不由 seed 决定；seed=20260601 仅记录本次生成调用参数。） |
| applies_to | [bad_mixed] |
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
| expected_result | `blocked` |
| published_rows | 0（整批原子拒绝，任何行都不入库） |
| 基线（baseline） | `None`；失败批次后的库内状态 = `empty` |
| 原因 | 同一批 18 行含 2 行解析失败（结构/时区）+ 6 条语义校验失败（覆盖 6 类状态机/属性缺陷），整批原子拒绝：0 行入库。 |
| 规则依据 | fixtures/golden/expected.json 的 rules |

- 状态说明：bad_mixed 整批 blocked；若在空库首次导入，状态仍为空态（0 工单/0 事件/0 周）。

### 如何应用 / 验收要点

- 解析阶段：CSV 行 4（缺列）与行 5（无时区）产生 2 条结构错误，整批不得进入校验入库。
- 语义校验阶段：行 6 优先级 P3；工单 M 首事件 RESOLVE；工单 N 同刻 RESOLVE+REOPEN；工单 O 已解决后 REPLY；工单 P 开放状态 REOPEN；工单 Q 属性中途变更 → 共 6 条错误。
- 整批原子拒绝：published_rows = 0；合法工单 H、I 也不得入库。
- 若在已有数据（如 golden）之后导入：旧版本完全不变，库内不出现 H、I、J、K、L、M、N、O、P、Q 任何一行。

## 4. 行计划（row_plan）

| row | ticket | event_id | event_type | status |
| --- | --- | --- | --- | --- |
| 1 | H | EVT-HELPDESK-H-01 | CREATE | valid |
| 2 | H | EVT-HELPDESK-H-02 | REPLY | valid |
| 3 | I | EVT-HELPDESK-I-01 | CREATE | valid |
| 4 | J | EVT-HELPDESK-J-01 | CREATE | defect:missing_column |
| 5 | K | EVT-HELPDESK-K-01 | CREATE | defect:missing_timezone |
| 6 | L | EVT-HELPDESK-L-01 | CREATE | defect:unknown_priority |
| 7 | M | EVT-HELPDESK-M-01 | RESOLVE | defect:resolve_before_create |
| 8 | N | EVT-HELPDESK-N-01 | CREATE | context_of_defective_ticket:same_instant_conflict |
| 9 | N | EVT-HELPDESK-N-02 | RESOLVE | defect:same_instant_conflict |
| 10 | N | EVT-HELPDESK-N-03 | REOPEN | defect:same_instant_conflict |
| 11 | O | EVT-HELPDESK-O-01 | CREATE | context_of_defective_ticket:reply_while_resolved |
| 12 | O | EVT-HELPDESK-O-02 | REPLY | context_of_defective_ticket:reply_while_resolved |
| 13 | O | EVT-HELPDESK-O-03 | RESOLVE | context_of_defective_ticket:reply_while_resolved |
| 14 | O | EVT-HELPDESK-O-04 | REPLY | defect:reply_while_resolved |
| 15 | P | EVT-HELPDESK-P-01 | CREATE | context_of_defective_ticket:reopen_while_open |
| 16 | P | EVT-HELPDESK-P-02 | REOPEN | defect:reopen_while_open |
| 17 | Q | EVT-HELPDESK-Q-01 | CREATE | context_of_defective_ticket:attribute_changed |
| 18 | Q | EVT-HELPDESK-Q-02 | REPLY | defect:attribute_changed |

row_no 语义：物理 CSV 行号（表头为第 1 行，数据行 i 对应 row_no = i + 1），与 load.py / rules.py 的 reject_row.row_no 一致；data_row 为数据行号（1..N）。

## 5. 缺陷明细（defects）

### 缺陷 1/9：missing_column

- **rows**：[4]
- **ticket**：J
- **event_id**：EVT-HELPDESK-J-01
- **detail**：只有 8 列：缺 ingested_at（行尾直接结束）；CSV 列数必须恰为 9
- **why_it_matters**：拒绝畸形行；整批 blocked，不能猜测缺失字段
- **detected_by**：parse (column count)
- **evidence**：[data row 4 (CSV line 5): expected 9 columns, got 8]

### 缺陷 2/9：missing_timezone

- **rows**：[5]
- **ticket**：K
- **event_id**：EVT-HELPDESK-K-01
- **detail**：occurred_at = '2026-06-05T12:00:00' 没有显式时区偏移；occurred_at/ingested_at 都必须带偏移（+08:00 或 Z 等）
- **why_it_matters**：无偏移时间无法唯一映射到绝对时刻，归周/首响不可判定；必须拒绝而不是默认按本地时区补齐
- **detected_by**：parse (explicit UTC offset)
- **evidence**：
  - data row 5 (CSV line 6): timestamp missing explicit UTC offset: '2026-06-05T12:00:00'

### 缺陷 3/9：unknown_priority

- **rows**：[6]
- **ticket**：L
- **event_id**：EVT-HELPDESK-L-01
- **detail**：priority = P3，不在 P1/P2 枚举内；SLA 目标（60/240 分钟）无法确定
- **why_it_matters**：优先级枚举必须严格校验
- **detected_by**：validate (enum)
- **evidence**：[row 6: bad priority 'P3']

### 缺陷 4/9：resolve_before_create

- **rows**：[7]
- **ticket**：M
- **event_id**：EVT-HELPDESK-M-01
- **detail**：工单 M 的首事件是 RESOLVE，缺 CREATE；状态机必须先 CREATE 才能 REPLY/RESOLVE/REOPEN
- **why_it_matters**：无 CREATE 就无法确定 site/team/priority 与创建时间，首响/待定/守恒全部不可算
- **detected_by**：validate (state machine: first event)
- **evidence**：
  - ticket ('helpdesk', 'M'): first event is RESOLVE, expected CREATE

### 缺陷 5/9：same_instant_conflict

- **rows**：[8, 9, 10]
- **ticket**：N
- **event_id**：EVT-HELPDESK-N-02/EVT-HELPDESK-N-03
- **detail**：N-02 RESOLVE 与 N-03 REOPEN 的 occurred_at 同为 2026-06-05T15:10:00+08:00；同一工单的事件必须按 occurred_at 可严格排序，不允许同刻二义
- **why_it_matters**：同刻事件顺序不确定会导致状态机是否合法、解决/重开计数随排序变化；必须拒绝
- **detected_by**：validate (distinct occurred_at per ticket)
- **evidence**：
  - ticket ('helpdesk', 'N'): events EVT-HELPDESK-N-02 and EVT-HELPDESK-N-03 share occurred_at 2026-06-05T15:10:00+08:00 (ambiguous order; two events of one ticket must have distinct occurred_at)

### 缺陷 6/9：reply_while_resolved

- **rows**：[11, 12, 13, 14]
- **ticket**：O
- **event_id**：EVT-HELPDESK-O-04
- **detail**：O-03 RESOLVE 之后 O-04 又 REPLY；REPLY 只允许在 OPEN 状态
- **why_it_matters**：已解决工单的回复不是合法状态迁移；若允许，首响/待定/超时的状态判定不确定
- **detected_by**：validate (state machine: REPLY while state=RESOLVED)
- **evidence**：
  - ticket ('helpdesk', 'O'): illegal transition: REPLY while state=RESOLVED

### 缺陷 7/9：reopen_while_open

- **rows**：[15, 16]
- **ticket**：P
- **event_id**：EVT-HELPDESK-P-02
- **detail**：P-01 CREATE 后直接 P-02 REOPEN；REOPEN 只允许在 RESOLVED 状态
- **why_it_matters**：只有已解决工单才能重开；非法重开会虚增重开计数并破坏守恒
- **detected_by**：validate (state machine: REOPEN while state=OPEN)
- **evidence**：
  - ticket ('helpdesk', 'P'): illegal transition: REOPEN while state=OPEN

### 缺陷 8/9：attribute_changed

- **rows**：[17, 18]
- **ticket**：Q
- **event_id**：EVT-HELPDESK-Q-02
- **detail**：Q-01 CREATE 为 华东站点，Q-02 REPLY 改成 华北站点；site/team/priority 必须由 CREATE 唯一确定，后续行必须一致
- **why_it_matters**：工单属性中途变化会让同一工单在站点/团队维度被重复或错分，逐站点守恒失真；必须拒绝
- **detected_by**：validate (attribute consistency)
- **evidence**：
  - ticket ('helpdesk', 'Q'): attribute differs from CREATE at row 18

### 缺陷 9/9：valid_rows_blocked_by_atomicity

- **rows**：[1, 2, 3]
- **ticket**：H/I
- **event_id**：EVT-HELPDESK-H-01/H-02/I-01
- **detail**：H（CREATE 06-05 09:00 华东/一组/P1 + REPLY 09:20）与 I（CREATE 06-05 10:00 华南/三组/P2）本身合法；若入库：H 首响 20 分钟达标，I 无回复且 P2 due 14:00 <= 06-08 00:00 → 超时未响应。
- **why_it_matters**：合法行不得因同批坏行而部分入库：整批 blocked 后 H、I、L、M、N、O、P、Q 均不得出现在库中，旧版本不变
- **detected_by**：batch atomicity (whole batch blocked when any row is defective)
- **evidence**：[]

## 6. 解析/校验错误、缺陷类别与“合法行也不得入库”

### 单批解析与校验结果（standalone）

- **parsed_rows**：16
- **data_rows**：18
- **valid_rows_parsed**：
  - 1
  - 2
  - 3
  - 6
  - 7
  - 8
  - 9
  - 10
  - 11
  - 12
  - 13
  - 14
  - 15
  - 16
  - 17
  - 18
- **parse_error_rows**：[4, 5]
- **parse_errors**：
  - data row 4 (CSV line 5): expected 9 columns, got 8
  - data row 5 (CSV line 6): timestamp missing explicit UTC offset: '2026-06-05T12:00:00'
- **validate_errors**：
  - row 6: bad priority 'P3'
  - ticket ('helpdesk', 'M'): first event is RESOLVE, expected CREATE
  - ticket ('helpdesk', 'N'): events EVT-HELPDESK-N-02 and EVT-HELPDESK-N-03 share occurred_at 2026-06-05T15:10:00+08:00 (ambiguous order; two events of one ticket must have distinct occurred_at)
  - ticket ('helpdesk', 'O'): illegal transition: REPLY while state=RESOLVED
  - ticket ('helpdesk', 'P'): illegal transition: REOPEN while state=OPEN
  - ticket ('helpdesk', 'Q'): attribute differs from CREATE at row 18

### 缺陷类别汇总（defect_classes）


  - missing_column
  - missing_timezone
  - unknown_priority
  - resolve_before_create
  - same_instant_conflict
  - reply_while_resolved
  - reopen_while_open
  - attribute_changed
  - valid_rows_blocked_by_atomicity

### 合法行也不得入库（valid_rows_that_must_not_publish）

- {'row': 1, 'event_id': 'EVT-HELPDESK-H-01', 'ticket': 'H', 'would_be': '06-01 周新增；首响 09:20 <= due 10:00 → 达标'}
- {'row': 2, 'event_id': 'EVT-HELPDESK-H-02', 'ticket': 'H', 'would_be': 'H 的 REPLY'}
- {'row': 3, 'event_id': 'EVT-HELPDESK-I-01', 'ticket': 'I', 'would_be': '06-01 周新增；P2 无回复、due 06-05 14:00 <= 06-08 00:00 → 超时未响应'}

## 7. 批次预期（batches）

按 load.py 语义（row_no = 物理 CSV 行号）给出的各导入场景结果：

| 场景 | canonical | file | input | new | dup | rejected | blocked | outcome | error_code |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| standalone | True | fixtures/scenarios/bad_mixed/events.csv | 18 | 0 | 0 | 9 | 9 | rejected | BATCH_REJECTED |

场景 `standalone` 的 reject_rows：

| row_no | data_row | error_code | field_name | message |
| --- | --- | --- | --- | --- |
| 0 |  | BATCH_REJECTED |  | whole batch rejected: 9 invalid/conflicting row(s), 9 valid row(s) blocked, 0 duplicate row(s); no events or version were published |
| 2 | 1 | BLOCKED_BY_BATCH |  | valid row withheld: the batch was rejected because of 9 invalid row(s); nothing was published |
| 3 | 2 | BLOCKED_BY_BATCH |  | valid row withheld: the batch was rejected because of 9 invalid row(s); nothing was published |
| 4 | 3 | BLOCKED_BY_BATCH |  | valid row withheld: the batch was rejected because of 9 invalid row(s); nothing was published |
| 5 | 4 | MALFORMED_ROW |  | expected 9 columns, got 8; missing: ingested_at |
| 6 | 5 | INVALID_OCCURRED_AT | occurred_at | occurred_at: missing explicit UTC offset: '2026-06-05T12:00:00' |
| 7 | 6 | INVALID_PRIORITY | priority | unknown priority: 'P3'; expected P1 or P2 |
| 8 | 7 | MISSING_CREATE | event_type | RESOLVE for ticket helpdesk:M without an earlier CREATE event |
| 9 | 8 | BLOCKED_BY_BATCH |  | valid row withheld: the batch was rejected because of 9 invalid row(s); nothing was published |
| 10 | 9 | AMBIGUOUS_ORDER | occurred_at | ticket helpdesk:N has 2 events at 2026-06-05 15:10:00 (Asia/Shanghai); ordering is ambiguous |
| 11 | 10 | AMBIGUOUS_ORDER | occurred_at | ticket helpdesk:N has 2 events at 2026-06-05 15:10:00 (Asia/Shanghai); ordering is ambiguous |
| 12 | 11 | BLOCKED_BY_BATCH |  | valid row withheld: the batch was rejected because of 9 invalid row(s); nothing was published |
| 13 | 12 | BLOCKED_BY_BATCH |  | valid row withheld: the batch was rejected because of 9 invalid row(s); nothing was published |
| 14 | 13 | BLOCKED_BY_BATCH |  | valid row withheld: the batch was rejected because of 9 invalid row(s); nothing was published |
| 15 | 14 | INVALID_TRANSITION | event_type | REPLY on ticket helpdesk:O while state=resolved; REPLY requires an open ticket |
| 16 | 15 | BLOCKED_BY_BATCH |  | valid row withheld: the batch was rejected because of 9 invalid row(s); nothing was published |
| 17 | 16 | INVALID_TRANSITION | event_type | REOPEN on ticket helpdesk:P while state=open; REOPEN requires a resolved ticket |
| 18 | 17 | BLOCKED_BY_BATCH |  | valid row withheld: the batch was rejected because of 9 invalid row(s); nothing was published |
| 19 | 18 | ATTRIBUTE_CHANGE |  | ticket helpdesk:Q attribute change is not allowed mid-ticket: got site=north, team=team1, priority=P1; CREATE fixed site=east, team=team1, priority=P1 |

- 场景 `standalone` 说明：bad_mixed 可单独导入，或在任意已入库数据之后作为新批次导入：两种场景均整批 rejected（0 行入库）。reject_rows 为 src/load.py 写入 reject_row 表的完整内容：row_no=0 的 BATCH_REJECTED + 9 行 rejected + 9 行 blocked。

## 8. 入库后状态（expected.state）

- 空态：cutoff_utc = —；ticket_count = 0；event_count = 0；materialized_weeks = []

- 状态说明：bad_mixed 整批 blocked；若在空库首次导入，状态仍为空态（0 工单/0 事件/0 周）。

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

文档结束：夹具 `bad_mixed`；events.csv sha256 = `8a90d87d6df67b994a8e54b9554a02403299323cbd4ef89cc4cfad8a84b795c6`；生成器 v1.0.0（2026-12-28T00:00:00+08:00）。
