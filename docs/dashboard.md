# 看板说明、操作与重建步骤（Dashboard）

> **状态（R2 复验，`review03`，2026-12-28/29；R1 归档见 `REVIEW.md` §0.2）**：已按独立验收报告整改并与仓库终版实现、R2 证据对齐：`S1_conservation.sql` 改用 V10（单 `base` 聚合 + 周条件下推）；`qa_browser.mjs` 普通截图改 `fromSurface`、全部截图加主区非白断言（`<0.5%` 失败）、看板图重采；跟进清单列与布局调整（S1 精简为 10 列、去“计算期末/差异”，守恒差异公式用于“是否通过”判断；F1/F2/F3/F5/F6 各 9 列、F4 7 列，明细去“团队”列、以站点为主维度；F2 省“到期时间/首响时间”、F5 省“首响时间/周初状态”，可在 F1/F3 交叉查看；F3/F4、F5/F6 全宽堆叠；1366×768 免横向滚动；团队筛选仍生效，最终列宽/坐标以 `config/cards.json` 与 `sql/cards/` 为准）；`ops_view_owner` 按 10 表白名单授权；`snapshot_batch` 版本成员隔离；`setup-metabase.ps1`/`verify-permissions.ps1`/`restore.ps1` 默认只写 `<home>`、`-WriteRepoEvidence` 才写仓库。R2 实测：离线单测 153 用例/10.380 s OK、矩阵 13 组 0 失败、`review03` 对账 376/394/1060→1175/0/0、权限 126/0、`--access-only` 110/110、`preflight` 23/0/1/5；`perf_probe` 最终基线（`review03`：Q1 latest 中位 663.41ms、Q1b 显式 06-08 中位 28.17ms、Q2 中位 106.37ms；`evidence/M10/perf.md`/`perf.json`）、B10 空态筛选 34/34（`evidence/M05/m05-b10-filter-empty.json`）、DEF-05 布局标定 247/247（`<home>/tmp/qa_def05c`，见 [runbook.md](runbook.md) §11.4）、M09 终轮 `review03`（846/846、50 图非白 50/50、布局 110 项；`evidence/M09/` 50 图及报告）、M10 备份 `review03`（`backup_id=20261229T031433Z`、6.38 s）、恢复 `restore01`（终跑 `-WriteRepoEvidence` 168.32 s；`validate` 1175/0/0、`verify_permissions` 126/0、`access-only` 110/110、full verify 291/291、`restore-ui` 389/389、23 图（26 文件：23 图 + 3 文本））、M07 `m07` 终版（attempt16：1403/1403、662.17 s、8 偏差、`snapshot_batch` 回滚后 v4=12 事件/7 工单/3 周）。证据入仓 `evidence/INDEX.json` `2026-12-29T03:58:51Z`、`files=126`（另含 PNG 图；连同 `INDEX.json`、`manifest.json`，目录共 201 文件；`tests` 3 含新增 `requirements-hash-install.txt`、`autocrlf-clone.txt`）；`SHA256SUMS.txt` 与 `evidence/manifest/manifest.json` 由 `make-manifest.ps1` 生成；结论以 `REVIEW.md` 终稿为准。**独立验收记录（整改前）**作为历史归档（`独立验收报告/`）。
> **口径基准**：指标公式、分子分母、边界、零分母、迟到数据与版本规则以 [metrics.md](metrics.md) 为准；本文只写“看板上放什么、怎么操作、怎么核对、怎么重建”。
> **数据性质**：全部为合成夹具数据，不用于真实绩效评价；`fixtures/README.md` 与各夹具 `EXPECTED.md` 是数字基准。

## 1. 两张看板总览

| 看板 | 面向 | 回答的问题 | 卡片（20 张卡共用） |
|---|---|---|---|
| **主管周报** | 主管/周会 | 本周发生了什么、结果如何、是否守恒、趋势怎样、数据到哪一版 | K1–K8（8 个 KPI）+ T1、T2（2 张趋势）+ S1（守恒校验表）+ V1（版本与数据截至） |
| **跟进清单** | 主管/一线/服务台调度 | 具体处理哪几张单、为什么、清单与汇总是否一致、数据版本是否可靠 | F0（清单摘要）+ V1 + F1（超时未响应）+ F2（期末开放）+ F3（本周新增）+ F4（解决/重开明细）+ F5（期初结转）+ F6（待定）+ F7（发布与版本记录） |

**共同规则**

- **范围**：单个服务团队、多个虚构站点；只处理 `occurred_at < 数据截止点` 的事件；按发生时间归属；北京时间周（周一 00:00 至下周一 00:00，左闭右开）。
- **版本**：看板默认展示 `published_snapshot` 指向的当前发布版本；`weekly_ticket` 按 `snapshot_version` 保留旧版本。**当前 `ops_report` 的 10 个报表视图均只读当前发布版，没有“按版本参数查历史”的报表视图**；旧版追溯通过 F7 发布记录、`rollback.ps1` 切回（§6）与运维侧 `ops_dw.q_*` 对账实现。
- **筛选**：周（任意一天，归一化为周一；空或 `latest` 表示最近物化周，**首次/全新用户**）、站点（`全部`或中文站点名）、团队（`全部`或中文团队名）；两张看板使用同一套筛选语义与同一版本，**同条件数字必须一致**。注意：Metabase 0.66 服务端按“用户+看板”记忆上次筛选值（`last_used_param_values`），无参打开时前端用上次值覆盖参数默认值，验收/演示须用显式 URL 或手工显式设置（§2.1、§10 第 7 条）。
- **数据截至**：V1 同时展示数据周、数据截至（周末北京时间或部分周截止点）、完整性、当前版本、快照发布时间（北京时间）与当前数据截止点；回滚后 V1 的“快照发布时间”为回滚时刻，旧版本原始发布时间保留在 F7。
- **布局与列（阶段 3 整改）**：主管周报 K1–K8 → T1/T2 → S1 → V1；跟进清单 F0 → V1 → F1 → F2 → **F3/F4 全宽堆叠** → **F5/F6 全宽堆叠** → F7。列精简：S1 10 列（去“计算期末/差异”，保留“是否通过”），F1/F2/F3/F5/F6 各 9 列、F4 7 列；明细表以站点为主维度、省略团队列（团队筛选仍生效，站点/团队对应见 S1）；F2 省“到期时间/首响时间”（在 F1/F3/F5 交叉查看）、F5 省“首响时间/周初状态”（本明细均为周初开放，首响见 F3）。设计目标为 1366×768 下免横向滚动、S1 首响达标率与 F2 各列可见；最终卡片坐标/列宽以 `config/cards.json` 与 `sql/cards/` 为准。**已标定**（`def05cal2`，1366×768，`<home>/tmp/qa_def05c`，247/247）：S1 首响达标率 `right=1302.9`/内容右 `1303`、F2 是否待定 `right=1302.9`/`1303`，全部表 `clientWidth=scrollWidth=946`（`-full` 961）、`overflowX=0`；终轮 `review03` 全量重采已完成（两视口 1366×768/1920×1080 × admin/viewer/analyst、846/846、50 图非白 50/50、`layout_health` 110 项全过；S1/跟进 9 表 `clientWidth=scrollWidth=946`、`-full` 961、`overflowX=0`；S1 首响达标率 `right=1302.9`/内容右 `1303`、F2 是否待定 `right=1302.9`/`1303`；`-full` 图幅 1366/1920×1542（主管周报）与 1366/1920×2738（跟进清单）；API 发现 collection=5、主管周报 id=8、跟进清单 id=9），见 `evidence/M09/`（50 图及报告；`browser-qa.json` 1,366,131 B、`run.log` 98,675 B、`console-errors.json` 88,043 B、50 张截图 37.6–284 KB）。
- **只读验收**：只读查看者仅“运营验收”集合只读，可操作筛选、查看看板与运行已保存卡片，不能改卡片/看板/集合/连接，不能自助查询（adhoc）；分析维护者可经集合写权限改本集合卡片/看板，并对分析源执行 native SQL；管理员管理用户/连接/设置。

## 2. 筛选映射（两张看板通用）

### 2.1 筛选控件与语义

筛选由 `config/cards.json` 的 `filters` 生成，三张卡均以 Metabase 模板变量 `{{week}}`、`{{site}}`、`{{team}}` 注入；SQL 内全部用参数绑定，不做字符串拼接。

| 筛选 | 控件/默认值 | 逻辑映射 | 归一化/边界 |
|---|---|---|---|
| **周** | 类别输入（提示 `latest 或 2026-06-01`），参数默认 `latest`；名称“周（YYYY-MM-DD，空/latest=最近一周）”。**注意**：`default` 仅对“该用户在该看板尚无 `last_used_param_values`”时生效；无参打开时先被上次使用值覆盖 | `COALESCE(NULLIF({{week}}, ''), 'latest') IN ('', 'latest')` → 取 `MAX(v_week_dim.week_start)`（当前发布版最新物化周）；否则 `DATE_SUB(DATE({{week}}), INTERVAL WEEKDAY({{week}}) DAY)` 归一化为周一 | `2026-06-01`～`2026-06-07` 任一天 → 周 `2026-06-01`；周日 `06-07` 归本周；`06-08` 归下一周 |
| **站点** | 下拉/类别，默认 `全部`；可选 `全部`、`华东站点`、`华南站点`、`华北站点` | `全部`/空 不加限制；否则 `site_code = {{site}} OR site_name = {{site}}`（维表编码 `east/south/north`，看板筛选值用中文名） | 与团队条件同时生效（AND）；站点=`全部` 时团队可单独筛 |
| **团队** | 下拉/类别，默认 `全部`；可选 `全部`、`实施一组`、`实施二组`、`实施三组` | `全部`/空 不加限制；否则 `team_code = {{team}} OR team_name = {{team}}`（编码 `team1/team2/team3`） | 与站点条件同时生效（AND）；团队按团队名跨站点聚合 |

**参数谓词（所有卡片一致）**：

```sql
COALESCE(NULLIF({{site}}, ''), '全部') = '全部' OR s.site_code = {{site}} OR s.site_name = {{site}}
COALESCE(NULLIF({{team}}, ''), '全部') = '全部' OR s.team_code = {{team}} OR s.team_name = {{team}}
-- 周：先归一化为周一，再与 v_week_dim.week_start 等值匹配；无快照周保留空结果（由外层 COALESCE/LEFT JOIN 决定 0 或空点）
```

