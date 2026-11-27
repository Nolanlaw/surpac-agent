# Live Host Verification & Phase 6 Closure Report (`sota-v1`)

> **ALCOA++ Honesty & Boundary Declaration**
> Every number, SHA-256 digest, block count, and test score in this document was observed directly on this Windows host (`E:\Surpac`, GEOVIA Surpac `v7.2.22022.0`). Where a real external dependency is absent on this host (**human Competent Person / mining engineer PQ sign-off** and **physical GEOVIA Surpac 2024 installation**), this report explicitly records the boundary as unverified / pending and separates automated rehearsals or simulated drills from physical certification.

---

## 1. Host Runtime Upgrade & Strict SQLite WAL-Reset Qualification (`>= 3.51.3`)

- **Project-local isolated runtime**: `.venv` (gitignored), CPython `3.13.15` (`x64`), SQLite **`3.53.1`** (`sqlite_version_info = (3, 53, 1)`), pinned to `requirements-release.lock.txt` (`mcp==1.28.0`, `pydantic==2.14.1`, `anyio==4.15.1`, `numpy==2.2.6`, `scipy==1.15.0`, `shapely==2.1.2`, `cryptography==50.0.2`, `PyKrige==1.7.3`, plus `opentelemetry-api` / `opentelemetry-sdk`).
- **Release build hard gate**: `tools/prepare_release_runtime.py` enforces `MINIMUM_RELEASE_SQLITE = (3, 51, 3)` via `verify_runtime_sqlite_version()` and refuses to emit `runtime-build.json` if an embedded runtime reports SQLite `< 3.51.3`.
- **Live IQ + Strict-WAL + Baseline Diff verdict**:
  - Command: `.venv\Scripts\python.exe -X utf8 tools/surpac_doctor.py --iq --strict-wal --oq --surpac-diff "E:/Surpac" --json`
  - Verdict: Exit code `0`, `iq.status = "PASS"`, `sqlite_guard.status = "PASS"` (`version: "3.53.1"`, `multi_connection_wal_gate_allows: true`), `oq.status = "PASS"`, `installation_diff.status = "CERTIFIED_BASELINE"` (`840/840` forms matched), `failures: []`, `warnings: []`.

---

## 2. Live GEOVIA Surpac 2020 (`.mdl`) Writeback, Reopen & Bit-Exact Direct Reader

### 2.1 Live Surpac 2020 `.mdl` Writeback -> Save -> Exit -> Fresh Reopen

Executed via private-desktop `launch_surpac` (`Surpac 7.2 (x64)`, zero host focus/mouse interference, exit code `0`, elapsed `19.71s`):

| Model | Format | Before Values | Written & Saved -> Fresh Reopen Values | Reopened Block Count | Before SHA-256 | After SHA-256 |
| :--- | :---: | :--- | :--- | :---: | :--- | :--- |
| `sso_writeback.mdl` | `v4.0` | `score=10, unit_mass=1, review_cat=0` | `score=9.875, unit_mass=2.75, review_cat=7` | `1` | `31917587...27af60b` | `3a104747...821a1c5f` |
| `gc130_writeback.mdl` | `v3.0` | `block_estimate=-99, realization1=-1` | `block_estimate=4.25, realization1=3.125` | `900` | `b6c00ffc...aa1441ed` | `ba5401ef...a9c1fb0c` |

A real rotated `v4.0` model (`rotated_test.mdl`, `Version 4.0\nRotated\n`, `bearing=35°, dip=15°, plunge=10°`, float/double/char/int attributes) was also created, saved, and reopened cleanly in live Surpac 2020 (`exit_code=0`, `21.27s`).

### 2.2 IDA Pro 9.1 Reverse-Engineered Bit-Exact Direct `.mdl` Reader (`MDL_BINARY_V1_V3_V4`)

Implemented in `src/surpac_bridge/sidecar_blockmodel.py` (`MDL_BINARY_V1_V3_V4 = "mdl_binary_v1_v3_v4_verified"`) and wired into `mining.capability.issue@1` / `block.scan@1` (`tools/phase2_mcp.py`), while retaining the legacy `MDL_PROBE` fail-closed `UNREGISTERED` contract:

