# 第三方组件、版本、来源、许可与验签说明

> **状态（R2 复验（`review03`），2026-12-28/29）**：已按仓库根 `versions.lock`（运行时组件版本/哈希）、`LICENSE`、`.gitattributes`、`config/requirements.txt` 与独立验收归档记录（`evidence/M01/`、`evidence/M08/`、`evidence/restore-restore01.json`）复核；版本与哈希本身未变（JDK 25.0.5.1+2、MySQL 8.4.7、Metabase v0.66.3/JAR v0.66.3.4、Python 3.13.4、pydeps 四包）。阶段 3 整改补充：仓库根新增 `LICENSE`（MIT，`Copyright (c) 2026 service-ops-bi contributors`）、`.gitattributes`（行尾策略，防 `autocrlf` 改写夹具/源码）与 `config/requirements.txt`（四个 Python 包固定版本 + wheel sha256；哈希来源为 `pip download` 本地计算并与 PyPI JSON API digest 交叉核对一致），`provision-runtime.ps1` 支持 `pip install --require-hashes --no-deps --index-url https://pypi.org/simple` 重建与 `--VerifyOnly` 校验；四包按锁定 wheel SHA256 安装实测退出 0（本机默认 pip 镜像缺 PyMySQL 1.2.4，显式 PyPI；`evidence/tests/requirements-hash-install.txt`）；验收人环境 Node `v22.19.0` 按 `REVIEW.md` RISK-02 兼容运行；`core.autocrlf=true` 新 clone 离线 153 用例 / 13.885 s OK（`evidence/tests/autocrlf-clone.txt`）（需 ≥22，仅用内置 `WebSocket`/`fetch`，无 npm 包）。R2 复验（`review03`）证据：M09 已以 `review03` 重采（846/846、50/50 截图非白、布局 110/110，`evidence/M09/` 50 图及报告）；M10 备份 `review03`（`backup_id=20261229T031433Z`，6.38 s，`evidence/M10/backup-20261229T031433Z.json`、`backup-manifest.json`、`backup-grants-*.txt` 已入仓）；恢复 `restore01` 终跑 `-WriteRepoEvidence` 168.32 s（R1 归档默认首跑 120.81 s（仅对照）；R2 终跑 `written=true`）、`ok=true`、三库 root 导入、grants 重放 2/20/1/10/1 无失败、full verify 291/291、`validate` 1175/0/0、`verify_permissions` 126/0、`access-only` 110/110、精简 `restore-ui` 389/389（23 图，`evidence/M10/restore-ui/` 26 文件：23 图 + 3 文本）；恢复沿用与备份一致的 JAR sha256 与加密密钥指纹；含 DEF-07 回归首次 `ERROR 1356` 与 `_pregrant_view_owner_for_restore` 预授 10 表修复；`stop restore01` 残余 0。`evidence/` 终版 201 文件（126 个 INDEX 收录文件 + 73 张 PNG + `INDEX.json` + `manifest.json`；`INDEX.json` `2026-12-29T03:58:51Z`；`tests` 3 含新增 `requirements-hash-install.txt`、`autocrlf-clone.txt`）；`SHA256SUMS.txt` 与 `evidence/manifest/manifest.json` 由 `make-manifest.ps1` 生成。**所有版本与完整哈希以 `versions.lock`、`config/requirements.txt` 为准**；本文只摘录核对所需的前缀/值，不复制全部长哈希以免漂移。
> **不夸大校验**：当前没有“全部签名已验证”的结论。MySQL 的 PGP 签名**未**在本机验证（无 `gpg`），Metabase 官方未提供独立校验文件（多个官方路径探测 404），Python 解释器安装包未记录哈希；PyPI 四个包已在 `config/requirements.txt` 固定版本与 wheel sha256（`pip download` 本地计算并与 PyPI JSON API digest 交叉核对），`provision-runtime.ps1` 支持 `--require-hashes` 重建与 `--VerifyOnly` 校验，但 PyPI 哈希不是发布者签名；详见 §3 与 §7。
> **许可提示**：本文是工程记录，不构成法律意见；对外分发或对外提供网络服务前，由项目负责人确认许可义务。

## 1. 范围与原则

