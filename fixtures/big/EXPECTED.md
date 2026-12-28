# Big 规模夹具：8 个完整周 + 10,500 个随机 ticket key + golden/late 内嵌 + 手工边界单

> 夹具 `big`（kind = `clean`）的预期答案 · 可读版。机器可读版：同目录 `expected.json`；元数据与自检：同目录 `manifest.json`。
> 自动生成（`src/generate.py` v1.0.0；generated_at = 2026-12-28T00:00:00+08:00 为固定值；纯 Python 标准库，不 import 被测聚合代码）；请勿手改，口径变更请改生成器后重新生成。

## 1. 夹具与文件

| 项目 | 值 |
| --- | --- |
| 夹具 | `big`（kind = clean；预期导入结果 = `committed`） |
| 说明 | Big 规模夹具：8 个完整周 + 10,500 个随机 ticket key + golden/late 内嵌 + 手工边界单 |
| CSV 文件 | `fixtures/big/events.csv`（UTF-8 无 BOM、LF、逗号分隔、固定 9 列表头） |
| CSV 行数 | 物理数据行 29826；独立解析成功 29826 行 |
| CSV SHA-256 / 字节 | `aeed786331eee348b36137827689d1fca8dfb36650239ae4d3cc7c02296d2859` / 3767078 |
| 物化周 | 9 周：2026-05-25, 2026-06-01, 2026-06-08, 2026-06-15, 2026-06-22, 2026-06-29, 2026-07-06, 2026-07-13, 2026-07-20（完整 8、部分 1） |
| 完整周 / 部分周 | [2026-05-25, 2026-06-01, 2026-06-08, 2026-06-15, 2026-06-22, 2026-06-29, 2026-07-06, 2026-07-13] / [2026-07-20] |
| data_cutoff | 2026-07-20T00:00:00+08:00（= MAX(occurred_at) 换算到 +08:00） |
| 标签风格（label_style） | `source`（source:ticket_id） |
| seed | 20260601（big 的随机工单/跨来源对/跨周重开/P2 边界样本由 seed 决定；默认 seed=20260601，重复生成字节一致。） |
| applies_to | [big] |
| computed_by | large-scale reference answers computed by the independent reference_weeks engine in src/generate.py (cutoff / partial-week / first-response / pending / overdue rules reimplemented from the plan; does not import src/load.py, src/timeutil.py or sql/views); weeks 2026-05-25 and 2026-06-01 are additionally hand-checked against fixtures/golden and fixtures/late inside self_check |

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
| 2026-05-25 | 完整 | 2026-06-01T00:00:00+08:00 | 0 | 1 | 0 | 0 | 1 | 0/1 = 0.00% | 0 | [] | 1 | [helpdesk:A] | OK |
| 2026-06-01 | 完整 | 2026-06-08T00:00:00+08:00 | 1 | 4 | 2 | 1 | 4 | 2/3 = 66.67% | 1 | [helpdesk:E] | 1 | [helpdesk:A] | OK |
| 2026-06-08 | 完整 | 2026-06-15T00:00:00+08:00 | 4 | 1759 | 1059 | 0 | 704 | 1006/1752 = 57.42% | 7 | [email:T-00282, email:T-08926, email:T-09189, portal:T-00263, portal:T-00267, portal:T-08757, portal:T-09073] | 251 | [helpdesk:A, helpdesk:F, helpdesk:T-04192, portal:T-06995, portal:T-03393, helpdesk:T-05950, email:T-07136, portal:T-06735, … 共 251 项（余见 expected.json）] | OK |
| 2026-06-15 | 完整 | 2026-06-22T00:00:00+08:00 | 704 | 1717 | 1047 | 12 | 1386 | 975/1709 = 57.05% | 8 | [email:T-00265, email:T-00277, email:T-00281, email:T-03060, helpdesk:T-00276, helpdesk:T-03689, portal:T-00273, portal:T-00403] | 491 | [helpdesk:A, helpdesk:F, helpdesk:T-04192, portal:T-06995, portal:T-03393, helpdesk:T-05950, email:T-07136, portal:T-06735, … 共 491 项（余见 expected.json）] | OK |
| 2026-06-22 | 完整 | 2026-06-29T00:00:00+08:00 | 1386 | 1737 | 1069 | 33 | 2087 | 1022/1728 = 59.14% | 9 | [helpdesk:T-00272, helpdesk:T-00274, helpdesk:T-00275, helpdesk:T-02238, helpdesk:T-07131, portal:T-00260, portal:T-00261, portal:T-00264, … 共 9 项（余见 expected.json）] | 754 | [helpdesk:A, helpdesk:F, helpdesk:T-04192, portal:T-06995, portal:T-03393, helpdesk:T-05950, email:T-07136, portal:T-06735, … 共 754 项（余见 expected.json）] | OK |
| 2026-06-29 | 完整 | 2026-07-06T00:00:00+08:00 | 2087 | 1754 | 1102 | 25 | 2764 | 1056/1751 = 60.31% | 3 | [email:T-00279, helpdesk:T-00269, helpdesk:T-00278] | 973 | [helpdesk:A, helpdesk:F, helpdesk:T-04192, portal:T-06995, portal:T-03393, helpdesk:T-05950, email:T-07136, portal:T-06735, … 共 973 项（余见 expected.json）] | OK |
| 2026-07-06 | 完整 | 2026-07-13T00:00:00+08:00 | 2764 | 1791 | 1122 | 34 | 3467 | 1049/1785 = 58.77% | 6 | [email:T-07226, helpdesk:T-00266, helpdesk:T-00268, portal:T-00270, portal:T-00271, portal:T-07557] | 1232 | [helpdesk:A, helpdesk:F, helpdesk:T-04192, portal:T-06995, portal:T-03393, helpdesk:T-05950, email:T-07136, portal:T-06735, … 共 1232 项（余见 expected.json）] | OK |
| 2026-07-13 | 完整 | 2026-07-20T00:00:00+08:00 | 3467 | 1743 | 1076 | 46 | 4180 | 1027/1740 = 59.02% | 3 | [email:T-00259, helpdesk:T-00262, helpdesk:T-00283] | 1473 | [helpdesk:A, helpdesk:F, helpdesk:T-04192, portal:T-06995, portal:T-03393, helpdesk:T-05950, email:T-07136, portal:T-06735, … 共 1473 项（余见 expected.json）] | OK |
| 2026-07-20 | 部分 | 2026-07-20T00:00:00+08:00 | 4180 | 1 | 0 | 0 | 4181 | 暂无到期样本 | 1 | [helpdesk:BIG-BND-01] | 1473 | [helpdesk:A, helpdesk:F, helpdesk:T-04192, portal:T-06995, portal:T-03393, helpdesk:T-05950, email:T-07136, portal:T-06735, … 共 1473 项（余见 expected.json）] | OK |

