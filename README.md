<div align="center">

# Surpac Agent

**面向 GEOVIA Surpac 2020 的可验证工业级采矿与地质工程 MCP 平台**

*用自然语言把钻孔质检、块模型直读、高级地统计、三维放样修复、钻爆工程草案与 Surpac 原生操作接进你的 AI Agent —— 零主机鼠标抢占、全链路可复算、强签字红线。*

[![Release](https://img.shields.io/badge/release-v0.6.0--sota.1-2563eb?style=flat-square)](https://github.com/Nolanlaw/surpac-agent/releases/tag/v0.6.0-sota.1)
[![Tests](https://img.shields.io/badge/tests-975%2F975%20passing-16a34a?style=flat-square)](docs/LIVE_VERIFICATION_REPORT.md)
[![MCP Core](https://img.shields.io/badge/MCP%20core-20%20tools%20%C2%B7%2021.2%20KB-7c3aed?style=flat-square)](docs/ARCHITECTURE_AND_SECURITY_WHITEPAPER.md)
[![SQLite](https://img.shields.io/badge/SQLite-3.54.1%20WAL--safe-0891b2?style=flat-square)](tools/prepare_release_runtime.py)
[![Platform](https://img.shields.io/badge/Surpac-2020%20x64%20Windows-475569?style=flat-square)](docs/SURPAC_2024_MIGRATION_RUNBOOK.md)
[![License](https://img.shields.io/badge/license-All%20Rights%20Reserved%20(Private)-b45309?style=flat-square)](LICENSE)

[下载离线安装包 (`v0.6.0-sota.1`)](https://github.com/Nolanlaw/surpac-agent/releases/tag/v0.6.0-sota.1) · [3 步上手](#快速开始3-步接入) · [实机验收报告](docs/LIVE_VERIFICATION_REPORT.md) · [人类 CP 双盲 PQ 指南](docs/HUMAN_PQ_EXECUTION_GUIDE.md) · [Surpac 2024 迁移清单](docs/SURPAC_2024_MIGRATION_RUNBOOK.md) · [English](README.en.md)

</div>

---

## 为什么选择 Surpac Agent？

传统工业软件接 AI 往往卡在四个死穴：**工具膨胀吃光上下文、黑盒导出慢且易错、弹窗抢占鼠标不可控、缺乏矿业法规与签字红线**。Surpac Agent 从底层把这四个问题一次性打穿：

- **极致轻量的无状态 MCP 架构（`20 工具 / 21,209 B`）**
  严格遵循 MCP `2026-07-28` 无状态 `tools/list` 规范，默认 `core` 配置仅暴露 **20 个固定核心工具**（紧凑 JSON `21,209 B`，`20/20 outputSchema`），通过 `surpac_discover` → `surpac_describe_operation` → `surpac_operation_run` / `surpac_ir_run` 按需驾驭全量矿业与原生能力；同时保留 `--profile legacy` **110 工具**双 SHA-256 零破坏向后兼容，支持 stdio 与本机回环 Streamable HTTP。
- **位级精确的 Surpac `.mdl` 二进制直读引擎**
  内置 `MDL_BINARY_V1_V3_V4` 流式直读器，覆盖 `v1.0` / `v3.0` / `v4.0`、`flags=1/2` 变长八叉树与旋转块模型，并接入受限能力令牌的 `surpac-mining-ir/v2.1` 过滤扫描。已在 **22 / 22 个真实 Surpac `.mdl` 文件（458,302 块）** 零报错解析，并与实盘 Surpac 2020 原生导出 CSV 逐块比对 **56,373 / 56,373 块 0 偏差**。
- **可独立复算的采矿核心算法 + 硬性 ALCOA++ 合规闸门**
  覆盖去聚类、带符号拉格朗日乘子 QKNA、多域估值、四线 Swath、GSLIB 契约、多金属 NSR **缺密度强制 `tonnes = null` 守卫**、三维剖面放样与破损网格修复、3D 加权最小二乘平差、以及商业爆破工程**未审批草案**（`blast.draft_proposal@1` 强制 `DRAFT_AWAITING_LICENSED_ENGINEER_SIGNOFF` + USBM 8 ms $W_{\max}$ / PPV / Kuz-Ram / 湿孔红线 + `blast.audit_approved@1` Ed25519 持证签字闭环）。底层提交协议经 **TLA+ 412k 状态**形式化校验，杜绝删锁竞态与幽灵写入。
- **零鼠标干扰的真原生操控 + 自包含 Windows 离线发行包**
  通过 RCTL / SCL / Java & WPF 语义控制及 **122 项自动晋升的纯声明式 Surpac 2020 原生表单**操作工作副本，每次编辑均走**另存 + 原生重开**独立核对，全程不占用主机物理鼠标。离线安装包自带官方嵌入式 Python `3.13.17`、双哈希校验升级的官方 **SQLite `3.54.1`**（修复 16 年 WAL-reset 损库漏洞）及 **52 项哈希锁定依赖**，无需全局 Python 环境。

---

## 系统架构总览

```mermaid
flowchart LR
    Client["MCP 客户端 (Codex / Claude / Antigravity / DSH)"] -->|"stdio / Loopback HTTP"| Core["AgentMCP Core (20 工具 · 21.2 KB · 无状态)"]
    Core --> Ledger["持久 OperationLedger & 句柄锁 (SQLite 3.54.1 WAL-Safe)"]
    Core --> Engine["离线可验证矿业工程引擎 (Phase 3 / SOTA v2)"]
    Core --> IR["Mining IR v2.1 & 侧车 (.mdl 直读 / SQL / LAS / 122 表单)"]
    Core --> Native["Surpac 2020 原生桥 (RCTL / SCL / Java·WPF / PrintWindow)"]
    Engine --> Gates["ALCOA++ 闸门 (缺密度守卫 · 未审批草案 · Ed25519 双签)"]
    Native --> Reopen["工作副本另存 & 原生重开独立核验"]
```

---

## 实测验证指标（真机观测，拒绝口号）

> 以下全部指标均为本机 `GEOVIA Surpac 2020 (v7.2.22022.0 x64)`、项目隔离环境与 GitHub Actions 实际观测值，完整日志与复现命令见 [实机验收报告](docs/LIVE_VERIFICATION_REPORT.md)。

| 验证维度 | 实测结果 | 详细证据 |
| :--- | :--- | :--- |
| **全量自动化单元测试** | **975 / 975 PASS**（`0` 失败 / `0` 错误 / `0` 跳过） | [GitHub Actions Tests](https://github.com/Nolanlaw/surpac-agent/actions/runs/45972762716) |
| **IQ / 严格 WAL / OQ / 基线比对** | **`CERTIFIED_BASELINE`**（IQ `0` 告警、`0` 失败；OQ `0` 告警；840/840 表单对齐） | `tools/surpac_doctor.py --iq --strict-wal --oq --surpac-diff` |
| **核心工具面 & 兼容契约** | `core`: **20 工具 / `21,209 B` / 20 `outputSchema`**；`legacy`: **110 工具双 SHA-256 守恒** | [ARCHITECTURE_AND_SECURITY_WHITEPAPER.md](docs/ARCHITECTURE_AND_SECURITY_WHITEPAPER.md) |
| **内置基准 `SurpacBench v1`** | **120 / 120 (100%)**（协议 30 + 工程 60 + 对抗恢复 30） | [SURPAC_BENCH_V1.md](docs/SURPAC_BENCH_V1.md) |
| **三模型实时 stdio MCP 基准** | **Codex `14/14` · Gemini `14/14` · DeepSeek `14/14`**（100% 零漂移，Windows SciPy 零死锁） | [LIVE_VERIFICATION_REPORT.md](docs/LIVE_VERIFICATION_REPORT.md) |
| **真实矿山 10 阶段开放式自主压测** | **10 / 10 PASS**（60 次实时 stdio 调用，含 50,443 块 `block_model.mdl`、9 真实缺密度金块、13 剖面 `ore1.str`、爆破草案与 `frm00006`） | [LIVE_VERIFICATION_REPORT.md](docs/LIVE_VERIFICATION_REPORT.md) |
| **二进制 `.mdl` 直读全量校验** | **22 / 22** 真实模型（`458,302` 块）零报错；实盘 CSV 逐块比对 **`56,373 / 56,373` 块 0 偏差** | [LIVE_VERIFICATION_REPORT.md](docs/LIVE_VERIFICATION_REPORT.md) |
| **Surpac 2020 原生表单自动晋升** | **122 / 122** 合格纯声明式表单自动晋升至 `UNATTENDED_SUBMITTABLE` | [form_compiler.py](src/surpac_bridge/form_compiler.py) |
| **Windows 离线包 CI 构建与发布** | **52 依赖哈希锁定 + SQLite `3.54.1` + 双 Profile 实跑通过** | [Release `v0.6.0-sota.1`](https://github.com/Nolanlaw/surpac-agent/releases/tag/v0.6.0-sota.1) |

---

## 快速开始（3 步接入）

### 前置条件
- Windows x64（本地无需预先安装全局 Python）
- 已安装并具备有效授权的 **GEOVIA Surpac 2020**（离线纯算法算子也可在无 Surpac 环境下独立运行）
- 任一支持本地 stdio MCP 的客户端（Codex、Claude Desktop、Antigravity、DSH 等）

### 第 1 步：下载并解压离线包
从私有 [Releases (`v0.6.0-sota.1`)](https://github.com/Nolanlaw/surpac-agent/releases/tag/v0.6.0-sota.1) 下载 `SurpacAgent-0.6.0-sota.1-native-Windows-x64.zip` 并完整解压（请勿使用仓库网页的 Code ZIP，源码包不含独立 Python 运行时）。

### 第 2 步：一键安装到独立目录
在解压目录打开 PowerShell，指定一个**尚不存在的目标目录**与本机 `surpac2.exe` 路径：

```powershell
.\Install.ps1 --target 'D:\SurpacAgent' --surpac-executable 'E:\Surpac\x64\bin\surpac2.exe'
```

安装完成后可立即运行离线安装包自检（验证 7,100+ 文件哈希、独立运行时导入、`surpac2.exe` 绑定与 Access 驱动）：

```powershell
D:\SurpacAgent\runtime\python.exe -X utf8 D:\SurpacAgent\tools\product_install.py doctor --root 'D:\SurpacAgent' --json
```

### 第 3 步：合并 MCP 客户端配置
安装目录会自动生成 `codex.config.toml`、`mcp.json` 与 `dsh.cordis.patch.yml`。主入口 `tools/agent_mcp.py` **默认启动 20 工具 `core` 精简目录**；若旧工作流需要 110 工具全铺目录，追加 `--profile legacy` 即可：

```json
{
  "mcpServers": {
    "surpac": {
      "command": "D:\\SurpacAgent\\runtime\\python.exe",
      "args": ["-X", "utf8", "-B", "D:\\SurpacAgent\\tools\\agent_mcp.py"]
    }
  }
}
```

<details>
<summary><b>💬 3 条可直接上手的矿业工程对话示例</b></summary>

1. **真实块模型与资源审计**
   > 扫描这个工作副本里的 `block_model.mdl`，统计金品位大于 0 的块体数，筛出所有缺密度块并运行多金属 NSR 计算（保持缺密度块 `tonnes = null`），最后封存一份带 `JORC_2012` 与 `GBT_17766_2020` 核查清单的未审批证据包。
2. **三维地质剖面放样与拓扑修复**
   > 读取 `ore1.str` 的全部闭合剖面线，执行三维放样并检查流形性、欧拉数、亏格与自交面；若有破损或法向翻转的网格，先自动焊接修复再输出修复前后拓扑对比证书。
3. **露天布孔与爆破工程草案（持证签字闭环）**
   > 在给定台阶多边形内按 4m×4m 布置垂直炮孔网，生成一份明确标为 `DRAFT_AWAITING_LICENSED_ENGINEER_SIGNOFF` 的爆破工程草案（计算 V 型起爆时序、USBM 8 ms 最大段药量与振速 PPV、Kuz-Ram 块度及湿孔红线），并验证未签字草案在 `blast.audit_approved@1` 中被严格拒斥。

</details>

---

## 核心能力全景

| 矿业工程域 | 核心算子 / 通道 | 关键工程保障 |
| :--- | :--- | :--- |
| **地质数据库与钻孔** | 钻孔表 QA/QC、最小曲率测斜、组合样、只读 SQL 快照（`sql.snapshot@1`） | 保留原始行零静默篡改；缺测与区间重叠显式留痕 |
| **地统计与不确定性** | `geostat.declustering@1`、`geostat.qkna@1`、`geostat.multi_domain_estimate@1`、`geostat.swath_4curve@1`、`geostat.gslib_plan@1`、NScore / IK / LMC / 模拟汇总 | 带符号拉格朗日乘子与协方差核验；Windows stdio SciPy 预加载零死锁 |
| **块模型与资源审查** | 二进制 `.mdl` 直读（`block.probe@1` / `block.filter_scan@1`）、`resource.compute_nsr@1`、`resource.audit_bundle@1` | 缺密度块严禁默认密度补造（强制 `tonnes = null`）；产出 `UNAPPROVED_TECHNICAL_EVIDENCE_BUNDLE` 供 CP 审查 |
| **三维曲面、放样与实体** | `solid.loft_sections@1`、`solid.repair_mesh@1`、`solid.inspect_topology@1`、上下曲面包络、原生 DTM/STR 往返 | PCA 剖面拟合、防扭曲匹配、凹凸耳切封顶、流形/欧拉数/亏格/自交完整证书 |
| **露天与地下采矿** | `openpit.verify_design@1`、`openpit.solve_dump@1`、`underground.verify_network@1`、`underground.evaluate_stope_nsr@1`、Whittle & SSO 往返 | 多坡角与运输坡度核查、采场 NSR 裁剪与真实贫损/矿柱核算 |
| **钻孔几何与爆破工程** | `drill_pattern.design_geometry@1`、`blast.draft_proposal@1`、`blast.audit_approved@1` | 纯几何接口硬拒装药键（`SURPAC_E403_EXPLOSIVE_DESIGN_PROHIBITED`）；爆破草案强制未审批，须持证爆破工程师 Ed25519 签字方可通过审计 |
| **测量、出图与原生自动化** | `survey.adjust_3d@1`、`plotting.plan_batch_atlas@1`、`geo-icd/v1`、RCTL/SCL、`forms.compile@1`（122 自动晋升表单）、`VendorErrataFirewall` | 测量几何与统计判据分离；D1–D100 完整保真；私有桌面 `PrintWindow` 截图回读 |

---

## 工程安全、合规红线与诚实边界（ALCOA++）

1. **绝不越权替代持证专业签字**：所有资源证据包与爆破工程草案均显式标记为未审批状态（`UNAPPROVED_TECHNICAL_EVIDENCE_BUNDLE` / `DRAFT_AWAITING_LICENSED_ENGINEER_SIGNOFF`），仅作为工程计算与核验辅助，最终签发必须由持证合资格人（CP/QP）或持证爆破工程师完成。
2. **外部未测边界透明声明**：
   - **真人 CP 双盲 PQ 签字**：已提供未签名协议封存工具（`surpac_doctor.py --pq-bundle`）、操作指南（[HUMAN_PQ_EXECUTION_GUIDE.md](docs/HUMAN_PQ_EXECUTION_GUIDE.md)）与双人独立 Ed25519 密码学验签器（[verify_pq_submission.py](tools/verify_pq_submission.py)），当前尚未由外部真人持证专家完成正式签字。
   - **GEOVIA Surpac 2024 实机验证**：本机仅安装授权的 Surpac 2020（`v7.2.22022.0`）；已提供 `--surpac-diff` 差分检测与 6 项复认证运行手册（[SURPAC_2024_MIGRATION_RUNBOOK.md](docs/SURPAC_2024_MIGRATION_RUNBOOK.md)），物理 Surpac 2024 运行需待目标授权宿主机实测。
   - **可选物理鼠标沙盒**：GitHub 离线发行包默认不含可选的物理 GUI 沙盒提供者，所有常规原生 SCL / Java / WPF / 离线工程算子均不依赖物理鼠标；若需在复杂 3D 画布手工交互，请参阅 [ISOLATED_EXECUTION.md](ISOLATED_EXECUTION.md)。
3. **不捆绑原厂与矿区资产**：本仓库与离线安装包不包含 Dassault Systèmes GEOVIA Surpac 软件本体、许可证、官方手册或真实矿山生产数据。

---

## 文档导航

- **使用与安装**：[USER_GUIDE.md](USER_GUIDE.md) · [AGENT_OPERATION.md](AGENT_OPERATION.md) · [CHANGELOG.md](CHANGELOG.md)
- **架构与安全白皮书**：[ARCHITECTURE_AND_SECURITY_WHITEPAPER.md](docs/ARCHITECTURE_AND_SECURITY_WHITEPAPER.md) · [GEO_ICD_V1.md](docs/GEO_ICD_V1.md) · [SURPAC_PHASE2.md](docs/SURPAC_PHASE2.md) · [SURPAC_PHASE3.md](docs/SURPAC_PHASE3.md)
- **原生操作与视口编辑**：[NATIVE_OPERATIONS.md](docs/NATIVE_OPERATIONS.md) · [NATIVE_WORKFLOWS.md](docs/NATIVE_WORKFLOWS.md) · [VIEWPORT_EDITING.md](docs/VIEWPORT_EDITING.md) · [SURVEY_ADJUSTMENT.md](docs/SURVEY_ADJUSTMENT.md)
- **验证、迁移与治理**：[LIVE_VERIFICATION_REPORT.md](docs/LIVE_VERIFICATION_REPORT.md) · [VALIDATION.md](docs/VALIDATION.md) · [SURPAC_BENCH_V1.md](docs/SURPAC_BENCH_V1.md) · [HUMAN_PQ_EXECUTION_GUIDE.md](docs/HUMAN_PQ_EXECUTION_GUIDE.md) · [SURPAC_2024_MIGRATION_RUNBOOK.md](docs/SURPAC_2024_MIGRATION_RUNBOOK.md)

---

## 许可证与第三方声明

- **版权与访问边界**：本仓库当前处于**私有未公开状态**，采用专有许可（**All Rights Reserved — 仅限内部与书面授权评估**），详见 [LICENSE](LICENSE)。
- **第三方声明与商标**：内置运行时及第三方依赖许可证、GEOVIA Surpac 独立集成声明详见 [NOTICE.md](NOTICE.md)。
