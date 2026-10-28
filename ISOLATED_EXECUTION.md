# 隔离窗口执行：当前状态与历史准备说明

普通原生任务在本机执行，不要求 Sandbox。默认路线见 [Agent 操作说明](AGENT_OPERATION.md)。真实鼠标输入仅在隔离环境进行，不回退到主机输入。

2026-10-28 当前状态：WinApp 0.7.1 的来宾输入已实际启动并操作原版安装器；用户需先建立普通来宾桌面连接，客户端保持恢复状态，允许被其他工作窗口遮挡。真实 Surpac 2020 安装仍被来宾应用控制拦截：外层 MSI 和 Setup.exe 签名有效，但内部 `SurpacSetupCustomActions.dll` 没有签名。普通用户登录、原版 Setup、联网对照均未解除该拦截，三维点选和拖拽尚未通过。详情见 [验证记录](docs/VALIDATION.md)。

本机 Smart App Control 为 Off，新的 Sandbox 为 On；主机能运行不代表新的来宾会接受同一安装。已修复的微软系统签名目录发现问题仅发生在临时来宾，未关闭应用控制或改主机配置。诊断来宾已关闭。以下 0.3.5 内容保留为工程准备背景，不能当作当前来宾已安装成功或仍在等待 Windows 重启。

---

# Surpac Agent 0.3.5：隔离执行候选版

本版让现有 Agent 聊天调用 Surpac 工具。固定流程优先走已经验证过的原生接口；未封装的窗口提供观察、聚焦、点击、拖动、滚动、输入文字和按键。你不需要另外打开一个聊天面板，也不需要自己填写工具 JSON。

本次状态：不需要重启的代码、离线安装和协议验证已准备；真实 Sandbox 中的 Surpac 2020、鼠标互不干扰，以及当前 Codex / DSH 聊天验收仍待 Windows 重启。工具可发现不等于所有 Surpac 功能均已验证，更不等于自动拥有专家的地质判断。

## 安装和首次准备

1. 使用包中的 Install.ps1，选择一个新的独立目录；保留原来安装和所有原始数据。包内包含私有 Python 和固定版本的 Microsoft WinApp CLI，不包含 Surpac 或其许可。
2. 用安装目录内 runtime/python.exe 执行 tools/prepare_isolated.py --surpac-root 你的Surpac安装根目录。根目录应含 x64/bin/surpac2.exe。此步只复制安装清单中的产品文件并生成 isolated/SurpacAgent.wsb，不开启 Sandbox，不修改 Windows 功能，不写其他全局配置。
3. Windows 重启且 Sandbox 客户端可用后，打开生成的 SurpacAgent.wsb。它把产品工作副本映射至 C:\SurpacAgent，把现有 Surpac 应用目录只读映射至 C:\SurpacNative；原始课程/企业数据不被映射。关闭剪贴板、麦克风、摄像头和打印机重定向。网络开启用于供应商的来宾通信，Sandbox 仍是同一个共享来宾桌面。
4. 用安装目录内 runtime/python.exe 执行 tools/connect_isolated.py，完成明确的首次连接。此步可能短暂改变主机焦点，故只在专门的设置时段执行。WinApp 的来宾准备会在 Sandbox 内配置来宾代理、开发者模式和代理防火墙规则。它们不是主机的全局设置。正常模型任务不会调用这一步。
5. 将本安装生成的 mcp.json / codex.config.toml / dsh.cordis.patch.yml 中的单项接入你的宿主。安装器只生成接入片段，不会自行修改全局配置。本项目已有宿主配置继续保留，0.3.5 接入要在后续明确验收时切换。

## 日常如何说

“检查我选中的新增孔口、测斜、岩性和化验表，告诉我哪些资料还缺；保留原文件。”

“按已确认的坐标、单位和地质解释，先提出更新计划，另建工作副本；完成后比较新旧模型并解释差异。”

“在这个工作副本里打开某个菜单，检查窗口中的参数，再执行我指定的设置；保存后重新打开核对。”

Agent 先检查执行端状态。状态不足时说明缺什么，不改用你的鼠标。输入工具只复制你选定的文件。随后按实际工具回执组织检查、计划、执行、核验和报告；不能为了清除校验门而补造密度、QAQC、测斜、单位或地质解释。

## 成果和恢复

真实任务的输入副本、原生成果和核验回执位于安装目录 isolated/worker/runs；控制端调用记录位于 runs/isolated-calls。数据不会因关闭 Sandbox 而自动从该工作目录删除。备份成果时保留相应来源与报告。

每次窗口输入消耗一次新观察，点击后必须重新观察结果；看见图形仍需原生保存、重开和独立核验。不同 Agent 在同一 Sandbox 共享桌面，本插件的租约只协调自己的操作，不是防止所有其他软件或用户干扰的安全隔离。

断线后不能自动重发写操作。先保留原任务、命令和动作 ID，明确重新连接后检查回执和文件。MCP 标准流/来宾代理退出可能终止其 Surpac 子进程，未保存内容会丢失；持久聊天连接用于避免逐次调用导致窗口被关闭。一次性命令行仅支持发现、schema、状态、能力和输入暂存，原生任务要求持久 MCP。

未完成真实验收前，本包是工程候选版。重启后需验证 Surpac 在来宾中的依赖和模块、真实菜单操作和文件保存重开、主机鼠标独立，以及 Codex / DSH 的自然语言完整任务。若需要用户提供真正缺少的安装依赖或资料，才再说明。

## 公开依据

供应商固定为 Microsoft winappCli v0.7.1，提交 e3cd0b94f3e7b776ac51ba0564f4908094e979b5。复用其 target exec 标准流和 inspect-only snapshot，而不是另造远程鼠标服务器。首次连接可抢焦点、最小化来宾不能保证输入、断线会影响子进程等边界均来自官方文档和源码，必须通过本机验收。

- https://github.com/microsoft/winappCli/releases/tag/v0.7.1
- https://github.com/microsoft/winappCli/blob/v0.7.1/docs/sandbox-execution.md
- https://github.com/microsoft/winappCli/blob/v0.7.1/docs/usage.md
- https://github.com/CursorTouch/Windows-MCP/issues/383 （按需获取有界控件信息，避免全桌面 UIA 树）
- https://github.com/CursorTouch/Windows-MCP/issues/483 （输入后的按键释放和异常恢复）

这些社区记录是特定版本和用户个案，不是当前所有产品必然存在同样问题的证据。


应用控制诊断：若返回ISOLATED_APPLICATION_CONTROL_BLOCKED，核对来宾CodeIntegrity事件3077/3089和文件签名，保留原请求ID。正常安装须符合当前策略；不关闭SmartAppControl、不修改执行策略，也不通过换启动器重试被拦文件。本机原生路线可独立使用。