> 控件外观以 Metabase v0.66.3 实际界面为准；`week` 为类别输入而站点/团队带静态选项列表。验收时记录实际筛选值与版本。
>
> **筛选记忆（last_used）**：Metabase 0.66 服务端按“用户+看板”保存上次使用的筛选值（`GET /api/dashboard/:id` 返回 `last_used_param_values`）；无参打开看板时，前端用 `last_used` 覆盖参数 `default`，因此“无参打开 = 最近一周”只在全新用户/该看板尚无使用记录时成立。**验收/演示必须显式传参**，如 `http://127.0.0.1:13000/dashboard/8?week=2026-06-01&site=全部&team=全部`（`review03` 看板 ID：主管周报 8、跟进清单 9，集合 5；归档 `review01` 为 12/13；中文值按实际 URL 编码）；管理员最后一次访问请留 `?week=latest`，避免后续无参打开停在旧周。这不是参数定义缺陷，也不是数据被改写。
>
> **恢复后注意**：`last_used_param_values` 按用户+看板存于 `mb_app`，随备份/恢复保留；`restore01` 终版（从 `review03` 备份 `20261229T031433Z` 恢复）初始 admin 无参打开继承备份时点的 `week=2026-03-04`（空态场景），viewer/analyst 为 `latest`，显式 `?week=latest` 归位后恢复（详见 [uat.md](uat.md) L5 与 [runbook.md](runbook.md) §8.2.2）。终轮 `review03` 初始 API 读数为 admin 主管周报 `week=2026-03-04`、跟进清单 `week=2026-06-01`，viewer/analyst 为空（空=默认 `latest`）；脚本先显式 `?week=latest&site=全部&team=全部` 归位后再验证无参默认。`restore-ui` 精简运行（`run_id=restore01-ui`）同样先显式 `?week=latest` 归位再核对 06-01 全部、华南+三组、07-20 零分母与 03-04 空态；恢复后无参打开仍可能落到 `last_used` 记忆值，验收/演示请显式传参（`?week=latest` 或明确周起始）。

### 2.2 筛选作用范围

| 卡片组 | 周 | 站点 | 团队 | 说明 |
|---|---|---|---|---|
| 主管周报 KPI（K1–K8） | 作用 | 作用 | 作用 | 均按 `[周初,周末)` 与同一版本重算 |
| T1 最近八周新增/积压趋势 | 仅作**终点** | 作用 | 作用 | 以所选周为终点向前 8 个自然周（含）；无快照周为 NULL（空点） |
| T2 最近八周达标率趋势 | 仅作**终点** | 作用 | 作用 | 每周独立 `SUM(met)/SUM(due)`；零分母/无快照周为 NULL（不画点） |
| S1 守恒校验表 | 作用 | 作用 | 作用 | 按筛选后数据输出“全体/站点/团队”三组；全体行按筛选后全体求和 |
| V1 版本与数据截至 | 作用（决定数据周/周末北京时间） | 不作用 | 不作用 | 版本/发布时间/当前数据截止点取当前发布指针 |
| F0 清单摘要、F1–F6 明细 | 作用 | 作用 | 作用 | 明细行与摘要计数、周报 KPI 同源同筛选 |
| F7 发布与版本记录 | **不作用** | 不作用 | 不作用 | 全局指针变化审计；最新在上；当前指针列标“是/否” |

### 2.3 筛选联动与“从汇总进入清单”

- 已实现：**主管周报的 K1–K8 数值卡**点击数值（`[data-testid=scalar-value]`）后跳转到“跟进清单”看板，并自动携带相同的 `week`、`site`、`team` 筛选值（`setup_metabase.py` 通过 `click_behavior` 的 dashboard 链接与参数映射配置）。
- **S1 守恒校验表不提供点击跳转**：Metabase 0.66 OSS 下原生 SQL 表格单元格的 `click_behavior` 未生效，已从卡片配置移除 `link_to`；需要从守恒表进入清单时，手工切到“跟进清单”并选择相同筛选。
- 手工复核步骤（验收必须核对数量）：
  1. 在主管周报选定 `周=2026-06-01`、`站点=全部`、`团队=全部`，记录 KPI（v1：新增 4、期初 1、解决 2、重开 1、期末 4、首响 1/3、待定 1、超时 2）；
  2. 点击任一 KPI 数值进入跟进清单（或手工打开“跟进清单”并设置**同样的周/站点/团队**）；
  3. 核对：F0 的“期末开放”=4（A,C,D,E）、“超时未响应”=2（A,D）、“本周新增”=4（B,C,D,E）、“待定”=1（E）、“期初结转”=1（A）；F1 行数=2、F2 行数=4、F3 行数=4、F4 行数=3、F5 行数=1、F6 行数=1；
  4. 将两处筛选与数字截图/记录，作为 M02/M09 证据（`evidence/M09/browser-qa.json` 与 `evidence/M09/screenshots/` 已生成；06-01 数字见 `evidence/M02/verify-metabase-big.json`）。

## 3. 主管周报：卡片与口径

> 卡片名与 `config/cards.json`、`sql/cards/*.sql` 一致；重建后看板卡片按同配置生成。每张卡片的 SQL 见对应 `sql/cards/` 文件。

### 3.1 KPI 卡片（K1–K8，8 张标量卡）

| # | 卡片名（`sql/cards` 文件） | 口径/公式 | 展示与格式 | 空态/边界 | 06-01 周 v1 预期 | 06-01 周 v2 预期 |
|---|---|---|---|---|---|---|
| K1 | 本周新增（`K1_new_tickets.sql`） | 周内 `CREATE` 的不同工单数；重开不算新增；按 `source+ticket_id` 区分 | 整数；`COALESCE(SUM(new_tickets),0)` | 无快照/无数据周显示 0 | **4** | 4 |
| K2 | 期初积压（`K2_opening_backlog.sql`） | 周初（周一 00:00）仍开放的工单数（含更早结转） | 整数 | 无数据 0 | **1** | 1 |
| K3 | 解决次数（`K3_resolved_count.sql`） | 周内合法 `RESOLVE` 事件次数（事件数，非工单数） | 整数；标签明确“次数” | 无数据 0 | **2** | 2 |
| K4 | 重开次数（`K4_reopened_count.sql`） | 周内合法 `REOPEN` 事件次数（事件数） | 整数；标签明确“次数” | 无数据 0 | **1** | 1 |
| K5 | 期末积压（`K5_closing_backlog.sql`） | 周末（或部分周数据截止点）仍开放的工单数（含结转） | 整数 | 无数据 0 | **4**（A,C,D,E） | 4 |
| K6 | 首响达标率（`K6_first_reply_rate.sql`） | 分子=`SUM(first_reply_met)`；分母=`SUM(first_reply_due)`；展示 `分子/分母 = 百分比`（保留两位小数） | 标量字符串：`1/3 = 33.33%`；零分母显示 **暂无到期样本**，**不得显示 100%** | 零分母文案；待定单列不混入 | **1/3 = 33.33%** | **2/3 = 66.67%** |
| K7 | 待定工单数（`K7_pending.sql`） | 本周新建、未回复且截至期末未到期（与是否已解决无关；不进分母） | 整数；说明“未进分母” | 无数据 0 | **1**（E） | 1（E） |
| K8 | 超时未响应数（`K8_overdue_unreplied.sql`） | 期末仍开放、无人工回复且已到期（含结转）；等于 F1 清单行数 | 整数 | 无数据 0 | **2**（A,D） | **1**（A） |

**KPI 口径提醒**：

- K3/K4 是“事件次数”，同一工单一周内可多次解决/重开；K1/K2/K5/K7/K8 是“工单数”。
- K6 的分子/分母必须与筛选后的样本一致；**汇总率=总分子/总分母**，不是各分组平均；不得把待定计入分母。
- 旧周结转 A 不进本周 K6 分母，但进 K8；补录 D 的回复只改变 K6 分子与 K8，不改变 K5。
- 零分母（如 `pending` 周 `2025-12-01`）必须显示“暂无到期样本”；K6 不得用 `1`、`100%`、`0%` 代替。
- K1–K8 数值卡可点击跳转跟进清单并携带当前筛选；跳转目标为“跟进清单”看板。S1 不跳转（§2.3）。

### 3.2 趋势卡片（T1、T2）

| # | 卡片名（文件） | 口径 | 图形/轴/图例 | 空态与零分母 | 备注 |
|---|---|---|---|---|---|
| T1 | 最近八周新增与积压趋势（`T1_trend_volume.sql`） | `WITH RECURSIVE` 生成以所选周为终点的 8 个自然周（含）；每周 `SUM(new_tickets)` 与 `SUM(open_at_end)`；站点/团队过滤生效；无快照周输出 NULL | 折线（`display=line`）；X=周起始 `YYYY-MM-DD`（北京时间周一）；Y=工单数；序列“新增工单”“期末积压”；开启数值标签 | 无快照周为 NULL 空点（不画 0 点）；早于首个快照的周同为 NULL | 与 K1/K5 同周同筛选一致；周只决定终点 |
| T2 | 最近八周首响达标率趋势（`T2_trend_rate.sql`） | 同一 8 周窗口；**每周独立** `ROUND(SUM(first_reply_met)*100.0/NULLIF(SUM(first_reply_due),0),2)`；不跨周合并 | 折线；X=周起始；Y=首响达标率（%），范围 0–100；开启数值标签 | 零分母周或无快照周为 NULL（不画点，不补 0%/100%） | 与 K6 同周同筛选一致；NULL 不绘制 |

**趋势对账**：所选周的 T1 新增 = K1，T1 期末积压 = K5；T2 该周值 = K6 的百分比；若不一致，优先查趋势窗口/筛选映射/版本过滤。用 `golden`+`late` 时：05-25 周新增 1、期末 1、达标率 `0/1 = 0.00%`；06-01 周 v1 新增 4、期末 4、达标率 `1/3 = 33.33%`，v2 达标率 `2/3 = 66.67%`。

### 3.3 守恒校验表（S1）

| 项 | 说明 |
|---|---|
| 卡片 | `S1 站点/团队守恒校验表`（`S1_conservation.sql`，`display=table`，不配置点击跳转） |
| 实现（阶段 3 整改） | 采用性能探针 V10：单 `base` 聚合一次算出 9 组基础计数 + 周条件下推（显式周用可下推的字面量周表达式，`latest` 用标量子查询），结果与原实现逐行一致；为适配 1366px 视口，输出精简为 10 列（去“计算期末”“差异”两列，数值口径不变）；整改后 Q1 `latest` 中位 **663.41 ms**（旧 12 列同窗口基线 1876.4 ms→2.83×）、Q1b 显式 06-08 中位 **28.17 ms**（旧基线 1859.78 ms→66.02×），见 `evidence/M10/perf.md`；整改前基线 1845.5 ms 仅作归档对照 |
| 行 | 三组 `UNION ALL`：`全体`、`站点：<站点名>`（按 `site_code,site_name` 分组）、`团队：<团队名>`（按 `team_code,team_name` 分组）；排序 `全体 → 站点（display_order）→ 团队（display_order）`；不做站点×团队交叉 |
| 列 | 共 **10 列**：分组、期初、新增、解决次数、重开次数、期末、是否通过、达标分子、到期分母、首响达标率；`是否通过`=“是”当且仅当 差异=`期末−(期初+新增−解决+重开)`=0（差异公式见 SQL 注释与卡片描述，不单独成列）；原 12 列中的“计算期末”“差异”已去（DEF-05，1366 宽免横向滚动）；列宽/显示以 `sql/cards/S1_conservation.sql` 与 `config/cards.json` 为准；1366×768 布局标定（`def05cal2`）确认首响达标率列可见（`right=1302.9`/内容右 `1303`）；终轮 `review03` 已重采（`layout_health` 110 项全过，S1 首响达标率 `right=1302.9`/内容右 `1303`，S1 `clientWidth=scrollWidth=946`、`overflowX=0`；`evidence/M09/`） |
| 口径 | 与 KPI 同版本/同筛选/同周；达标率=`SUM(met)/SUM(due)`，到期分母=0 显示“暂无到期样本”；不得对分组率求平均 |
| 空态 | 无数据周：`全体` 行出现且各项 0、是否通过=是（差异=0）、首响达标率“暂无到期样本”；站点/团队分组无行（筛选无匹配同理） |
| 06-01 周（v3/big，补录后口径） | 全体：`1 + 4 − 2 + 1 = 4`，是否通过=是（差异=0）；逐站点/团队 7 行已在 M09 页面与 API 核对一致（归档读取为整改前 12 列；整改后 10 列行数与数值不变）（`evidence/M09/browser-qa.json`）：华东 1+2−1+0=2（首响 1/1=100.00%）、华南 0+1−0+0=1（1/1=100.00%，big 含 D 回复）、华北 0+1−1+1=1（0/1=0.00%）；团队一组 1+2−1+0=2（1/1）、二组 0+1−1+1=1（0/1）、三组 0+1−0+0=1（1/1）；全体 2/3=66.67%。golden-only v1 口径为 1/3=33.33%（华东 1/1、华南 0/1、华北 0/1）；该口径由 `evidence/M02/` 导入/对账与 `validate --fixture golden`（376/0）覆盖，06-01 页面截图为 big 补录后口径（2/3），未单独采集 v1 界面。 |
| 失败含义 | `是否通过` 出现“否”（差异非 0）即候选版本不应发布（导入时 `load.py` 对账会拒绝候选并记 `RECONCILIATION_FAILED`）；看板出现“否”应停用并排查排序、边界、非法转换、重复计数、版本混用、视图过滤 |