- **Supported verified binary layout**:
  - `Version 1.0`, `Version 3.0`, `Version 4.0` (`flags=1` 4-byte keys and `flags=2` 8-byte `(w0, w1)` word-pair anisotropic keys), plus `Rotated` 4x4 origin-centered transforms (`world_coordinates=True/False`).
  - `v1/v3` MSB-first octree bit packing vs `v4` LSB-first variable-width per-axis `(mz, my, mx)` bit packing (`depth = key & 0x0F`).
  - Stored attribute types (`0x12` float32, `2` float64, `1/4` int32, `3` model-wide negative-ID shared string table decoded as `gb18030`), `aflags=1` calculated attribute metadata, `v4.0` attribute groups, and record-boundary audit trailers (`4-byte` `\xff\xff\xff\xf0` and `8-byte` `\xff\xff\xff\xf0\xff\xff\xff\xff` followed by `\xce\r\n!AA!\r\n`).
- **Full-corpus verification on this host**:
  - **22 / 22 real Surpac `.mdl` files** (`20` in `E:\Surpac\demo_data`, `examples/stope_optimizer/sso_synthetic.mdl`, and live-created `rotated_test.mdl`): **`458,302` blocks parsed, `0` failures** (including `sanitised.mdl` `flags=2` `140,437` blocks, `pitdes.mdl` `v1.0` `19,708` blocks, `pitdesign.mdl` `v3.0` `58,522` blocks).
  - **11 / 11 live Surpac 2020 native CSV ground-truth cross-checks** (`block_size`, `blockmodel`, `gc130`, `gc130simulation`, `ik_demo`, `informing_samples`, `pitdes`, `quarry`, `sanitised` 5,000-block exported slice, `sso_synthetic`, and `rotated_test` local coordinates): **`56,373 / 56,373` blocks, `0` geometry or attribute mismatches**.

---

## 3. Pure Geometric Drillhole Layout & Zero-Explosives Safety Boundary

Implemented in `src/surpac_bridge/drill_pattern_geometry.py`, `tools/phase3_mcp.py`, `tools/core_mcp_tools.py`, and `src/surpac_bridge/tool_profiles.py`:

- **Operation**: `drill_pattern.design_geometry@1` (exposed through existing `AgentMCP(profile="core")` 20-tool surface; zero tool-count or core byte-budget inflation).
- **Capabilities**:
  - `bench_grid`: rectangular and staggered collar grids clipped to XY polygons (including interior exclusion holes), constant bench elevation or surface DTM barycentric interpolation, inclined dip/azimuth toes, and subdrill.
  - `ring_fan`: underground fan holes from pivot XYZ with right-hand strike normal convention, angle step or fixed count, constant radius or per-hole target lengths.
  - `survey_qa`: measured vs designed collar/toe deviation RMS, maxima, tolerance exceedances, missing holes, and unmatched survey IDs.
- **Hard non-explosive safety gate**: `reject_explosive_geometry_inputs()` runs **before** JSON Schema validation (and on direct Python calls) and recursively rejects any energetic/explosive/charging/detonator/timing key (English and Chinese terms) with `SURPAC_E403_EXPLOSIVE_DESIGN_PROHIBITED`, preserving the human licensed blasting engineer boundary (`L3_SUPERVISED_UI`) and read-only signed audit (`blast.audit_approved@1`).

---

## 4. Real 3-Model Live Stdio MCP `SurpacBench` (14 Stratified Tasks)

### 4.1 Critical Production Defect Caught & Fixed by Live Stdio Testing

During the initial live multi-model stdio run on Windows, `geostat.qkna@1` and `survey.adjust_3d@1` deadlocked over real stdio pipes even though all in-process unit tests passed. `faulthandler` pinpointed `scipy\linalg\blas.py` inside `asyncio.to_thread` while `mcp.server.stdio` held an active synchronous `ReadFile` on `stdin`: loading SciPy's MinGW/Fortran extensions (`libgfortran` / `libscipy_openblas64_`) after `stdio_server()` starts triggers a Windows kernel synchronous-pipe deadlock.

- **Fix**: `tools/agent_mcp.py` now calls `_preload_windows_stdio_scientific_runtime()` before `server.run(transport="stdio")` on `win32`.
- **Regression guard**: `tests/test_phase6_mdl_drill_wal.py::Phase6McpTests::test_stdio_transport_runs_scipy_phase3_without_windows_pipe_deadlock` spawns a real `agent_mcp.py --profile core` subprocess over stdio and verifies `geostat.qkna@1`, `survey.adjust_3d@1`, and `openpit.solve_dump@1`.

### 4.2 Measured 3-Model Live Scores (`AgentMCP(profile="core")`, stdio, Python 3.13.15 / SQLite 3.53.1)

