# 服务工单运营分析平台

基于 **Metabase OSS** 与 **MySQL 8.4** 的本地可复现工单运营分析平台。面向多站点上线支持场景，解决周会上“只看本周解决数、却忽略跨周积压和超时未响应工单”的常见盲区。

项目直接使用原版 Metabase（不改源码），自研了 Python 数据导入、状态机校验、不可变快照发布/回滚引擎与一套分析视图和 SQL 卡片，交付「主管周报」和「跟进清单」两张看板。仓库数据全部为固定种子的合成数据，不含任何真实客户信息。

## 看板预览

### 主管周报
展示本周新增、期初/期末积压、解决与重开次数、首响达标率（含零分母保护）、待定与超时未响应数、近八周趋势及站点/团队守恒校验表。

![主管周报](evidence/M09/screenshots/1366x768-admin-supervisor-latest-explicit-full.png)

### 跟进清单
从汇总数字下钻到具体工单，按优先级与超时长度排序，包含超时未响应、期末开放、本周新增、解决与重开明细、期初结转、待定工单和发布/回滚记录。

![跟进清单](evidence/M09/screenshots/1366x768-admin-followup-06-01-all-full.png)

## 核心特性

- **数据校验与幂等导入**：输入 UTF-8 CSV，强制带显式时区偏移并统一归一化为 UTC 入库、展示层单次转北京时间；按 `(source, ticket_id)` 隔离跨来源工单，内置状态机校验（必须先创建、已解决才能重开、重开不重置首响）。错误行逐行记录原因并整批原子拒绝，重复文件或改名副本不会重复入库或发版。
- **不可变快照与可追溯回滚**：每次有效导入生成新快照版本并原子切换发布指针，保留历史版本供对账与切回。支持迟到事件补录重算历史周（例如补录工单首次回复后，达标率与超时清单更新，期末积压不变）。通过 `snapshot_batch` 维护版本与批次成员关系，确保回滚后再导入新批次不会复活已被回滚的事件。
- **清晰的指标口径**：业务周按北京时间周一 00:00 至下周一 00:00（左闭右开）；首响达标率按**总分子 ÷ 总分母**计算（避免分组率简单平均），零分母显式显示「暂无到期样本」；全体、站点与团队均满足守恒式：`期初 + 新增 - 解决次数 + 重开次数 = 期末`。
- **双层最小权限**：数据库拆分为 `mb_runtime`（仅平台元数据）、`ops_migrate`（迁移与定义视图）、`ops_loader`（仅业务表读写，无 DDL）、`ops_view_owner`（仅 10 张业务表白名单只读）和 `bi_reader`（仅 10 个分析视图只读）；Metabase 侧配置管理员、分析维护者与只读查看者三种角色。
- **零污染本地部署与灾备恢复**：JDK 25、MySQL 8.4.7、Metabase JAR 与 Python 依赖均存放在仓库外的独立运行目录（默认 `%LOCALAPPDATA%\ServiceOpsBI`，可通过 `SERVICE_OPS_HOME` 覆盖），不触碰系统现有环境，仅监听 `127.0.0.1`。提供逻辑备份与空白实例恢复脚本，自动完成定义者授权重建与 Metabase 数据源端口重绑。

## 技术栈

- **BI 平台**：Metabase OSS `v0.66.3`（官方发布 JAR，原样运行）
- **数据库**：MySQL Community Server `8.4.7` LTS（`utf8mb4`）
- **运行环境**：Eclipse Temurin JDK `25.0.5.1+2`、Python `3.13`（核心逻辑仅用标准库；数据库驱动与认证依赖锁定于 [config/requirements.txt](config/requirements.txt)）
- **运维脚本**：PowerShell（5.1 / 7 均可）

## 项目结构

```text
.
├── src/          # 数据生成、规则校验、CSV 导入、快照发布/回滚、运行编排与 Metabase 初始化
├── sql/          # MySQL 迁移脚本、报表视图、质量视图与 20 张卡片 SQL
├── scripts/      # 启停、预检、导入、备份、恢复、回滚、权限核验等 PowerShell 入口
├── config/       # 端口/内存配置、看板卡片定义与锁定依赖 config/requirements.txt
├── fixtures/     # 10 组固定种子的合成数据集（含 golden、late、big 及边界/异常样本）
├── tests/        # 153 项离线单元测试（无需数据库即可运行）
├── docs/         # 指标口径、状态机、看板说明、运行手册与第三方许可说明
├── evidence/     # 脱敏运行记录、看板截图与性能采样结果
└── versions.lock # 工具版本、来源与 SHA256 锁定清单
```

