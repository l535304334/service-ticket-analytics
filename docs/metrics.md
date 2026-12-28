# 指标口径、边界、守恒与对账（Metrics）

> 本文逐条定义看板与周报使用的指标：公式、分子/分母、统计对象、时间与状态边界、零分母、迟到数据、守恒、对账方法与 SQL 查询思路。
> **状态声明（阶段 2 收尾，2026-12-28）**：本文件已按当前实现（`sql/migrations`、`sql/views`、`sql/cards`、`src/rules.py`）对齐公式与查询来源；示例数字来自计划第 5 节人工答案或夹具设计（合成数据）。**已回填的实测证据**：离线 unittest 109 项（约 9–11 s，最近一次 9.268 s，`evidence/tests/offline-unittest.txt`）、夹具矩阵 13 组 0 失败（`evidence/qa/fixture-matrix.json`）、`validate.py` 对账（golden 374 / late 391 / big 1171 为 review01 7 批版；M07 8 次 validate 389/406/1086/438/438/449/473/484 均 0 失败）、M02/M03/M06/M08 与 M10 性能基线；M09 终轮浏览器验收（`review01`，两视口 640/640、48 图）；M10 备份/恢复演练 `restore01`（120.92 s、291/291、恢复后精简浏览器 289/289、22 图）；M04 补录/重放（`late`→v2、06-01 2/3=66.67%、超时仅 A、v1/v2 并存、重放 duplicate）与 M05 待定/无数据/跨周/零分母（13 组矩阵与 M09 界面）；M07 独立实例演练（`m07`，1187/1187、0 失败、610.31 s；覆盖中断注入、回滚链 3→2→1、重放/冲突、v4 与矩阵）与 B10 无匹配筛选（`evidence/M05/m05-b10-filter-empty.json`）。`evidence/INDEX.json` 2026-12-28T08:56:02Z 版收录 124 个文件；M01–M10 验收结论由 lead 在 `REVIEW.md` 登记（全部 PASS），独立验收由验收人另行复现；本文不替代独立验收结论。
> 口径本身已与实现对齐，若后续实现变更须同步修订本文件；无独立页面截图/画面的三项（`pending` 周、golden-only v1、M07 回滚后 UI）已由等价证据覆盖，见 §7.6。

## 1. 总体约定

### 1.1 时间

- **业务周**：北京时间（`Asia/Shanghai`，UTC+08:00）**周一 00:00 至下周一 00:00，左闭右开** `[周一 00:00, 下周一 00:00)`。
- 存储：输入时间必须带偏移；`occurred_at`、`ingested_at` 落库为 **UTC `DATETIME(6)`**。
- 比较：在 UTC 上比较 `ts >= 周初_UTC AND ts < 周末_UTC`；等价于北京时间 `[周初, 周末)`。
- 展示：转为北京时间（`Asia/Shanghai`），**只转换一次**；禁止把已转换的本地日期再次加减 8 小时。
- 周筛选：用户选择**该周任意一天**（北京时间日期），归一化为该周周一；例：选择 `2026-06-03`（周三）→ 周 `2026-06-01`。
- 周界示例：周 `2026-06-01` ↔ 北京时间 `2026-06-01 00:00:00`（含）至 `2026-06-08 00:00:00`（不含）↔ UTC `2026-05-31 16:00:00`（含）至 `2026-06-07 16:00:00`（不含）。

### 1.2 归属与范围

- **按发生时间归属**：事件属于 `occurred_at` 所在的周，而不是 `ingested_at` 所在的周。
- **只处理 `occurred_at < 周末边界` 的事件**：某周快照不读取发生在周末边界及之后的事件。
  - 例：F 在 `2026-06-08 00:00` 创建，属于下一周，不进入 `2026-06-01` 周的“本周新增/期末积压/待定”。
  - 推论：周五/周六新建、周末之后才发生的首次回复**不进入该周快照**；该工单在该周按“截至周末未回复”口径归类（已到期则“超时未响应”，未到期则“待定”），旧周不会因后续周事件回写（详见 §5.3）。
- **属性以创建事件为准**：`site`、`team`、`priority` 由 `CREATE` 事件确定，首版禁止中途变更。
- **工单身份**：`(source, ticket_id)`；**跨来源同号独立**（不同 `source` 下同号是两个工单）。
- **版本**：看板默认展示 `published_snapshot` 指向的发布版本；历史版本保留在 `weekly_ticket`（按 `snapshot_version` 行保留），并可通过 `v_snapshot_log`、`rollback.ps1` 追溯/切回。`ops_report` 的 10 个视图均按当前发布指针过滤（事件明细另按“批次所属版本 ≤ 当前指针且 `occurred_at_utc` ≤ 当前数据截至”过滤）；没有独立的“历史版本报表视图”，切回旧版需运行 `rollback.ps1`（见 §10.6）。

### 1.3 逻辑数据模型（与迁移字段对齐，字段名以 `sql/migrations` 为准）

| 逻辑对象 | 作用 | 与指标的关系 |
|---|---|---|
| `import_batch` | 每次导入尝试的批次状态、输入/新增/重复/拒绝计数、时间、错误码 | 对账第一层；失败批次也留痕 |
| `raw_event` | 原始合成字段与解析结果（按批次、行号） | 追溯与拒绝定位 |
| `reject_row` | 行号与拒绝原因 | 坏批次证据 |
| `ticket_event` | 正式事件（`(source, event_id)` 唯一；含 `(source, ticket_id, occurred_at, event_id)` 索引） | 周快照重算与明细事实；只含已发布批次的事件 |
| `weekly_ticket` | 每 `(snapshot_version, week, source, ticket_id)` 一行：首响、期末状态、是否新增/重开/超时、积压龄等 | 周报 KPI、趋势、清单的主数据源；保留旧版本 |
| `published_snapshot` | 当前发布版本指针（及发布时间等） | 视图过滤、版本与数据截至展示 |
| `snapshot_log` | `PUBLISH` / `ROLLBACK` 指针变化记录（`snapshot_version`、`action`、`from_version`、`to_version`、`actor`、`reason`、`batch_id`、`created_at_utc`；见 `sql/migrations/002_snapshot_log.sql`） | 版本追溯与回滚证据；看板经 `ops_report.v_snapshot_log` 展示（F7） |
| 报表视图（`ops_report`） | 对 `bi_reader` 暴露的 10 个只读视图：`v_published_status`、`v_week_dim`、`v_weekly_summary`、`v_followup_list`、`v_pending_list`、`v_ticket_timeline`、`v_event_detail`、`v_weekly_new_list`、`v_opening_list`、`v_snapshot_log`（均 `DEFINER=ops_view_owner`、`SQL SECURITY DEFINER`） | 20 张卡片 SQL 的直接来源；默认按当前发布版本过滤，事件明细按版本成员过滤 |

> 若 `ticket_event` 全局保留全部已接收事件，则任何“按版本展示”的视图/卡片都必须通过版本成员关系或批次/版本字段过滤，**不能直接读全部事件**，否则回滚后明细会与周指标不一致。版本成员关系的物理实现以迁移与视图为准。

## 2. 指标总表

| # | 指标 | 类型 | 一句话口径 | 所属看板 |
|---|---|---|---|---|
| 1 | 本周新增 | 计数 | 周内 `CREATE` 的不同工单数 | 主管周报；跟进清单 |
| 2 | 期初积压 | 计数 | 周初仍开放的工单数（含更早结转） | 主管周报；跟进清单 |
| 3 | 解决次数 | 事件计数 | 周内 `RESOLVE` 事件次数 | 主管周报；跟进清单 |
| 4 | 重开次数 | 事件计数 | 周内 `REOPEN` 事件次数 | 主管周报；跟进清单 |
| 5 | 期末积压 | 计数 | 周末边界仍开放的工单数（含结转） | 主管周报；跟进清单 |
| 6 | 首响达标率 | 比率 | 达标数 ÷（已回复或截至期末已到期的新建数） | 主管周报；跟进清单摘要 |
| 7 | 待定 | 计数 | 本周新建中未回复且截至周末未到期的数量 | 主管周报；跟进清单摘要 |
| 8 | 超时未响应 | 计数 + 清单 | 期末仍开放、无人工回复且已到期的工单 | 主管周报；跟进清单 |
| 9 | 积压龄 | 派生时长 | 期末开放工单的 `周末边界 - created_at` | 跟进清单 |
| 10 | 超时长度 | 派生时长 | 超时未响应工单的 `周末边界 - due_at` | 跟进清单（排序） |
| 11 | 汇总达标率 | 比率 | 总分子 ÷ 总分母（不是各分组比率的平均） | 主管周报（全体/站点/团队） |
| 12 | 最近八周趋势 | 派生序列 | 以所选周为终点的连续 8 个自然周：新增/期末积压、达标率 | 主管周报 |
| 13 | 守恒校验 | 校验表 | `期末 = 期初 + 新增 − 解决次数 + 重开次数` | 主管周报 |
| 14 | 版本与数据截至 | 元数据 | 周末北京时间 + 快照发布时间 + 版本号 | 两张看板 |