- **仓库只放项目产物**：源码、合成夹具、SQL、迁移、文档、脱敏证据；**不放** JDK、MySQL、Metabase JAR、Python/Node/Chrome 安装包、数据库文件、备份、密钥或完整运行日志。
- **运行环境在仓库外**：按 `src/config.py`，默认运行根 `%LOCALAPPDATA%\ServiceOpsBI`（可用 `SERVICE_OPS_HOME` 覆盖），下含 `tools/`、`metabase/`、`pydeps/`、`secrets/`、`backups/`、`instances/<run_id>/`、`evidence/`。
- **仅本机回环使用**：MySQL（默认 `13326`）与 Metabase（默认 `13000`）只监听 `127.0.0.1`；不部署公网、不推 GitHub、不做系统级安装、不自动更新；不触碰系统已有的 MySQL 8.0.42 / Temurin 17 / Oracle 8。
- **版本锁定**：每个组件固定版本与官方来源；升级需走 §5 流程并重跑验收（至少 M01、M10），不得用 `latest` 地址静默替换。
- **工具与产品区分**：JDK、MySQL、Metabase、Python 及 PyMySQL 依赖是运行/导入/校验所需；Node、Chrome、curl、PowerShell 7 仅为**本机验收/证据工具**，不是产品运行时依赖，不随仓库分发。

## 2. 组件清单

### 2.1 运行时/数据链路组件

| 组件 | 版本 | 来源（官方下载/包源） | 许可 | 哈希/校验（`versions.lock`） | 用途与本地位置 | 是否随仓库分发 |
|---|---|---|---|---|---|---|
| **Eclipse Temurin JDK** | `25.0.5.1+2`（`openjdk version "25.0.5.1" 2026-11-17 LTS`） | Adoptium / Eclipse Foundation；`https://github.com/adoptium/temurin25-binaries/releases/download/jdk-25.0.5.1%2B2/OpenJDK25U-jdk_x64_windows_hotspot_25.0.5.1_2.zip`（141,295,462 字节） | `GPL-2.0-only WITH Classpath-exception-2.0` | SHA256 `849d380a…`（完整值见 `versions.lock`）；**与 Adoptium API（`api.adoptium.net` v3）asset digest 一致**；未做 PGP/签名验证 | 运行 Metabase JAR 的独立 JDK；`<home>\tools\jdk-25.0.5.1+2\bin\java.exe` | 否；本地受保护目录 |
| **MySQL Community Server** | `8.4.7`（8.4 LTS，Windows x64 ZIP） | Oracle MySQL 官方归档；`https://cdn.mysql.com/archives/mysql-8.4/mysql-8.4.7-winx64.zip`（260,872,794 字节） | `GPL-2.0` | SHA256 `fd9bdbd4…`；**MD5 `8bb64e37…` 与官方 `.md5` 一致**；官方 PGP `.asc`（833 字节）已下载，但本机无 `gpg`，**未验签** | 本地数据库（`ops_dw`/`ops_report`/`mb_app`，统一 `utf8mb4_unicode_ci`）；`<home>\tools\mysql-8.4.7-winx64`；每 run 全新 `--initialize-insecure` datadir；含 `mysqld`、`mysql`、`mysqladmin`、`mysqldump` | 否；本地受保护目录 |
| **Metabase OSS** | 发布 tag `v0.66.3`；JAR 内部 `version.properties` 为 `v0.66.3.4`（build hash `109866b`，date `2026-12-24`） | 官方 JAR：`https://downloads.metabase.com/v0.66.3.x/metabase.jar`（757,233,053 字节；下载文件名 `metabase-v0.66.3.x.jar`，复制为 `<home>/metabase/metabase.jar`）；URL 引自官方 GitHub release `v0.66.3` 说明 | `AGPL-3.0` | SHA256 `0118a2f1…`（完整值见 `versions.lock`，部署前计算；`start`/`preflight` 时对 `<home>/metabase/metabase.jar` 复核）；**官方未提供独立校验文件/签名**（多个官方路径探测均为 404），无发布者签名可核对 | 看板/BI 服务；**不改源码**；连接 MySQL `mb_app`（应用库，`mb_runtime`）与 `ops_report`（分析源，`bi_reader`） | 否；本地受保护目录 |
| **Python** | `3.13.4`（CPython，沿用本机现有用户安装，未修改系统 Python） | Python Software Foundation；本机路径 `%LOCALAPPDATA%\Programs\Python\Python313\python.exe` | `PSF-2.0` | `versions.lock` 记录版本与路径；**未记录安装包哈希/签名核对** | 迁移、导入、校验、测试、Metabase API 辅助脚本；依赖装于 `<home>/pydeps`（`src/config.py` 将其加入 `sys.path`） | 否；本地环境 |
| **PyMySQL** | `1.2.4`（模块 `__version__` 报 `2.2.8` 为兼容值，见 §3.2） | PyPI；`python -m pip install --target <home>/pydeps PyMySQL==1.2.4 cryptography==46.0.3`（2026-12-28 安装）；阶段 3 起以 `config/requirements.txt` 固定版本与哈希 | `MIT` | 版本与许可记录；**`config/requirements.txt` 固定 wheel sha256**（`e169bed9…`，来源 `pip download` 本地计算并与 PyPI JSON API digest 交叉核对）；`provision-runtime.ps1` 支持 `pip install --require-hashes --no-deps` 重建（`--VerifyOnly` 校验）；完整哈希见 `config/requirements.txt` | Python 访问 MySQL（导入/迁移/校验/权限测试）；仅通过受保护配置取凭据；查询参数化 | 否；`<home>/pydeps` |
| **cryptography** | `46.0.3` | PyPI（同上安装命令，传递依赖） | `Apache-2.0 OR BSD-3-Clause` | 版本与许可记录；`config/requirements.txt` 固定 wheel sha256（`a9a30084…`，与 PyPI JSON API 一致）；wheel 哈希固定于 `config/requirements.txt`，`provision-runtime.ps1` 支持 `--require-hashes` 重建 | PyMySQL 的 `caching_sha2_password`/`sha256_password` 认证支持（MySQL 8.4 必需） | 否；`<home>/pydeps` |
| **cffi** | `2.1.1` | PyPI（传递依赖） | `MIT` | 版本与许可记录；`config/requirements.txt` 固定 wheel sha256（`1aa5645c…`，与 PyPI JSON API 一致）；wheel 哈希固定于 `config/requirements.txt`，`provision-runtime.ps1` 支持 `--require-hashes` 重建 | `cryptography` 的传递依赖 | 否；`<home>/pydeps` |
| **pycparser** | `3.12` | PyPI（传递依赖） | `BSD-3-Clause` | 版本与许可记录；`config/requirements.txt` 固定 wheel sha256（`a076f3f4…`，与 PyPI JSON API 一致）；wheel 哈希固定于 `config/requirements.txt`，`provision-runtime.ps1` 支持 `--require-hashes` 重建 | `cffi` 的传递依赖 | 否；`<home>/pydeps` |

