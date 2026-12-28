# 工单事件状态机、合法转换与隔离规则

> 本文定义工单事件（`CREATE` / `REPLY` / `RESOLVE` / `REOPEN`）的聚合状态、合法与非法转换、同一时刻的定序、首响规则与坏批次隔离，并给出批次/快照版本的状态流转。
> 本文已按当前实现（`src/rules.py`、`src/load.py`、`src/snapshot.py`、`sql/migrations/`）对齐；实现细节与错误码以代码为准。**独立验收整改（阶段 3，2026-12-28）已完成并终验**：新增 `snapshot_batch` 版本成员隔离（发布继承父版本批次集，回滚后新版本只基于目标版本批次集，不复活被回滚事件）与 `ticket_event` 唯一键 `(batch_id, source, event_id)`；回滚后再导入 v4=golden+EXTRA-1=12 事件/7 工单/3 周。**终版实测**：M07 `m07`（13329/13003）attempt10 通过：1403/1403、0 失败 0 警告、518.26 s、8 条偏差、68 文件；回滚 3→2→1、`snapshot_log` 6 行 `log_id [1,2,4,5,6,7]`（#3 空号）、v4 06-08 期初4/新增2/解决0/重开0/期末6/首响 `0/1 = 0.00%`/待定1（EXTRA-1）/超时4（A,D,E,F）、06-01 保持 `1/3 = 33.33%`、D 不复活；`validate`/`verify`：golden 391/0/0 与 352/352、late 409/0/0 与 343/343、big 1090/0/0 与 291/291、rollback→v2 488/0/0 与 343/343、rollback→v1 488/0/0 与 352/352、改名 1101/0/0、conflict 1125/0/0、late-again 1136/0/0；矩阵 13 组全过（`evidence/qa/fixture-matrix.json`）。恢复 `restore01` 终跑 `-WriteRepoEvidence` 127.50 s（默认首跑 120.81 s 不写仓库）、full verify 291/291、`validate` 1175/0/0、`verify_permissions` 126/0、`restore-ui` 370/370（22 图）；`M01–M10` 验收结论见 `REVIEW.md`（PASS 10 / FAIL 0 / BLOCKED 0 / NOT_RUN 0）与 `docs/uat.md`。
> 指标定义与边界见 [metrics.md](metrics.md)，周报解释见 [../weekly-review.md](../weekly-review.md)。
> **实现状态**：`snapshot_log` 由 `sql/migrations/002_snapshot_log.sql` 创建（`PUBLISH`/`ROLLBACK`）；版本成员由 `sql/migrations/003_snapshot_batch.sql` 的 `snapshot_batch(snapshot_version, batch_id)` 定义；`snapshot_version.status` 仅 `published`/`superseded`（无 `rolled_back`）；`rollback.ps1` → `src/snapshot.py` 只切换指针与状态并记录 `ROLLBACK`，**不删事件、不改 `snapshot_batch`、不重写历史版本的 `weekly_ticket`**；回滚后的下一次导入以目标版本的批次集合为基（`_load_existing` 按 `snapshot_batch` 读取），不会复活被回滚版本的事件。

## 1. 聚合身份与事件键

| 概念 | 键 | 说明 |
|---|---|---|
| 工单（聚合根） | `(source, ticket_id)` | **跨来源同号独立**：来源 A 的 T-1 与来源 B 的 T-1 是两张不同工单，分别建状态、分别计新增/积压 |
| 事件唯一键 | 物理 `(batch_id, source, event_id)`；业务 `(source, event_id)` | 物理唯一约束允许同一事件在回滚后重导时跨批保留（审计）；同一发布版本内的 `(source, event_id)` 唯一由导入计划保证；重复/冲突按当前发布版本的批次集合与哈希判定 |
| 周期归属 | 事件 `occurred_at` 所在北京时间周 | 按发生时间，不按接收时间；周界左闭右开 |
| 版本归属 | 快照版本 = `snapshot_batch` 中的批次集合 | 发布 vN 时 `snapshot_batch` 继承父版本批次集合并加入本批；`weekly_ticket` 按 `(snapshot_version, week, source, ticket_id)` 保留；`published_snapshot` 指向当前发布版本 |

事件携带字段：`source, event_id, ticket_id, site, team, priority, event_type, occurred_at, ingested_at`。

