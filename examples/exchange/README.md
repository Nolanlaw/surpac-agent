# Mesh handover

A small, reproducible exchange bundle: 1,024 oriented triangles in 64 groups. The geometry is a synthetic engineering test, in metres on an explicitly unknown local grid.

Use `prepared/mesh1.dxf` or `prepared/mesh.stl`, together with `mesh_sidecar.json` and `native-triangles.csv`. The sidecar binds file hashes, coordinate units and original object / trisolation / triangle identities. It supplies no inferred mining attributes.

## Check the supplied bundle

Run from this directory with a normal Python 3 installation:

```console
python validate_mesh_handover.py --json
```

The default check requires unambiguous groups and oriented coordinate agreement. Expected result: 1,024 faces, 64 layers, zero coordinate error and zero truncated groups.

To prepare a new directory from the retained native export:

```console
python prepare_handover.py --dxf native.dxf --reference native-triangles.csv --sidecar mesh_handover_sidecar.json --destination my-handover
```

The destination must be new. The script verifies the source before deriving compact group names such as `O1_T12`; it preserves the original export. The raw `native.dxf` has observed Surpac 2020 layer truncation at 16 characters. That is this exporter's measured behaviour, not a universal DXF limit. Its header contains no ACADVER declaration. Only the derived DXF explicitly declares AC1009. Raw collision diagnosis requires the explicit `--diagnose-native-truncation` option and is not a target-ready grouping result.

## Import and verify

Itasca's documented geometry importer reads DXF layer names or STL solid names into group slot 1:

```text
geometry import 'mesh1.dxf' format dxf
geometry import 'mesh.stl' format stl
```

Choose one file. Check groups after import. These recipes follow [Itasca's geometry import documentation](https://docs.itascacg.com/itasca920/common/geometry/doc/manual/commands/cmd_geometry.import.html); FLAC3D / 3DEC computation, material parameters and boundary conditions remain in that target application.

A native Surpac 2020 round trip was also executed. Its DXF importer retained every coordinate but merged the 64 source groups into one native group and reversed all triangle windings. The real repair used `TRISOLATION REVERSE`, then native DTM save and reopen. All 1,024 oriented faces matched exactly afterward. The identity crosswalk recovered all 64 source groups without guessing by proximity.

After an import, extract the actual native triangle CSV, then compare it with the reference:

```console
python reconcile_imported_identity.py --native-csv reopened-triangles.csv --reference-csv native-triangles.csv --output identity.csv
```

The crosswalk refuses inverted, changed, duplicated or ambiguous geometry. It creates a new CSV and does not edit native data. Keep it with the imported mesh: a screenshot alone cannot retain original triangle identity.

## Units and destinations

Coordinates are unchanged. Metres come from this fixture's declared contract; no CRS or density is invented. A DXF header unit is metadata, not a coordinate transformation. Target fleet / ERP / numerical-analysis systems need their own schema, credentials and actual import check. The bundle provides the Surpac-side geometry and identity handover.
