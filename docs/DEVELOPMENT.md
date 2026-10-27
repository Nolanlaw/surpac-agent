# 开发与测试

普通本机模式的源码入口为 `tools/agent_mcp.py`；它组合 `product_mcp_server.py` 中的原生工具与可选独立 GUI 通道。支持的业务工具和原生会话代码位于 `tools/` 与 `src/surpac_bridge/`。本仓库不含 Surpac，也不含预装的 Python 运行时。

## 本机开发

Windows x64 上安装完整的 Python 3.12，并在仓库根目录创建独立环境。发布安装包的独立运行时使用 Python 3.13；源码测试在 Python 3.12 环境执行。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-product-runtime.txt -r requirements-gui.lock.txt
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests -q
```

测试使用临时目录和合成输入；它们不代替运行本机 Surpac 的集成验收。`test_product_install.py` 会使用明确标记的非可执行夹具检查安装器，夹具诊断中的无效可执行文件提示属于预期测试情形。

从源码运行服务前，在仓库根目录创建不提交的 `runtime.local.json`，填入这台电脑的实际 Surpac 路径：

```json
{
  "schema": "surpac-runtime/v1",
  "surpac_executable": "D:/Surpac/x64/bin/surpac2.exe",
  "scientific_python": ".venv/Scripts/python.exe"
}
```

在 MCP 客户端里将命令指向 `.venv/Scripts/python.exe`，参数设为 `-X`、`utf8`、`-B` 和 `tools/agent_mcp.py` 的绝对路径，并将工作目录设为仓库根目录。也可先使用 Release 安装包生成的配置片段。

## 安装包

Release 包包含独立 Python 运行时、应用清单、安装器和可选的 winappCli 文件。`tools/build_product_bundle.py` 可以按显式文件清单和提供的运行时目录创建新的离线包；构建前需自行准备与目标 Python 版本匹配、来源可核验的运行时和依赖。仓库不保存可执行依赖或用户本机配置。

构建后应检查包清单、安装到全新目录、运行 doctor 和实际 MCP 握手；涉及 Surpac 的修改还需在目标软件的工作副本上验证。不要把企业数据、原生软件安装文件或本机运行记录打入安装包。