## 4. 逐周答案

每个物化周逐项列出：守恒、首响、待定、超时未响应（含明细）、票据清单、逐站点守恒、逐团队守恒。所有列表均按标签升序；完整机器可读结构见 expected.json 的 weeks[week] 与 state.weeks。

### 周 2026-05-25（完整周；period_end = 2026-06-01T00:00:00+08:00 ≈ 2026-06-01 00:00 北京时间）

- 守恒：0 + 1 - 0 + 0 = 1 → 平衡
- 首响：**0/1 = 0.00%**（分子 0 / 分母 1；rate_percent = 0.0；待定 0；分母为 0 时显示“暂无到期样本”，不是 100%）
- 超时未响应：1 张 → [helpdesk:A]

| 本周指标 | 值 |
| --- | --- |
| 期初开放（opening_open） | 0 |
| 新增（new_tickets） | 1 |
| 解决（resolved） | 0 |
| 重开（reopened） | 0 |
| 期末开放（closing_open） | 1 |
| 守恒（期初 + 新增 − 解决 + 重开 = 期末） | 0 + 1 - 0 + 0 = 1（平衡） |
| 首响达标分子 / 分母 | 0 / 1 |
| 首响达标率 | 0/1 = 0.00% |
| 待定数（本周新建、无回复、到期晚于 period_end） | 0 |
| 超时未响应数（期末仍开放、无回复、已到期） | 1 |

| 票据清单 | 值 |
| --- | --- |
| 待定票据（pending_tickets） | [] |
| 超时未响应票据（overdue_unanswered.tickets） | [helpdesk:A] |

逐站点守恒（期初 + 新增 − 解决 + 重开 = 期末）：

| 站点 | 期初 | 新增 | 解决 | 重开 | 期末 | 首响（达标率） | 待定 | 超时 | 守恒 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 华东站点 | 0 | 1 | 0 | 0 | 1 | 0/1 = 0.00% | 0 | 1 | OK |
| 华南站点 | 0 | 0 | 0 | 0 | 0 | 暂无到期样本 | 0 | 0 | OK |
| 华北站点 | 0 | 0 | 0 | 0 | 0 | 暂无到期样本 | 0 | 0 | OK |

逐团队守恒（state.per_team；团队与站点并非总是一一对应：golden 为 华东→一组、华北→二组、华南→三组，edge 额外出现 华北/三组、华南/二组）：

| 团队 | 期初 | 新增 | 解决 | 重开 | 期末 | 首响（达标率） | 待定 | 超时 | 守恒 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 实施一组（team1） | 0 | 1 | 0 | 0 | 1 | 0/1 = 0.00% | 0 | 1 | OK |
| 实施二组（team2） | 0 | 0 | 0 | 0 | 0 | 暂无到期样本 | 0 | 0 | OK |
| 实施三组（team3） | 0 | 0 | 0 | 0 | 0 | 暂无到期样本 | 0 | 0 | OK |

注：big 为避免超出可读规模，不列出 closing_open_tickets 与首响达标/分母票据清单，也不列超时明细；待定/超时票据清单保留（超长时截断显示，完整列表见 expected.json）；逐站点/逐团队各桶亦只保留计数，清单见 expected.json 的 state。

### 周 2026-06-01（完整周；period_end = 2026-06-08T00:00:00+08:00 ≈ 2026-06-08 00:00 北京时间）

- 守恒：1 + 4 - 2 + 1 = 4 → 平衡
- 首响：**2/3 = 66.67%**（分子 2 / 分母 3；rate_percent = 66.67；待定 1；分母为 0 时显示“暂无到期样本”，不是 100%）
- 超时未响应：1 张 → [helpdesk:A]
- 待定票据：[helpdesk:E]

| 本周指标 | 值 |
| --- | --- |
| 期初开放（opening_open） | 1 |
| 新增（new_tickets） | 4 |
| 解决（resolved） | 2 |
| 重开（reopened） | 1 |
| 期末开放（closing_open） | 4 |
| 守恒（期初 + 新增 − 解决 + 重开 = 期末） | 1 + 4 - 2 + 1 = 4（平衡） |
| 首响达标分子 / 分母 | 2 / 3 |
| 首响达标率 | 2/3 = 66.67% |
| 待定数（本周新建、无回复、到期晚于 period_end） | 1 |
| 超时未响应数（期末仍开放、无回复、已到期） | 1 |

| 票据清单 | 值 |
| --- | --- |
| 待定票据（pending_tickets） | [helpdesk:E] |
| 超时未响应票据（overdue_unanswered.tickets） | [helpdesk:A] |

逐站点守恒（期初 + 新增 − 解决 + 重开 = 期末）：

| 站点 | 期初 | 新增 | 解决 | 重开 | 期末 | 首响（达标率） | 待定 | 超时 | 守恒 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 华东站点 | 1 | 2 | 1 | 0 | 2 | 1/1 = 100.00% | 1 | 1 | OK |
| 华南站点 | 0 | 1 | 0 | 0 | 1 | 1/1 = 100.00% | 0 | 0 | OK |
| 华北站点 | 0 | 1 | 1 | 1 | 1 | 0/1 = 0.00% | 0 | 0 | OK |

逐团队守恒（state.per_team；团队与站点并非总是一一对应：golden 为 华东→一组、华北→二组、华南→三组，edge 额外出现 华北/三组、华南/二组）：

| 团队 | 期初 | 新增 | 解决 | 重开 | 期末 | 首响（达标率） | 待定 | 超时 | 守恒 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 实施一组（team1） | 1 | 2 | 1 | 0 | 2 | 1/1 = 100.00% | 1 | 1 | OK |
| 实施二组（team2） | 0 | 1 | 1 | 1 | 1 | 0/1 = 0.00% | 0 | 0 | OK |
| 实施三组（team3） | 0 | 1 | 0 | 0 | 1 | 1/1 = 100.00% | 0 | 0 | OK |

注：big 为避免超出可读规模，不列出 closing_open_tickets 与首响达标/分母票据清单，也不列超时明细；待定/超时票据清单保留（超长时截断显示，完整列表见 expected.json）；逐站点/逐团队各桶亦只保留计数，清单见 expected.json 的 state。

### 周 2026-06-08（完整周；period_end = 2026-06-15T00:00:00+08:00 ≈ 2026-06-15 00:00 北京时间）