## 快速开始

> 适用环境：Windows 11（PowerShell 5.1 或 7）、Python 3.13。默认端口为 MySQL `13326`、Metabase `13000`。

### 1. 运行离线测试

```powershell
python -m unittest discover -s tests
```

### 2. 准备独立运行环境

自动下载并校验便携 JDK 25、MySQL 8.4.7、Metabase JAR 以及 `config/requirements.txt` 锁定的依赖包（全部放在仓库外运行目录）：

```powershell
./scripts/provision-runtime.ps1
```

### 3. 启动服务并初始化看板

```powershell
./scripts/preflight.ps1 -RunId demo01
./scripts/start.ps1 -RunId demo01

# 按顺序导入基础样本、迟到补录样本和万单数据集
./scripts/import.ps1 -RunId demo01 -Fixture golden
./scripts/import.ps1 -RunId demo01 -Fixture late
./scripts/import.ps1 -RunId demo01 -Fixture big

# 通过 API 自动创建管理员、数据源、20 张卡片、2 张看板与角色权限
./scripts/setup-metabase.ps1 -RunId demo01
```

初始化完成后，可通过 `http://127.0.0.1:13000` 登录访问。本地随机生成的账号与密码保存在运行目录的 `secrets/` 下，不会提交到仓库。

### 4. 备份、恢复与停止

```powershell
# 停写并生成三库一致性逻辑备份
./scripts/backup.ps1 -RunId demo01
./scripts/stop.ps1 -RunId demo01

# 恢复到全新空白实例并自动重绑分析源端口
./scripts/restore.ps1 -From demo01 -To restore01 -DbPort 13327 -WebPort 13001 -VerifyExpect big

# 停止所有服务
./scripts/stop.ps1 -RunId restore01
./scripts/stop.ps1 -RunId demo01
```

## 性能参考

基于 `big` 合成数据集（8 个完整周 + 1 个部分周、10,507 张不同工单、29,826 条事件、3 个站点），在普通 Windows 开发机上的单连接实测中位耗时：

- 显式完整周汇总（`2026-06-08`）：约 **28 ms**（查询重写前约 1.86 s）
- `latest` 周汇总（`2026-07-20` 部分周）：约 **663 ms**（重写前约 1.88 s）
- 期末开放跟进清单（4,181 行）：约 **106 ms**

完整采样与 `EXPLAIN ANALYZE` 见 [evidence/M10/perf.md](evidence/M10/perf.md)。

## 详细文档

| 文档 | 内容 |
|---|---|
| [docs/metrics.md](docs/metrics.md) | 指标口径、公式与数据字典 |
| [docs/state-machine.md](docs/state-machine.md) | 工单事件状态机与异常隔离规则 |
| [docs/dashboard.md](docs/dashboard.md) | 两张看板结构、筛选联动与手工对账表 |
| [docs/fixtures.md](docs/fixtures.md) | 10 组固定样本说明与预期结果 |
| [docs/runbook.md](docs/runbook.md) | 日常运维、排障与恢复操作手册 |
| [docs/runtime.md](docs/runtime.md) | 运行时架构、端口隔离与已知行为 |
| [docs/third-party.md](docs/third-party.md) | 第三方组件版本、许可与校验说明 |
| [weekly-review.md](weekly-review.md) | 基于合成数据的主管周报示例 |

## 已知边界

- 仅用于本机 `127.0.0.1` 演示与学习，全部为合成数据，未对接外部客服系统。
- Metabase OSS 0.66 不包含商业版的行级/列级高级数据权限，只读查看者通过“禁止创建自助查询 + 限制集合访问”实现只读控制。
- Windows 下 `java.exe` 不支持常规优雅终止，停止脚本在超时后会通过进程归属校验执行强制结束。

## 开源许可

本仓库自研代码、SQL 与文档采用 [MIT License](LICENSE)。

本项目运行时依赖以下未修改的第三方组件，它们均存放在仓库外运行目录，不随本仓库分发：

- [Metabase OSS](https://github.com/metabase/metabase)（AGPL-3.0）
- MySQL Community Server（GPL-2.0）
- Eclipse Temurin JDK（GPL-2.0-only with Classpath Exception）
