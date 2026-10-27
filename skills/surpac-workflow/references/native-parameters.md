# Data-only native parameters

Use this route when the user's task needs an installed Surpac function outside a typed domain tool. The Agent chooses and composes commands from the task and real responses; no new business macro is needed for each operation.

1. Read the relevant installed official help. Discover the canonical name, known form IDs and fields with `surpac_function_catalog`.
2. Inspect `form_definitions` and `parameter_schema`. Version0.4.7 reads supported literal fields, enum machine values, numeric bounds and table columns from this installation's Guido declarations and pins their source hashes. UI labels and machine values can differ. Dynamic/unsupported declarations remain interactive. For parameters not available there, query the exact canonical name with `parameter_source={document_id,source_sha256}` from the help read; only literal examples of that exact command may extend the schema.
3. Open an owned Java-enabled work copy. Call `surpac_function_open` with a new command ID, the catalogue SHA and literal data. `mode="apply"` submits explicitly supplied forms/parameters. Omitted known forms stay interactive; use fresh semantic observations for actual error/choice dialogs.
4. Reconcile `surpac_function_get` for the original command. After it returns, call surpac_controls_observe for the final idle state, then surpac_controls_end with BOTH session_id and that returned observation_id. Wait for ENDED before reading native objects or loading the created artifact. Save and reopen it, then compare with the requested result and retained input.

Tools whose schema has `params` need exactly one `params` wrapper. Use an already available schema; call `surpac_describe_tool` only if it is hidden or unclear. Native commands are composed directly rather than inserted into the finite typed recipe engine.

New work copies expose `native_file_input`: Location `input`, ID `1`, artifact `input1.str` in their owned working directory, with the original byte hash. Use this returned identity with file functions rather than trying to copy files through a harness's filesystem permissions. The loaded geometry still uses `sp_companion_base`. Older live copies retain their previous filename and report no numeric identity; do not rename or assume one.

For example, the installed `SMOOTH STRINGS` form declares the group `smooth` with values `S` (Spline) and `I` (Interpolation). `STRING FILE SUMMARY` declares `iwidth`/`idec` and report format choices. These are discovered declarations, not function-specific bridge implementations. Read the local help and verify native results. Some angular bounds in resources are radians while the GUI accepts degrees; the bridge does not impose those bounds without a unit contract.

Tables use literal rows, not executable expressions:

```json
{
  "digitise_point": {
    "columns": ["winx", "winy", "objectx", "objecty", "objectz"],
    "rows": [[0.1, 0.2, 1000, 2000, 100], [0.2, 0.3, 1010, 2005, 100]]
  }
}
```

This is the `parameters` map for the documented `DIGITISER DIGITISE` example. Supply its actual `parameter_source` and `mode` separately. Nested form tables use the same `{columns,rows}` value. Do not invent table schemas, infer units or evaluate the manual's Tcl examples.

Repeated forms use an ordered list under the same form ID. For `COMBINE AND RENUMBER STRINGS`, the first form declares the input count and ID range; each `frm00043` instance supplies one input location:

```json
{
  "frm00042": {"num_files": "2", "id_range": "1", "outloc": "combined", "swa_desc": "Y"},
  "frm00043": [
    {"inloc": "source_a", "instrings": "1,3", "outstrings": "11,13"},
    {"inloc": "source_b", "instrings": "42", "outstrings": "142"}
  ]
}
```

This example expects `source_a1.str` and `source_b1.str` inside the owned working directory. Prepare byte-checked copies with the existing harness file tools when needed; keep original paths and hashes. A native return0 can still produce an empty file if the location/ID rule is wrong.

`DIGITISER` obeys the native digitising plane and elevation. In real 2020 testing, objectz values in the coordinate table were projected to the active Z=100 plane. Set and check the intended plane, then compare actual XYZ against the user's requested geometry. Saving/reopening unchanged native output alone does not establish that the requested Z was produced. Use an appropriate documented native geometry route for arbitrary XYZ rather than silently accepting projected points.

Do not guess enum encodings from labels. An invalid `retain="N"` caused a native failure; supplying the needed string/Z/description fields with the existing native default succeeded. Inspect real choices or supported source definitions when a value is uncertain.

Automatic apply requires explicit known file-location fields and file-bearing tables in each supplied form, including every repeated instance. Use interactive mode to inspect defaults if they are unresolved. Omitted known forms stay interactive; an unfamiliar function may also open downstream forms absent from its saved metadata. Native errors/cancellation remain distinct from a completed task, and no unknown write is automatically replayed.

Literal strings and finite numeric values are accepted. Code, substitutions, control characters, non-finite numbers, changed source hashes, mismatched columns, malformed row widths and paths outside the owned working directory are rejected before native submission. Limits are100 form instances,100 fields per map,10000 rows,64 columns,100000 table cells and2MiB rendered input. Split larger work into meaningful batches.

## Preserve per-point descriptions during densification

Attribute preservation: native SMOOTH STRINGS was observed clearing D1-D100 on every vertex of the processed string. The official CONTOUR SMOOTH retain option copies the first description to the whole segment; it does not preserve distinct per-point IDs. For straight-line densification with unique original descriptions, use native point insertion on a fresh source-bound copy, deriving midpoints from actual native endpoints and preserving original vertices/fields. Generated points are interpolated, not observations; do not invent descriptions. Save/reopen checks compare the current layer with persisted data, not with the pre-edit original. Compare all original point descriptions separately.

Installed official reference: Content/Surpac/dtmtools/smooth.htm, SHA256636fe2f7a968118fde73431490b76c69ea9e17b98ec0602ec778c46c8ccaaf91. The actual graphics-smoothing loss and independent source comparison are retained in the local053 acceptance evidence.

## Native forms and workflow handoff

A command may show additional forms that are not present in saved defaults. The bridge leaves these forms interactive instead of accepting a native missing-field cancellation. Continue with fresh semantic observations until surpac_function_get is terminal. A hidden Cancel button is not an actionable control.

A live control lease belongs to the native/semantic workflow. After the function is terminal and no dialog remains, use the latest idle observation_id to end the lease before native geometry reads, saves or mesh inspection. An omitted observation_id is only for an already-ended original process. NATIVE_CONTROL_LEASE_ACTIVE describes this handoff; it is not evidence that the geometry failed. Native function IDs use surpac_function_get; editing/saving IDs use surpac_get_command.

If a help command does not match the catalogue, search its installed aliases and exact canonical name first. A partial keyword, terminal punctuation or an old manual spelling does not prove a missing function. command_source={document_id,source_sha256} may prove a literal command name from a pinned installed Function Name/Function Chooser passage; it does not supply parameter fields or prove that the installed runtime/module executes that command. Read actual forms and verify its output. parameter_source remains the separate mechanism for exact literal SclFunction examples.

## Source-bound native section delivery

For an already verified model, prepare a section, submit its prepared digest to the native plot tool, and reconcile the same section job. The output contains native editable STR columns/labels/legend, an A3 vector DWF, the actual native PNG and section_interval_register.csv. The CSV has one row per displayed piece, with source table record/sample identity, original interval, clipped displayed depths, value/qualifier/unit and world endpoints. Multiple pieces from one source interval are not independent samples. Dense plot text may be thinned, while every supported interval remains in the STR/CSV. Missing normalized lithology, density, QAQC and unstated units stay explicit. No model re-estimation is needed for presentation-only changes. New 0.4.8 preparations automatically pass through phase=native_reopen: a new owned native process recalls the saved DWF and exports all STR readbacks. Continue polling the same section until SUCCEEDED and native_reopen_verified=true. Historical accepted jobs are reused without adding a fresh process.