- 守恒：4 + 1759 - 1059 + 0 = 704 → 平衡
- 首响：**1006/1752 = 57.42%**（分子 1006 / 分母 1752；rate_percent = 57.42；待定 7；分母为 0 时显示“暂无到期样本”，不是 100%）
- 超时未响应：251 张 → [helpdesk:A, helpdesk:F, helpdesk:T-04192, portal:T-06995, portal:T-03393, helpdesk:T-05950, email:T-07136, portal:T-06735, … 共 251 项（余见 expected.json）]
- 待定票据：[email:T-00282, email:T-08926, email:T-09189, portal:T-00263, portal:T-00267, portal:T-08757, portal:T-09073]

| 本周指标 | 值 |
| --- | --- |
| 期初开放（opening_open） | 4 |
| 新增（new_tickets） | 1759 |
| 解决（resolved） | 1059 |
| 重开（reopened） | 0 |
| 期末开放（closing_open） | 704 |
| 守恒（期初 + 新增 − 解决 + 重开 = 期末） | 4 + 1759 - 1059 + 0 = 704（平衡） |
| 首响达标分子 / 分母 | 1006 / 1752 |
| 首响达标率 | 1006/1752 = 57.42% |
| 待定数（本周新建、无回复、到期晚于 period_end） | 7 |
| 超时未响应数（期末仍开放、无回复、已到期） | 251 |

| 票据清单 | 值 |
| --- | --- |
| 待定票据（pending_tickets） | [email:T-00282, email:T-08926, email:T-09189, portal:T-00263, portal:T-00267, portal:T-08757, portal:T-09073] |
| 超时未响应票据（overdue_unanswered.tickets） | [helpdesk:A, helpdesk:F, helpdesk:T-04192, portal:T-06995, portal:T-03393, helpdesk:T-05950, email:T-07136, portal:T-06735, … 共 251 项（余见 expected.json）] |

逐站点守恒（期初 + 新增 − 解决 + 重开 = 期末）：

| 站点 | 期初 | 新增 | 解决 | 重开 | 期末 | 首响（达标率） | 待定 | 超时 | 守恒 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 华东站点 | 2 | 570 | 326 | 0 | 246 | 316/567 = 55.73% | 3 | 90 | OK |
| 华南站点 | 1 | 564 | 356 | 0 | 209 | 321/562 = 57.12% | 2 | 77 | OK |
| 华北站点 | 1 | 625 | 377 | 0 | 249 | 369/623 = 59.23% | 2 | 84 | OK |

逐团队守恒（state.per_team；团队与站点并非总是一一对应：golden 为 华东→一组、华北→二组、华南→三组，edge 额外出现 华北/三组、华南/二组）：

| 团队 | 期初 | 新增 | 解决 | 重开 | 期末 | 首响（达标率） | 待定 | 超时 | 守恒 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 实施一组（team1） | 2 | 570 | 326 | 0 | 246 | 316/567 = 55.73% | 3 | 90 | OK |
| 实施二组（team2） | 1 | 625 | 377 | 0 | 249 | 369/623 = 59.23% | 2 | 84 | OK |
| 实施三组（team3） | 1 | 564 | 356 | 0 | 209 | 321/562 = 57.12% | 2 | 77 | OK |

注：big 为避免超出可读规模，不列出 closing_open_tickets 与首响达标/分母票据清单，也不列超时明细；待定/超时票据清单保留（超长时截断显示，完整列表见 expected.json）；逐站点/逐团队各桶亦只保留计数，清单见 expected.json 的 state。

### 周 2026-06-15（完整周；period_end = 2026-06-22T00:00:00+08:00 ≈ 2026-06-22 00:00 北京时间）

- 守恒：704 + 1717 - 1047 + 12 = 1386 → 平衡
- 首响：**975/1709 = 57.05%**（分子 975 / 分母 1709；rate_percent = 57.05；待定 8；分母为 0 时显示“暂无到期样本”，不是 100%）
- 超时未响应：491 张 → [helpdesk:A, helpdesk:F, helpdesk:T-04192, portal:T-06995, portal:T-03393, helpdesk:T-05950, email:T-07136, portal:T-06735, … 共 491 项（余见 expected.json）]
- 待定票据：[email:T-00265, email:T-00277, email:T-00281, email:T-03060, helpdesk:T-00276, helpdesk:T-03689, portal:T-00273, portal:T-00403]

| 本周指标 | 值 |
| --- | --- |
| 期初开放（opening_open） | 704 |
| 新增（new_tickets） | 1717 |
| 解决（resolved） | 1047 |
| 重开（reopened） | 12 |
| 期末开放（closing_open） | 1386 |
| 守恒（期初 + 新增 − 解决 + 重开 = 期末） | 704 + 1717 - 1047 + 12 = 1386（平衡） |
| 首响达标分子 / 分母 | 975 / 1709 |
| 首响达标率 | 975/1709 = 57.05% |
| 待定数（本周新建、无回复、到期晚于 period_end） | 8 |
| 超时未响应数（期末仍开放、无回复、已到期） | 491 |

| 票据清单 | 值 |
| --- | --- |
| 待定票据（pending_tickets） | [email:T-00265, email:T-00277, email:T-00281, email:T-03060, helpdesk:T-00276, helpdesk:T-03689, portal:T-00273, portal:T-00403] |
| 超时未响应票据（overdue_unanswered.tickets） | [helpdesk:A, helpdesk:F, helpdesk:T-04192, portal:T-06995, portal:T-03393, helpdesk:T-05950, email:T-07136, portal:T-06735, … 共 491 项（余见 expected.json）] |

逐站点守恒（期初 + 新增 − 解决 + 重开 = 期末）：

| 站点 | 期初 | 新增 | 解决 | 重开 | 期末 | 首响（达标率） | 待定 | 超时 | 守恒 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 华东站点 | 246 | 573 | 336 | 3 | 486 | 325/568 = 57.22% | 5 | 168 | OK |
| 华南站点 | 209 | 584 | 359 | 3 | 437 | 327/583 = 56.09% | 1 | 163 | OK |
| 华北站点 | 249 | 560 | 352 | 6 | 463 | 323/558 = 57.89% | 2 | 160 | OK |

逐团队守恒（state.per_team；团队与站点并非总是一一对应：golden 为 华东→一组、华北→二组、华南→三组，edge 额外出现 华北/三组、华南/二组）：

| 团队 | 期初 | 新增 | 解决 | 重开 | 期末 | 首响（达标率） | 待定 | 超时 | 守恒 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 实施一组（team1） | 246 | 573 | 336 | 3 | 486 | 325/568 = 57.22% | 5 | 168 | OK |
| 实施二组（team2） | 249 | 560 | 352 | 6 | 463 | 323/558 = 57.89% | 2 | 160 | OK |
| 实施三组（team3） | 209 | 584 | 359 | 3 | 437 | 327/583 = 56.09% | 1 | 163 | OK |

