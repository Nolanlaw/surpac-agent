# SurpacBench v1.0

Deterministic verification, seed `20261126`.

| Group | Passed | Total | Wilson 95% |
| --- | ---: | ---: | --- |
| overall | 120 | 120 | 96.90%–100.00% |
| protocol | 30 | 30 | 88.65%–100.00% |
| engineering | 60 | 60 | 93.98%–100.00% |
| adversarial_recovery | 30 | 30 | 88.65%–100.00% |

## Root causes covered

| Group | Passed | Total | Wilson 95% |
| --- | ---: | ---: | --- |
| artifact_integrity | 2 | 2 | 34.24%–100.00% |
| atlas_handoff | 5 | 5 | 56.55%–100.00% |
| cancellation | 2 | 2 | 34.24%–100.00% |
| capability_binding | 5 | 5 | 56.55%–100.00% |
| catalog | 3 | 3 | 43.85%–100.00% |
| coordinate_convention | 3 | 3 | 43.85%–100.00% |
| discovery | 6 | 6 | 60.97%–100.00% |
| dump_capacity | 4 | 4 | 51.01%–100.00% |
| geostatistics | 8 | 8 | 67.56%–100.00% |
| mining_ir | 4 | 4 | 51.01%–100.00% |
| missing_density | 3 | 3 | 43.85%–100.00% |
| native_preflight | 3 | 3 | 43.85%–100.00% |
| network_geometry | 6 | 6 | 60.97%–100.00% |
| observation | 6 | 6 | 60.97%–100.00% |
| pit_geometry | 6 | 6 | 60.97%–100.00% |
| publication_io | 1 | 1 | 20.65%–100.00% |
| resource_value | 2 | 2 | 34.24%–100.00% |
| sidecar_streaming | 6 | 6 | 60.97%–100.00% |
| signed_provenance | 2 | 2 | 34.24%–100.00% |
| solid_topology | 15 | 15 | 79.61%–100.00% |
| stope_mass | 4 | 4 | 51.01%–100.00% |
| survey_adjustment | 5 | 5 | 56.55%–100.00% |
| transport_policy | 8 | 8 | 67.56%–100.00% |
| transport_recovery | 2 | 2 | 34.24%–100.00% |
| untrusted_input | 2 | 2 | 34.24%–100.00% |
| user_input | 7 | 7 | 64.57%–100.00% |

Zero failures in 30 adversarial cases. The one-sided 95% binomial failure bound is **9.5034%** under the binomial sampling assumptions.

## Catalog and observation bytes

- T1-001 Core catalog size and output schema contract — `core_bytes=21209`
- T1-002 Legacy tool name and input-schema SHA-256 — `legacy_bytes=171824`
- T1-003 Core versus legacy compact catalog ablation — `core_bytes=21209`, `legacy_bytes=171824`
- T1-025 Observation Diff one field — `full_bytes=1322`, `delta_bytes=232`
- T1-026 Observation Diff two fields — `full_bytes=1354`, `delta_bytes=377`
- T1-027 Observation Diff no change — `full_bytes=1321`, `delta_bytes=81`
- T1-028 Observation Diff reconnect — `full_bytes=1381`, `delta_bytes=1381`
- T1-029 Observation Diff future — `full_bytes=1321`, `delta_bytes=1321`
- T1-030 Observation Diff blocking module — `full_bytes=1365`, `delta_bytes=238`

All scores describe these synthetic fixtures and their independent checks. Production reliability requires a production sampling design.