- `site`、`team`、`priority` 由该工单的 `CREATE` 事件确定；首版禁止中途变更。
- `priority` 仅允许 `P1`、`P2`；`P1` 首响目标 60 分钟，`P2` 为 240 分钟，自然时间计时。
- `occurred_at` 必须带时区偏移；落库统一换算为 UTC `DATETIME(6)`；展示时换算为北京时间且只换算一次。
- `ingested_at` 只作接收/批次元数据，不参与业务时间归属，也不参与事件内容哈希（见 §6）。

## 2. 状态定义

| 状态 | 含义 | 进入方式 | 离开方式 |
|---|---|---|---|
| `NONE`（不存在） | 该 `(source, ticket_id)` 尚无任何合法事件 | 初始 | `CREATE → OPEN` |
| `OPEN`（开放） | 工单已创建且当前待处理；可回复、可解决 | `CREATE`；`REOPEN` | `RESOLVE → RESOLVED`（`REPLY` 保持 `OPEN`） |
| `RESOLVED`（已解决） | 工单已解决；可重开；**不能直接回复或再次解决** | `RESOLVE` | `REOPEN → OPEN` |

说明：

- 首版没有 `CLOSED`、`CANCELLED`、`PENDING` 等额外状态；“是否已响应”“是否超时”“积压龄”是**派生属性**，不是状态。
- `REPLY` 是自环（`OPEN → OPEN`），不改变状态；它只影响派生属性“首次人工响应时间”。
- 仅 `RESOLVE` 不代表已人工回复：没有 `REPLY` 的已解决工单首响仍为空（见 [metrics.md](metrics.md) §3.6）。
- 隔离/拒绝的事件不构成状态：坏批次整批不进入 `ticket_event`，不产生半成品状态。

## 3. 状态转移表

### 3.1 合法转换

| 当前状态 | 事件 | 结果状态 | 对首响的影响 | 备注 |
|---|---|---|---|---|
| `NONE` | `CREATE` | `OPEN` | 仍为空 | 必须带合法的 `site/team/priority`；同一 `(source, ticket_id)` 首次创建 |
| `OPEN` | `REPLY` | `OPEN` | 若尚未有首响，则记本次 `occurred_at` 为首响；之后不再覆盖 | 首次响应=最早合法 `REPLY`；重复/后续回复不改变首响 |
| `OPEN` | `RESOLVE` | `RESOLVED` | 不变 | 仅解决不设置首响 |
| `RESOLVED` | `REOPEN` | `OPEN` | **不重置**，保留原首响 | 重开不产生新首响；重开事件本身计入“本周重开次数” |

可循环：`OPEN --REPLY--> OPEN`、`OPEN --RESOLVE--> RESOLVED --REOPEN--> OPEN`，理论上可多次解决/重开；每次 `RESOLVE`/`REOPEN` 各计一次事件次数。

### 3.2 非法转换（整批隔离）

| 当前状态 | 事件 | 为什么非法 |
|---|---|---|
| `NONE` | `REPLY` | 未创建先回复；工单必须先生成 |
| `NONE` | `RESOLVE` | **未创建先解决**（M06 重点） |
| `NONE` | `REOPEN` | 未创建且未解决，不能重开 |
| `OPEN` | `CREATE` | 同一 `(source, ticket_id)` 重复创建（非“同键同内容”的重复行时）；创建只能发生一次 |
| `OPEN` | `REOPEN` | 未解决不能重开 |
| `RESOLVED` | `REPLY` | 已解决状态下不接受直接回复；如需继续处理，应显式 `REOPEN` 后再 `REPLY`（业务系统必须发出重开事件） |
| `RESOLVED` | `RESOLVE` | 重复解决；已解决工单不能连续解决，需先重开 |
| `RESOLVED` | `CREATE` | 已存在工单不能再次创建 |

补充非法情形：

- **事件时间早于创建时间**：`REPLY`/`RESOLVE`/`REOPEN` 的 `occurred_at` 早于该工单 `CREATE` 的 `occurred_at`，按发生时间重排后等价于“未创建先执行”，整批拒绝。
- **同一时刻无法定序的冲突**：见 §4.2，整批隔离。
- **属性中途变更**：非 `CREATE` 事件携带的 `site/team/priority` 与创建事件不一致时，实际实现以 `ATTRIBUTE_CHANGE` 拒绝该行并导致整批拒绝。
- **未知事件类型 / 未知优先级 / 缺字段 / 无时区**：在进入状态机前即被质量规则拒绝（见 §7）。

