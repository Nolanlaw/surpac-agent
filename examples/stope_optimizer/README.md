# Stope optimization fixture

This is the small synthetic block model used for the native Surpac 2020 Stope Shape Optimizer acceptance. It is a 40 × 40 × 40 m local grid, with a dimensionless TEST_SCORE=10 and synthetic unit_mass=1. These values exercise the software; they are not an ore grade, site density or economic evaluation.

`sso_synthetic.mdl` was produced by Surpac from this explicit contract. Its SHA256 is `3191758769feb8d9977da29038fcf5fea40a6c38245309b7c822ce96a27af60b`. The editable XML template contains the accepted V6 geometry: a nominal 2.6 m pillar clearance and tight wall angles.

Ask the Agent to stage the model and a new copy of the template into its owned session. It must update only the copied input reference to the actual staged path returned by `surpac_session_stage_inputs` and choose new, ASCII relative output names. References are resolved from the native working directory. Create the selected output directory before execution.

The template has no machine-specific DOCTYPE. Before native execution, bind its Activity SYSTEM declaration to the installed `StopeOptimization/Resources/STOPEOPT_Activity.dtd` under the configured Surpac binary directory. Do not distribute the vendor DTD. The plugin checks that exact installed path, required input files and output collisions; it never fetches remote XML definitions.

The Agent discovers `form:StopeOptimisationMultiple`, reads the returned installed form citation, and opens `STOPE OPTIMIZER MULTIPLE` with the `projectTable.projectFileName` column. Observe the real project table before invoking Validate All / Run All through semantic controls. The model and module must be available under the user's normal Surpac installation and licence.

Native acceptance produced 64 closed stopes / 1,024 triangles. Independent oriented topology and volume checks passed after saving and reopening DTM/STR: total geometric volume 47,532.75 m³ and measured minimum bounding Y gap 2.572 m, satisfying the 2.5 m test constraint. A prior parameter set that violated the clearance was rejected and retained as a failure case.

This file is a reusable input and operation recipe. The Agent still reads the real native receipts, waits for the current project to finish and checks the actual output; it must not announce optimization merely because the form opened.