注：big 为避免超出可读规模，不列出 closing_open_tickets 与首响达标/分母票据清单，也不列超时明细；待定/超时票据清单保留（超长时截断显示，完整列表见 expected.json）；逐站点/逐团队各桶亦只保留计数，清单见 expected.json 的 state。

### 周 2026-06-22（完整周；period_end = 2026-06-29T00:00:00+08:00 ≈ 2026-06-29 00:00 北京时间）

- 守恒：1386 + 1737 - 1069 + 33 = 2087 → 平衡
- 首响：**1022/1728 = 59.14%**（分子 1022 / 分母 1728；rate_percent = 59.14；待定 9；分母为 0 时显示“暂无到期样本”，不是 100%）
- 超时未响应：754 张 → [helpdesk:A, helpdesk:F, helpdesk:T-04192, portal:T-06995, portal:T-03393, helpdesk:T-05950, email:T-07136, portal:T-06735, … 共 754 项（余见 expected.json）]
- 待定票据：[helpdesk:T-00272, helpdesk:T-00274, helpdesk:T-00275, helpdesk:T-02238, helpdesk:T-07131, portal:T-00260, portal:T-00261, portal:T-00264, … 共 9 项（余见 expected.json）]

| 本周指标 | 值 |
| --- | --- |
| 期初开放（opening_open） | 1386 |
| 新增（new_tickets） | 1737 |
| 解决（resolved） | 1069 |
| 重开（reopened） | 33 |
| 期末开放（closing_open） | 2087 |
| 守恒（期初 + 新增 − 解决 + 重开 = 期末） | 1386 + 1737 - 1069 + 33 = 2087（平衡） |
| 首响达标分子 / 分母 | 1022 / 1728 |
| 首响达标率 | 1022/1728 = 59.14% |
| 待定数（本周新建、无回复、到期晚于 period_end） | 9 |
| 超时未响应数（期末仍开放、无回复、已到期） | 754 |

| 票据清单 | 值 |
| --- | --- |
| 待定票据（pending_tickets） | [helpdesk:T-00272, helpdesk:T-00274, helpdesk:T-00275, helpdesk:T-02238, helpdesk:T-07131, portal:T-00260, portal:T-00261, portal:T-00264, … 共 9 项（余见 expected.json）] |
| 超时未响应票据（overdue_unanswered.tickets） | [helpdesk:A, helpdesk:F, helpdesk:T-04192, portal:T-06995, portal:T-03393, helpdesk:T-05950, email:T-07136, portal:T-06735, … 共 754 项（余见 expected.json）] |

逐站点守恒（期初 + 新增 − 解决 + 重开 = 期末）：

| 站点 | 期初 | 新增 | 解决 | 重开 | 期末 | 首响（达标率） | 待定 | 超时 | 守恒 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 华东站点 | 486 | 580 | 361 | 7 | 712 | 328/579 = 56.65% | 1 | 256 | OK |
| 华南站点 | 437 | 567 | 345 | 16 | 675 | 338/564 = 59.93% | 3 | 257 | OK |
| 华北站点 | 463 | 590 | 363 | 10 | 700 | 356/585 = 60.85% | 5 | 241 | OK |

逐团队守恒（state.per_team；团队与站点并非总是一一对应：golden 为 华东→一组、华北→二组、华南→三组，edge 额外出现 华北/三组、华南/二组）：

| 团队 | 期初 | 新增 | 解决 | 重开 | 期末 | 首响（达标率） | 待定 | 超时 | 守恒 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 实施一组（team1） | 486 | 580 | 361 | 7 | 712 | 328/579 = 56.65% | 1 | 256 | OK |
| 实施二组（team2） | 463 | 590 | 363 | 10 | 700 | 356/585 = 60.85% | 5 | 241 | OK |
| 实施三组（team3） | 437 | 567 | 345 | 16 | 675 | 338/564 = 59.93% | 3 | 257 | OK |

注：big 为避免超出可读规模，不列出 closing_open_tickets 与首响达标/分母票据清单，也不列超时明细；待定/超时票据清单保留（超长时截断显示，完整列表见 expected.json）；逐站点/逐团队各桶亦只保留计数，清单见 expected.json 的 state。

### 周 2026-06-29（完整周；period_end = 2026-07-06T00:00:00+08:00 ≈ 2026-07-06 00:00 北京时间）

- 守恒：2087 + 1754 - 1102 + 25 = 2764 → 平衡
- 首响：**1056/1751 = 60.31%**（分子 1056 / 分母 1751；rate_percent = 60.31；待定 3；分母为 0 时显示“暂无到期样本”，不是 100%）
- 超时未响应：973 张 → [helpdesk:A, helpdesk:F, helpdesk:T-04192, portal:T-06995, portal:T-03393, helpdesk:T-05950, email:T-07136, portal:T-06735, … 共 973 项（余见 expected.json）]
- 待定票据：[email:T-00279, helpdesk:T-00269, helpdesk:T-00278]

| 本周指标 | 值 |
| --- | --- |
| 期初开放（opening_open） | 2087 |
| 新增（new_tickets） | 1754 |
| 解决（resolved） | 1102 |
| 重开（reopened） | 25 |
| 期末开放（closing_open） | 2764 |
| 守恒（期初 + 新增 − 解决 + 重开 = 期末） | 2087 + 1754 - 1102 + 25 = 2764（平衡） |
| 首响达标分子 / 分母 | 1056 / 1751 |
| 首响达标率 | 1056/1751 = 60.31% |
| 待定数（本周新建、无回复、到期晚于 period_end） | 3 |
| 超时未响应数（期末仍开放、无回复、已到期） | 973 |

| 票据清单 | 值 |
| --- | --- |
| 待定票据（pending_tickets） | [email:T-00279, helpdesk:T-00269, helpdesk:T-00278] |
| 超时未响应票据（overdue_unanswered.tickets） | [helpdesk:A, helpdesk:F, helpdesk:T-04192, portal:T-06995, portal:T-03393, helpdesk:T-05950, email:T-07136, portal:T-06735, … 共 973 项（余见 expected.json）] |

逐站点守恒（期初 + 新增 − 解决 + 重开 = 期末）：

| 站点 | 期初 | 新增 | 解决 | 重开 | 期末 | 首响（达标率） | 待定 | 超时 | 守恒 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 华东站点 | 712 | 574 | 346 | 5 | 945 | 348/574 = 60.63% | 0 | 336 | OK |
| 华南站点 | 675 | 597 | 381 | 8 | 899 | 363/595 = 61.01% | 2 | 332 | OK |
| 华北站点 | 700 | 583 | 375 | 12 | 920 | 345/582 = 59.28% | 1 | 305 | OK |