## 4. 定序规则

### 4.1 基本规则

1. 一个工单的全部合法事件按 `occurred_at` 升序重排；**到达/接收顺序不决定业务顺序**（支持乱序补录与重放）。
2. 同一工单同一时刻（`occurred_at` 精确到微秒相等）存在多条事件时，按发生时刻分组：**只要该同刻组内事件数 > 1，本批新增且落在该组内的事件一律以 `AMBIGUOUS_ORDER` 拒绝**，整批隔离（即使多条都是 `REPLY`，也不接受）。已发布历史中的同刻事件不因新批次重放而被追溯拒绝；若已提交历史自身存在无法重放的状态冲突，会抛出 `BatchContractError` 并阻止发布。
3. 边界求值：某周 `[周初, 周末)` 的“期初状态”“期末状态”“首响”“解决/重开次数”只使用 `occurred_at < 周末边界` 的事件；`occurred_at >= 周末边界` 的事件属于后续周（严格按 UTC 比较）。
4. 迟到数据（发生时间在旧周、接收时间在新批次）进入正式事件后，按发生时间重新插入该工单序列并**全量重算所有受支持周**；不是只重算当前周。

> 实现上 `_sort_events` 以 `(occurred_at_utc, 事件类型序号 CREATE<REPLY<RESOLVE<REOPEN, event_id)` 排序用于重放；但同刻多事件在新增批次中会先被 `AMBIGUOUS_ORDER` 拒绝（见上），不依赖该 tie-break 决定业务结果。

### 4.2 无法定序示例

| 同刻事件（同一工单同一时刻） | 实际行为 | 结果 | 处理 |
|---|---|---|---|
| `RESOLVE` + `REOPEN`（工单此前 `OPEN`） | 同刻组事件数 > 1，本批新增事件判 `AMBIGUOUS_ORDER` | 整批拒绝 | 隔离 |
| `CREATE` + `REPLY`（此前 `NONE`） | 同上，本批新增事件判 `AMBIGUOUS_ORDER` | 整批拒绝 | 隔离 |
| 多条 `REPLY`（同一时刻，工单 `OPEN`） | 同上，**不视为可接受**；新增行判 `AMBIGUOUS_ORDER` | 整批拒绝 | 隔离 |
| `CREATE` + `RESOLVE`（同一时刻） | 同上，本批新增事件判 `AMBIGUOUS_ORDER` | 整批拒绝 | 隔离 |

## 5. 首响、重开与时效

- **首次响应** = 该工单最早一条合法 `REPLY` 的 `occurred_at`（在已发布事件序列中）。
- `REOPEN` **不重置**首响；后续 `REPLY` 不覆盖首响；`RESOLVE` 不产生首响。
- **到期时间** `due_at = created_at + (P1: 60 分钟; P2: 240 分钟)`。
- **达标**：`first_response_at <= due_at`（恰好相等算达标，如 B 创建 `06-01 00:00`、回复 `01:00`、到期 `01:00` → 达标）。
- 超时 1 分钟即不达标（如 C 创建 `06-02 10:00`、到期 `11:00`、回复 `11:01` → 不达标）。
- 首响只对“本周新建”的工单参与该周首响达标率；跨周回复不会把旧工单塞进新周分母，也不会回写旧周快照（旧周按周末边界冻结，见 §8 与 [metrics.md](metrics.md) §4.3）。
- 仅解决不替代首响：`RESOLVED` 但从未 `REPLY` 的工单首响为空。实际口径：若为本周新建且 `due_at <= period_end` 则计入分母但不计入分子；若 `due_at > period_end` 则 `is_first_reply_pending=1`（待定），**无论是否已解决**（见 [metrics.md](metrics.md) §3.6 与 `v_weekly_summary`）。

## 6. 重复、冲突与哈希

