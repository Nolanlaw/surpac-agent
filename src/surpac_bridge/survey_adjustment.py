"""Explicit local EN network data -> GNU Gama -> checked Surpac point files.

GNU Gama runs as a separate, optional program. No solver code or executable is
redistributed here. Observations carry their total standard deviations; this
adapter does not estimate instrument accuracy, centering errors or weights.
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import xml.etree.ElementTree as ET

GAMA_SHA256 = 'b1da1574d825765c1bfbb52e49b71fb22a0d9d6f51c9f5df21fa8e8fbe86e3f3'
GAMA_URL = 'https://ftp.gnu.org/gnu/gama/windows/qgama-2.08.zip'
NS = {'g': 'http://www.gnu.org/software/gama/gama-local-adjustment'}
IDENTIFIER = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,31}')
NUMERIC = (int, float)


def _finite(value, name, *, positive=False):
    if type(value) not in NUMERIC or not math.isfinite(value) or abs(value) > 1e9:
        raise ValueError('Supply a finite bounded number: ' + name)
    if positive and value <= 0:
        raise ValueError('Supply an explicit positive standard deviation or distance: ' + name)
    return float(value)


def validate_network(network):
    if not isinstance(network, dict) or set(network) != {
            'coordinate_convention', 'standard_deviation_evidence', 'stations', 'observations'}:
        raise ValueError('Use the documented network fields, with explicit coordinate and weight evidence')
    if network['coordinate_convention'] != 'LOCAL_METRE_EN_Z_UP':
        raise ValueError('This adapter requires declared local metre East/North and Z up; it does not transform a CRS')
    if (not isinstance(network['standard_deviation_evidence'], str)
            or not 1 <= len(network['standard_deviation_evidence'].strip()) <= 2048):
        raise ValueError('State the source of the total standard deviations; missing accuracy is not zero')
    stations, observations = network['stations'], network['observations']
    if not isinstance(stations, list) or not 3 <= len(stations) <= 200:
        raise ValueError('Supply 3..200 stations')
    if not isinstance(observations, list) or not 1 <= len(observations) <= 2000:
        raise ValueError('Supply 1..2000 explicit observations')
    ids, fixed = set(), []
    for row in stations:
        if not isinstance(row, dict) or set(row) != {'id','x','y','z','code','fixed_xy'}:
            raise ValueError('Each station needs id, x, y, z, code and fixed_xy')
        if (not isinstance(row['id'], str) or not IDENTIFIER.fullmatch(row['id'])
                or row['id'].casefold() in ids):
            raise ValueError('Use distinct station identifiers with at most32 ordinary ASCII characters')
        ids.add(row['id'].casefold())
        if row['code'] is not None and (not isinstance(row['code'], str)
                or not IDENTIFIER.fullmatch(row['code'])):
            raise ValueError('Use an explicit ordinary point code, or null when the code is missing')
        if type(row['fixed_xy']) is not bool:
            raise ValueError('fixed_xy must be an explicit boolean')
        for axis in ('x','y','z'):
            _finite(row[axis], axis)
        if row['fixed_xy']:
            fixed.append((row['x'], row['y']))
    if len(set(fixed)) < 2 or len(fixed) == len(stations):
        raise ValueError('Supply two distinct fixed XY stations and at least one station to adjust')
    actual_ids = {row['id'] for row in stations}
    for obs in observations:
        if not isinstance(obs, dict):
            raise ValueError('Each observation is a literal map')
        kind = obs.get('kind')
        if kind == 'horizontal_distance':
            fields = {'kind','from','to','value_m','sd_m'}
            references = ('from','to')
            _finite(obs.get('value_m'), 'value_m', positive=True)
            _finite(obs.get('sd_m'), 'sd_m', positive=True)
        elif kind in ('azimuth','horizontal_angle'):
            fields = ({'kind','from','to'} if kind == 'azimuth' else
                      {'kind','at','backsight','foresight'}) | {'value_degrees','sd_arcseconds'}
            references = ('from','to') if kind == 'azimuth' else ('at','backsight','foresight')
            angle = _finite(obs.get('value_degrees'), 'value_degrees')
            if not 0 <= angle < 360:
                raise ValueError('Angles are decimal degrees in [0,360), clockwise from North or backsight')
            _finite(obs.get('sd_arcseconds'), 'sd_arcseconds', positive=True)
        else:
            raise ValueError('Use horizontal_distance, azimuth or horizontal_angle')
        if set(obs) != fields:
            raise ValueError('Observation fields do not match their declared kind')
        if any(obs[key] not in actual_ids for key in references):
            raise ValueError('Observation references an unknown station')
        if len({obs[key] for key in references}) != len(references):
            raise ValueError('An observation needs distinct occupied/target stations')
    return network


def network_xml(network):
    validate_network(network)
    root = ET.Element('gama-local', xmlns='http://www.gnu.org/software/gama/gama-local')
    net = ET.SubElement(root, 'network', {'axes-xy':'ne','angles':'left-handed'})
    ET.SubElement(net, 'description').text = network['standard_deviation_evidence']
    ET.SubElement(net, 'parameters', {'sigma-apr':'1','conf-pr':'0.95','sigma-act':'apriori'})
    data = ET.SubElement(net, 'points-observations')
    for row in network['stations']:
        # Gama x is North and y East for axes-xy=ne. Surpac named X is East.
        ET.SubElement(data, 'point', dict(id=row['id'], x=format(row['y'],'.17g'),
            y=format(row['x'],'.17g'), **({'fix':'xy'} if row['fixed_xy'] else {'adj':'xy'})))
    group = ET.SubElement(data, 'obs')
    for obs in network['observations']:
        if obs['kind'] == 'horizontal_distance':
            tag, attributes = 'distance', {'from':obs['from'],'to':obs['to'],
                'val':format(obs['value_m'],'.17g'), 'stdev':format(obs['sd_m']*1000,'.17g')}
        else:
            tag = 'azimuth' if obs['kind'] == 'azimuth' else 'angle'
            attributes = ({'from':obs['from'],'to':obs['to']} if tag == 'azimuth' else
                {'from':obs['at'],'bs':obs['backsight'],'fs':obs['foresight']})
            # One consistent Gama unit system: gon and centicentigon (cc).
            attributes.update(val=format(obs['value_degrees']*10/9,'.17g'),
                stdev=format(obs['sd_arcseconds']/0.324,'.17g'))
        ET.SubElement(group, tag, attributes)
    return ET.tostring(root, encoding='utf8', xml_declaration=True)


def parse_adjustment(raw, network):
    if len(raw) > 32*1024*1024 or b'<!DOCTYPE' in raw.upper() or b'<!ENTITY' in raw.upper():
        raise ValueError('Unexpected external solver XML')
    root = ET.fromstring(raw)
    if root.tag != '{'+NS['g']+'}gama-local-adjustment':
        raise ValueError('GNU Gama did not produce its documented adjustment format')
    equations = root.find('g:network-processing-summary/g:project-equations', NS)
    if equations is None or equations.findtext('g:defect', namespaces=NS) != '0':
        raise ValueError('The network has a datum/rank defect; no adjusted file is approved')
    if equations.find('g:connected-network', NS) is None or int(equations.findtext('g:degrees-of-freedom', namespaces=NS)) <= 0:
        raise ValueError('Use a connected network with positive redundancy')
    if (int(equations.findtext('g:equations',namespaces=NS)) != len(network['observations'])
            or int(equations.findtext('g:unknowns',namespaces=NS)) !=
               2*sum(not row['fixed_xy'] for row in network['stations'])):
        raise ValueError('The solver omitted observations or changed the intended unknowns')
    original = {row['id']:row for row in network['stations']}
    rows, seen = [], set()
    for group, must_be_fixed in (('fixed',True),('adjusted',False)):
        for point in root.findall('g:coordinates/g:'+group+'/g:point', NS):
            name = point.findtext('g:id', namespaces=NS)
            if name not in original or name in seen or original[name]['fixed_xy'] is not must_be_fixed:
                raise ValueError('Adjusted station identities or fixed constraints differ')
            x = _finite(float(point.findtext('g:y', namespaces=NS)), 'adjusted East')
            y = _finite(float(point.findtext('g:x', namespaces=NS)), 'adjusted North')
            old = original[name]
            if must_be_fixed and (abs(x-old['x'])>1e-8 or abs(y-old['y'])>1e-8):
                raise ValueError('A fixed station changed')
            rows.append(dict(old, x=x, y=y, delta_x_m=x-old['x'], delta_y_m=y-old['y']))
            seen.add(name)
    if seen != set(original):
        raise ValueError('Adjusted output omitted stations')
    std = root.find('g:network-processing-summary/g:standard-deviation', NS)
    return dict(stations=sorted(rows,key=lambda x:x['id']),
        equations=int(equations.findtext('g:equations',namespaces=NS)),
        unknowns=int(equations.findtext('g:unknowns',namespaces=NS)),
        degrees_of_freedom=int(equations.findtext('g:degrees-of-freedom',namespaces=NS)),
        variance_factor_test_passed=std is not None and std.find('g:passed',NS) is not None,
        variance_factor=float(std.findtext('g:ratio',namespaces=NS)) if std is not None else None,
        z_adjusted=False, source_z_preserved=True, field_accuracy_or_qaqc_approval=False)


def adjust(directory, network, executable):
    network = validate_network(network)
    directory, executable = Path(directory).resolve(), Path(executable)
    if not executable.is_absolute() or executable.name.casefold() != 'gama-local.exe' or not executable.is_file():
        raise ValueError('Select gama-local.exe from the official optional archive: '+GAMA_URL)
    if executable.stat().st_size != 1097728:
        raise ValueError('Select the pinned GNU Gama2.31 Windows executable')
    engine = executable.read_bytes()
    if hashlib.sha256(engine).hexdigest() != GAMA_SHA256:
        raise ValueError('This adapter is validated with the pinned GNU Gama2.31 Windows executable; select that exact official build')
    flags = subprocess.CREATE_NO_WINDOW if hasattr(subprocess,'CREATE_NO_WINDOW') else 0
    version = subprocess.run([str(executable),'--version'],capture_output=True,timeout=10,creationflags=flags)
    if version.returncode or b'2.31' not in version.stdout+version.stderr:
        raise ValueError('GNU Gama version probe failed')
    xml = directory/'network.xml'
    xml.write_bytes(network_xml(network))
    report, adjusted = directory/'adjustment.txt', directory/'adjustment.xml'
    argv = [str(executable),str(xml),'--algorithm','svd','--angular','400','--iterations','20',
        '--text',str(report),'--xml',str(adjusted)]
    run = subprocess.run(argv,cwd=directory,capture_output=True,timeout=45,creationflags=flags)
    if run.returncode or not adjusted.is_file():
        raise ValueError('GNU Gama adjustment failed: '+(run.stderr+run.stdout)[:2048].decode('utf8','replace'))
    result = parse_adjustment(adjusted.read_bytes(),network)
    if hashlib.sha256(executable.read_bytes()).hexdigest() != GAMA_SHA256:
        raise ValueError('The selected solver executable changed during execution')
    # Group by supplied codes, retaining a missing code as null in JSON/CSV.
    # A missing-code group has a management label, never an invented field code.
    groups = {}
    for row in result['stations']:
        groups.setdefault(row['code'],[]).append(row)
    for index,(code,rows) in enumerate(sorted(groups.items(),key=lambda x:(x[0] is None,x[0] or '')),1):
        name = 'points_%03d.str'%index
        content = ['survey_adjusted,,,','0,0,0,0']
        content.extend('1,'+','.join(format(row[k],'.17g') for k in ('y','x','z'))+
            ','+row['id']+','+(row['code'] or '') for row in rows)
        content.extend(['0,0,0,0','0,END'])
        (directory/name).write_text('\n'.join(content)+'\n',encoding='ascii')
        for row in rows:
            row['native_group_file'] = name
    with (directory/'adjusted_points.csv').open('w',encoding='utf8',newline='') as stream:
        writer = csv.DictWriter(stream,fieldnames=list(result['stations'][0]))
        writer.writeheader();writer.writerows(result['stations'])
    result.update(method='GNU_GAMA_2.31_SVD', executable_sha256=GAMA_SHA256,
        source_units='Local metres EN, Z up; input angles decimal degrees, total angular SD arcseconds',
        solver_units='Gama X=North, Y=East; distances metres, distance SD millimetres; angles gon, angular SD cc',
        weight_evidence=network['standard_deviation_evidence'],surpac_native_result_verified=False,
        native_backend_failure_is_not_hidden=True)
    (directory/'adjustment.json').write_text(json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf8')
    return result