逐团队守恒（state.per_team；团队与站点并非总是一一对应：golden 为 华东→一组、华北→二组、华南→三组，edge 额外出现 华北/三组、华南/二组）：

| 团队 | 期初 | 新增 | 解决 | 重开 | 期末 | 首响（达标率） | 待定 | 超时 | 守恒 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 实施一组（team1） | 712 | 574 | 346 | 5 | 945 | 348/574 = 60.63% | 0 | 336 | OK |
| 实施二组（team2） | 700 | 583 | 375 | 12 | 920 | 345/582 = 59.28% | 1 | 305 | OK |
| 实施三组（team3） | 675 | 597 | 381 | 8 | 899 | 363/595 = 61.01% | 2 | 332 | OK |

注：big 为避免超出可读规模，不列出 closing_open_tickets 与首响达标/分母票据清单，也不列超时明细；待定/超时票据清单保留（超长时截断显示，完整列表见 expected.json）；逐站点/逐团队各桶亦只保留计数，清单见 expected.json 的 state。

### 周 2026-07-06（完整周；period_end = 2026-07-13T00:00:00+08:00 ≈ 2026-07-13 00:00 北京时间）

- 守恒：2764 + 1791 - 1122 + 34 = 3467 → 平衡
- 首响：**1049/1785 = 58.77%**（分子 1049 / 分母 1785；rate_percent = 58.77；待定 6；分母为 0 时显示“暂无到期样本”，不是 100%）
- 超时未响应：1232 张 → [helpdesk:A, helpdesk:F, helpdesk:T-04192, portal:T-06995, portal:T-03393, helpdesk:T-05950, email:T-07136, portal:T-06735, … 共 1232 项（余见 expected.json）]
- 待定票据：[email:T-07226, helpdesk:T-00266, helpdesk:T-00268, portal:T-00270, portal:T-00271, portal:T-07557]

| 本周指标 | 值 |
| --- | --- |
| 期初开放（opening_open） | 2764 |
| 新增（new_tickets） | 1791 |
| 解决（resolved） | 1122 |
| 重开（reopened） | 34 |
| 期末开放（closing_open） | 3467 |
| 守恒（期初 + 新增 − 解决 + 重开 = 期末） | 2764 + 1791 - 1122 + 34 = 3467（平衡） |
| 首响达标分子 / 分母 | 1049 / 1785 |
| 首响达标率 | 1049/1785 = 58.77% |
| 待定数（本周新建、无回复、到期晚于 period_end） | 6 |
| 超时未响应数（期末仍开放、无回复、已到期） | 1232 |

| 票据清单 | 值 |
| --- | --- |
| 待定票据（pending_tickets） | [email:T-07226, helpdesk:T-00266, helpdesk:T-00268, portal:T-00270, portal:T-00271, portal:T-07557] |
| 超时未响应票据（overdue_unanswered.tickets） | [helpdesk:A, helpdesk:F, helpdesk:T-04192, portal:T-06995, portal:T-03393, helpdesk:T-05950, email:T-07136, portal:T-06735, … 共 1232 项（余见 expected.json）] |

逐站点守恒（期初 + 新增 − 解决 + 重开 = 期末）：

| 站点 | 期初 | 新增 | 解决 | 重开 | 期末 | 首响（达标率） | 待定 | 超时 | 守恒 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 华东站点 | 945 | 582 | 351 | 11 | 1187 | 330/579 = 56.99% | 3 | 424 | OK |
| 华南站点 | 899 | 588 | 373 | 8 | 1122 | 345/586 = 58.87% | 2 | 417 | OK |
| 华北站点 | 920 | 621 | 398 | 15 | 1158 | 374/620 = 60.32% | 1 | 391 | OK |

逐团队守恒（state.per_team；团队与站点并非总是一一对应：golden 为 华东→一组、华北→二组、华南→三组，edge 额外出现 华北/三组、华南/二组）：

| 团队 | 期初 | 新增 | 解决 | 重开 | 期末 | 首响（达标率） | 待定 | 超时 | 守恒 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 实施一组（team1） | 945 | 582 | 351 | 11 | 1187 | 330/579 = 56.99% | 3 | 424 | OK |
| 实施二组（team2） | 920 | 621 | 398 | 15 | 1158 | 374/620 = 60.32% | 1 | 391 | OK |
| 实施三组（team3） | 899 | 588 | 373 | 8 | 1122 | 345/586 = 58.87% | 2 | 417 | OK |

注：big 为避免超出可读规模，不列出 closing_open_tickets 与首响达标/分母票据清单，也不列超时明细；待定/超时票据清单保留（超长时截断显示，完整列表见 expected.json）；逐站点/逐团队各桶亦只保留计数，清单见 expected.json 的 state。

### 周 2026-07-13（完整周；period_end = 2026-07-20T00:00:00+08:00 ≈ 2026-07-20 00:00 北京时间）

- 守恒：3467 + 1743 - 1076 + 46 = 4180 → 平衡
- 首响：**1027/1740 = 59.02%**（分子 1027 / 分母 1740；rate_percent = 59.02；待定 3；分母为 0 时显示“暂无到期样本”，不是 100%）
- 超时未响应：1473 张 → [helpdesk:A, helpdesk:F, helpdesk:T-04192, portal:T-06995, portal:T-03393, helpdesk:T-05950, email:T-07136, portal:T-06735, … 共 1473 项（余见 expected.json）]
- 待定票据：[email:T-00259, helpdesk:T-00262, helpdesk:T-00283]

| 本周指标 | 值 |
| --- | --- |
| 期初开放（opening_open） | 3467 |
| 新增（new_tickets） | 1743 |
| 解决（resolved） | 1076 |
| 重开（reopened） | 46 |
| 期末开放（closing_open） | 4180 |
| 守恒（期初 + 新增 − 解决 + 重开 = 期末） | 3467 + 1743 - 1076 + 46 = 4180（平衡） |
| 首响达标分子 / 分母 | 1027 / 1740 |
| 首响达标率 | 1027/1740 = 59.02% |
| 待定数（本周新建、无回复、到期晚于 period_end） | 3 |
| 超时未响应数（期末仍开放、无回复、已到期） | 1473 |

| 票据清单 | 值 |
| --- | --- |
| 待定票据（pending_tickets） | [email:T-00259, helpdesk:T-00262, helpdesk:T-00283] |
| 超时未响应票据（overdue_unanswered.tickets） | [helpdesk:A, helpdesk:F, helpdesk:T-04192, portal:T-06995, portal:T-03393, helpdesk:T-05950, email:T-07136, portal:T-06735, … 共 1473 项（余见 expected.json）] |

逐站点守恒（期初 + 新增 − 解决 + 重开 = 期末）：