- 事件内容哈希（`payload_sha256`）基于规范化业务字段：`source, event_id, ticket_id, site_code, team_code, priority, event_type, occurred_at_utc`（UTC 微秒格式），**不含 `ingested_at`、批次、行号与原始站点/团队中文名**。
- **比较基线**：重复/冲突比较的是**当前发布版本批次集合**（`published_snapshot` → `snapshot_batch`）中的事件，不是 `ticket_event` 全表；被回滚版本批次中的事件仍保留在 `ticket_event` 物理表中作审计，但不参与比较。
- **同键同内容**：当前版本中 `(source, event_id)` 已存在且哈希一致 → **跳过**（计入重复数），不报错、不产生新事件。
- **同键异内容**：当前版本中 `(source, event_id)` 已存在但哈希不同 → **冲突**，整批拒绝（隔离），旧事件保持不变。
- **批内重复**：同一文件内同键同内容 → 后出现行计重复跳过；同键异内容 → 后出现行以 `CONFLICT_KEY_CONTENT` 拒绝并整批拒绝。
- **跨来源同号**：不同 `source` 的事件互不冲突；`(source, ticket_id)` 相同也按不同工单独立计算。
- 重复文件、换文件名重放：若文件内事件与已发布内容一致，新增为 0、不产生新版本；文件名不参与去重。

## 7. 隔离规则与批次拒绝

### 7.1 分层校验（顺序示意）

1. **格式/字段校验**：UTF-8、列齐全、必填字段非空、`priority` 合法、`event_type` 合法。
2. **时间校验**：`occurred_at`/`ingested_at` 可解析且带时区偏移；无时区、非法日期、缺字段 → 拒绝。
3. **重复/冲突校验**：按 `(source, event_id)` 与当前发布版本批次集合中的事件及批内事件比对哈希；同内容跳过，异内容冲突。
4. **状态机校验**：将“已发布历史 + 本批新增”按工单合并、按 `occurred_at` 重排，验证每条事件在当时的合法性与定序；非法转换/无法定序 → 拒绝。
5. **候选重算与对账**：生成候选版本，校验守恒、首响/待定/超时口径与样本对账；失败则整批不发布（见 §9）。

### 7.2 隔离与整批拒绝原则

- **整批拒绝**：只要批内存在非法行、冲突行或无法定序行，整批不发布；**不出现半批发布**。
- **逐行原因**：`reject_row` 记录行号与拒绝原因；`import_batch` 记录失败状态、错误码与计数；失败批次独立事务留痕，原批次记录保留。
- **区分三类行**（对账与报告必须分开说明）：
  1. **无效行**：格式/时间/优先级/事件类型/非法转换/冲突等本身不可接受；
  2. **重复行**：同键同内容，跳过（不导致整批失败）；
  3. **被整批阻断的合法行**：本身合法，但因同批存在坏行而未发布；修正后以**新批次**重试。
- **不对外可见**：失败批次的任何事件、候选快照均不进入正式 `ticket_event`/`weekly_ticket`/发布指针；报表视图仍显示旧发布版本。
- **原批次保留**：失败批次不被覆盖或删除；修正后以新的 `batch_id` 重试（每次尝试有独立 ID）。
- **候选对账失败**：若候选版本校验/对账不通过（如守恒不成立、口径与金标准不符），同样整批回滚并不切换发布指针；失败独立事务记录。

实际错误码（`src/rules.py`）：文件级 `BAD_ENCODING`、`BAD_HEADER`、`EMPTY_BATCH`；行级 `MALFORMED_ROW`、`MISSING_FIELD`、`INVALID_SOURCE`、`INVALID_EVENT_ID`、`INVALID_TICKET_ID`、`INVALID_SITE`、`INVALID_TEAM`、`INVALID_PRIORITY`、`INVALID_EVENT_TYPE`、`INVALID_OCCURRED_AT`、`INVALID_INGESTED_AT`、`INGESTED_BEFORE_OCCURRED`、`CONFLICT_KEY_CONTENT`、`AMBIGUOUS_ORDER`、`MISSING_CREATE`、`DUPLICATE_CREATE`、`INVALID_TRANSITION`、`ATTRIBUTE_CHANGE`、`BLOCKED_BY_BATCH`；批次级 `BATCH_REJECTED`（`reject_row.row_no=0`）。候选对账失败/提交失败另记 `RECONCILIATION_FAILED`/`COMMIT_FAILED`（见 §9）。

## 8. 状态图

### 8.1 Mermaid（工单聚合状态）

