# REVIEW — 独立验收审阅记录（M01–M10）

> 本文件按计划书 §6 与独立验收指令登记：每个验收项给出状态（PASS / FAIL / BLOCKED / NOT_RUN）、环境、命令或操作、预期、实际、证据位置与遗留问题；
> 并分别报告 Python 离线测试、真实 MySQL、浏览器验收与恢复结果。所有结果来自本机 2026-12-28 的实际运行，不含推测性"已通过"。
> 证据文件已脱敏（`<SERVICE_OPS_HOME>` / `<REPO_ROOT>` / `<USERPROFILE>`，无口令/密钥/备份包）。原始运行产物在仓库外 `<home>/evidence/`。

## 0. 结论摘要

| 项 | 结果 |
|---|---|
| M01 新环境启动、重启 | PASS |
| M02 导入 A～F 与两看板 | PASS |
| M03 重复文件/改名/同键异内容 | PASS |
| M04 乱序补录 D 重放 | PASS |
| M05 只待定/无数据/跨周边界 | PASS |
| M06 未创建先解决/时区/缺字段 | PASS |
| M07 切换前中断与重放 | PASS（独立实例 m07） |
| M08 查看者/维护者权限 | PASS |
| M09 1366×768 与 1920×1080 浏览器验收 | PASS（见 §3.9） |
| M10 万单数据、性能与空白实例恢复 | PASS（见 §3.10） |

- 统计：PASS 10 / FAIL 0 / BLOCKED 0 / NOT_RUN 0（若有环境波动见 §4 如实记录）。
- 核心结论：原版 Metabase OSS v0.66.3（JAR 内部构建 v0.66.3.4）在独立 JDK 25 / MySQL 8.4.7 上运行，未改源码、未改系统环境；
  数据经批次导入后以不可变快照版本发布，迟到数据生成新版本而非改写旧版本；首响达标率、守恒、待定、超时与跟进清单口径与人工手算一致；
  角色与底表权限边界经真实登录与 API 探测验证；备份→新实例恢复→重绑分析源→看板/版本/角色复核在空白数据目录上完成。

## 1. 验收环境与版本

| 组件 | 实际值 | 证据 |
|---|---|---|
| 操作系统 | Windows 11（10.0.26200），i5-13500HX，15.7 GiB RAM（共享开发机，运行期可用内存约 2.2–2.5 GiB） | `evidence/M10/perf.md`、`evidence/M01/preflight.txt` |
| Metabase | 原版发布 JAR v0.66.3（构建 v0.66.3.4，hash 109866b，2026-12-24），源 URL 与 SHA256 见 `versions.lock` | `evidence/M01/instance-review01.json`、`evidence/M01/preflight.txt` |
| JVM | Eclipse Temurin JDK 25.0.5.1+2（便携，未改系统 Java 17/8） | `evidence/M01/metabase-env-review01.json`、`evidence/M01/preflight.txt` |
| MySQL | 8.4.7 便携实例（`<home>/tools/mysql-8.4.7-winx64`，`my.ini` 独立 datadir，`skip-name-resolve`；未触碰系统 MySQL 8.0.42） | `evidence/M01/my-review01.ini`、`evidence/M01/instance-review01.json` |
| Python | 3.13.4；PyMySQL 1.2.4、cryptography 46.0.3、cffi 2.1.1 装于 `<home>/pydeps`（未改系统 Python） | `evidence/M10/perf.md`、`versions.lock` |
| 节点 | 单机；全部服务仅监听 `127.0.0.1`；review01 = MySQL 13326 / Metabase 13000；restore01 = 13327 / 13001；m07 = 13329 / 13003 | `evidence/M01/preflight.txt`、`evidence/M10/` |
| 数据 | `golden`（11 行）、`late`（1 行）、`big`（29826 行；seed=20260601；10507 个不同 `(source,ticket_id)`；3 站点；8 完整周 + 07-20 部分周） | `evidence/M02/`、`fixtures/big/EXPECTED.md` |

> `review01` 实例 UUID `0d6bd80f-7632-4694-8097-92bf760f4933`，MySQL `@@server_uuid` `cf5e53be-0283-11f2-8a11-644ed7084b60`（与 `<home>/instances/review01/instance.json` 一致）。
> 另注：本机系统 ANSI 代码页为 CP932 且主机名含中文，JVM 原生主机名乱码会导致 Metabase Quartz 初始化失败；运行时通过每个 JVM 的 `-Djdk.net.hosts.file=<instance>/metabase/hosts-java` 局部 hosts 覆盖解决（不改系统 hosts/DNS），详见 `docs/runtime.md` 与 §4。

## 2. 测试分层结果

### 2.1 Python 离线测试（不依赖 MySQL/Metabase）

- 命令：`python -m unittest discover -s tests`（仓库根）
- 结果：**Ran 109 tests in 9.3s — OK**（0 失败 0 跳过；同代码多次运行 9.1–11.4 s，共享机波动；证据文件为最近一次 9.268 s）。组成：`test_unit_core.py` 14（时间/周界/迁移切分/哈希/配置）、`test_offline_generate.py` 47（10 组夹具生成、确定性与自检、人工预期）、`test_rules_load.py` 48（批次规划/整批隔离/重复冲突/物化/聚合/守恒/校验器纯函数，跨 10 组夹具）；生成器与 SQL/视图不共享口径实现，人工预期独立手算。
- 证据：`evidence/tests/offline-unittest.txt`。

### 2.2 真实 MySQL（8.4.7）

| 检查 | 结果 | 证据 |
|---|---|---|
| 固定样本矩阵（13 组：golden、golden+late、重复重导、pending_only、boundary、custom_week、conflict 后置/独立、bad_mixed 空库、pending、edge、big 独立、golden+late+big；最终一次在 m07 实例 MySQL 上执行，dev01 上另跑过同结果一次） | 13/13 组通过，各组 validate 0 失败（golden 374、golden_late 391、duplicate_reimport 385、pending_only 144、boundary 254、custom_week 259、conflict_after_golden 399、conflict_standalone 空态、bad_mixed_empty 86、pending 144、edge 261、big_standalone 1022、golden_late_big 1056） | `evidence/qa/fixture-matrix.json` |
| review01 导入链（golden→late→big）逐夹具 validate | golden 374/0、late 391/0、big 1056/0；M03/M06 批次（batch 4–7）之后复跑 big 为 1171/0/0（含 7 批次） | `evidence/M02/validate-*.json`、`evidence/M03/m03-m06.json`（见 §3.3/§3.6） |
| 质量视图 | `q_conservation` 无 `ok=0` 行；`q_ticket_meta` 无不一致；`ops_dw` 原始台账与 `ticket_event` 对账一致（raw accepted == ticket_event，唯一键无重复） | 各 validate 报告 `quality` 段 + `evidence/M02/validate-big.json` |
| 账号与授权矩阵（`verify_permissions.py`） | 107 项检查 0 失败：root 仅 localhost；ops_migrate 仅 ops_dw/ops_report + SET_ANY_DEFINER；ops_loader 仅 ops_dw DML；ops_view_owner 仅 ops_dw 只读 + 所定义视图 SELECT、无写/DDL/全局；bi_reader 仅 10 个 ops_report 视图 SELECT（无底表/写/DDL）；mb_runtime 仅 mb_app；10 个视图 DEFINER=`ops_view_owner@127.0.0.1` | `evidence/M08/verify-permissions.json`、`evidence/M08/verify-permissions.txt` |
| 数据质量/隔离（M06） | 未创建先解决、错误时区、缺字段、同键异内容、属性中途变更等行逐行给出 row_no + error_code；合法同行被整批阻断不发布；拒绝批不改变发布指针；空库坏批后仍为空态 | `evidence/M06/`、`evidence/qa/fixture-matrix.json`、`fixtures/scenarios/bad_mixed/EXPECTED.md` |

### 2.3 浏览器验收（真实 Chrome + 真实看板）

