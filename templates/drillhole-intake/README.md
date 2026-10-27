# Surpac Companion v2.2 - Drillhole Intake Templates

This directory provides standard templates, field dictionary, and synthetic examples for user drillhole database intake into Surpac Companion v2.2.

## Table Specifications

### 1. Collar Table
- File template: empty_collar_template.csv or Sheet collar in drillhole_intake_template.xlsx
- Required fields: hole_id, x, y, z, max_depth
- Optional fields: hole_path, drill_type

### 2. Survey Table
- File template: empty_survey_template.csv or Sheet survey in drillhole_intake_template.xlsx
- Required fields: hole_id, depth, dip, azimuth

### 3. Lithology Table
- File template: empty_lithology_template.csv or Sheet lithology in drillhole_intake_template.xlsx
- Required fields: hole_id, from, to, lithology
- Optional fields: sample_id

### 4. Assay Table
- File template: empty_assay_template.csv or Sheet assay in drillhole_intake_template.xlsx
- Required fields: hole_id, sample_id, from, to
- Additional fields: grade columns (e.g. au_raw, cu, zn)

## Critical Conventions and Rules

1. Empty vs Zero: Empty cell means missing/unassayed; 0.0 means measured zero.
2. Qualifiers: <X denotes below detection limit; >X denotes above upper detection limit.
3. Leading Zeros: Hole and sample IDs like '0001' must remain strings and not be converted to numbers.
4. Excel Formulas: Formulas without cached values are flagged and not treated as observations.
5. Density and QAQC: Density and QAQC are never fabricated. If absent, reported as NOT_PROVIDED and NOT_EVALUABLE.

## Verified Native Convention Boundary

The verified native route requires metres for coordinates and depths,
SURPAC_STANDARD dip, and AZIMUTH_0_360_CW. Inspection preserves original values;
it does not silently convert feet, mixed units, or positive-down dips. These
inputs can continue through QC but require an explicit, checked conversion
before native submission. Zenith and quadrant-angle parsing are not supported.
Canonical cu, zn and pb fields are retained and checked individually; assay
units must be provided separately and are not inferred from the element name.