## 3. 逐条定义

### 3.1 本周新增（New）

| 项 | 定义 |
|---|---|
| 公式 | `COUNT(DISTINCT 工单)`，条件：该工单存在 `CREATE` 事件且 `occurred_at ∈ [周初, 周末)` |
| 统计对象 | `(source, ticket_id)`；跨来源同号分别计 |
| 不算新增 | `REOPEN` 不算新增；旧周已创建的工单不算新增；周末边界及之后创建的不算（F 进下一周） |
| 边界 | `occurred_at = 周初` 计入本周；`occurred_at = 周末` 不计入（左闭右开） |
| 零值 | 无新增显示 0；不因无数据显示空值 |
| 迟到/版本 | 迟到补录的 `CREATE`（发生时间在旧周）会修订该旧周的新增；重放同批不重复计 |

人工样例（06-01 周）：B、C、D、E → **4**。

### 3.2 期初积压（Opening Backlog）

| 项 | 定义 |
|---|---|
| 公式 | 满足以下条件的工单数：创建事件 `occurred_at < 周初`，且在所有 `occurred_at < 周初` 的状态事件（`CREATE`/`RESOLVE`/`REOPEN`）中，按发生时间排序后的**最后一条**为 `CREATE` 或 `REOPEN`（即周初状态为 `OPEN`） |
| 等价描述 | 周初时刻处于开放状态的工单（含更早周结转）；已于周初前解决的工单不计 |
| 统计对象 | `(source, ticket_id)`；按时点状态，不是“上周新增未解决”的简化口径 |
| 边界 | 恰在 `周初` 创建/重开的工单：创建不算期初（`< 周初` 不成立），算本周新增；恰在周初前一刻开放的算期初 |
| 迟到/版本 | 迟到事件若发生在周初之前（如旧周 `RESOLVE`/`REOPEN`），会改变期初；迟到事件发生在周内会改变期末与守恒；全量重算保证一致 |
| 零值 | 无期初显示 0 |

人工样例（06-01 周）：A（05-31 22:00 创建，周初仍开放）→ **1**。

### 3.3 解决次数（Resolve Count）

| 项 | 定义 |
|---|---|
| 公式 | `COUNT(*)` of `RESOLVE` 事件，条件：`occurred_at ∈ [周初, 周末)` 且事件合法（`OPEN → RESOLVED`） |
| 统计对象 | **事件次数**，不是工单数：同一工单在一周内“解决→重开→再解决”计 2 次 |
| 图例/标签 | 必须注明“次数/事件”，避免被误解为“解决工单数” |
| 边界 | 周一 00:00 的 `RESOLVE` 计入本周；下周一 00:00 不计入；仅解决不代表有首响 |
| 迟到/版本 | 旧周内发生、后补录的 `RESOLVE` 计入旧周的解决次数并影响守恒/期末 |

人工样例（06-01 周）：B 06-01 02:00 解决、C 06-02 12:00 解决 → **2**。

### 3.4 重开次数（Reopen Count）

| 项 | 定义 |
|---|---|
| 公式 | `COUNT(*)` of `REOPEN` 事件，条件：`occurred_at ∈ [周初, 周末)` 且事件合法（`RESOLVED → OPEN`） |
| 统计对象 | **事件次数**；同一工单可多次重开 |
| 边界 | 重开不重置首响；跨周重开（上周解决、本周重开）计入本周重开次数，并使该工单进入本周期末开放 |
| 迟到/版本 | 迟到 `REOPEN` 按发生时间归周并重算 |

人工样例（06-01 周）：C 06-03 09:00 重开 → **1**。

### 3.5 期末积压（Ending Backlog）

| 项 | 定义 |
|---|---|
| 公式 | 满足以下条件的工单数：创建事件 `occurred_at < 周末`，且在所有 `occurred_at < 周末` 的状态事件中，按发生时间排序后的**最后一条**为 `CREATE` 或 `REOPEN`（即周末状态为 `OPEN`） |
| 含 | 上周结转仍开放的工单（A）；本周新建且未解决的工单；本周重开且未再解决的工单 |
| 不含 | 已解决且未重开的工单（B）；周末边界及之后创建/重开的（F/后续周事件） |
| 守恒 | 必须等于 `期初 + 新增 − 解决 + 重开`（逐站点/团队/全体，见 §6） |
| 迟到/版本 | 旧周补录 `REPLY` 不改变状态与积压（如 D，M04 中积压保持 4）；补录 `RESOLVE`/`REOPEN` 会改变积压 |

人工样例（06-01 周）：A、C、D、E → **4**；`1 + 4 − 2 + 1 = 4`。补录 D 回复后仍为 **4**。

### 3.6 首响达标率（First Response SLA）

#### 3.6.1 定义

| 项 | 定义 |
|---|---|
| 统计对象 | **本周新建**的工单：存在 `CREATE` 且 `occurred_at ∈ [周初, 周末)`；跨来源同号分别计 |
| 首响 `first_response_at` | 该工单最早一条合法 `REPLY` 的 `occurred_at`；以版本事件集为准；`RESOLVE` 不设置首响；`REOPEN` 不重置首响；后续 `REPLY` 不覆盖首响 |
| 到期 `due_at` | `created_at + 60 分钟`（P1）或 `created_at + 240 分钟`（P2），自然时间 |
| 达标 `hit` | `first_response_at IS NOT NULL AND first_response_at <= due_at`（**恰好等于达标**） |
| 已回复 `responded` | `first_response_at IS NOT NULL`（在周快照读取的事件集内，即 `occurred_at < 周末边界`） |
| 已到期 `due_by_end` | `due_at <= period_end`；完整周 `period_end` 即周末边界，到期时刻恰为周末边界视为已到期（`<=`） |
| 分母 `denominator` | 本周新建中 **`responded` 或 `due_by_end`** 的工单数 |
| 分子 `numerator` | 本周新建中 **`hit`** 的工单数 |
| 待定 `pending` | 本周新建中 **`NOT responded AND NOT due_by_end`** 的工单数（单列，**不进分母**） |
| 比率 | `numerator / denominator`，展示为百分比，保留两位小数（1/3 → 33.33%，2/3 → 66.67%） |
| 零分母 | 当 `denominator = 0` 时：**显示“暂无到期样本”**；不得显示 100%，不得显示 0% 或空白冒充结果 |

#### 3.6.2 为什么分母这样取

- 本周新建但**尚未到期且未回复**的工单，SLA 结果尚未产生（可能稍后达标，也可能超时）→ 单列“待定”，不污染达标率。
- 已到期但未回复的工单（含期末仍开放的 D、A 不属于本周新建）→ 已可判定不达标，进入分母、不进分子。
- 已回复的工单 → 无论是否达标，结果已确定，进入分母；达标进分子，超时未达标不进分子。
- 旧周结转工单（如 A）不属于“本周新建”，**不进本周首响达标率分母**（但仍进入本周超时未响应清单）。
- 仅“已解决”不等于“已回复”：没有 `REPLY` 的已解决工单首响为空。实现口径（`v_weekly_summary`）：`is_first_reply_due = is_new AND (first_reply IS NOT NULL OR due_at <= period_end)`；`is_first_reply_pending = is_new AND first_reply IS NULL AND due_at > period_end`，**与工单是否已解决无关**；`is_first_reply_met = is_new AND first_reply <= due_at`。因此“已解决但未回复且未到期”仍计入待定（不进分母），“已解决但未回复且已到期”进分母且不进分子。

#### 3.6.3 人工样例（06-01 周）

