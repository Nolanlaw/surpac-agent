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
