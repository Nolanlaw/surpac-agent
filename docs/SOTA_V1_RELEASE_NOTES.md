# Surpac Agent `sota-v1` 升级指南

这次升级完成 `sota-v1` 源码的 Phase 5。当前代码登记的产品构建号为 `0.5.0-candidate.7`，独立的评测版本为 SurpacBench v1.0。维护者应在 Phase 5 审核后同步源发布清单，再从新包复验安装和实际客户端接入。[产品构建常量](../src/surpac_bridge/__init__.py) · [构建入口](../tools/build_product_bundle.py) · [架构与安全白皮书](ARCHITECTURE_AND_SECURITY_WHITEPAPER.md)

## 客户端迁移

| 现有客户端 | 配置 | 迁移动作 |
| --- | --- | --- |
| 直接调用旧工具名、旧输入 schema | `SURPAC_TOOL_PROFILE=legacy` 或 `--profile legacy` | 重连执行 `tools/list`，验收 110 项工具和两组 SHA-256。原有调用继续使用发现所得的输入契约。 |
| 使用 operation ID 的客户端和新接入 | `SURPAC_TOOL_PROFILE=core` 或 `--profile core` | 重连发现 20 项 core 工具，先用 `surpac_discover` 寻找精确 operation ID，再用 `surpac_describe_operation` 得到参数 schema，随后调用 `surpac_operation_run`。 |

CLI 的 `--profile` 优先于环境变量，未指定时默认为 core。变更档位后重启服务并重新握手。正在对账的工作应保留原项目路径、操作 ID 和代数证据。资源、矿业与测量的扩展档位有各自的 operation 选择，靠精确发现结果组织新调用。[档位实现](../src/surpac_bridge/tool_profiles.py) · [开发与本机运行](DEVELOPMENT.md) · [工程调用](SURPAC_PHASE3.md)

### stdio

从源码接入时，在 MCP 客户端填写本机 Python 和服务脚本的绝对路径。以下为支持 `mcpServers` 对象的客户端示例，把路径换成实际安装位置。主进程通过 stdio 发送和接收 JSON-RPC。

```json
{
  "mcpServers": {
    "surpac": {
      "command": "C:/SurpacAgent/.venv/Scripts/python.exe",
      "args": ["-X", "utf8", "-B", "C:/SurpacAgent/tools/agent_mcp.py", "--transport", "stdio", "--profile", "core"]
    }
  }
}
```

### 回环 Streamable HTTP

从源码根目录用已准备的 Python 启动服务。HTTP 客户端连接 `http://127.0.0.1:8000/mcp`，完成 MCP `initialize` 后执行 `tools/list`，按握手结果选择协议版本。客户端的 HTTP Accept 应同时接受 JSON 与 event stream。浏览器发送 Origin 时使用相同的回环主机与端口。

```powershell
$sourcePython = '.\.venv\Scripts\python.exe'
& $sourcePython -X utf8 -B tools/agent_mcp.py --profile core --transport streamable-http --host 127.0.0.1 --port 8000
```

传输资格检查以实际 stdio 子进程和新建回环端口分别读取工具清单。HTTP 路径两次读取字节一致，非法 Origin 返回 403。[服务入口](../tools/agent_mcp.py) · [双协议回归](../tests/test_phase5_qualification_and_release.py)

## 运行资格体检

在源码根目录用 Python 3.12 或更高版本运行。Windows 上 IQ 默认只读探测 `E:/Surpac`，也可用 `--surpac-root` 选择其他安装目录。OQ 默认重跑 120 题确定性夹具，`--skip-bench` 可只运行协议、工具契约和形式规约文件检查。

```powershell
$sourcePython = '.\.venv\Scripts\python.exe'
& $sourcePython -X utf8 tools/surpac_doctor.py --iq --oq --json
& $sourcePython -X utf8 tools/surpac_doctor.py --iq --strict-wal --json
& $sourcePython -X utf8 tools/surpac_doctor.py --oq --output oq-report.md
& $sourcePython -X utf8 tools/surpac_doctor.py --surpac-diff 'E:/Surpac' --json
& $sourcePython -X utf8 tools/surpac_doctor.py --pq-bundle 'PQ protocol' --json
```

标准输出为一份 UTF-8 Markdown 或 `--json` 指定的 JSON。提供 `--output` 时，相同内容也写入新的目标文件。指定的目录用于生成 `protocol.json`、`protocol.md` 与 `SHA256SUMS`，已签发的模板可保留为同一轮试验的基线。PQ 文件状态为 `AWAITING_HUMAN_EXPERT_TRIAL`，人员、数据、实验结果和签署由独立试验记录提供。[CLI](../tools/surpac_doctor.py) · [资格实现](../src/surpac_bridge/qualification.py)

| 退出码 | 解释 |
| ---: | --- |
| 0 | 所选 IQ/OQ 门禁通过、PQ 模板成功签发或安装匹配基线。请读取各阶段明细和警告。 |
| 1 | IQ/OQ 门禁失败、严格 WAL 拒绝，或文件输出、基线规范加载失败。 |
| 2 | 命令行参数不合要求。 |
| 3 | 安装差分要求复验，状态为 `COMPATIBILITY_DIFF_REQUIRED`。 |

当前指定 Python 的 SQLite 3.45.1 在默认 IQ 中报告结构化警告，只有 `--strict-wal` 才把该项升级为失败。运行时始终拒绝在该版本启用多连接 WAL。源清单声明项缺失时 IQ 失败，新增未登记的 bridge 模块进入警告。2020 差分基线仅涉及文件和登记布局，使用 Surpac 2024 前须针对输出差分实施单独复验。[SQLite 门禁](../src/surpac_bridge/sqlite_guard.py) · [2020 安装基线](surpac-baseline-2020.json)

## 分阶段变化

| 阶段 | 可用变化 |
| --- | --- |
| 0 | 原生身份与锁围栏、工作区发布 CAS、SQLite 门禁、最小提交模型。[Phase 0 记录](PHASE0_REACHABILITY_LEDGER.md) |
| 1 | 固定工具档位、账本、会话 Digital Twin、统一 UI、双传输。[工具与传输回归](../tests/test_phase1_core_architecture.py) |
| 2 | Mining IR v2.1、Tcl 三层表单、厂商缺陷防火墙、流式侧车与 Warm Pool。[Phase 2 使用说明](SURPAC_PHASE2.md) |
| 3 | 19 个经回归的矿业 operation、只读已审批爆破材料审计和图册消费回执。[Phase 3 使用说明](SURPAC_PHASE3.md) · [输出契约](GEO_ICD_V1.md) |
| 4 | 全协议形式模型、六项蜕变关系、故障注入和脱敏可观测性、120 题确定性评测。[SurpacBench](SURPAC_BENCH_V1.md) |
| 5 | 安装与运行资格报告、待专家试验协议、Surpac 多版本差分、Unicode 回归及正式 ADR。[资格回归](../tests/test_phase5_qualification_and_release.py) · [ADR 目录](adr/README.md) |

## 维护验证与回退

维护者先核验新的源码清单及构建成果，再使用现有测试入口和客户端重新握手。要恢复原有客户端接口，先把档位改为 `legacy` 完成重连，再决定是否切回原先已安装的发行构建。涉及原生任务的切换保留旧安装和工作副本，先按原操作 ID 把未决请求对账完成。[开发验证](DEVELOPMENT.md) · [提交与对账决策](adr/ADR-002.md)

```powershell
& $sourcePython -X utf8 -m unittest tests/test_phase5_qualification_and_release.py -v
& $sourcePython -X utf8 -m unittest discover -s tests -q
```
