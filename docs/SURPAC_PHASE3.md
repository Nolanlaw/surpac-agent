# Surpac Phase 3 engineering calculations

Discover an exact operation with `surpac_discover`, read its input schema using
`surpac_describe_operation`, and call `surpac_operation_run` with `op_id`,
`arguments`, and `idempotency_key`. Results are returned in `result`. The
calculations and plans run offline. They use generation zero and create no
native operation ledger entry. To publish an atlas manifest, use the existing
`surpac_audit_deliver` tool.

| Profile | Phase 3 groups | Operation count |
| --- | --- | ---: |
| `core`, `full` | All groups | 19 |
| `resource` | `geostat`, `resource`, `solid` | 12 |
| `mining` | `geostat`, `resource`, `openpit`, `underground`, `blast`, `solid`, `plotting` | 18 |
| `survey` | `survey`, `plotting`, `solid` | 3 |

## Geostatistics and resource review

- `geostat.declustering@1` assigns equal weight to occupied cells at each
  offset and averages sample shares across offsets. The default scan tests
  eight origins offset by zero or half a cell along each axis. Choose
  `selection=maximum` when the densely sampled areas are expected to be
  low-grade. The default selects the minimum mean. Ties select the smallest
  cell volume, then the dimensions in XYZ order.
- `geostat.qkna@1` supports point samples and composite line supports. Define
  a composite by its midpoint `xyz`, total displacement `support.vector_m`,
  and number of equally spaced midpoint quadrature points. Covariance is
  averaged over every pair of points for the sample and block supports. A
  nugget contributes at coincident points. A block uses its exact grid
  dimensions and is axis-aligned. Variogram ranges are ordered major,
  semi-major, minor. Rotation follows the Surpac bearing, plunge, dip
  convention in `geostat.py`. Exponential and Gaussian use practical 95%
  ranges. The search ellipsoid can specify its own rotation and ranges.