| 站点 | 期初 | 新增 | 解决 | 重开 | 期末 | 首响（达标率） | 待定 | 超时 | 守恒 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 华东站点 | 1187 | 579 | 355 | 16 | 1427 | 363/578 = 62.80% | 1 | 509 | OK |
| 华南站点 | 1122 | 595 | 361 | 14 | 1370 | 319/594 = 53.70% | 1 | 502 | OK |
| 华北站点 | 1158 | 569 | 360 | 16 | 1383 | 345/568 = 60.74% | 1 | 462 | OK |

逐团队守恒（state.per_team；团队与站点并非总是一一对应：golden 为 华东→一组、华北→二组、华南→三组，edge 额外出现 华北/三组、华南/二组）：

| 团队 | 期初 | 新增 | 解决 | 重开 | 期末 | 首响（达标率） | 待定 | 超时 | 守恒 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 实施一组（team1） | 1187 | 579 | 355 | 16 | 1427 | 363/578 = 62.80% | 1 | 509 | OK |
| 实施二组（team2） | 1158 | 570 | 360 | 16 | 1384 | 346/569 = 60.81% | 1 | 462 | OK |
| 实施三组（team3） | 1122 | 594 | 361 | 14 | 1369 | 318/593 = 53.63% | 1 | 502 | OK |

注：big 为避免超出可读规模，不列出 closing_open_tickets 与首响达标/分母票据清单，也不列超时明细；待定/超时票据清单保留（超长时截断显示，完整列表见 expected.json）；逐站点/逐团队各桶亦只保留计数，清单见 expected.json 的 state。

### 周 2026-07-20（部分周；period_end = 2026-07-20T00:00:00+08:00 ≈ 2026-07-20 00:00 北京时间）

- 守恒：4180 + 1 - 0 + 0 = 4181 → 平衡
- 首响：**暂无到期样本**（分子 0 / 分母 0；rate_percent = —；待定 1；分母为 0 时显示“暂无到期样本”，不是 100%）
- 超时未响应：1473 张 → [helpdesk:A, helpdesk:F, helpdesk:T-04192, portal:T-06995, portal:T-03393, helpdesk:T-05950, email:T-07136, portal:T-06735, … 共 1473 项（余见 expected.json）]
- 待定票据：[helpdesk:BIG-BND-01]

| 本周指标 | 值 |
| --- | --- |
| 期初开放（opening_open） | 4180 |
| 新增（new_tickets） | 1 |
| 解决（resolved） | 0 |
| 重开（reopened） | 0 |
| 期末开放（closing_open） | 4181 |
| 守恒（期初 + 新增 − 解决 + 重开 = 期末） | 4180 + 1 - 0 + 0 = 4181（平衡） |
| 首响达标分子 / 分母 | 0 / 0 |
| 首响达标率 | 暂无到期样本 |
| 待定数（本周新建、无回复、到期晚于 period_end） | 1 |
| 超时未响应数（期末仍开放、无回复、已到期） | 1473 |

| 票据清单 | 值 |
| --- | --- |
| 待定票据（pending_tickets） | [helpdesk:BIG-BND-01] |
| 超时未响应票据（overdue_unanswered.tickets） | [helpdesk:A, helpdesk:F, helpdesk:T-04192, portal:T-06995, portal:T-03393, helpdesk:T-05950, email:T-07136, portal:T-06735, … 共 1473 项（余见 expected.json）] |

逐站点守恒（期初 + 新增 − 解决 + 重开 = 期末）：

| 站点 | 期初 | 新增 | 解决 | 重开 | 期末 | 首响（达标率） | 待定 | 超时 | 守恒 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 华东站点 | 1427 | 1 | 0 | 0 | 1428 | 暂无到期样本 | 1 | 509 | OK |
| 华南站点 | 1370 | 0 | 0 | 0 | 1370 | 暂无到期样本 | 0 | 502 | OK |
| 华北站点 | 1383 | 0 | 0 | 0 | 1383 | 暂无到期样本 | 0 | 462 | OK |

逐团队守恒（state.per_team；团队与站点并非总是一一对应：golden 为 华东→一组、华北→二组、华南→三组，edge 额外出现 华北/三组、华南/二组）：

| 团队 | 期初 | 新增 | 解决 | 重开 | 期末 | 首响（达标率） | 待定 | 超时 | 守恒 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 实施一组（team1） | 1427 | 1 | 0 | 0 | 1428 | 暂无到期样本 | 1 | 509 | OK |
| 实施二组（team2） | 1384 | 0 | 0 | 0 | 1384 | 暂无到期样本 | 0 | 462 | OK |
| 实施三组（team3） | 1369 | 0 | 0 | 0 | 1369 | 暂无到期样本 | 0 | 502 | OK |

注：big 为避免超出可读规模，不列出 closing_open_tickets 与首响达标/分母票据清单，也不列超时明细；待定/超时票据清单保留（超长时截断显示，完整列表见 expected.json）；逐站点/逐团队各桶亦只保留计数，清单见 expected.json 的 state。

## 5. Big 规模画像（big_profile）

| 项目 | 值 |
| --- | --- |
| seed | 20260601 |
| 随机 ticket_id 区间 | T-00001..T-10440 |
| 随机 ticket_id 数 / ticket key 数 | 10440 / 10500 |
| 手工边界单 | [T-00283, T-00284, BIG-BND-01] |
| golden 工单 | [A, B, C, D, E, F] |
| 随机创建周 | [2026-06-08, 2026-06-15, 2026-06-22, 2026-06-29, 2026-07-06, 2026-07-13] |
| 要求完整周数 / 实际完整周数 | ['2026-05-25', '2026-06-01', '2026-06-08', '2026-06-15', '2026-06-22', '2026-06-29', '2026-07-06', '2026-07-13'] / 8 |
| 物化周数（含部分周） | 9 |
| 部分周 | 2026-07-20 |
| 部分周原因 | BIG-BND-01 CREATE at 2026-07-20T00:00:00+08:00 makes data_cutoff = 07-20 00:00:00; week 07-20 is materialised as partial with period_end = week start = cutoff. |
| data_cutoff | 2026-07-20T00:00:00+08:00 |
| occurred_at 窗口 | 2026-05-31T22:00:00+08:00 ~ 2026-07-20T00:00:00+08:00 |
| ingested_at 窗口 | 2026-05-31T22:00:20+08:00 ~ 2026-07-20T00:05:00+08:00 |
| 站点 / 团队 / 来源 / 优先级 | [华东站点, 华南站点, 华北站点] / [实施一组, 实施二组, 实施三组] / [helpdesk, email, portal] / [P1, P2] |
| 事件行数 / 工单 key / 工单 id | 29826 / 10507 / 10447 |
| 事件类型计数 | {"CREATE": 10507, "REPLY": 12691, "RESOLVE": 6477, "REOPEN": 151} |
| per_week_new_tickets | {"2026-05-25": 1, "2026-06-01": 4, "2026-06-08": 1759, "2026-06-15": 1717, "2026-06-22": 1737, "2026-06-29": 1754, "2026-07-06": 1791, "2026-07-13": 1743, "2026-07-20": 1} |
| per_week_rows | {"2026-05-25": 1, "2026-06-01": 10, "2026-06-08": 4925, "2026-06-15": 4831, "2026-06-22": 4910, "2026-06-29": 5040, "2026-07-06": 5107, "2026-07-13": 5001, "2026-07-20": 1} |
| 导入顺序 | big 自包含，可单独导入；若按 golden → late → big 顺序导入同一库：重复的 12 行（golden 11 行 + late 1 行）按 (source, event_id) 相同且内容一致跳过（skip），不重复计数；新增 10,500+T 边界等其余行入库。 |
| 清单省略说明 | 为避免超出可读规模，expected 不列出 closing_open_tickets 与 first_response 分子/分母票列表，也不列超时明细 details；保留每周/逐站点计数、pending_tickets 与 overdue_unanswered.tickets。 |

