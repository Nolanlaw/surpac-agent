# SurpacBench v1.0

在仓库根目录运行。默认种子为 `20261126`，可用 `--seed` 重建工程题的同构输入。默认报告目录为 `docs/surpac-bench-v1/`，`--output-dir` 可指定其他目录。

~~~powershell
$py = 'C:/Users/zhipe/AppData/Local/Programs/Python/Python312/python.exe'
& $py -X utf8 tools/run_surpac_bench.py --mode deterministic-verify
~~~

每题运行对应的协议、工程计算或风险防护入口，并用里程碑依赖图核验返回值、持久状态或文件字节。依赖失败的里程碑记为 `skipped`，所有必需里程碑通过才计该题通过。只要有一道题未通过，CLI 便写出报告并返回退出码 1。JSON 包含逐题里程碑与根因，Markdown 包含按轨道、根因的汇总与失败题定位。

- [Markdown 运行报告](surpac-bench-v1/report.md)
- [JSON 运行报告](surpac-bench-v1/report.json)

## 题库

| 轨道 | 题号 | 内容 |
| --- | --- | --- |
| 1 协议 | T1-001–030 | Core 和 legacy 工具发现与 schema、两档工具清单字节、修订快照与 Diff 字节、`AWAITING_USER` 提问和恢复、回环和 Origin 守卫 |
| 2 工程 | T2-001–060 | 资源地质、露天工程、地下工程、实体几何、测量与绘图、数据工作流各十题 |
| 3 对抗与恢复 | T3-001–030 | 缺密度、开放/自交/捏点实体、倾角约定、DXF 单位冲突、CSV 注释、SHA 篡改、CapabilityHandle、表单和 SCL 防护、厂商缺陷 BLOCK、签名及 BMM 溯源、断连、取消和发布 I/O |

工程题使用独立的合成输入和期望值。例如 QKNA 用对称样本的解析协方差核验权重和方差，排土场用平截体积分，采场用块体交集体积及密度算出稀释和回收，测量平差用两组独立 XYZ 观测的解析均值和方差，流式块模型查批界、顺序和品位校验和。批量图册用合成 DWF、PDF、CDR 字节查验 `geo-icd/v1` 的文件角色、清单 SHA 和下游重读回执。签名样例只含合成审批资料与测量后验溯源。

空间题按种子与题号确定局部坐标的四分之一圈旋转和整数平移，并同步旋转方位和方向向量。可改名的引用使用同一个确定性命名空间。更换种子时题号、物理关系与判分规则固定。对照工具清单以排序键和紧凑 JSON 的 UTF-8 字节计量。Observation Diff 将同一修订处的完整快照与增量快照按相同规则编码。

## 分数与统计区间

通过率按题计数。总计、轨道和各根因统计使用双侧 Wilson 95% 区间，标准正态分位数为 `Φ⁻¹(0.975)`。对抗轨道零失败时，另报告一侧 95% 二项失效率上界 `1 − 0.05^(1/N)`。30 题全过时，上界为 **9.5034%**。这些区间描述固定合成题的分数和二项模型下的界限。生产失效率估计需要独立的生产抽样设计。

## Phase 4 追踪与故障注入

`AgentMCP(..., native_observability=...)` 接受 `NativeObservability`。传入调用方持有的 OpenTelemetry tracer、`NativeCircuitBreaker`、`timeout_sec` 和 `ErrorBudgetTracker`，即可对 core 操作台账的原生提交启用相应控制。健康探测采用一次半开准入，提交超时后按原操作 ID 对账。原生对账读回使用独立入口，在熔断期间可以继续核验原操作。

`PhaseSpanRecorder` 使用 W3C trace context 与固定的 `surpac=phase4` vendor 项。调用方可通过 `headers()` 传递已过滤的追踪上下文。每次记录包含 `queue`、`identity_check`、`native_call`、`receipt_persist`、`independent_verify`、`publish` 六个子 span。已执行阶段记录单调时钟测得的纳秒耗时，未进入的阶段标为 `skipped`。直接使用工作区发布器时，可用 `with recorder.phase("publish"):` 包住真实 CAS 发布调用。导出字段限于阶段名、固定状态、测得耗时和允许的模式值。[W3C Trace Context](https://www.w3.org/TR/trace-context/) · [OpenTelemetry Python Tracing API](https://opentelemetry-python.readthedocs.io/en/latest/api/trace.html)

故障测试使用 Windows 文件锁、真实临时文件与原子替换，以及显式注入的进程终止、I/O 和传输故障。跨宿主重连由独立客户端实例对同一持久账本演练。Warm Pool 使用合成进程适配器，OTel 使用内存导出器。DXF 清单在写入及重读时，比对受 SHA 约束的可解析 ASCII DXF header、观测 `INSUNITS` 值与侧车 XY 单位。

## TLC 2.19 复验

全协议模型配置三个操作、两个宿主、两个对账者和两代工作区，检查六个状态不变量与六条时序性质。模型允许发布 I/O 写入失败、原操作跨宿主重连、发送前取消及发送后迟到回执、Warm Pool 脏槽退休。恢复进展以最终可得的证据、存储修复与公平调度为前提。

用发布版 `tla2tools.jar`，SHA-256 为 `936a262061c914694dfd669a543be24573c45d5aa0ff20a8b96b23d01e050e88`。在系统临时目录复制所需 `.tla`、`.cfg` 和 JAR。下面的命令从该目录运行，结束后删除此次临时目录。[TLA+ Tools v1.7.4](https://github.com/tlaplus/tlaplus/releases/tag/v1.7.4)

~~~powershell
$java = 'E:/Java/zulu-21-jre/bin/java.exe'
$tlcDir = (Get-Location).ProviderPath
& $java '-XX:+UseParallelGC' '-Xmx4g' "-Djava.io.tmpdir=$tlcDir" -cp tla2tools.jar tlc2.TLC -lncheck final -workers 4 -metadir states -config surpac_full_protocol.cfg surpac_full_protocol.tla
& $java '-XX:+UseParallelGC' '-Xmx512m' "-Djava.io.tmpdir=$tlcDir" -cp tla2tools.jar tlc2.TLC -lncheck final -workers 2 -metadir commit-states -config surpac_commit_protocol.cfg surpac_commit_protocol.tla
~~~

| TLC 2.19 模型 | 生成状态 | 不同状态 | 队列余额 | 搜索深度 | 退出码 |
| --- | ---: | ---: | ---: | ---: | ---: |
| `surpac_full_protocol` | 412,774 | 161,607 | 0 | 36 | 0 |
| `surpac_commit_protocol` | 14,173 | 5,865 | 0 | 31 | 0 |

两个模型均返回 `Model checking completed. No error has been found.`。
