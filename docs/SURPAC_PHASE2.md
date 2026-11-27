# Surpac Phase 2 使用说明

Phase 2 沿用现有 `surpac_discover`、`surpac_describe_operation`、`surpac_operation_run`、`surpac_operation_status` 和 `surpac_ir_run`。`surpac_ir_run` 继续接受原有 `session_id`、`command_id`、`program`、`sources` 和 `idempotency_key`。新版载荷使用 `ir` 对象。执行时需提供 `idempotency_key`，纯编译可省略。

## Mining IR v2.1

先用 `surpac_stage_artifacts` 生成 SHA-256 固定的输入批次，再用 `mining.capability.issue@1` 指定该批次的 `batch_id`、`role`、`expected_sha256`、`scope` 和 `allowed_ops`。`str_work_copy` 支持 STR 查询及副本编辑，`block_model` 支持块 CSV 读取。能力令牌绑定当前服务、调用主体、工作区代数、作用域、允许操作和过期时间。操作账本只持久化计划摘要和会话名。服务重启后重新签发令牌，原操作仍可按已返回的操作 ID 查询。

下例把已签发的 STR 能力令牌绑定到 `work`，并计算选中线串的数量。将返回的令牌替换示例中的占位符，预演通过后将 `dry_run` 改为 `false` 并提供 `idempotency_key`。

```json
{
  "ir": {
    "schema": "surpac-mining-ir/v2.1",
    "dry_run": true,
    "capabilities": {"work": "<服务签发的令牌>"},
    "budgets": {"max_native_calls": 1, "max_return_bytes": 2048, "per_call_timeout_sec": 5, "max_wall_sec": 10},
    "steps": [
      {"call": "str.query_segments@1", "args": {"target": {"capability": "work"}}, "as": "segments"},
      {"for_each": "segments", "as": "s", "order_by": ["string_id", "segment_index"], "max_items": 1000,
       "steps": [{"aggregate": "segments_seen", "reducer": "count"}]}
    ]
  }
}
```

- `for_each` 迭代 `str.query_segments@1` 产生的冻结线串身份。排序键必须包含 `string_id` 和 `segment_index`，每个循环最多 10,000 项。超出选择上限时整次报错。分支变量及循环变量按作用域读取，字段引用写成 `{"ref":"s.point_count"}`。
- `when` 使用 `TRUE`、`FALSE`、`UNKNOWN`，也可使用 `eq`、`ne`、`lt`、`le`、`gt`、`ge`、`all`、`any` 和 `not` 表达式。`on_unknown: "skip"` 跳过两个分支，`"abort"` 终止本次执行。`emit_metric` 只在分支内接收已实际修改的线串对象引用。`aggregate` 支持 `count`、`min`、`max`、`sum`、`mean` 和 `distinct_count`，归约器跳过 `null`。
- `str.segment.set_desc@1` 使用 `segment`、`field`（1–100）和 `value` 设置当前线串段的描述。`str.insert_midpoint@1` 使用同一线串身份和从零开始的 `edge_index`，按相邻两点计算新点。新点的属性留空。编辑以同一操作下的新 ASCII STR 副本交付，发布前核对全部 XYZ、点位顺序和 D 字段。
- `block.filter_scan@1` 接收块模型能力、可选包围盒 `bounds` 和单个字段比较 `where`，例如 `{"field":"rock","op":"eq","value":"ore"}`。结果提供 `count`、`batches` 供增量归约。
- 管理端可用 `AgentMCP.phase2.provision_scl` 注册文档固定的单个 SCL 调用。`native.scl_step@1` 只接受这个能力，在原会话及代数核对后提交和轮询原命令回执。出现超时或未知结果时按原操作和命令身份核对。

`dry_run` 会检查全部分支的类型、能力、效果和预算，返回确定性的静态计划。`max_return_bytes` 约束 IR 摘要，外层 MCP/操作账本回执按原契约交付。默认编辑后端读写 ASCII STR，原生 SCL 通过已有所有权与回执检查执行。