### 2.2 验收/辅助工具（非运行时必需，不随仓库分发）

| 工具 | 版本 | 来源 | 许可/条款 | 用途 | 分发/校验 |
|---|---|---|---|---|---|
| **Node.js** | `v24.21.0`；验收人环境 `v22.19.0`（兼容运行） | OpenJS Foundation / nodejs.org 官方发布（`versions.lock` 记录本机 `v24.21.0` 为 evidence-only；验收人 `v22.19.0` 兼容见 `REVIEW.md` RISK-02） | `MIT` | 本机验收辅助：通过 Chrome DevTools Protocol 驱动浏览器截图/控制台检查；**未安装 npm 包**；脚本仅用内置 `WebSocket`/`fetch` 与 Node 标准库，`v22.19.0` 按 `REVIEW.md` RISK-02 兼容运行（需 ≥22，使用全局 `WebSocket`/`fetch`）；不是平台部署或导入依赖 | 不随仓库分发；不进入产品运行链路 |
| **Google Chrome** | `159.0.8154.113`（本机已安装） | Google 官方渠道/本机已有浏览器（`versions.lock` 记录为 evidence-only） | 专有软件，受 Google Chrome 服务条款约束（非开源许可） | M08/M09 本机验收：角色、筛选、两视口、空态、控制台检查；每会话使用独立 `--user-data-dir`（位于 `<home>/instances/<run_id>/...`） | 不随仓库分发；不作为产品依赖、不自动更新 |
| **curl / PowerShell 7 (`pwsh`)** | 本机 Windows 自带 `curl.exe`；PowerShell 7 | Microsoft / 系统环境 | 系统组件/各自条款 | 调用 Metabase API、执行 `scripts/*.ps1` 与验证命令；仅回环 | 不随仓库分发 |

> 说明：MySQL 客户端工具（`mysql`、`mysqladmin`、`mysqldump` 等）随 MySQL 8.4.7 分布，许可与 MySQL 一致；验收不使用第三方云服务、付费 BI 功能或外部数据。

## 3. 哈希校验与签名验证状态（重点）

### 3.1 状态表

