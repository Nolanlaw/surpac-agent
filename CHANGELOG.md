## 0.6.0-sota.1 (SOTA v2) — blasting draft engineering, 3D lofting/repair, 122-form promotion & SQLite 3.54.1 offline distribution

- **Blasting Engineering Draft (`blast.draft_proposal@1`)**: Added DeepSeek-authored commercial bench blasting proposal module (`src/surpac_bridge/blast_engineering.py`) under the existing 20-tool `core` surface (`group="blast"`), covering powder factor, 5 integer-ms tie-in firing patterns, exact USBM RI-8507 8 ms closed-window $W_{\max}$ sweep-line, SI-metric USBM PPV compliance, Cunningham Kuz-Ram fragmentation, flyrock/stiffness/wet-hole red lines, and an explicitly unapproved `DRAFT_AWAITING_LICENSED_ENGINEER_SIGNOFF` handoff template compatible with `blast.audit_approved@1` (while keeping `drill_pattern.design_geometry@1`'s pure-geometry `SURPAC_E403_EXPLOSIVE_DESIGN_PROHIBITED` contract intact).
- **3D Geological Section Lofting & Mesh Repair (`solid.loft_sections@1`, `solid.repair_mesh@1`)**: Added `src/surpac_bridge/solid_lofting.py` with PCA plane fitting, equal-arc-length resampling, anti-twist cyclic correspondence, convex/concave ear-clipping caps, outward volume orientation, vertex welding, dual-graph BFS winding unification, hole capping, and automatic `inspect_solid_topology()` certification.
- **Verified Surpac 2020 Form Auto-Promotion**: Added `discover_verified_form_associations()` in `src/surpac_bridge/form_compiler.py` + lazy SHA-pinned caching in `tools/phase2_mcp.py`, automatically promoting **122 real Surpac 2020 pure-declarative forms** to `FormTier.UNATTENDED_SUBMITTABLE` over `forms.compile@1` while excluding multi-command, errata-quarantined, and blasting/energetic forms.
- **Turnkey Human CP PQ Verifier & Migration Runbooks**: Added `tools/verify_pq_submission.py` (cryptographic 2-signer Ed25519 Competent Person + Independent Reviewer fail-closed verifier), `docs/HUMAN_PQ_EXECUTION_GUIDE.md`, and `docs/SURPAC_2024_MIGRATION_RUNBOOK.md`.
- **Mining IR v2.1 Self-Documenting UX & Real-Mine Stress Test**: Enhanced `mining.ir.run@2` and `block.filter_scan@1` descriptions in `tools/phase2_mcp.py` (zero core/legacy catalog bytes added), reducing unscripted autonomous errors by 90% and passing **10/10 real-mine stages** across 60 live stdio MCP calls on `E:\Surpac\demo_data\surpac_demo` (`50,443`-block `block_model.mdl`, 9 real missing-SG blocks, 13 `ore1.str` cross-sections, live Surpac 2020 promoted form `frm00006`).
- **Hash-Locked Offline Windows Runtime (`v0.6.0-sota.1`)**: Locked all **52** official PyPI wheels (including OpenTelemetry SDK) in `requirements-release.lock.txt`, upgraded `tools/prepare_release_runtime.py` to dual-hash (`SHA-256` + `SHA3-256`) overlay official **SQLite 3.54.1** Win64 DLL over Python 3.13.17's bundled `3.50.4` (`sqlite_wal_safe = true`), verified local offline build/install/embedded-stdio (`core` 20 tools + `legacy` 110 tools + `geostat.qkna@1`), and upgraded `.github/workflows/distribution.yml` for `v0.6.0-sota.1`.

## SOTA v1 (Phases 0–6) — architecture hardening, verifiable mining engine & live qualification

- **Phase 0–1 (Core Architecture & Commit Boundary)**: Hardened atomic commit boundary, handle-aware native locks, stateless 20-tool `AgentMCP(profile="core")` (`21,209 B`, `20/20 outputSchema`, stdio + loopback Streamable HTTP with strict Origin check), durable `OperationLedger` (`SURPAC_E409_IDEMPOTENCY_CONFLICT`), session digital twin, and 110-tool `legacy` backward compatibility.
- **Phase 2 (Mining IR, Form Compiler & Sidecars)**: Added `surpac-mining-ir/v2.1` with capability tokens, 840-form three-tier static compiler, 10-entry `VendorErrataFirewall`, warm process pool, read-only SQL/LAS/COPC sidecars, and IDA Pro 9.1 reverse-engineered bit-exact `.mdl` (`v1.0`/`v3.0`/`v4.0`, `flags=1/2`, rotated) streaming reader (`MDL_BINARY_V1_V3_V4`, verified on 22/22 real `.mdl` files / 458,302 blocks and 56,373 live Surpac 2020 native CSV blocks with 0 mismatches).
- **Phase 3 & 6 (Mining Golden Paths & Pure Drill Geometry)**: Delivered 20 versioned offline engineering contracts including cell declustering, signed-multiplier QKNA, multi-domain estimation, 4-curve swath validation, GSLIB dialect contracts, multi-metal NSR with null-density guard, closed-shell topology/genus, 3D WLS survey adjustment, signed blast package audit (`blast.audit_approved@1`), and pure geometric drillhole layout (`drill_pattern.design_geometry@1`) with fail-closed `SURPAC_E403_EXPLOSIVE_DESIGN_PROHIBITED`.
- **Phase 4–6 (Formal Verification, Live Multi-Model Bench & GMP Qualification)**: Added 412k-state TLA+ commit-protocol verification, 6 metamorphic relations, 120-case `SurpacBench v1`, OpenTelemetry 6-phase tracing, `tools/surpac_doctor.py` (`--iq --strict-wal --oq --pq-bundle --surpac-diff`), SQLite `>= 3.51.3` release gate, Windows stdio SciPy pipe-deadlock preload fix, and 14/14 live stdio MCP verification across Codex, Gemini, and DeepSeek (`946/946` tests pass). See [docs/LIVE_VERIFICATION_REPORT.md](docs/LIVE_VERIFICATION_REPORT.md).

## 0.5.0 candidate.7 — native workflow completion

## 0.5.0-candidate.7-r1

- 打包修订：Git检出时保留交换样例的原始字节，避免Windows换行转换破坏SHA绑定。插件build仍为candidate.7，原生实现与已验收任务不变。

- Execute native stope optimization, validate closed output meshes and actual pillar clearance; validate project references before submission.
- Verify pit pushback and Whittle export/import/save/reopen against independent geometry and block checks.
- Preserve review status, missing QAQC and explicitly sourced operational observations.
- Produce compact DXF/STL group identities; detect native import winding changes and reconstruct an exact triangle identity crosswalk.
- Discover composite installed forms, honour source-proven conditional file fields, and expose segment winding.
- Fix mixed point/polyline ordering and ordinary-command lease recovery.
- Pass 709 scientific/product and 78 Tcl tests, with no failures or skips.

## 0.5.0 candidate.6 — native parameter files

- Load and save Dynamic Shells DSMP/DSEP through observed native controls. Fresh-process resaves match both original files byte for byte.
- Add directed activation for legacy Telerik backstage commands and observed responses for native file dialogs, without host input.
- Preserve source filenames and literal text; normalize separators only inside identified Windows filename fields.
- Validate the two parameter XML formats before staging; preserve exact UTF-16 bytes.
- Pass 612 scientific/product tests and 78 Tcl tests, with no failures or skips.

## 0.5.0 candidate.5 — native applications and professional outputs

- Discover source-declared modern application parameters and dispatch bounded scalar/vector data through the native SclFunction route.
- Parse literal legacy record rows and reconcile source-pinned named rows with actual table columns.
- Operate verified owned WPF modules with UI Automation; fix missing Windows directory variables only in child environments.
- Verify Dynamic Shells estimation, native DTM/STR save and complete vertex readback; preserve open-mesh boundaries.
- Generate and reopen native drillhole logs and section/plan-strip plots; keep DWF display in the owned process and restore its setting.
- Prepare exact lower/upper surface envelopes with Shapely/GEOS, then import and verify native meshes.
- Add optional GNU Gama2.31 survey calculation with explicit EN/Z units and uncertainty evidence; verify code-group native import, saved files and database row updates. Preserve native solver failures and real output rounding.
- Complete native drillhole database creation, fault/cavity geometry and underground ring results.
- Retain validated earlier desktop workflows and original files; no host physical input or global configuration changes.

## 0.5.0 candidate.4 — native workflow composition

- 原生段选择增加明确的窗口坐标用法；真实菜单重编号、保存和重开核验通过。
- 根据已安装官方DAE教程支持局部方位属性，并兼容表单级动作声明；64块动态普通克里金和独立品位、方差核对通过。

- Return directly usable forward-slash native paths; find exact installed command examples without a special query prefix.
- Confirm private Java component focus before text entry so linked native file fields commit correctly.
- Discover named forms and exact help-linked commands; preserve native checkbox machine values, nullable choices, ranges and repeating tables.
- Separate native snap-mode and digitise events so supplied three-dimensional coordinates retain their Z value.
- Preserve an empty first description when writing STR files.
- Restore D1–D100 from an exact source object after CAD roundtrips, with ordered identity and coordinate checks before preview/apply.
- Inspect DXF units and declare sourced units in a new ASCII DXF2000+ copy without scaling coordinates. Keep the raw export unchanged.
- Support selected compound data dependencies, including copied local Access ACCDB databases and DSPC caches.
- Observe actual vendor ServiceController modal dialogs on the owned private desktop; require fresh layout and process identity for actions.
- Exercise roads, block maths/reblocking/subblocks, swath, grade-volume reports, blast grids, polygon booleans and end-area volumes in real Surpac. Record the Dynamic Shells runtime failure and end-area endpoint case explicitly.

## 0.5.0 candidate.3 — window vision and report readback

- Reduce in-place updates to changed-file rollback backups; preserve unchanged running Python files and remove partial new files on rollback.
- Verify generic SCL editing, saved-file reopen and all point attributes from the original Codex desktop chat.

- Read an owned private Surpac frame or dialog as an actual PNG through PrintWindow, without capturing the host desktop or activating a window.
- Read hash-bound native text reports directly through MCP, with explicit UTF-8, legacy Chinese and UTF-16 encoding and character pagination.
- Exercise native experimental variograms, model creation, actual model-report controls, saving and file recall with normal Chinese startup settings.
- Keep raw semivariance units separate from Normalised model parameters; preserve native file-format differences during readback.
- Stage saved EVG/VGM files by hash, recall them in a fresh native session, return the actual model window, then exit the module before geometry save/reopen.
- Preserve process creation times as exact strings across the MCP image transport.
- Recover an interrupted read lock only after its owned native process generation has exited; preserve uncertain and write operations, with no replay.
- Explain deferred tool discovery and native module handoff to the Agent.
- Return the native STR Y/X/Z record convention explicitly; use named XYZ for reports and preserve source-dependent units.

## 0.5.0 candidate.2 — legacy forms and native statistics

- Encode declared legacy GUIDO checkboxes as Y/N; leave ordinary numeric fields unchanged.
- Accept exact table layouts from the installed form or its pinned official recording.
- Return an explicit window choice when several Surpac frames are open.
- Include unfamiliar native output formats in the owned work-directory inventory.
- Verify native experimental variogram calculations and a changed-data/save/recall/resave round trip, with independent numeric and byte checks.
- Verify an Agent-driven CREATE DTM task against saved native topology, vertex attributes and independent areas.

## 0.5.0 candidate.1 — compose native operations

- Add `surpac_scl_call`: documented, source-bound object API programs with per-program refs, expected identities and partial error receipts.
- Drive native point edits, 3D point dragging, triangle selection/deletion and window operations using coordinate tables; keep the host cursor free.
- Search installed Tcl tutorial examples without executing them. Report malformed examples while keeping intact results usable.
- Stage local Access DDB/MDB copies with explicit source encoding and relocated copied headers.
- Extend native estimation to three-angle anisotropy and nested spherical structures. Record equal-distance informing ambiguity in independent validation.
- Add semantic standard Win32 modal controls and inventory native model/database/report outputs.
- Preserve existing sources, scientific unknowns and previous accepted evidence. The connected chat reports its own loaded build.
## 0.4.10 — native view editing

- Address vertices in an object-bound native orthographic capture; retain overlapping depth candidates.
- Preview a point move or Segment translation from an image destination with explicit axis/plane constraints.
- Preserve locked coordinates, D1–D100 and closing vertices; use the existing native apply/save/reopen flow.
- Keep original files and layers and reject stale geometry or changed capture bytes.
- Report generic geometry tolerances in project units and expose native export rounding separately from exact coordinate preservation.
- Natural-language Gemini MCP composition and independent saved-file checks passed; 342 source tests passed.
- Native Surpac2020 point edit, export and actual saved-file reopen verified without physical input.

# 更新记录

## 0.4.9

- 可以把指定的 DTM 和同名 STR 一起复制到工作区，保留文件名及原件，并查询工作区文件的 SHA256；Agent 无需借助终端取得模型指纹。
- 原生重开 DTM 后，可按三维射线查询三角面，也可将正交视图截图中的位置转换为射线并查找交点。结果绑定实际截图和三角网快照，标明截断、并列交点以及原生 ID 的含义。
- 视图射线查询不修改 Surpac 的图形选择；图层遮挡、裁剪、之后的编辑及专业地质解释需要另行检查。
- 像素射线的距离以包围盒前的射线起点为基准；回执明确标识，避免误称为相机距离。
- 对同一笛卡尔坐标系的两个 XYZ 坐标提供确定性的三维距离计算；返回项目坐标单位，不猜测米制和坐标轴的地理方向。
- 测量报告直接由计算结果生成 Markdown、JSON 和回执，保存后实际读回。核验时用原始输入指纹重新计算，修改单位、距离或方位后，即使同时改写旁边的校验值也不能通过。

## 0.4.8-private.1

首次整理为私有 GitHub 交付：保留 0.4.8 原生 MCP 能力和独立安装包，移除历史课程适配器中与本机有关的固定来源路径。原始来源未知时保持未知，并单独记录项目内副本位置。

安装与打包过程对 Windows 临时目录共享冲突作短时重试；目标目录已被其他进程创建或错误持续时，保留错误并停止。

0.4.8 的原生剖面流程支持准备孔号、已有化验／岩性柱和区间来源表，生成 DWF、PNG 与 STR，再由新进程召回并核对。原生函数支持表格参数、重复表单和后续表单接续。