- 环境：真实 review01 实例（13326/13000，v3 big，看板 ID：主管周报 12 / 跟进清单 13 / 集合「运营验收」5），Chrome 159.0.8154.113（headless=new，独立临时 profile，经 Node v24.21 内置 WebSocket 走 CDP）、Node 24.21，无需 npm 依赖。
- 命令：`node src/qa_browser.mjs --web-port 13000 --run-id review01 --expect big --clean`（只读浏览：不写数据、不改卡片/看板；admin/viewer/analyst 三个独立浏览器会话；1366×768 与 1920×1080 两视口）。
- 结果：**640 项检查全部通过（640/640，0 失败）**；48 张截图（38 张常规视口图 + 10 张全看板 `-full.png`；1366×768 与 1920×1080 × 三角色）。异常 console/log/http 错误 = 0、未捕获异常 = 0；另有 6 条 console error（全部为 6 个登录场景登录前 `/api/user/current` 401 探测的 "Object" 日志，登录后各场景 console.error=0）、88 条 log error（CSP inline event handler 54 条 + 401 `/api/user/current` 6 条 + 403 `/api/setting/version-info` 28 条）、34 条 HTTP 4xx（401×6 + 403×28），均逐条归入良性类别，明细见 `evidence/M09/console-errors.json`。
- 锚点：06-01 全部 K1=4/K2=1/K3=2/K4=1/K5=4/K6="2/3 = 66.67%"/K7=1/K8=1、S1 守恒表 7 行全部通过（全体 期初1/新增4/解决2/重开1/期末4/达标 2/3=66.67%、差异 0）；华南站点+实施三组 K1=1/K2=0/K3=0/K4=0/K5=1/K6="1/1 = 100.00%"/K7=0/K8=0；07-20 零分母 K1=1/K2=4180/K3=0/K4=0/K5=4181/K6="暂无到期样本"/K7=1/K8=1473；2026-03-04 无快照周为空态；K1/K5 数值点击跳转到跟进清单并携带同条件（F0=4/1/4/1/1/2/1，F1 仅 helpdesk:A）；viewer 只读、analyst 可编辑；`last_used` 机制已记录（见 §3.9）。
- 证据：`evidence/M09/browser-qa.json`（640 项检查、API 交叉核对、角色权限、last_used 初始值）、`evidence/M09/console-errors.json`、`evidence/M09/run.log`、`evidence/M09/screenshots/`（含 `-full.png`）。

### 2.4 恢复结果（备份 → 空白实例 → 重绑 → 复核）

- 备份：`./scripts/backup.ps1 -RunId review01` → exit 0，备份 ID `20261228T072342Z`，总耗时 6.17 s（停 Metabase 2.98 / quiesce 0.10 / inventory 0.39 / dump 2.35 / unquiesce 0.09）；三库 dump 体积 ops_dw 27,111,209 B、ops_report 37,642 B、mb_app 5,496,804 B；manifest 14 文件 SHA256 校验通过；含 7 账号 grants 快照、`recovery/account_rebuild.md`、`recovery/credentials.backup.json`（`root_password_included=false`）、`recovery/metabase_admin.backup.json` 与加密密钥指纹；备份包位于 `<home>/backups/review01/20261228T072342Z/`，不进入仓库/报告包；Metabase 停止后保持停止（备份期间写已暂停、`active_imports=0`）。
- 恢复：首次 `restore.ps1` 在重新绑定分析源时失败（`rebind_datasource.py` 覆盖 `details.additional-options` 为空、丢失 `allowPublicKeyRetrieval=true`，JDBC 报 RSA public key not available）；修复为保留既有连接选项并默认 `allowPublicKeyRetrieval=true` 后清理失败目录重跑成功：`./scripts/restore.ps1 -From review01 -To restore01 -DbPort 13327 -WebPort 13001 -VerifyExpect big` → exit 0，总耗时 120.92 s（初始化空 datadir 5.1 / 引导 2.1 / 导入三库 21.63 / 启动 Metabase 21.61 / 重绑 2.9 / verify_metabase 59.19）。原实例 review01 在恢复前已停止（`source_instance_db_read=false`）；使用同一 JAR 与同一加密密钥指纹。
- 空白实例复核：行数/表/视图与 backup manifest 一致（ops_dw 12 表+5 视图 107,011 行；ops_report 0 表+10 视图；mb_app 201 表+23 视图 7,495 行）；view definer/security 匹配；服务账号授权重放一致；`restore01` 上复跑 `validate --fixture big` 1171/0/0、MySQL 权限矩阵 107/0、Metabase 访问边界 110/110（state v3 big、10,507 工单/29,826 事件/9 周）；重绑后数据源端口 13327；精简浏览器复核（1366×768，admin+viewer）289/289 项通过、22 张截图（含 5 张全页图，图幅 1366×1542 / 1366×2186，经行墨迹分析内容到底）、锚点 06-01/华南+三组/07-20/03-04 空态/K1·K5 跳转/viewer 只读全部一致。
- 备份与恢复中的如实偏差：① Metabase 在 Windows 以 `taskkill` 强制停止（无优雅停 REST），MySQL 走 `mysqladmin shutdown` 干净停；② 引导时给 `root@127.0.0.1` 授 `SET_ANY_DEFINER` 的警告回退由 `ops_migrate` 建立定义者视图，结果正确；③ 备份中的 app db 保留了 admin 的 `last_used_param_values=2026-03-04`，恢复后 admin 无参首次打开显示 03-04（viewer/analyst 为 latest），显式 `?week=latest` 即归位——属用户偏好随备份保留，非数据缺陷，已写入 `docs/runbook.md`/`docs/dashboard.md`。

## 3. M01–M10 验收明细

> 约定：状态四态 PASS / FAIL / BLOCKED / NOT_RUN。命令中的 `<home>` 指运行时根；`review01` 为正式验收集合。

### 3.1 M01 新环境启动、重启 — PASS

- **环境**：全新 `<home>`（预置 JDK 25 / MySQL 8.4.7 / Metabase JAR / pydeps，见 §2.1 provision），`review01` 首次初始化空 datadir。
- **命令**：
  ```powershell
  ./scripts/preflight.ps1 -RunId review01
  ./scripts/start.ps1 -RunId review01
  ./scripts/status.ps1 -RunId review01
  ./scripts/stop.ps1 -RunId review01 ; ./scripts/start.ps1 -RunId review01   # 重启验证（实际重启记录见证据）
  ```
- **预期**：预检全 PASS；MySQL 用空 datadir 初始化、端口 13326；Metabase 首次初始化后 `/api/health` 200；仅监听 127.0.0.1；重启后账户与卡片仍在；版本与 `versions.lock` 一致。
- **实际**：
  - `preflight.ps1 -RunId review01`：`ok=True`，24 PASS / 0 FAIL / 0 WARN / 5 INFO（端口空闲、JDK/MySQL/JAR 版本与 SHA256、pydeps、回环）。
  - 首次 `start.ps1`：MySQL 初始化并启动（`@@server_uuid=cf5e53be-0283-11f2-8a11-644ed7084b60`，8.4.7），`migrate apply` 套用 2 个迁移 + 10 个视图 + 20 条授权；Metabase 首次 Liquibase 初始化耗时约 2.5 分钟（14:01:45 → 14:04:08 健康，期间 503 为初始化中），随后 `/api/health` 200。
  - 运行期遭遇一次外部进程清理导致 review01 的 mysqld 消失（详见 §4 环境事件），执行 `start.ps1 -RunId review01` 复用已有 datadir 重启：MySQL ready 4.61s、Metabase 健康 39.24s、总 46.64s；迁移 0 applied / 2 skipped、视图与授权幂等重放（10 views granted）；重启后 `instance.json` PID/端口/实例 UUID/服务器 UUID 一致；`/api/health` 200；`mb_app` 224 表；随后 `verify_metabase` 291/291 通过，20 卡 + 2 看板 + 权限图仍在。
  - 进程/端口核对：仅 `127.0.0.1:13326`（MySQL）、`127.0.0.1:13000`（Metabase）；未触碰系统 MySQL 8.0.42 / 其他项目进程；停止后端口释放、无残留（见 §3.10 结束清理）。
- **证据**：`evidence/M01/preflight.json`、`preflight.txt`、`instance-review01.json`、`metabase-env-review01.json`、`my-review01.ini`、`start-review01.log`、`restart-review01.log`、`runtime-log-review01.txt`。
- **遗留**：无。Metabase 首次初始化约 2.5 分钟属 Liquibase 首次建表（224 表）与慢盘/共享机资源波动，脚本已采用"进度感知等待（180s 无新日志才失败）+ 900s 硬上限"。

### 3.2 M02 导入 A～F、两看板与人工答案一致 — PASS

