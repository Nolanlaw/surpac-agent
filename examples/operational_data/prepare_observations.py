"""Prepare explicit measured-data requests; Surpac performs the actual geometry edit.

No sensor polling, professional alarm level or displacement-field inference.
Run from an Agent with CSV/JSON inputs, inspect the plan, then call MCP tools.
"""
import argparse
import csv
from datetime import datetime, timezone
import json
import math
from pathlib import Path


def number(value):
    if isinstance(value, bool):
        raise ValueError('Boolean is not a measurement')
    result = float(value)
    if not math.isfinite(result):
        raise ValueError('Measurement must be finite')
    return result


def identity(row, name):
    value = str(row.get(name, '')).strip()
    if not value or len(value) > 100:
        raise ValueError('Missing or overlong ' + name)
    return value


def check_contract(contract):
    if (contract.get('coordinate_unit') != 'metre'
            or contract.get('axis') != 'X_E_Y_N_Z_UP'
            or not contract.get('coordinate_reference')
            or not contract.get('source_evidence')
            or contract.get('data_kind') not in {'SYNTHETIC', 'USER_SUPPLIED_GEOMETRY'}):
        raise ValueError('Declare metre XYZ, Z up, coordinate reference, source evidence and data kind')


def prepare_blast_translation(records, contract):
    check_contract(contract)
    if contract.get('method') != 'uniform_translation':
        raise ValueError('This recipe requires an explicit uniform-translation hypothesis')
    tolerance = number(contract['uniformity_tolerance_m'])
    if tolerance < 0:
        raise ValueError('Negative uniformity tolerance')
    vectors, excluded, seen = [], [], set()
    for row in records:
        marker = identity(row, 'marker_id')
        if marker in seen:
            raise ValueError('Duplicate marker: ' + marker)
        seen.add(marker)
        keys = [stage + '_' + axis for stage in ('before', 'after') for axis in 'xyz']
        if any(row.get(k) in (None, '') for k in keys):
            excluded.append({'marker_id': marker, 'reason': 'MISSING_BEFORE_OR_AFTER_COORDINATE'})
            continue
        before, after = [tuple(number(row[stage + '_' + a]) for a in 'xyz')
                         for stage in ('before', 'after')]
        vectors.append((marker, tuple(number(b-a) for a,b in zip(before,after))))
    if not vectors:
        raise ValueError('No complete measured displacement vector')
    mean = tuple(math.fsum(v[i] for _,v in vectors)/len(vectors) for i in range(3))
    residual = max(math.dist(v, mean) for _,v in vectors)
    if residual > tolerance:
        raise ValueError('Nonuniform movement: a constant translation is not supported')
    return dict(method='uniform_translation', delta_xyz_m=list(mean),
                maximum_vector_residual_m=residual, used_marker_ids=[k for k,_ in vectors],
                excluded=excluded, spatial_extrapolation_validated=False,
                data_kind=contract['data_kind'], source_evidence=contract['source_evidence'])


def prepare_monitoring(records, contract, run_id):
    check_contract(contract)
    if (contract.get('displacement_unit') != 'millimetre'
            or contract.get('threshold_unit') != 'millimetre_per_day'
            or not contract.get('threshold_source')
            or contract.get('negative_change_policy') != 'review'):
        raise ValueError('Explicit displacement/rate units, threshold source and decrease policy required')
    threshold = number(contract['threshold'])
    if threshold <= 0:
        raise ValueError('Threshold must be positive')
    sensors, seen = {}, set()
    for index,row in enumerate(records):
        sensor = identity(row, 'sensor_id')
        stamp = datetime.fromisoformat(identity(row,'timestamp').replace('Z','+00:00'))
        if stamp.tzinfo is None or stamp.utcoffset() is None:
            raise ValueError('Monitoring timestamps require a time zone')
        stamp = stamp.astimezone(timezone.utc)
        if (sensor,stamp) in seen:
            raise ValueError('Duplicate sensor timestamp')
        seen.add((sensor,stamp))
        xyz = tuple(number(row[a]) for a in 'xyz')
        value = None if row.get('displacement') in (None,'') else number(row['displacement'])
        entries = sensors.setdefault(sensor,[])
        if entries and math.dist(xyz,entries[0]['xyz']) > .001:
            raise ValueError('Sensor coordinates changed; review station identity')
        entries.append(dict(timestamp=stamp,xyz=xyz,value=value,source_row=index+2))
    points, states = [], []
    for i,(sensor,entries) in enumerate(sorted(sensors.items()),1):
        entries.sort(key=lambda e:e['timestamp'])
        current = entries[-1]
        rate, state = None, 'UNKNOWN'
        if len(entries)>=2 and current['value'] is not None and entries[-2]['value'] is not None:
            previous=entries[-2]
            days=(current['timestamp']-previous['timestamp']).total_seconds()/86400
            rate=number((current['value']-previous['value'])/days)
            state='REVIEW_DECREASE' if rate<0 else 'RULE_EXCEEDED' if rate>=threshold else 'WITHIN_RULE'
        text_rate='UNKNOWN' if rate is None else f'{rate:.6g} mm/day'
        points.append(dict(string_id=i,segment_index=0,point_index=0,
            x=current['xyz'][0],y=current['xyz'][1],z=current['xyz'][2],
            d1=sensor,d2=current['timestamp'].isoformat(),d3=text_rate,
            additional_descriptions={'d4':state,'d5':'XYZ metre / displacement millimetre',
                'd6':str(current['source_row']),'d7':contract['data_kind']}))
        states.append(dict(sensor_id=sensor,rate_mm_per_day=rate,state=state,
                           source_rows=[e['source_row'] for e in entries]))
    if not points:
        raise ValueError('No monitoring observations')
    return dict(native_request=dict(run_id=run_id,coordinate_convention='LOCAL_METRE_XYZ',
                geometry_label=contract['data_kind'],points=points),
                states=states,threshold_mm_per_day=threshold,threshold_source=contract['threshold_source'],
                alarm_delivered=False,professional_hazard_level=None)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('kind',choices=['blast','monitoring'])
    p.add_argument('--input',type=Path,required=True)
    p.add_argument('--contract',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True)
    p.add_argument('--run-id')
    a=p.parse_args()
    records=list(csv.DictReader(a.input.open(encoding='utf-8-sig',newline='')))
    contract=json.loads(a.contract.read_text(encoding='utf-8-sig'))
    if a.kind=='monitoring' and not a.run_id:
        p.error('monitoring requires a fresh --run-id')
    result=prepare_blast_translation(records,contract) if a.kind=='blast' else prepare_monitoring(records,contract,a.run_id)
    a.output.write_text(json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf8')


if __name__=='__main__':
    main()