### 3.4 版本与数据截至（V1）

| 字段（列名） | 示例/说明 | 数据来源 |
|---|---|---|
| 当前版本 | 如 `v1`、`v2`（`CONCAT('v', snapshot_version)`） | `v_published_status` ← `published_snapshot` |
| 数据周 | 所选周的 `week_label`；无快照周显示 `<YYYY-MM-DD>（该周无快照）` | `v_week_dim`（按当前发布版 LEFT JOIN） |
| 数据截至（北京时间） | 完整周=`周末 00:00`；部分周=`data_cutoff`（如 pending 周 `2025-12-07 23:30`）；无快照周 `—` | `v_week_dim.period_end_local` |
| 完整性 | 如“完整周/部分周”文案（`completeness_text`）；无快照周“该周无快照” | `v_week_dim` |
| 快照发布时间（北京时间） | 当前指针版本的 `published_at_local`；回滚后为回滚时刻（原发布时间见 F7） | `v_published_status` ← `published_snapshot.published_at_utc` |
| 当前数据截止点（北京时间） | 当前发布版本的 `data_cutoff`（全数据集截止点，可能晚于所选周周末） | `v_published_status.data_cutoff_text` |

**显示要求**：数据周/数据截至、快照发布时间、版本号必须同时可见；发布/回滚记录见 F7。v1/v2/v3 的实际发布时间已回填（见 §5）；回滚实跑在 M07 独立实例 `m07` 上完成（`ROLLBACK 3→2` 于 08:31:08Z、`2→1` 于 08:31:27Z，actor `m07-drill`；`snapshot_log` 见 `evidence/M07/m07-snapshot-log.json`），但未单独截回滚后页面，回滚语义由 `src/snapshot.py` 与 `002_snapshot_log.sql` 定义、由接口/视图断言验证（见 §6、§11）。

### 3.5 20 张卡片与视图对应（已落地）

`ops_report` 共 10 个视图（全部 `DEFINER='ops_view_owner'@'127.0.0.1'`、`SQL SECURITY DEFINER`、按当前发布指针、仅授 `bi_reader`）：`v_published_status`、`v_week_dim`、`v_weekly_summary`、`v_followup_list`、`v_pending_list`、`v_ticket_timeline`、`v_event_detail`、`v_weekly_new_list`、`v_opening_list`、`v_snapshot_log`。

| 卡片 | 文件 | 来源视图/表 | 说明 |
|---|---|---|---|
| K1–K8 | `K1…K8_*.sql` | `v_weekly_summary` | 同筛选下聚合；`v_weekly_summary` 按 `(week, site, team)` 分组且无全体行，卡片必须再聚合；达标率用 `SUM(met)/SUM(due)` |
| T1、T2 | `T1_trend_volume.sql`、`T2_trend_rate.sql` | `v_week_dim` + `v_weekly_summary` | 递归 8 周；无快照/零分母为 NULL |
| S1 | `S1_conservation.sql` | `v_weekly_summary` | 全体/站点/团队三组再聚合；守恒与达标率列 |
| V1 | `V1_version_and_cutoff.sql` | `v_published_status` + `v_week_dim` | 版本、数据周、数据截至、完整性、发布时间、当前截止点 |
| F0 | `F0_summary_strip.sql` | `v_weekly_summary` | 七项摘要 |
| F1 | `F1_overdue_list.sql` | `v_followup_list`（`is_overdue_unreplied=1`） | 超时未响应清单 |
| F2 | `F2_open_at_end_list.sql` | `v_followup_list`（视图已 `open_at_end=1`） | 期末开放工单 |
| F3 | `F3_weekly_new_list.sql` | `v_weekly_new_list`（`is_new=1`） | 本周新增明细 |
| F4 | `F4_resolve_reopen_events.sql` | `v_event_detail`（`event_type IN ('RESOLVE','REOPEN')`，按 `week_start`） | 解决/重开事件明细 |
| F5 | `F5_opening_list.sql` | `v_opening_list`（`open_at_start=1`） | 期初结转明细 |
| F6 | `F6_pending_list.sql` | `v_pending_list`（`is_first_reply_pending=1`） | 待定工单；`v_pending_list` 已含 `open_at_end`，`last_status_text` 按 `open_at_end` 输出“开放/已解决”；`has_reply_text` 恒为“否”（待定定义即 `first_reply IS NULL`） |
| F7 | `F7_publish_log.sql` | `v_snapshot_log`（`log_id DESC`） | 发布与回滚记录；不带筛选参数 |

> `ops_dw` 的 5 个质量视图（`q_conservation`、`q_version_summary`、`q_batch_summary`、`q_rate_totals`、`q_ticket_meta`）覆盖所有版本，仅供运维/验收对账；**不授 `bi_reader`，看板卡片不访问 `ops_dw`**。`v_ticket_timeline`/`v_event_detail` 已按事件批次 `snapshot_version <= 当前指针` 且 `occurred_at_utc <= 当前 cutoff` 做成员过滤：迟到数据只出现在引入它的版本及之后版本。

## 4. 跟进清单：卡片与口径

> **列与布局（阶段 3 整改）**：明细表统一以站点为主维度、省略“团队”列（团队筛选仍生效；站点/团队对应见主管周报 S1），列数：F1 9、F2 9、F3 9、F4 7、F5 9、F6 9；F3（本周新增）与 F4（解决/重开明细）全宽堆叠，F5（期初结转）与 F6（待定）全宽堆叠。F2 省“到期时间/首响时间”（可在 F1/F3/F5 交叉查看），F5 省“首响时间/周初状态”（本明细全部为周初开放，首响见 F3），F4 无团队列。目标 1366×768 免横向滚动；具体列宽/坐标以 `config/cards.json` 与 `sql/cards/` 为准；终轮 `review03` 已复核（`1366×768`/`1920×1080` 常规 34/34、`-full` 21/21；S1 与跟进 9 表 `clientWidth=scrollWidth=946`、`-full` 961、`overflowX=0`、无 `clippedHeaders`/`clippedCells`；`evidence/M09/`）。

### 4.1 清单摘要（F0）

列固定七项：期末开放、超时未响应、本周新增、待定、期初结转、解决次数、重开次数。

| 字段 | 口径 | 06-01 周 v1 | 06-01 周 v2 | 备注 |
|---|---|---:|---:|---|
| 期末开放 | 期末仍开放的工单数 | 4 | 4 | 与 K5 一致 |
| 超时未响应 | 期末开放、无首响、已到期 | 2 | 1 | 与 K8、F1 行数一致 |
| 本周新增 | 周内 `CREATE` 的不同工单数 | 4 | 4 | 与 K1、F3 行数一致 |
| 待定 | 本周新建未回复且未到期 | 1 | 1 | 不进首响分母；与 K7、F6 行数一致 |
| 期初结转 | 周初开放的工单数 | 1 | 1 | 与 K2、F5 行数一致 |
| 解决次数 | 周内 `RESOLVE` 事件数 | 2 | 2 | 与 K3、F4 解决行数一致 |
| 重开次数 | 周内 `REOPEN` 事件数 | 1 | 1 | 与 K4、F4 重开行数一致 |

### 4.2 超时未响应清单（F1，核心清单）

列（9 列）：工单代号、站点、优先级、创建时间、到期时间、积压时长、超时长度、是否已响应、最后状态（时间均为北京时间；`ticket_code = source:ticket_id`）。已省略“团队”列（DEF-05，1366 宽免横向滚动）；团队筛选仍生效，站点/团队对应见主管周报 S1 守恒表。

| 列 | 口径/格式 | 说明 |
|---|---|---|
| 工单代号 | `CONCAT(source, ':', ticket_id)` | 跨来源同号天然区分 |
| 站点 | 工单属性（`site_name`） | 明细以站点为主维度；团队筛选仍生效但不单独显示列 |
| 优先级 | P1/P2 | 排序：P1 先于 P2 |
| 创建时间 / 到期时间 | 北京时间 `YYYY-MM-DD HH:mm`；到期=创建+60/240 分钟 | 由 UTC 转换一次 |
| 积压时长 | `周末边界（或部分周 period_end）− 创建时间` | 按创建时间算（`backlog_age_text`） |
| 超时长度 | `period_end − 到期时间` | 仅超时未响应行有值；用于同优先级内降序 |
| 是否已响应 | 否（清单定义要求无人工回复） | 保留列便于核对“为什么在此清单” |
| 最后状态 | 开放（期末仍开放） | 与“无首响、已到期”共同定义清单 |

**排序**：`priority ASC`（P1 在前）→ `overdue_minutes DESC`（超时长度降序，截至 `period_end`）→ `created_at_utc ASC` → `ticket_code ASC`。**行数**：F1 行数应等于 K8（必要时看板表格分页仅影响展示，不影响总数）。

**06-01 周 v1**：A（P1，超时 169.0h）、D（P1，超时 86h）→ 2 行；**v2**：仅 A（169.0h）→ 1 行。

**不在此清单但易混淆的工单**：

- C：有首响（晚 1 分钟），且已重开 → 在 F2 期末开放，不在本清单；
- D（v2）：已补录首响 → 移出本清单，但在 F2 继续跟进；
- E：未到期 → 待定（F6），不在本清单；
- B：已解决 → 不在本清单；
- 已解决但未回复且已到期的工单：不满足“期末仍开放”，不在本清单，但在首响分母中计为未达标（见 metrics §3.6）。

### 4.3 期末开放工单（F2）

| 项 | 说明 |
|---|---|
| 口径 | `v_followup_list` 全表（`open_at_end=1`），含结转与本周新增/重开未解决 |
| 列 | 共 9 列：工单代号、站点、优先级、创建时间、是否已响应、最后状态、积压时长、是否超时未响应、是否待定；已省略“团队”“到期时间”“首响时间”（团队筛选仍生效；到期/首响时间在 F1/F3/F5 交叉查看） |
| 排序 | `priority ASC`、`backlog_age_minutes DESC`、`ticket_code ASC` |
| 06-01 周 v1/v2 | **4 行：A、C、D、E** |
| 用途 | 积压构成与闭环跟踪；C（已回复未解决/重开）与补录后的 D（已回复未解决）都应在 F2 跟踪 |