| 工单 | 到期 | 首响 | 结果 | 是否分母 | 是否分子 | 待定 |
|---|---|---|---|---|---|---|
| B | 06-01 01:00 | 06-01 01:00 | 恰好达标 | 是 | 是 | 否 |
| C | 06-02 11:00 | 06-02 11:01 | 超时 1 分钟，不达标 | 是 | 否 | 否 |
| D（首批） | 06-04 10:00 | 无 | 已到期未回复 | 是 | 否 | 否 |
| E | 06-08 03:30 | 无 | 未到期 | 否 | 否 | **是** |

- 首批：分子 1（B），分母 3（B,C,D），**1/3 = 33.33%**，待定 1（E），超时未响应 A、D。
- 补录 D 在 `06-04 09:30` 的 `REPLY` 后：D 首响 09:30 ≤ 到期 10:00 → 达标；分子 2（B,D），分母 3（B,C,D 不变），**2/3 = 66.67%**，待定仍 1（E），超时未响应仅 A，积压仍 4。
- 重放补录批次：结果不变，不再次发布（M04）。

### 3.7 待定（Pending）

| 项 | 定义 |
|---|---|
| 公式 | 本周新建中 `first_response_at IS NULL AND due_at > 周末边界` 的工单数 |
| 显示 | 单列 KPI“待定”；不计入达标率分母，不显示 100% |
| 零分母夹具 | 周 `2025-12-01` 只有 2 张 P2 待定工单（按夹具设计）：新增 2、期末开放 2、待定 2、分母 0、超时未响应 0 → 首响显示“暂无到期样本” |
| 边界 | 跨周后首次回复：按“只处理 `occurred_at < 周末边界`”规则，旧周快照保持待定；详见 §5.3 与 §9 |
| 迟到/版本 | 旧周补录的 `REPLY`（发生时间在旧周内、周末前）会把待定转为已回复并按到期判定达标；恰好等于到期仍达标 |

### 3.8 超时未响应（Overdue & Unanswered）

| 项 | 定义 |
|---|---|
| 公式 | 工单集合：`周末状态 = OPEN` **且** 截至周末无任何合法 `REPLY` **且** `due_at <= 周末边界` |
| 含 | **结转工单**（如 A：上周创建、无回复、仍开放且已到期）；本周新建且期末开放、无回复、已到期（如 D 首批） |
| 不含 | 已回复但未解决（如 C、补录后的 D：不在超时未响应清单，但在期末开放工单中继续跟进）；已解决但未回复且已到期的（不满足“期末仍开放”，不进此清单，但在首响分母中计为未达标）；未到期（如 E，属待定） |
| 计数 | KPI“超时未响应数”= 清单行数 |
| 排序 | **优先级**（P1 先于 P2），再按**超时长度**降序（截至周末边界），同值按创建时间升序 / 工单号稳定排序 |
| 超时长度 | `周末边界 − due_at`（小时/天），到期恰在周末边界时为 0；仅用于本清单 |
| 积压龄 | 同一清单可同时展示 `周末边界 − created_at`，按创建时间算龄（与超时长度不同！） |
| 迟到/版本 | 补录旧周 `REPLY`（发生时间在旧周内）可使工单移出清单；补录 `RESOLVE` 也可移出；补录 `REOPEN`/新开放可能移入；重算后清单与计数一致 |

人工样例（06-01 周）：

| 排序 | 工单 | 优先级 | 创建（北京） | 到期 | 首响 | 超时长度（至 06-08 00:00） | 积压龄（至 06-08 00:00） |
|---|---|---|---|---|---|---|---|
| 1 | A | P1 | 05-31 22:00 | 05-31 23:00 | 无 | 7 天 1 小时 = 169h | 6 天 2 小时 = 146h |
| 2 | D（首批） | P1 | 06-04 09:00 | 06-04 10:00 | 无 | 3 天 14 小时 = 86h | 3 天 15 小时 = 87h |

补录 D 回复后：清单仅 **A**（169h）；D 仍开放（积压龄 87h）但已有首响，进入“期末开放工单”跟进解决。

### 3.9 积压龄（Backlog Age）

| 项 | 定义 |
|---|---|
| 公式 | 对期末开放工单：`周末边界 − created_at`，按创建时间计算；展示为天/小时（如 `5天14小时`）或小时数 |
| 适用范围 | 跟进清单的“期末开放工单”“期初结转”“超时未响应清单”；周报趋势只展示期末积压数量，不展示龄 |
| 边界 | 按周末边界（快照时点）冻结，不是“当前时刻”；跨周后看旧版本显示的是旧周末的龄 |
| 注意 | 积压龄 ≠ 超时长度：前者从创建起算，后者从到期起算；A 的积压龄 146h、超时长度 169h |

### 3.10 汇总达标率（Aggregated SLA）

| 项 | 定义 |
|---|---|
| 公式 | `SUM(分子) / SUM(分母)`，基于同一筛选条件（周 + 站点 + 团队）下的总分子、总分母 |
| 禁止 | 禁止对站点/团队/周的比率做简单平均或加权平均后冒充总达标率；禁止把“待定”计入分母 |
| 零分母 | 若筛选后总分母为 0 → “暂无到期样本” |
| 筛选联动 | 站点=`全部`/某站点、团队=`全部`/某团队；筛选同时作用于分子、分母、待定、超时清单及全部趋势/校验表，分子分母与比率必须自洽 |
| 示例说明 | 若两站点分别为 1/1 与 0/1，汇总为 1/2 = 50%，不是 (100%+0%)/2 = 50% 的巧合；若为 1/1 与 0/3，汇总 1/4 = 25%，而非 50% 或 33.33% 的简单平均 |

### 3.11 最近八周趋势（8-Week Trends）

| 项 | 定义 |
|---|---|
| 窗口 | 以所选周为**终点**，向前连续 8 个自然周（含所选周）：`W-7 … W`；每个点是一个完整北京时间周 |
| 新增/积压趋势 | 每周“本周新增”和“期末积压”，两条序列同图（图例清晰区分）；数据取当前发布版本中对应周快照 |
| 达标率趋势 | 每周 `分子/分母`；**按周分别计算比率**（不是八周汇总比率）；零分母的点不显示或标注“暂无到期样本”，不得补 0% 或 100% |
| 筛选 | 站点、团队筛选同样作用于趋势（各周按相同过滤重算）；周筛选只改变趋势终点，不改变“8 周窗口长度” |
| 空周 | 无数据的周：新增/积压为 0（或空点）；达标率无分母 → 不画点/无样本标记；若所选周之前超出已支持周范围，按实际可得的周显示或补 0，以卡片实现为准并在 `dashboard.md` 说明 |
| 迟到/版本 | 迟到事件修订旧周后，新版本趋势中对应周数值更新；旧版本趋势保留 |

### 3.12 版本与数据截至（Data As-Of）

看板必须展示，且与实际查询版本一致：

| 字段 | 含义 | 示例（06-01 周 v2） |
|---|---|---|
| 数据截至（业务） | 周末边界的北京时间 = 周初 + 7 天 | `2026-06-08 00:00（北京时间）` |
| 快照发布时间 | 当前发布版本写入 `published_snapshot` 的时间（回滚时为回滚时刻），展示为北京时间；卡片 V1 取 `v_published_status.published_at_local` | 实际值由导入/回滚运行时产生，阶段 2 回填 |
| 版本号 | `snapshot_version` | 如 `v1` / `v2`（以实际命名与数据为准） |
| 可选补充 | 发布批次/运行号、PUBLISH/ROLLBACK 记录入口 | 见“发布与版本记录”卡片 |

- **旧版可追溯**：`v_snapshot_log`（卡片 F7）列出全部 `PUBLISH`/`ROLLBACK` 记录（动作、目标数据截至、操作者、说明、当前指针）；`rollback.ps1` 把 `published_snapshot` 切回旧版本后，看板与数据截至随之显示旧版本；旧版本原始 `PUBLISH` 时间保留在 `snapshot_log`，`published_at_utc` 更新为回滚时刻。没有独立的历史报表视图，查看旧版需回滚指针（或在 `ops_dw` 用 `q_version_summary` 等运维视图核对）。
- 回滚后看板数字回到旧版本（如 1/3），但 `weekly_ticket` 仍保留 v2；回滚不删事件、不重写 `weekly_ticket`。回滚后再导入新批次会生成新的版本号并记录 `PUBLISH`。