```mermaid
stateDiagram-v2
    [*] --> NONE
    NONE --> OPEN: CREATE
    OPEN --> OPEN: REPLY（首响仅首次）
    OPEN --> RESOLVED: RESOLVE（不设首响）
    RESOLVED --> OPEN: REOPEN（首响不重置）

    NONE --> ISOLATED: REPLY / RESOLVE / REOPEN（未创建先执行）
    OPEN --> ISOLATED: CREATE（重复创建）/ REOPEN（未解决）
    RESOLVED --> ISOLATED: REPLY / RESOLVE / CREATE
    ISOLATED --> [*]: 整批拒绝，不进入正式事件
```

说明：`ISOLATED` 不是工单业务状态，而是“该事件/工单在本批中被隔离”的示意；实际实现中坏批次整体回滚，已发布历史中的工单状态不受影响。

### 8.2 ASCII（正常路径与边界）

```
                       REPLY (OPEN→OPEN, 首响=最早一次；后续不覆盖)
                         ┌───────────────────────────────┐
                         │                               ▼
  NONE ──CREATE──► OPEN ──RESOLVE──► RESOLVED ──REOPEN──► OPEN
                     ▲                                   │
                     └────────── 重开不重置首响 ──────────┘

  非法（整批隔离）：
  NONE ──RESOLVE/REPLY/REOPEN──► ✗ 未创建先执行（M06）
  OPEN ──CREATE/REOPEN────────► ✗ 重复创建 / 未解决先重开
  RESOLVED ──REPLY/RESOLVE/CREATE─► ✗ 需先 REOPEN
  同一 occurred_at 产生冲突结果 ──► ✗ 无法定序，隔离
```

### 8.3 周快照求值（按周末边界切分）

```
  事件序列（按 occurred_at 升序，含已发布历史 + 迟到补录）
  ──[ ... 周初前 ... )───[ 周初, 周末 )───[ 周末及以后 ...
        │                       │                  │
        ▼                       ▼                  ▼
   期初状态/期初积压        本周新增/解决/重开/   属于后续周，
   由 < 周初 事件决定       首响/待定/超时       不回写本快照
                            由 < 周末 事件决定
```

## 9. 批次与快照版本状态机

### 9.1 导入批次（`import_batch.status`：`started`/`committed`/`duplicate`/`rejected`）

```mermaid
stateDiagram-v2
    [*] --> started: 取导入锁 GET_LOCK 后，先提交 import_batch(started)
    started --> committed: 校验+候选重算+对账通过；同一事务写事件/版本指针/批状态并记 PUBLISH
    started --> duplicate: 全部行与已提交事件同键同内容；独立事务记 duplicate，不发布
    started --> rejected: 存在无效/冲突/歧义行；独立事务记 rejected + reject_row + 阻断行
    started --> rejected: 候选对账失败(RECONCILIATION_FAILED)或提交异常(COMMIT_FAILED)；独立事务记录
    started --> rejected: 进程在 started 后中断；下次导入把遗留批次标 rejected/INTERRUPTED_BEFORE_COMMIT(row_no=0)
    committed --> [*]
    duplicate --> [*]
    rejected --> [*]
```

- 每次尝试有独立 `batch_id`；输入数、新增数、重复数、拒绝数（含被阻断合法行 `blocked_rows`）、起止时间、错误码/原因可在 `import_batch`、`raw_event`、`reject_row` 与导入报告中查。
- **整批原子**：候选版本校验通过后，在**同一事务**提交正式事件 + 候选版本行 + 版本指针（`published_snapshot`）+ 批状态（`committed`）+ `snapshot_log` 的 `PUBLISH`；任一步失败整体回滚。
- 失败/拒绝记录用独立事务写入（`raw_event` 保留为 blocked、`reject_row`、批状态），保证失败也留痕，但不影响正式数据。
- 完全重复的批次：新增 0、不生成新版本、不重复发布（批状态 `duplicate`）。
- 单写入器：导入/回滚使用 MySQL 命名锁 `service_ops_bi_import`（`GET_LOCK`，等待上限 30 秒），避免并发写冲突。

### 9.2 快照版本（`weekly_ticket` / `published_snapshot` / `snapshot_log`）

```mermaid
stateDiagram-v2
    [*] --> published: 导入提交写入 snapshot_version + published_snapshot 指向；日志 PUBLISH
    published --> superseded: 新版本发布，旧版保留并置 superseded
    published --> superseded: rollback 切回更旧版本，当前版本置 superseded
    superseded --> published: rollback 切回该版本，published_at_utc 更新为回滚时刻；日志 ROLLBACK
    published --> published: rollback 目标等于当前版本时拒绝（无操作）
```