- **环境**：review01（MySQL 13326 / Metabase 13000），`setup-metabase.ps1 -RunId review01` 完成管理员/设置/数据源/集合/20 卡/两看板/角色。
- **命令**：
  ```powershell
  ./scripts/setup-metabase.ps1 -RunId review01
  ./scripts/import.ps1 -RunId review01 -Fixture golden
  ./scripts/import.ps1 -RunId review01 -Fixture late
  ./scripts/import.ps1 -RunId review01 -Fixture big
  python -m src.validate --run-id review01 --fixture golden
  python -m src.validate --run-id review01 --fixture late
  python -m src.validate --run-id review01 --fixture big
  python src/verify_metabase.py --run-id review01 --db-port 13326 --web-port 13000 --expect big --report <home>/evidence/verify-metabase-review01.json
  ```
- **预期（人工手算，独立验收指令 §A–F）**：
  - `golden` 06-01 周：新增 4（B,C,D,E）、期初 1（A）、解决 2（B,C）、重开 1（C 06-03）、期末 4 = {A,C,D,E}、首响达标 1/3 = 33.33%、待定 1（E）、超时未响应 {A,D}（C 已回复但晚 1 分钟：进分母不达标、不在超时未响应清单）、积压 4；
  - 补录 D 回复（`late`，06-04 09:30）后 06-01：2/3 = 66.67%，超时清单仅 {A}，积压仍 4，且发布新版本 v2（v1 保留）；
  - `big`：8 个完整周（05-25..07-13）+ 07-20 部分周（期初 4180 / 新增 1 / 期末 4181 / 待定 1 / 超时 1473 / 达标率"暂无到期样本"），10507 个不同工单、29826 事件、3 站点；06-01 仍保持 golden+late 口径（2/3=66.67%，超时 [A]）。
- **实际**：
  - 导入：batch1 golden committed（in 11 / new 11；cutoff 2026-06-07T16:00Z；3 周；6 工单；173 ms）→ v1；batch2 late committed（in 1 / new 1；12 事件；147 ms）→ v2；batch3 big committed（in 29826 / new 29814 / dup 12；cutoff 2026-07-19T16:00Z；9 周；10507 工单；29826 事件；21.3 s）→ v3。
  - `validate`：golden 374/0、late 391/0、big 1056/0（M03/M06 批次后复跑 1171/0），逐桶比对人工 expected：全站点/分站点/分团队守恒、达标分子分母、待定、超时、8 类清单（新增/期初/解决/重开/期末/待定/超时/达标）ticket 集合全部一致；列表长度=计数；站点/团队合计=全体；守恒差 0。
  - `verify_metabase`：291/291 通过——设置（站点/时区/关闭外部分享与统计/行上限 10000 等）、分析源（ops_report/bi_reader/13326/sync complete）、20 卡 SQL 与模板标签、两看板参数映射与跳转配置、按 06-01（全/华南+三组）与 07-20 等锚点实跑卡片结果与直接 SQL 逐行一致、角色权限基线。
  - 浏览器实测 06-01 全部：K1=4、K2=1、K3=2、K4=1、K5=4、K6=`2/3 = 66.67%`、K7=1、K8=1；S1 7 行（全体 1/4/2/1/4/4/0/是/2/3/66.67%；华东/一组 1/2/1/0/2/2/0/是/1/1/100%；华北/二组 0/1/1/1/1/1/0/是/0/1/0.00%；华南/三组 0/1/0/0/1/1/0/是/1/1/100%）；跟进清单 F0=4/1/4/1/1/2/1、F1 仅 helpdesk:A、F2 4 行（A,C,D,E）；筛选 华南站点+实施三组：K1=1、K6=`1/1 = 100.00%`、K5=1、S1 仅全体/站点华南/团队三组。详见 §3.9。
- **证据**：`evidence/M02/import-*.json`、`validate-{golden,late,big}.json`、`verify-metabase-big.json`；`evidence/M08/setup-metabase.json`；`evidence/M09/screenshots/`；`fixtures/golden/EXPECTED.md`、`fixtures/late/EXPECTED.md`。
- **遗留**：无。

### 3.3 M03 重复文件、换文件名、同键异内容 — PASS

- **环境**：review01 已发布 v3（golden+late+big）。
- **命令**：
  ```powershell
  ./scripts/import.ps1 -RunId review01 -Fixture golden                              # 重复同一文件 → duplicate
  ./scripts/import.ps1 -RunId review01 -Fixture golden -CsvPath <home>/evidence/csv/golden-renamed-copy.csv   # 改文件名重导 → duplicate
  ./scripts/import.ps1 -RunId review01 -Fixture conflict                            # 同键异内容 → rejected
  python src/qa_m03_m06.py --run-id review01 --port 13326 --out <home>/evidence/m03-m06.json
  python -m src.validate --run-id review01 --fixture big
  ```
  实际执行由 `src/qa_m03_m06.py` 驱动（内部调用 `load.py` 并逐步断言）。
- **预期**：重复文件与改文件名副本不产生新事件/新版本（批次记 duplicate，before=after=当前指针）；同键异内容（conflict 场景）整批拒绝且逐行指出第 2、4 行 `CONFLICT_KEY_CONTENT`、第 3 行因批内前置冲突被阻断 `BLOCKED_BY_BATCH`；指针保持 v3；旧版本/看板数字不变。
- **实际**（`m03-m06.json`：`ok=true`，baseline_pointer=3 → final_pointer=3）：
  - batch4：golden 重复导入 → `duplicate`（input 11 / duplicate 11），before=after=3，无新快照版本；`ticket_event` 仍 29826。
  - batch5：改名副本（相同 SHA256，不同文件名）→ `duplicate`（input 11 / duplicate 11），before=after=3，无新版本。
  - batch6：conflict 批 → `rejected`（input 3 / new 0 / rejected 2（row 2、4 `CONFLICT_KEY_CONTENT`）/ blocked 1（row 3 `BLOCKED_BY_BATCH`）），after_version NULL，不发布。
  - 之后：`snapshot_log` 仍 3 条（v1/v2/v3 均 PUBLISH）；`weekly_ticket` 47241 行（12+12+47217）不变；`validate --fixture big` 1171 检查 0 失败（7 批次全部对账）；看板仍显示 v3 / 06-01 2/3=66.67%。
- **证据**：`evidence/M03/m03-duplicate-golden.json`、`m03-renamed-golden.json`、`m03-conflict-rejected.json`、`m03-m06.json`；`evidence/M02/validate-big.json`（collect 后更新为 1171/0）。
- **遗留**：无。（conflict 也可在空库单独导入得到纯 rejected 批，见 §3.6 与矩阵 `conflict_standalone`。）

### 3.4 M04 乱序补录 D、重放 — PASS

- **环境**：review01；golden 已发布 v1 后补录 `late`（D 的 REPLY 06-04 09:30，事件时间早于已发布 cutoff？不，D 回复发生在 06-04，cutoff 06-07 16:00Z 内，但送达晚于 golden 批次——作为迟到补录重放）。
- **命令**：`./scripts/import.ps1 -RunId review01 -Fixture late` → `python -m src.validate --run-id review01 --fixture late`；对照 `v_weekly_summary`/`v_followup_list`/`v_published_status` v1 vs v2。
- **预期**：发布 v2（旧 v1 保留可回滚）；06-01 达标率 1/3→2/3=66.67%；超时清单 {A,D}→{A}；积压 4 不变；期初/新增/解决/重开/期末不变；F2 4 行不变；S1 守恒不变且华南站点/三组达标率 0/1→1/1。
- **实际**：batch2 committed → v2（cutoff 不变）；`validate --fixture late` 391/0；看板/验证通过 06-01 显示 2/3=66.67%、F1 仅 helpdesk:A、F2 4 行（A,C,D,E）不变、S1 全体 1/4/2/1/4/4/0/是/2/3/66.67%、华南/三组 1/1=100%。v1 与 v2 快照并存，可通过 `rollback.ps1` 切回（见 M07 演练）。
- **证据**：`evidence/M02/import-late-*.json`、`validate-late.json`；`evidence/M09/browser-qa.json`（06-01 全部与筛选核对）；`fixtures/late/EXPECTED.md`。
- **遗留**：无。

### 3.5 M05 只有待定工单、无数据、跨周边界、零分母 — PASS

