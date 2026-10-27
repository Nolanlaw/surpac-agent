"""Audit the frozen Macpass release without repairing or inferring raw values.

Only the four published CSVs are read. Geological interpretations are not raw
lithology, missing assays are not zero, and REG density is not measured density.
"""
import argparse
import csv
import hashlib
import json
import math
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
RELEASE_SHA = "21c744d19a7a505c94492e8a46fd6494d397771412bb0262f3d7fe4006d86f44"
FILES = {
    "collar": ("MPA_Collar_20240227.csv", "HoleID"),
    "survey": ("MPA_Survey_20240227.csv", "HoleID"),
    "samples": ("MPA_Samples_BD_20240227.csv", "HoleID"),
    "interpretation": ("MPA_Interp_20240227.csv", "holeid"),
}
TOLERANCE = 1e-6


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (ValueError, TypeError):
        return None


def percentile(values, fraction):
    values = sorted(values)
    if not values:
        return None
    position = (len(values) - 1) * fraction
    lower = int(position)
    upper = min(lower + 1, len(values) - 1)
    return values[lower] + (values[upper] - values[lower]) * (position - lower)


def union_length(intervals):
    end = -math.inf
    length = 0.0
    for start, stop in sorted(intervals):
        if stop > max(start, end):
            length += stop - max(start, end)
        end = max(end, stop)
    return length