| 组件 | 已记录（`versions.lock`） | 与官方校验文件比对 | 发布者签名验证（PGP/其他） | 当前结论与限制 |
|---|---|---|---|---|
| Temurin JDK 25.0.5.1+2 | SHA256 `849d380a…`（完整值见 `versions.lock`）；下载 URL 为 GitHub `adoptium/temurin25-binaries` 官方 release | **已做**：与 Adoptium API v3 asset digest 一致 | 未做 PGP/签名验证 | 哈希与官方 API 摘要一致，来源为 Adoptium 官方发布；未做独立签名验证 |
| MySQL 8.4.7 | SHA256 `fd9bdbd4…`；MD5 `8bb64e37…` | **MD5 与官方 `.md5` 一致**（已做）；SHA256 本地计算 | **未验签**：`.asc`（833 字节）已下载，但本机无 `gpg`，未执行 `gpg --verify` | MD5 仅便于发现传输损坏/与官方文件比对，**不是强完整性/真实性证明**；PGP 未验签是已知缺口；`REVIEW.md` 已记录为 residual risk |
| Metabase v0.66.3（JAR 内部 v0.66.3.4） | SHA256 `0118a2f1…`；下载自官方 `downloads.metabase.com/v0.66.3.x/metabase.jar`；JAR 内 `version.properties` 为 `v0.66.3.4`/`109866b`/`2026-12-24` | **官方未提供独立校验文件**（探测多个官方路径均 404），无法做独立比对 | 无发布者签名可核对（以官方发布方式为准） | 仅能证明“本机记录的哈希与锁定值一致”；不能独立证明 JAR 未被篡改；依赖 HTTPS 官方来源 + 固定版本 + 本地受保护存放；已记入 `REVIEW.md` residual risk |
| Python 3.13.4 | 版本 `3.13.4`、本机路径；**未记录安装包哈希** | 未做 | 未做 | 沿用本机已有 CPython 用户安装，未改系统 Python；未记录安装包哈希/签名 |
| PyMySQL 1.2.4 / cryptography 46.0.3 / cffi 2.1.1 / pycparser 3.12 | 版本、许可、安装命令与安装时间（2026-12-28/29）；阶段 3 新增 `config/requirements.txt`：四个包固定版本 + wheel sha256（`pip download` 本地计算，与 PyPI JSON API `urls[].digests.sha256` 一致） | 已做（wheel sha256 与 PyPI JSON API 交叉核对一致）；`provision-runtime.ps1` 支持 `--require-hashes` 重建与 `--VerifyOnly` 校验 | 未做（PyPI 哈希非发布者签名） | 通过 PyPI HTTPS 安装；阶段 3 起可用 `python -m pip install --require-hashes --no-deps --index-url https://pypi.org/simple -r config/requirements.txt` 重装并拒绝哈希不符的产物（由 `provision-runtime.ps1` 支持；`--VerifyOnly` 校验）；**已实测**：四包按锁定哈希下载安装成功（退出 0，`evidence/tests/requirements-hash-install.txt`；本机全局 pip index 为镜像、缺少 PyMySQL 1.2.4，故显式使用 PyPI）；wheel 哈希以 `config/requirements.txt` 为准 |
| Node 24.21.0（验收人 22.19.0）/ Chrome 159.0.8154.113 | 版本与用途已记录在 `versions.lock`（evidence-only；验收人 `v22.19.0` 兼容见 `REVIEW.md` RISK-02） | 不适用 | 不适用 | 仅本机验收/证据工具，不进入产品运行链路；不作为第三方产品合规结论的一部分；Node 需 ≥22（本机 v24.21.0，验收人 v22.19.0 兼容） |

### 3.2 如何解读这些状态

1. **哈希 ≠ 签名**：SHA256/MD5 只能证明“拿到的文件与记录值一致”，前提是记录值本身可信；PGP/发布者签名用于证明发布者身份与文件未被替换。本机当前**没有**完成 MySQL 的 PGP 验签；Metabase 没有官方校验文件/签名可核对。
2. **已做**：下载后计算 SHA256 并写入 `versions.lock`；JDK 的 SHA256 与 Adoptium API asset digest 一致；MySQL 额外与官方 `.md5` 比对一致；记录来源 URL/版本/下载时间；`start`/`preflight` 启动前复核 `<home>/metabase/metabase.jar` 的 SHA256。
3. **未做/客观缺口**：MySQL `.asc` 的 `gpg --verify`（缺 `gpg`）；JDK 的独立签名验证；Metabase 无独立校验文件（无法通过本机操作补齐）；Python 解释器安装包未记录哈希；PyPI 四包已补 `config/requirements.txt` 固定版本+哈希并与 PyPI JSON API 核对，`provision-runtime.ps1` 支持 `--require-hashes` 重建与 `--VerifyOnly` 校验（见 README/REVIEW RISK-01），阶段 3 已实测四包按锁定哈希安装成功（`evidence/tests/requirements-hash-install.txt`，退出 0；本机全局 pip index 为镜像，命令显式指定 `--index-url https://pypi.org/simple`），但 PyPI 哈希不是发布者签名。
4. **PyMySQL 版本字段口径**：`<home>/pydeps` 实际安装的是 PyMySQL `1.2.4`，但模块 `__version__` 报 `2.2.8`——这是上游为兼容保留的值，**不代表安装版本**；以 `importlib.metadata.version('PyMySQL')` 的元数据与 `versions.lock` 的 `1.2.4` 为准。`pip show PyMySQL` 亦应显示 1.2.4；不要据 `__version__` 判定装错或升级。
5. **补偿控制**：只从官方来源 HTTPS 下载；固定版本、不自动更新；二进制放仓库外受保护目录；只回环监听；不使用未审查的 Metabase 插件/第三方驱动；升级前做哈希复核并重跑 M01/M10；不把“哈希已记录”写成“签名已验证”。
6. **验收表述**：`REVIEW.md`/`uat.md` 中应写“哈希已记录、JDK SHA256 与 Adoptium API 摘要一致、MySQL MD5 与官方一致但 PGP 未验签（本机无 gpg）、Metabase 无官方独立校验文件、Python 解释器未记录安装包哈希、PyPI 四包已用 `config/requirements.txt` 固定版本+哈希并与 PyPI API 一致（`provision-runtime.ps1` 支持 `--require-hashes` 重建）”；不得写“全部验签通过”。