- QKNA reports `Cw − μ1 = c` with `sum(w) = 1`. The slope is
  `1 − μ/Var(estimate)` and is checked independently with
  `Cov(block, estimate)/Var(estimate)`. The mean weight is from simple
  kriging. Ranking orders successful candidates by closeness of slope to
  one, then absolute mean weight, absolute negative-weight sum and
  descending kriging efficiency. [Vann, Jackson and Bertoli (2003), appendix](https://www.geokniga.org/bookfiles/geokniga-vannetal2003quantitativekrigingneighbourhoodanalysis.pdf)
- `geostat.multi_domain_estimate@1` supports hard boundaries and shared
  contact triangles supplied by domain pair. In soft mode, the block and
  borrowed sample centroids must both lie within `soft_boundary_m` of a
  shared patch and pass the search criteria. It reports the borrowed
  identifiers and fraction of selected samples. `geostat.swath_4curve@1`
  accepts those block rows directly. It weights OK, IDW and nearest-neighbour
  grades by block volume within each centroid slice. The nearest-neighbour
  curve represents the volume assigned to its source samples. Composite
  means use equal support. Percentage flags use the absolute composite
  mean as the denominator. A nonzero difference from a zero reference
  is flagged and carries a null percentage.
- `geostat.gslib_plan@1` selects `NSCORE`, `IK3D`, `COKB3D`,
  `SGSIM`, or continuous `SISIM` and returns parameter text, a SHA-256,
  input filenames and output filenames. Stage it in an owned workspace
  and honor `must_be_absent` for optional data files. The parameter
  dialect is tied to the cited GSLIB figures. The Surpac 2020 brochure
  documents the GSLIB interface. This work uses its offline parameter
  contract and numerical fixtures. [GSLIB user's guide](https://claytonvdeutsch.com/wp-content/uploads/2019/03/GSLIB-Book-Second-Edition.pdf), [GEOVIA Surpac 2020](https://www.3ds.com/fileadmin/PRODUCTS-SERVICES/GEOVIA/PDF/brochure/3DS-GEOVIA-Surpac-2020-Brochure.pdf)
- Numerical checks are exposed as `geostat.verify_normal_score@1`,
  `geostat.verify_indicator_order@1`, `geostat.verify_lmc@1`, and
  `geostat.summarize_simulations@1`. They verify quantile and inverse
  consistency on observed support, use bounded isotonic least squares for
  CDF correction, test each LMC matrix for symmetry and positive
  semidefiniteness, and report cellwise E-type and non-exceedance
  P10/P50/P90. Same-seed comparison uses the supplied replay arrays.
- `resource.compute_nsr@1` uses one currency and explicit commercial terms.
  Recovered metal per ore tonne is grade times the stated grade conversion
  and recovery. Payable metal is recovered metal times the payable fraction.
  NSR per tonne is payable sales minus charges per recovered metal unit.
  Absent density leaves tonnes, metal quantities and total value null.
  Aggregate mass and value require complete density support.
- `resource.audit_bundle@1` embeds evidence, SHA-256 values, predecessor IDs,
  missing evidence, and numerically derived QKNA and swath summaries.
  Serialize `json` using UTF-8, sorted keys, compact separators and
  `ensure_ascii=False`. Save `markdown` as UTF-8 with its supplied line
  endings. The contents can then be rehashed against `sealed_manifest`.
  The generated review is marked
  `UNAPPROVED_TECHNICAL_EVIDENCE_BUNDLE` and contains a blank CP sign-off.
  The JORC 2026 template is a draft review reference.
  [JORC 2012 library](https://www.jorc.org/library/), [JORC code update](https://www.jorc.org/code-update/), [GB/T 17766-2020](https://std.samr.gov.cn/gb/search/gbDetailedCNF?id=A24AF19F40E25C2EE05397BE0A0A5E0D)

## Mine design and geometry checks

- `openpit.verify_design@1` uses clockwise-from-north radial sectors
  relative to `pit_origin`. Each bench row binds a toe, crest and outer
  berm edge. Road grades are per segment and the reported turn radius is
  the horizontal circumradius of consecutive centreline points. Rim
  edges are checked through all intersected TIN triangles. Elevation
  residuals at each clipped interval endpoint bound its interior.
- `openpit.solve_dump@1` integrates the horizontal area of mitred inward
  offsets over each lift. Berms inset the next lift footprint. A partial
  top lift can meet the target when the geometric capacity permits.
  Per-lift and total quadrature error estimates accompany the result.
- `underground.verify_network@1` binds centreline endpoints to nodes and
  evaluates clearance and grade rules by segment kind. A null grade
  limit allows a vertical shaft or orepass. Supply `required_turns` if a
  route must be checked through a shared node.
- `underground.evaluate_stope_nsr@1` accepts NSR rows with XYZ bounds
  ordered `[xmin, ymin, zmin, xmax, ymax, zmax]`. Stope solids use
  oriented, indexed triangles. Volume uses signed tetrahedron clipping
  against each non-overlapping source block. Dilution divides below-cutoff
  mass by mined mass. Recovery divides captured target ore mass by the
  original mass of the stope's explicitly selected `target_block_ids`.
  The result includes separate volume statistics, block and density
  denominators and pairwise ground clearance between solids.
- `blast.audit_approved@1` verifies the detached Ed25519 signature on
  canonical JSON using the supplied trusted public key. It checks the
  engineer attestation, source-hole and survey trace fields and BMM vector
  arithmetic. Source digests are signed provenance references. The audit
  reports completeness of those references and the signature check.
- `solid.inspect_topology@1` detects degenerate and duplicate faces,
  inconsistent edge use, pinch vertices and triangle intersections.
  Triangle and vertex indices are zero-based. Shells report signed
  volume, Euler characteristic and genus where defined. Exterior and
  enclosed void orientations follow nesting parity.

## Survey and section atlas

`survey.adjust_3d@1` fits XYZ differences in the named horizontal and
vertical datum. Each observation supplies either three prior standard
deviations or a full 3×3 covariance. The network uses whitened weighted
least squares, SVD rank, and a two-sided chi-square test. The geometry can
be uniquely determined when the statistical fit fails. A free network
can pass the statistical test while its coordinates are rank-deficient.
A zero-residual-degrees-of-freedom solution has a null statistical
disposition.

`plotting.plan_batch_atlas@1` plans parallel sections clipped to the
supplied metre-based XY corridor. Azimuth is measured clockwise from grid
north. Spacing applies perpendicular to the sections. Each section
records a map-scale width, corporate template ID, legend, a grid north
arrow for the plan strip, and DWF, PDF and CDR paths. The plans identify
the downstream AUTOPLOT, PDF and CorelDRAW stages.

Once those exports exist, supply `handoff_artifacts` keyed by section
ID and file role. Each entry has a pinned byte count and SHA-256. The
operator verifies those bytes and returns the `geo-icd/v1` manifest and its
`export_fields`. Pass the fields to `surpac_audit_deliver` with
`action=export` and a manifest path under `runs/`. Each
`section_atlas` atomic unit includes the same-sheet DWF, PDF and CDR.
Receipt validation uses `action=validate_receipt`, the published SHA-256,
the receipt with `imported_counts.sections`, and all `reopened_files`.
The consumer must support the atlas unit and return the reopened role
digests. The fixture suite verifies this contract with offline file bytes.