- **环境**：固定样本矩阵（每组独立清空 `ops_dw` 后迁移+导入）与 review01 的 07-20 部分周/无快照周。
- **命令**：`python src/qa_fixture_matrix.py --port 13326 --out <home>/evidence/fixture-matrix.json`（离线可重复；review01 上勿在保留数据时运行）与浏览器空态检查。
- **预期**：
  - `pending_only`：仅有未到期且未回复的新工单（2025-12-01 部分周，period_end 12-07 23:30）：新增 2 / 期末 2 / 待定 2 / 超时 0 / 达标率显示"暂无到期样本"（零分母不显示 100% 或 0%）；
  - `boundary`：跨周边界事件归周正确（06-01 00:00 事件属新周；06-08 00:00 事件属 06-08 周；期末/期初守恒），F 不进本周；
  - `edge`：跨周重开（09-14 00:00 REOPEN 归 09-14 周）、P2 恰 4h 达标 / 超 1 秒不达标、跨来源同号区分、未回复未到期计入待定；
  - 无快照周（如 2026-03-04）看板显示空态（KPI 0/0、K6 显示区间文案、V1 显示"该周无快照"，清单为空、无报错）。
- **实际**：
  - 矩阵 13/13 通过：`pending_only` 144/0（2025-12-01：新增 2、期末 2、待定 2、超时 0、达标率"暂无到期样本"）；`boundary` 254/0；`custom_week` 259/0；`edge` 261/0（09-07：新增 6 / 解决 4 / 期末 2 / 达标 3/5=60.00% / 待定 1 / 超时 1（portal:T-1001；T-1004 已回复超 1 秒只进分母不达标）；09-14 部分周：期初 2 / 重开 1 / 期末 3 / 超时 1）；`pending` 144/0；`golden` 374/0。
  - review01 07-20 部分周：期初 4180 / 新增 1 / 解决 0 / 重开 0 / 期末 4181 / 待定 1（helpdesk:BIG-BND-01）/ 超时 1473 / 达标率"暂无到期样本"（K6）；浏览器空态周 2026-03-04：KPI 全 0、K6 显示"该周无可用周"类提示且不出现 100%、V1 显示"该周无快照"、清单 0 行、无控制台错误（详见 §3.9）。
- **证据**：`evidence/qa/fixture-matrix.json`、`fixtures/scenarios/{pending_only,boundary,custom_week}/EXPECTED.md`、`fixtures/edge/EXPECTED.md`、`evidence/M09/`。
- **遗留**：无。

### 3.6 M06 未创建先解决、错误时区、缺字段 — PASS

- **环境**：review01（已发布 v3）与矩阵空库。
- **命令**：`./scripts/import.ps1 -RunId review01 -Fixture bad_mixed`（`fixtures/scenarios/bad_mixed/events.csv`，18 数据行）；矩阵 `bad_mixed_empty` 与 `conflict_standalone`。
- **预期**：坏批整批拒绝并保持空态/旧版：逐行记录 row_no 与原因（缺 `ingested_at`、时间缺时区、非法优先级/事件类型、同刻无法定序、解决后乱序回复、开放状态重开、属性中途变化等）；合法行（H、I）也被 `BLOCKED_BY_BATCH` 隔离不发布；批次级 `BATCH_REJECTED` 记录于 row 0；指针不变。
- **实际**：
  - review01：batch7 `rejected`（input 18 / new 0 / rejected 9 / blocked 9），逐行 row_no/error_code 与 `fixtures/scenarios/bad_mixed/expected.json` 完全一致；指针保持 v3；随后 `validate --fixture big` 1171/0。
  - 空库 `bad_mixed_empty`：86/0（1 warning：q_conservation 无行可查属预期）；`conflict_standalone`：批次 rejected，versions=0 / events=0 / pointer 空，`validate --fixture conflict` 校验空态通过。
  - 具体行号：row4 缺 `ingested_at`（`MISSING_FIELD`）、row5 无时区（`BAD_TIMESTAMP`）、row6 P3 非法（`BAD_PRIORITY`）、row7 首事件 RESOLVE（`MISSING_CREATE`/`INVALID_TRANSITION`）、row8/9 同刻 RESOLVE+REOPEN（`AMBIGUOUS_ORDER`）、row10 解决后 REPLY（`INVALID_TRANSITION`）、row11/12 开放状态 REOPEN（`INVALID_TRANSITION`）、row13/14 属性中途变化（`ATTRIBUTE_CHANGE`）；row15/16（H/I）合法但 `BLOCKED_BY_BATCH`。（逐行码以 `fixtures/scenarios/bad_mixed/expected.json` 为准。）
- **证据**：`evidence/M06/m06-bad-mixed-rejected.json`、`evidence/M03/m03-m06.json`、`evidence/qa/fixture-matrix.json`、`fixtures/scenarios/bad_mixed/EXPECTED.md`。
- **遗留**：无。

### 3.7 M07 候选生成后、切换前故意中断 — PASS

- **环境**：独立实例 m07（MySQL 13329 / Metabase 13003），空数据目录 `-Fresh` 初始化；演练脚本 `scripts/qa-m07-rollback.ps1` → `src/qa_m07_rollback.py`；不触碰 review01/restore01 与外部进程。
- **命令**：`./scripts/qa-m07-rollback.ps1 -RunId m07 -DbPort 13329 -WebPort 13003 -NoCollect -Json`（2026-12-28 16:23:32–16:33:42，总 610.31s；断言 1187/1187 通过，0 warnings，ok=true，exit 0）。
- **预期**：
  - 中断点 1（`-CrashStage started`）：批次行已提交为 `started` 后进程退出，无事件/快照/指针；备份拒绝；重跑自动回收陈旧批次并发布 v1，且只发布一次；
  - 中断点 2（`-CrashStage before_commit -HoldSeconds 20`）：候选事务未提交期间，第二连接只见旧指针 v2 与旧版数据；崩溃后批次仍 `started` 且无 v3 可见行；备份拒绝；重跑回收并发布 v3；
  - 回滚：`rollback` 切回旧版本后视图/看板读数回退，`snapshot_log` 追加 ROLLBACK（操作者/原因/时间）；回滚后新导入生成新版本并记 PUBLISH；历史版本行保留。
- **实际**：
  - **阶段 1（started 中断）**：崩溃导入 rc=3，batch 1 `started`（raw 0、versions 0、ticket_event 0、published_version null）；`backup.ps1` 拒绝（rc=1，`backup refused: 1 import batch(es) still in status='started'`，备份目录 0→0，拒绝后 `/api/health` 仍 200）。重跑 golden：batch 1 自动标记 `rejected/INTERRUPTED_BEFORE_COMMIT`（`reject_row` row 0，orphan 0），batch 2 发布 v1；`validate golden` 389/0；`verify_metabase --expect golden` 352/352。
  - **阶段 2**：导入 late → batch 3 发布 v2（1→2）；`validate late` 406/0；`verify --expect late` 343/343。
  - **阶段 3（before_commit 中断）**：后台 big `-CrashStage before_commit -HoldSeconds 20`（rc=3，batch 4）。hold 期间第二连接观测：`import_batch` 4 行（batch 4 `started`，before/after NULL、计数 NULL/0；batch 1 rejected、batch 2 v1、batch 3 v2）；`snapshot_version`=[1,2]、`snapshot_log` 2 行（PUBLISH None→1、1→2）；已发布 v2/late；`ticket_event`=12；`weekly_ticket` v1 12 行 / v2 12 行；06-01 周 met2/due3/overdue1/rate 66.67%；F1 含 A,C,D,E；`/api/health` 200；`status.ps1` 显示 `active_imports=1, published_version=2`。崩溃后（未恢复）：batch 4 仍 `started`、无 v3 行、无未提交可见行、`ticket_event`=12、指针仍 v2；备份再次拒绝（batch 4，目录 0→0）。重跑 big：batch 4 回收为 `rejected/INTERRUPTED_BEFORE_COMMIT`，batch 5 发布 v3（29826 事件/10507 工单/9 周，2→3；cutoff 2026-07-20 00:00 北京）；`validate big` 1086/0（含 2 个中断批）；`verify --expect big` 291/291。**未出现第二次发布，无半成品版本可见。**
  - **阶段 4（回滚链与重放）**：rollback 3→2（actor `m07-drill`）→ `validate late` 438/0、`verify --expect late` 343/343；rollback 2→1 → `validate golden` 438/0、`verify --expect golden` 352/352。`snapshot_log` 最终 6 行（#1 PUBLISH None→1 batch2；#2 PUBLISH 1→2 batch3；#4 PUBLISH 2→3 batch5；#5 ROLLBACK 3→2 v2 actor=m07-drill batch_id=null；#6 ROLLBACK 2→1 v1；#7 PUBLISH 1→4 batch9；log_id=3 为空号——before_commit 崩溃事务内 INSERT 的自增值随事务回滚，印证未提交行从未可见）。改名副本（`events-late-renamed.csv`，sha 同 late）→ batch 6 `duplicate`（before/after=1/1，不发布）；conflict → batch 7 `rejected`（in3/new0/rej2/blk1；r0 BATCH_REJECTED、r2/r4 CONFLICT_KEY_CONTENT、r3 BLOCKED_BY_BATCH；G 未入库）；再导 late → batch 8 `duplicate`；`rollback_extra.csv`（1 行 `EXTRA-1`，06-08 09:00 +08:00）→ batch 9 发布 v4（before 1→after 4，PUBLISH 1→4）。v4 实测：`golden+late+big+extra`（事件仅追加、回滚不删事件）= 29827 事件/10508 工单/9 周；06-08 new=1760/open_start=4/open_end=705/met=1006/due=1753/pending=7/overdue=252/rate=57.39%；06-15 起各周 open_start/open_end/overdue 各 +1；F 视图 06-08 含 `helpdesk:EXTRA-1`（开放、超时），`v_pending_list` 不含；`validate` 不在 v4 后运行（v4 非单一夹具状态，由 DB/视图断言覆盖）。
  - **阶段 5**：矩阵 13/13 组全通过；stop 10.5s（`taskkill_force_after_graceful_unsupported` / `mysqladmin_shutdown`），stop-again 1.5s 幂等；隔离校验通过（home 无残留进程、13329/13003 释放、全机 0 mysqld/java）。
  - **偏差（如实记录）**：① v4=golden+late+big+extra 而非计划预估的 golden+extra（原因：事件追加式 + 回滚只移指针），v4 后不跑 validate；② setup-metabase 直调、preflight `-NoEvidence` 以免覆盖 review01 的 M08/M01 证据；③ 回滚后的看板画面未做浏览器截图（browser 只在 review01 v3 上运行），回滚状态由 `validate` 438 项 + `verify_metabase --expect late/golden`（343/352）及 `v_published_status`/`snapshot_log` API 断言验证。
