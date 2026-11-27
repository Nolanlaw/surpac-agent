"""Source-bound new-deposit stages. Scientific/native worker, not a second Agent.

The harness model chooses and composes the public typed stages. No case-specific
hole, domain, element, year or extent is registered here. Native execution uses
the already checked Surpac 2020 commands and the shared writer lock.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import contextlib
import csv
from datetime import datetime, timezone
import hashlib
import io
import json
import math
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
from uuid import uuid4

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from surpac_bridge.trajectory import desurvey
from surpac_bridge.native_lock import acquire_native_lock, release_native_lock
from surpac_bridge.commit_boundary import atomic_write_json, process_generation_alive
from surpac_bridge.geostat import predict, equidistant_neighbourhoods
from surpac_bridge.runtime import powershell_executable, isolate_native_config
from course_replay import EXE, launch
from boundary_geology import build_mesh, shell_components
from deposit_estimator_macros import estimator_settings, prediction_settings, render_estimator

RECIPE = 'independent-deposit-v1'
MISSING = {'', 'null', 'nan', 'na', 'n/a'}
UNITS = {'percent', 'ppm', 'gpt', 'ppb', 'source_unit'}
TERMINAL_JOBS = {'SUCCEEDED', 'FAILED', 'CANCELLED', 'VERIFICATION_FAILED'}
PS = str(powershell_executable())
IMPLEMENTATION = ('tools/deposit_workflow.py', 'tools/deposit_mcp_tools.py',
    'tools/deposit_estimator_macros.py','surpac/experiments/ok_template.tcl',
    'src/surpac_bridge/runtime.py',
    'tools/create_deposit_database.ps1', 'surpac/experiments/deposit_workflow.tcl',
    'tools/course_replay.py', 'tools/boundary_geology.py',
    'src/surpac_bridge/native.py',
    'src/surpac_bridge/native_process.py', 'src/surpac_bridge/execution_environment.py',
    'src/surpac_bridge/trajectory.py', 'src/surpac_bridge/geostat.py',
    'src/surpac_bridge/native_lock.py',
    'src/surpac_bridge/commit_boundary.py',
    'surpac/experiments/deposit_estimate_template.tcl')


def now():
    return datetime.now(timezone.utc).isoformat()


def sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def load(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def save(path, value):
    path = Path(path)
    text = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)
    with path.open('x', encoding='utf8') as stream:
        stream.write(text)


def identifier(value):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,79}', value):
        raise ValueError('Use a new finite alphanumeric/underscore/hyphen ID')
    return value


def number(value, label):
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f'{label}: non-finite number')
    return result


def csvwrite(path, columns, rows):
    with Path(path).open('x', encoding='utf8', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def csvread(path):
    with Path(path).open(encoding='utf-8-sig', newline='') as stream:
        return list(csv.DictReader(stream))


def mesh_checks(points, faces):
    p = np.asarray(points, float)
    f = np.asarray(faces, int)
    if p.ndim != 2 or p.shape[1] != 3 or not np.isfinite(p).all() or len(f) < 4:
        raise ValueError('Mesh needs finite XYZ and at least four triangles')
    if len({tuple(sorted(t)) for t in f}) != len(f):
        raise ValueError('Duplicate mesh faces; preserve source and provide a reviewed candidate')
    edges = defaultdict(list)
    for a, b, c in f:
        if len({a, b, c}) != 3 or np.linalg.norm(np.cross(p[b]-p[a], p[c]-p[a])) < 1e-10:
            raise ValueError('Degenerate mesh triangle')
        for x, y in ((a, b), (b, c), (c, a)):
            edges[tuple(sorted((x, y)))].append((int(x), int(y)))
    if any(len(v) != 2 or v[0] != tuple(reversed(v[1])) for v in edges.values()):
        raise ValueError('Mesh is open, nonmanifold or inconsistently oriented; no automatic geological repair')
    if len(shell_components([list(t) for t in f])) != 1:
        raise ValueError('This adapter needs one closed connected interpretation per run; do not join separate lenses')
    q = p - p.mean(axis=0)
    signed = float(np.einsum('ij,ij->i', q[f[:, 0]], np.cross(q[f[:, 1]], q[f[:, 2]])).sum()/6)
    if abs(signed) < 1e-8:
        raise ValueError('Zero mesh volume')
    if signed < 0:
        f = f[:, ::-1]
    return dict(points=p.tolist(), faces=f.tolist(), volume_m3=abs(signed),
                bounds_m=[p.min(axis=0).tolist(), p.max(axis=0).tolist()])


def read_mesh(path, length_unit):
    if length_unit not in ('m', 'ft'):
        raise ValueError('Mesh length unit must be explicitly m or ft')
    path = Path(path)
    if path.suffix.lower() == '.stl':
        raw = path.read_bytes()
        if len(raw) >= 84 and len(raw) == 84 + 50*struct.unpack_from('<I', raw, 80)[0]:
            triangles = [struct.unpack_from('<12fH', raw, 84+i*50)[3:12]
                         for i in range(struct.unpack_from('<I', raw, 80)[0])]
        else:
            v = [list(map(float, line.split()[1:])) for line in raw.decode('ascii').splitlines()
                 if line.strip().startswith('vertex ')]
            if len(v) % 3:
                raise ValueError('STL vertex count is not divisible by three')
            triangles = [sum(v[i:i+3], []) for i in range(0, len(v), 3)]
    elif path.suffix.lower() == '.csv':
        triangles = [[number(r[f'{axis}{i}'], 'mesh') for i in range(3) for axis in 'xyz']
                     for r in csvread(path)]
    else:
        raise ValueError('Use source STL or triangle CSV x0,y0,z0,...,x2,y2,z2')
    points, lookup, faces = [], {}, []
    scale = 1 if length_unit == 'm' else .3048
    for row in triangles:
        face = []
        for i in (0, 3, 6):
            xyz = tuple(number(v, 'mesh')*scale for v in row[i:i+3])
            if xyz not in lookup:
                lookup[xyz] = len(points)
                points.append(xyz)
            face.append(lookup[xyz])
        faces.append(face)
    return mesh_checks(points, faces)


def inside_mesh(xyz, mesh):
    """Independent oblique ray parity; source candidates are never convexified."""
    xyz = np.asarray(xyz, float)
    vertices = np.asarray(mesh['points'])
    faces = np.asarray(mesh['faces'], int)
    a, b, c = (vertices[faces[:, i]] for i in range(3))
    direction = np.array([1., .371390676, .217384221])
    e1, e2 = b-a, c-a
    h = np.cross(direction, e2)
    det = np.einsum('ij,ij->i', e1, h)
    valid = np.abs(det) > 1e-10
    a, e1, e2, h, det = [v[valid] for v in (a, e1, e2, h, det)]
    inverse = 1/det
    # Conservative projected triangle index: query local faces instead of N*F.
    projected = vertices[:, 1:] - vertices[:, :1]*direction[1:]
    face_uv = projected[faces]
    uv_min, uv_max = face_uv.min(axis=1), face_uv.max(axis=1)
    origin, extent = projected.min(axis=0), np.maximum(np.ptp(projected,axis=0),1e-8)
    bins = min(96,max(8,int(math.sqrt(len(faces))/2)))
    indexed=defaultdict(list)
    lo=np.clip(np.floor((uv_min-origin)/extent*bins).astype(int),0,bins-1)
    hi=np.clip(np.floor((uv_max-origin)/extent*bins).astype(int),0,bins-1)
    original_valid=np.flatnonzero(valid)
    remap={int(old):i for i,old in enumerate(original_valid)}
    for i in original_valid:
        for u0 in range(lo[i,0],hi[i,0]+1):
            for v0 in range(lo[i,1],hi[i,1]+1):
                indexed[u0,v0].append(remap[int(i)])
    result = []
    for point in xyz:
        uv=point[1:]-point[0]*direction[1:]
        if np.any(uv<origin-1e-8) or np.any(uv>origin+extent+1e-8):
            result.append(False)
            continue
        loc=np.clip(np.floor((uv-origin)/extent*bins).astype(int),0,bins-1)
        candidates=indexed.get(tuple(loc),[])
        s = point-a[candidates]
        inv=inverse[candidates]
        u = inv*np.einsum('ij,ij->i', s, h[candidates])
        q = np.cross(s, e1[candidates])
        v = inv*(q@direction)
        t = inv*np.einsum('ij,ij->i', e2[candidates], q)
        hits = (u >= -1e-10) & (v >= -1e-10) & (u+v <= 1+1e-10) & (t > 1e-8)
        # Coincident edge hits count once. Oblique direction avoids grid-aligned faces.
        distances = np.sort(t[hits])
        unique = len(distances) and 1 + int(np.sum(np.diff(distances) > 1e-7))
        result.append(bool(unique % 2))
    return np.asarray(result, bool)


class DepositEngine:
    def __init__(self, root=ROOT):
        self.root = Path(root).resolve()

    def path(self, value):
        p = (self.root / value).resolve(strict=True)
        if not p.is_file() or not p.is_relative_to(self.root):
            raise ValueError('Input must be an existing file inside this project; copy supplied originals first')
        return p

    def profile_path(self, name):
        return self.root / 'runs/deposit-profiles' / identifier(name)

    def run_path(self, name):
        return self.root / 'runs/deposit-models' / identifier(name)

    def check_hashes(self, directory, hashes, skip=()):
        for name, expected in hashes.items():
            if name in skip:
                continue
            if sha(Path(directory)/name) != expected:
                raise ValueError(f'Pinned input/output changed: {name}; preserve this version and use a new ID')

    def inspect(self, spec):
        folder = self.profile_path(spec['profile_id'])
        conv = spec['conventions']
        if conv.get('length_unit') not in ('m', 'ft') or conv.get('dip') not in ('negative_down', 'positive_down'):
            raise ValueError('Explicit length unit and dip sign are required')
        if conv.get('azimuth') != 'clockwise_from_north' or not conv.get('evidence'):
            raise ValueError('Explicit azimuth convention and source evidence required; do not infer from sign/ranges')
        units = spec['element_units']
        if not units or any(u not in UNITS for u in units.values()):
            raise ValueError('Declare actual element units; use source_unit when not verified')
        if any(not re.fullmatch('[a-z][a-z0-9_]{0,17}', e) or e in ('hole_id', 'sample_id', 'sample_id_kind', 'from', 'to', 'depth_from', 'depth_to', 'source_line') or e.startswith(('raw_','flag_')) for e in units):
            raise ValueError('Use lowercase canonical element aliases such as cu, mapped to the original CU header in assay.fields; lowercase letter first, at most 18 characters, no reserved/raw_/flag_ names')
        required = {'collar': ('hole_id', 'x', 'y', 'z'), 'survey': ('hole_id', 'depth', 'dip', 'azimuth'),
                    'assay': ('hole_id', 'from', 'to'), 'lithology': ('hole_id', 'from', 'to', 'lithology')}
        if set(spec['tables']) not in ({'collar','survey','assay'}, set(required)):
            raise ValueError('Provide collar, survey, assay and optionally actual lithology')
        sources = {}
        for kind, desc in spec['tables'].items():
            p = self.path(desc['path'])
            if p.suffix.lower() != '.csv':
                raise ValueError('This stage accepts CSV. Use existing intake tools to inspect XLSX before creating CSV working views')
            sources[kind] = {'path': str(p), 'sha256': sha(p)}
        if folder.exists():
            old = load(folder/'profile.json')
            if old['spec'] != spec or old['sources'] != sources:
                raise ValueError('Profile ID already binds different inputs; use a new profile ID')
            self.check_hashes(folder, old['files'])
            return dict(profile_id=spec['profile_id'], profile_sha256=sha(folder/'profile.json'),
                        summary=old['summary'], ready=old['ready'], reused=True, evidence=str(folder))
        folder.mkdir(parents=True)
        (folder/'source').mkdir()
        scale = 1 if conv['length_unit'] == 'm' else .3048
        sign = 1 if conv['dip'] == 'negative_down' else -1
        tables, issues = {}, []
        for kind, desc in spec['tables'].items():
            raw_path = Path(sources[kind]['path'])
            shutil.copyfile(raw_path, folder/'source'/f'{kind}.csv')
            fields = desc['fields']
            if any(k not in fields for k in required[kind]) or (kind == 'assay' and any(e not in fields for e in units)):
                raise ValueError(f'{kind}: mapping omits required meanings or declared elements')
            rows = csvread(raw_path)
            if not rows or any(col not in rows[0] for col in fields.values()):
                raise ValueError(f'{kind}: mapped source column absent or empty table')
            canonical = []
            for line, raw in enumerate(rows, 2):
                item = {k: raw[v].strip() for k,v in fields.items()}
                hole = item['hole_id']
                if not hole or len(hole)>32 or any(c in hole for c in '\t\r\n'):
                    raise ValueError(f'{kind} line {line}: invalid/missing hole identity')
                row = dict(hole_id=hole, source_line=line)
                if kind == 'collar':
                    row.update({k:number(item[k], f'{kind} line {line} {k}')*scale for k in 'xyz'})
                    row['max_depth'] = number(item['max_depth'], 'max_depth')*scale if item.get('max_depth') else None
                    row['hole_path'] = 'CURVED'
                elif kind == 'survey':
                    row.update(depth=number(item['depth'],'depth')*scale,
                               dip=number(item['dip'],'dip')*sign, azimuth=number(item['azimuth'],'azimuth'))
                    if row['depth']<0 or not -90<=row['dip']<=90 or not 0<=row['azimuth']<=360:
                        raise ValueError(f'Survey line {line}: depth or angle outside declared range')
                else:
                    row.update(depth_from=number(item['from'],'from')*scale, depth_to=number(item['to'],'to')*scale)
                    if not 0<=row['depth_from']<row['depth_to']:
                        raise ValueError(f'{kind} line {line}: invalid interval')
                    if kind == 'lithology':
                        row['lithology'] = item['lithology']
                    else:
                        row['sample_id'] = item.get('sample_id') or f'source-assay-row-{line}'
                        row['sample_id_kind'] = 'source_supplied' if item.get('sample_id') else 'technical_source_row'
                        for e in units:
                            raw_value = item[e]
                            row['raw_'+e] = raw_value
                            if raw_value.casefold() in MISSING or raw_value in spec.get('missing_sentinels',{}).get(e,[]):
                                value, flag = None, 'missing'
                            elif re.fullmatch(r'[<>]=?\s*[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?', raw_value):
                                value, flag = None, 'qualified_excluded'
                            else:
                                value, flag = number(raw_value, f'assay line {line} {e}'), 'exact'
                                if value < 0:
                                    raise ValueError(f'Assay line {line} {e}: negative value needs source-declared sentinel semantics')
                                if units[e]=='percent' and value>100:
                                    raise ValueError(f'Assay line {line} {e}: percent exceeds 100')
                            row[e], row['flag_'+e] = value, flag
                canonical.append(row)
            tables[kind] = canonical
        collars = {r['hole_id']:r for r in tables['collar']}
        if len(collars) != len(tables['collar']):
            raise ValueError('Duplicate collar hole identity')
        bysurvey, limit = defaultdict(list), defaultdict(float)
        for kind, rows in tables.items():
            seen, previous = set(), {}
            for r in sorted(rows, key=lambda r:(r['hole_id'],r.get('depth_from',r.get('depth',0)))):
                h = r['hole_id']
                if h not in collars:
                    raise ValueError(f'{kind}: orphan hole {h}')
                if kind == 'survey':
                    key=(h,r['depth'])
                    if key in seen:
                        raise ValueError(f'Duplicate survey depth: {h}')
                    bysurvey[h].append(r)
                    limit[h]=max(limit[h],r['depth'])
                elif kind in ('assay','lithology'):
                    key=(h,r['depth_from'],r['depth_to'])
                    if key in seen or r['depth_from'] < previous.get(h,-1)-1e-7:
                        raise ValueError(f'{kind}: duplicate/overlapping interval at source row {r["source_line"]}')
                    previous[h]=r['depth_to']
                    limit[h]=max(limit[h],r['depth_to'])
                else:
                    key=h
                seen.add(key)
        for h,c in collars.items():
            if not bysurvey[h]:
                raise ValueError(f'Hole {h} has no real survey; do not fabricate vertical measurements')
            if c['max_depth'] is None:
                c['max_depth']=limit[h]
                c['depth_limit_kind']='maximum_observation_coverage_not_EOH'
            else:
                c['depth_limit_kind']='source_declared'
                if c['max_depth'] < limit[h]-1e-6:
                    raise ValueError(f'Observation exceeds declared depth of hole {h}')
        summary = {'name':spec['name'], 'counts':{k:len(v) for k,v in tables.items()},
            'holes':len(collars), 'element_units':units,
            'assay_flags':{e:dict(Counter(r['flag_'+e] for r in tables['assay'])) for e in units},
            'sample_identity':dict(Counter(r['sample_id_kind'] for r in tables['assay'])),
            'depth_limits':dict(Counter(r['depth_limit_kind'] for r in tables['collar'])),
            'single_station_holes':[h for h,v in bysurvey.items() if len(v)==1],
            'intervals_beyond_last_survey':sum(r['depth_to']>bysurvey[r['hole_id']][-1]['depth']+1e-7 for r in tables['assay']),
            'lithology_present':'lithology' in tables, 'density':'NOT_PROVIDED_NOT_ESTIMATED',
            'coordinate_conventions':conv, 'provenance':spec['provenance'],
            'professional_readiness':False,
            'limits':['Structural checks do not certify geology, assay QAQC or licence entitlement.',
                      'Estimate samples must be bracketed by real survey stations; no tail/single-station observations invented.',
                      'Absent lithology requires an explicitly sourced closed interpretation.',
                      'No density means no tonnes or contained metal.']}
        save(folder/'canonical.json',tables)
        for kind,rows in tables.items():
            csvwrite(folder/f'{kind}.csv',list(rows[0]),rows)
        hashes={str(p.relative_to(folder)):sha(p) for p in folder.rglob('*') if p.is_file()}
        profile=dict(schema='deposit-profile/v1',created_at=now(),spec=spec,sources=sources,
                     files=hashes,summary=summary,issues=issues,ready=True)
        save(folder/'profile.json',profile)
        return dict(profile_id=spec['profile_id'],profile_sha256=sha(folder/'profile.json'),
                    summary=summary,ready=True,evidence=str(folder))

    def read_profile(self, profile_id, expected, source_check=True):
        folder=self.profile_path(profile_id)
        if sha(folder/'profile.json')!=expected:
            raise ValueError('Profile digest differs from the inspected receipt')
        p=load(folder/'profile.json')
        self.check_hashes(folder,p['files'])
        if source_check:
            for item in p['sources'].values():
                if sha(item['path'])!=item['sha256']:
                    raise ValueError('Original input changed since inspection; use a new profile ID')
        return folder,p,load(folder/'canonical.json')

    def plan(self, args):
        folder,p,tables=self.read_profile(args['profile_id'],args['profile_sha256'])
        run=self.run_path(args['run_id'])
        if run.exists():
            if (run/'plan.json').exists() and load(run/'plan.json')['request']==args:
                existing=load(run/'plan.json')
                self.check_hashes(run,existing['input_files'],skip=existing.get('mutable_native_inputs',('database/deposit.mdb',)) if (run/'launch.json').exists() else ())
                return dict(run_id=run.name,plan_sha256=sha(run/'plan.json'),state=load(run/'job.json')['state'],reused=True)
            raise ValueError('Run already exists or preparation was interrupted; preserve it and choose a new run ID')
        config=args['parameters']
        estimator_settings(config)
        for k in ('cell_size_m','composite_length_m','radius_m','power'):
            if not math.isfinite(config[k]) or config[k]<=0:
                raise ValueError('Positive finite model parameter required: '+k)
        if not 1<=config['minimum_samples']<=config['maximum_samples']<=100 or not 1<=config['per_hole']<=config['maximum_samples']:
            raise ValueError('Invalid finite neighbourhood counts')
        if not 1<=config['minimum_holes']<=config['maximum_samples'] or not 0<config['minimum_coverage_fraction']<=1:
            raise ValueError('Invalid minimum holes or composite coverage')
        if config.get('cap') is not None and (not math.isfinite(config['cap']) or config['cap']<=0):
            raise ValueError('Cap must be an explicit positive finite value')
        element=args['element']
        if element not in p['spec']['element_units']:
            raise ValueError('Selected element was not declared/checked')
        collars={r['hole_id']:r for r in tables['collar']}
        surveys=defaultdict(list)
        for r in tables['survey']:
            surveys[r['hole_id']].append(r)
        for values in surveys.values():
            values.sort(key=lambda r:r['depth'])
        interpretation=args['interpretation']
        if not interpretation.get('evidence'):
            raise ValueError('Interpretation needs explicit source/hypothesis evidence')
        contacts=None
        if interpretation['kind']=='imported_mesh':
            mesh_path=self.path(interpretation['path'])
            mesh=read_mesh(mesh_path,interpretation['length_unit'])
            mesh_source={'path':str(mesh_path),'sha256':sha(mesh_path)}
        elif interpretation['kind']=='contact_loft':
            if 'lithology' not in tables or not interpretation.get('codes'):
                raise ValueError('Contact loft requires real lithology intervals and explicit correlated codes')
            selected=defaultdict(list)
            for r in tables['lithology']:
                if r['lithology'] in interpretation['codes']:
                    selected[r['hole_id']].append(r)
            if len(selected)<3 or any(len(v)!=1 for v in selected.values()):
                raise ValueError('Contact hypothesis needs >=3 holes and exactly one correlated interval per hole; repeated lenses need interpretation')
            contacts=[]
            for h,rows in sorted(selected.items()):
                r=rows[0]
                if len(surveys[h])<2 or r['depth_from']<surveys[h][0]['depth'] or r['depth_to']>surveys[h][-1]['depth']:
                    raise ValueError('Contact outside measured survey support')
                contacts.append(dict(hole_id=h,from_m=r['depth_from'],to_m=r['depth_to'],
                    start_xyz=list(desurvey(collars[h],surveys[h],r['depth_from'],arc_linear_below_radians=.001)[:3]),
                    end_xyz=list(desurvey(collars[h],surveys[h],r['depth_to'],arc_linear_below_radians=.001)[:3])))
            built=build_mesh(contacts,collars,surveys)
            mesh=mesh_checks(built['points'],built['faces'])
            mesh_source=None
        else:
            raise ValueError('Interpretation must be imported_mesh or contact_loft')
        samples,support=composite(tables['assay'],collars,surveys,element,config,contacts)
        if not samples:
            raise ValueError('No exact-grade composites have sufficient measured survey/sample support')
        mask=inside_mesh([s['xyz'] for s in samples],mesh)
        samples=[s for s,ok in zip(samples,mask) if ok]
        if len({s['hole_id'] for s in samples})<config['minimum_holes']:
            raise ValueError('Too few informing holes inside the declared interpretation')
        cell=config['cell_size_m']
        lower=np.floor(np.asarray(mesh['bounds_m'][0])/cell)*cell
        upper=np.ceil(np.asarray(mesh['bounds_m'][1])/cell)*cell
        grid=np.rint((upper-lower)/cell).astype(int)
        if np.any(grid<1) or np.prod(grid)>1_000_000:
            raise ValueError('Choose a supported finite grid of 1..1,000,000 base cells')
        run.mkdir(parents=True)
        (run/'database').mkdir()
        (run/'input').mkdir()
        shutil.copyfile(folder/'profile.json',run/'input/profile.json')
        shutil.copyfile(folder/'canonical.json',run/'input/canonical.json')
        save(run/'request.json',args)
        save(run/'mesh.json',mesh)
        save(run/'composites.json',samples)
        save(run/'support.json',support)
        if mesh_source:
            shutil.copyfile(mesh_source['path'],run/'input'/('interpretation'+Path(mesh_source['path']).suffix))
        write_geometry(run,mesh)
        write_database(run,tables,p['spec']['element_units'])
        hole_codes={h:i+1 for i,h in enumerate(sorted(collars))}
        with (run/'points1.str').open('x',encoding='ascii',newline='\n') as stream:
            stream.write('points,,Checked composite working points,\n0,0,0,0,0,0,0\n')
            for s in samples:
                x,y,z=s['xyz']
                stream.write(f'1,{y:.9f},{x:.9f},{z:.9f},{s["grade"]:.12g},{hole_codes[s["hole_id"]]}\n')
            stream.write('0,0,0,0,\n0,0,0,0,END\n')
        save(run/'hole_codes.json',hole_codes)
        csvwrite(run/'composites.csv',['hole_id','from_m','to_m','grade','length_m','coverage','x','y','z','source_rows'],
            [dict(hole_id=s['hole_id'],from_m=s['from_m'],to_m=s['to_m'],grade=s['grade'],length_m=s['length_m'],
                  coverage=s['coverage'],x=s['xyz'][0],y=s['xyz'][1],z=s['xyz'][2],source_rows=';'.join(map(str,s['source_rows']))) for s in samples])
        with (run/'trajectory_requests.tsv').open('x',encoding='utf8',newline='\n') as stream:
            for h,stations in sorted(surveys.items()):
                # Actual station depths and within-survey midpoints; no extrapolation.
                depths=sorted({r['depth'] for r in stations}|{(a['depth']+b['depth'])/2 for a,b in zip(stations,stations[1:])})
                for depth in depths:
                    stream.write(f'{h}\t{depth:.12g}\n')
        write_model_macros(run,lower,upper,config)
        shutil.copyfile(self.root/'surpac/experiments/deposit_workflow.tcl',run/'replay.tcl')
        native_defaults=isolate_native_config(run/'defaults-display.ssi',self.root)
        for name in IMPLEMENTATION:
            destination=run/'input/implementation'/name
            destination.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(self.root/name,destination)
        db_result=subprocess.run([PS,'-NoProfile','-ExecutionPolicy','Bypass','-File',str(self.root/'tools/create_deposit_database.ps1'),
            '-RunDirectory',str(run)],cwd=self.root,capture_output=True,text=True,encoding='utf8',errors='replace',creationflags=subprocess.CREATE_NO_WINDOW)
        (run/'database-create.log').write_text(db_result.stdout+'\n'+db_result.stderr,encoding='utf8')
        if db_result.returncode:
            raise ValueError('Database preparation failed; see '+str(run/'database-create.log'))
        try:
            expected_counts=json.loads(db_result.stdout.strip().lstrip('\ufeff'))
        except ValueError as error:
            raise ValueError('Database creator returned non-JSON output. The database may already be committed; preserve this preparation directory, inspect database-create.log, and use a fresh run ID after correction. No Surpac launch occurred.') from error
        files={f.relative_to(run).as_posix():sha(f) for f in run.rglob('*') if f.is_file()}
        plan=dict(schema='deposit-plan/v1',recipe=RECIPE,created_at=now(),request=args,
            profile_sha256=args['profile_sha256'],summary=p['summary'],mesh_source=mesh_source,
            source_files=p['sources'],expected_database_counts=expected_counts,native_defaults=native_defaults,
            expected_volume_m3=mesh['volume_m3'],composites=len(samples),informing_holes=len({s['hole_id'] for s in samples}),
            support=support,base_grid_shape=grid.tolist(),native_exe_sha256=sha(EXE),
            implementation_sha256={f:sha(self.root/f) for f in IMPLEMENTATION},
            input_files=files,mutable_native_inputs=['database/deposit.mdb','defaults-display.ssi']+native_defaults['mutable_native_files'],
            driver_override_env={'SURPAC2_PICTURE':'msw/window0'},startup_defaults='defaults-display.ssi',
            startup_translate=native_defaults['startup_translate'])
        save(run/'plan.json',plan)
        save(run/'job.json',dict(run_id=run.name,state='PREPARED',created_at=now(),plan_sha256=sha(run/'plan.json')))
        return dict(run_id=run.name,state='PREPARED',plan_sha256=sha(run/'plan.json'),
            summary={k:plan[k] for k in ('composites','informing_holes','support','base_grid_shape','expected_volume_m3')},
            parameters=config,element_unit=p['spec']['element_units'][element],native_not_started=True,evidence=str(run))

    def submit(self, args):
        run=self.run_path(args['run_id'])
        if sha(run/'plan.json')!=args['plan_sha256']:
            raise ValueError('Exact reviewed plan hash required')
        job=load(run/'job.json')
        if (run/'launch.json').exists() or job['state']!='PREPARED':
            return self.status(args['run_id'])
        plan=load(run/'plan.json')
        self.check_hashes(run,plan['input_files'])
        self.check_hashes(self.root,plan['implementation_sha256'])
        self.read_profile(plan['request']['profile_id'],plan['profile_sha256'])
        if plan['mesh_source'] and sha(plan['mesh_source']['path'])!=plan['mesh_source']['sha256']:
            raise ValueError('Interpretation changed after planning')
        token=uuid4().hex
        acquire_native_lock(self.root,dict(run_id=run.name,recipe=RECIPE,token=token,plan_sha256=args['plan_sha256']))
        job.update(state='LAUNCHING',submitted_at=now(),lock_token=token)
        try:
            atomic_write_json(run/'job.json',job)
        except Exception:
            release_native_lock(self.root,run.name,token)
            raise
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                launch(run)
            launched=load(run/'launch.json')
            job.update(state='RUNNING',pid=launched['pid'])
            if 'pid_start_time' in launched:
                job['pid_start_time']=launched['pid_start_time']
        except Exception as error:
            job.update(state='UNKNOWN_REQUIRES_RECONCILIATION' if (run/'launch.json').exists() else 'FAILED',error=str(error))
        atomic_write_json(run/'job.json',job)
        if job['state']=='FAILED':
            release_native_lock(self.root,run.name,token)
        return job

    def status(self, run_id):
        run=self.run_path(run_id)
        job=load(run/'job.json')
        if sha(run/'plan.json')!=job['plan_sha256']:
            raise ValueError('Job plan was changed')
        plan=load(run/'plan.json')
        self.check_hashes(run,plan['input_files'],skip=plan['mutable_native_inputs'] if (run/'launch.json').exists() else ())
        if job['state']=='SUCCEEDED':
            self.check_hashes(run,load(run/'verified.json')['output_sha256'])
        if job['state'] in TERMINAL_JOBS:
            release_native_lock(self.root,run.name,job.get('lock_token'))
        if job['state']=='SUCCEEDED':
            return job
        receipt={}
        if (run/'native_receipt.tsv').exists():
            for line in (run/'native_receipt.tsv').read_text(encoding='utf8').splitlines():
                if '\t' in line:
                    k,v=line.split('\t',1)
                    receipt[k]=v
        verification_revision=hashlib.sha256(json.dumps({name:sha(ROOT/name) for name in (
            'tools/deposit_workflow.py','tools/read_deposit_database_nulls.ps1',
            'tools/deposit_estimator_macros.py','src/surpac_bridge/trajectory.py',
            'src/surpac_bridge/geostat.py')},sort_keys=True).encode()).hexdigest()
        if job['state'] in ('FAILED','CANCELLED') and not (receipt.get('state')=='completed' and job.get('error','').startswith('Independent native verification:')):
            return job
        if job['state']=='PREPARED':
            self.check_hashes(self.root,plan['implementation_sha256'])
        if receipt.get('state')=='completed':
            if job.get('verification_revision')==verification_revision and job['state']=='VERIFICATION_FAILED':
                return job
            job['verification_revision']=verification_revision
            job['native_state']='COMPLETED'
            job['stage']='completed'
            try:
                result=verify_native(run,plan,receipt)
                save(run/'verified.json',result)
                job.update(state='SUCCEEDED',verified_at=now(),checks=str(run/'verified.json'),result=result['result'])
                job.pop('error',None)
            except Exception as error:
                job.update(state='VERIFICATION_FAILED',error='Independent native verification: '+str(error))
        elif receipt.get('state') in ('failed','cancelled'):
            job.update(state=receipt['state'].upper(),error=receipt.get('error'),stage=receipt.get('stage'))
        elif job['state'] in ('PREPARED','FAILED','CANCELLED'):
            return job
        else:
            # A launcher can exit after its atomic marker and before updating
            # job.json. Recover only the PID from this job's exact launch plan.
            if not job.get('pid') and (run/'launch.json').exists():
                launched=load(run/'launch.json')
                if launched.get('pid') and launched.get('plan_sha256')==job['plan_sha256']:
                    job['pid']=launched['pid']
                    if 'pid_start_time' in launched:
                        job['pid_start_time']=launched['pid_start_time']
            start_time = job.get('pid_start_time')
            if (job.get('pid') and ('pid_start_time' not in job or start_time is not None)
                    and process_generation_alive(job['pid'], start_time) is True):
                job.update(state='RUNNING',stage=receipt.get('stage'))
            else:
                job.update(state='UNKNOWN_REQUIRES_RECONCILIATION',stage=receipt.get('stage'),
                           error='No completed native receipt or confirmed live process; do not replay this ID')
        atomic_write_json(run/'job.json',job)
        if job['state'] in TERMINAL_JOBS:
            release_native_lock(self.root,run.name,job.get('lock_token'))
        return job

    def report(self,args):
        job=self.status(args['run_id'])
        if job['state']!='SUCCEEDED':
            raise ValueError('Report requires actual native SUCCEEDED and unchanged verified artifacts')
        run=self.run_path(args['run_id'])
        dest=run/'reports'/identifier(args['report_id'])
        if dest.exists():
            self.check_hashes(dest,load(dest/'manifest.json')['files'])
            return dict(run_id=run.name,report=str(dest/'report.md'),data=str(dest/'result.json'),reused=True)
        dest.mkdir(parents=True)
        plan=load(run/'plan.json')
        proof=load(run/'verified.json')
        save(dest/'result.json',dict(plan_sha256=sha(run/'plan.json'),result=proof['result'],
            parameters=plan['request']['parameters'],interpretation=plan['request']['interpretation'],
            input=plan['summary'],support=plan['support'],checks=proof['checks']))
        shutil.copyfile(run/'composites.csv',dest/'informing-composites.csv')
        artifacts={str(f.relative_to(run)):dict(bytes=f.stat().st_size,sha256=sha(f))
                   for f in run.rglob('*') if f.is_file() and f.suffix.lower() in ('.mdl','.ddb','.mdb','.str','.dtm','.csv','.tsv') and not f.is_relative_to(dest) and not f.is_relative_to(run/'native-config')}
        save(dest/'native-artifacts.json',artifacts)
        r=proof['result']
        checked=proof['checks']
        tie_count=checked.get('equal_distance_ambiguous_cells',0)
        tie_note=(f'其中 {tie_count} 个核验位置存在等距样品选择歧义：只在相同搜索约束下，'
                  '枚举距离相等的合法样品组合，同时核对品位、样品数、孔数、最近/平均距离、方差及负权重数。'
                  '没有改变参数或放宽容差；这些组合是数值相容的见证，并未直接读出原生估值器实际采用的样品身份。'
                  if tie_count else '独立数值核验没有用到等距样品选择的替代见证。')
        text=f'''# {plan['summary']['name']}：Surpac 条件模型与品位估值

真实 Surpac 2020 作业已保存、重开并通过本报告列出的独立核验。此处的成功范围是数据与软件工程链，不构成矿产资源量、储量或经济评价。

源资料：{plan['summary']['provenance']}

原始表记录数：{plan['summary']['counts']}；孔数 {plan['summary']['holes']}。元素 **{plan['request']['element']}**，单位 **{r['grade_unit']}**。坐标与测斜约定：{plan['summary']['coordinate_conventions']}。

解释：{plan['request']['interpretation']}。输入解释不等于测得地质事实；联系多个钻孔的几何是假设。保留原件与所有解释版本。

参数：{plan['request']['parameters']}。组合样 {plan['composites']} 条，实际参与孔 {plan['informing_holes']} 个。只采用由输入中已有测斜站夹持的区间；未补造测斜站。输入若为合成测试资料，结果也仅用于软件测试。支持筛选：{plan['support']}。

原生闭合实体体积约 {r['solid_volume_m3']:.3f} m³；原生块体部分体积约 {r['block_fraction_volume_m3']:.3f} m³，后者为离散近似。得到品位的部分体积覆盖率 {r['estimated_volume_coverage']:.2%}；覆盖部分的体积加权平均品位 {r['volume_weighted_grade']} {r['grade_unit']}。未估块保留缺失，未用均值填满模型。

**密度缺失，因此吨位和金属量均为空值，不引用岩性常数补齐。** 化验 QAQC、实验室样号、原始编录、真实终孔深度、坐标基准等以输入声明为准；没有的资料不能由技术核验代替。未证明当前参数为地质上最优。

核验：保存并重开 {checked['saved_reopened_blocks']} 个块体，其中 {checked['independently_checked_estimator_cells']} 个估值块通过独立数值对照，最大品位误差 {checked['max_estimator_grade_error']:.9g} {r['grade_unit']}。独立核验还包括原生数据库记录内容、测斜轨迹、解释面完整拓扑、实体体积；普通克里金同时核对方差和负权重计数。详细回执和每个见证保存在 `result.json` 的 `checks` 中。

{tie_note} 参数和变异函数若只是明确提出的试验情景，不应称为已拟合或最优。

原生成果目录：`{run}`。`database/deposit.ddb` 与同目录 MDB 一起使用；`ore.str` 与 `ore.dtm` 一起使用；块模型是 `model.mdl`。报告的 `native-artifacts.json` 列出实际文件指纹，`informing-composites.csv` 可追查原表行。

恢复：原始 CSV 和原始解释从未覆盖。保留本作业，重新选择原始/前一解释分支或另建输入版本；不要把失败或未知作业同 ID 重发。后续资料用新 profile/run ID 做全量重建和版本比较，当前路线不宣称已实现任意矿区的局部重算。
'''
        (dest/'report.md').write_text(text,encoding='utf8')
        save(dest/'manifest.json',dict(run_id=run.name,plan_sha256=sha(run/'plan.json'),
            files={f.name:sha(f) for f in dest.iterdir() if f.is_file()}))
        return dict(run_id=run.name,report=str(dest/'report.md'),data=str(dest/'result.json'),
                    native_manifest=str(dest/'native-artifacts.json'),result=r)


def composite(assays,collars,surveys,element,config,contacts=None):
    length=config['composite_length_m']
    bins=defaultdict(list)
    contact_by_hole={c['hole_id']:(c['from_m'],c['to_m']) for c in contacts} if contacts is not None else None
    support=Counter()
    for row in assays:
        if row[element] is None:
            support['non_exact_or_missing_rows_excluded']+=1
            continue
        h=row['hole_id']; stations=surveys[h]
        if len(stations)<2:
            support['single_station_assay_rows_excluded']+=1
            continue
        a,b=max(row['depth_from'],stations[0]['depth']),min(row['depth_to'],stations[-1]['depth'])
        if contact_by_hole is not None:
            if h not in contact_by_hole:
                continue
            a,b=max(a,contact_by_hole[h][0]),min(b,contact_by_hole[h][1])
        support['assay_length_outside_selected_support_m']+=row['depth_to']-row['depth_from']-max(0,b-a)
        if b<=a+1e-9:
            continue
        for k in range(math.floor(a/length),math.ceil(b/length)):
            start,end=max(a,k*length),min(b,(k+1)*length)
            if end>start+1e-9:
                value=row[element] if config.get('cap') is None else min(row[element],config['cap'])
                bins[h,k].append((start,end,value,row['source_line']))
    result=[]
    for (h,k),pieces in sorted(bins.items()):
        coverage=sum(b-a for a,b,_,_ in pieces)
        if coverage/length+1e-8<config['minimum_coverage_fraction']:
            support['insufficient_coverage_composites_excluded']+=1
            continue
        a,b=k*length,(k+1)*length
        # A bin crossing a survey boundary is not evaluated outside that boundary.
        if a<surveys[h][0]['depth']-1e-8 or b>surveys[h][-1]['depth']+1e-8:
            support['boundary_bin_composites_excluded']+=1
            continue
        xyz=desurvey(collars[h],surveys[h],(a+b)/2,arc_linear_below_radians=.001)[:3]
        result.append(dict(hole_id=h,from_m=a,to_m=b,xyz=list(xyz),
            grade=sum((v*(end-start)) for start,end,v,_ in pieces)/coverage,
            length_m=coverage,coverage=coverage/length,source_rows=sorted({line for *_,line in pieces})))
    support['composites_before_geometry']=len(result)
    return result,dict(support)


def write_geometry(run,mesh):
    with (run/'geometry.tcl').open('x',encoding='ascii',newline='\n') as stream:
        stream.write('$swa SclCreateString string 1\n$string SclCreateSegment segment 0\n')
        for i,p in enumerate(mesh['points']):
            stream.write(f'$segment SclCreatePoint p({i}) {i}\n')
            for axis,value in zip('xyz',p):
                stream.write(f'$p({i}) SclSetValueByName {axis} {value:.12f}\n')
        stream.write('$swa SclCreateTriobject object 1\n$object SclCreateTrisolation solid 1\n')
        for i,face in enumerate(mesh['faces'],1):
            stream.write(f'$solid SclCreateTriangle triangle {i}\n')
            for k,p in enumerate(reversed(face)):
                stream.write(f'$triangle SclSetValueByName v{k} $p({p})\n')


def write_database(run,tables,units):
    kinds={'hole_id':('text',32),'sample_id':('text',100),'sample_id_kind':('text',32),
           'hole_path':('text',8),'depth_limit_kind':('text',64),'lithology':('text',200),'source_line':('integer',None)}
    schema=[]
    ddb=['DATABASE "deposit"','  TYPE "access2000"',f'  DB_SPECIFIC "directory={(run/"database").as_posix()}"']
    for name,rows in tables.items():
        columns=[]
        for field in rows[0]:
            kind,width=kinds.get(field,('text',100) if field.startswith(('raw_','flag_')) else ('double',None))
            if kind=='text' and any(len(str(r[field] or ''))>width for r in rows):
                raise ValueError('Source text exceeds declared native field width: '+field)
            columns.append(dict(name=field,kind=kind,**({'width':width} if width else {})))
        ddl='CREATE TABLE ['+name+'] ('+', '.join('['+c['name']+'] '+({'double':'DOUBLE','integer':'INTEGER','text':f'TEXT({c.get("width",100)})'}[c['kind']]) for c in columns)+')'
        schema.append(dict(name=name,ddl=ddl,columns=columns,rows=[[r[c['name']] for c in columns] for r in rows]))
        ddb.append('  TABLE '+name)
        for col in columns:
            typ={'double':'real(20,8)','integer':'integer(10)','text':f'character({col.get("width",100)})'}[col['kind']]
            ddb.extend(['    FIELD '+col['name'],'      TYPE '+typ,'      NULLS'])
        keys=['hole_id']+(['depth'] if name=='survey' else ['depth_from'] if name in ('assay','lithology') else [])
        ddb.extend(['    INDEX idx_'+name+' UNIQUE']+['      ASC '+k for k in keys])
        csvwrite(run/'input'/f'{name}.csv',list(rows[0]),rows)
    # Optional translation/style tables are not observations.
    for name,fields in {'translation':[('table_name',18),('field_name',18),('code',6),('num_equiv',0),('description',64)],
                       'styles':[('table_name',18),('field_name',18),('style_type',1),('code',20),('from_value',23),('to_value',23),
                                 ('graphics_colour',32),('plotting_colour',32),('graphics_pattern',5),('plotting_pattern',16),
                                 ('line_colour',32),('line_style',32),('line_weight',0),('marker_style',16),('marker_size',0)]}.items():
        cols=[dict(name=k,kind='text',width=w) if w else dict(name=k,kind='double') for k,w in fields]
        schema.append(dict(name=name,columns=cols,rows=[],ddl='CREATE TABLE ['+name+'] ('+', '.join(f'[{k}] '+(f'TEXT({w})' if w else 'DOUBLE') for k,w in fields)+')'))
        ddb.append('  TABLE '+name)
        for k,w in fields:
            ddb.extend(['    FIELD '+k,'      TYPE '+(f'character({w})' if w else 'real(20,8)'),'      NULLS'])
    (run/'database/deposit.ddb').write_text('\n'.join(ddb)+'\n',encoding='gb18030')
    with (run/'database_schema.tcl').open('x',encoding='ascii') as stream:
        stream.write('set databaseTables {\n')
        for name,rows in tables.items():
            stream.write('  '+name+' {'+' '.join(rows[0])+'}\n')
        stream.write('}\n')
    if 'lithology' in tables:
        (run/'database/lithology_present.flag').touch(exist_ok=False)
    save(run/'database_input.json',dict(database_rel_path='database/deposit.mdb',tables=schema))


def write_model_macros(run,lower,upper,config):
    create='''set status [SclFunction "BLOCK MODEL OPEN" {
  frm00906={{modname="model.mdl" use_const="N"}}
  frm20020={{}}
  frm20025={{description="Independent conditional engineering model" invoke_mode="" method="minMax" extentsType="N"
    xorg="@X0@" yorg="@Y0@" zorg="@Z0@" xext="@X1@" yext="@Y1@" zext="@Z1@"
    xblk="@CELL@" yblk="@CELL@" zblk="@CELL@" bearing="0" dip="0" plunge="0" xrot="" yrot="" zrot="" subBlockingType="None" save_audit="Y"}}
  frm20026={{moved="No" res=""}}
}]
if {$status != 0} {error "Fresh model creation failed: $status"}
set status [SclFunction "BM ADD ATTRIBUTE" {
  frm20150={{attributes=table {name type decimals bgv description} {
    {"grade" "float" "9" "-99" "Selected source element; see plan unit"}
    {"n_samples" "integer" "0" "-99" "Informing sample count"}
    {"n_holes" "integer" "0" "-99" "Informing hole count"}
    {"nearest" "float" "6" "-99" "Nearest sample metres"}
    {"avgdist" "float" "6" "-99" "Mean sample distance metres"}
    {"ore_fraction" "float" "9" "0" "Native partial volume fraction; approximate"}
    {"krigvar" "float" "9" "-99" "Ordinary kriging variance; grade unit squared"}
    {"negweights" "integer" "0" "-99" "Negative ordinary kriging weights"}
  }}}
}]
if {$status != 0} {error "Attribute creation failed: $status"}
'''
    for token,value in zip(('X0','Y0','Z0','X1','Y1','Z1'),[*lower,*upper]):
        create=create.replace('@'+token+'@',str(float(value)))
    create=create.replace('@CELL@',str(config['cell_size_m']))
    (run/'create.tcl').write_text(create,encoding='ascii')
    template=render_estimator(ROOT,config)
    (run/'estimate.tcl').write_text(template,encoding='ascii')


def match_native_estimate(point, samples, config, block, minimum_holes):
    """Check exported metrics, admitting only equal-distance search alternatives.

    An alternative is an admissible numeric witness, not recovered native sample
    identity. Predictions and cross-validation keep deterministic stable ordering.
    """
    def errors(predicted):
        if predicted['grade'] is None or predicted['holes'] < minimum_holes:
            return None
        values = dict(grade=abs(predicted['grade']-float(block['grade'])),
                      nearest=abs(predicted['nearest_distance_m']-float(block['nearest'])),
                      average_distance=abs(predicted['average_distance_m']-float(block['avgdist'])))
        if (predicted['samples'] != float(block['n_samples']) or predicted['holes'] != float(block['n_holes'])
                or any(values[key] > max(2e-5, abs(expected)*2e-6) for key, expected in
                       (('grade',predicted['grade']), ('nearest',predicted['nearest_distance_m']),
                        ('average_distance',predicted['average_distance_m'])))):
            return None
        if config['family'] == 'ok':
            values['variance'] = abs(float(block['krigvar'])-predicted['variance'])
            values['negative_weights'] = abs(float(block['negweights'])-predicted['negative_weights'])
            if values['variance'] > max(2e-5, abs(predicted['variance'])*2e-6) or values['negative_weights']:
                return None
        return values

    baseline = predict(point, samples, config)
    matched = errors(baseline)
    if matched is not None:
        return baseline, matched, None
    stats = {}
    for indices in equidistant_neighbourhoods(point, samples, config, stats=stats):
        if set(indices) == set(baseline['indices']):
            continue
        candidate = predict(point, samples, config, indices=indices)
        matched = errors(candidate)
        if matched is not None:
            witness = dict(block_index=block['block_index'], point=point,
                           baseline_indices=baseline['indices'], admissible_indices=candidate['indices'],
                           baseline_grade=baseline['grade'], matched_grade=candidate['grade'],
                           native_grade=float(block['grade']), metrics_error=matched,
                           actual_native_informing_ids_verified=False, search=dict(stats))
            return candidate, matched, witness
    raise ValueError(f'Independent estimate metrics differ at block {block["block_index"]}; '
                     f'no admissible equal-distance choice matched (search={stats})')


def verify_native(run,plan,receipt):
    defaults=plan.get('native_defaults')
    if defaults and sha(defaults['source'])!=defaults['sha256']:
        raise ValueError('Installed Surpac defaults changed since this job was prepared; preserve and reconcile global state')
    tables=load(run/'input/canonical.json')
    checks={}
    # SclGetValueByName projects Access numeric NULL to -1.0. Prove NULL from
    # the real MDB first, rather than treating an arbitrary negative value as NULL.
    database_before=sha(run/'database/deposit.mdb')
    null_reader=subprocess.run([PS,'-NoProfile','-ExecutionPolicy','Bypass','-File',
        str(ROOT/'tools/read_deposit_database_nulls.ps1'),'-RunDirectory',str(run)],
        cwd=ROOT,capture_output=True,text=True,encoding='utf8',errors='replace',creationflags=subprocess.CREATE_NO_WINDOW)
    if null_reader.returncode:
        raise ValueError('Read-only database NULL query failed: '+null_reader.stderr[-1200:])
    if database_before!=sha(run/'database/deposit.mdb'):
        raise ValueError('MDB bytes changed during read-only NULL validation; reconcile')
    null_readback=load(run/'database-null-readback.json')['null_source_lines']
    null_masks={e:set(map(int,values)) for e,values in null_readback.items()}
    for e in plan['summary']['element_units']:
        expected={r['source_line'] for r in tables['assay'] if r[e] is None}
        if null_masks.get(e)!=expected:
            raise ValueError('Actual MDB NULL row identities differ from source: '+e)
    checks['actual_database_null_rows']={e:len(v) for e,v in null_masks.items()}
    checks['native_numeric_null_projection']='-1.0 only where actual MDB IS NULL was independently verified by source_line'
    for name,expected in tables.items():
        actual=csvread(run/f'native_{name}.csv')
        if len(actual)!=len(expected) or int(receipt['rows_'+name])!=len(expected):
            raise ValueError('Native table count differs: '+name)
        keys=lambda r:(r['hole_id'],int(r['source_line']))
        actual.sort(key=keys)
        for exp,got in zip(sorted(expected,key=keys),actual):
            if set(exp)!=set(got):
                raise ValueError('Native table columns differ: '+name)
            for field in got:
                target=exp[field]
                if target is None:
                    proved_native_null=(name=='assay' and field in null_masks and exp['source_line'] in null_masks[field]
                                        and got[field] in ('-1','-1.0'))
                    if got[field].casefold() not in MISSING and not proved_native_null:
                        raise ValueError(f'Native NULL changed: {name}/{field}/{exp["source_line"]}: {got[field]}')
                elif isinstance(target,(int,float)):
                    if abs(number(got[field],field)-target)>max(2e-7,abs(target)*2e-12):
                        raise ValueError(f'Native value differs: {name}/{field}/{exp["source_line"]}')
                elif str(target)!=got[field]:
                    raise ValueError(f'Native identity/raw text differs: {name}/{field}/{exp["source_line"]}')
        checks[name+'_records']=len(expected)
    collars={r['hole_id']:r for r in tables['collar']}
    surveys=defaultdict(list)
    for r in tables['survey']:
        surveys[r['hole_id']].append(r)
    errors=[]
    trajectories=csvread(run/'trajectory.csv')
    for r in trajectories:
        xyz=desurvey(collars[r['hole_id']],surveys[r['hole_id']],float(r['depth']),arc_linear_below_radians=.001)[:3]
        errors.append(float(np.linalg.norm(np.asarray(xyz)-[float(r[a]) for a in 'xyz'])))
    if len(trajectories)!=int(receipt['trajectory_points']) or not errors or max(errors)>.01:
        raise ValueError(f'Native trajectory mismatch: {max(errors) if errors else "no points"}')
    checks.update(trajectory_points=len(errors),max_trajectory_xyz_error_m=max(errors))
    mesh=load(run/'mesh.json')
    native_faces=csvread(run/'triangles.csv')
    if len(native_faces)!=len(mesh['faces']):
        raise ValueError('Reopened DTM triangle count differs')
    from scipy.spatial import cKDTree
    native_vertices=np.asarray([[[float(r[f'{a}{i}']) for a in 'xyz'] for i in range(3)] for r in native_faces])
    distances,indexes=cKDTree(np.asarray(mesh['points'])).query(native_vertices.reshape(-1,3))
    expected_geometry=Counter(tuple(sorted(f)) for f in mesh['faces'])
    got_geometry=Counter(tuple(sorted(f)) for f in indexes.reshape(-1,3))
    if distances.max()>1e-5 or expected_geometry!=got_geometry or len(set(indexes.tolist()))!=len(mesh['points']):
        raise ValueError('Native reopened mesh coordinates/topology differ')
    native_volume=abs(float(receipt['deposit_solid_1_native_volume']))
    if abs(native_volume-mesh['volume_m3'])>max(.01,mesh['volume_m3']*1e-6):
        raise ValueError('Native solid volume differs from independent closed-mesh volume')
    checks.update(reopened_triangles=len(native_faces),native_closure=receipt['deposit_solid_1_closure'],
                  maximum_saved_mesh_xyz_error_m=float(distances.max()),complete_face_topology_match=True,
                  solid_volume_relative_error=abs(native_volume/mesh['volume_m3']-1))
    blocks=csvread(run/'blocks.csv'); reread=csvread(run/'blocks_reread.csv')
    if not blocks or len(blocks)!=len(reread) or int(receipt['reread_blocks'])!=len(blocks):
        raise ValueError('Saved/reopened block count differs')
    for a,b in zip(blocks,reread):
        if a.keys()!=b.keys() or any(abs(float(a[k])-float(b[k]))>max(1e-7,abs(float(a[k]))*1e-7) for k in a):
            raise ValueError('Saved/reopened block values differ')
    samples=load(run/'composites.json')
    cfg=plan['request']['parameters']
    predict_cfg=prediction_settings(cfg)
    estimator=estimator_settings(cfg)
    estimated=[b for b in blocks if float(b['grade'])!=-99]
    if not estimated:
        raise ValueError('Native estimator produced no qualified grade cells')
    selected=[estimated[i] for i in sorted(set(np.linspace(0,len(estimated)-1,min(64,len(estimated)),dtype=int)))]
    grade_errors=[]; variance_errors=[]; negative_weight_errors=[]; tie_witnesses=[]
    for b in selected:
        predicted, errors, witness=match_native_estimate([float(b['_'+a+'cen']) for a in 'xyz'],
                                                       samples,predict_cfg,b,cfg['minimum_holes'])
        if witness:
            tie_witnesses.append(witness)
        grade_errors.append(errors['grade'])
        if estimator['method']=='ordinary_kriging':
            variance_errors.append(errors['variance']);negative_weight_errors.append(errors['negative_weights'])
    volumes=[]; covered=[]
    for b in blocks:
        fraction=float(b['ore_fraction'])
        if not 0<=fraction<=1.000001:
            raise ValueError('Invalid native partial fraction')
        volume=math.prod(float(b['_'+a+'ext']) for a in 'xyz')*fraction
        volumes.append(volume)
        if float(b['grade'])!=-99:
            if int(float(b['n_holes']))<cfg['minimum_holes']:
                raise ValueError('Single-hole output mask not applied')
            covered.append((volume,float(b['grade'])))
    total=sum(volumes); est_volume=sum(v for v,g in covered)
    if total<=0 or est_volume<=0:
        raise ValueError('No estimated partial volume')
    checks.update(saved_reopened_blocks=len(blocks),estimated_cells=len(estimated),
                  independently_checked_estimator_cells=len(selected),max_estimator_grade_error=max(grade_errors),
                  equal_distance_choice_witnesses=tie_witnesses,
                  equal_distance_ambiguous_cells=len(tie_witnesses),
                  informing_sample_identity_verified=False,
                  native_partial_volume_relative_to_solid=total/native_volume)
    if estimator['method']=='idw':
        checks.update(independently_checked_idw_cells=len(selected),max_idw_grade_error=max(grade_errors))
    else:
        checks.update(max_kriging_variance_error=max(variance_errors),negative_weight_count_errors=sum(negative_weight_errors))
    result=dict(solid_volume_m3=native_volume,block_fraction_volume_m3=total,
                estimated_volume_coverage=est_volume/total,
                volume_weighted_grade=sum(v*g for v,g in covered)/est_volume,
                grade_unit=plan['summary']['element_units'][plan['request']['element']],
                mass_tonnes=None,contained_metal=None,density=None,professional_resource_estimate=False,
                estimation_method=estimator['method'],anisotropy=estimator['anisotropy'],variogram=estimator['variogram'])
    verifier_files=('tools/deposit_workflow.py','tools/read_deposit_database_nulls.ps1','tools/deposit_estimator_macros.py',
                    'src/surpac_bridge/trajectory.py','src/surpac_bridge/geostat.py')
    verifier_hashes={name:sha(ROOT/name) for name in verifier_files}
    verification_copy=run/'verification'/hashlib.sha256(json.dumps(verifier_hashes,sort_keys=True).encode()).hexdigest()[:16]
    for name in verifier_files:
        destination=verification_copy/name
        destination.parent.mkdir(parents=True,exist_ok=True)
        if destination.exists():
            if sha(destination)!=verifier_hashes[name]:
                raise ValueError('Existing verifier snapshot changed')
        else:
            shutil.copyfile(ROOT/name,destination)
    outputs={f.relative_to(run).as_posix():sha(f) for f in run.rglob('*') if f.is_file()
             and not f.is_relative_to(run/'reports') and f.relative_to(run).as_posix() not in plan['input_files']
             and f.name not in ('job.json','launch.json','surpac.stdout.log','surpac.stderr.log','verified.json','plan.json')}
    outputs['database/deposit.mdb']=sha(run/'database/deposit.mdb')
    return dict(schema='deposit-native-proof/v2',verified_at=now(),checks=checks,result=result,
                verifier_sha256=verifier_hashes,native_implementation_sha256=plan['implementation_sha256'],output_sha256=outputs)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['inspect','plan','submit','status','report'])
    parser.add_argument('--arguments-file',required=True)
    options=parser.parse_args()
    try:
        engine=DepositEngine()
        args=load(engine.path(options.arguments_file))
        result=engine.status(args['run_id']) if options.action=='status' else getattr(engine,options.action)(args)
        print(json.dumps(result,ensure_ascii=False,allow_nan=False))
        return 0
    except Exception as error:
        print(json.dumps(dict(error=str(error),type=type(error).__name__),ensure_ascii=False))
        return 2


if __name__=='__main__':
    raise SystemExit(main())