## 4. 边界与特殊样本

### 4.1 金标准周 2026-06-01（A～F）

| 工单 | 事件（北京时间，均 P1 除 E） | 期末状态 | 首响 | 归属/口径 |
|---|---|---|---|---|
| A | 05-31 22:00 CREATE，无回复 | OPEN | 无 | 期初结转；超时未响应（截至 06-08 00:00 为 169.0h）；不进本周首响分母 |
| B | 06-01 00:00 CREATE；01:00 REPLY；02:00 RESOLVE | RESOLVED | 01:00 | 本周新增；恰好达标；解决 1 次 |
| C | 06-02 10:00 CREATE；11:01 REPLY；12:00 RESOLVE；06-03 09:00 REOPEN | OPEN | 11:01 | 本周新增；首响晚 1 分钟不达标；解决 1 次 + 重开 1 次 |
| D | 06-04 09:00 CREATE，无回复（首批） | OPEN | 无 | 本周新增；已到期未回复；超时未响应（86h） |
| E | P2，06-07 23:30 CREATE，无回复 | OPEN | 无 | 本周新增；到期 06-08 03:30 晚于周末 → 待定；不进分母 |
| F | 06-08 00:00 CREATE | 下一周 OPEN | — | 不进 06-01 周任何指标（含新增、期末、待定、超时） |

首批汇总：新增 4、期初 1、解决 2、重开 1、期末 4（A,C,D,E）、首响 1/3=33.33%、待定 1、超时未响应 2（A,D）、守恒 `1+4−2+1=4`。
补录 D（`REPLY` 发生于 06-04 09:30）后：首响 2/3=66.67%、超时未响应 1（A）、待定 1（E）、期末积压 4、其余不变。

### 4.2 边界规则清单

| 场景 | 规则 | 依据/示例 |
|---|---|---|
| 周一 00:00 创建 | 属于本周（左闭） | B 06-01 00:00 计入 |
| 下周一 00:00 创建 | 属于下一周（右开） | F 06-08 00:00 不计入 06-01 周 |
| 首响恰等于到期 | **达标** | B 01:00 ≤ 01:00 |
| 首响超时 1 分钟 | 不达标 | C 11:01 vs 11:00 |
| P2 恰 4 小时 | 达标（240 分钟） | 计划与验收边界样本 |
| P2 超 1 秒 | 不达标 | 计划与验收边界样本 |
| 重开 | 不重置首响；计入重开次数；工单回到开放 | C |
| 仅解决无回复 | 首响仍为空；不因解决自动达标 | 状态机规则 |
| 跨周重开 | 计入重开所在周；该周期末为开放 | 守恒仍成立 |
| 跨来源同号 | 两张独立工单，分别建状态、分别计数 | 事件键 `(source,event_id)`、工单键 `(source,ticket_id)` |
| 到期恰在周末边界 | 已到期（`due_at <= period_end`）：进分母、可进超时未响应清单，超时长度 0（`period_end - due_at = 0`） | `is_first_reply_due` / `is_overdue_unreplied` 均用 `<=` |
| 已解决但未回复且未到期 | 仍计入待定（`is_first_reply_pending = is_new AND first_reply IS NULL AND due_at > period_end`，与是否已解决无关）；不满足超时清单“仍开放”条件；若已到期则进分母且不进分子 | `v_weekly_summary` 实现；见 `edge` 夹具 |

### 4.3 跨周首响与“待定”冻结

- 依据“只处理 `occurred_at < 周末边界` 的事件”：若工单在周日深夜创建、周一才首次回复（发生在下一周），则旧周快照中它保持“无首响”；到期在周末前 → 已到期（不达标）；到期在周末后 → 待定。
- 该旧周快照不会因下一周发生的回复而回写；下一周的快照中，此工单不是“本周新建”，不进入下一周首响分母（但它会出现在下一周的期末开放/解决等周状态中，并出现在跟进清单的明细里）。
- 已定口径：首版按左闭右开的周末边界冻结，**不回写**旧周；若未来业务希望“周一凌晨的及时回复让旧周变达标”，需要把首响判定改为“按到期时刻回溯”并同步修改快照口径与测试。

### 4.4 零分母与空数据

| 场景 | 新增 | 期初 | 解决/重开 | 期末 | 分母 | 待定 | 超时 | 达标率显示 |
|---|---|---|---|---|---|---|---|---|
| `pending` 夹具周 `2025-12-01`（2 张 P2 待定） | 2 | 0 | 0/0 | 2 | **0** | 2 | 0 | **“暂无到期样本”**，不显示 100% |
| 无数据周 | 0 | 0 | 0/0 | 0 | 0 | 0 | 0 | 空态/零值 + “暂无到期样本”；清单显示“暂无记录” |

- 达标率卡：`CASE WHEN 分母 = 0 THEN '暂无到期样本' ELSE 百分比 END`；趋势中零分母周不画点或标注。
- 空态文案由卡片 SQL 输出（K6/S1/T2 零分母输出“暂无到期样本”，T1/T2 无快照周为 NULL；V1 对无快照周显示“（该周无快照）”）；`dashboard.md` 空态一节给出验收入口。
- 不因零分母显示 100%、0%、`-` 或 `NaN` 冒充达标结果。

## 5. 迟到数据与版本

### 5.1 原则

1. **按发生时间归属**：迟到事件进入其所发生周及之后周的重算，不影响与其无关的周。
2. **全量重算**：以“已发布历史 + 本批新增事件”重算**全部受支持周**，先生成候选版本并对账，校验通过后一次性发布；不采用只重算当前周的增量方式，避免迟到事件漏改旧周。
3. **版本保留**：`weekly_ticket` 按 `snapshot_version` 保留旧版本；`published_snapshot` 指向当前版本；`snapshot_log` 记录 `PUBLISH`/`ROLLBACK`（`002_snapshot_log.sql` 迁移）。
4. **幂等**：重复文件/换文件名/同内容重放新增为 0，不重复发布；同键异内容整批拒绝。
5. **坏批次不对外可见**：校验失败或对账失败的批次不切换指针、不写入正式事件/快照；失败在独立事务留痕。

### 5.2 M04 场景（补录 D 的回复）

| 项 | v1（首批） | v2（补录批次） | 变化原因 |
|---|---|---|---|
| 新增 | 4 | 4 | 无新工单 |
| 期初 | 1 | 1 | 无周初前事件变化 |
| 解决/重开 | 2 / 1 | 2 / 1 | 补录的是 REPLY，不产生解决/重开 |
| 期末积压 | 4（A,C,D,E） | 4（A,C,D,E） | REPLY 不改变状态；D 仍开放 |
| 首响达标率 | 1/3 = 33.33% | 2/3 = 66.67% | D 在 06-04 09:30 回复 ≤ 到期 10:00；分母仍 3 |
| 待定 | 1（E） | 1（E） | E 未到期且无回复 |
| 超时未响应 | 2（A,D） | 1（A） | D 已有首响，移出清单 |
| 守恒 | 1+4−2+1=4 | 1+4−2+1=4 | 状态未变 |
| 旧版本 | 保留 | 当前发布（v2） | `published_snapshot` 前移；v1 仍可查/可 rollback |

重放 v2 批次：新增 0、无新版本、结果不变。

**实测（review01）**：golden→v1 后导入 `late` 得 batch 2 `committed`、v2 发布（v1 `superseded`、v2 `published`；PUBLISH 时刻 v1=14:04:15、v2=14:04:29、v3=14:04:31），06-01 达标 1/3→2/3、超时 [A,D]→[A]、F1 仅 `helpdesk:A`、F2 仍 4 行（D 的 `has_reply=是`、`is_overdue_text=否`）；S1 全体 1/4/2/1/4/4/0/是/2/3/66.67%，华南站点/实施三组 0/1=0.00%→1/1=100.00%，华东/一组 1/1、华北/二组 0/1 不变；`weekly_ticket` v1 12 行 + v2 12 行并存；`validate --fixture late` 391/0。重放：矩阵 `duplicate_reimport` 385/0、M03 batch 4/5 与 M07 演练均 duplicate（new 0、before=after、不发布、无新版本）。回滚实跑在 M07 独立实例完成（`rollback 3→2` 08:31:08Z、`2→1` 08:31:27Z，`validate` 438/0，`verify` 343/343 与 352/352，`snapshot_log` #5/#6 ROLLBACK；无回滚后 UI 截图；见 §7.6）。