- 所有版本（候选成功发布或历史版本）都按 `snapshot_version` 保留；`weekly_ticket` 不覆盖旧版本。
- **版本成员（`snapshot_batch`）**：`snapshot_batch(snapshot_version, batch_id)` 记录组成该版本的导入批次（主键 `(snapshot_version, batch_id)`，外键指向 `snapshot_version` 与 `import_batch`）；发布 vN 时在同一事务中插入 `(N, 本批 batch_id)` 并继承 `before_version` 的批次集合；回滚不修改 `snapshot_batch`，因此切回旧版本时可见事件与 `weekly_ticket` 回到旧版本成员。
- `published_snapshot` 是唯一“当前对外可见”指针；报表视图按当前指针与 `snapshot_batch` 过滤版本成员（`v_ticket_timeline`/`v_event_detail` 为 `JOIN snapshot_batch sb ON sb.snapshot_version=ps.snapshot_version AND sb.batch_id=e.batch_id`；`introduced_version` 仍取事件批对应的版本）。
- `snapshot_log`（`log_id, snapshot_version, action ENUM('PUBLISH','ROLLBACK'), from_version, to_version, actor, reason, batch_id, created_at_utc`）记录每次发布与回滚；`snapshot_version.status` 仅 `published`/`superseded`，**没有** `rolled_back` 状态。
- 回滚（`rollback.ps1 -RunId <id> -ToVersion <n> [-Actor <name>] [-Reason <text>]` → `src/snapshot.py`）：在导入锁内锁定当前指针与目标版本；当前版本置 `superseded` 并记 `superseded_at_utc`，目标版本置 `published`、清空 `superseded_at_utc`；`published_snapshot` 的 `snapshot_version`/`published_at_utc`（=回滚时刻）/`published_by_batch`（=目标版本原批次）随之更新；`snapshot_log` 追加 `ROLLBACK`（`from_version`→`to_version`，`batch_id=NULL`）。不删除事件、不改 `snapshot_batch`、不重写 `weekly_ticket`、不重新计算；目标版本原始 `PUBLISH` 时刻保留在 `snapshot_log`。目标版本不存在、等于当前版本或指针缺失时报错且不改状态。
- **回滚后再导入**：以当前指针版本（即被切回的旧版）的批次集合为基，加上本批新增事件生成新版本（版本号 = 当前最大版本 + 1；`snapshot_batch` 继承目标版本批次集合并加入本批）；被回滚的 `superseded` 批次不参与计算，因此其事件不会复活（`m07` 实测：回滚 `v3→v1` 后导入 `rollback_extra` 1 行新单生成 `v4`，成员仅 `v1` 的 11 条 + 新批 1 条 = 12 条事件、7 张工单、3 个物化周（05-25、06-01、06-08，cutoff `2026-06-08 09:00` 北京）；`ticket_event` 物理总行仍保留 29827 行旧批审计（batch 2/3/5/9），但 `v4.event_count=12`、`weekly_ticket` 按 v4 事件集重物化；`v_ticket_timeline`/`v_event_detail` 06-08 周仅 2 行：F（`EVT-HELPDESK-F-01`，batch2，`introduced_version=1`，06-08 00:00）与 EXTRA-1（`EXTRA-CREATE-1`，batch9，`introduced_version=4`，06-08 09:00））。**`v4` 下 06-08 周**（cutoff 09:00）：期初 4（A,C,D,E）、新增 2（F、EXTRA-1）、解决 0、重开 0、期末 6、首响达标 `0/1 = 0.00%`（F 进分母：06-08 00:00 创建、due 01:00、未回复）、待定 1（EXTRA-1，due 06-08 13:00）、超时未响应 4（A,D,E,F）；F 已到期未回复（overdue=1、pending=0、`last_status=开放`），E 在 cutoff 09:00 已到期仍开放无回复进入超时（非本周新增，不进分母/待定）；`v_followup_list` 06-08 共 6 行（A,C,D,E,EXTRA-1,F），`v_pending_list` 仅 `helpdesk:EXTRA-1`；05-25、06-01 与 golden v1 完全一致（06-01 `1/3 = 33.33%`、超时 [A,D]、待定 1（E），D 回复不复活）。`snapshot_log` 最终 6 行 `log_id [1,2,4,5,6,7]`（#1 PUBLISH None→1 batch2；#2 PUBLISH 1→2 batch3；#4 PUBLISH 2→3 batch5；#5 ROLLBACK 3→2 v2；#6 ROLLBACK 2→1 v1；#7 PUBLISH 1→4 batch9；#3 为空号，`before_commit` 崩溃事务自增消耗后回滚）；回滚后读数：3→2（late v2）06-01 `2/3 = 66.67%`、超时 [A]、F1 1 行 A；2→1（golden v1）06-01 `1/3 = 33.33%`、超时 [A,D] 2 行、F1 A,D、期初1/新增4/解决2/重开1/期末4/待定1（E）。
- 回滚后看板显示所选历史版本，数据截至中的版本号与“快照发布时间”随当前指针变化（回滚时刻）；旧版本原始发布时间可在 `v_snapshot_log` 查到。
- 发布失败/候选未切换：`published_snapshot` 不动，用户仍见旧版；候选记录与失败批次可在运维侧核对。

