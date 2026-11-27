# Surpac Agent Phase 0 可达性台账

基线提交为 `4e5e4794a3ab69737a28cb58a6f6ea43b250e8d2`。扫描范围为
`src/surpac_bridge/`、`tools/`、`tests/` 和 `docs/`。用 `rg --files`
枚举入口，对 202 个源文件、测试和文档核查 51 个工具文件的文件名与模块名引用，
再用 `rg -n` 检查导入、直接调用、进程入口、注册和打包路径。

| 检查项 | 可达性证据 | 判定 |
| --- | --- | --- |
| `w1-yukon`、`w2-changes`、`map-bundle` | `workbench.py` 的 `inspect`、`plan` 和 `_inputs` 仍使用这些配方。 `workbench_jobs.py` 的 `REGISTERED_RECIPES` 仍识别历史作业。 | 历史工作台配方。当前 110 工具中无入口，保留供旧作业识别和溯源。 |
| `.arcgis.lock` | `workbench_jobs.LocalJobStore` 显式构建此路径，并用于旧工作台的占用、终态检查与释放。 | 历史工作台锁。保留其名称与行为，原生工具链使用 `runs/.native.lock`。 |
| `workbench_jobs.py` | `project_tasks.py` 直接导入 `canonical_json_bytes` 和 `write_atomic_json`。产品任务、配方和事实记录调用 `ProjectTasks`。 | 当前工具活依赖，保留。 |
| `course_replay.py` | `deposit_workflow.py` 导入并调用 `launch`，并把该文件纳入实施 SHA256 清单。`boundary_geology.py`、`macpass_native.py` 和 `verify_course_domains.py` 也有直接导入。 | 当前原生提交入口及历史 CLI 共用模块，保留。本轮硬化启动回执。 |
| `macpass_native.py`、`screen_macpass.py`、`boundary_geology.py` | `deposit_workflow.py` 导入 `boundary_geology.build_mesh` 与 `shell_components`。后者的模块导入包含 `macpass_native.write_csv`，而 `macpass_native` 读取 `screen_macpass.RELEASE_SHA`。 | 固定数据入口属历史工作流，模块导入链仍活跃。保留。 |
| `section_delivery.py` 中的 Macpass 固定值 | `session_mcp_tools.py` 仍有固定剖面入口和模板调用。`product_mcp_server.py` 从当前公开注册中移除了四个历史工具及相应任务动作。 | 固定剖面逻辑留作历史复现和共享验证。保留。 |
| `tools/product_launch.py` | 在扫描范围内未发现其他文件引用其文件名。它有独立 CLI 主入口，并按现有安装结构选择 Agent 启动脚本。 | 独立启动入口，保留。 |
| `tools/mcp_server.py` | 实际实现直接导入 `agent_mcp.mcp`。安装器和启动器均保留该历史文件名的回退路径。 | 活跃兼容入口，保留。20 个文件名匹配 `*mcp*.py`，其中 19 个注册或构造工具注解。 |

扫描没有发现可证明同时脱离公共工具、独立 CLI、动态加载及旧作业兼容的文件。
Phase 0 没有删除源码或历史作业材料。版本漂移修复位于
`tools/isolated_mcp.py`，能力输出取自 `PRODUCT_VERSION`。

## 工具清单和注解

实际执行 `AgentMCP.list_tools()`，结果为 110 个唯一工具。工具名排序后，将名单及
每个工具的 `(name, inputSchema)` 分别以 `ensure_ascii=True`、
`sort_keys=True`、紧凑分隔符序列化并计算 SHA256，修改前后相同。

| 基线产物 | SHA256 |
| --- | --- |
| 工具名 | `dda1387fcf8c0688608cb613f0b161c000b3984085042a64faad3c61e40c8f92` |
| 工具名与输入 schema | `410b1b2e574f0d7b1c9b08382e972d20b51b2f02fb03b1243943b9fa894ff0bc` |

复核原有 64 个写入工具，并纠正 11 个原标注只读的入口。保存操作用观测 ID 或
PNG 的工具会新增可用证据，帮助检索可能初始化或更新索引缓存，命令查询可能完成
对账并释放原所有者锁。原生几何和能力查询仍标为只读，传输层诊断回执属于内部记录。

最终公共注册为 35 个只读工具和 75 个写入工具，其中 12 个写入工具具备同 ID、
同意图的去重契约。其依据包括输入批次及报表的指纹回读、同方案任务记录及不可变
项目版本、核对精确动作参数后返回原生操作回执。隔离控制器每次调用生成独立回执，
其转发写入工具标为非幂等。22 个工具标为可能进行破坏性更新。

## 提交和模型验收

- 工作区 generation 使用真实复制。发布指针在进程间锁内精确比较
  `current_generation == expected_generation`，并只接受已准备好的下一代。
  创建 generation 时源目录应已停止写入。现有工具继续使用原有工作副本路径。
- 原生函数在 RCTL 首次发送前落盘 `DISPATCHING`。进入发送后只有独立结果收据
  支持继续验证，连接异常进入 `OUTCOME_UNKNOWN`。控制租约仍按既有协议结束，
  预发送失败会释放该函数的 pending 槽位。
- 当前 Python 的 SQLite 为 `3.45.1`，多连接 WAL 门禁拒绝该版本。帮助索引路径
  使用 SQLite，未启用 WAL。修复版本和适用回移分支见 [SQLite WAL-reset 文档](https://sqlite.org/wal.html#the_wal_reset_bug)。
- [TLA+ 规约](formal/surpac_commit_protocol.tla) 和 [TLC 配置](formal/surpac_commit_protocol.cfg)
  使用三个写入者、两个对账者和两代工作区。TLC 2.19 检查了 5,865 个不同状态，
  队列耗尽且未发现错误。检查覆盖单写者、句柄所有者隔离和发布 CAS 三个不变量，
  以及在最终收到证据且调度公平时的对账进展。

验收范围为源码工作树和模型。显式发布清单 `release_manifest.json` 位于授权
写入范围之外。未来构建离线包时需核对其是否包含新增的 `commit_boundary.py`、
`file_fingerprints.py` 和 `sqlite_guard.py`。