### 5.3 迟到与边界规则小结

- **旧周发生、后补录**（如 D 的 06-04 回复在第二批才到）：修订旧周快照（新版本）；旧版本保留。
- **新周发生**（如 06-08 或之后发生的回复）：只影响其所在周及之后周的快照；旧周不回溯（§4.3）。
- **迟到事件发生在周初前**：会同时改变期初、期末、守恒与首响/清单（例如旧周的 `RESOLVE` 或 `REOPEN` 晚到）。
- **补录 `RESOLVE`**：降低期末积压、增加解决次数；若该单原本在超时未响应清单，会移出（不再“期末仍开放”）。
- **补录 `REOPEN`**：增加重开次数、增加期末积压（若重开在周末前且之后未再解决）；可能使工单进入超时未响应（若已到期且无首响）或保持期末开放。
- **同键异内容**的“迟到修订”不允许：事件不可覆盖；修订必须以新事件（新 `event_id`）表达，如 D 的 REPLY。

## 6. 守恒（Conservation）

### 6.1 公式

对任意周 `[周初, 周末)`、任意分组 `G`（站点、团队或全体）：

`期末积压(G) = 期初积压(G) + 本周新增(G) − 解决次数(G) + 重开次数(G)`

- `G` 按工单的创建事件属性归类（`site`、`team`）；跨来源同号分别计。
- 全体 = 所有站点/团队之和（逐行相加）；站点/团队分组应能加总回全体（若团队跨站点重名，按 `(site, team)` 或明确口径处理，见 §9）。
- 校验表展示：分组、期初、新增、解决、重开、期末、守恒计算期末（`期初+新增−解决+重开`）、差异（`期末−计算期末`）、是否通过。
- 任何分组差异 ≠ 0 即守恒失败；候选版本校验失败不得发布。

### 6.2 为什么成立（与状态机的关系）

见 [state-machine.md](state-machine.md) §11：`CREATE` 使开放数 +1、`RESOLVE`（仅 OPEN 合法）−1、`REOPEN`（仅 RESOLVED 合法）+1、`REPLY` 不变；周内状态事件全部计入，周末边界外排除，故等式恒成立。任何破坏等式的情况都指向：事件排序/边界错误、非法转换未拒绝、重复计数、版本混用或迁移/视图过滤错误。

### 6.3 示例（06-01 周）

| 分组 | 期初 | 新增 | 解决 | 重开 | 期末 | 计算期末 | 差异 | 通过 |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| 全体 | 1 | 4 | 2 | 1 | 4 | 4 | 0 | 是 |
| 华东站点（实施一组） | 1 | 2 | 1 | 0 | 2 | 2 | 0 | 是 |
| 华南站点（实施三组） | 0 | 1 | 0 | 0 | 1 | 1 | 0 | 是 |
| 华北站点（实施二组） | 0 | 1 | 1 | 1 | 1 | 1 | 0 | 是 |

> 上表为 v3（`big` 快照）下 `2026-06-01` 周 S1 守恒校验表实测 7 行（全体、3 站点、3 团队；团队一组=华东、二组=华北、三组=华南），来自 `evidence/M09/` 06-01 页面逐行核对与 `evidence/M02/validate-big.json`（1171/0）；差异列均为 0、通过列均为“是”。03-04 无快照周 S1 仅 1 行（全体 0 值、通过“是”，见 M09 空态）；`verify-metabase-big.json`（291/291）另覆盖 06-08 与 07-20 等周。

## 7. 对账（Reconciliation）

对账分 6 层，逐层留证；**每一层独立核对，不能只看截图**。

### 7.1 批次与拒绝层（`import_batch` / `raw_event` / `reject_row`）

1. **计数恒等式**：`输入行数 = 新增事件数 + 重复跳过数 + 拒绝行数`（拒绝行中含“无效/冲突行”与“被整批阻断的合法行”；以 `import_batch` 实际字段与语义为准）。
2. **失败也留痕**：坏批次有独立 `batch_id`、失败状态、错误码、起止时间、拒绝行号与原因；原批次不被覆盖。
3. **三类行分开**：无效行、重复行、被阻断的合法行分别计数并在 `reject_row` 中可区分原因；修正后以新批次重试。
4. **同键异内容**：确认整批拒绝且旧事件未变；`raw_event` 可定位冲突键；`ticket_event` 无该批事件。
5. **重复/换文件名**：确认新增 0、无新版本、无 PUBLISH 记录。

### 7.2 事件层（`ticket_event`）

1. `(source, event_id)` 唯一；正式事件数 = 成功批次新增数累计（失败批次不计）。
2. 事件哈希与规范化字段一致；同键同内容不重复；跨来源同号各自独立。
3. 每个事件可追溯到批次与原始行（`batch_id`、行号）；正式事件中无被拒绝/冲突行。
4. 关键索引存在：`(source, event_id)` 唯一索引、`(source, ticket_id, occurred_at, event_id)` 查询索引（以迁移为准）。

### 7.3 周快照层（`weekly_ticket`）

1. 每个 `(snapshot_version, week, source, ticket_id)` 唯一；`snapshot_version` 只在成功发布/候选生成时产生。
2. 逐周逐分组执行守恒校验（§6）；差异为 0。
3. 独立重算：从 `ticket_event` 按发生时间重放 A～F 与边界样本，核对新增/期初/解决/重开/期末/首响/待定/超时/清单逐项与人工答案一致（不得复用被测聚合函数；独立脚本或手算）。
4. 版本差异：v1 vs v2 仅预期字段变化（D 的首响、达标、清单）；积压/新增/解决/重开/待定不变；无未预期周变化。
5. 历史版本仍在：`weekly_ticket` 中旧版本行数完整，未被覆盖。

### 7.4 视图与卡片层（`ops_report` 视图 / `sql/cards`）

1. 视图只暴露 `ops_report` 指定视图；`bi_reader` 可查视图、不可查 `ops_dw` 底表、不可写。
2. 卡片结果与快照层对账：逐指标 `COUNT/SUM` 与 `weekly_ticket` 重算一致；KPI 与清单行数一致（如超时未响应数 = 清单行数）。
3. 筛选不变量：
   - 周归一化：选择同一周的任意一天（周一/周三/周日）结果相同；
   - 站点=`全部` 等于各站点合并（全体）；站点=某站点与全体自洽；
   - 团队=`全部` 等于各团队合并；站点+团队组合结果与对应明细行数一致；
   - 汇总达标率 = 总分子/总分母，与分组分子分母加总一致。
4. 空态：零分母周显示“暂无到期样本”；无数据周显示空态/0；不出现 100%。
5. 明细可追溯：从周报数字能追到 `weekly_ticket`、`v_followup_list`、`v_weekly_new_list`、`v_event_detail`、`v_opening_list`、`v_snapshot_log`，且工单、批次、版本可定位（卡片 F1–F7 与 K/S 卡同源同筛选）；行数对账见 §10.5。

### 7.5 版本指针与发布记录层（`published_snapshot` / `snapshot_log`）

1. `published_snapshot` 指向的版本存在且其周快照完整；看板视图按该版本过滤。
2. `snapshot_log`（`v_snapshot_log`）中 PUBLISH/ROLLBACK 顺序与指针一致：每次 PUBLISH 对应一个版本；回滚后最新记录为 ROLLBACK，指针指向旧版本。补充核对 `snapshot_version` 状态/计数与 `import_batch`（成功/重复/拒绝）一致。
3. 失败/中断：`import_batch` 状态、指针、日志三者一致；未切换前不出现 PUBLISH；重跑只发布一次。
4. 备份/恢复后：版本、指针、日志均随三库恢复；恢复演练对比一致。

### 7.6 端到端证据清单（阶段 2 收尾已回填）

