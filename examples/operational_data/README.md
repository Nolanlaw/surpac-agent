# Operational observations

Prepare explicit observations for Agent-driven Surpac work. The supplied CSVs are synthetic engineering fixtures, labelled in the contract and native descriptions.

## Blast movement

```console
python prepare_observations.py blast --input blast_markers.csv --contract blast_contract.json --output blast-plan.json
```

The two complete marker pairs agree on XYZ translation (2, -1, 0.5) metres. The incomplete third marker is excluded. The preparer refuses nonuniform vectors rather than turning sparse measurements into an invented displacement field. Give the resulting plan to the Agent with the boundary string ID. It can preview the translation on a new branch, apply, save and reopen it while retaining the original boundary.

## Monitoring

```console
python prepare_observations.py monitoring --input monitoring.csv --contract monitoring_contract.json --run-id monitor-demo-01 --output monitoring-plan.json
```

The native request records station XYZ in metres, displacement in millimetres, rate in mm/day, observation time, source row and rule state. Use a new run ID. The supplied observations give A=12 mm/day, B=3 mm/day and C=UNKNOWN because it lacks a previous observation. A decreasing cumulative displacement is marked for review. Missing values are retained.

Ask the Agent to create the supplied native points, overlay them with the model and boundaries, save and reopen, then report exactly which measurement or rule produced each flag. The real acceptance retained all eight point / boundary records and descriptions, translated only the selected boundary, and overlaid the 1,024-triangle mesh.

An operational deployment supplies its actual measurement contract and threshold source. Alarm delivery and a mine's TARP response are separate services; this example computes review flags and spatial overlays.
