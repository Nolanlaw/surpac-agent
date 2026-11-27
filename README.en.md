<div align="center">

# Surpac Agent

**Verifiable Industrial Mining & Geological Engineering MCP Platform for GEOVIA Surpac 2020**

*Connect drillhole QA/QC, bit-exact `.mdl` block models, advanced geostatistics, 3D section lofting & mesh repair, draft bench blasting engineering, and host-mouse-free native Surpac operations directly to your AI Agent — with formal commit safety and licensed sign-off gates.*

[![Release](https://img.shields.io/badge/release-v0.6.0--sota.1-2563eb?style=flat-square)](https://github.com/Nolanlaw/surpac-agent/releases/tag/v0.6.0-sota.1)
[![Tests](https://img.shields.io/badge/tests-975%2F975%20passing-16a34a?style=flat-square)](docs/LIVE_VERIFICATION_REPORT.md)
[![MCP Core](https://img.shields.io/badge/MCP%20core-20%20tools%20%C2%B7%2021.2%20KB-7c3aed?style=flat-square)](docs/ARCHITECTURE_AND_SECURITY_WHITEPAPER.md)
[![SQLite](https://img.shields.io/badge/SQLite-3.54.1%20WAL--safe-0891b2?style=flat-square)](tools/prepare_release_runtime.py)
[![Platform](https://img.shields.io/badge/Surpac-2020%20x64%20Windows-475569?style=flat-square)](docs/SURPAC_2024_MIGRATION_RUNBOOK.md)
[![License](https://img.shields.io/badge/license-All%20Rights%20Reserved%20(Private)-b45309?style=flat-square)](LICENSE)

[Windows Offline Bundle (`v0.6.0-sota.1`)](https://github.com/Nolanlaw/surpac-agent/releases/tag/v0.6.0-sota.1) · [3-Step Quickstart](#quickstart-3-steps) · [Live Verification Report](docs/LIVE_VERIFICATION_REPORT.md) · [Human CP PQ Guide](docs/HUMAN_PQ_EXECUTION_GUIDE.md) · [Surpac 2024 Migration Runbook](docs/SURPAC_2024_MIGRATION_RUNBOOK.md) · [简体中文](README.md)

</div>

---

## Why Surpac Agent?

Connecting heavy industrial desktop software to AI agents usually fails on four fronts: **bloated tool catalogs that exhaust context, slow/fragile exports, intrusive mouse hijacking, and missing regulatory sign-off boundaries**. Surpac Agent addresses all four from the ground up:

- **Ultra-Lean Stateless MCP Surface (`20 Tools · 21,209 B`)**
  Compliant with the stateless MCP `2026-07-28` `tools/list` specification. The default `core` profile exposes exactly **20 fixed tools** (`21,209 B` compact JSON, `20/20 outputSchema`) with on-demand discovery (`surpac_discover` → `surpac_describe_operation` → `surpac_operation_run` / `surpac_ir_run`), while `--profile legacy` preserves the exact **110-tool** catalog with conserved dual SHA-256 hashes. Supports both `stdio` and loopback Streamable HTTP with strict `Origin` checks.
- **Bit-Exact Binary Surpac `.mdl` Reader**
  Built-in `MDL_BINARY_V1_V3_V4` streaming reader supporting `v1.0` / `v3.0` / `v4.0`, `flags=1/2` octree keys, and rotated block models under capability-scoped `surpac-mining-ir/v2.1` scans. Verified across **22 / 22 real Surpac `.mdl` files (458,302 blocks)** with `0` failures and cross-checked block-by-block against live Surpac 2020 native CSV exports (**56,373 / 56,373 blocks, 0 mismatches**).
- **Independently Verifiable Mining Engine + Hard ALCOA++ Gates**
  Covers cell declustering, signed-multiplier QKNA, multi-domain estimation, 4-curve swath validation, GSLIB contracts, multi-metal NSR with **missing-density `tonnes = null` enforcement**, 3D section lofting & broken-mesh repair, 3D WLS survey adjustment, and an explicitly unapproved bench blasting draft generator (`blast.draft_proposal@1` → `DRAFT_AWAITING_LICENSED_ENGINEER_SIGNOFF`, USBM 8 ms $W_{\max}$ / PPV, Kuz-Ram, wet-hole `CRITICAL` gate, and Ed25519 `blast.audit_approved@1` closure). Commit semantics are formally checked with a **412k-state TLA+ model**.
- **Host-Mouse-Free Native Control & Self-Contained Offline Installer**
  Drives owned Surpac 2020 working copies via RCTL, SCL, Java/WPF semantic controls, and **122 auto-promoted pure-declarative native forms**, verifying every geometry edit through **save + native reopen** without touching the host mouse. The Windows x64 offline ZIP bundles official embedded Python `3.13.17`, dual-hash-verified official **SQLite `3.54.1`** (fixing the legacy WAL-reset corruption window), and **52 hash-locked PyPI dependencies** — zero global Python required.

---

## Architecture Overview

```mermaid
flowchart LR
    Client["MCP Client (Codex / Claude / Antigravity / DSH)"] -->|"stdio / Loopback HTTP"| Core["AgentMCP Core (20 Tools · 21.2 KB · Stateless)"]
    Core --> Ledger["Durable OperationLedger & Handle Locks (SQLite 3.54.1 WAL-Safe)"]
    Core --> Engine["Offline Verifiable Mining Engine (Phase 3 / SOTA v2)"]
    Core --> IR["Mining IR v2.1 & Sidecars (.mdl Reader / SQL / LAS / 122 Forms)"]
    Core --> Native["Native Surpac 2020 Bridge (RCTL / SCL / Java·WPF / PrintWindow)"]
    Engine --> Gates["ALCOA++ Gates (Null-Density Guard · Unapproved Drafts · Ed25519 Sign-Off)"]
    Native --> Reopen["Work-Copy Save & Native Reopen Verification"]
```

---

## Verified Benchmarks & Live Evidence

> Every metric below was directly observed on `GEOVIA Surpac 2020 (v7.2.22022.0 x64)`, the project's isolated runtime, and GitHub Actions. Full logs and reproduction commands are recorded in [LIVE_VERIFICATION_REPORT.md](docs/LIVE_VERIFICATION_REPORT.md).

| Verification Track | Observed Result | Evidence |
| :--- | :--- | :--- |
| **Full Automated Test Suite** | **975 / 975 PASS** (`0` failures, `0` errors, `0` skipped) | [GitHub Actions Tests](https://github.com/Nolanlaw/surpac-agent/actions/runs/45972762716) |
| **IQ / Strict-WAL / OQ / Baseline Diff** | **`CERTIFIED_BASELINE`** (`0` IQ warnings/failures, `0` OQ warnings, `840/840` forms matched) | `tools/surpac_doctor.py --iq --strict-wal --oq --surpac-diff` |
| **MCP Catalog & Compatibility Invariants** | `core`: **20 tools / `21,209 B` / 20 `outputSchema`**; `legacy`: **110 tools, conserved dual SHA-256** | [ARCHITECTURE_AND_SECURITY_WHITEPAPER.md](docs/ARCHITECTURE_AND_SECURITY_WHITEPAPER.md) |
| **Built-In `SurpacBench v1`** | **120 / 120 (100%)** (`30` protocol + `60` engineering + `30` adversarial recovery) | [SURPAC_BENCH_V1.md](docs/SURPAC_BENCH_V1.md) |
| **3-Model Live Stdio MCP Benchmark** | **Codex `14/14` · Gemini `14/14` · DeepSeek `14/14`** (100% oracle parity, zero Windows SciPy pipe deadlock) | [LIVE_VERIFICATION_REPORT.md](docs/LIVE_VERIFICATION_REPORT.md) |
| **10-Stage Real-Mine Autonomous Stress Test** | **10 / 10 PASS** (`60` live stdio calls across 50,443-block `block_model.mdl`, 9 real missing-SG blocks, 13 `ore1.str` sections, blasting draft & `frm00006`) | [LIVE_VERIFICATION_REPORT.md](docs/LIVE_VERIFICATION_REPORT.md) |
| **Binary `.mdl` Corpus Verification** | **22 / 22** real `.mdl` models (`458,302` blocks) clean; live CSV parity **`56,373 / 56,373` blocks, 0 mismatches** | [LIVE_VERIFICATION_REPORT.md](docs/LIVE_VERIFICATION_REPORT.md) |
| **Surpac 2020 Form Auto-Promotion** | **122 / 122** eligible pure-declarative forms promoted to `UNATTENDED_SUBMITTABLE` | [form_compiler.py](src/surpac_bridge/form_compiler.py) |
| **Offline Windows CI & Prerelease** | **52 hash-locked wheels + SQLite `3.54.1` + live `core` & `legacy` stdio checks green** | [Release `v0.6.0-sota.1`](https://github.com/Nolanlaw/surpac-agent/releases/tag/v0.6.0-sota.1) |

---

## Quickstart (3 Steps)

### Prerequisites
- Windows x64 (no global Python installation required)
- Licensed local **GEOVIA Surpac 2020** installation for native operations (offline engineering contracts also run standalone without Surpac)
- Any local stdio MCP client (Codex, Claude Desktop, Antigravity, DSH, etc.)

### Step 1: Download & Extract the Offline Bundle
Download `SurpacAgent-0.6.0-sota.1-native-Windows-x64.zip` from the private [Releases (`v0.6.0-sota.1`)](https://github.com/Nolanlaw/surpac-agent/releases/tag/v0.6.0-sota.1) page and extract it completely (do not use GitHub's source Code ZIP, which omits the private Python runtime).

### Step 2: Install into a Fresh Directory
Open PowerShell inside the extracted folder, pick a **new target directory**, and point to your local `surpac2.exe`:

```powershell
.\Install.ps1 --target 'D:\SurpacAgent' --surpac-executable 'E:\Surpac\x64\bin\surpac2.exe'
```

Verify the installed bundle integrity, embedded runtime imports, `surpac2.exe` binding, and Access driver:

```powershell
D:\SurpacAgent\runtime\python.exe -X utf8 D:\SurpacAgent\tools\product_install.py doctor --root 'D:\SurpacAgent' --json
```

### Step 3: Merge the Generated MCP Client Config
The installer emits ready-to-merge snippets (`codex.config.toml`, `mcp.json`, `dsh.cordis.patch.yml`). `tools/agent_mcp.py` defaults to the **20-tool `core` profile**; add `--profile legacy` only if an existing workflow requires the 110-tool catalog:

```json
{
  "mcpServers": {
    "surpac": {
      "command": "D:\\SurpacAgent\\runtime\\python.exe",
      "args": ["-X", "utf8", "-B", "D:\\SurpacAgent\\tools\\agent_mcp.py"]
    }
  }
}
```

<details>
<summary><b>💬 3 Real-World Mining Prompts to Try</b></summary>

1. **Real Block Model & Missing-Density Resource Audit**
   > Scan `block_model.mdl` in this working copy, count positive-gold blocks, isolate all blocks with missing SG, compute multi-metal NSR while keeping missing-density blocks at `tonnes = null`, and seal an unapproved `JORC_2012` + `GBT_17766_2020` evidence bundle.
2. **3D Geological Section Lofting & Mesh Repair**
   > Load the ordered closed sections from `ore1.str`, loft them into a 3D solid, inspect manifoldness, Euler characteristic, genus, and self-intersections, and repair any damaged/inverted mesh with before-and-after topology certificates.
3. **Bench Drill Pattern & Unapproved Blasting Draft Closure**
   > Design a 4 m × 4 m vertical bench drill pattern over the pit polygon, generate an explicitly unapproved `DRAFT_AWAITING_LICENSED_ENGINEER_SIGNOFF` blasting proposal (V-cut timing, USBM 8 ms $W_{\max}$ / PPV, Kuz-Ram fragmentation, wet-hole red line), and verify that `blast.audit_approved@1` rejects the unsigned template until signed by a licensed blasting engineer.

</details>

---

## Capabilities Matrix

| Mining Domain | Core Operations / Bridges | Engineering Safeguards |
| :--- | :--- | :--- |
| **Drillhole DB & QA/QC** | Collar/survey/assay QA/QC, minimum-curvature desurvey, compositing, read-only SQL snapshots (`sql.snapshot@1`) | Zero silent alteration of raw rows; gaps, overlaps & missing values preserved explicitly |
| **Geostatistics & Uncertainty** | `geostat.declustering@1`, `geostat.qkna@1`, `geostat.multi_domain_estimate@1`, `geostat.swath_4curve@1`, `geostat.gslib_plan@1`, NScore / IK / LMC / simulation summaries | Signed Lagrange multiplier & covariance checks; Windows stdio SciPy preload prevents pipe deadlocks |
| **Block Models & Resource Audit** | Binary `.mdl` reader (`block.probe@1` / `block.filter_scan@1`), `resource.compute_nsr@1`, `resource.audit_bundle@1` | Missing-density blocks strictly remain `tonnes = null`; outputs `UNAPPROVED_TECHNICAL_EVIDENCE_BUNDLE` for CP review |
| **3D Surfaces, Lofting & Solids** | `solid.loft_sections@1`, `solid.repair_mesh@1`, `solid.inspect_topology@1`, surface envelopes, native DTM/STR roundtrips | PCA plane fitting, anti-twist correspondence, convex/concave ear-clipping caps, full topology certification |
| **Open-Pit & Underground Mining** | `openpit.verify_design@1`, `openpit.solve_dump@1`, `underground.verify_network@1`, `underground.evaluate_stope_nsr@1`, Whittle & SSO roundtrips | Geotechnical slope/haul-road verification, stope NSR clipping & density-backed dilution/pillar accounting |
| **Drill Geometry & Blasting** | `drill_pattern.design_geometry@1`, `blast.draft_proposal@1`, `blast.audit_approved@1` | Pure-geometry op rejects energetic inputs (`SURPAC_E403_EXPLOSIVE_DESIGN_PROHIBITED`); drafts stay unapproved until licensed Ed25519 sign-off |
| **Survey, Plotting & Native Control** | `survey.adjust_3d@1`, `plotting.plan_batch_atlas@1`, `geo-icd/v1`, RCTL/SCL, `forms.compile@1` (122 promoted forms), `VendorErrataFirewall` | Separate geometric vs statistical survey criteria; full D1–D100 fidelity; private-window `PrintWindow` visual readback |

---

## ALCOA++ Safety, Scope & Honest Boundaries

1. **Execution Is Not Professional Sign-Off**: Resource bundles and blasting proposals are always emitted as explicitly unapproved drafts (`UNAPPROVED_TECHNICAL_EVIDENCE_BUNDLE` / `DRAFT_AWAITING_LICENSED_ENGINEER_SIGNOFF`). Final engineering approval belongs exclusively to qualified, licensed professionals (Competent Persons / QPs and licensed blasting engineers).
2. **Explicit Unverified External Boundaries**:
   - **External Human CP Blinded PQ Sign-Off**: Unsigned sealed PQ bundle generation (`surpac_doctor.py --pq-bundle`), execution guide ([HUMAN_PQ_EXECUTION_GUIDE.md](docs/HUMAN_PQ_EXECUTION_GUIDE.md)), and cryptographic 2-signer Ed25519 verifier ([verify_pq_submission.py](tools/verify_pq_submission.py)) are turnkey-ready, but formal external human CP + Independent Reviewer signing has not yet been executed.
   - **Physical GEOVIA Surpac 2024 Host Execution**: Verified on licensed Surpac 2020 (`v7.2.22022.0`); `--surpac-diff` and the 6-gate requalification runbook ([SURPAC_2024_MIGRATION_RUNBOOK.md](docs/SURPAC_2024_MIGRATION_RUNBOOK.md)) are ready for execution on a licensed Surpac 2024 host.
   - **Optional Physical-GUI Sandbox**: Omitted from the default native-interface bundle; routine SCL, Java, WPF, and offline engineering workflows never require physical mouse input. See [ISOLATED_EXECUTION.md](ISOLATED_EXECUTION.md) if interactive physical GUI control is needed.
3. **No Vendor Software or Mine Data Bundled**: Neither this repository nor its release archives contain Dassault Systèmes GEOVIA Surpac binaries, licenses, official vendor manuals, or proprietary mine datasets.

---

## Documentation Index

- **Getting Started**: [USER_GUIDE.md](USER_GUIDE.md) · [AGENT_OPERATION.md](AGENT_OPERATION.md) · [CHANGELOG.md](CHANGELOG.md)
- **Architecture & Contracts**: [ARCHITECTURE_AND_SECURITY_WHITEPAPER.md](docs/ARCHITECTURE_AND_SECURITY_WHITEPAPER.md) · [GEO_ICD_V1.md](docs/GEO_ICD_V1.md) · [SURPAC_PHASE2.md](docs/SURPAC_PHASE2.md) · [SURPAC_PHASE3.md](docs/SURPAC_PHASE3.md)
- **Native Control & Viewport**: [NATIVE_OPERATIONS.md](docs/NATIVE_OPERATIONS.md) · [NATIVE_WORKFLOWS.md](docs/NATIVE_WORKFLOWS.md) · [VIEWPORT_EDITING.md](docs/VIEWPORT_EDITING.md) · [SURVEY_ADJUSTMENT.md](docs/SURVEY_ADJUSTMENT.md)
- **Verification & Governance**: [LIVE_VERIFICATION_REPORT.md](docs/LIVE_VERIFICATION_REPORT.md) · [VALIDATION.md](docs/VALIDATION.md) · [SURPAC_BENCH_V1.md](docs/SURPAC_BENCH_V1.md) · [HUMAN_PQ_EXECUTION_GUIDE.md](docs/HUMAN_PQ_EXECUTION_GUIDE.md) · [SURPAC_2024_MIGRATION_RUNBOOK.md](docs/SURPAC_2024_MIGRATION_RUNBOOK.md)

---

## License & Third-Party Notices

- **License**: This repository is currently **private** and governed by a proprietary **All Rights Reserved (Internal and Authorized Evaluation Only)** license. See [LICENSE](LICENSE).
- **Third-Party Notices**: Bundled Python runtime/dependency license notices and independent Dassault Systèmes GEOVIA trademark attribution are documented in [NOTICE.md](NOTICE.md).