| 验收项 | 对账动作 | 证据 | 状态 |
|---|---|---|---|
| M02 golden | 导入计数、SQL 查询、两张看板、人工 A～F 复算一致 | `evidence/M02/import-*.json`、`validate-golden|late|big.json`（374/391/1171，0 失败）、`verify-metabase-big.json`（291/291） | 已回填（`REVIEW.md` 登记） |
| M03 重复/冲突 | 重复/换名 0 新增；冲突整批拒绝；旧版本稳定 | `evidence/M02/import-*.json`（batch 4–5 duplicate 11/11）；`evidence/M03/m03-{duplicate,conflict,renamed}-*.json` 与 `m03-m06.json`（batch 6 conflict：in3/new0/rej2/blk1、0 行入库、指针 v3；batch 7 bad_mixed：in18/rej9/blk9、0 行入库）；`evidence/M07/` 同口径复用（batch 6 duplicate、batch 7 conflict、batch 8 duplicate） | 已回填（退出码口径已核定：业务拒绝 0、运行/参数错误 1、注入中断 3） |
| M04 补录/重放 | v1/v2 对比、达标率 1/3→2/3、清单仅 A、积压 4、重放不再发布 | v1/v2/v3 发布时间（14:04:15 / 14:04:29 / 14:04:31）见 `evidence/M02/import-*.json`；v1 33.33%→v2 66.67%、清单 D→A、超时 [A,D]→[A]、F2 仍 4 行、S1 全体/站点/团队见 `evidence/M02/` 与 `docs/dashboard.md` §5；`validate --fixture late` 391/0；重放 duplicate 见 `duplicate_reimport` 385/0、M03 batch 4/5、M07 演练（`new 0`、不发布、无新版本）；M09 中 v3 的 06-01 画面显示 2/3 与仅 A；**回滚实跑由 M07 覆盖**（`rollback 3→2` 08:31:08Z、`2→1` 08:31:27Z，`validate` 438/0，`verify` 343/343 与 352/352，`snapshot_log` #5/#6 ROLLBACK、#7 `PUBLISH 1→4` v4；无回滚后 UI 截图） | 已回填（回滚实跑在 M07 验证） |
| M05 零分母/边界 | pending 周“暂无到期样本”、无数据周空态、F 不进本周 | 13 组矩阵 13/13、0 失败（`evidence/qa/fixture-matrix.json`）：`pending_only` 144/0、`pending` 144/0、`boundary` 254/0、`custom_week` 259/0、`edge` 261/0 等；`pending_only`/`pending` 的 `2025-12-01` 周 新增 2/待定 2/超时 0/达标 0/0“暂无到期样本”；`edge` 09-07 达标 3/5=60.00%；`boundary`/`custom_week`/`edge`/`big` 部分周边界与 F 归 06-08 周；零分母 K6 与 S1 达标率列均显示“暂无到期样本”（07-20 全体/站点/团队行已实测）；`evidence/M09/` 有 07-20 零分母与 2026-03-04 无快照空态两视口截图；B10 无匹配筛选见 `evidence/M05/m05-b10-filter-empty.json`（两场景 20 卡 `completed` 无 error、K6 暂无到期样本、S1 1 行、T1/T2 各 8 行、F7 3 行）；`pending` 周无专项截图，由矩阵 `pending_only`/`pending` 与 M09 的 07-20/03-04 覆盖 | 已回填（`pending` 周以矩阵与界面替代覆盖） |
| M06 坏批次 | 拒绝行号/原因、合法行未发布 | `evidence/M06/m06-bad-mixed-rejected.json`（batch 7：`bad_mixed` input 18/new 0/rej 9/blk 9、0 行入库、指针保持 v3、row_no 为物理 CSV 行含 r0 `BATCH_REJECTED`、耗时 441 ms）；`evidence/M03/m03-m06.json` | 已回填（退出码：业务拒绝 0、运行/参数错误 1、注入中断 3） |
| M07 中断/回滚 | 用户见旧版、重跑仅发布一次；回滚链 3→2→1、v4 | `evidence/M07/` 68 文件：`m07-summary.json`（1187/1187、0 失败、0 warning、610.31 s、exit 0）、`m07-hold-observation.json`（崩溃期间旧指针 v2 可见、无 v3 行）、`m07-interrupt-started.json`/`m07-interrupt-before-commit.json`、`m07-rollback*.json`、`m07-snapshot-log.json`（6 行：PUBLISH ×4、ROLLBACK ×2，#3 为空号）、`m07-validate-*.json`（8 次 0 失败）、`m07-verify-*.json`（352/343/291/352/343）、`m07-extra-v4.json`（v4=29827 events/10508 tickets/9 周、06-08 new 1760/rate 57.39%）；`evidence/M07/rollback_extra.csv` | 已回填（回滚后无 UI 截图，由 validate/verify/API 断言覆盖） |
| M10 恢复 | 行数/聚合/权限/看板一致、恢复耗时 | 性能基线 `evidence/M10/perf.md|json`；备份 `evidence/M10/backup-20261228T072342Z.json`（`backup_id=20261228T072342Z`、6.17 s、三库 dump 27,111,209/37,642/5,496,804 B、manifest 29,893 B、14 文件校验、7 账号 grants、密钥 sha256 `a941aca0…`）；恢复 `restore01` 实测 `total_seconds=120.92`、291/291、`validate` 1171/0、`verify_permissions` 107/0、`--access-only` 110/110、恢复后精简浏览器 289/289（22 图）见 `evidence/restore-restore01.json`、`evidence/M10/restore-restore01*.json`/`restore-ui/`；详见 `docs/runbook.md` §8.2.1 | 已回填（`restore01` 已于 2026-12-28 07:31:42Z 清理） |

> **阶段 2 收尾**：离线测试（109 项，约 9–11 s，最近一次 9.268 s）、夹具矩阵（13 组 0 失败）、M09 终轮浏览器验收（`review01`，两视口 640/640、48 图）、M10 备份/恢复演练、M04/M05 实测、M07 独立实例演练（1187/1187）与 B10 均已回填；M01–M10 验收结论由 lead 在 `REVIEW.md` 登记（全部 PASS），独立验收由验收人另行复现。夹具矩阵输出位于 `evidence/qa/fixture-matrix.json`（由 `src/qa_fixture_matrix.py` 生成）；`evidence/INDEX.json` 2026-12-28T08:56:02Z 版收录 124 个文件（PNG 截图不列入）。

## 8. 首响/待定/超时清单的计算流程（逻辑步骤）

1. 取当前发布版本的周 `W`（`week_start = 归一化周一 北京时间`；`week_start_utc`、`week_end_utc`）。
2. 取“本周新建”集合：`CREATE` 事件 `occurred_at ∈ [week_start_utc, week_end_utc)`；同时记录 `created_at`、`due_at`、`site`、`team`、`priority`。
3. 取每张“本周新建”工单截至周末的首响：`MIN(REPLY.occurred_at)`，仅 `REPLY.occurred_at < week_end_utc`。
4. 分类：`responded`、`hit`（`first_response_at <= due_at`）、`due_by_end`（`due_at <= week_end_utc`）、`pending`（`NOT responded AND NOT due_by_end`）、分母 = `responded OR due_by_end`。
5. 计算期末状态：每张工单在 `occurred_at < week_end_utc` 的状态事件（`CREATE/RESOLVE/REOPEN`）按时间排序取最后一条；开放 iff 最后一条为 `CREATE` 或 `REOPEN`（或仅 `CREATE` 无后续状态事件）。
6. 超时未响应：`期末开放 AND NOT responded AND due_at <= week_end_utc`；计算 `overdue_seconds = TIMESTAMPDIFF(SECOND, due_at, week_end_utc)`、`backlog_seconds = TIMESTAMPDIFF(SECOND, created_at, week_end_utc)`；按优先级、超时长度降序排序。
7. 守恒：对所有工单（含结转）按分组统计期初、新增、解决、重开、期末；输出校验表。
8. 汇总：KPI 与清单共用同一套过滤（周/站点/团队）和同一版本，保证数字与清单一致。

## 9. 已定口径与回填说明

