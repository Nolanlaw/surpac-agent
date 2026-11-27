# GEOVIA Surpac 2024 迁移与强制再认证操作手册

> **ALCOA++ 现状声明**
> 本仓库当前仅在 **GEOVIA Surpac 2020 (`v7.2.22022.0`)** 实机上完成了全量基线认证（`CERTIFIED_BASELINE`，`840/840` 窗体一致）。在任何未通过本手册全部 6 项门禁的 Surpac 2022 / 2024 宿主机上，系统会主动返回 `COMPATIBILITY_DIFF_REQUIRED`（Exit Code `3`），**严禁绕过或静默宣称兼容**。

---

## 1. 一键基线差异探测

在已安装目标版本 Surpac（例如 `C:\Program Files\GEOVIA\Surpac\2024`）的 Windows x64 主机上运行：

```powershell
.\runtime\python.exe -X utf8 tools/surpac_doctor.py `
  --iq --strict-wal --oq `
  --surpac-diff "C:\Program Files\GEOVIA\Surpac\2024" `
  --json --output runs/surpac-2024-diff.json
```

### 退出码与处置判据

| Exit Code | 顶层 `status` | 含义与处置动作 |
| :---: | :--- | :--- |
| **`0`** | `CERTIFIED_BASELINE` | 目标安装与 [docs/surpac-baseline-2020.json](surpac-baseline-2020.json) 完全匹配且 IQ/OQ/SQLite WAL 全通过，可直接投入生产。 |
| **`3`** | `COMPATIBILITY_DIFF_REQUIRED` | 检测到版本、二进制、窗体或 `sysdefaults.ssi` 变更，**必须完成第 2 节全部 6 项强制再认证门禁**后，方可生成新的版本基线与勘误表。 |
| **`1`** | `FAIL` | 运行时依赖缺失、SQLite `< 3.51.3`（WAL-reset 风险）、源码清单缺失或 OQ 基准失败；先修复宿主机环境再进入迁移。 |

---

## 2. 六项强制再认证门禁（`requalification_required`）

当 `--surpac-diff` 返回 Exit Code `3` 时，JSON 报告中的 `surpac_diff.requalification_required` 会列出须逐项复核的门禁：

| 门禁 ID | 核验目标 | 实机执行方法 | 通过判据 |
| :--- | :--- | :--- | :--- |
| **`RCTL_SESSION_HANDSHAKE_AND_LOOPBACK`** | RCTL 私有桌面启动、环回监听与进程归属绑定 | 启动 `surpac_open_work_copy` 工作副本并执行 `surpac_get_session_state` | 仅监听 `127.0.0.1`、进程归属与创建时间匹配、不抢宿主鼠标焦点 |
| **`NATIVE_SAVE_REOPEN_AND_RECEIPTS`** | 原生线串、三角网与块模型保存 → 退出 → 新进程重开回读 | 在副本上运行写入、`BM SAVE AS` / `FILE SAVE`、关闭进程并在新会话重开核对字节与数值 | 新进程回读坐标、属性与体积与写入值零漂移，原件 SHA-256 保持不变 |
| **`VERSION_BOUND_VENDOR_ERRATA`** | 复测 [data/vendor_errata_2020.json](../data/vendor_errata_2020.json) 全部 10 项厂商勘误 | 对新版本逐条实测第 3 节 10 项已知缺陷，编制新版本 `data/vendor_errata_2024.json` | 每条规则均有新版本实测证据与保留/解除判定，不沿用未经核验的旧版规则 |
| **`FORM_COMPILER_TIERS_AND_COMMAND_ASSOCIATIONS`** | 表单编译器与 `UNATTENDED_SUBMITTABLE` 晋升核对 | 对目标 `share/resource/forms` 运行 `FormCompiler.scan()` 与 `discover_verified_form_associations()` | 审查新增/修改/移除 `.tcl` 表单清单，确认无未声明回调或动态窗体误晋升 |
| **`SYSDEFAULTS_COMMAND_CATALOG_AND_PARAMETER_BINDINGS`** | `share/etc/sysdefaults.ssi`、`commands.mst` 与 `Alias.xml` 参数映射 | 调用 `native.function_catalog@1` 核对新旧命令与字段变更 | 关键高频命令的表单 ID、字段名及类型与新版本 `sysdefaults.ssi` 一致 |
| **`MDL_HEADER_PROBE_AND_NATIVE_CSV_READBACK`** | `.mdl` 二进制直读与 Surpac 原生 CSV 逐块比对 | 在目标 Surpac 2024 创建 v4（含 `flags=1`/`2` 与旋转模型）并导出原生 CSV，与 `BlockModelReader(..., MDL_BINARY_V1_V3_V4)` 比对 | 若新版本引入新版本魔数（如 `Version 5.0`），`BlockModelReader` 必须 fail-closed 拒斥直至逆向核验通过；既有 v1/v3/v4 须保持 0 误差 |

---

## 3. Surpac 2020 十项厂商勘误复核清单

迁移至 Surpac 2024 时，须对 [data/vendor_errata_2020.json](../data/vendor_errata_2020.json) 的全部 10 个条目逐一给出实测结论：

1. `SMOOTH_STRINGS_DESCRIPTIONS`（`SMOOTH STRINGS` 是否仍丢失 `D1–D100`）
2. `CONTOUR_SMOOTH_DESCRIPTIONS`（`CONTOUR SMOOTH` 是否仍覆盖整段描述）
3. `DTM_MATHS_LOWER_EXTENT`（`DTM MATHS` Lower 模式是否仍收缩重叠边界）
4. `WHITTLE_MODEL_ROUNDTRIP`（`BM SAVE MODEL` 覆写 `.mod` 与 Whittle 4 字符属性截断）
5. `W33_FLAT_END_AREA`（`W33` / `END AREA VOLUMES` 平端面面积丢失）
6. `SURVEY_NETWORK_DIVERGENCE`（`SURVEY NETWORK ADJUSTMENT` 闭合网发散）
7. `DIGITISER_PLANE_Z`（`DIGITISER` 活动平面覆写 Z 值）
8. `SCL_UPDATE_ROW_EMPTY_RETURN`（`SclUpdateRow` 成功提交返回空串）
9. `SCL_OPEN_DATABASE_REUSE`（`SclOpenDatabase` 复用已打开数据库）
10. `DXF_DEFAULT_INSUNITS`（`DXF` 默认 `INSUNITS` 与工程单位不一致）

---

## 4. 新基线封存流程

全部 6 项门禁通过并经技术负责人复核后：
1. 生成新基线清单 `docs/surpac-baseline-2024.json` 与 `data/vendor_errata_2024.json`；
2. 更新 `release_manifest.json` 并运行全量测试（`python -X utf8 -m unittest discover -s tests -q`）；
3. 重新运行 `surpac_doctor.py --iq --strict-wal --oq --surpac-diff <Surpac2024Dir>` 确认返回 `CERTIFIED_BASELINE`（0 告警 0 失败）。