### 9.3 中断与重放场景（M07 的核心）

| 中断时机 | 正式数据/指针状态 | 用户可见 | 重跑行为 |
|---|---|---|---|
| `-CrashStage started`：started 批提交后进程退出（`exit 3`） | 仅一批 `import_batch(started)` 留痕；无事件/版本/指针变化 | 旧版本 | 下次导入自动把遗留 `started` 批标 `rejected`/`INTERRUPTED_BEFORE_COMMIT`（`reject_row.row_no=0`）后继续；同输入重跑生成新 committed 批，只发布一次 |
| `-CrashStage before_commit`：候选写入事务后、提交前退出（`exit 3`） | 事务未提交被回滚：事件/版本/指针均不生效；批仍为 `started` | **旧版本**（不出现半批/候选） | 下次导入先恢复遗留 `started` 批（同上）再执行；重跑只发布一次，不重复计新增 |
| 提交事务执行失败/异常 | 事务回滚：事件+版本+指针+批状态均不生效 | 旧版本 | `_record_commit_failure` 以独立事务把批标 `rejected`/`COMMIT_FAILED` 留痕；重试同一输入只产生一次成功发布 |
| 提交成功、响应丢失/进程退出 | 事务已生效（事件+指针+批状态一致） | 新版本 | 重跑识别同键同内容 → `duplicate`，新增 0、不重复发布 |

重放前必须核对：`import_batch` 状态、`published_snapshot` 当前版本、`snapshot_log` 是否已有对应 `PUBLISH`（`v_snapshot_log` 可查）；**先判断再重放**，不盲目重跑。遗留 `started` 批只由下一次导入自动恢复并留痕；`backup.ps1` 在存在 `started` 批时会拒绝备份，需先完成/恢复该批。

## 10. 示例：A～F 的状态与首响（周 2026-06-01，均 P1，除特别说明）

| 工单 | 事件（北京时间） | 周初状态（<06-01 00:00） | 周末状态（<06-08 00:00） | 首响 | 是否本周新建 | 首响达标 | 超时未响应（期末） |
|---|---|---|---|---|---|---|---|
| A | 05-31 22:00 CREATE，无回复 | 存在前无事件；创建后 `OPEN`，进期初积压 | `OPEN` | 无 | 否（结转） | 不进分母 | **是**（P1，到期 05-31 23:00，截至 06-08 00:00 超时 169.0h） |
| B | 06-01 00:00 CREATE；01:00 REPLY；02:00 RESOLVE | 不存在 | `RESOLVED` | 06-01 01:00 | 是 | **达标**（01:00 ≤ 到期 01:00） | 否（已解决） |
| C | 06-02 10:00 CREATE；11:01 REPLY；12:00 RESOLVE；06-03 09:00 REOPEN | 不存在 | `OPEN` | 06-02 11:01 | 是 | **不达标**（11:01 > 到期 11:00，晚 1 分钟） | 否（有首响） |
| D | 06-04 09:00 CREATE，首批无回复 | 不存在 | `OPEN` | 无（首批） | 是 | **不达标**（已到期未回复） | **是**（P1，到期 06-04 10:00，超时 86h） |
| E | P2，06-07 23:30 CREATE，无回复 | 不存在 | `OPEN` | 无 | 是 | **待定**（到期 06-08 03:30 > 周末 06-08 00:00） | 否（未到期） |
| F | 06-08 00:00 CREATE | 不存在 | 属于下一周 | — | 否（进下一周） | — | — |