### 4.4 本周新增明细（F3）

| 项 | 说明 |
|---|---|
| 口径 | `v_weekly_new_list`（`is_new=1`）：`CREATE` 发生在 `[周初, 周末)` 的工单；跨来源同号分别列出；不因重开重复列出 |
| 列 | 共 9 列：工单代号、站点、优先级、创建时间、到期时间、首响时间、是否已响应、首响结果（达标/不达标/待定/—）、期末状态（开放/已解决）；已省略“团队”列（团队筛选仍生效） |
| 排序 | `priority ASC`、`created_at_utc ASC`、`ticket_code ASC` |
| 06-01 周 | **B、C、D、E**（4 行；F 在 `06-08 00:00` 创建，属下一周，不出现） |
| 用途 | 核对新增数；看每张新建单的到期/首响/期末状态；F3 中“达标”行数=K6 分子，“达标+不达标”行数=K6 分母，“待定”行数=K7 |

### 4.5 本周解决/重开明细（F4）

| 项 | 说明 |
|---|---|
| 口径 | `v_event_detail` 中 `event_type IN ('RESOLVE','REOPEN')` 且 `week_start` = 所选周的事件；按发生时间归周（北京时间周一 00:00 起）；逐条事件列出，不合并成工单 |
| 列 | 共 7 列：工单代号、站点、优先级、事件类型（解决/重开）、发生时间（北京时间）、事件编号、引入版本；无团队列（团队筛选仍生效） |
| 排序 | `occurred_at_utc ASC`、`ticket_code ASC`、`event_id ASC` |
| 06-01 周 | 解决：B（`06-01 02:00`）、C（`06-02 12:00`）；重开：C（`06-03 09:00`）→ 共 3 行（解决 2 + 重开 1） |
| 用途 | 解释 K3/K4 的“次数”；核对守恒；C 的“解决→重开”是守恒与首响不重置的样例 |

### 4.6 期初结转明细（F5）

| 项 | 说明 |
|---|---|
| 口径 | `v_opening_list`（`open_at_start=1`）：周初状态为 OPEN 的工单（创建早于周初、周初前最后状态事件为 CREATE/REOPEN）；含更早周结转 |
| 列 | 共 9 列：工单代号、站点、优先级、创建时间、到期时间、周初已积压（`week_start − created_at`）、是否已响应、期末状态、是否超时未响应；已省略“团队”“首响时间”“周初状态”（团队筛选仍生效；本明细全部为周初开放，故省周初状态；首响时间见 F3） |
| 排序 | `priority ASC`、`created_at_utc ASC`、`ticket_code ASC` |
| 06-01 周 | **A**（05-31 22:00 创建；期末仍开放；无首响；至 06-08 00:00 超时 169.0h） |
| 用途 | 解释“期初积压=1”；与守恒 K2 一致 |

### 4.7 待定工单（F6）

| 项 | 说明 |
|---|---|
| 口径 | `v_pending_list`（`is_first_reply_pending=1`）：本周新建、无首响、`due > period_end`（与是否已解决无关；不进首响分母、不进超时清单） |
| 列 | 共 9 列：工单代号、站点、优先级、创建时间、到期时间、积压时长、距到期剩余（`period_end → due`，按小时/分）、是否已响应、最后状态；已省略“团队”列（团队筛选仍生效） |
| 排序 | `due_at_utc ASC`、`ticket_code ASC` |
| 06-01 周 | E（1 行）；`pending` 周 `2025-12-01` 为 2 行 P2 待定 |
| 状态列实现 | `v_pending_list` 已新增 `open_at_end`；`last_status_text = CASE WHEN open_at_end=1 THEN '开放' ELSE '已解决' END`，`has_reply_text` 固定“否”（待定定义保证无回复）。F6 当前列不单独输出 `open_at_end`，以“最后状态”派生展示；`big` 态 `v_pending_list` 共 38 行，全部为“开放”。如需核对期末状态，仍可与 F2/`v_weekly_summary` 交叉验证 |

### 4.8 发布与版本记录（F7）

| 列 | 说明 |
|---|---|
| 时间 | `snapshot_log.created_at_utc` 转北京时间（页面与导出均为北京时间），精确到秒 |
| 动作 | `action_text`，如 `PUBLISH v1 -> v2`、`ROLLBACK v2 -> v1`；首发（`from_version` 为 NULL）显示 `PUBLISH 初始发布 -> v1`，不出现 `v-` |
| 目标数据截至 | `to_version` 的数据截止点（北京时间） |
| 夹具 / 操作者 / 说明 | `import_batch.fixture_name`、`actor`、`reason`（回滚原因/导入说明） |
| 当前指针 | 该行 `to_version` 是否等于当前 `published_snapshot`（是/否） |

**排序**：`log_id DESC`（最新在上）；**不随**周/站点/团队筛选变化。**对账**：每次成功导入（PUBLISH）或回滚（ROLLBACK）各新增一条；重复/坏批/失败不产生 PUBLISH；当前指针恰有一行“是”。

### 4.9 已落地 SQL 对应

F0–F7 全部已落地，无缺口：F0←`v_weekly_summary`、F1←`v_followup_list`（`is_overdue_unreplied=1`）、F2←`v_followup_list`、F3←`v_weekly_new_list`、F4←`v_event_detail`、F5←`v_opening_list`、F6←`v_pending_list`（含 `open_at_end`；最后状态按 `open_at_end` 输出“开放/已解决”）、F7←`v_snapshot_log`、V1←`v_published_status`+`v_week_dim`。视图定义见 `sql/views/001_report_views.sql`、`sql/views/002_followup_views.sql`。

## 5. 06-01 周看板对账表（验收用）

| 项 | v1（golden 首批） | v2（再导入 late 补录 D） | 回滚到 v1 后 |
|---|---|---|---|
| 数据周 | `2026-06-01` | 同左 | 同左 |
| 数据截至 | `2026-06-08 00:00` 北京时间 | 同左 | 同左 |
| 版本 / 快照发布时间 | v1 / 2026-12-28 14:04:15 | v2 / 2026-12-28 14:04:29 | v1 / 回滚时刻（M07 实测 `ROLLBACK 3→2` 08:31:08Z、`2→1` 08:31:27Z；`review01` 未回滚） |
| 新增 / 期初 / 解决 / 重开 / 期末 | 4 / 1 / 2 / 1 / 4 | 4 / 1 / 2 / 1 / 4 | 4 / 1 / 2 / 1 / 4 |
| 首响达标率 K6 | **1/3 = 33.33%** | **2/3 = 66.67%** | 1/3 = 33.33% |
| 待定 K7 / F6 | 1（E） | 1（E） | 1（E） |
| 超时未响应 K8 / F1 行数 | 2：A、D | 1：A | 2：A、D |
| 期末开放 F2 | 4：A、C、D、E | 4：A、C、D、E | 4：A、C、D、E |
| 本周新增 F3 | 4：B、C、D、E | 4：B、C、D、E | 4：B、C、D、E |
| 解决/重开 F4 | B 解决、C 解决、C 重开（3 行） | 同左 | 同左 |
| 期初结转 F5 | 1：A | 1：A | 1：A |
| 守恒（全体） | 1+4−2+1=4 | 1+4−2+1=4 | 1+4−2+1=4 |
| 发布/回滚记录 F7 | `PUBLISH 初始发布 -> v1` | 追加 `PUBLISH v1 -> v2` | 追加 `ROLLBACK v2 -> v1`；当前指针 v1；原 v1 PUBLISH 行保留 |

> 实际快照发布时间：终版 `review03` 的 v1=`PUBLISH 初始发布 -> v1`（导入完成约 2026-12-28 22:31:52 UTC+8）、v2=`PUBLISH v1 -> v2`（约 22:32:05）、v3=`PUBLISH v2 -> v3`（约 22:32:06），见 `evidence/M02/import-golden-20261228T143152Z.json`/`import-late-20261228T143205Z.json`/`import-big-20261228T143206Z.json`（`finished_at_utc` 10:32:35Z/10:32:36Z/10:32:37Z）；归档 `review01` 为 14:04:15/14:04:29/14:04:31。终轮看板 ID 为 8/9。**回滚实跑在 M07 独立实例 `m07` 上验证（终版 attempt16：`ok=true`、1403/1403、662.17 s、8 偏差；`evidence/M07/m07-summary.json`）**：`rollback 3→2`（late）→ `validate late` 488/0、`verify --expect late` 343/343；`rollback 2→1`（golden）→ `validate golden` 488/0、`verify --expect golden` 352/352；`snapshot_log` 最终 6 行（#1 PUBLISH None→1；#2 PUBLISH 1→2；#4 PUBLISH 2→3；#5 ROLLBACK 3→2 v2；#6 ROLLBACK 2→1 v1；#7 PUBLISH 1→4 v4；#3 为空号，`before_commit` 崩溃事务自增消耗后回滚；actor `m07-drill`、`batch_id=null`），`v_published_status`/API 断言一致（`evidence/M07/`）；`review03` 本身保持 v3，未运行 `rollback.ps1`，无回滚时刻与回滚后画面（上表“回滚后”列是语义说明，M07 已验证其数字）；golden-only v1（1/3）由 `validate golden`（`review03` 376/0；`m07` 391/0）与 M07 `verify --expect golden`（352/352）覆盖、无独立页面截图；06-01 数字与 S1 10 列 7 行已在终轮 `review03` 两个视口页面核对（`evidence/M09/browser-qa.json`），06-01 画面为 big 的补录后口径（2/3）。S1 拆分与 06-01 数字已由 `evidence/M02/verify-metabase-big.json` 验证（`ok=true`，291/291 项通过，其中 06-01 周：F2=4、F5=1、F3=4、F4=3、F6=1、F1=1、S1=7 行→10 列）。
>
> **`big` 夹具实测关键值（`evidence/M02/verify-metabase-big.json`，291/291 项通过）**：`latest`（2026-07-20 部分周，全部/全部）：F2=4181、F5=4180、F3=1、F4=0、F6=1、F1=1473、S1=7 行、T1/T2 各 8 行；全体守恒 `4180 + 1 − 0 + 0 = 4181`，达标率“暂无到期样本”；06-01 周保持 golden+late 口径（新增 4、期初 1、解决 2、重开 1、期末 4、达标 2/3=66.67%、待定 1（E）、超时 A 1 行）；06-08 部分周新增 1759（F3=1759、F1=251、F2=704、F4=1059、F6=7）；无快照周 03-02 全部计数 0/空、S1 仅 1 行全体零值。

## 6. 旧版可追溯与版本切换

看板默认只展示当前发布版本（`published_snapshot` 指针）。旧版可追溯的三条路径及当前实现：