- **证据**：`evidence/M07/`（68 文件：`m07-summary.json`、`m07-run.log`、`m07-interrupt-started.json`、`m07-hold-observation.json`、`m07-interrupt-before-commit.json`、`m07-rollback.json`、`m07-snapshot-log.json`、`m07-extra-v4.json`、`m07-validate-*.json`、`m07-verify-*.json`、`m07-fixture-matrix.json`、`rollback_extra.csv` 等）；原始运行产物在 `<home>/evidence/m07-*`。
- **遗留**：① 回滚后 UI 画面未单独截图（以 API/视图断言替代）；② attempt 1–5 的调试失败（报告字段、锚点笔误、断言期望）归档于 `<home>/logs/qa-m07/attempt1..5`，不影响最终结果（最终 run=attempt 6）；③ 回滚演练在独立实例 m07 上执行，不在 review01 上（review01 保持 v3 big 作为主验收证据）。

### 3.8 M08 查看者与维护者分别登录 — PASS

- **环境**：review01（13326/13000），两个非管理员测试账号 `viewer@service-ops.local`（只读查看者）、`analyst@service-ops.local`（分析维护者），密码随机生成存 `<home>/secrets/metabase_users.json`（不入仓库）。
- **命令**：`./scripts/verify-permissions.ps1 -RunId review01`（MySQL 授权矩阵 + Metabase 访问边界 `verify_metabase.py --access-only` + 完整 `verify_metabase` 291 项）；浏览器以 viewer/analyst 登录（§3.9）。
- **预期**：
  - 查看者：可登录、可看「运营验收」集合与两张看板、可运行已保存卡片；不能改卡片/看板/集合、不能 SQL 自助、看不到未授权集合、`/admin` 被拒、`/api/database` 为空；
  - 维护者：可编辑「运营验收」内卡片/看板（含 SQL 卡片、可 native 查询分析源视图）、不能改管理员/连接设置/全局权限/组、不能访问 ops_dw 底表；
  - 数据库层：bi_reader 仅 10 个 ops_report 视图 SELECT；写 ops_report/读 ops_dw 报错。
- **实际**：
  - MySQL 授权矩阵 107/0：各账号授权与上表一致；`bi_reader` 对底表/写操作均被拒（Access denied / command denied）；`ops_loader` 不能 DDL；`ops_view_owner` 无写/DDL/全局权限；`mb_runtime` 仅 mb_app；视图 definer 全部 `ops_view_owner@127.0.0.1`；10 视图授权。
  - Metabase 访问边界 110/110：viewer 可读集合与两看板、可跑已保存卡片；POST/PUT/DELETE 卡片/看板/集合/数据源/设置/用户/组/权限图均 403；adhoc native 403、query-builder 不可用；`/api/database` 为空、`/api/database/2`/`/metadata` 403；`/admin` 页面被重定向/无管理入口。analyst 可建/改/删临时卡片与看板（测试后清理）、可 native 查询分析源视图、`/api/database` 仅分析源；改设置/连接/组/权限图 403；不能访问 ops_dw 表（分析源只暴露 ops_report 视图，且 bi_reader 仅视图 SELECT）。
  - 权限实现口径（0.66 OSS 实际约束）：集合权限 Admin 全 write、维护者 root=read + 运营验收=write、查看者 root=read + 运营验收=read、All Users=none；数据权限 Admin full、维护者仅分析源 = unrestricted + query-builder-and-native、查看者与分析源 = unrestricted + create-queries=no（0.66 OSS 无 blocked 高级权限，PUT 会 402；legacy-no-self-service 连已保存卡片都不可运行，故不可用）、其它库 = legacy-no-self-service + no；magic groups（All tenant users / Data Analysts）保留。All Users 集合无写/自助权限，组权限取并集不越权。
  - 浏览器：viewer 登录后无编辑/新建入口，`/admin` 访问被拒；analyst 可见编辑入口并可打开卡片编辑界面（详见 §3.9）。
- **证据**：`evidence/M08/verify-permissions.json`、`verify-permissions.txt`、`verify-metabase-access.json`、`setup-metabase.json`、`setup-metabase.log`；`evidence/permissions/`；§3.9 截图。
- **遗留**：0.66 OSS 的只读查看者必须使用 `view-data=unrestricted + create-queries=no`（而非 `legacy-no-self-service`），这是产品版本约束，已在 `docs/scope.md`、`docs/dashboard.md` 与 `docs/uat.md` 如实记录；查看者无法 adhoc/SQL 自助的设计目标仍达成；未启用付费高级权限。

### 3.9 M09 1366×768 与 1920×1080 浏览器验收 — PASS

- **环境**：review01（13326/13000，v3 big；看板 主管周报=12、跟进清单=13、集合「运营验收」=5）；Chrome 159.0.8154.113（headless=new，每次运行独立临时 profile，结束后清理；Node v24.21 内置 WebSocket+fetch 直连 CDP，无 npm 依赖）；测试角色 admin@service-ops.local、viewer@service-ops.local（只读查看者）、analyst@service-ops.local（分析维护者），凭据来自 `<home>/secrets/`；两视口 1366×768 与 1920×1080。
- **命令**：`node src/qa_browser.mjs --web-port 13000 --run-id review01 --expect big --clean`（只读：不改数据/卡片/看板；运行耗时 15:32:28–15:38:52，约 6 分 24 秒）。
- **预期**：
  - 两视口下主管周报/跟进清单可加载，K1–K8、T1/T2、S1、V1、F0–F7 数值与 API/口径一致；操作周/站点/团队筛选，数字随之变化且与 `ops_report` 视图/卡片 API 交叉核对一致；
  - 06-01（golden+late 口径：新增 4/期初 1/解决 2/重开 1/期末 4/达标 2/3=66.67%/待定 1/超时 1）、华南+三组筛选、07-20（零分母显示「暂无到期样本」）、03-04 无快照周（空态）均正确；
  - K1–K8 点击数值带同条件进入跟进清单；长字段/大表格可读（`-full` 全看板截图内容到底）；viewer 无编辑入口且 `/admin` 被拒；analyst 有编辑入口；
  - 无关键控制台错误/未捕获异常；不泄露 `Users/...` 本机路径。