## 表单与 2020 缺陷

`FormCompiler.scan()` 对安装目录的 `.tcl` 文件逐个编译。`forms.compile@1` 读取指定 `Forms/name.tcl` 的声明行号、依赖 AST、回调摘要、源文件及复合 SHA-256，传入 `form_id` 和 `values` 可校验字面字段。扫描阶段不执行 Tcl。含多个声明的文件以能力最保守的声明作为该文件的分层结果。

`DISCOVERABLE` 表示已发现文件或声明。`VALIDATABLE` 表示可按可解析的字面契约校验输入。`UNATTENDED_SUBMITTABLE` 还须有与表单 ID 和复合 SHA-256 一致的唯一命令关联，依赖可求值，且回调效果已解决。安装端在 `Phase2Configuration.form_associations` 中传入已核验的关联，字面文件名与标签不能充当命令证据。自动提交仍依赖原有命令路径的工作区和文件校验。`forms.observation@1` 按复合 SHA-256 读取项目进程中的观测缓存。

`data/vendor_errata_2020.json` 记录 10 个缺陷条目，其中 Whittle 往返条目有两个触发规则。`surpac_describe_operation` 公开适用规则，核心操作在将 `BLOCK` 级调用交给原生后端前返回原因和替代路径。产品发布清单应包含该 JSON 和所有新增模块。

## 只读侧车与热池

- `BlockModelReader.open` 支持 `native_export_csv`、`mdl_binary_probe` 和精确 SHA-256 指纹匹配的 `dotnet_bridge_contract` 适配器。CSV 行保持原始顺序，包围盒按世界坐标中的块中心筛选。`CsvLayout` 显式声明局部到世界坐标变换、属性类型、空值、默认值和四字符别名。范围内小数子块尺寸和部分比例原样处理。
- `block.probe@1` 可读 SHA-256 固定的 MDL 4.0 公共头。`parse_blockmodel_data_header` 读取从独立验证的内部流起点取得的 `0xE0` 字节，按登记的 `SignatureSize=21` 布局读取六个小端字段。逐块偏移未登记时，`mdl_binary_probe` 轨返回 `UNREGISTERED_MDL_RECORD_LAYOUT`，逐块处理走 Surpac 原生 CSV 导出或通过验证的受管读取器。
- `PointCloudReader` 批量解码未压缩 LAS 1.2/1.4 点记录。`pointcloud.scan@1` 可返回包围盒内点数，或通过 `metadata_only` 判断 COPC 和压缩状态。CRS 与水平、垂直单位各自携带来源。CMS 辅助函数接收已配对的实测点、设计点及朝外法向，正值为超挖，负值为欠挖。 [ASPRS LAS 1.4 规范](https://www.asprs.org/wp-content/uploads/2019/03/LAS_1_4_r14.pdf) · [COPC 1.0 规范](https://copc.io/)
- `sql.snapshot@1` 接受配置中的数据库别名、预置表模板及可选孔号范围。SQLite 通过 `mode=ro` 和事务读取，PostgreSQL 适配器在配置的只读连接上使用 `REPEATABLE READ` 及服务端游标。每次成功导出发布一份新 CSV，路径和 SHA-256 由操作回执返回。 [SQLite URI](https://www.sqlite.org/uri.html) · [SQLite 隔离](https://www.sqlite.org/isolation.html) · [PostgreSQL 事务模式](https://www.postgresql.org/docs/current/sql-set-transaction.html)
- `WarmPoolSupervisor` 由宿主注入私有进程启动器和 `GemcomSharedMemoryDSCheck` 探测函数。`prewarm` 在许可上限内启动空工作区，使用 `-nosplash` 和 `-noddraw` 选项，记录 `acquire_to_ready_ms`。只读租约可归还复用，写租约或预先标脏的租约在归还时销毁，未确认退出的子进程继续占用槽位。空闲超时后池可缩容到零。`pool.status@1` 仅查看配置的监督器。