### 3.3 校验命令（参考）

```powershell
# 依赖哈希锁定重装（阶段 3；在已有 pydeps 或新 venv 中执行，`provision-runtime.ps1` 已封装）
python -m pip install --require-hashes --no-deps --index-url https://pypi.org/simple -r config/requirements.txt
# 实测记录：evidence/tests/requirements-hash-install.txt（四包按锁定哈希安装，退出 0；本机全局 pip index 为镜像、缺少 PyMySQL 1.2.4，故显式指定 PyPI）

# 计算哈希（PowerShell）
Get-FileHash -Algorithm SHA256 "$env:LOCALAPPDATA\ServiceOpsBI\metabase\metabase.jar"
Get-FileHash -Algorithm SHA256 "$env:LOCALAPPDATA\ServiceOpsBI\tools\jdk-25.0.5.1+2\..."
Get-FileHash -Algorithm MD5 "$env:LOCALAPPDATA\ServiceOpsBI\tools\mysql-8.4.7-winx64\..."

# PGP 验签（需先安装 gpg/Gpg4win；当前本机未安装，故未执行）
gpg --verify mysql-8.4.7-winx64.zip.asc mysql-8.4.7-winx64.zip
# 需先从 Oracle 官方文档确认指纹/公钥，并记录 gpg 输出；未执行前不得标记“已验签”
```

> 实际文件名、官方 `.md5`/`.asc` 名称与完整哈希以 `versions.lock`/下载记录为准；本机当前无 `gpg` 是已知条件，不由个人主观判断替代。

## 4. 许可与分发边界

| 组件 | 许可 | 本项目当前使用方式 | 分发/合规要点 |
|---|---|---|---|
| Metabase OSS | AGPL-3.0 | 官方未修改 JAR 本机运行；不对外提供网络服务；仓库不含 JAR | 保留官方许可/版权声明；若分发修改版或向外部用户提供网络服务，需按 AGPL 提供对应源码/许可等；本项目不分发 Metabase；升级/修改前先评估 |
| MySQL | GPL-2.0 | 本机安装运行数据库；仓库不含二进制/数据文件 | 本地使用不触发分发义务；若随交付分发 MySQL 二进制，须遵守 GPL（提供许可文本、源码获取方式等）；不修改 MySQL 源码 |
| Temurin JDK | GPL-2.0-only WITH Classpath-exception-2.0 | 本机运行 Metabase；仓库不含 JDK | 运行/连接不改变项目代码许可；若分发 JDK 须遵守 GPL 及 Classpath 例外条款；不随仓库分发 |
| Python | PSF-2.0 | 本机运行脚本；仓库不含解释器 | 保留 PSF 许可文本（如分发）；不随仓库分发 |
| PyMySQL、cffi | MIT | 本地依赖库；不随仓库分发 | 如分发副本需保留版权与许可声明；仓库不内嵌源码 |
| cryptography | Apache-2.0 OR BSD-3-Clause | 本地传递依赖；不随仓库分发 | 如分发需附相应许可与 NOTICE（如适用）；以所选许可为准 |
| pycparser | BSD-3-Clause | 本地传递依赖；不随仓库分发 | 如分发保留版权/许可声明 |
| Node.js | MIT | 仅验收/证据工具；不随仓库分发 | 不进入产品运行链路；如分发按 MIT 保留声明 |
| Chrome | 专有（Google 条款） | 仅本机验收；不随仓库分发 | 不随项目分发/不再分发；验收记录不包含浏览器安装包 |

**项目自身许可**：仓库根已新增 `LICENSE`（MIT License，`Copyright (c) 2026 service-ops-bi contributors`，RISK-02 整改）；源码/文档/夹具按该 MIT 许可提供。本文件仅记录第三方组件，不构成法律意见。

**分发边界总结**：本仓库**不包含**任何第三方二进制；`%LOCALAPPDATA%` 下的工具、JAR、数据库、备份、密钥、日志均不提交、不推 GitHub；对外交付如涉及二进制再分发，需逐项确认 GPL/AGPL/专有条款并补齐许可文本与源码获取说明。

## 5. 版本锁定、升级与异常处理

### 5.1 `versions.lock` 已记录内容（schema 1）