手工锚点（与 golden/late 人工答案逐项核对）：

- **2026-05-25**：= golden 05-25：期初 0、新增 1（A）、解决 0、重开 0、期末 1；首响 0/1=0.00%；待定 0；超时 [helpdesk:A] 1h
- **2026-06-01**：= late 06-01：期初 1、新增 4（B,C,D,E）、解决 2（B,C）、重开 1（C）、期末 4（A,C,D,E）；首响 2/3=66.67%（B,D）；待定 1（E）；超时 [helpdesk:A] 169h；D 的 REPLY 来自 late

构造样本核验（engineered_samples，按 ticket_id 区间逐类验证）：

- **ticket_id_ranges**：
    - **cross_source_pairs**：
        - **ticket_id_range**：T-00001..T-00060
        - **ids**：60
        - **keys**：120
        - **expected_ids**：60
        - **expected_keys**：120
        - **ok**：True
        - **source_pairs**：
          - [1] [email, helpdesk]
          - [2] [email, portal]
          - [3] [helpdesk, portal]
    - **cross_week_reopen**：
        - **ticket_id_range**：T-00061..T-00210
        - **ids**：150
        - **keys**：150
        - **expected_ids**：150
        - **expected_keys**：150
        - **ok**：True
    - **p2_exactly_4h_first_reply**：
        - **ticket_id_range**：T-00211..T-00234
        - **ids**：24
        - **keys**：24
        - **expected_ids**：24
        - **expected_keys**：24
        - **ok**：True
        - **expected_latency_seconds**：14400
    - **p2_over_by_1s_first_reply**：
        - **ticket_id_range**：T-00235..T-00258
        - **ids**：24
        - **keys**：24
        - **expected_ids**：24
        - **expected_keys**：24
        - **ok**：True
        - **expected_latency_seconds**：14401
    - **p2_sunday_night_unanswered_pending**：
        - **ticket_id_range**：T-00259..T-00282
        - **ids**：24
        - **keys**：24
        - **expected_ids**：24
        - **expected_keys**：24
        - **ok**：True
    - **horizon_boundary**：
        - **ticket_id_range**：T-00283..T-00284
        - **ids**：2
        - **keys**：2
        - **expected_ids**：2
        - **expected_keys**：2
        - **ok**：True
    - **normal_random**：
        - **ticket_id_range**：T-00285..T-10440
        - **ids**：10156
        - **keys**：10156
        - **expected_ids**：10156
        - **expected_keys**：10156
        - **ok**：True
- **horizon_boundary**：
    - **T-00283**：helpdesk/CREATE 2026-07-19 23:59:59 +08:00（ingested 同刻）
    - **T-00284**：portal/CREATE 2026-07-19 23:59:00 +08:00、REPLY 23:59:30 +08:00
    - **note**：全库 occurred_at < 2026-07-20 00:00:00 +08:00 的最后两张单（BIG-BND-01 除外）
- **cutoff_boundary**：
    - **ticket_key**：helpdesk:BIG-BND-01
    - **event_id**：EVT-HELPDESK-BIG-BND-01-01
    - **event_type**：CREATE
    - **priority**：P1
    - **site**：华东站点
    - **team**：实施一组
    - **occurred_at**：2026-07-20T00:00:00+08:00
    - **ingested_at**：2026-07-20T00:00:30+08:00
    - **role**：唯一发生在 data_cutoff 的事件：使 cutoff = 2026-07-20 00:00:00，从而 05-25..07-13 为 8 个完整周，07-20 为部分周（period_end = cutoff = 周起点）
    - **ok**：True
- **golden_rows_in_big**：11
- **late_rows_in_big**：1
- **sample_counts_summary**：
    - **cross_source_same_ticket_id**：
        - **count**：60
        - **ticket_key_count**：120
        - **ok**：True
    - **cross_week_reopen**：
        - **count**：150
        - **ok**：True
    - **p2_exactly_4h_first_reply**：
        - **count**：24
        - **ok**：True
    - **p2_over_by_1s_first_reply**：
        - **count**：24
        - **ok**：True
    - **p2_sunday_night_unanswered_pending**：
        - **count**：25
        - **ok**：True
- **all_ok**：True
- **problems**：[]


## 6. 人工手算依据与备注