1. **F7 发布与版本记录**：`snapshot_log` 已落地（`sql/migrations/002_snapshot_log.sql`），记录每次 PUBLISH/ROLLBACK 的时间、from/to 版本、actor、reason、批次；`v_snapshot_log` 只读展示，不含旧版业务明细。
2. **`rollback.ps1` 切回旧版本**：`scripts/rollback.ps1 -RunId <id> -ToVersion <N> [-Actor <name>] [-Reason <text>] [-DbPort] [-Json]`（参数以 README 为准）→ `src/snapshot.py` 在导入锁内把目标旧版本置 `published`、原当前版本置 `superseded`，`published_snapshot` 指向旧版本并把 `published_at_utc` 更新为回滚时刻，`snapshot_log` 追加 `ROLLBACK`（`from_version`=原当前、`to_version`=目标、`batch_id` 为空）。**不删除事件、不改 `snapshot_batch`、不重写历史 `weekly_ticket`**；`snapshot_version.status` 只有 `published`/`superseded`（无 `ROLLED_BACK`）。回滚后看板 V1 显示旧版本、旧数据与回滚时刻；原 PUBLISH 时间仍可在 F7 查到。
3. **历史版本报表视图**：**当前未提供**。10 个 `ops_report` 视图均只读当前指针；旧版明细不可在 `bi_reader` 权限下直接查询。运维/验收可在 `ops_dw` 用 `q_version_summary`/`q_conservation`/`q_batch_summary`（覆盖所有版本，不授 `bi_reader`）或经 `ops_migrate` 查询 `weekly_ticket WHERE snapshot_version=N` 核对。`v_ticket_timeline`/`v_event_detail` 通过 `JOIN snapshot_batch` 取当前指针版本批次集合的事件，**不是**任意旧版本查询接口。

**回滚后再导入（`snapshot_batch` 版本成员，阶段 3 整改）**：新导入以当前指针版本的 `snapshot_batch` 批次集合为基、加入本批事件，生成新版本（版本号 = 当前最大版本 + 1）并追加 PUBLISH；被回滚版本的批次不参与，其事件不复活。`m07` 实测：回滚 `v3→v1` 后导入 `rollback_extra` 1 行新单 → v4 成员仅 golden 11 事件 + 1 行 = **12 事件 / 7 工单 / 3 周**（05-25、06-01、06-08，cutoff `2026-06-08 09:00` 北京；`ticket_event` 物理表仍保留 29827 行旧批审计；视图按 `snapshot_batch` 只暴露 batch 2+9）。v4 读数：**06-01** 保持 `1/3 = 33.33%`、超时 [A,D]、待定 1（E），D 回复不复活；**06-08** 期初 4（A,C,D,E）、新增 2（F、EXTRA-1）、解决 0、重开 0、期末 6、首响达标 `0/1 = 0.00%`（仅 F 进分母）、待定 1（EXTRA-1，due 13:00）、超时未响应 4（A,D,E,F）；F 到期未回复（overdue=1、pending=0、`last_status=开放`），E 在 cutoff 09:00 已到期仍开放无回复进入超时（非本周新增）；`v_followup_list` 06-08 共 6 行（A,C,D,E,EXTRA-1,F）、`v_pending_list` 仅 `helpdesk:EXTRA-1`、`v_ticket_timeline`/`v_event_detail` 06-08 仅 F 与 EXTRA-1 2 行。旧版本继续保留为 superseded。

**操作注意**：rollback 是生产式操作，需主管/数据维护员确认并记录原因；回滚后核对 KPI、F1/F2、V1、F7 四者一致。

## 7. 空态与边界场景（必须逐项核对）

| 场景 | 操作 | 预期 |
|---|---|---|
| 零分母（`pending` 周 `2025-12-01`） | 周筛选选该周；站点/团队=全部 | V1：数据截至 `2025-12-07 23:30`（部分周）；KPI：新增 2、期初 0、解决 0、重开 0、期末 2；K6 显示 **“暂无到期样本”**（不显示 100%/0%）；K7 待定 2；K8 超时 0；S1 全体 0+2−0+0=2 通过、达标率“暂无到期样本”；F0：期末开放 2、超时 0、本周新增 2、待定 2、期初 0、解决 0、重开 0；F1 空态；F2 2 行（P2）；F3 2 行，首响结果“待定”；F6 2 行；趋势该周无分母点/空点；F7 显示历史 |
| 无数据周（如仅导入 golden+late 后选 `2026-06-15`） | 周筛选选一个无快照周 | K1–K5/K7/K8=0；K6“暂无到期样本”；S1 仅“全体”零行、是否通过=是（差异=0）、达标率“暂无到期样本”；V1：当前版本仍显示当前版本，`数据周=2026-06-15（该周无快照）`、`数据截至=—`、`完整性=该周无快照`；F0 全 0；F1–F6 空态（“暂无记录”/空表）；F7 仍显示历史；不报错/白屏 |
| 跨周边界 F | 选 `2026-06-01` 周 | F（`06-08 00:00` 创建）不出现在新增/期末/待定/清单；选 `2026-06-08` 周才出现（`boundary` 夹具中 cutoff 恰为周一 00:00 时，06-08 作为部分周物化，period_end=cutoff） |
| 筛选无匹配（如选择不存在的站点） | 选该值 | 卡片 0/空态；S1 仅全体零行；不报错；切回“全部”恢复 |
| 回滚到旧版 | rollback 后刷新 | V1 显示旧版本/旧数据/回滚时刻；F7 含 ROLLBACK 且“当前指针”只在目标版本行=是；再导入后新版本生效 |
| 当前无数据/未导入 | 全新环境尚未导入任何夹具 | 卡片空态/0，K6“暂无到期样本”；F7 空；V1 可能无行（视 `v_published_status` 无记录）；不显示编造数字；无快照周实测界面见 `evidence/M09/`（03-04 空态，K 卡 0/空、V1 该周无快照、F0 全 0、F1–F6 0 行、F7 3 行） |

> 零分母必须显示“暂无到期样本”是硬要求；空态表格在 Metabase 中可能显示为空表或“暂无结果”，独立验收记录已核对界面；B10 空态筛选（`review03`、34 检查）、07-20 零分母与 03-04 无快照空态已在终轮 `review03` 复核：07-20 K6=`暂无到期样本`、K7=1、K8=1473；03-04 K 卡 0/空、V1 该周无快照、F0 全 0、F1–F6 0 行、F7 3 行（`evidence/M09/`）。

## 8. 操作步骤（按角色）

### 8.1 只读查看者（M08/M09 验收视角）

1. 用只读查看者测试账号（`viewer@service-ops.local`，凭据在 `<home>/secrets/metabase_users.json`，由 lead/管理员保管）在独立浏览器会话登录；确认能看到“运营验收”集合与两张看板；看不到未授权集合/其他数据库。
2. 打开“主管周报”：**用显式 URL 或手工设置** `周=2026-06-01`、`站点=全部`、`团队=全部`（无参打开可能沿用该用户上次筛选，见 §2.1）；核对 §3/§5 的 v1 或当前版本数字；确认无“编辑/新建查询”入口可用。
3. 尝试：编辑卡片/看板、新建问题/自助 SQL、修改数据源/连接、访问其他集合、查看数据库元数据 → 应被拒绝（原生查询 403、query-builder 400/403、`GET /api/database` 返回空/不含分析源以外库；以 `verify-permissions.ps1` 与独立验收/整改后复验记录为准）。已保存卡片在只读组 `view-data=unrestricted` + `create-queries=no` 下可正常运行。
4. 切到“跟进清单”：设置相同筛选；核对摘要与清单行数（§4/§5）；滚动/横向查看长字段；在 1366×768 与 1920×1080 两视口复测。
5. 检查浏览器控制台无关键错误；截图/记录筛选、版本、数据截至、数字与证据路径（M09 已生成两视口 50 张截图与 `browser-qa.json`，控制台/HTTP 异常分类见 `evidence/M09/console-errors.json`）。

### 8.2 分析维护者（`analyst@service-ops.local` 测试账号）

1. 在授权集合内进入卡片/看板编辑；确认只能改本集合卡片/看板（经集合写权限），不能改管理员/连接设置/全局权限，不能访问未授权集合。
2. 修改示例：仅调整卡片标题/说明/图形格式，保存后刷新；确认数字口径未变（不得为迎合截图改 SQL 口径）。
3. 维护者可对分析源（`ops_report`）运行 native SQL/临时查询；直连 MySQL 写 `ops_dw`/`ops_report` 被拒（`bi_reader`/`ops_loader` 权限边界，见 runbook/verify-permissions）。
4. 如需改口径：先更新 `metrics.md`/验收并复算，再改 SQL/卡片；保留前后对比。
5. 重建看板按 §9（`setup-metabase.ps1`）；不要直接改 `mb_app` 元数据表。
6. 记录修改内容、前后截图、权限测试结果（M08）与证据。

### 8.3 管理员/数据维护员

1. 启动/停止实例、导入/备份/恢复/回滚见 [runbook.md](runbook.md)；导入后在看板刷新并核对版本/数据截至变化。
2. 分析源由 `setup-metabase.ps1` 自动创建/更新：名称“服务工单运营分析（ops_report 只读）”、engine=mysql、host=127.0.0.1、端口=实例 DB 端口、dbname=`ops_report`、user=`bi_reader`、`additional-options=allowPublicKeyRetrieval=true`；**不用管理员连接**；自动同步结构。首次初始化（管理员、站点设置、集合、卡片、看板、角色与集合/数据权限）均由脚本完成，无需手工 UI 初始化。
3. 维护集合/组/用户：确保 `All Users` 不泄漏写/自助权限（并集）；只读查看者仅“运营验收”集合只读；维护者仅授权集合写；权限固化由 `setup-metabase.ps1` 默认执行（`-SkipAccess` 可跳过），复核用 `verify-permissions.ps1`。
4. 看板重建/升级后复跑：M02/M04/M05/M08/M09 对应检查；保存证据（M09 已生成两视口 50 张截图、`evidence/M09/browser-qa.json` 与 `console-errors.json`）。

### 8.4 日常查看/周会使用

1. 打开“主管周报”，先看 V1 数据截至/版本/快照发布时间；确认是否为当前发布版本（如刚补录，核对 F7）。
2. 选择周/站点/团队（首次/演示建议用显式 URL，避免无参打开沿用上次筛选）；看 KPI 与 S1 守恒表；看 T1/T2 趋势；识别超时未响应数。
3. 点击 KPI 数值进入“跟进清单”（或手工切同筛选），按 F1 超时未响应 → F2 期末开放（已回复未解决）顺序处理；记录优先工单、依据、责任角色与下周复查（见 `weekly-review.md`）。
4. 若数字与清单不一致或版本可疑：停止据此决策，按 §7/runbook 排查；保留截图。

## 9. 重建步骤（`setup-metabase.ps1`）

> 看板是“可重建配置”，不是手工一次性产物；重建通过 Metabase HTTP API 完成，不直接改 `mb_app` 元数据表。`src/setup_metabase.py` 对集合复用、数据库/卡片按名称 upsert；看板每次删除后重建（看板 ID/URL 可能变化，筛选参数 ID 每次生成），因此重建后以脚本输出/报告中的新 URL 为准。

### 9.1 前置条件

1. 实例已启动且健康：`preflight.ps1`、`start.ps1 -RunId <id>`（`start` 自动 `migrate apply`）；仅回环监听；`mb_app` 正常；未误用 H2。脚本需等待 Metabase 健康（默认 300s，`-Timeout` 可调）。
2. 数据库迁移/视图已到位（`start.ps1` 自动应用 `sql/migrations` + 视图/权限）；`ops_report` 10 视图可用；目标数据已导入并发布（复现 06-01 v1：已导入 `golden` 且未被 `late` 覆盖；v2：再导入 `late`；夹具顺序见 `fixtures/README.md`/README）。
3. 无并行导入/回滚；记录当前 `published_snapshot` 版本/指针作为基线。
4. 管理员凭据就绪：`<home>/secrets/metabase_admin.json`（由 `start.ps1`/初始化生成，不打印）；脚本自动完成管理员引导、站点设置（时区 `Asia/Shanghai` 等）与数据源创建/同步，**不需要**先手工在 UI 建数据源。
5. 建议先备份或用 `backup.ps1` 留恢复点；备份留在 `<home>` 受保护目录，不入仓库。
6. 只读查看者不能执行重建；管理员会话/凭据不得出现在命令行、仓库或日志。