- **metabase**：release/release_tag `v0.66.3`、release URL、`jar_internal_version v0.66.3.4`、build hash `109866b`、date `2026-12-24`、download URL、file_name、size、sha256、downloaded_at；verification notes（官方无 checksum/signature，探测 404）；JAR 内 `version.properties` 复核；license 与 requires（Java 25、MySQL >= 8.4.0）。
- **java**：vendor、version `25.0.5.1+2`、`java_version_output`、download/file/size、sha256、verification（与 Adoptium API asset digest 一致）、install_dir；系统 Temurin 17/Oracle 8 未动。
- **mysql**：distribution、version `8.4.7`、download/file/size、sha256、md5 与官方 `.md5` URL（matched）、`.asc` 已下载但无 gpg 未验签、install_dir、note（系统 MySQL 8.0.42 未用）、datadir/端口约定。
- **python / pydeps**：版本 `3.13.4`、本机路径、安装命令与安装时间；四个包的版本与许可；`versions.lock` 原先未记录包哈希、未用 `--require-hashes`；阶段 3 另以 `config/requirements.txt` 固定四包版本与 wheel sha256（`pip download` 本地计算并与 PyPI JSON API 一致）；包哈希以 `config/requirements.txt` 为准。
- **supporting_tools_used_for_evidence_only**：node `v24.21.0`（CDP 驱动，无 npm 包；验收人环境 `v22.19.0` 兼容见 `REVIEW.md` RISK-02）、chrome `159.0.8154.113`（独立 user-data-dir）、curl、pwsh。
- **database**：三库 `utf8mb4_unicode_ci`、账号与职责、端口（primary `13326/13000`、restore `13327/13001`）、host `127.0.0.1`。
- **阶段 3 新增**：仓库根 `LICENSE`、`.gitattributes`、`config/requirements.txt`（四包固定版本 + wheel sha256）；包哈希见 `config/requirements.txt`、Node 验收人版本见 `README.md`/`REVIEW.md`；`versions.lock` 以仓库最终内容为准。
- 运行/验收工具与平台环境的记录方式已含上述字段；与 `docs/third-party.md`、README、`evidence/` 保持一致；完整哈希**只在 `versions.lock`/证据中**，本文不复制完整长哈希以免漂移。

### 5.2 升级流程（禁止静默替换）

1. 确认新版本与官方来源、许可变化、已知安全公告；记录升级原因；
2. 从官方渠道下载并计算 SHA256/MD5（能验签则完成 PGP/官方签名验证），更新 `versions.lock` 与证据；
3. 备份数据库/`mb_app`；按 runbook 停止/启动；Metabase 升级涉及 `mb_app` schema 变更时先备份并确认回退路径；
4. 重跑至少 M01、M02、M04、M05、M08、M09、M10 相关检查；更新 `third-party.md`、README、`versions.lock`；
5. 保留旧版本与旧锁文件以便回退；回退需另记录，不覆盖历史。

### 5.3 异常处理

- **哈希不符**：停止使用该文件，不执行；重新从官方下载并复核；排查来源/传输/代理；记录异常；不得直接把 `versions.lock` 改成新哈希“让它通过”。
- **验签失败/无法验签**：区分“未执行”与“失败”；未执行（如缺 gpg）如实记录为未验签并列为已知缺口；验签失败必须停用并上报。
- **来源不可用/无官方校验文件**（如 Metabase）：至少记录下载 URL、时间、SHA256 与官方无校验文件的事实；不得伪称有官方哈希。
- **依赖冲突**：以锁定版本重建 `pydeps`，不得临时 `pip install -U` 绕过；变更需走升级流程。

## 6. 与验收/证据的对应

