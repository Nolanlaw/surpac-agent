# Surpac Agent 架构与安全白皮书

本文描述 `sota-v1` 的控制路径、矿业工程证据和部署资格。原生写入经过会话所有权、操作意图及回执检查，离线读侧计算可交付独立验证的证据。部署方用 IQ/OQ 核验安装与接口，用独立的 PQ 协议安排现场专家试验。[架构决策目录](adr/README.md) · [升级指南](SOTA_V1_RELEASE_NOTES.md)

## 控制路径与危险约束

客户端以固定档位连接 MCP，通过 operation ID 发现登记的工具。操作路径依次校验参数、输入指纹、主体和工作区，把可写意图落入账本，再把受约束的调用交给拥有该会话的执行者。恢复端以原操作 ID 对账。采用代际发布的调用方负责在提交后继代之前进行独立读回，发布器在锁内推进指针。读侧按显式输入独立计算，交付侧要求下游消费回执。[工具服务](../tools/agent_mcp.py) · [操作账本](../src/surpac_bridge/operation_ledger.py) · [代际发布器](../src/surpac_bridge/commit_boundary.py) · [消费契约](GEO_ICD_V1.md)

用 STPA 的控制结构识别可能导致矿业成果丢失、误用或无法追溯的控制动作。控制者包括用户、Agent、执行器与发布器。受控过程是拥有的原生工作区和交付批次，反馈包括原生回执、独立读回、观测 revision 与消费回执。下表将危险场景落到相应的可检查约束。[MIT STPA Handbook](https://www.mit.stamp-institute.com/handbooks)

| 不安全控制动作 | 约束与反馈 | 实现证据 |
| --- | --- | --- |
| 向错误工作区或越权对象提交 | 核对主体、代数、作用域和文件 SHA-256。原生会话绑定进程出生身份。 | [Phase 0 回归](../tests/test_phase0_hardening.py) · [Phase 2 回归](../tests/test_phase2_ir_forms_sidecars.py) |
| 丢失回执后省略对账，或重复原操作 | 持久化提交边界。连接恢复后从原 ID 核对结果，保留未知状态。 | [账本与传输回归](../tests/test_phase1_core_architecture.py) · [故障回归](../tests/test_phase4_chaos_and_observability.py) |
| 使用过时界面观察，或在独立验证之前发布 | 动作消耗单次 revision。发布器在锁内精确比较当前工作区代数。 | [统一 UI](../src/surpac_bridge/unified_ui.py) · [代际发布器](../src/surpac_bridge/commit_boundary.py) |
| 取消过早宣告成功，或将脏槽过早归还 | 区分发送前取消、已发送待对账和迟到回执。污染槽确认退出后回收容量。 | [隔离传输](../src/surpac_bridge/isolated_transport.py) · [Warm Pool](../src/surpac_bridge/warm_pool.py) |
| 依据缺失的单位、密度或来源做发布判断 | 保留缺失证据、限定允许用途并要求消费读回。矿业审查包保留胜任人签署栏。 | [交付契约](GEO_ICD_V1.md) · [矿业黄金路径测试](../tests/test_phase3_mining_golden_paths.py) |

能力安全借鉴 CaMeL 的控制流与数据流分离。帮助、表单和文件内容作为数据处理，编译器建立可执行的版本化操作及其类型边界。服务端签发的能力令牌携带主体、代数、范围、可调用操作和期限。分阶段输入的 SHA-256、原生所有权及可见状态继续约束实际提交。此证据适用于登记的 Surpac 操作和运行时边界。部署方管理运行帐户、来源数据及隔离配置。[Mining IR 与能力实现](../src/surpac_bridge/mining_ir.py) · [Phase 2 回归](../tests/test_phase2_ir_forms_sidecars.py) · [CaMeL 论文](https://arxiv.org/html/2503.18813v2)

### 保护包络

| 报告级别 | 主要运行约束 |
| --- | --- |
| `L1_FULL_NATIVE` | 拥有工作区、绑定意图、核对原生回执。 |
| `L2_COMPILED_IR` | 拥有工作区、绑定意图、编译受限操作及数据绑定。 |
| `L3_SUPERVISED_UI` | 拥有工作区、检查已观察的控件、消费单次 revision。 |
| `L4_ISOLATED_MANUAL` | 将手工操作留在隔离工作区，由人监督。 |

诊断返回当前包络、保护状态、影响状态和原操作的补救路径。生产调用者可配置六段 redacted trace，覆盖排队、身份检查、原生调用、回执持久化、独立验证和发布。未进入的阶段记录为 skipped。熔断限制后续提交，原操作仍有独立读回入口。[诊断](../src/surpac_bridge/diagnostics.py) · [可观测性](../src/surpac_bridge/observability.py) · [追踪和熔断回归](../tests/test_phase4_chaos_and_observability.py)

## 有限状态规约与实现回归

TLC 2.19 的下列记录来自 Phase 0 和 Phase 4 的已存档运行。两个检查均耗尽状态队列且退出码为 0。提交规约覆盖单写者、锁围栏、代数 CAS 和未知状态恢复。全协议规约进一步涵盖取消、跨宿主重连、冻结历史、禁止重放与 Warm Pool 清洁分配。进展性质依赖公平性、证据最终可得与存储故障可恢复。[复验命令与原运行记录](SURPAC_BENCH_V1.md)

| 规约 | 生成状态 | 不同状态 | 队列余额 | 深度 |
| --- | ---: | ---: | ---: | ---: |
| [提交](formal/surpac_commit_protocol.tla) · [配置](formal/surpac_commit_protocol.cfg) | 14,173 | 5,865 | 0 | 31 |
| [全协议](formal/surpac_full_protocol.tla) · [配置](formal/surpac_full_protocol.cfg) | 412,774 | 161,607 | 0 | 36 |

实现回归覆盖七类故障注入。① 并发对账碰到已换代的锁 → 仅清理原所有者。② 写入提交标记后进程终止 → 保留原意图。③ 回执落盘后进程终止 → 以独立文件读回恢复一次发布。④ 发布指针写入遭遇 ENOSPC 或只读 → 冻结字节可重读。⑤ 跨宿主传输中断 → 用原 ID 恢复。⑥ 发送前后取消 → 区分未提交和需对账。⑦ 脏池槽与暂时不可用 → 确认销毁并通过单次半开健康探测恢复。测试还检查遥测的脱敏字段和超时语义。[故障注入测试](../tests/test_phase4_chaos_and_observability.py)

## 客户端工具接口与安装表单

同一紧凑 UTF-8 JSON 口径下，工具发现由 legacy 的 171,824 B 降至 core 的 21,209 B，减少 87.7%。Core 有 20 个工具及 20 份 `outputSchema`，低于 22,000 B 门禁。实际回环 HTTP 两次 `tools/list` 在独立连接返回相同字节，外部 Origin 响应 403。stdio 实测保留 110 项工具和既有双摘要。字节统计以排序键和紧凑分隔符编码，排除 JSON-RPC 外层。[工具清单与观测记录](surpac-bench-v1/report.md) · [双协议资格回归](../tests/test_phase5_qualification_and_release.py)

会话 Digital Twin 以同一 revision 切换完整观测或 Diff。单字段、无变更和阻塞模块这三种节省较多的样本落在 −82.5% 至 −93.9%，两字段样本为 −72.2%，重连和未来 revision 回完整快照。[会话观测实现](../src/surpac_bridge/digital_twin.py) · [逐题字节记录](surpac-bench-v1/report.json)

| 观测输入 | 完整 B | 实际 B | 变化 |
| --- | ---: | ---: | ---: |
| 单字段 | 1,322 | 232 | −82.5% |
| 两字段 | 1,354 | 377 | −72.2% |
| 无变化 | 1,321 | 81 | −93.9% |
| 重连 | 1,381 | 1,381 | 0.0% |
| 未来 revision | 1,321 | 1,321 | 0.0% |
| 阻塞模块 | 1,365 | 238 | −82.6% |

2020 安装实扫 840 个 Tcl 表单文件，783 个达到 `VALIDATABLE`、57 个为 `DISCOVERABLE`。本次静态扫描未提供绑定到复合摘要的独立命令证据，`UNATTENDED_SUBMITTABLE` 为 0。厂商缺陷目录含 10 条目、11 条规则，绑定 Surpac 2020。安装差分另校验表单逐文件指纹与 `sysdefaults.ssi`，MDL 登记覆盖公共头和已定位的内部头，逐块布局状态为 `UNREGISTERED`。[表单和侧车回归](../tests/test_phase2_ir_forms_sidecars.py) · [厂商缺陷目录](../data/vendor_errata_2020.json) · [2020 只读指纹](surpac-baseline-2020.json)

## 矿业黄金路径与三轨评测

Phase 3 回归实测 19 个不同 operation ID 的往返，覆盖地质统计、资源估值和审查、露天与地下设计核对、实体、测量及图册。19 项包括爆破只读审计，入口仅用于对已审批交付物核验签名、溯源和记录一致性。资源和储量的正式披露由适用规范及胜任人签署决定。工程回归在独立合成输入上验证数值及缺测处理。[工程说明](SURPAC_PHASE3.md) · [19 项黄金路径](../tests/test_phase3_mining_golden_paths.py) · [审查与爆破证据入口](../src/surpac_bridge/blast_evidence.py)

Phase 4 检查六项蜕变关系。MR1 检查刚体变换后的选择和支撑，MR2 同比缩放 nugget 和 sill，MR3 核对带空腔实体的平面分割与体积，MR4 用复合样区分空档、缺样、尾段和域，MR5 检查密度与质量的变换并保留缺测，MR6 区分支撑改变时的继承值和重新估计值。MR3 同时包含总量相符但分侧错误的拒绝例。[蜕变关系实现](../src/surpac_bridge/metamorphic_suite.py) · [六项关系回归](../tests/test_phase4_metamorphic.py)

SurpacBench v1.0 使用种子 `20261126`，逐题从协议、数值或恢复路径取得结果，再以独立的里程碑断言判分。下表为 OQ 复跑与仓库报告一致的结果。[评测说明](SURPAC_BENCH_V1.md) · [逐题结果](surpac-bench-v1/report.json) · [评测回归](../tests/test_phase4_surpac_bench.py)

| 轨道 | 通过／总数 | 双侧 Wilson 95% 区间 |
| --- | ---: | ---: |
| 协议 | 30／30 | 88.65%–100.00% |
| 工程 | 60／60 | 93.98%–100.00% |
| 对抗与恢复 | 30／30 | 88.65%–100.00% |
| 总计 | 120／120 | 96.90%–100.00% |

在独立同分布的二项模型下，对抗与恢复 30 题零失败对应一侧 95% 失效率上界 `1 − 0.05^(1/30)`，即 **9.5034%**。该结论以固定合成样例及其统计假设为范围，生产失效率另需有代表性的抽样。交付消费使用持久的 `geo-icd/v1` 原子清单和重开回执，按用途核对坐标、单位、目标字节及缺失属性。[统计口径](SURPAC_BENCH_V1.md) · [交付与消费](GEO_ICD_V1.md)

## IQ/OQ/PQ 与待验范围

`surpac_doctor.py` 按 GMP 计算机化系统确认的阶段组织可复验记录。IQ/OQ 提供 UTF-8 JSON 或 Markdown，安装差分保留文件及布局证据，PQ 输出两份模板及 SHA-256 密封清单。ALCOA++ 对原始、完整、可追溯记录的要求由协议中的字段、角色和交接流程实现，现场记录的签署和受控保存由试验负责人完成。[资格 CLI](../tools/surpac_doctor.py) · [资格引擎](../src/surpac_bridge/qualification.py) · [EMA ALCOA++ 原则](https://www.ema.europa.eu/bg/media/57985)

| 范围 | 本次实测或提供的证据 | 下一验收阶段 |
| --- | --- | --- |
| IQ 安装确认 | Python 3.12.3，SQL 查询确认 SQLite 3.45.1，CP936 环境下中文及多语种路径字节往返，清单声明文件存在、SHA-256、厂商目录、受控回环 RCTL 监听自检。 | 对实际部署环境执行 IQ。需多连接 WAL 的环境使用严格门禁。可选隔离配置在完成部署后另验 guest 就绪。 |
| OQ 运行确认 | stdio 和回环 HTTP 的实际握手，core/legacy 契约，重新执行离线 120 题，复核两套 TLA+/CFG 文件及摘要。 | TLC 模型重跑按存档命令另行完成。需原生业务的现场走工作副本和重开读回。 |
| Surpac 安装兼容 | 2020 v7.2.22022.0 安装的 exe 版本资源与 SHA-256、840 个表单、默认配置均只读匹配，状态为 `CERTIFIED_BASELINE`。 | Surpac 2024 及其他不同指纹目标按 `COMPATIBILITY_DIFF_REQUIRED` 核对差分，安排 RCTL、表单、版本缺陷及原生保存重开。Phase 5 无 2024 真机验收证据。 |
| PQ 性能确认 | 模板为 `AWAITING_HUMAN_EXPERT_TRIAL`。试验拟用按资历分层的随机交叉比较，遮蔽成果复核人员和统计分析人员，记录工时、偏差、复核发现和失效。 | 运营者知晓所用流程。独立协调员冻结样本量、题目、阈值与评审规则，收集原始记录后才由胜任人签署。 |

PQ 以 JORC 2012 为现行准则参考、JORC 2026 为审查中版本参考，并用 GB/T 17766-2020 记录固体矿产资源和储量分类依据。标准适用性、变更日期和签署责任在试验启动时核定。[JORC 2012 文库](https://www.jorc.org/library/) · [JORC Code 更新](https://www.jorc.org/code-update/) · [国家标准 GB/T 17766-2020](https://openstd.samr.gov.cn/bzgk/std/newGbInfo?hcno=3F98C03DE9AB232432B3732A491983E7)