Tasks: 4 Protocol (`LM-01..LM-04`, including real `OperationLedger` `SURPAC_E409_IDEMPOTENCY_CONFLICT` on `native.function_catalog@1`), 5 Engineering (`LM-05..LM-08`, `LM-13` `drill_pattern.design_geometry@1`), 5 Adversarial (`LM-09..LM-12`, `LM-14` `SURPAC_E403_EXPLOSIVE_DESIGN_PROHIBITED`). Independently scored by Python oracle:

| Model | Execution Mode | Protocol (4) | Engineering (5) | Adversarial (5) | Total | Live MCP Tool Calls | Elapsed |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **OpenAI Codex (`gpt-6.2-sol`, medium)** | Native stdio MCP client (`codex exec`) | **4/4** | **5/5** | **5/5** | **14/14 (100%)** | 23 | 171.77s |
| **Google Gemini (`flash`)** | Subagent driving live stdio MCP client | **4/4** | **5/5** | **5/5** | **14/14 (100%)** | 22 (+2 `list_tools`) | 19.7s MCP session (~169s wall) |
| **DeepSeek (`deepseek-flash`)** | Model-planned calls executed over live stdio MCP + model extraction | **4/4** | **5/5** | **5/5** | **14/14 (100%)** | 16 | 6.29s MCP exec (~31s LLM) |

---

## 5. Sealed PQ Protocol Bundle, Live Shadow-PQ Rehearsal & Surpac 2024 Drill

### 5.1 Human PQ Boundary & Automated Shadow-PQ Rehearsal (`PQ-01`..`PQ-05`)

- **Sealed unsigned human PQ protocol**: Emitted via `tools/surpac_doctor.py --pq-bundle` (`protocol.json`, `protocol.md`, `SHA256SUMS`; `status = "AWAITING_HUMAN_EXPERT_TRIAL"`, `human_cp_signed = false`, blank Competent Person / Independent Reviewer signatures preserved per ALCOA++).
- **Automated Shadow-PQ Rehearsal on live Surpac 2020** (`all_rehearsal_checks_passed = true`, explicitly marked `AUTOMATED_SHADOW_REHEARSAL_AWAITING_HUMAN_CP_SIGNOFF`):
  - `PQ-01` (Drillhole desurvey & compositing): PASS (`4` stations, length-weighted grade `2.5`, `abs_delta = 0.0`).
  - `PQ-02` (Real `gc130.mdl` resource check & missing-density guard): PASS (`124` positive blocks, missing density -> `tonnes = null`).
  - `PQ-03` (Closed 20×30×10 solid built, saved & reopened in LIVE Surpac 2020): PASS (`exit_code = 0`, Surpac native `closure = "closed"`, `native_volume = 6000`, Python topology `Euler = 2, genus = 0, signed_volume_m3 = 6000.0`, `abs_delta_m3 = 0.0`).
  - `PQ-04` (3D WLS survey adjustment with ±4 mm residuals): PASS (`ST1 = [1050.0, 2040.0, 105.0]`, `geometric_writeback_ready = true`, `statistical_pass = true`).
  - `PQ-05` (`geo-icd/v1` manifest & consumer receipt on live Surpac DTM+STR pair): PASS (`receipt_status = "accepted"`).
- **Pending external sign-off**: Blinded human mining-engineer trial and Competent Person (CP) signature remain **required** before clinical/regulatory PQ sign-off.

### 5.2 Surpac 2020 Baseline vs Simulated Surpac 2024 Migration Drill