- **实际**：
  - **640/640 项检查通过、0 失败**；48 张截图（38 常规 + 10 张 `-full.png`：主管周报 1366×1542 / 1920×1542，含 K1–K8、T1、T2、S1、V1；跟进清单 1366×2186 / 1920×2186，含 F0–F7、V1）。PIL 行墨迹分析确认 `-full` 内容到底（supervisor `-full` lastInkRow=1415 对 DOM maxBottom=1416；followup `-full` lastInkRow=2059 对 maxBottom=2060；分带采样 followup 8 带 1.2–5.3%、supervisor 带 1–7 有 0.5–3.8%，仅最底 padding 带≈0），修复了首轮 `-full` 仅顶部有内容的截图问题。
  - **数据锚点（两视口、admin 及可访问角色均核对）**：06-01 全部 K1=4、K2=1、K3=2、K4=1、K5=4、K6="2/3 = 66.67%"、K7=1、K8=1；S1 7 行守恒（全体 期初1/新增4/解决2/重开1/期末4/计算期末4/差异0/是/达标分子2/到期分母3/66.67%；站点华东 1/2/1/0/2/2/0/是/1/1/100.00%，华北 0/1/1/1/1/1/0/是/0/1/0.00%，华南 0/1/0/0/1/1/0/是/1/1/100.00%；团队一组同华东、二组同华北、三组同华南）；T1/T2 8 周折线图正常渲染。华南站点+实施三组：K1=1、K2=0、K3=0、K4=0、K5=1、K6="1/1 = 100.00%"、K7=0、K8=0，S1 3 行（全体/站点华南/团队三组均 0/1/0/0/1/1/0/是/1/1/100.00%）。07-20（latest）：K1=1、K2=4180、K3=0、K4=0、K5=4181、K6="暂无到期样本"、K7=1、K8=1473，V1 显示 v3 / 数据周 2026-07-20~07-26 / 数据截至 2026-07-20 00:00 / 部分周。2026-03-04 无快照周：K1–K8=0（K6="暂无到期样本"）、清单空、V1 显示无快照/所选周无数据。
  - **跨看板同条件跳转**：点击 K1 数值（06-01 全部，值 4）→ 跟进清单 `/dashboard/13?site=全部&team=全部&week=2026-06-01`，F0=期末开放 4 / 超时未响应 1 / 本周新增 4 / 待定 1 / 期初结转 1 / 解决次数 2 / 重开次数 1，F1 仅 `helpdesk:A`，F2 4 行（A,C,D,E），F3 4 行，F4 3 行（解决 2 + 重开 1）；点击 K5 数值（期末积压 4）→ 同条件跟进清单；S1 守恒表不提供点击（0.66 原生 SQL 表格单元格 click_behavior 不生效，已在 `docs/dashboard.md` 说明）。
  - **角色与权限（UI+API）**：viewer 登录后 collection/dashboard `can_write=false`、无编辑/保存按钮、直接访问 `/admin` 与 `/admin/settings` 被拒、`POST /api/collection` 403，仍可查看「运营验收」集合与两张看板；analyst `EDIT_DASHBOARD=true`、组 [1,5]、`can_write=true`、可见编辑入口并可打开卡片编辑界面；admin 组 [1,2]、可编辑。UI 中的「新建/创建新集合」等入口对 viewer 虽可见但服务端拒绝（0.66 前端行为，服务端边界以 API 403 为准）。
  - **控制台/网络**：unexpected console/log/http = 0、未捕获异常（Runtime.exceptionThrown）= 0、可见错误文本 = 0。共 6 条 console error（全部在 6 个登录场景：登录前 `/api/user/current` 401 探测输出 "Object"；登录后所有场景 console.error=0）、88 条 log error（CSP inline event handler 54 条〔Metabase 自身 bundle 被 CSP 拦截，不阻塞渲染/交互〕+ 401 加载失败 6 条 + 403 加载失败 28 条）、34 条 HTTP 4xx（401 `/api/user/current`×6 登录前探测 + 403 `/api/setting/version-info`×28 非管理员版本探测；admin 无 403）。均无堆栈、无图表/查询报错、无可见错误文本，逐条记录并按「良性/非预期」分类于 `evidence/M09/console-errors.json`（任何非预期 console/exception/log error 都会判该项失败）；`browser-qa.json` 的 640 项检查全部通过（admin 388、viewer 190、analyst 62；每视口 320）。
  - **`last_used_param_values` 机制（0.66 行为，非配置缺陷）**：Metabase 按「用户+看板」记住上次筛选值并覆盖参数 `default`。最终整轮开始时 API 读到的初始值：admin 主管周报 week=['2026-07-20']、site/team=['全部']，viewer/analyst 均为 latest/全部；脚本先显式 `?week=latest` 归位再验证 admin 无参打开=latest、viewer 首次无参走 default=latest；首轮验收中曾观察到 admin 因先前访问过 2026-03-04 而使无参打开落到 2026-03-02 无快照周（服务端记忆），显式传参即正确。验收/演示请显式携带 `?week=...&site=...&team=...`，已写入 `README.md`、`docs/dashboard.md`、`docs/runbook.md`。
  - 脚本全程只读；API 交叉核对（`browser-qa.json.api_crosscheck`）与页面数值一致；证据文本无本机用户目录绝对路径（已脱敏为占位符）。
- **证据**：`evidence/M09/browser-qa.json`（640 项检查、`api_crosscheck`、`session_users`、`last_used_initial`、`dashboard_ids`、`screenshots`）、`evidence/M09/console-errors.json`、`evidence/M09/run.log`、`evidence/M09/screenshots/`（48 张，含 10 张 `-full.png`）。
- **遗留**：① 截图由无头 Chrome + CDP 生成（非人工肉眼评审；模型无法读图），质量通过 DOM 断言、640 项数据/布局检查、48 图幅与 `-full` 行墨迹采样验证；② 0.66 UI 对 viewer 仍显示「新建/创建新集合」入口但服务端 403，已如实记录；③ S1 单元格点击跳转未生效，改由 K1–K8 数值跳转满足「从汇总进入同条件清单」。

### 3.10 M10 万单数据、性能与空白实例恢复 — PASS

- **环境**：review01（13326/13000，v3 big，7 批次：golden、late、big 及 M03/M06 的 4 个不发布批次）；restore01（13327/13001，由 review01 备份恢复到全新空 datadir，review01 已停止）；共享开发机（i5-13500HX，15.7 GiB RAM，运行期可用约 2.2–2.5 GiB；MySQL 8.4.7；Metabase v0.66.3.4；PyMySQL 1.2.4）。
- **命令**：
  ```powershell
  python src/generate.py --fixture big --out fixtures/big
  ./scripts/import.ps1 -RunId review01 -Fixture golden ; ./scripts/import.ps1 -RunId review01 -Fixture late ; ./scripts/import.ps1 -RunId review01 -Fixture big
  python -m src.validate --run-id review01 --port 13326 --fixture big --report <home>/evidence/validate-review01-big.json
  python src/perf_probe.py --db-port 13326 --run-id review01 --out evidence/M10/perf.json
  ./scripts/backup.ps1 -RunId review01     # 停 Metabase、quiesce、三库 dump；完成后 Metabase 保持停止
  ./scripts/stop.ps1 -RunId review01       # 恢复前完全停止原实例
  ./scripts/restore.ps1 -From review01 -To restore01 -DbPort 13327 -WebPort 13001 -VerifyExpect big
  ```