- 人工锚点：05-25 周只有 golden A（新建 1、0/1=0.00%、超时 A 1h）；06-01 周只有 golden+late 的 A–F（新增 4、解决 2、重开 1、期末 4、首响 2/3=66.67%、待定 E、超时 A 169h、D 由 late 回复达标）；这两周的每周与逐站点指标在 self_check 中与 golden/late 的人工答案逐项核对一致。
- 8 个完整周：2026-05-25、06-01、06-08、06-15、06-22、06-29、07-06、07-13（北京时间周一 00:00 至下周一 00:00，左闭右开）；全部事件 occurred_at < 2026-07-20T00:00:00+08:00（BIG-BND-01 恰为 07-20 00:00:00，是唯一等于边界的行）。
- 多出的第 9 个物化周 2026-07-20 是部分周：cutoff = MAX(occurred_at) = 2026-07-20 00:00:00（BIG-BND-01）；period_end = cutoff = 周起点；07-20 周期初 = 07-13 周期末、新增 1、解决 0、重开 0、首响 0/0 暂无到期样本、待定 1（BIG-BND-01）、超时清单与 07-13 周相同（或按 period_end 规则同集）。M10 只把 05-25..07-13 当 8 个完整周使用；行数/统计含 07-20 周的 BIG-BND-01。
- 随机工单（10,440 个 ticket_id、10,500 个 ticket key：60 个跨来源同号各占 2 个 key）只在 06-08..07-13 这 6 个完整周内创建；05-25、06-01 两周没有随机事件；无任何事件早于 2026-05-25T00:00:00+08:00 或晚于 2026-07-20T00:00:00+08:00。
- 源/站点/团队/优先级：source ∈ helpdesk/email/portal（随机约 50%/25%/25%）；site ∈ 华东站点/华南站点/华北站点（均匀）；team 与 site 固定对应（华东→实施一组、华北→实施二组、华南→实施三组）；priority P1/P2 约 60%/40%。
- 状态机合法：CREATE 先行；REPLY/RESOLVE 仅 OPEN；REOPEN 仅 RESOLVED；同一工单可多次 REPLY、可多次 RESOLVE→REOPEN；事件 occurred_at 互不相同且按时间升序；重开不重置首响（首响始终是最早 REPLY）。
- 跨来源同号：T-00001..T-00060 各出现于 2 个 source（30 对 email+portal、15 对 email+helpdesk、15 对 portal+helpdesk），共 60 个 ticket_id / 120 个 ticket key；每个 key 是独立工单（各自 CREATE、属性、状态机），绝不按 ticket_id 合并。
- 跨周重开：T-00061..T-00210 共 150 个 key：在 06-08..07-06 某周 CREATE/REPLY/RESOLVE，在之后 1 或 2 周 REOPEN（40% 重开后再 REPLY、15% 再 RESOLVE）；重开周不计新增、不重置首响，不因重开进入超时清单。
- P2 边界：恰 4h 首响 24 张（T-00211..T-00234，reply = CREATE + 14400s，达标）；超 1 秒首响 24 张（T-00235..T-00258，+14401s，未达标仍进分母）；周日晚（21:00–23:30）创建且未回复 24 张（T-00259..T-00282，创建周待定，不进分母；due = 周一 01:00–03:30 > 创建周 period_end 00:00）。
- 额外边界：T-00283 helpdesk 07-19 23:59:59 CREATE；T-00284 portal 07-19 23:59:00 CREATE + 23:59:30 REPLY（07-13 周内达标）；BIG-BND-01 helpdesk 华东/一组/P1 CREATE 2026-07-20 00:00:00 +08:00。
- 生成方式：seed=20260601；events.csv 行序按 (occurred_at 绝对时刻, source, event_id) 升序；ingested_at = occurred + 30..600s，夹紧到 <= 2026-07-20 00:05:00 +08:00 且 >= occurred_at，不改变归周（归周只按 occurred_at）。
- expected 的周/站点数字由 src/generate.py 内独立参考引擎 reference_weeks 计算（不导入被测 src/load.py、src/timeutil.py、sql/views；规则与 EXPECTED_RULES 一致）；因规模较大，省略 closing/首响分子分母票列表与超时明细，保留每周/逐站点计数、待定票列表与超时票列表（tickets）。

## 7. 批次预期（batches）

按 load.py 语义（row_no = 物理 CSV 行号）给出的各导入场景结果：

| 场景 | canonical | file | input | new | dup | rejected | blocked | outcome | error_code |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| standalone | True | fixtures/big/events.csv | 29826 | 29826 | 0 | 0 | 0 | committed |  |
| after_golden_late | False | fixtures/big/events.csv | 29826 | 29814 | 12 | 0 | 0 | committed |  |

- 场景 `standalone` 说明：big 自包含（golden 11 行 + late 1 行 + 随机工单 + 手工边界单），可在空库单独导入：本批全部行新增。

- 场景 `after_golden_late` 说明：若按 golden → late → big 顺序导入同一库：big 中与已入库 golden/late 完全相同的 12 行（相同 (source,event_id) 且内容一致）作为重复事件跳过，不计入新增；其余行新增入库。

## 8. 入库后状态（expected.state）

- cutoff_utc：`2026-07-19T16:00:00Z`；cutoff_local：`2026-07-20 00:00`；ticket_count = 10507；distinct_ticket_ids = 10447；event_count = 29826；materialized_weeks = [2026-05-25, 2026-06-01, 2026-06-08, 2026-06-15, 2026-06-22, 2026-06-29, 2026-07-06, 2026-07-13, 2026-07-20]
- 票据清单：规模夹具：为避免列出上万工单，new/resolved/reopened/closing/met/due 列表留空（[]），以计数与 pending_tickets/overdue_tickets 为准；如需完整列表可用 reference_weeks 复算。

| 周 | 类型 | period_end_utc | 期初 | 新增 | 解决 | 重开 | 期末 | 首响 | 待定 | 超时 | 守恒 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 2026-05-25 | 完整 | 2026-05-31T16:00:00Z | 0 | 1 | 0 | 0 | 1 | 0/1 = 0.00% | 0 | 1 | OK |
| 2026-06-01 | 完整 | 2026-06-07T16:00:00Z | 1 | 4 | 2 | 1 | 4 | 2/3 = 66.67% | 1 | 1 | OK |
| 2026-06-08 | 完整 | 2026-06-14T16:00:00Z | 4 | 1759 | 1059 | 0 | 704 | 1006/1752 = 57.42% | 7 | 251 | OK |
| 2026-06-15 | 完整 | 2026-06-21T16:00:00Z | 704 | 1717 | 1047 | 12 | 1386 | 975/1709 = 57.05% | 8 | 491 | OK |
| 2026-06-22 | 完整 | 2026-06-28T16:00:00Z | 1386 | 1737 | 1069 | 33 | 2087 | 1022/1728 = 59.14% | 9 | 754 | OK |
| 2026-06-29 | 完整 | 2026-07-05T16:00:00Z | 2087 | 1754 | 1102 | 25 | 2764 | 1056/1751 = 60.31% | 3 | 973 | OK |
| 2026-07-06 | 完整 | 2026-07-12T16:00:00Z | 2764 | 1791 | 1122 | 34 | 3467 | 1049/1785 = 58.77% | 6 | 1232 | OK |
| 2026-07-13 | 完整 | 2026-07-19T16:00:00Z | 3467 | 1743 | 1076 | 46 | 4180 | 1027/1740 = 59.02% | 3 | 1473 | OK |
| 2026-07-20 | 部分 | 2026-07-19T16:00:00Z | 4180 | 1 | 0 | 0 | 4181 | 暂无到期样本 | 1 | 1473 | OK |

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

文档结束：夹具 `big`；events.csv sha256 = `aeed786331eee348b36137827689d1fca8dfb36650239ae4d3cc7c02296d2859`；生成器 v1.0.0（2026-12-28T00:00:00+08:00）。