### 9.2 重建流程

1. **校验数据与视图**：确认当前指针版本与 06-01 周数据（`golden` 后 v1：新增 4、期初 1、解决 2、重开 1、期末 4、首响 1/3；`late` 后 v2：2/3、超时 A）；确认视图 `DEFINER=ops_view_owner`。
2. **确认实例与端口**：`ops_report` 在 `127.0.0.1:<DbPort>`（默认 13326，恢复实例 13327）；`-DbPort`/`-WebPort` 与实例一致。
3. **执行重建**：
   ```powershell
   ./scripts/setup-metabase.ps1 -RunId <id> [-DbPort 13326] [-WebPort 13000] [-SkipAccess] [-Timeout 300]
   ```
   - 动作（`setup_metabase.py`）：等待健康 → 管理员引导 → 站点设置（`site-name`=服务工单运营分析、`site-url`、`anon-tracking` 关闭、公共分享/邮件关闭、时区 `Asia/Shanghai`、`site-locale`=zh、`start-of-week`=monday、`unaggregated-query-row-limit`=10000、`aggregated-query-row-limit`=10000；环境变量托管项校验，并读回校验设置）→ 确保集合“运营验收” → 创建/更新分析源并同步（`bi_reader`、`allowPublicKeyRetrieval=true`）→ 按 `config/cards.json` 创建/更新 20 张卡片（`sql/cards/*.sql` + 模板变量 `week/site/team`）→ 重建两张看板（12+9 卡、三筛选、K1–K8 点击跳转、S1 不跳转）→ 默认执行 `setup_access`（组/集合/数据权限与测试账号）→ 写报告。
   - 输出：`<home>/logs/setup-metabase-<run_id>.json`（完整报告）；stdout 摘要含集合/数据库/卡片数/看板 URL/参数/设置校验/access；成功后脚本把报告复制到 `evidence/M08/setup-metabase.json`（已入仓）。
   - 失败非零退出，不得视为成功；检查报告 `ok`、`settings_failed`/`settings_unverified`、`access`。
4. **对象与幂等**：集合复用；卡片按名称更新（卡片 ID 稳定）；看板删除重建（看板 ID 变化）；分析源按名称更新并触发 sync（等待最多约 150s，超时仅告警但需人工确认 `initial_sync_status`）。不要直接写 `mb_app` 表；不要在未备份情况下删除管理员创建的其他对象。
5. **验证（重建后必做）**：按 §5 对账表、§7 空态、§8 权限/视口逐项核对；确认两张看板存在、三筛选生效、K1–K8 点击携带筛选、S1 不跳转、F1–F6 与 KPI/F0 一致、V1 版本/数据截至正确、F7 当前指针唯一；查看浏览器控制台；保存截图与记录（参考 M09 运行命令，见 §9.4）。
6. **记录与清单**：记录重建命令、退出码、对象 ID/URL、数据版本、验证结果；更新 `evidence/` 与 `make-manifest.ps1` 生成的 `SHA256SUMS.txt`/`evidence/manifest/manifest.json`（重建后复跑；现有 `evidence/M08/setup-metabase.json` 记录了本轮运行）。

### 9.3 重建失败/回退

- 脚本失败：保留日志/报告/现场；不手工改 `mb_app`；修复脚本或数据问题后重跑（幂等）；仅清理本项目专用对象。
- 重建后数字/筛选不对：优先核对数据版本、筛选映射、周归一化、零分母分支；不要用改数字/放宽权限掩盖。
- 如需回退：恢复重建前的 `mb_app` 备份（按 runbook 恢复流程）或修复后重跑；记录原因与证据。

### 9.4 重建验收清单（独立验收记录 + 整改后复验）

| 项 | 预期 | 证据 |
|---|---|---|
| 两张看板存在 | “主管周报”“跟进清单” | 终轮 `review03`（`evidence/M09/` 50 图及报告 50 图 37.6–284 KB）：`fromSurface` + 主区非白断言，50 图 `non_blank 50/50`、`dashboard 42/42`、`full_bottom 10/10`、`max_bottom_white_px=126`、`min_ratio=0.006485`；两视口 × 三角色 846/846；API 发现 collection=5、主管周报 id=8（12 卡）、跟进清单 id=9（9 卡）；`evidence/M08/setup-metabase.json`（20 卡/2 看板）；归档 26/40 纯白截图已作废；`evidence/INDEX.json` `2026-12-29T03:58:51Z` `files=126` |
| 卡片数量与口径 | 20 张卡（K1–K8、T1、T2、S1、V1、F0–F7）；周报 12 卡、清单 9 卡 | `evidence/M08/setup-metabase.json` 的 `cards`/`dashboards`（20 卡、2 看板）；`preflight` `review03` PASS=23/FAIL=0/WARN=1/INFO=5；`evidence/M09/browser-qa.json` 页面复核 API 发现 20 卡、周报 12 卡/清单 9 卡、collection=5、dashboard 8/9；`verify_metabase --expect big` 291/291 |
| 筛选映射 | 周任意一天归一化；空/latest=最新周（首次/无 last_used 时）；站点/团队 全部/中文名；两看板一致 | `evidence/M02/verify-metabase-big.json` 覆盖筛选组合；`evidence/M09/` 两视口验证 latest 显式/无参、06-01 全部、华南+三组、07-20、03-04；B10 `review03` 两场景 34/34（`evidence/M05/m05-b10-filter-empty.json`，20 卡无 error、S1 10 列零行、F1–F6 0 行、F7 3 行、T1/T2 各 8 行）；`last_used` 初始 admin 03-04/06-01、viewer/analyst 空=latest，脚本先显式 `?week=latest` 归位；`evidence/M09/` |
| 06-01 v1/v2 及回滚后 | §5 对账表逐项一致 | 独立验收记录（归档）：`evidence/M02/verify-metabase-big.json`、`evidence/M09/` 归档 06-01 全部（S1 7 行）、F0=4/1/4/1/1/2/1、F1 仅 helpdesk:A、F2 4 行、F3 4 行、F4 3 行、F5 1 行、F6 1 行（E）、F7 3 行。**终版**：`review03` `validate golden` 376/0、`late` 394/0、`big`（3 批）1060/0 → 7 批后 1175/0/0；终轮 `review03` 06-01 画面复核（`evidence/M09/` 846/846）；M07 `m07` 终版回滚 3→2 后 06-01 `2/3 = 66.67%`、超时 [A]、F1 1 行 A；回滚 2→1 后 `1/3 = 33.33%`、超时 [A,D] 2 行、F1 A,D、期初1/新增4/解决2/重开1/期末4/待定1（E）；`snapshot_log` 6 行 `log_id [1,2,4,5,6,7]`；回滚后增量导入 v4=12 事件/7 工单/3 周、06-08 期初4/新增2/解决0/重开0/期末6/首响 `0/1 = 0.00%`/待定1/超时4；validate/verify 逐项 391/0 与 352/352、409/0 与 343/343、1090/0 与 291/291、488/0 与 343/343、488/0 与 352/352（`evidence/M07/m07-validate-*.json`/`m07-verify-*.json`、`m07-summary.json`） |
| 零分母/无数据/F 边界 | §7 空态与边界 | `verify-metabase-big.json` 03-02 空态；`evidence/M09/` 03-04 与 07-20 空态/零分母；矩阵 13/13 组（`evidence/qa/fixture-matrix.json`，含 `pending_only`/`pending`/`boundary`/`custom_week`/`edge`/`big`）；B10 `review03` 34/34（`evidence/M05/m05-b10-filter-empty.json`）；终轮 `review03` 846/846 已复核空态；`validate`/`verify` 见上行 |
| 旧版追溯 | F7 + rollback 后 KPI/清单/V1 一致；回滚后再导入不复活旧批次 | 终版 M07 `m07`（attempt16，13329/13003，11:40:40–11:51:43 UTC+8，`ok=true`、1403/1403、662.17 s、8 偏差）：回滚 3→2、2→1；`snapshot_log` 6 行 `log_id [1,2,4,5,6,7]`（#5 ROLLBACK 3→2 v2、#6 ROLLBACK 2→1 v1、#7 PUBLISH 1→4 batch9）；回滚后再导入 v4=golden+EXTRA-1=12 事件/7 工单/3 周、`ticket_event` 物理 29827 行保留审计、`v_ticket_timeline`/`v_event_detail` 06-08 仅 F 与 EXTRA-1 2 行、`v_pending_list` 仅 EXTRA-1、06-08 期初4/新增2/解决0/重开0/期末6/首响 `0/1 = 0.00%`/待定1/超时4（详见 §6）；`validate`/`verify` 通过、矩阵 13 组 0 失败；回滚后 UI 画面无独立截图（以 validate、verify、`snapshot_log` 与 API 断言覆盖） |
| 恢复演练 | 独立目标端口 13327/13001 从备份重建；数据/权限/看板一致且不读旧库 | 终版：从 `review03` 备份（`20261229T031433Z`）恢复 `restore01`（13327/13001，2026-12-29 11:16–11:22，`-WriteRepoEvidence` 终跑 `restore_seconds=168.32`；默认首跑仅作对照（R1 归档 120.81 s、`written=false`））——三库 root 导入、`root_definer_probe.ok=true`、`pregrant_view_owner` 10/10、grants 重放 2/20/1/10/1 无失败、行数/视图/definer/授权检查全 PASS（row_totals 107,018/0/6,329；表 13/0/201；视图 5/10/23）、端口 13327/13001 回环且 listener 属 restore01、`datasource_port_after_rebind=13327`、`source_instance_db_read=false`、full verify 291/291（v3/big：10507 工单/29826 事件/9 周）、`card_count=59`/`dashboard_count=3` 含 OSS 示例（本项目 20 卡+2 看板在内）、warnings=1（bootstrap 未授 root `SET_ANY_DEFINER`，回退成功）；**DEF-07 回归**：首次导入 `ops_report` 报 `ERROR 1356`，`_pregrant_view_owner_for_restore` 预授 10 表后重跑成功；独立复核 `validate` 1175/0/0、`verify_permissions` 126/0、`verify_metabase --access-only` 110/110；精简 `restore-ui` 389/389、23 图（含 `-full`）、`shot_non_blank 23/23`、`layout_1366 33/33`、`layout_full_1366 21/21`、`full_bottom 5/5`；`stop restore01`（2026-12-29 11:22–11:23）残余 0、端口释放；证据 `evidence/restore-restore01.json`（19,556 B）、`evidence/M10/restore-restore01-*.json`、`evidence/M10/restore-ui/` 26 文件：23 图 + 3 文本（详见 [runbook.md](runbook.md) §8.2.2） |
| 权限 | 只读查看者不能改/自助/看其他集合；维护者范围正确；`ops_view_owner` 仅 10 表白名单 | 独立验收记录（归档）：`evidence/M08/verify-metabase-access.json`、`evidence/M09/browser-qa.json` 页面侧检查；**终版**：`verify_permissions` 126/0（`passed=true`；`ops_view_owner` 10 表白名单 + `raw_event`/`reject_row`/`schema_migration`/`q_*` 负向用例；`review03` 与 `restore01` 均一致）、`--access-only` 110/110、`preflight` `review03` PASS=23/FAIL=0/WARN=1/INFO=5、`evidence/M08/` 3 文件（`setup-metabase.json`、`verify-metabase-access.json`、`verify-permissions.json`） |
| 视口/截图 | 1366×768、1920×1080 下可操作；截图主内容区非白；1366×768 免横向滚动（S1 10 列、F1/F2/F3/F5/F6 9 列、F4 7 列；S1 首响达标率与 F2 各列可见；明细去团队列、F2/F5 省列交叉查看、F5 省周初状态） | 独立验收记录：`review01` 归档轮 640/640、48 图（PIL lastInkRow 1415/2059），但 26/40 看板图主区纯白（DEF-01）且 F3/F5/F6 在 1366 需横向滚动。**终版**：DEF-05 标定 `def05cal2`（1366×768，admin，247/247）`layout_1366=23/23`、`layout_full_1366=12/12`、`shot_non_blank=15/15`、`full_bottom=4/4`，9 表+S1 `clientWidth=scrollWidth=946`（`-full` 961）、`overflowX=0`、无裁切，S1 首响达标率 `right=1302.9`/`1303`、F2 是否待定 `right=1302.9`/`1303`（回归原因：原 `--hide-scrollbars` 多加 15px 造成假溢出，已移除）；终轮 `review03` 已重采：50 图 = 42 看板（32 常规 + 10 `-full`）+ 8 非看板（collection/admin 路由），图幅 1366/1920×1542（主管周报 3 张/视口）与 1366/1920×2738（跟进清单 2 张/视口），`non_blank 50/50`、`full_bottom 10/10`、`max_bottom_white_px=126`（阈值 260）、最小非白比例 0.65%（`min_ratio=0.0065`，阈值 0.005）；`layout_health` 110 项（1366×768 34/34、1366@full 21/21、1920 34/34、1920@full 21/21）；`evidence/M09/` |
| 可复现 | 重复执行结果一致、看板重建后同数字 | 终版：`.gitattributes` 生效后离线单测 153 用例/10.380 s OK、`core.autocrlf=true` 新 clone 153 用例/13.885 s OK（`evidence/tests/offline-unittest.txt`、`autocrlf-clone.txt`）；`evidence/M08/setup-metabase.json`、`evidence/M02/validate-big.json`（big 3 批 1060/0 → 7 批后 1175/0）；golden 376/0、late 394/0 为控制台过程记录、无单独文件（M07 矩阵 standalone 376/394 见 `evidence/qa/fixture-matrix.json`）、`evidence/M07/m07-validate-*.json`、`evidence/qa/fixture-matrix.json`（13 组 0 失败）；回归/重建/浏览器复跑见上；`SHA256SUMS.txt` 与 `evidence/manifest/manifest.json` 由 `make-manifest.ps1` 生成；`evidence/INDEX.json` `2026-12-29T03:58:51Z` `files=126` |