- **预期**：① 8 个完整周、≥10,000 张不同工单、3 个站点，不能拿事件行数冒充工单数；② 留存种子/摘要、两条核心查询的 EXPLAIN 与各 5 次耗时；③ 暂停写入并备份三库（ops_dw / ops_report / mb_app），核对视图定义者与权限；④ 在原实例停止时向新空实例恢复，UI 重新绑定分析源并核对实际端口，重验版本/角色/看板；⑤ 记录恢复耗时；备份与密钥不进报告包。
- **实际**：
  - **数据规模**：`big` 夹具 seed=20260601，CSV 29,826 数据行（SHA256 `aeed786331eee348b36137827689d1fca8dfb36650239ae4d3cc7c02296d2859`），`ticket_event` 29,826 行；不同 `(source,ticket_id)` 10,507 个（不同 `ticket_id` 10,447 个，含 60 个跨来源同号对）；3 个站点（华东/华南/华北）、3 个团队；物化 9 周 = 2026-05-25 起 8 个完整周（05-25…07-13）+ 07-20 部分周（cutoff 2026-07-20 00:00，新增 1 即 BIG-BND-01、期初 4180、期末 4181、待定 1、超时 1473、达标率暂无到期样本）。每周新增：05-25=1、06-01=4、06-08=1759、06-15=1717、06-22=1737、06-29=1754、07-06=1791、07-13=1743、07-20=1；weekly_ticket 47,241 行。`validate --fixture big`（含 7 批次）1,171 检查 / 0 失败 / 0 警告；独立 `big_standalone` 组 1,022/0，`golden_late_big` 组 1,056/0。摘要与逐周表见 `fixtures/big/EXPECTED.md`、`evidence/M02/validate-big.json`。
  - **性能（基线，未改 schema/索引/SQL；详细见 `evidence/M10/perf.md`）**：Q1 = 主管周报守恒与达标率汇总（`S1_conservation.sql`，selected/latest week 2026-07-20，全部/全部，7 行）：warm-up 1340.83 ms，5 次 1392.07 / 1845.49 / 1977.58 / 1875.79 / 1639.95 ms，中位数 1845.49 ms（4 次采集区间 1.48–1.85 s，共享开发机波动）；结果校验 34/34；EXPLAIN/ANALYZE：`weekly_ticket` 走 PRIMARY 前缀 `(snapshot_version, week_start)`（key_len=11，估算 3327 行），派生表三路 UNION ALL 各评估一次，会话 Handler_read_next=1,275,273（≈3× 单周 425k）。瓶颈 = 视图被 3 路 UNION ALL 重复评估 + 周过滤未下推；探针重写（单 base + 周下推，结果逐行一致）最新周 463.62 ms（3.98×）、06-08 周 26.53 ms（56.92×），本轮保持既有验收基线不改，列为后续优化项。Q2 = 跟进清单期末开放明细（`F2_open_at_end_list.sql`，latest，4181 行）：warm-up 114.20 ms，5 次 103.59 / 108.17 / 86.40 / 97.54 / 97.16 ms，中位数 97.54 ms；结果校验 13/13；走索引 `ix_weekly_ticket_summary`（ref key_len=77），filesort 4181 行，无瓶颈。检查环境：MySQL 8.4.7、buffer pool 256 MiB、sort_buffer 256 KiB、i5-13500HX（20 逻辑核）、可用内存约 2.5 GiB。
  - **备份**：`backup.ps1 -RunId review01` exit 0；`backup_id=20261228T072342Z`，耗时 6.17 s；三库 dump 体积 ops_dw 27,111,209 B / ops_report 37,642 B / mb_app 5,496,804 B；manifest 29,945 B（SHA256 `26bec75c…`），14 文件哈希校验通过；grants 7 账号 + grants.sql；recovery 目录含 account_rebuild.md、credentials.backup.json（无 root 明文）、metabase_admin.backup.json 与加密密钥（仅记录指纹 `a941aca0…`）；quiesce 时 active_imports=0，RO 已验证并释放；Metabase 停后保持停止；备份行数 ops_dw 12 表+5 视图 107,011 行、ops_report 0 表+10 视图、mb_app 201 表+23 视图 7,495 行。备份证据 `evidence/M10/backup-*.json`、`evidence/M10/backup-manifest.json`、`evidence/M10/backup-grants-*`；备份包本体在 `<home>/backups/`（未入仓库）。
  - **恢复**：首次失败于重新绑定分析源（`rebind_datasource.py` 丢 `allowPublicKeyRetrieval=true`，JDBC 报 RSA public key 不可用），修复后清理失败目录重跑：`restore.ps1 -From review01 -To restore01 -DbPort 13327 -WebPort 13001 -VerifyExpect big` exit 0，总耗时 120.92 s（初始化 5.1 / 引导 2.1 / 导入 21.63 / 启动 Metabase 21.61 / 重绑 2.9 / verify 59.19）；行数/表/视图/定义者/授权与 backup manifest 一致；`source_instance_db_read=false`；分析源端口重绑为 13327；`admin_role=admin`；verify_metabase 291/291；唯一警告为 `root@127.0.0.1` 授 `SET_ANY_DEFINER` 回退（由 ops_migrate 完成定义者重建，结果正确）。`restore01` 上独立复核：`validate --fixture big` 1,171/0/0；MySQL 权限矩阵 107/0；Metabase 访问边界 110/110；精简浏览器 1366×768 admin+viewer 289/289、22 截图（5 张 -full，图幅 1366×1542/1366×2186，行墨迹到内容底部），06-01、华南+三组、07-20、03-04 空态、K1/K5 跳转、viewer 只读与 `last_used` 归位全部一致。恢复耗时与逐步计时见 `evidence/M10/restore-restore01.json`、`evidence/M10/restore-restore01-run.log`；其余证据 `evidence/M10/restore-restore01-{verify-metabase,validate-big,verify-permissions,verify-metabase-access,rebind}.json` 与 `evidence/M10/restore-ui/`。
  - **last_used 观察**：备份中 admin 的 supervisor 上次筛选为 2026-03-04（M09 收尾最后访问的 03-04 空态场景），恢复后 admin 无参首次打开显示 03-04（viewer/analyst 为 latest）；显式 `?week=latest` 即归位。`last_used_param_values` 属用户+看板偏好，随 app db 备份保留，非数据缺陷。
  - **备份/密钥隔离**：`<home>/backups/` 与 `<home>/secrets/` 均不入仓库；证据收集器只复制脱敏后的 manifest/grants/恢复报告，扫描无口令/加密密钥明文。
- **证据**：`fixtures/big/{events.csv,EXPECTED.md,manifest.json,expected.json}`、`evidence/M02/validate-big.json`、`evidence/M10/perf.json`+`perf.md`、`evidence/M10/backup-*.json`+`backup-manifest.json`+`backup-grants-*`、`evidence/M10/restore-restore01*.json`+`restore-restore01-run.log`、`evidence/M10/restore-ui/`、`evidence/M02/verify-metabase-big.json`。
- **遗留**：① Q1（S1 守恒汇总）约 1.85 s，优化方案（重写单 base + 周下推）已留档待后续实施，本轮未改；② 备份时 Metabase 在 Windows 只能强制停止（MySQL 干净停），恢复后已验证数据一致；③ 备份中的 admin `last_used` 会随恢复保留（见上）；④ 外部并发项目干扰生产机运行导致的 review01 重启记录见 §4.1。

## 4. 环境事件与偏差说明（如实记录）