1. **到期恰在周末边界**：已定 `due_at <= period_end` 为已到期（完整周 `period_end` 即周末边界），计入分母/超时清单，超时长度 0；`<=` 同时用于 `is_first_reply_due`、`is_first_reply_met`（`first_reply <= due_at`）与 `is_overdue_unreplied`。
2. **已解决但未回复且未到期**：实现计入待定（`is_first_reply_pending = is_new AND first_reply IS NULL AND due_at > period_end`，与是否已解决无关）；已到期则进分母且不进分子。
3. **跨周后才发生的首次回复**：按“只处理 `occurred_at < 周末边界`”冻结旧周（到达周末时无首响则保持待定/已到期/不达标）；只有 `occurred_at` 仍在旧周内的迟到回复（如 `late` 的 D 06-04 09:30）才会在新版本中重算旧周。
4. **团队分组**：`v_weekly_summary` 按 `(week, site, team)` 分组；S1 校验表在筛选后分别按全体、`site`、`team` 聚合再校验，不按 `(site, team)` 交叉拆行。跨站点同名团队在 S1 的“团队”行会合并（按 `team_code/team_name` 分组）；当前维表 `team1/team2/team3` 全局唯一。
5. **“期初积压”定义**：固定为周初仍开放的全部工单（含更早结转），不是“上周新增未解决”；与 `open_at_start` 一致。
6. **SQL/字段名与文件路径**：已在 §10 对齐实际 `sql/views`、`sql/cards`、`sql/quality`；后续若实现变更须同步修订本文件。
7. **八周趋势窗口**：T1/T2 用 `WITH RECURSIVE` 生成以所选周为终点的连续 8 个自然周（含所选周）；无快照周 T1 输出 NULL（不画 0），T2 零分母/无快照输出 NULL。
8. **回填状态**：离线测试（109 项，约 9–11 s，最近一次 9.268 s）、夹具矩阵、对账、M10 性能基线与备份/恢复演练、M09 双视口浏览器验收、M04 补录/重放、M05 零分母/边界（含 B10）与 M07 演练/回滚链已在阶段 2 收尾回填（见 §7.6 与 `docs/uat.md` §4、§5）；`M01–M10` 结论由 lead 在 `REVIEW.md` 登记（全部 PASS），`restore01`、`review01`、`m07` 均已停止，无独立 UI 截图的三项由等价证据覆盖（§7.6 注）。

## 10. SQL 对应与查询思路（按已落地 SQL 对齐）

> **已落地 SQL**：
> - `sql/migrations/001_schema.sql`：`ops_dw` 表（`dim_site`、`dim_team`、`import_batch`、`raw_event`、`reject_row`、`ticket_event`、`snapshot_version`、`published_snapshot`、`weekly_period`、`weekly_ticket`、`schema_migration`）；`002_snapshot_log.sql`：`snapshot_log`；三库统一排序规则 `utf8mb4_unicode_ci`。
> - `sql/views/001_report_views.sql` + `sql/views/002_followup_views.sql`：`ops_report` 的 10 个视图（`v_published_status`、`v_week_dim`、`v_weekly_summary`、`v_followup_list`、`v_pending_list`、`v_ticket_timeline`、`v_event_detail`、`v_weekly_new_list`、`v_opening_list`、`v_snapshot_log`），`DEFINER=ops_view_owner@127.0.0.1`、`SQL SECURITY DEFINER`，均按当前发布指针过滤；`v_ticket_timeline`/`v_event_detail` 按“批次所属 `snapshot_version` ≤ 当前指针 且 `occurred_at_utc` ≤ 当前数据截至”做版本成员过滤。
> - `sql/quality/001_quality_views.sql`：`ops_dw` 质量/对账视图（`q_conservation`、`q_version_summary`、`q_batch_summary`、`q_rate_totals`、`q_ticket_meta`），`DEFINER=ops_migrate@127.0.0.1`，覆盖**所有版本**，**不授予 `bi_reader`**。
> - `sql/cards/*.sql`：20 张卡片 SQL（`K1`–`K8`、`T1`、`T2`、`S1`、`V1`、`F0`–`F7`），与 `config/cards.json` 一一对应；由 `scripts/setup-metabase.ps1` 经 Metabase API 写入“运营验收”集合/两张看板。
> 时间参数约定：周筛选传入任意一天（北京时间 `YYYY-MM-DD`）或空/`latest`（最近周期），统一归一化为北京时间周一；站点/团队筛选为 `全部` 或站点名/团队名（SQL 同时兼容编码匹配），通过 Metabase 模板参数/字段筛选映射注入，**不得拼接字符串**。

### 10.1 指标 → 已落地来源 → 卡片映射

| 指标/产物 | 来源视图/表 | 口径/字段与查询思路 | 卡片（`sql/cards`） | 备注 |
|---|---|---|---|---|
| 本周新增/期初/解决/重开/期末/待定/超时数 | `ops_report.v_weekly_summary`（基于 `weekly_ticket` + `v_week_dim` + 维表 + 当前发布指针） | 按 `week_start`/筛选条件 `SUM`：`new_tickets`、`open_at_start`、`resolved_count`、`reopened_count`、`open_at_end`、`first_reply_pending`、`overdue_unreplied`；**无“全体”行**，卡片需再聚合 | `K1`–`K8`（主管周报 8 张标量卡） | 计数是“次数/工单数”混合，见 §3；筛选字段用 `site_name`/`team_name`（或 `site_code`/`team_code`） |
| 首响达标率及分子/分母 | `ops_report.v_weekly_summary` | 同一筛选下 `SUM(first_reply_met)`、`SUM(first_reply_due)`，达标率按 `SUM(met)/SUM(due)` 重算（**不能对 `first_reply_rate_pct` 求平均**）；视图在 `due=0` 时 `first_reply_rate_pct=NULL`，卡片输出 `CONCAT(met,'/',due,' = ',FORMAT(rate,2),'%')`，`due=0` 时输出“暂无到期样本” | `K6`（主管周报标量卡） | 不要直接取分组行的 `first_reply_rate_pct` 求平均；零分母由 SQL `CASE` 输出固定文案 |
| 最近八周新增/积压趋势 | `v_week_dim` + `v_weekly_summary` | `WITH RECURSIVE` 生成以所选周为终点的连续 8 周（含所选周）LEFT JOIN；按周 `SUM(new_tickets)`、`SUM(open_at_end)`；无快照周为 NULL（不画 0） | `T1`（line） | 周只决定终点；站点/团队过滤在各周内生效 |
| 最近八周达标率趋势 | `v_week_dim` + `v_weekly_summary` | 每周独立 `ROUND(SUM(met)*100.0/NULLIF(SUM(due),0),2)`；分母 0 或无快照 → NULL（T2 零分母/无快照不画点）；不得跨周合并比率 | `T2`（line） | 完整 8 周，无快照周左连接为 NULL |
| 站点/团队守恒校验表 | `v_weekly_summary`（当前发布版；`ops_dw.q_conservation` 仅运维对账，不授 `bi_reader`） | 筛选后按全体、`site`、`team` 三种分组分别聚合五项 + 计算期末 + 差异 + 是否通过 + 达标分子/分母/达标率（零分母显示“暂无到期样本”）；全体行=所有分组求和 | `S1`（table，全体/站点/团队行） | 不能对分组率求平均；`q_conservation` 仅按站点，不用于看板 |
| 版本与数据截至 | `v_published_status`（当前指针）+ `v_week_dim`（所选周） | `snapshot_version`、`published_at_local`、`data_cutoff_local/text`、`latest_period_end_local`；所选周的“数据截至”取 `v_week_dim.period_end_local`（完整周=周末北京时间），发布时刻取当前 `published_at_local`；无快照周 `v_week_dim` 无行，`LEFT JOIN` 后数据周显示“（该周无快照）”、数据截至 `—` | `V1`（table；两张看板均有） | 回滚后 `published_at_local` 为回滚时刻、版本号为指针目标；旧版原始 PUBLISH 时刻见 F7 |
| 清单摘要 | `v_weekly_summary`（同筛选聚合） | `SUM(open_at_end)`、`SUM(overdue_unreplied)`、`SUM(new_tickets)`、`SUM(first_reply_pending)`、`SUM(open_at_start)`、`SUM(resolved_count)`、`SUM(reopened_count)` | `F0`（跟进清单 table；逐行指标/数值） | 与 KPI 同源同筛选，天然一致 |
| 超时未响应清单 | `ops_report.v_followup_list` | `WHERE is_overdue_unreplied=1`，按周/站点/团队筛选；列含 `ticket_code`、`site_name`、`team_name`、`priority`、`created_local`、`due_local`、`backlog_age_text`、`overdue_text`、`has_reply_text`、`last_status_text`；排序见 §3.8（`priority` 升序、`overdue_minutes` 降序、`created_at_utc`、`ticket_code`） | `F1`（跟进清单 table） | 视图已限定 `open_at_end=1`；行数应等于 `K8`/`F0` 的超时未响应数 |
| 期末开放工单 | `ops_report.v_followup_list` | 全表（视图已 `WHERE open_at_end=1`）；含首响、积压龄、是否超时未响应、是否待定 | `F2`（跟进清单 table） | 工单行数应等于 `K5`（期末积压） |
| 本周新增 | `ops_report.v_weekly_new_list`（`is_new=1`） | 本周 `CREATE` 的工单（含周内已解决、已重开）；列含工单、站点/团队、优先级、创建时间、首响结果（达标/不达标/待定） | `F3`（跟进清单 table） | 行数应等于 `K1`（新增） |
| 本周解决/重开明细 | `ops_report.v_event_detail`（`v_ticket_timeline` 的版本化版本视图） | 周内 `RESOLVE`/`REOPEN` 事件逐条列出（不合并）：工单、站点/团队、优先级、事件类型、发生时间、事件编号、引入版本；按 `occurred_at_utc` 排序 | `F4`（跟进清单 table） | 过滤 `event_type IN ('RESOLVE','REOPEN')`；解决行数=`K3`、重开行数=`K4`；事件明细按版本成员过滤，回滚后新版本批次事件不可见 |
| 期初结转 | `ops_report.v_opening_list`（`open_at_start=1`） | 周初已开放的工单（含更早结转），含期初积压龄等信息 | `F5`（跟进清单 table） | 行数应等于 `K2`（期初积压） |
| 待定清单 | `ops_report.v_pending_list`（`is_first_reply_pending=1`） | 本周新建、无首响且 `due_at > period_end` 的工单（与是否已解决无关），含距到期剩余时间 | `F6`（跟进清单 table） | 行数应等于 `K7`（待定） |
| 发布与版本记录 | `ops_report.v_snapshot_log`（`snapshot_log` JOIN `snapshot_version`/`import_batch`） | `PUBLISH`/`ROLLBACK` 指针变化审计：时间（北京时间）、动作文本（如 `PUBLISH v1 -> v2`）、目标数据截至、夹具、操作者、说明、是否当前指针；最新在上；不随周/站点/团队筛选变化 | `F7`（跟进清单 table；主看板不重复放） | 回滚记录 `ROLLBACK`、目标版本与理由可查；`snapshot_log` 不由视图删除 |
| 旧版可追溯/历史版本 | `ops_report` 10 视图均按当前指针；`snapshot_log` 保留 PUBLISH/ROLLBACK 历史；`ops_dw.q_*` 覆盖所有版本但**不授 `bi_reader`** | 看板侧经 `rollback.ps1` 把指针切回旧版后，全部视图/卡片显示旧版；运维侧用 `ops_migrate` 查 `ops_dw.q_version_summary`/`weekly_ticket` 对账。没有带版本参数的报表历史视图 | 看板/验收（`F7` + `rollback.ps1`） | 旧版对比需回滚或运维查询；回滚不删事件/不重写快照 |
| 数据源与权限 | `ops_report` 视图；`bi_reader` 仅对 10 个视图逐个 `GRANT SELECT`；视图 `DEFINER=ops_view_owner@127.0.0.1` | `SHOW GRANTS` + 实际查询验证（`scripts/verify-permissions.ps1`）；`bi_reader` 不直接访问 `ops_dw`；`ops_view_owner` 仅 `ops_dw` 底表 `SELECT` | 数据源连接（Metabase 数据源用 `bi_reader`） | 以 `src/db.py`/迁移授权脚本为准 |

