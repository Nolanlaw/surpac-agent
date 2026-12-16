# 使用指南

## 安装

准备 Windows x64、能够正常运行的 Surpac 2020、所需模块和支持本地 stdio MCP 的 Agent。Surpac、许可与业务数据需要自行准备。

从 [Releases](https://github.com/Nolanlaw/surpac-agent/releases/tag/v0.5.0-candidate.7-r1) 下载名字含 `native-Windows-x64.zip` 的完整安装包。Code ZIP 只包含源码。旧版安装包的许可请查阅包内的 `LICENSE`。安装包已经包含独立运行时，普通原生操作无需另装 Python 或 Sandbox。

完整解压发布 ZIP，在解压目录的 PowerShell 中执行；目标目录必须不存在。下面的 `surpac2.exe` 路径只是示例，请换成自己机器上的实际路径：

```powershell
.\Install.ps1 --target 'D:\SurpacAgent' --surpac-executable 'D:\Surpac\x64\bin\surpac2.exe'
```

安装器把运行时、程序和生成的连接片段放入目标目录。它不会自动替换其他 MCP 服务的配置。

- **Codex**：将安装目录 `codex.config.toml` 中的服务条目合并到目标项目的 `.codex/config.toml`，按客户端要求加载该项目。
- **DSH**：使用安装目录生成的 `dsh.cordis.patch.yml` 条目，按所用 DSH 版本的配置方式追加 Surpac 服务，保留其他条目和凭据。
- **其他 MCP 客户端**：参考安装目录的 `mcp.json`，按客户端的 stdio MCP 格式添加服务。

重新加载对应客户端连接后，先在聊天里说：“检查 Surpac 插件版本和执行路线。” 0.5.0 候选服务端返回 `0.5.0`、构建标识 `0.5.0-candidate.7` 和 110 项工具。已打开的聊天可能仍连接旧进程，以实际返回为准。

## 直接提出工作目标

可以给 Agent 文件路径或文件，并说明要做什么、哪些结果必须保留：

> 检查这些孔口、测斜、岩性和化验表。确认单位和字段，列出问题，保留原始文件。

> 使用这份线串的新工作副本，生成三位小数摘要；另存并从实际文件重开，核对坐标、顺序和描述字段。

> 使用已验证的模型，按指定剖面线和投影宽度出图，交付原生图纸、可编辑文件和区间来源表。

Agent 会先检查输入、调用需要的工具并核对实际结果。对于尚未封装为专用工作流的任务，它可以查本机官方帮助、发现原生命令与表单，并组合可用操作。

## 查看与恢复

结果会包含新的原生文件路径、必要的检查和限制说明。需要恢复时，让 Agent 指定要恢复的对象与版本；恢复建立新分支，保留后续工作。

如果任务显示超时或状态未知，请让 Agent 查询**原任务**的回执，确认是否已经执行。不要另发一个相同的写入任务来猜测状态。

## 资料与操作范围

普通原生接口、语义表单、通用 SCL 对象调用，以及原生坐标点选/拖动在工作副本中执行，不需要主机鼠标或 Sandbox。模型先处理活动图层、视口和当前平面，再检查实际结果。只有确实依赖物理输入的操作才需要可用的独立 Windows 环境。通用入口见 [原生操作](docs/NATIVE_OPERATIONS.md)。

对地质资料，系统保留未提供或未确认的岩性、密度、QAQC、坐标和单位。模型、估值和图件的使用仍需结合真实项目证据进行判断。

## 诊断

如果 Agent 说“没有 Surpac 工具”，可让它先使用当前客户端的能力检索搜索 Surpac，再调用实际返回的工具。某些客户端按需加载 MCP，初始列表没有展开不等于连接失败。仍找不到时再检查该客户端的服务状态；不要用磁盘文件中的版本号替代当前聊天的实测版本。

DSH 更新后若仍只找到 `surpac-workflow` 技能，检查官方 MCP 客户端插件与 DSH 的版本要求。实测桌面 0.2.1-rc.5 会拒绝依赖要求仍为 rc.3 的外部 `@deepseek-ai/dsh-mcp-client`；通过 DSH 官方插件管理命令安装与当前桌面匹配的版本，再正常加载连接。保留其他服务、模型和凭据，不添加兼容性豁免或修改插件版本字段来跳过检查。参见 [DSH 官方 MCP 说明](https://github.com/deepseek-ai/deepseek-harness/blob/master/docs/subsystems/mcp.md)。

安装文件诊断通过后，仍应在需要使用的原聊天里实际检索并调用 `surpac_get_capabilities`。独立 SDK 握手只能定位后端兼容问题，不能替代原聊天接入验收。

安装目录可执行：

```powershell
.\runtime\python.exe -X utf8 .\tools\product_install.py doctor --root . --json
```

诊断检查安装文件、绑定和依赖；它不代表已经验证所有 Surpac 模块。更详细的原生命令与表单路线见同目录 `AGENT_OPERATION.md` 和 `OFFICIAL_HELP_AND_CONTROLS.md`。

## 需要提供什么

钻孔工作通常接收孔口、测斜、岩性、化验和已有解释文件；测量工作可接收 PNEZD 等测点表及真实观测和精度说明；图件工作接收现有 Surpac 工程或明确选定的数据依赖。可以直接给路径并描述成果，不必先学会输入 JSON。Agent 读取字段、查本机手册并选择原生接口。

例如：“检查这份 PNEZD 表，Easting/Northing 不要弄反，按编码分层；用给定控制点和观测精度做二维平差，再在 Surpac 中保存并重开核对。缺编码保留空值。” 独立平差路线需要另外取得 GNU Gama，方法与单位见 [测量说明](docs/SURVEY_ADJUSTMENT.md)。未提供测量精度时不会代填权重。
