# Surpac Agent

把 Surpac 2020 接入支持本地 MCP 的 Agent。在聊天里描述工作目标，Agent 可以查本机手册、操作 Surpac 工作副本，并交付原生文件和检查结果。

[下载最新 SOTA v2 离线包 (`v0.6.0-sota.1`)](https://github.com/Nolanlaw/surpac-agent/releases/tag/v0.6.0-sota.1) · [安装与使用](USER_GUIDE.md) · [实机验收报告](docs/LIVE_VERIFICATION_REPORT.md) · [人类 CP 双盲 PQ 指南](docs/HUMAN_PQ_EXECUTION_GUIDE.md) · [Surpac 2024 迁移清单](docs/SURPAC_2024_MIGRATION_RUNBOOK.md) · [English](README.en.md)

> **SOTA v2 (`0.6.0-sota.1`) 亮点**：默认提供 20 工具 `core` 精简目录（`21,209 B`，支持 `--profile legacy` 110 工具兼容），内置官方 Python `3.13.17` + SQLite `3.54.1` WAL 安全运行时与 52 项哈希锁定依赖；新增 DeepSeek 编制的爆破工程未审批草案算子（`blast.draft_proposal@1`）、三维地质剖面放样与破损网格修复（`solid.loft_sections@1` / `solid.repair_mesh@1`）、122 项真实 Surpac 2020 表单自动晋升、双人独立 Ed25519 PQ 验签器（`tools/verify_pq_submission.py`），以及 IDA 逆向直读 `.mdl` 块模型引擎（`MDL_BINARY_V1_V3_V4`）。详见 [CHANGELOG.md](CHANGELOG.md) 与 [LIVE_VERIFICATION_REPORT.md](docs/LIVE_VERIFICATION_REPORT.md)。

当前源码候选为 0.5.0-candidate.7。已打通通用 SCL、三维点选/拖动、建模估值、动态网格、钻环、专业出图和测量成果。本版又补齐原生采场优化、推帮与Whittle往返、资源审查属性、爆堆位移/监测叠加，以及保留分组身份和法向的网格交换。具体调用做法见[原生工作流程](docs/NATIVE_WORKFLOWS.md)。支持范围、真实运行与保存核验见[验证记录](docs/VALIDATION.md)。

## 能做什么

- 检查钻孔表中的孔号、深度、测斜、区间和字段问题，保留原始值。
- 查看和编辑线串、点与图层，保存工作副本并从实际文件重新打开核对。
- 在原生三维截图中定位顶点，按轴或平面约束移动点、平移整段线；全程不占主机鼠标。见[视图编辑](docs/VIEWPORT_EDITING.md)。
- 成对导入 DTM/STR，读取文件指纹，并结合原生截图查询三角面的射线交点。
- 查找本机官方帮助、原生命令和表单字段，让 Agent 组合操作；新任务不必预先录制专用宏。
- 将工作副本中的真实统计窗口、曲线和表单图像返回给 Agent，按原文件指纹读取中文原生报告。
- 按官方 SCL 手册临时组合对象调用，读写点、线、三角网和数据库；原生坐标表可直接驱动点选、拖动及窗口框选。
- 在支持的输入和解释条件下，生成或更新矿体与块模型，进行估值、分组验证和版本比较。
- 从已核验模型生成原生剖面、钻孔柱状图、带平面条带的图纸、可编辑 STR、DWF、PNG 和来源明细。
- 操作真实 Dynamic Shells/WPF 控件，保存动态网格；用经核验的计算路线生成上下包络和分层测量成果。

常规原生接口和语义表单操作不占用主机鼠标。确实需要物理点击或拖拽的操作，可以配置独立 Windows 环境。

## 安装

需要 Windows x64、已安装且能够运行所需功能的 **GEOVIA Surpac 2020**，以及支持本地 stdio MCP 的 Agent。candidate.7 已在 DSH 原桌面聊天完成自查手册、真实推帮、保存重开和窗口清理，独立安装也通过 Gemini 自主组合 SCL 与原生命令的任务。Codex 原聊天保留 candidate.3 的完整验收，新版连接状态单独记录。验收使用合成输入，版本和具体范围见[验证记录](docs/VALIDATION.md)。

1. 在 [Releases](https://github.com/Nolanlaw/surpac-agent/releases/tag/v0.5.0-candidate.7-r1) 下载 `SurpacAgent-0.5.0-candidate.7-r1-native-Windows-x64.zip`，并完整解压。仓库网页的 Code ZIP 只有源码，不含 Python 运行时。私有仓库的下载需要具有仓库访问权的 GitHub 账户。
2. 在解压目录打开 PowerShell，使用一个**尚不存在的安装目录**，并把 Surpac 路径替换成你电脑上的 `surpac2.exe`：

   ```powershell
   .\Install.ps1 --target 'D:\SurpacAgent' --surpac-executable 'D:\Surpac\x64\bin\surpac2.exe'
   ```

3. 安装目录会生成 `codex.config.toml`、`dsh.cordis.patch.yml` 和 `mcp.json`。将相应条目合并到你使用的客户端配置中，保留已有服务；具体步骤见 [使用指南](USER_GUIDE.md)。
4. 让客户端加载新连接，在聊天中说：“检查 Surpac 插件版本和执行路线。” 0.5.0 候选后端应返回 **0.5.0**、构建标识 `0.5.0-candidate.7` 和 **110 项工具**。已打开的聊天可能仍连接旧进程，以实际返回为准。

安装包自带独立 Python，不包含 Surpac 软件、授权或矿区原始数据。

GitHub 原生版由 Windows Actions 使用官方 CPython 及49项版本、哈希锁定的依赖构建，经过全新安装、运行时导入、压缩包指纹及实际110项 MCP目录检查。云端没有 Surpac，不把这些检查称为原生建模验收；本机真实验收见验证记录。该包不带可选的物理 GUI 执行器，普通原生接口、Java 与 WPF 语义操作不依赖它。

## 使用示例

> 检查这批孔口、测斜和化验表，指出单位、区间和重复记录问题。先保留原件，给我检查结果。

> 在这份线串的工作副本中生成三位小数摘要，另存后从实际文件重开，核对点序、坐标和描述字段。

> 查官方手册，在工作副本中把指定点移动到给定 XYZ，保留全部描述；使用合适的原生接口，另存并重开核对，不用我的鼠标。

> 使用已经核验的模型，按给定剖面线出图，标注孔号和已有化验，交付 DWF、可编辑文件和来源明细。

你只需说明目标、输入和已知约束。Agent 会选择工具；执行前后应核对对象、单位、结果和保存路径。

## 工作方式

```text
Codex / DSH / MCP 客户端 → Surpac Agent → Surpac 2020
                                  ↳ 本机官方帮助与表单
```

Agent 优先调用原生接口；需要继续表单时读取实际字段并提交。结果在工作副本中生成，并通过读回、另存和重开检查。缺失的岩性、密度、QAQC 或单位保持缺失，不由软件补造。

## 验证范围

本机已验证 Codex 和 DSH 的真实桌面调用、线串摘要与重开、实体布尔运算、分层体积报告，以及原生剖面出图和新进程召回。可发现的命令、表单或 MCP 工具数量不等于已验证的专业任务数量；特定操作还取决于安装的 Surpac 模块和可用操作通道。真人新手与熟练用户对照尚未执行。

源码测试和发布说明见 [开发与测试](docs/DEVELOPMENT.md)、[验证记录](docs/VALIDATION.md)、[SOTA v1 发布说明](docs/SOTA_V1_RELEASE_NOTES.md)、[架构与安全白皮书](docs/ARCHITECTURE_AND_SECURITY_WHITEPAPER.md) 与 [实机与多模型验收报告](docs/LIVE_VERIFICATION_REPORT.md)。

## 许可与来源

本仓库当前为私有仓库，尚未选择开放源代码许可证。第三方组件说明见 [NOTICE.md](NOTICE.md)。Surpac 是 Dassault Systèmes GEOVIA 的产品；本项目是独立集成项目。