补录 D 在 `06-04 09:30` 的 `REPLY` 后（新版本）：D 首响 09:30 ≤ 到期 10:00 → 达标；周首响 `2/3 = 66.67%`；超时未响应清单仅剩 A；期末积压仍为 A、C、D、E 共 4；守恒 `1 + 4 - 2 + 1 = 4` 不变。

## 11. 守恒与状态机的关系

设周 `[周初, 周末)`，令：

- `O0` = 周初开放数（`CREATE < 周初` 且周初前最后状态事件为 `CREATE`/`REOPEN`）；
- `N` = 周内 `CREATE` 数；`R` = 周内 `RESOLVE` 次数；`Q` = 周内 `REOPEN` 次数；
- `O1` = 周末开放数（`CREATE < 周末` 且周末前最后状态事件为 `CREATE`/`REOPEN`）。

由状态机：`CREATE` 使开放数 `+1`，`RESOLVE` 仅在 `OPEN` 时合法使开放数 `-1`，`REOPEN` 仅在 `RESOLVED` 时合法使开放数 `+1`，`REPLY` 不改状态；所有事件按发生时间排序、且周末边界外的事件不计入。因此恒有：

`O1 = O0 + N − R + Q`，逐站点、逐团队、全体均成立（证明与对账查询见 [metrics.md](metrics.md) §6/§7）。

## 12. 已实现口径与回填说明

1. **同刻事件定序**：实际实现对同一工单同一 `occurred_at` 的多事件不再接受，本批新增行统一判 `AMBIGUOUS_ORDER` 并整批隔离（含多条 `REPLY`）；见 §4 与 `src/rules.py` `_replay_and_mark`。
2. **已解决后直接 REPLY/RESOLVE、开放时 REOPEN、重复 CREATE**：均判 `INVALID_TRANSITION`/`DUPLICATE_CREATE`；已解决状态必须先 `REOPEN`。
3. **非 CREATE 事件携带的 site/team/priority 与创建不一致**：实际以 `ATTRIBUTE_CHANGE` 拒绝并整批拒绝（代码比较 `site_code/team_code/priority`）。
4. **跨周边界**：只处理 `occurred_at < 周末边界` 的事件；周末后才发生的 `REPLY` 不回写旧周，旧周保持原判（更早到期则不达标，更晚到期则待定）。但发生时间仍在旧周内的迟到 `REPLY` 会随新版本重算旧周（如 `late` 的 D），见 `metrics.md` §5。
5. **批次/快照枚举与错误码**：已按实际代码固定（§7.2、§9）；`snapshot_version.status` 无 `rolled_back`，回滚语义见 §9.2。
6. **回填状态**：独立验收报告记录的旧版结论（旧 M07 1187/1187、`review01` 640/640、旧恢复 120.92 s、旧 `INDEX.json` 124 文件等）仅作整改前后对照归档；**阶段 3 整改终版**：回滚后增量导入按 `snapshot_batch` 版本成员隔离（回滚后再导入不复活旧版本事件，v4 的成员 = 目标版本批次集 + 本批）。M07 `m07`（13329/13003）最终通过轮次 attempt10（`evidence/M07/m07-summary.json`：1403/1403、0 失败 0 警告、518.26 s、8 条偏差、68 文件；attempt1–9 为演练脚本自身断言口径修正，归档 `<home>/logs/qa-m07/attemptN/`，不改产品语义）；v4 新语义与回滚读数见 §9.2（12 事件/7 工单/3 周、06-08 期初4/新增2/解决0/重开0/期末6/首响达标 `0/1 = 0.00%`/待定1（EXTRA-1）/超时4（A,D,E,F）、06-01 保持 33.33% 不复活 D 回复）。恢复 `restore01`（`review02` 备份）终跑 127.50 s（默认首跑 120.81 s 不写仓库）：`validate` 1175/0/0 含 7 批次、`verify_metabase` full 291/291 与 `--access-only` 110/110、`verify_permissions` 126/0、精简 `restore-ui` 370/370（22 图）；DEF-07 回归首次导入 `ops_report` 报 `ERROR 1356`，以 `_pregrant_view_owner_for_restore` 预授 10 表修复后重跑成功（详见 [runbook.md](runbook.md) §8.2.2）。最终验收结论以 `REVIEW.md` 与 `evidence/` 为准。
