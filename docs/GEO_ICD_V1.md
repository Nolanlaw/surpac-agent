# Surpac to GIS exchange contract

`geo-icd/v1` binds a portable exchange package to its exact files and spatial reference. `geo-icd-receipt/v1` records what the consumer imported, saved, and reopened. A package may contain separately usable atomic units. The consumer processes every member of a selected unit together.

## Producer manifest

Publish UTF-8 JSON with these fields.

| Field | Contract |
| --- | --- |
| `schema` | `geo-icd/v1`. |
| `producer` | `mcp` is `surpac`. Include the Agent `version`, `execution_mode`, and `surpac_build`. A result from the offline portable test uses `OFFLINE_PORTABLE_SLICE_NOT_NATIVE_MDL_REOPEN` with `surpac_build: null`. |
| `spatial_reference` | Declare every spatial field listed below. |
| `atomic_units` | Nonempty list with unique `unit_id` values. |
| `missing_evidence` | Array naming missing source, density, CRS, geometry, or other relevant evidence. Use an empty array when there are no known gaps. |
| `consumer_receipt_required` | `status`, `transform_applied`, `imported_counts`, `max_position_error_m`, `dropped_or_renamed_fields`, and `reopened_sha256`. |

### Spatial reference

Use `E_N_Z_UP` axis order and `right_handed` handedness. Declare `horizontal_crs_wkt2` and `horizontal_crs_epsg` using sourced values or `null`. Set `vertical_datum` and `coord_epoch` to `null` when unknown. Supply both `xy_unit` and `z_unit` as `metre`, `foot`, or `unknown`. Include `dip_convention` as `negative_down`, `positive_down`, or `unknown`. Use `dxf_insunits` for the observed integer DXF header value and `null` when it is absent. Keep `coordinates_scaled_on_export` `false`.

`local_grid_transform` has `status` (`NONE`, `APPLIED`, or `UNKNOWN`), `parameters_ref`, and `evidence_sha256`. `APPLIED` requires a project-relative file containing the transform parameters and the SHA-256 of its exact bytes. When evidence is unavailable, use `null` for both evidence fields. A file header or familiar coordinate range alone cannot establish a project CRS or unit.

```json
{
  "horizontal_crs_wkt2": null,
  "horizontal_crs_epsg": null,
  "vertical_datum": null,
  "axis_order": "E_N_Z_UP",
  "handedness": "right_handed",
  "xy_unit": "metre",
  "z_unit": "metre",
  "coord_epoch": null,
  "local_grid_transform": {"status": "UNKNOWN", "parameters_ref": null, "evidence_sha256": null},
  "dip_convention": "negative_down",
  "dxf_insunits": null,
  "coordinates_scaled_on_export": false
}
```

This example supports coordinate-preserving local import. It has sufficient horizontal unit evidence for planar measurements and requires additional CRS and grid evidence for reprojection.

### Atomic units and file identity

An atomic unit contains `unit_id`, `kind`, `files`, `identity_crosswalk_ref`, and `geometry_checks`. Each file has a unique `role` within the unit, a normalized project-relative POSIX `path`, lowercase `sha256`, `bytes`, and `encoding`. Use explicit provenance for data units and the coordinate convention accompanying native exports.

| Kind | Contents |
| --- | --- |
| `dtm_str_pair` | DTM and its same-directory, same-stem STR. Retain filename links and include triangle evidence when available. |
| `block_model_table` | Portable block table with explicit volume/grade units and domain identity. Include density and tonnage only where supported. |
| `drillhole_package` | Collar, survey, assay, and other declared tables or sidecars using the same source hole identities. |
| `dxf_with_crosswalk` | DXF and a hashed identity crosswalk listed among the unit's files. |

Set `identity_crosswalk_ref` to `null` when unused. Otherwise it must name a hashed member of the same unit. `geometry_checks` contains `closed`, `self_intersections`, `non_manifold_vertices`, and `signed_volume_m3`. Use `null` for checks that were unavailable or inapplicable. For resource blocks with missing density, keep `tonnage` null and report the total and density-supported block counts and volumes used to calculate coverage.

## GIS consumer receipt

Read and verify the manifest and all listed bytes before import. Import with the recorded axis/unit mapping, persist the GIS result, close and reopen it, and compare reopened coordinates and identities with the source. Return the following fields.

| Field | Contract |
| --- | --- |
| `schema` | `geo-icd-receipt/v1`. |
| `manifest_sha256` | SHA-256 of the exact on-disk producer manifest that was consumed. |
| `consumer` | Object with the consumer `name` and `version`. |
| `status` | `accepted` or `rejected`. |
| `transform_applied` | `IDENTITY` for preserved coordinates, otherwise the recorded transform identifier or description. |
| `transform_evidence` | For reprojection, a `path` and `sha256` pinning the evidence that records the source/target CRS and the applied transform. |
| `imported_counts` | Observed nonnegative integer counts by named data unit or feature class. |
| `max_position_error_m` | Measured nonnegative error after comparing reopened positions in a common frame. A rejected receipt may use `null`. |
| `dropped_or_renamed_fields` | Names and mappings for omitted or renamed fields. An empty list records no changes. |
| `reopened_sha256` | SHA-256 of each reopened result, keyed by `unit_id/role`. Re-encoding the same coordinates may change a file's bytes. |
| `rejection_reasons` | Empty on acceptance. For rejection, include at least one reason. |

Call `surpac_audit_deliver` with `action="validate_receipt"`, `manifest_path`, `manifest_sha256`, and `receipt`. Set `needs_measurement` for unit-dependent use and `needs_reprojection` for a coordinate transform. Reprojection requires a declared horizontal CRS and SHA-bound transform evidence. Provide `reopened_files` as a mapping of `unit_id/role` to project-relative paths to have the Agent independently rehash the consumer's reported output bytes. A rejected validation returns `status="rejected"` and a diagnostic, for example `SURPAC_E422_SPATIAL_REFERENCE_REQUIRED`, `SURPAC_E422_TRANSFORM_REQUIRED`, or `SURPAC_E412_ARTIFACT_SHA_MISMATCH`.

## Surpac MCP entry points

With `core`, call `surpac_audit_deliver` with `action="export"`, `manifest_path` under `runs/`, `spatial_reference`, `atomic_units`, `missing_evidence`, and `execution_mode`. The response supplies the manifest, path, byte count, and SHA-256. Publishing the same document at the same path returns the existing bytes. Publishing different content requires a new path. The same validator can be used by a legacy reporting adapter that emits this exchange format.

`tools/agent_mcp.py` defaults to `core` over stdio. Select a static catalog with `--profile` or `SURPAC_TOOL_PROFILE`. `--transport streamable-http --host 127.0.0.1 --port 8000` serves the same catalog at `/mcp` and accepts HTTP origins for the local listener. Deployment catalogs follow the MCP 2026-07-28 tool-list stability rules. Protocol negotiation uses the installed Python SDK. [MCP tool-list contract](https://modelcontextprotocol.io/specification/2026-07-28/server/tools)