| 要求 | 对应检查 | 证据（独立验收归档 + R2 复验（`review03`）） |
|---|---|---|
| 版本/哈希锁定、无二进制入仓 | M01 预检；仓库文件排查；`start`/`preflight` 复核 JAR SHA256；`config/requirements.txt` 固定 Python 包哈希；`.gitattributes` 行尾策略（DEF-02；`core.autocrlf=true` 新 clone 153 用例/13.885 s OK，`evidence/tests/autocrlf-clone.txt`） | 归档：`versions.lock`、`evidence/M01/preflight.json`、`evidence/M01/instance-review01.json`（记录 JAR sha256）；R2 复验（`review03`）：`preflight` `review03` PASS=23/FAIL=0/WARN=1/INFO=5；`LICENSE`、`.gitattributes`、`config/requirements.txt` 已入仓；`evidence/` 201 文件（126 个 INDEX 收录文件 + 73 张 PNG + `INDEX.json` + `manifest.json`；`INDEX.json` `2026-12-29T03:58:51Z`；`tests` 3）、`SHA256SUMS.txt`、`evidence/manifest/manifest.json`（由 `make-manifest.ps1` 生成） |
| 本机使用 JDK/MySQL/Metabase 固定版本 | M01/M10 恢复使用相同 JAR/JDK；恢复绑定原加密密钥 | M01：`evidence/M01/`、`evidence/M08/setup-metabase.json`；M10 恢复 `restore01`：`evidence/restore-restore01.json`（校验 JAR sha256 与加密密钥指纹、同 `MB_ENCRYPTION_SECRET_KEY` 启动、291/291）、`evidence/M10/restore-ui/`（389/389、23 图）；首次失败与修复见 `docs/runbook.md` §8.2.1 |
| Python 依赖完整性与项目许可 | `config/requirements.txt`（四包固定版本 + wheel sha256）；`provision-runtime.ps1` 的 `--require-hashes` 重建与 `--VerifyOnly` 校验；根 `LICENSE`（MIT） | `config/requirements.txt`（哈希与 PyPI JSON API 一致）；`evidence/tests/requirements-hash-install.txt`（四包按锁定哈希安装退出 0，显式 `--index-url https://pypi.org/simple`）；`LICENSE`（MIT，`Copyright (c) 2026 service-ops-bi contributors`）；`provision-runtime.ps1`；`REVIEW.md` RISK-01；`versions.lock` 记录运行时组件（最终以仓库文件为准） |
| 未验签限制如实披露 | 本文 §3；REVIEW/验收记录表述 | `versions.lock` 校验状态、`.asc` 文件与“无 gpg”记录；`REVIEW.md` 由 lead 登记 |
| 许可与分发边界 | 仓库无二进制/无密钥；不推 GitHub；不对外服务 | 仓库清单、`.gitignore`、交付说明（README） |
| 升级可回退 | 旧版本/旧锁保留；备份；M10 恢复演练 | `evidence/restore-restore01.json`、`evidence/M10/backup-20261229T031433Z.json`、`evidence/M10/backup-manifest.json`（30,716 B，`backup_id 20261229T031433Z`）；整改后 `review03` 备份：`backup_id=20261229T031433Z`、6.38 s、`manifest_sha256=bef14f6a…`、`ops_dw` 27,112,457 B、`ops_report` 37,864 B、`mb_app` 5,010,754 B、行数 107,018/0/6,329、密钥 sha `a941aca0…`、`root_password_included=false`（`evidence/M10/backup-20261229T031433Z.json`、`backup-manifest.json`、`backup-grants-*.txt` 已入仓）；归档：旧版回滚由 M07 独立实例覆盖（`rollback 3→2` 08:31:08Z、`2→1` 08:31:27Z、`validate` 438/0、`verify` 343/343 与 352/352、`m07-snapshot-log.json` #5/#6 ROLLBACK、#7 `PUBLISH 1→4`；无回滚后 UI 截图；其 v4 旧语义因 DEF-03 作废）；整改后：**恢复 `restore01` 已实测**（`review03` 备份 → 13327/13001，默认首跑仅作对照（R1 归档 120.81 s、`written=false`）、终跑 168.32 s（`-WriteRepoEvidence`）；grants 重放 2/20/1/10/1 无失败、full verify 291/291、`validate` 1175/0/0、`verify_permissions` 126/0、`restore-ui` 389/389 23 图、`stop` 残余 0；镜像 JAR sha256 与加密密钥指纹一致、`source_instance_db_read=false`、`instance_uuid`/`mysql_server_uuid` 与源不同；首启 `ERROR 1356` 由预授 10 表修复；详见 [runbook.md](runbook.md) §8.2.2）；M07 新语义重跑已回填（`m07`，13329/13003，最终通过轮次 attempt16：回滚 3→2→1、`snapshot_log` 6 行 `log_id [1,2,4,5,6,7]`、回滚后再导入 v4=golden+EXTRA-1=12 事件/7 工单/3 周（05-25、06-01、06-08，cutoff `2026-06-08 09:00` 北京）、06-01 保持 33.33%、D 回复不复活、06-08 期初4/新增2/解决0/重开0/期末6/首响 `0/1 = 0.00%`/待定1（EXTRA-1）/超时4（A,D,E,F）、物理 `ticket_event` 29827 行保留审计、`evidence/M07/` 70 文件）；`m07` 未跑浏览器，回滚后无独立 UI 截图（由 `validate`/`verify`/`v_published_status`/`snapshot_log` 断言覆盖）；R2 终轮断言 1403/1403、662.17 s、8 条偏差、70 文件，矩阵 13 组全过（`evidence/M07/m07-matrix.json`、`evidence/qa/fixture-matrix.json`） |

## 7. 已复核限制与残余事项