def audit(root):
    archive = root / "raw/FW_Dataset_20240227.zip"
    if digest(archive) != RELEASE_SHA:
        raise ValueError("Archive differs from the frozen user-supplied release")
    tables, profiles, issues = {}, {}, []

    def issue(table, line, hole, kind, severity, **detail):
        issues.append(dict(table=table, source_line=line, hole_id=hole,
                           kind=kind, severity=severity, **detail))

    for table, (filename, id_field) in FILES.items():
        path = root / "extracted" / filename
        with path.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)
            rows = list(reader)
            columns = reader.fieldnames
        if any(None in row or any(v is None for v in row.values()) for row in rows):
            raise ValueError(f"Ragged CSV: {filename}")
        profile = dict(file=filename, sha256=digest(path), rows=len(rows),
                       columns=columns, blank_cells={k: sum(not r[k].strip() for r in rows)
                                                    for k in columns})
        profile["unique_holes"] = len({r[id_field] for r in rows})
        profile["exact_duplicate_rows_beyond_first"] = sum(
            n - 1 for n in Counter(tuple(r[k] for k in columns) for r in rows).values())
        profile["hole_ids_with_outer_whitespace"] = sorted({r[id_field] for r in rows
                                                           if r[id_field] != r[id_field].strip()})
        tables[table], profiles[table] = rows, profile

    collars = {}
    for line, row in enumerate(tables["collar"], 2):
        hole = row["HoleID"]
        if hole in collars:
            issue("collar", line, hole, "duplicate_hole_id", "high")
        collars[hole] = row
        for key in ("Easting", "Northing", "Elevation", "Length_m", "Dip", "Azimuth", "Year"):
            value = number(row[key])
            if value is None:
                issue("collar", line, hole, "invalid_numeric", "high", field=key, value=row[key])
        if number(row["Length_m"]) is not None and float(row["Length_m"]) <= 0:
            issue("collar", line, hole, "nonpositive_length", "high")
        if row["Grid"] != "NAD83 / UTM zone 9N":
            issue("collar", line, hole, "unexpected_grid", "high", value=row["Grid"])
    surveys, intervals = defaultdict(list), {"samples": defaultdict(list), "interpretation": defaultdict(list)}
    for table, (filename, id_field) in FILES.items():
        if table == "collar":
            continue
        keys = {}
        for line, row in enumerate(tables[table], 2):
            hole = row[id_field]
            if hole not in collars:
                issue(table, line, hole, "orphan_hole_id", "high")
            fields = ("Depth_m", "Dip", "Azimuth") if table == "survey" else (
                ("From_m", "To_m") if table == "samples" else ("from", "to"))
            values = [number(row[k]) for k in fields]
            if any(v is None for v in values):
                issue(table, line, hole, "invalid_numeric_geometry", "high", values={k: row[k] for k in fields})
                continue
            key = (hole, values[0]) if table == "survey" else (hole, *values)
            if key in keys:
                first_line, first_row = keys[key]
                issue(table, line, hole, "duplicate_geometry_key", "high",
                      first_line=first_line, identical=row == first_row, key=list(key))
            else:
                keys[key] = (line, row)
            eoh = number(collars.get(hole, {}).get("Length_m"))
            if table == "survey":
                depth, dip, azi = values
                if depth < 0 or not -90 <= dip <= 90 or not 0 <= azi < 360:
                    issue(table, line, hole, "geometry_range", "high", values=values)
                if eoh is not None and depth > eoh + TOLERANCE:
                    issue(table, line, hole, "depth_beyond_eoh", "high", depth=depth, eoh=eoh,
                          excess_m=depth-eoh)
                surveys[hole].append((depth, dip, azi, line))
            else:
                start, stop = values
                if start < 0 or stop <= start:
                    issue(table, line, hole, "invalid_interval", "high", start=start, stop=stop)
                if eoh is not None and stop > eoh + TOLERANCE:
                    issue(table, line, hole, "interval_beyond_eoh", "high", stop=stop, eoh=eoh,
                          excess_m=stop-eoh)
                intervals[table][hole].append((start, stop, line, row))

    hole_stats = []
    for hole, collar in collars.items():
        stations = sorted(surveys[hole])
        eoh = number(collar["Length_m"])
        stats = dict(hole_id=hole, prospect=collar["Prospect"], year=collar["Year"],
                     hole_type=collar["HoleType"], eoh_m=eoh, survey_stations=len(stations))
        if not stations:
            issue("survey", None, hole, "no_survey", "high")
        else:
            stats.update(first_survey_m=stations[0][0], last_survey_m=stations[-1][0],
                         unsurveyed_tail_m=max(0.0, eoh-stations[-1][0]) if eoh is not None else None)
            if stations[0][0] > TOLERANCE:
                issue("survey", stations[0][3], hole, "first_survey_after_collar", "medium",
                      first_depth=stations[0][0])
            if stations[0][0] == 0 and number(collar["Dip"]) is not None and number(collar["Azimuth"]) is not None:
                dip_error = abs(float(collar["Dip"])-stations[0][1])
                azi_error = abs((float(collar["Azimuth"])-stations[0][2]+180) % 360-180)
                if dip_error > TOLERANCE or (abs(stations[0][1]) < 90-TOLERANCE and azi_error > TOLERANCE):
                    issue("survey", stations[0][3], hole, "collar_direction_differs", "medium",
                          dip_difference_deg=dip_error, azimuth_difference_deg=azi_error)
        for table in intervals:
            ordered = sorted(intervals[table][hole])
            end, end_line = -math.inf, None
            for start, stop, line, row in ordered:
                if start < end - TOLERANCE:
                    issue(table, line, hole, "overlapping_intervals", "high", previous_line=end_line,
                          overlap_m=min(end, stop)-start)
                if stop > end:
                    end, end_line = stop, line
            stats[table+"_rows"] = len(ordered)
            stats[table+"_covered_m"] = union_length((a, b) for a, b, _, _ in ordered if b > a)
        hole_stats.append(stats)

    numeric_profiles = {}
    for key in ("Ag_ppm", "Pb_pct", "Zn_pct", "BD_tonnes_m3"):
        values = []
        for line, row in enumerate(tables["samples"], 2):
            value = number(row[key])
            if row[key].strip() and value is None:
                issue("samples", line, row["HoleID"], "invalid_numeric_measurement", "high", field=key, value=row[key])
            elif value is not None:
                values.append(value)
                if value < 0 or (key.endswith("_pct") and value > 100) or (key == "BD_tonnes_m3" and value <= 0):
                    issue("samples", line, row["HoleID"], "measurement_range", "high", field=key, value=value)
        numeric_profiles[key] = dict(present=len(values), missing=len(tables["samples"])-len(values),
                                     minimum=min(values, default=None), maximum=max(values, default=None),
                                     p50=percentile(values, .5), p95=percentile(values, .95), p99=percentile(values, .99))
    density = Counter(r["Method"] or "MISSING" for r in tables["samples"])
    for line, row in enumerate(tables["samples"], 2):
        method, value = row["Method"], number(row["BD_tonnes_m3"])
        if method not in ("", "MEAS", "REG", "LAB-SPG04") or bool(method) != (value is not None):
            issue("samples", line, row["HoleID"], "density_method_value_mismatch", "high",
                  method=method, value=row["BD_tonnes_m3"])
        if row["LowRecovery_<=85pct"] not in ("Y", "N"):
            issue("samples", line, row["HoleID"], "unexpected_recovery_flag", "medium")

    coverage = Counter()
    coverage_m = Counter()
    for hole, sample_rows in intervals["samples"].items():
        for start, stop, line, row in sample_rows:
            length = stop-start
            if length <= 0:
                continue
            covered = union_length((max(start, a), min(stop, b)) for a, b, _, _ in intervals["interpretation"][hole]
                                   if min(stop, b) > max(start, a))
            category = "none" if covered < TOLERANCE else "full" if abs(covered-length) < TOLERANCE else "partial"
            coverage[category] += 1
            coverage_m["sample_length_m"] += length
            coverage_m["interpreted_length_m"] += covered

    segments = {}
    for field in ("Prospect", "Year", "HoleType"):
        grouped = defaultdict(lambda: dict(holes=0, survey_stations=0, samples=0, interpreted_rows=0,
                                          density_methods=Counter(), low_recovery=0, missing_zn=0,
                                          missing_pb=0, missing_ag=0))
        for hole, collar in collars.items():
            group = grouped[collar[field]]
            group["holes"] += 1
            group["survey_stations"] += len(surveys[hole])
            group["interpreted_rows"] += len(intervals["interpretation"][hole])
            for _, _, _, row in intervals["samples"][hole]:
                group["samples"] += 1
                group["density_methods"][row["Method"] or "MISSING"] += 1
                group["low_recovery"] += row["LowRecovery_<=85pct"] == "Y"
                for short, column in (("zn", "Zn_pct"), ("pb", "Pb_pct"), ("ag", "Ag_ppm")):
                    group["missing_"+short] += number(row[column]) is None
        segments[field] = dict(grouped)

    codebook = {}
    for line, row in enumerate(tables["interpretation"], 2):
        item = codebook.setdefault(row["Code"], dict(long_name=row["Code_Long"], description=row["Code_Description"], rows=0, variants=[]))
        if item["long_name"] != row["Code_Long"] or item["description"] != row["Code_Description"]:
            issue("interpretation", line, row["holeid"], "codebook_conflict", "high", code=row["Code"],
                  description=row["Code_Description"])
        variant = next((v for v in item["variants"] if v["long_name"] == row["Code_Long"]
                        and v["description"] == row["Code_Description"]), None)
        if variant is None:
            variant = dict(long_name=row["Code_Long"], description=row["Code_Description"], rows=0)
            item["variants"].append(variant)
        variant["rows"] += 1
        item["rows"] += 1
    issue_counts = Counter((i["table"], i["kind"], i["severity"]) for i in issues)
    return dict(schema_version=1, checked_at=datetime.now(timezone.utc).isoformat(),
                release_sha256=RELEASE_SHA, status="AUDITED_NOT_RESOURCE_ESTIMATION_APPROVED",
                profiles=profiles, numeric_profiles=numeric_profiles, density_methods=dict(density),
                issue_counts=[dict(table=t, kind=k, severity=s, count=n) for (t, k, s), n in sorted(issue_counts.items())],
                issues=issues, per_hole=hole_stats, segments=segments, codebook=codebook,
                interpreted_sample_coverage_rows=dict(coverage), interpreted_sample_coverage_m=dict(coverage_m),
                facts=dict(no_sample_id_column=True, no_raw_qaqc_table_in_archive=True,
                           interpretation_is_not_raw_lithology=True, raw_recovery_values_not_provided=True,
                           coordinates="NAD83 / UTM zone 9N", length_unit="m", dip="negative down; positive permitted for underground holes",
                           azimuth="clockwise from grid north", grades={"Ag_ppm": "ppm (mass fraction numerically g/t)", "Pb_pct": "%", "Zn_pct": "%"},
                           density_unit="tonnes/m3"),
                policy=dict(raw_values_modified=False, missing_assays_filled=False, density_imputed=False,
                            geometry_tolerance_m=TOLERANCE, unexplained_overlap_resolved=False),
                limitations=["Publisher interpretation uses full-release information; retrospective evaluation must disclose this.",
                             "No raw sample IDs, certificates, CRM targets, blank/duplicate observations or pair IDs are supplied in these four tables.",
                             "N on low-recovery flag does not independently establish measured recovery or precision.",
                             "Row counts differ from the 2024 consultant database; no identity of database revisions is assumed."])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=PROJECT / "data/public/macpass-2024")
    args = parser.parse_args()
    result = audit(args.root)
    output = args.root / "quality_audit.json"
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: result[k] for k in ("status", "issue_counts", "density_methods", "interpreted_sample_coverage_rows", "interpreted_sample_coverage_m")}, ensure_ascii=False))
    print(json.dumps({"report": str(output), "table_rows": {k: v["rows"] for k, v in result["profiles"].items()}}, ensure_ascii=False))


if __name__ == "__main__":
    main()