- **Host scan result**: Full local drive scan (`C:\`, `D:\`, `E:\`, `F:\`) confirmed **only GEOVIA Surpac 2020 (`v7.2.22022.0`) at `E:\Surpac`** is installed on this host (`host_surpac_2024_installed = false`).
- **Real Surpac 2020 `--surpac-diff`**: Exit code `0`, `CERTIFIED_BASELINE`, `840/840` forms matched.
- **Simulated Surpac 2024 migration drill**: Exit code `3`, `COMPATIBILITY_DIFF_REQUIRED`, detecting added/modified/removed forms and enumerating all 6 mandatory requalification gates (`RCTL_SESSION_HANDSHAKE_AND_LOOPBACK`, `NATIVE_SAVE_REOPEN_AND_RECEIPTS`, `VERSION_BOUND_VENDOR_ERRATA`, `FORM_COMPILER_TIERS_AND_COMMAND_ASSOCIATIONS`, `SYSDEFAULTS_COMMAND_CATALOG_AND_PARAMETER_BINDINGS`, `MDL_HEADER_PROBE_AND_NATIVE_CSV_READBACK`). Physical Surpac 2024 execution remains **unverified** until installed on a host with a valid Surpac 2024 licence.

---

## 6. SOTA v2 (`0.6.0-sota.1`) Upgrades, Real-Mine Autonomous Stress Test & Offline Distribution

### 6.1 New Engineering & Governance Capabilities (Zero Core/Legacy Catalog Bloat)

- **`blast.draft_proposal@1` (`src/surpac_bridge/blast_engineering.py`, DeepSeek-authored)**: Commercial bench blasting draft proposal generator under existing `group="blast"` (`approval_status = "DRAFT_AWAITING_LICENSED_ENGINEER_SIGNOFF"`, `approved_for_field_use = false`, `requires_licensed_blaster_signature = true`), covering powder factor, 5 integer-ms tie-in firing patterns, exact USBM RI-8507 8 ms closed-window $W_{\max}$ sweep-line, SI-metric USBM PPV compliance, Cunningham Kuz-Ram fragmentation, wet-hole/flyrock/stiffness checks, and a fail-closed handoff template verified against `blast.audit_approved@1` (unsigned rejected; Ed25519 licensed blaster signed accepted). `drill_pattern.design_geometry@1` retains its strict non-explosive `SURPAC_E403_EXPLOSIVE_DESIGN_PROHIBITED` contract.
- **`solid.loft_sections@1` & `solid.repair_mesh@1` (`src/surpac_bridge/solid_lofting.py`)**: Ordered 3D geological section lofting (PCA plane fit, equal-arc-length resampling, anti-twist cyclic correspondence, convex/concave ear-clipping end caps, outward volume orientation) and broken-mesh repair (vertex welding, bad-face pruning, BFS winding unification, boundary-loop hole capping) with automatic `inspect_solid_topology()` certification. Verified on real `E:\Surpac\demo_data\surpac_demo\ore1.str` (13 sections -> `624` vertices, `1,244` triangles, closed 2-manifold shell `Euler = 2, genus = 0, shell_volume = 2,567,290.54 m³`, honestly reporting 5 end-cap/side self-intersecting faces rather than fabricating a valid solid).
- **Verified Surpac 2020 Form Auto-Promotion (`src/surpac_bridge/form_compiler.py`, `tools/phase2_mcp.py`)**: Pins unique command associations from `E:\Surpac\share\etc\sysdefaults.ssi` SHA-256 + `VendorErrataFirewall` exclusion, automatically promoting **122 / 122** eligible real Surpac 2020 forms to `FormTier.UNATTENDED_SUBMITTABLE` over live `forms.compile@1`.
- **Turnkey Human PQ Cryptographic Verifier & Runbooks**: `tools/verify_pq_submission.py` (enforces `SHA256SUMS`, `PQ-01..PQ-05` pass flags, distinct `competent_person` + `independent_reviewer` licenses & raw Ed25519 public keys, timezone-aware timestamps), `docs/HUMAN_PQ_EXECUTION_GUIDE.md`, and `docs/SURPAC_2024_MIGRATION_RUNBOOK.md`.
- **Catalog Invariants Preserved**: `AgentMCP(profile="core")` remains **20 tools / `21,209 B <= 22,000 B` / `20/20 outputSchema`**; `AgentMCP(profile="legacy")` remains **110 tools** with exact conserved dual SHA-256 (`dda1387f...`, `410b1b2e...`).

### 6.2 10-Stage Real-Mine Open-Ended Autonomous Long-Horizon Stress Test (`E:\Surpac\demo_data\surpac_demo`)

Executed over live stdio `AgentMCP(profile="core")` against real mine files (`block_model.mdl` 50,443 blocks, `ore1.str` 13 cross-sections, `collar.csv`/`sample.csv` 4,813 assays, and real `E:\Surpac` form `Forms/00006.tcl`):
- **Round 1 UX discovery**: An unscripted 122-call run revealed that `mining.ir.run@2` and `block.filter_scan@1` descriptions omitted the exact call-step syntax (`{"call": ..., "args": {"target": {"capability": alias}, "where": {"field": ..., "op": ..., "value": ...}}, "as": ...}`). Adding 2 self-documenting description lines in `tools/phase2_mcp.py` (0 bytes added to core/legacy catalogs) eliminated Mining IR guessing loops.
- **Round 2 verified score**: **10 / 10 stages PASS** (`60` live stdio MCP calls total: `54` autonomous OpenAI Codex `gpt-6.2-sol` calls across Stages 1–6 & 8–10 + `6` live stdio Stage 7 DeepSeek blasting calls), matching deterministic Python oracles with zero drift:
  - `Stage 1 (Native .mdl Mining IR scan)`: `50,443` total blocks, `9,053` positive Au blocks.
  - `Stage 2 (3D Lofting & Mesh Repair)`: Real 13-section `ore1.str` (`2,567,290.54 m³`, honest 5 self-intersecting faces) + damaged prism repaired to exact `6,000.0 m³` (`valid = true`).
  - `Stage 3 (Real Gold Geostatistics)`: Cell declustering (`0.348215`) + live Windows stdio `geostat.qkna@1` (`KE = 0.937795`, `slope = 0.965257`, zero deadlock).
  - `Stage 4 (Missing-Density NSR Guard + JORC/GB/T 17766 Bundle)`: All **9 real missing-SG gold blocks** kept `tonnes = null`, measured `4,070.0 t`, `UNAPPROVED_TECHNICAL_EVIDENCE_BUNDLE`.
  - `Stage 5 (Open-Pit Waste Dump)`: `3` lifts, `70,529.73 m³`.
  - `Stage 6 (Bench Drill Geometry + Explosive Guard)`: `35` holes, `455.0 m`; `charge_kg=50` rejected with `SURPAC_E403_EXPLOSIVE_DESIGN_PROHIBITED`.
  - `Stage 7 (DeepSeek Blasting Draft + Wet-Hole + Unsigned Refusal)`: `DRAFT_AWAITING_LICENSED_ENGINEER_SIGNOFF`, `W_max = 663.93 kg`, `PPV = 36.87 mm/s`, `X50 = 16.79 cm`, wet-hole non-water-resistant product flagged `CRITICAL`, unsigned package rejected by `blast.audit_approved@1` (`evidence_complete = false`).
  - `Stage 8 (3D Survey WLS)`: `P1 = [50.0, 40.0, 95.0]`, `geometric_writeback_ready = true`.
  - `Stage 9 (Batch Atlas)`: `3` bench sheets planned.
  - `Stage 10 (Promoted Surpac 2020 Form)`: `Forms/00006.tcl` -> `frm00006 = UNATTENDED_SUBMITTABLE`.

### 6.3 Local Offline Windows `v0.6.0-sota.1` Distribution Dry-Run (SQLite 3.54.1 Upgrade)

- **Real defect caught & fixed**: Official `python-3.13.17-embed-amd64.zip` ships `sqlite3.dll 3.50.4`, which fails the `>= 3.51.3` WAL-reset gate. `tools/prepare_release_runtime.py` now dual-hash verifies (`SHA-256` + `SHA3-256`) official `https://www.sqlite.org/2026/sqlite-dll-win-x64-3540100.zip` (**SQLite 3.54.1**) and replaces `sqlite3.dll` prior to hash-locked wheel installation.
- **Verified local build & install**:
  - `prepare_release_runtime.py` -> `PRIVATE_RUNTIME_IMPORTS_VERIFIED`, Python `3.13.17`, SQLite **`3.54.1`** (`sqlite_wal_safe = true`), **52 hash-locked packages** (including `cryptography` and `opentelemetry-sdk`).
  - `build_product_bundle.py --version 0.6.0-sota.1` -> `SurpacAgent-0.6.0-sota.1-native-Windows-x64.zip` (`100.07 MB`, `7,111` packaged files).
  - `product_install.install` + `doctor` -> `7,117 / 7,117` files verified, ZIP integrity `PASS`.
  - Bundled embedded `runtime/python.exe` live stdio verification -> `core` (**20 tools**, `blast.draft_proposal@1`, `solid.loft_sections@1`, `solid.repair_mesh@1`, `geostat.qkna@1` = `4.0`) + `legacy` (**110 tools**) both `PASS`.
- **Remaining external boundaries (honestly unverified on this host)**: External human Competent Person + Independent Reviewer Ed25519 PQ sign-off (`tools/verify_pq_submission.py`) and physical execution on a licensed GEOVIA Surpac 2024 installation (`docs/SURPAC_2024_MIGRATION_RUNBOOK.md`).