## 10. 已知限制与口径提醒

1. **跨看板联动**：仅主管周报 K1–K8 数值卡配置点击跳转并携带 week/site/team；**S1 表格不提供点击跳转**（Metabase 0.66 OSS 原生 SQL 表格单元格 `click_behavior` 未生效），按 §2.3 手工同条件复核。
2. **历史版本**：看板默认只显示当前指针版本；10 个报表视图均只读当前版本，无按版本查询的历史报表视图；旧版查看依赖 F7 记录、`rollback.ps1` 切回及运维侧 `ops_dw.q_*` 对账，不是时间旅行式 UI。
3. **待定清单状态列（已核对）**：`v_pending_list` 的待定定义是“本周新建、周末无 REPLY、到期晚于期末”，因此 `has_reply_text` 固定为“否”与定义一致；`last_status_text` 由 `open_at_end` 动态输出“开放/已解决”（`sql/views/001_report_views.sql:173-175`）；`big` 最新周 `v_pending_list` 38 行全部为“开放”，F6 与 F2/摘要一致（`evidence/M02/verify-metabase-big.json` 291/291、`evidence/M09/`）。
4. **数据范围**：单团队、虚构站点、合成数据；不做按客户/分行隔离；权限按集合与视图控制，不承诺行级安全；不含真实客户资料。
5. **实时性**：卡片基于已发布快照查询；导入后需刷新页面/重新筛选；不是实时工单系统，不连接真实客服系统，不自动外发。
6. **Metabase 版本**：固定 OSS v0.66.3（官方 JAR 内部 `v0.66.3.4`，见 `versions.lock`/`third-party.md`）；功能受 OSS 范围限制，不依赖付费导出；升级需重新验证并更新 `versions.lock`/`third-party.md`。
7. **筛选默认值与 last_used（重要）**：参数 `default` 为 `week=latest`、`site=全部`、`team=全部`；`week` 是类别输入（非日期选择器），可填 `YYYY-MM-DD` 任意一天、留空或 `latest`；站点/团队为静态选项（中文名）。**但 Metabase 0.66 服务端按“用户+看板”记忆上次筛选值**（`last_used_param_values`），无参打开时上次值会覆盖 `default`；全新用户/未使用过该看板时才落到 `latest`。实测：M09 终轮 `review03` 初始 API 读数为 admin 主管周报 `week=2026-03-04`、跟进清单 `week=2026-06-01`（site/team=全部），viewer/analyst 为空（空=默认 `latest`）；归档 `review01` 终轮初始 admin 主管周报 `week=2026-07-20`、viewer/analyst 为 `latest`/全部；更早的实例中管理员曾因最后访问空态场景而初始为 `week=2026-03-04`、清单 `2026-06-01`。脚本流程为：先显式访问 `?week=latest&site=全部&team=全部` 将 last_used 归位，再验证无参默认落到 latest（V1 显示 2026-07-20 周）；终轮收尾后再显式访问 latest，API 复核三角色 d12/d13 均为 `latest`。验收/演示必须显式 URL 或手工设置并记录；管理员最后访问保留 `?week=latest`。这是 Metabase 行为，不是参数定义或数据问题。该值存于 `mb_app`，随备份/恢复保留：R1 归档 `restore01` 实测初始 admin 无参打开继承备份（2026-12-28 07:23:42Z 时点）中的 `week=2026-03-04`，viewer/analyst 为 `latest`；显式 `?week=latest` 归位后恢复（归档见 [uat.md](uat.md) L5、[runbook.md](runbook.md) §8.2.1；R2 `restore-ui` 同样先显式归位再验）。
8. **只读组数据权限**：Metabase 0.66 OSS **不支持 blocked 高级权限**（`PUT` 返回 402），因此只读查看者实际为分析源 `view-data=unrestricted` + `create-queries=no`（可看已保存卡片/看板，不能 adhoc/SQL，`GET /api/database` 返回空）；分析维护者为 `view-data=unrestricted` + `create-queries=query-builder-and-native`（仅分析源数据库；native SQL 编辑器需可读 `/api/database/:id*`）；其他库 `legacy-no-self-service` + `create-queries=no`。集合权限：Administrators 全 write；分析维护者 root=read、运营验收=write、其它 none；只读查看者 root=read、运营验收=read、其它 none；`All Users` 无条目（=none）；magic groups（All tenant users、Data Analysts）保留。`All Users` 与自定义组取并集，`All Users` 不得带写/自助。证据：`evidence/M08/verify-metabase-access.json`、`evidence/M08/`。
9. **趋势空周**：T1 无快照周为 NULL 空点（不补 0）；T2 零分母或空周为 NULL（不补 0%/100%）；8 周窗口固定以所选周为终点（含）。
10. **列精简与视口（阶段 3 整改，DEF-05）**：整改前 1366×768 下 F3/F5/F6 宽表需横向滚动（页面只渲染可见列，API 返回全列）；整改后从 SQL 层精简列并重排布局：S1 由 12 列改为 **10 列**（去“计算期末”“差异”，保留“是否通过”判断；差异公式写入 SQL 注释与卡片描述），F1/F2/F3/F5/F6 各 **9 列**、F4 **7 列**；明细表省略“团队”列、以站点为主维度（团队筛选仍生效；站点/团队对应见 S1 守恒表）；F2 省“到期时间/首响时间”（在 F1/F3/F5 交叉查看），F5 省“首响时间/周初状态”（本明细均为周初开放，首响见 F3），F4 无团队列；F3/F4、F5/F6 全宽堆叠。目标 1366×768 免横向滚动并让 S1 首响达标率与 F2 各列可见；最终坐标/列宽以 `config/cards.json` 与 `sql/cards/` 为准；1366×768 布局标定（`def05cal2`，247/247）与终轮 `review03` 重采（`layout_health` 110 项：1366/1920 常规 34/34、`-full` 21/21）均确认 9 表 + S1 `clientWidth=scrollWidth=946`（`-full` 961）、`overflowX=0`、无裁切、S1 首响达标率与 F2 是否待定列可见（`right=1302.9`/内容右 `1303`）。仍需保证工单、站点、时间、状态可读，不隐藏关键列来“适配”。
11. **数据截至语义**：数据截至（周末北京时间或部分周截止点）是业务截止；快照发布时间是当前指针版本的发布时间（回滚后为回滚时刻）；两者不同，不能混写或省略版本号。
12. **重建副作用**：看板每次重建会删除并新建（ID/URL 变化）；卡片/分析源/集合按名称更新；重建前建议备份。
13. **查询行数上限**：为容纳 `big` 态 4181 行清单，`setup-metabase.ps1` 将 `unaggregated-query-row-limit` 与 `aggregated-query-row-limit` 均设为 `10000`（Metabase 默认 2000），并由 `verify_metabase.py` 读回校验；若手工重建/升级后清单只显示 2000 行，先查这两项设置。`evidence/M08/setup-metabase.json` 记录设置已应用。
14. **分析源连接参数**：`ops_report` 数据源 `additional-options` 必须为 `allowPublicKeyRetrieval=true`（MariaDB JDBC 连接 MySQL 8.4 `caching_sha2_password` 必需）；Metabase 应用库连接 `MB_DB_CONNECTION_URI` 同样带 `allowPublicKeyRetrieval=true`。缺失会导致连接/认证失败（runbook §10）。
15. **声明**：文中“独立验收记录”数字来自整改前版本的归档证据（`独立验收报告/`、当时 `REVIEW.md` 与 `evidence/`：M09 终轮 `review01` 640/640、旧 M07 `m07` 1187/1187、旧 `restore01` 120.92 s、`evidence/INDEX.json` 08:56:02Z 124 文件）；**整改后终版**（`snapshot_batch`、`ops_view_owner` 10 表白名单、V10 的 S1、`fromSurface`+非白断言、布局调整、`-WriteRepoEvidence` 默认不写仓库、`.gitattributes`/`LICENSE`/`config/requirements.txt`、外部 CSV 自洽 warning）实测已全部回填：离线单测 153 用例/10.380 s（`autocrlf=true` 新 clone 13.885 s，`evidence/tests/autocrlf-clone.txt`）、矩阵 13 组、`review03` 对账 376/394/1060→1175、权限 126/0、110/110、`preflight` 23/0/1/5、依赖哈希安装实测 4 包退出 0（`evidence/tests/requirements-hash-install.txt`）、`perf_probe` 最终基线（Q1 663.41ms、Q1b 28.17ms、Q2 106.37ms）、B10 34/34、DEF-05 标定 247/247、M09 终轮 `review03` 846/846（50 图非白 50/50、布局 110 项）、M10 备份 `review03`（`20261229T031433Z`、6.38 s）、恢复 `restore01`（168.32 s；full verify 291/291、validate 1175/0/0、verify_permissions 126/0、access-only 110/110、restore-ui 389/389、23 图）、M07 `m07` 终版（1403/1403、662.17 s、v4 新语义、回滚/校验/矩阵）、证据入仓 `evidence/INDEX.json` `2026-12-29T03:58:51Z` `files=126`（另含 PNG 图；连同 `INDEX.json`、`manifest.json`，目录共 201 文件，`sanitized_files=126`）、`SHA256SUMS.txt` 与 `evidence/manifest/manifest.json` 由 `make-manifest.ps1` 生成；结论以 `REVIEW.md` 终稿为准。独立验收由验收人按 [uat.md](uat.md) 另行复现；本文不替代独立验收。
16. **证据写入位置（阶段 3 整改）**：`setup-metabase.ps1`/`verify-permissions.ps1`/`restore.ps1` 默认只写 `<home>/logs` 或 `<home>/evidence`，不写仓库 `evidence/`；需要入仓时显式加 `-WriteRepoEvidence`（restore 对应 `runtime.py --write-repo-evidence`），再由 `python -m src.collect_evidence` 统一收集/脱敏/生成 `evidence/INDEX.json`。R2 证据：`evidence/` 201 文件（126 个 INDEX 收录文件 + 73 张 PNG + `INDEX.json` + `manifest.json`；`INDEX.json` `2026-12-29T03:58:51Z`、`files=126`，另含 73 张 PNG；连同 `INDEX.json`、`manifest.json`，目录共 201 文件；`sanitized_files=126`、`redactions={paths:1102,secrets:0,fields:0}`），其中 `M01` 12、`M02` 5、`M03` 4、`M05` 1、`M06` 1、`M07` 70、`M08` 3、`M09` 53、`M10` 45（19 顶层 + `restore-ui` 26）、`qa` 1、`tests` 3（`offline-unittest.txt`、`requirements-hash-install.txt`、`autocrlf-clone.txt`）、根 `restore-restore01.json` 1；`restore01` 终跑带 `-WriteRepoEvidence`（`evidence/restore-restore01.json` 19,556 B，仓库脱敏副本；默认首跑（R1 归档首跑 120.81 s） 仅写 `<home>`）；`SHA256SUMS.txt` 与 `evidence/manifest/manifest.json` 由 `make-manifest.ps1` 生成。
## 11. R2 状态：整改回填与复验