### 10.2 周归一化（示意 SQL）

```sql
-- {{week}}：筛选器传入的任意一天（北京时间日期字符串，如 '2026-06-03'）
-- 先归一化为北京时间周一日期，再换算为 UTC DATETIME，避免时区表依赖
SET @week_start_bj := DATE_SUB(
  STR_TO_DATE('{{week}}', '%Y-%m-%d'),
  INTERVAL WEEKDAY(STR_TO_DATE('{{week}}', '%Y-%m-%d')) DAY
);
SET @week_start_utc := CONVERT_TZ(CONCAT(@week_start_bj, ' 00:00:00'), '+08:00', '+00:00');
SET @week_end_utc := DATE_ADD(@week_start_utc, INTERVAL 7 DAY);
```

要点：

- `WEEKDAY()` 周一=0，故 `日期 - WEEKDAY(日期)` 得到周一；对任意一天幂等。
- 使用显式 `+08:00`/`+00:00` 偏移，不依赖 MySQL 时区表加载；数据库存 UTC。
- 卡片 SQL 中参数语法以 Metabase 实际变量/字段筛选为准（`{{week}}` 仅示意）；**不拼接字符串**，参数化传递。
- **已落地**：`v_week_dim` 提供 `week_start`、`week_label`、`week_start_utc`、`week_end_utc`、`period_end_utc/local`、`is_complete`、`is_latest`；卡片可先用 `STR_TO_DATE('{{week}}','%Y-%m-%d')` 归一化为周一，再与 `week_start` 等值匹配（而不是在每张卡片里手算 UTC 边界）。

### 10.3 状态与首响重算（示意 SQL）

```sql
-- 周末状态：状态事件（CREATE/RESOLVE/REOPEN）按 occurred_at 取最后一条
WITH last_state AS (
  SELECT source, ticket_id, event_type, occurred_at,
         ROW_NUMBER() OVER (PARTITION BY source, ticket_id
                            ORDER BY occurred_at DESC, event_id DESC) AS rn
  FROM ticket_event
  WHERE event_type IN ('CREATE', 'RESOLVE', 'REOPEN')
    AND occurred_at < @week_end_utc
),
first_reply AS (
  SELECT source, ticket_id, MIN(occurred_at) AS first_response_at
  FROM ticket_event
  WHERE event_type = 'REPLY' AND occurred_at < @week_end_utc
  GROUP BY source, ticket_id
),
tickets AS (
  SELECT c.source, c.ticket_id, c.site, c.team, c.priority,
         c.created_at,
         DATE_ADD(c.created_at, INTERVAL CASE c.priority WHEN 'P1' THEN 60 ELSE 240 END MINUTE) AS due_at,
         r.first_response_at,
         CASE WHEN s.event_type IN ('CREATE', 'REOPEN') THEN 'OPEN' ELSE 'RESOLVED' END AS end_state
  FROM (
    SELECT source, ticket_id, site, team, priority,
           MIN(CASE WHEN event_type = 'CREATE' THEN occurred_at END) AS created_at
    FROM ticket_event
    WHERE occurred_at < @week_end_utc
    GROUP BY source, ticket_id, site, team, priority
  ) c
  LEFT JOIN first_reply r ON r.source = c.source AND r.ticket_id = c.ticket_id
  LEFT JOIN last_state s ON s.source = c.source AND s.ticket_id = c.ticket_id AND s.rn = 1
)
SELECT *,
       CASE WHEN created_at >= @week_start_utc AND created_at < @week_end_utc THEN 1 ELSE 0 END AS is_new,
       CASE WHEN end_state = 'OPEN' THEN 1 ELSE 0 END AS is_open_at_end,
       CASE WHEN first_response_at IS NOT NULL AND first_response_at <= due_at THEN 1 ELSE 0 END AS sla_hit,
       CASE WHEN first_response_at IS NOT NULL OR due_at <= @week_end_utc THEN 1 ELSE 0 END AS in_sla_denominator,
       CASE WHEN first_response_at IS NULL AND due_at > @week_end_utc THEN 1 ELSE 0 END AS is_pending,
       CASE WHEN end_state = 'OPEN' AND first_response_at IS NULL AND due_at <= @week_end_utc
            THEN 1 ELSE 0 END AS is_overdue_unanswered
FROM tickets;
```

说明：

- 示意查询用 `tickets` 由事件重算；**已落地实现优先读取 `weekly_ticket`**（报表经 `ops_report.v_weekly_summary`、`v_followup_list`），以保证版本一致性与性能。无论走哪条路径，**语义必须等价**，并由对账测试比对。
- `weekly_ticket` 已落地字段：`created_at_utc`、`due_at_utc`、`first_reply_at_utc`、`last_status_at_end`（`open`/`resolved`）、`is_new`、`is_reopened`、`open_at_start`、`open_at_end`、`is_overdue_unreplied`、`is_first_reply_met`、`is_first_reply_due`、`is_first_reply_pending`、`resolve_count_in_week`、`reopen_count_in_week`、`backlog_age_minutes`；卡片/视图只用这些字段，避免重复推导分歧。
