"""Source-bound deposit profile update engine.

Merges frozen DepositEngine profiles and optional explicit reassay CSV into a
NEW profile, preserving raw tokens, measurement lineages, observation coverage,
and coordinate conventions without local model recalculation.

Standard library only. No Pydantic, SciPy, or FastMCP dependencies at import time.
DepositEngine is imported lazily inside update_profile.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import copy
import csv
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import sys

IDENTIFIER_RE = r'^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$'
SHA256_RE = r'^[0-9a-fA-F]{64}$'
UNITS = {'percent', 'ppm', 'gpt', 'ppb', 'source_unit'}
MISSING = {'', 'null', 'nan', 'na', 'n/a'}


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def sha(path: Path | str) -> str:
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def load(path: Path | str) -> dict:
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def save(path: Path | str, value: object) -> None:
    target = Path(path)
    text = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)
    with target.open('x', encoding='utf8') as stream:
        stream.write(text)


def identifier(value: object, label: str = 'Identifier') -> str:
    if not isinstance(value, str) or not re.fullmatch(IDENTIFIER_RE, value):
        raise ValueError(f"{label} must be a non-empty alphanumeric/underscore/hyphen string (max 80 chars)")
    return value


def sha256_hex(value: object, label: str = 'SHA256') -> str:
    if not isinstance(value, str) or not re.fullmatch(SHA256_RE, value):
        raise ValueError(f"{label} must be a 64-character hexadecimal digest")
    return value.lower()


def csvread(path: Path | str) -> list[dict[str, str]]:
    with Path(path).open(encoding='utf-8-sig', newline='') as stream:
        return list(csv.DictReader(stream))


def csvwrite(path: Path | str, columns: list[str], rows: list[dict[str, object]]) -> None:
    with Path(path).open('x', encoding='utf8', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def validate_args(args: dict) -> None:
    if not isinstance(args, dict):
        raise ValueError("Arguments must be a dictionary")

    allowed_keys = {
        'update_id', 'profile_id', 'name', 'provenance',
        'base_profile_id', 'base_profile_sha256',
        'new_holes_profile_id', 'new_holes_profile_sha256',
        'reassay', 'frame_evidence'
    }
    extra_keys = set(args.keys()) - allowed_keys
    if extra_keys:
        raise ValueError(f"Unknown arguments provided: {sorted(extra_keys)}")

    required_keys = {'update_id', 'profile_id', 'name', 'provenance', 'base_profile_id', 'base_profile_sha256'}
    missing = required_keys - set(args.keys())
    if missing:
        raise ValueError(f"Missing required argument(s): {sorted(missing)}")

    identifier(args['update_id'], 'update_id')
    identifier(args['profile_id'], 'profile_id')
    identifier(args['base_profile_id'], 'base_profile_id')
    sha256_hex(args['base_profile_sha256'], 'base_profile_sha256')

    name = args['name']
    if not isinstance(name, str) or not (1 <= len(name.strip()) <= 180):
        raise ValueError("name must be a string between 1 and 180 characters")

    provenance = args['provenance']
    if not isinstance(provenance, str) or len(provenance.strip()) < 10:
        raise ValueError("provenance must be a string of at least 10 characters")

    if args['profile_id'] == args['base_profile_id']:
        raise ValueError("profile_id cannot be the same as base_profile_id; a new profile ID is required")

    has_new_id = 'new_holes_profile_id' in args and args['new_holes_profile_id'] is not None
    has_new_sha = 'new_holes_profile_sha256' in args and args['new_holes_profile_sha256'] is not None
    if has_new_id != has_new_sha:
        raise ValueError("new_holes_profile_id and new_holes_profile_sha256 must be provided together")

    if has_new_id:
        identifier(args['new_holes_profile_id'], 'new_holes_profile_id')
        sha256_hex(args['new_holes_profile_sha256'], 'new_holes_profile_sha256')
        if args['new_holes_profile_id'] == args['base_profile_id']:
            raise ValueError("new_holes_profile_id cannot be the same as base_profile_id")
        if args['new_holes_profile_id'] == args['profile_id']:
            raise ValueError("new_holes_profile_id cannot be the same as target profile_id")
        if 'frame_evidence' not in args or not isinstance(args['frame_evidence'], str) or len(args['frame_evidence'].strip()) < 10:
            raise ValueError("frame_evidence (at least 10 characters) is required when new_holes_profile_id is provided")
    elif 'frame_evidence' in args and args['frame_evidence'] is not None:
        if not isinstance(args['frame_evidence'], str) or len(args['frame_evidence'].strip()) < 10:
            raise ValueError("frame_evidence must be a string of at least 10 characters")

    has_reassay = 'reassay' in args and args['reassay'] is not None
    if has_reassay:
        reassay = args['reassay']
        if not isinstance(reassay, dict):
            raise ValueError("reassay must be a dictionary")
        r_required = {'path', 'fields', 'identity', 'element_units', 'length_unit', 'evidence'}
        r_missing = r_required - set(reassay.keys())
        if r_missing:
            raise ValueError(f"reassay missing required key(s): {sorted(r_missing)}")

        if not isinstance(reassay['path'], str) or not reassay['path'].strip():
            raise ValueError("reassay path must be a non-empty string")
        if not isinstance(reassay['fields'], dict):
            raise ValueError("reassay fields must be a dictionary")

        identity = reassay['identity']
        if identity not in ('sample_id', 'interval'):
            raise ValueError("reassay identity must be 'sample_id' or 'interval'")

        req_fields = {'hole_id', 'from', 'to'}
        if identity == 'sample_id':
            req_fields.add('sample_id')
        if not req_fields.issubset(reassay['fields'].keys()):
            raise ValueError(f"reassay fields must include {sorted(req_fields)}")

        elem_units = reassay['element_units']
        if not isinstance(elem_units, dict) or not elem_units:
            raise ValueError("reassay element_units must be a non-empty dictionary mapping elements to units")
        for elem, unit in elem_units.items():
            if not isinstance(elem, str) or not re.fullmatch(r'[a-z][a-z0-9_]{0,17}', elem):
                raise ValueError(f"Invalid reassay element alias: {elem}")
            if unit not in UNITS:
                raise ValueError(f"Invalid unit '{unit}' for element '{elem}'")
            if elem not in reassay['fields']:
                raise ValueError(f"reassay fields missing mapping for declared element: {elem}")

        if reassay['length_unit'] != 'm':
            raise ValueError(f"reassay length_unit must be 'm', got '{reassay['length_unit']}'")

        evidence = reassay['evidence']
        if not isinstance(evidence, str) or len(evidence.strip()) < 10:
            raise ValueError("reassay evidence must be a string of at least 10 characters")

    if not has_new_id and not has_reassay:
        raise ValueError("At least one of new_holes_profile_id or reassay must be provided")


def merge_conventions(base_conv: dict, new_conv: dict | None, frame_evidence: str) -> dict:
    conventions = {
        'length_unit': 'm',
        'dip': 'negative_down',
        'azimuth': 'clockwise_from_north',
        'evidence': frame_evidence
    }
    for key in ('crs', 'vertical_datum', 'north_reference'):
        base_val = base_conv.get(key, 'UNKNOWN') if base_conv else 'UNKNOWN'
        if new_conv:
            new_val = new_conv.get(key, 'UNKNOWN')
            if base_val != 'UNKNOWN' and new_val != 'UNKNOWN' and base_val != new_val:
                raise ValueError(f"Incompatible {key}: '{base_val}' vs '{new_val}'; no reprojection permitted")
            if base_val == 'UNKNOWN' or new_val == 'UNKNOWN':
                conventions[key] = 'UNKNOWN'
            else:
                conventions[key] = base_val
        else:
            conventions[key] = base_val
    return conventions


def apply_reassay(
    base_assays: list[dict],
    reassay_path: Path | str,
    reassay_spec: dict,
    base_element_units: dict[str, str]
) -> dict[int, dict]:
    for elem, unit in reassay_spec['element_units'].items():
        if elem not in base_element_units:
            raise ValueError(f"Reassay element '{elem}' is not in base profile element_units")
        if unit != base_element_units[elem]:
            raise ValueError(f"Reassay element unit for '{elem}' is '{unit}', base is '{base_element_units[elem]}'")

    reassay_rows = csvread(reassay_path)
    if not reassay_rows:
        raise ValueError("Reassay CSV is empty")

    fields = reassay_spec['fields']
    header = set(reassay_rows[0].keys())
    for canonical_name, csv_col in fields.items():
        if csv_col not in header:
            raise ValueError(f"Reassay CSV missing mapped column '{csv_col}' for '{canonical_name}'")

    identity_mode = reassay_spec['identity']
    targeted_indices: set[int] = set()
    reassay_lineage_map: dict[int, dict] = {}

    base_by_hole: dict[str, list[tuple[int, dict]]] = defaultdict(list)
    for idx, r in enumerate(base_assays):
        base_by_hole[r['hole_id']].append((idx, r))

    lab_id_to_holes: dict[str, set[str]] = defaultdict(set)
    for idx, r in enumerate(base_assays):
        if r.get('sample_id_kind') in ('source_supplied','laboratory_supplied') and r.get('sample_id'):
            lab_id_to_holes[r['sample_id']].add(r['hole_id'])

    reassay_sha = sha(reassay_path)

    for row_num, row in enumerate(reassay_rows, start=2):
        hole_id = row[fields['hole_id']].strip()
        if not hole_id:
            raise ValueError(f"Reassay line {row_num}: missing hole identity")

        try:
            from_val = float(row[fields['from']])
            to_val = float(row[fields['to']])
        except (ValueError, TypeError):
            raise ValueError(f"Reassay line {row_num}: non-numeric from/to interval")

        if not math.isfinite(from_val) or not math.isfinite(to_val) or from_val < 0 or from_val >= to_val:
            raise ValueError(f"Reassay line {row_num}: invalid interval [{from_val}, {to_val}]")

        if hole_id not in base_by_hole:
            if identity_mode == 'sample_id' and fields.get('sample_id'):
                sid = row[fields['sample_id']].strip()
                if sid in lab_id_to_holes:
                    raise ValueError(
                        f"Reassay line {row_num}: sample ID '{sid}' belongs to hole {sorted(lab_id_to_holes[sid])}, not '{hole_id}'; reassigned lab ID refused"
                    )
            raise ValueError(f"Reassay line {row_num}: hole '{hole_id}' does not exist in base profile; cannot add new hole via reassay")

        candidates = base_by_hole[hole_id]

        if identity_mode == 'sample_id':
            sid = row[fields['sample_id']].strip()
            if not sid:
                raise ValueError(f"Reassay line {row_num}: empty sample ID in sample_id mode")

            if sid in lab_id_to_holes and hole_id not in lab_id_to_holes[sid]:
                raise ValueError(
                    f"Reassay line {row_num}: sample ID '{sid}' belongs to hole {sorted(lab_id_to_holes[sid])}, not '{hole_id}'; reassigned lab ID refused"
                )

            matching = [(idx, r) for idx, r in candidates if r.get('sample_id') == sid]
            if len(matching) > 1:
                raise ValueError(f"Reassay line {row_num}: ambiguous duplicate laboratory sample ID '{sid}' in hole '{hole_id}'")
            if not matching:
                raise ValueError(f"Reassay line {row_num}: sample ID '{sid}' not found in hole '{hole_id}'")

            c_idx, target = matching[0]
            if target.get('sample_id_kind') not in ('source_supplied','laboratory_supplied'):
                raise ValueError(
                    f"Reassay line {row_num}: sample '{sid}' in hole '{hole_id}' has sample_id_kind '{target.get('sample_id_kind')}', expected 'laboratory_supplied'"
                )

            if target['depth_from'] != from_val or target['depth_to'] != to_val:
                raise ValueError(
                    f"Reassay line {row_num}: interval mismatch for sample '{sid}' in hole '{hole_id}': base is [{target['depth_from']}, {target['depth_to']}], reassay is [{from_val}, {to_val}]"
                )

            matched_idx = c_idx
        else:
            matching = [
                (idx, r) for idx, r in candidates
                if r['depth_from'] == from_val and r['depth_to'] == to_val
            ]
            if not matching:
                raise ValueError(
                    f"Reassay line {row_num}: no exact interval match for hole '{hole_id}' [{from_val}, {to_val}]; no nearest match permitted"
                )
            if len(matching) > 1:
                raise ValueError(
                    f"Reassay line {row_num}: ambiguous multiple intervals match for hole '{hole_id}' [{from_val}, {to_val}]"
                )

            c_idx, target = matching[0]
            if 'sample_id' in fields and fields['sample_id'] in row:
                sid = row[fields['sample_id']].strip()
                if sid and target.get('sample_id_kind') in ('source_supplied','laboratory_supplied'):
                    if target.get('sample_id') != sid:
                        raise ValueError(
                            f"Reassay line {row_num}: sample ID mismatch for interval [{from_val}, {to_val}] in hole '{hole_id}': expected '{target.get('sample_id')}', got '{sid}'"
                        )

            matched_idx = c_idx

        if matched_idx in targeted_indices:
            raise ValueError(f"Reassay line {row_num}: duplicate reassay target for hole '{hole_id}', base row {matched_idx}")
        targeted_indices.add(matched_idx)

        target = base_assays[matched_idx]
        before_raw = {}
        after_raw = {}
        for elem in reassay_spec['element_units']:
            before_raw[elem] = target.get('raw_' + elem, '')
            new_val = row[fields[elem]].strip()
            target['raw_' + elem] = new_val
            after_raw[elem] = new_val

        reassay_lineage_map[matched_idx] = {
            'reassay_source_sha256': reassay_sha,
            'reassay_source_line': row_num,
            'before_raw': before_raw,
            'after_raw': after_raw,
            'evidence': reassay_spec['evidence']
        }

    return reassay_lineage_map


def update_profile(root: Path | str, args: dict, engine: object = None) -> dict:
    validate_args(args)

    root_path = Path(root).resolve(strict=True)
    if engine is None:
        from deposit_workflow import DepositEngine
        engine = DepositEngine(root_path)

    update_id = args['update_id']
    profile_id = args['profile_id']
    update_dir = engine.root / 'runs/deposit-updates' / identifier(update_id, 'update_id')

    if not update_dir.resolve().is_relative_to(engine.root.resolve()):
        raise ValueError("Update path escapes project root")

    # Reuse / drift / partial collision checks
    if update_dir.exists():
        manifest_file = update_dir / 'manifest.json'
        request_file = update_dir / 'request.json'
        bindings_file = update_dir / 'bindings.json'

        if not manifest_file.exists() or not request_file.exists() or not bindings_file.exists():
            raise ValueError(
                f"Update directory '{update_id}' is incomplete or interrupted; do not delete, choose a fresh update_id."
            )

        saved_request = load(request_file)
        if saved_request != args:
            raise ValueError(
                f"Update '{update_id}' already exists with a different request; choose a fresh update_id."
            )

        manifest = load(manifest_file)
        bindings = load(bindings_file)

        # Verify base profile hasn't drifted
        engine.read_profile(args['base_profile_id'], args['base_profile_sha256'])

        # Verify new holes profile hasn't drifted
        if args.get('new_holes_profile_id'):
            engine.read_profile(args['new_holes_profile_id'], args['new_holes_profile_sha256'])

        # Verify reassay input hasn't drifted
        if args.get('reassay'):
            rp = engine.path(args['reassay']['path'])
            expected_reassay_sha = bindings.get('reassay', {}).get('sha256')
            if sha(rp) != expected_reassay_sha:
                raise ValueError(f"Reassay source file '{args['reassay']['path']}' has drifted since update was created")

        # Verify update output files haven't drifted
        for rel_path, expected_sha in manifest['files'].items():
            out_file = update_dir / rel_path
            if not out_file.exists():
                raise ValueError(f"Output file '{rel_path}' is missing in update '{update_id}'")
            if sha(out_file) != expected_sha:
                raise ValueError(f"Output file '{rel_path}' has drifted in update '{update_id}'")

        # Verify target profile
        engine.read_profile(manifest['profile_id'], manifest['profile_sha256'])

        return {
            'update_id': update_id,
            'profile_id': manifest['profile_id'],
            'profile_sha256': manifest['profile_sha256'],
            'summary': manifest['summary'],
            'ready': True,
            'reused': True,
            'evidence': str(update_dir)
        }

    # Collision check: profile_id cannot exist prior to this update
    profile_folder = engine.profile_path(profile_id)
    if profile_folder.exists():
        raise ValueError(f"Target profile ID '{profile_id}' already exists; choose a fresh profile_id.")

    # Read base profile
    base_folder, base_p, base_tables = engine.read_profile(args['base_profile_id'], args['base_profile_sha256'])
    base_tables = copy.deepcopy(base_tables)
    base_units = base_p['spec']['element_units']
    base_sentinels = base_p['spec'].get('missing_sentinels', {})

    # Read new holes profile if provided
    has_new_holes = bool(args.get('new_holes_profile_id'))
    if has_new_holes:
        new_folder, new_p, new_tables = engine.read_profile(args['new_holes_profile_id'], args['new_holes_profile_sha256'])
        new_tables = copy.deepcopy(new_tables)

        # Disjoint hole IDs check
        base_holes = {r['hole_id'] for r in base_tables['collar']}
        new_holes = {r['hole_id'] for r in new_tables['collar']}
        overlap = base_holes & new_holes
        if overlap:
            raise ValueError(f"Overlapping hole IDs between base and new holes: {sorted(overlap)}")

        # Identical element units
        if base_units != new_p['spec']['element_units']:
            raise ValueError(
                f"Incompatible element units: base {base_units} vs new {new_p['spec']['element_units']}"
            )

        # Identical missing sentinels
        if base_sentinels != new_p['spec'].get('missing_sentinels', {}):
            raise ValueError(
                f"Incompatible missing sentinels: base {base_sentinels} vs new {new_p['spec'].get('missing_sentinels', {})}"
            )

        conventions = merge_conventions(
            base_p['spec']['conventions'],
            new_p['spec']['conventions'],
            args['frame_evidence']
        )
    else:
        frame_ev = args.get('frame_evidence') or base_p['spec']['conventions'].get('evidence', 'Inherited base conventions')
        conventions = merge_conventions(base_p['spec']['conventions'], None, frame_ev)

    # Apply reassay if provided
    has_reassay = bool(args.get('reassay'))
    if has_reassay:
        reassay_path = engine.path(args['reassay']['path'])
        reassay_sha = sha(reassay_path)
        reassay_lineage = apply_reassay(base_tables['assay'], reassay_path, args['reassay'], base_units)
    else:
        reassay_path = None
        reassay_sha = None
        reassay_lineage = {}

    # Prepare items with lineage
    collar_items = [
        (r, args['base_profile_id'], base_p['sources']['collar']['sha256'])
        for r in base_tables['collar']
    ]
    survey_items = [
        (r, args['base_profile_id'], base_p['sources']['survey']['sha256'])
        for r in base_tables['survey']
    ]
    assay_items = [
        (r, args['base_profile_id'], base_p['sources']['assay']['sha256'], reassay_lineage.get(idx))
        for idx, r in enumerate(base_tables['assay'])
    ]
    lithology_items = [
        (r, args['base_profile_id'], base_p['sources']['lithology']['sha256'])
        for r in base_tables.get('lithology', [])
    ]

    if has_new_holes:
        collar_items.extend([
            (r, args['new_holes_profile_id'], new_p['sources']['collar']['sha256'])
            for r in new_tables['collar']
        ])
        survey_items.extend([
            (r, args['new_holes_profile_id'], new_p['sources']['survey']['sha256'])
            for r in new_tables['survey']
        ])
        assay_items.extend([
            (r, args['new_holes_profile_id'], new_p['sources']['assay']['sha256'], None)
            for r in new_tables['assay']
        ])
        lithology_items.extend([
            (r, args['new_holes_profile_id'], new_p['sources']['lithology']['sha256'])
            for r in new_tables.get('lithology', [])
        ])

    # Format rows for canonical export
    collar_rows = []
    collar_lineage = []
    for r, orig_prof, orig_sha in collar_items:
        is_declared = r.get('depth_limit_kind') == 'source_declared' and r.get('max_depth') is not None
        md_str = str(r['max_depth']) if is_declared else ''
        collar_rows.append({
            'hole_id': r['hole_id'],
            'x': r['x'],
            'y': r['y'],
            'z': r['z'],
            'max_depth': md_str
        })
        collar_lineage.append({
            'hole_id': r['hole_id'],
            'origin_profile_id': orig_prof,
            'origin_source_line': r['source_line'],
            'origin_input_sha256': orig_sha
        })

    survey_rows = []
    survey_lineage = []
    for r, orig_prof, orig_sha in survey_items:
        survey_rows.append({
            'hole_id': r['hole_id'],
            'depth': r['depth'],
            'dip': r['dip'],
            'azimuth': r['azimuth']
        })
        survey_lineage.append({
            'hole_id': r['hole_id'],
            'depth': r['depth'],
            'origin_profile_id': orig_prof,
            'origin_source_line': r['source_line'],
            'origin_input_sha256': orig_sha
        })

    assay_rows = []
    assay_lineage = []
    for r, orig_prof, orig_sha, reassay_lin in assay_items:
        is_lab = r.get('sample_id_kind') in ('source_supplied','laboratory_supplied') and r.get('sample_id')
        sid_str = str(r['sample_id']) if is_lab else ''
        row_dict: dict[str, object] = {
            'hole_id': r['hole_id'],
            'from': r['depth_from'],
            'to': r['depth_to'],
            'sample_id': sid_str
        }
        for elem in base_units:
            row_dict[elem] = r.get('raw_' + elem, '')
        assay_rows.append(row_dict)

        assay_lineage.append({
            'hole_id': r['hole_id'],
            'depth_from': r['depth_from'],
            'depth_to': r['depth_to'],
            'source_sample_id': r['sample_id'] if is_lab else None,
            'laboratory_identity_verified': False,
            'technical_reference': r['sample_id'] if not is_lab else None,
            'sample_id_kind': 'source_supplied' if is_lab else 'technical_source_row',
            'origin_profile_id': orig_prof,
            'origin_source_line': r['source_line'],
            'origin_input_sha256': orig_sha,
            'reassay': reassay_lin
        })

    lithology_rows = []
    lithology_lineage = []
    for r, orig_prof, orig_sha in lithology_items:
        lithology_rows.append({
            'hole_id': r['hole_id'],
            'from': r['depth_from'],
            'to': r['depth_to'],
            'lithology': r['lithology']
        })
        lithology_lineage.append({
            'hole_id': r['hole_id'],
            'depth_from': r['depth_from'],
            'depth_to': r['depth_to'],
            'origin_profile_id': orig_prof,
            'origin_source_line': r['source_line'],
            'origin_input_sha256': orig_sha
        })

    # REHASH INPUTS BEFORE FINALIZATION
    if sha(base_folder / 'profile.json') != args['base_profile_sha256']:
        raise ValueError("Base profile drifted during processing")
    for src in base_p['sources'].values():
        if sha(src['path']) != src['sha256']:
            raise ValueError(f"Base source input file '{src['path']}' drifted during processing")

    if has_new_holes:
        if sha(new_folder / 'profile.json') != args['new_holes_profile_sha256']:
            raise ValueError("New holes profile drifted during processing")
        for src in new_p['sources'].values():
            if sha(src['path']) != src['sha256']:
                raise ValueError(f"New holes source input file '{src['path']}' drifted during processing")

    if has_reassay:
        if sha(reassay_path) != reassay_sha:
            raise ValueError(f"Reassay input file '{args['reassay']['path']}' drifted during processing")

    # Create update directory exclusively under runs/deposit-updates/<update_id>
    update_dir.mkdir(parents=True, exist_ok=False)

    # Write request.json
    save(update_dir / 'request.json', args)

    # Write bindings.json
    bindings = {
        'schema': 'deposit-update-bindings/v1',
        'update_id': update_id,
        'profile_id': profile_id,
        'base_profile_id': args['base_profile_id'],
        'base_profile_sha256': args['base_profile_sha256'],
        'new_holes_profile_id': args.get('new_holes_profile_id'),
        'new_holes_profile_sha256': args.get('new_holes_profile_sha256'),
        'reassay': {
            'path': args['reassay']['path'],
            'sha256': reassay_sha,
            'identity': args['reassay']['identity'],
            'fields': args['reassay']['fields'],
            'element_units': args['reassay']['element_units'],
            'length_unit': args['reassay']['length_unit'],
            'evidence': args['reassay']['evidence']
        } if has_reassay else None,
        'conventions': conventions,
        'element_units': base_units,
        'missing_sentinels': base_sentinels,
        'created_at': now()
    }
    save(update_dir / 'bindings.json', bindings)

    # Write CSVs
    csvwrite(update_dir / 'collar.csv', ['hole_id', 'x', 'y', 'z', 'max_depth'], collar_rows)
    csvwrite(update_dir / 'survey.csv', ['hole_id', 'depth', 'dip', 'azimuth'], survey_rows)
    csvwrite(update_dir / 'assay.csv', ['hole_id', 'from', 'to', 'sample_id'] + list(base_units.keys()), assay_rows)
    if lithology_rows:
        csvwrite(update_dir / 'lithology.csv', ['hole_id', 'from', 'to', 'lithology'], lithology_rows)

    # Write lineage.json
    lineage_data = {
        'schema': 'deposit-update-lineage/v1',
        'update_id': update_id,
        'profile_id': profile_id,
        'created_at': now(),
        'base_profile_id': args['base_profile_id'],
        'new_holes_profile_id': args.get('new_holes_profile_id'),
        'tables': {
            'collar': collar_lineage,
            'survey': survey_lineage,
            'assay': assay_lineage,
        }
    }
    if lithology_rows:
        lineage_data['tables']['lithology'] = lithology_lineage
    save(update_dir / 'lineage.json', lineage_data)

    # Build spec for engine.inspect
    spec = {
        'profile_id': profile_id,
        'name': args['name'],
        'provenance': args['provenance']+'\nBase source: '+base_p['spec']['provenance']
            +('\nAdded-hole source: '+new_p['spec']['provenance'] if has_new_holes else '')
            +('\nReassay evidence: '+args['reassay']['evidence'] if has_reassay else ''),
        'conventions': conventions,
        'element_units': base_units,
        'missing_sentinels': base_sentinels,
        'tables': {
            'collar': {
                'path': (update_dir / 'collar.csv').relative_to(engine.root).as_posix(),
                'fields': {'hole_id': 'hole_id', 'x': 'x', 'y': 'y', 'z': 'z', 'max_depth': 'max_depth'}
            },
            'survey': {
                'path': (update_dir / 'survey.csv').relative_to(engine.root).as_posix(),
                'fields': {'hole_id': 'hole_id', 'depth': 'depth', 'dip': 'dip', 'azimuth': 'azimuth'}
            },
            'assay': {
                'path': (update_dir / 'assay.csv').relative_to(engine.root).as_posix(),
                'fields': {
                    'hole_id': 'hole_id',
                    'from': 'from',
                    'to': 'to',
                    'sample_id': 'sample_id',
                    **{e: e for e in base_units}
                }
            }
        }
    }
    if lithology_rows:
        spec['tables']['lithology'] = {
            'path': (update_dir / 'lithology.csv').relative_to(engine.root).as_posix(),
            'fields': {'hole_id': 'hole_id', 'from': 'from', 'to': 'to', 'lithology': 'lithology'}
        }

    # Inspect and register NEW profile
    inspect_result = engine.inspect(spec)
    engine.read_profile(args['base_profile_id'],args['base_profile_sha256'])
    if has_new_holes:engine.read_profile(args['new_holes_profile_id'],args['new_holes_profile_sha256'])
    if has_reassay and sha(reassay_path)!=reassay_sha:raise ValueError('Reassay source changed during finalization; preserve this unfinished update')

    # Collect hashes of all generated files in update_dir (excluding manifest.json)
    file_hashes = {
        p.relative_to(update_dir).as_posix(): sha(p)
        for p in update_dir.rglob('*')
        if p.is_file() and p.name != 'manifest.json'
    }

    manifest = {
        'schema': 'deposit-update-manifest/v1',
        'update_id': update_id,
        'profile_id': profile_id,
        'profile_sha256': inspect_result['profile_sha256'],
        'created_at': now(),
        'files': file_hashes,
        'summary': inspect_result['summary'],
        'ready': True
    }
    save(update_dir / 'manifest.json', manifest)

    return {
        'update_id': update_id,
        'profile_id': profile_id,
        'profile_sha256': inspect_result['profile_sha256'],
        'summary': inspect_result['summary'],
        'ready': True,
        'reused': False,
        'evidence': str(update_dir)
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description='Update deposit profile by merging profiles and/or applying reassays.'
    )
    parser.add_argument('--arguments-file', required=True, help='Path to JSON file containing arguments.')
    parser.add_argument('--root', default=None, help='Project root directory (defaults to repo root).')
    args_parsed = parser.parse_args(argv)
    try:
        req_path = Path(args_parsed.arguments_file).resolve(strict=True)
        req_data = json.loads(req_path.read_text(encoding='utf-8-sig'))
        root = Path(args_parsed.root).resolve(strict=True) if args_parsed.root else Path(__file__).resolve().parents[1]
        receipt = update_profile(root, req_data)
        sys.stdout.write(json.dumps(receipt, indent=2, ensure_ascii=False) + '\n')
        sys.exit(0)
    except Exception as exc:
        sys.stdout.write(json.dumps({'error':str(exc)},ensure_ascii=False)+'\n')
        sys.exit(1)


if __name__ == '__main__':
    main()