**独立验收记录（整改前，归档）**：本文件原独立验收归档内容（M02/M03/M04/M05/M06/M08/M09/M10、M07 旧 `m07` 演练、B10、`restore01`、回滚链与旧 v4 实现、50 图、`evidence/INDEX.json` `2026-12-28T08:56:02Z` 124 文件）对应整改前版本，保留在 `独立验收报告/` 与当时 `REVIEW.md`；其看板数字（06-01 全部/华南+三组/S1 10 列 7 行/07-20 零分母/03-04 空态等）在数据与口径未变时仍作对账参考。

**整改后终版已回填（2026-12-28/29 收尾；均为 `review03` / `m07` / `restore01` R2 实测）**：
- `S1` 改用 V10（§3.3）：`perf_probe`（`m10-perf-review03-20261229T031415Z`，2026-12-29 11:14:15 CST；`evidence/M10/perf.md` / `perf.json`）——Q1 `latest` 中位 **663.41ms**（旧 12 列同窗口 1876.4ms→2.83×）、Q1b 显式 06-08 中位 **28.17ms**（旧基线 1859.78ms→66.02×）、Q2 `F2`（9 列）4181 行中位 **106.37ms**；Q1 latest 全体 4180/1/0/0/4181、是否通过=是、暂无到期样本；Q1b 全体 4/1759/1059/0/704、57.42%（1006/1752）；公共 10 列 SHA 与旧 12 列基线逐行一致；无新索引，Q1 latest 残余 81 桶物化约 663ms 非阻断（优化留后续）。
- S1 精简为 10 列（去“计算期末/差异”）；F1/F2/F3/F5/F6 各 9 列、F4 7 列（明细去团队列、F2/F5 省列交叉查看、F5 省周初状态），列宽/布局以 `config/cards.json` 与 `sql/cards/` 为准（§3.3、§4、§10 第 10 条）。
- 跟进清单布局调整（§1 布局、§4 列与布局说明）：DEF-05 标定 `def05cal2`（1366×768，admin，247/247）`layout_1366=23/23`、`layout_full_1366=12/12`、`shot_non_blank=15/15`、`full_bottom=4/4`；终轮 `review03` 重采 `layout_health` 110 项全过（1366/1920 常规 34/34、`-full` 21/21；S1 与跟进 9 表 `clientWidth=scrollWidth=946`、`-full` 961、`overflowX=0`、无裁切；S1 首响达标率与 F2 是否待定 `right=1302.9`/内容右 `1303`），`evidence/M09/`。
- 截图 `fromSurface` + 主区非白断言（`<0.5%` 失败）、看板图重采（§9.4 视口/截图行）：终轮 `review03` 50 图 = 42 看板（32 常规 + 10 `-full`）+ 8 非看板（collection/admin 路由），`non_blank 50/50`、`dashboard 42/42`、`full_bottom 10/10`、`max_bottom_white_px=126`（阈值 260）、最小非白比例 0.65%（`min_ratio=0.0065`，阈值 0.005）、图幅 1366/1920×1542 与 1366/1920×2738、单图 37.6–284 KB；归档 26/40 纯白问题不再复现。
- `snapshot_batch` 版本成员隔离与回滚后再导入（§6、§9.4 06-01/旧版追溯行）：M07 `m07` 终版（attempt16，独立实例 13329/13003，2026-12-29 11:40:40–11:51:43 UTC+8，`ok=true`、1403/1403、662.17 s、8 偏差；见 `evidence/M07/m07-summary.json`）——回滚 3→2（late）06-01 `2/3 = 66.67%`、超时 [A]、F1 1 行 A；2→1（golden）06-01 `1/3 = 33.33%`、超时 [A,D] 2 行、F1 A,D、期初1/新增4/解决2/重开1/期末4/待定1（E）；`snapshot_log` 6 行 `log_id [1,2,4,5,6,7]`；回滚后再导入生成 v4=golden+EXTRA-1=12 事件/7 工单/3 周（cutoff 06-08 09:00 北京；`ticket_event` 物理 29827 行保留审计）、06-08 期初4/新增2（F、EXTRA-1）/解决0/重开0/期末6/首响 `0/1 = 0.00%`/待定1（EXTRA-1，due 13:00）/超时4（A,D,E,F）、`v_pending_list` 仅 EXTRA-1、`v_followup_list` 6 行；`validate`/`verify` 逐项：golden 391/0 与 352/352、late 409/0 与 343/343、big 1090/0 与 291/291、回滚→v2 488/0 与 343/343、回滚→v1 488/0 与 352/352、改名 1101/0、conflict 1125/0、late-again 1136/0；矩阵 13 组 0 失败（`evidence/qa/fixture-matrix.json`）；回滚后无独立 UI 截图（以 validate、verify、`snapshot_log` 与 API 断言覆盖）；M04 主实例 `review03` 重跑：`validate golden` 376/0、`validate late` 394/0、`validate big`（3 批）1060/0，06-01 画面 `review03` 已重采。
- `ops_view_owner` 10 表白名单（§9.4 权限行、[runbook.md](runbook.md) §7.1）：`verify_permissions` 126/0（`passed=true`，`review03` 与 `restore01` 一致；含 `ops_view_owner` 读 `raw_event`/`reject_row`/`schema_migration`/`q_*` 被拒负向用例）；`--access-only` 110/110；`preflight` `review03` PASS=23/FAIL=0/WARN=1/INFO=5；`evidence/M08/` 3 文件（`setup-metabase.json`、`verify-metabase-access.json`、`verify-permissions.json`）。
- 证据默认不写仓库（§10 第 16 条、§9.4 各行）：`-WriteRepoEvidence` 双向验证已做——恢复默认首跑（R1 归档首跑 120.81 s）（`repo_evidence.written=false`），带 `-WriteRepoEvidence` 终跑 168.32 s（`written=true`，入仓 `evidence/restore-restore01.json` 19,556 B）；`collect_evidence` 终版 `copied=110`、`scanned=127`、`changed=93`、`redactions={paths:1102,secrets:0,fields:0}`（新增 `evidence/tests/requirements-hash-install.txt`、`autocrlf-clone.txt`）；`evidence/INDEX.json` `generated_at_utc=2026-12-29T03:58:51Z`、`files=126`（另含 PNG 图；连同 `INDEX.json`、`manifest.json`，目录共 201 文件）、`sanitized_files=126`；`SHA256SUMS.txt` 与 `evidence/manifest/manifest.json` 由 `make-manifest.ps1` 生成（R2 状态以 `REVIEW.md` 终稿与 `evidence/INDEX.json` 为准）。
- 其余终版复验：离线单测 153 用例/10.380 s OK（`evidence/tests/offline-unittest.txt`，`2026-12-29T03:56:02Z`）；`review03` 对账 `validate golden` 376/0、`late` 394/0、`big`（3 批）1060/0 → 7 批后 1175/0/0；`verify_metabase --expect big` 291/291；`restore01`（从 `review03` 备份 `20261229T031433Z` 恢复，13327/13001）终跑 168.32 s、`validate` 1175/0/0、`verify_permissions` 126/0、`access-only` 110/110、full verify 291/291、`restore-ui` 389/389（23 图（26 文件：23 图 + 3 文本）、`shot_non_blank 23/23`、`full_bottom 5/5`、`layout_1366 33/33`、`layout_full_1366 21/21`）、`stop.ps1` 于 11:22–11:23 清理（残余 0、端口释放）；DEF-07 回归首次 `ERROR 1356` 与 `_pregrant_view_owner_for_restore` 修复见 [runbook.md](runbook.md) §8.2.2；B10 `review03` 34/34（`evidence/M05/m05-b10-filter-empty.json`）。

**终版仍已知的限制/偏差（如实保留）**：回滚后无独立 UI 截图（由 validate/verify/`snapshot_log`/API 断言覆盖）；只读组在 OSS 0.66 下为 `view-data=unrestricted`+`create-queries=no` 折中；S1 不提供单元格跳转；`last_used` 记忆上次筛选；Windows 停 Metabase 仍为优雅后 `taskkill /F`（新增 `CREATE_BREAKAWAY_FROM_JOB` 尽力而为）；`pending` 周与 golden-only v1 无独立页面截图（以矩阵 `pending_only`、07-20 零分母、03-04 空态与 `validate`/`verify --expect golden` 等价覆盖）；`m07`、`restore01`、`review03` 均已停止（全机无端口监听与进程残留；`review03` 备份后停止、`restore01` 已停止并清理）；`versions.lock` 已含 Node v22.19.0 兼容与 requirements 哈希；独立验收报告已归档（2026-12-28 17:28 目录），独立验收由验收人按 [uat.md](uat.md) 另行复现。