1. **外部进程误杀（review01，14:19）**：运行期间 review01 的 mysqld 无日志消失（mysql.log 无 SHUTDOWN，Windows 事件无记录）。同时段本机有另一并发项目（Karate 班线预订可靠性测试工程）在跑独立验收且资源紧张；经检查其脚本仅按自身 my.ini/PID 启停，未发现直接指向 13326/13000 的操作，无法确证根因。处置：`start.ps1 -RunId review01` 复用 datadir 重启（MySQL 4.61s / Metabase 39.24s），数据完整（v3、29826 事件、10507 工单、9 周），随后复跑校验 291/291 与浏览器/性能采集。该事件不影响任何结论，但耗时与重启记录保留在 `evidence/M01/restart-review01.log`。
2. **Metabase 0.66 的 `last_used_param_values` 行为**：服务端按「用户+看板」记住上次筛选值并覆盖参数默认值；全新用户首次无参打开才走 `latest`。因此无参打开可能显示上次使用的周（早期 admin 访问过 2026-03-04 导致出现"该周无快照"）。这是产品行为而非配置缺陷；验收与演示统一使用显式 URL 参数（`?week=...&site=...&team=...`），文档已写明。
3. **本机 ANSI CP932 + 中文主机名**：JVM 原生主机名乱码导致 Quartz `InetAddress.getLocalHost()` 失败；运行时用 `-Djdk.net.hosts.file` 局部 hosts 覆盖（不改系统 hosts/DNS），已在 `docs/runtime.md` 说明。
4. **Metabase OSS 0.66 权限能力边界**：无 `blocked` 数据权限（402）；查看者采用 `view-data=unrestricted + create-queries=no`（详见 §3.8 遗留）。
5. **S1 表格单元格点击跳转不生效**（0.66 原生 SQL 表）：跨看板跳转由 K1–K8 指标卡数值提供并实测通过；S1 已从 `config/cards.json` 移除 link_to，看板描述与文档一致。
6. **查询行上限**：Metabase 0.66 默认 2000 行；平台在设置中将 `unaggregated-query-row-limit`/`aggregated-query-row-limit` 设为 10000 并读回校验，否则 big 态 4181 行清单会被截断。
7. **数据规模口径**：计划要求"8 个完整周、至少 1 万张不同工单、3 站点"。`big` 夹具物化 9 周 = 05-25..07-13 八个完整周 + 07-20 部分周（cutoff 2026-07-20 00:00）；10,507 个不同 `(source,ticket_id)`（10,447 个不同 ticket_id，60 个跨来源同号对）分布在 8 个完整周内；截断事件 BIG-BND-01 在 07-20 00:00 创建，只出现在部分周（期初 4180 / 新增 1 / 期末 4181 / 待定 1 / 超时 1473）。不能以事件行数替代工单数：29826 为事件行数，10507 为不同工单数。
8. **Q1 性能（S1 守恒汇总）**：中位数约 1.85 s（4 次采集 1.48–1.85 s），瓶颈为视图被 3 路 UNION ALL 重复评估且周过滤未下推；探针显示重写 S1（单 base + 周下推，结果逐行一致）可提速约 4–57×。本轮为保持已验收基线与文档/截图一致未改 S1 SQL；方案与实测数据留档于 `evidence/M10/perf.md`，列为后续优化项。Q2 中位数约 98 ms 无瓶颈。
9. **夹具口径澄清**：早期讨论中"09-14 周 0+0-0+1=1"是单张重开工单口径；合并 `edge` 夹具含结转单，09-14 部分周期初 2 / 重开 1 / 期末 3；`pending_only` 按"已解决但未回复且未到期仍计待定"字面口径保留 1 笔待定（`fixtures/EXPECTED.md` 已说明）。C 晚回复 1 分钟进分母不达标、不进超时未响应清单。
10. **测试覆盖的边界**：自动化校验 109 离线测试 + 矩阵 13 组 + validate 3700+ 项检查 + verify_metabase 291 项 + 权限 107+110 项；浏览器与恢复为真实进程/真实 Chrome 验证（见 §3.9/§3.10）。
11. **M07 演练调试（attempt 1–5）**：独立实例 m07 的空库首启约 4–5 分钟；前 5 次尝试因报告字段/断言期望问题中止并归档于 `<home>/logs/qa-m07/attempt1..5`：attempt 1 报告无 `candidate_version`（改为按 outcome 派生，未改 `load.py` 契约）；attempt 2 `verify_metabase --expect late` 06-01 K8 锚点笔误（2→1，已修正）；attempt 3 hold 期间 `import_batch.before_version` 尚未写入（NULL 属正常契约，断言改为 NULL）；attempt 4 hold 期间批次行数 4 而非 5（修正）；attempt 5 `EXTRA-1` 断言把站点/团队编码写成中文名（改为 `east`/`team1`）；attempt 6 全量通过（1187/1187）。
12. **M07 回滚后画面与 v4 偏差**：计划预估 rollback 后 v4=golden+extra，但事件为追加式（回滚只移指针、不删历史），实际 v4=golden+late+big+extra（29827 事件/10508 工单/9 周，cutoff 仍 2026-07-20）；v4 后未跑 validate（由 DB/视图断言覆盖）。回滚后的看板读数由 `verify_metabase`（343/352 项）与 `v_published_status`/`snapshot_log` API 断言验证，未单独截 UI 图（browser 仅覆盖 review01 v3）。

## 5. 隐私、安全与合规

- 仓库内不含：JAR/ZIP/JDK/MySQL 二进制、MySQL datadir、备份包与 dump、`secrets/`（口令/加密密钥/metabase 用户口令）、个人身份信息、真实业务数据；`.gitignore` 排除 `*.jar *.zip *.log secrets/ backups/ instances/ logs/` 等（`!evidence/**/*.log` 为例外，脱敏后的验收日志随证据入仓）。
- 合成数据：全部工单/站点/团队/事件为生成器构造，无真实客户；截图与日志仅含合成编号（helpdesk:A、T-00001 等）与 127.0.0.1。
- 凭据：全部随机生成并仅存 `<home>/secrets/`；证据由 `src/collect_evidence.py` 白名单复制并做路径/口令/密钥脱敏（规则见脚本）；备份恢复密钥单独存于备份包 `recovery/`（位于受保护的 `<home>/backups/`，不入仓库/报告包）。
- 扫描结果：仓库全量文本扫描未发现真实口令/密钥（见 `evidence/INDEX.json` 的 sanitize 统计）；本机用户目录绝对路径已清理为占位符。
- 未上传 GitHub、未推送远端；仓库仅本地提交（如执行 `git commit`）。

## 6. 交付物核对（对照计划书 §交付清单 L152）

| 要求 | 交付位置 | 状态 |
|---|---|---|
| README | `README.md` | 已交付 |
| 锁文件 | `versions.lock` | 已交付（Metabase v0.66.3 / JAR 内部 v0.66.3.4、PyMySQL 1.2.4、MySQL 8.4.7、JDK 25.0.5.1+2、SHA256、来源 URL、日期、验签状态） |
| 数据字典 | `docs/metrics.md`（§1.3 逻辑模型与字段、§2–§3 指标定义）、`docs/state-machine.md` | 已交付 |
| 事件状态图 | `docs/state-machine.md`（Mermaid + ASCII + 周快照求值 + 批次/版本状态机） | 已交付 |
| 迁移及导入工具 | `sql/migrations/`、`src/migrate.py`、`src/load.py`、`scripts/import.ps1` | 已交付 |
| 固定样本 | `fixtures/`（10 组：golden/late/pending/edge/big + 5 场景；含 events.csv/manifest/expected/EXPECTED.md） | 已交付 |
| 报表 SQL | `sql/views/`（10 视图）、`sql/quality/`（5 质量视图）、`sql/cards/`（20 卡） | 已交付 |
| 卡片配置 | `config/cards.json`、`config/settings.json`、`evidence/M08/setup-metabase.json` | 已交付 |
| 看板截图 | `evidence/M09/screenshots/`（1366×768 与 1920×1080，admin/viewer/analyst，含空态、零分母、筛选、跳转） | 已交付 |
| 用户验收表 | `docs/uat.md`（M01–M10 实际结果 + B1–B10 + 结论） | 已交付 |
| 恢复演练 | `evidence/M10/`（备份清单、恢复记录、恢复后校验、UI 复核）、`docs/runtime.md` §7–§8 | 已交付 |
| 脱敏日志 | `evidence/`（`INDEX.json` 索引，全部脱敏） | 已交付 |
| SHA256 清单 | `SHA256SUMS.txt`、`evidence/manifest/manifest.json` | 已交付 |
| REVIEW.md（M01–M10 四态） | 本文件 | 已交付 |

## 7. 遗留问题与后续建议

1. **Q1 性能优化（非阻塞）**：S1 守恒汇总当前约 1.85 s；建议后续采用 `evidence/M10/perf.md` 的 V10（单 base + 周过滤下推）重写 `sql/cards/S1_conservation.sql`，并复跑本套对账/截图；本轮为保持已验收基线未改。
2. **查看者权限为 OSS 折中**：`view-data=unrestricted + create-queries=no` 意味着查看者技术上可看到分析源库的视图列表（通过卡片/元数据），但无法 adhoc/SQL、无法读 ops_dw 底表；如需真正"不可见数据源"，需付费高级权限或改用其他嵌入方式。已记录于 `docs/scope.md`。
3. **S1 表格点击跳转**：受 0.66 原生表限制未启用；K1–K8 跳转已覆盖"从汇总进入同条件清单"要求。
4. **Metabase `last_used` 体验**：无参打开沿用上次筛选；如需"永远 latest"需自定义前端或入口固定 `?week=latest`，已文档化。
5. **首次启动耗时**：共享机/慢盘首次 Liquibase 初始化可达 2.5 分钟；脚本已做进度感知等待（900s 硬上限）。

## 8. 复现入口

完整命令序列见 [README.md](README.md) §3；日常操作与故障处理见 [docs/runbook.md](docs/runbook.md)；运行时细节与限制见 [docs/runtime.md](docs/runtime.md)。
独立验收者可用自己的 `-RunId <your-run>` 与干净 `<home>` 按 README 从 `provision-runtime.ps1` 起完整复现；固定样本、人工预期、机器可读校验报告与脱敏证据均可逐项核对。