> R2 复验（`review03`，2026-12-28/29；R1 归档（`ce31b40` / `review02`））已按独立验收报告更新本篇：`LICENSE`（MIT）、`.gitattributes`、`config/requirements.txt` 已入仓，`provision-runtime.ps1` 支持 `--require-hashes` 重建与 `--VerifyOnly`；PyMySQL `__version__` 口径、恢复演练的 JAR/密钥一致性、M04/M05、M07 与 `evidence/INDEX.json`（整改前归档 2026-12-28T08:56:02Z，`files=124`）结论保留；M07 的 v4 旧语义按 DEF-03 作废，终版新语义 `m07`（attempt16，13329/13003）已回填：1403/1403、0 失败 0 警告、662.17 s、8 条偏差、70 文件，回滚 3→2→1、`snapshot_log` 6 行 `log_id [1,2,4,5,6,7]`、v4=golden+EXTRA-1=12 事件/7 工单/3 周、06-01 33.33%、06-08 期初4/新增2/解决0/重开0/期末6/首响 `0/1 = 0.00%`/待定1（EXTRA-1）/超时4（A,D,E,F），矩阵 13 组全过；R2 证据均已入仓：`preflight` `review03`、`perf` 最终基线（Q1 663.41 ms / Q1b 28.17 ms / Q2 106.37 ms）、B10 `review03` 34/34、M09 `review03` 846/846（50 图非白 50/50、布局 110/110）、M10 备份 `review03` 6.38 s、恢复 `restore01` 终跑 168.32 s（full verify 291/291、`validate` 1175/0/0、`verify_permissions` 126/0、`restore-ui` 389/389、23 图；含 DEF-07 回归 `ERROR 1356` 与预授修复）。以下为已如实记录的残余限制与后续可选改进（不影响本轮交付；是否追加由项目负责人/验收者决定）。

1. **Python/PyPI 包哈希**：`config/requirements.txt` 固定四个包版本与 wheel sha256（`pip download` 本地计算并与 PyPI JSON API 一致）；`provision-runtime.ps1` 支持 `pip install --require-hashes --no-deps --index-url https://pypi.org/simple` 重建与 `--VerifyOnly` 校验（见 README/REVIEW RISK-01）；已实测四包按锁定哈希安装退出 0（本机默认 pip 镜像缺 PyMySQL 1.2.4，显式 PyPI；`evidence/tests/requirements-hash-install.txt`）；Python 解释器安装包本身仍未记录哈希；PyPI 哈希不是发布者签名。
2. **MySQL PGP 未验签**：本机缺 `gpg`，`.asc` 已下载但未做 `gpg --verify`；MD5 已与官方一致，残余风险按“未验签”如实披露。
3. **JDK 签名**：当前仅与 Adoptium API asset digest 一致，未做独立签名验证。
4. **项目自身许可/署名**：仓库根已新增 `LICENSE`（MIT，`Copyright (c) 2026 service-ops-bi contributors`，RISK-02 整改）；README 阶段 3 同步许可条款；对外交付时仍由项目负责人确认是否附第三方许可声明与 NOTICE。
5. **验签/哈希记录限制**（`gpg` 缺失、Metabase 无官方校验文件、Python 解释器无包哈希；PyPI 四包已在 `config/requirements.txt` 固定哈希）已如实记录于 §3 与 `REVIEW.md`；`restore01` 恢复演练使用与备份一致的 JAR sha256 与加密密钥指纹并成功启动、验证 291/291，未发现版本/密钥漂移；`restore` 报告含 1 条 root `SET_ANY_DEFINER` 无法授予后回退 `ops_migrate` 的 warning；整改后 `restore01`（`review03` 备份）同样沿用同一 JAR sha256 与加密密钥指纹（终跑 168.32 s、full verify 291/291、`validate` 1175/0/0、`verify_permissions` 126/0、`restore-ui` 389/389），且首次导入 `ops_report` 因 DEF-07 回归报 `ERROR 1356`，由 `_pregrant_view_owner_for_restore` 预授 `ops_dw` 10 表后重跑成功；两轮记录见 `docs/runbook.md` §8.2.1（归档）与 §8.2.2（整改后）。
6. **`skip-name-resolve` 字段已一致**：`versions.lock` 已更新为正式 `my.ini` 启用 `skip-name-resolve`、仅 bootstrap 临时不加（见 `docs/runbook.md` §10 与 `docs/runtime.md`）。
7. **RISK-02 工具/平台边界**：Node 本机实测 `v24.21.0`，验收人环境 `v22.19.0` 仅用内置 `WebSocket`/`fetch`（无 npm 包，需 ≥22），按 `REVIEW.md` RISK-02 兼容运行；`versions.lock` 记录本机 `v24.21.0` 为 evidence-only；Windows 停止 Metabase 仍为先优雅、不可用时 `taskkill /F`，阶段 3 新增 `CREATE_BREAKAWAY_FROM_JOB` 尽力而为并在报告中记录 fallback（见 `docs/runbook.md` §3.2 与 `docs/runtime.md` §12），不宣称跨容器/任务边界可靠存活。
