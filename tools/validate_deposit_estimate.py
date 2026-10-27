"""Grouped predictive check of a verified independent-deposit baseline.

This checks composite grade prediction inside a fixed supplied interpretation,
not block truth or geological forecasting. No hyperparameters are selected here.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
from pathlib import Path
import re
import sys

import numpy as np
from scipy.spatial import cKDTree

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'))
from surpac_bridge.geostat import predict,transform
from deposit_estimator_macros import prediction_settings


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream,'sha256').hexdigest()


def metrics(rows):
    def score(subset,field):
        if not subset:
            return None
        w=np.array([r['length_m'] for r in subset]);w=w/w.sum()
        e=np.array([r[field]-r['observed'] for r in subset])
        return dict(mae=float(w@np.abs(e)),rmse=float(np.sqrt(w@(e*e))),bias=float(w@e))
    field='prediction' if rows and 'prediction' in rows[0] else 'idw'
    covered=[r for r in rows if r[field] is not None]
    hole_errors={}
    for h in {r['hole_id'] for r in covered}:
        hole_errors[h]=score([r for r in covered if r['hole_id']==h],field)
    return dict(composites=len(rows),holes=len({r['hole_id'] for r in rows}),
                predicted_composites=len(covered),
                predicted_length_coverage=sum(r['length_m'] for r in covered)/sum(r['length_m'] for r in rows),
                estimator_on_covered=score(covered,field),mean_on_same_covered=score(covered,'training_mean'),
                mean_on_all=score(rows,'training_mean'),
                equal_hole_mean_mae=float(np.mean([r['mae'] for r in hole_errors.values()])) if hole_errors else None)


def evaluate(samples,folds,parameters,scheme):
    config=prediction_settings(parameters)
    xyz=np.asarray([s['xyz'] for s in samples]);grade=np.array([s['grade'] for s in samples])
    metric=transform(xyz,config['axis'],config['ratio'])
    length=np.array([s['length_m'] for s in samples]);holes=np.array([s['hole_id'] for s in samples])
    fold_id=np.array([folds[h] for h in holes]);rows=[];fold_results=[]
    for fold in sorted(set(folds.values())):
        train=np.flatnonzero(fold_id!=fold);test=np.flatnonzero(fold_id==fold)
        if not len(train) or not len(test):
            raise ValueError('Fold lacks training or test observations')
        if set(holes[train])&set(holes[test]):
            raise AssertionError('Hole leakage across training and test')
        baseline=float(np.average(grade[train],weights=length[train]))
        tree=cKDTree(metric[train]);candidates=tree.query_ball_point(metric[test],parameters['radius_m'])
        fold_rows=[]
        for target,nearby in zip(test,candidates):
            indices=train[np.asarray(nearby,int)]
            distances=np.linalg.norm(metric[indices]-metric[target],axis=1)
            order=np.lexsort((indices,distances))
            selected=[];selected_d=[];counts={}
            for pos in order:
                index=int(indices[pos]);hole=holes[index]
                if counts.get(hole,0)>=parameters['per_hole']:
                    continue
                selected.append(index);selected_d.append(distances[pos]);counts[hole]=counts.get(hole,0)+1
                if len(selected)==parameters['maximum_samples']:
                    break
            prediction=None; variance=None; negative_weights=None
            if len(selected)>=parameters['minimum_samples'] and len(counts)>=parameters['minimum_holes']:
                if config['family']=='ok':
                    calculated=predict(xyz[target],[samples[index] for index in selected],config)
                    prediction=calculated['grade'];variance=calculated['variance'];negative_weights=calculated['negative_weights']
                else:
                    d=np.asarray(selected_d)
                    weights=(d<1e-10).astype(float) if np.any(d<1e-10) else d**(-parameters['power'])
                    prediction=float(np.average(grade[selected],weights=weights))
            item=dict(scheme=scheme,fold=int(fold),hole_id=str(holes[target]),
                      source_composite_index=int(target),length_m=float(length[target]),
                      observed=float(grade[target]),prediction=prediction,estimator_family=config['family'],training_mean=baseline,
                      kriging_variance=variance,negative_kriging_weights=negative_weights,
                      informing_samples=len(selected),informing_holes=len(counts))
            fold_rows.append(item)
        rows.extend(fold_rows)
        fold_results.append(dict(fold=int(fold),train_holes=len(set(holes[train])),test_holes=len(set(holes[test])),
                                 hole_overlap=0,**metrics(fold_rows)))
    return rows,dict(overall=metrics(rows),folds=fold_results)


def validate(run_id,output_id):
    for value in (run_id,output_id):
        if not re.fullmatch('[A-Za-z0-9][A-Za-z0-9_-]{0,79}',value):
            raise ValueError('Use a finite project run ID')
    run=(ROOT/'runs/deposit-models'/run_id).resolve(strict=True)
    if not run.is_relative_to(ROOT/'runs'):
        raise ValueError('Run resolves outside project runs')
    plan=json.loads((run/'plan.json').read_text(encoding='utf8'))
    job=json.loads((run/'job.json').read_text(encoding='utf8'))
    if job['state']!='SUCCEEDED' or digest(run/'plan.json')!=job['plan_sha256']:
        raise ValueError('Grouped validation requires the exact verified native job')
    input_files={name.replace('\\','/'):value for name,value in plan['input_files'].items()}
    if len(input_files)!=len(plan['input_files']):
        raise ValueError('Ambiguous frozen manifest paths')
    for name in ('composites.json','input/canonical.json'):
        if digest(run/name)!=input_files[name]:
            raise ValueError('Frozen analysis input changed: '+name)
    out=ROOT/'runs/deposit-validation'/output_id
    if out.exists():
        receipt=json.loads((out/'validation.json').read_text(encoding='utf8'))
        if receipt['input_sha256']!=digest(run/'composites.json') or receipt['implementation_sha256']!=implementation_digest():
            raise ValueError('Existing validation differs; preserve and use new output ID')
        for name,expected in receipt['files'].items():
            if digest(out/name)!=expected:
                raise ValueError('Edited validation output preserved: '+name)
        return receipt
    samples=json.loads((run/'composites.json').read_text(encoding='utf8'))
    canonical=json.loads((run/'input/canonical.json').read_text(encoding='utf8'))
    holes=sorted({s['hole_id'] for s in samples})
    holefold={h:int(hashlib.sha256(h.encode()).hexdigest()[:8],16)%5 for h in holes}
    collars={r['hole_id']:r for r in canonical['collar']}
    xy=np.array([[collars[h]['x'],collars[h]['y']] for h in holes]);centre=np.median(xy,axis=0)
    spatialfold={h:int((collars[h]['x']>=centre[0])+2*(collars[h]['y']>=centre[1])) for h in holes}
    rows1,result1=evaluate(samples,holefold,plan['request']['parameters'],'hole_hash_5fold')
    rows2,result2=evaluate(samples,spatialfold,plan['request']['parameters'],'collar_xy_quadrants')
    out.mkdir(parents=True)
    allrows=rows1+rows2
    with (out/'predictions.csv').open('x',encoding='utf8',newline='') as stream:
        w=csv.DictWriter(stream,fieldnames=list(allrows[0]));w.writeheader();w.writerows(allrows)
    result=dict(schema='deposit-grouped-validation/v1',run_id=run_id,
        input_sha256=digest(run/'composites.json'),plan_sha256=digest(run/'plan.json'),
        implementation_sha256=implementation_digest(),implementation_files=implementation_files(),grade_unit=plan['summary']['element_units'][plan['request']['element']],
        estimator_family=prediction_settings(plan['request']['parameters'])['family'],
        prediction_target='Informing composite grades after this fixed job preparation/cap; not raw assays or block truth',
        parameters=plan['request']['parameters'],schemes={'hole_hash_5fold':result1,'collar_xy_quadrants':result2},
        scope=['All observations from a hole stay in one outer fold; training/test hole overlap checked zero.',
               'Estimator/variogram parameters are fixed nominated scenarios, not fitted or selected using these outer errors.',
               'Mean uses training composites only. Compare both methods on the same estimator-covered test observations and also report mean on all targets.',
               'Coverage is reported separately; insufficient neighbourhoods remain missing, never filled to improve metrics.',
               'Fixed supplied interpretation uses the full archival dataset; this is conditional composite prediction, not end-to-end unseen-hole geological forecasting.',
               'Composite prediction errors do not prove block-model truth, resource classification, analytical QAQC or economic value.'])
    lines=['# 新矿区分组预测检验','',
           '同一钻孔不会同时进入训练和检验。参数保持本次 Agent 预先选择的工程基线；本检验不做外层选参，也不宣称最优。',
           '孔分组采用孔号哈希五折；空间分组按参与孔口 XY 中位数划分四个区域，整孔归属固定。解释体保持来源版本，故只检验条件品位插值。','',
           '| 分组 | 组合样 | 孔数 | 方法支持覆盖 | 方法 RMSE（覆盖点） | 训练均值 RMSE（同点） | 训练均值 RMSE（全部点） |',
           '|---|---:|---:|---:|---:|---:|---:|']
    for name,r in result['schemes'].items():
        o=r['overall']
        def rmse(x):return f'{x["rmse"]:.6g}' if x else '无可用预测'
        lines.append(f'| {name} | {o["composites"]} | {o["holes"]} | {o["predicted_length_coverage"]:.2%} | {rmse(o["estimator_on_covered"])} | {rmse(o["mean_on_same_covered"])} | {rmse(o["mean_on_all"])} |')
    lines.extend(['','方法：'+result['estimator_family']+'。误差单位：'+result['grade_unit']+'。均值与估值方法的比较使用相同检验点；覆盖率低时，误差小不能解释为全区预测可靠。',
                  '没有独立块体真值和完整 QAQC；本结果不能作为资源量或储量认证。`predictions.csv` 可逐孔追查每折训练均值、真实组合品位、预测或缺失。'])
    (out/'validation.md').write_text('\n'.join(lines)+'\n',encoding='utf8')
    result['files']={name:digest(out/name) for name in ('predictions.csv','validation.md')}
    (out/'validation.json').write_text(json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf8')
    return result


def implementation_files():
    return {name:digest(ROOT/name) for name in ('tools/validate_deposit_estimate.py',
        'tools/deposit_estimator_macros.py','src/surpac_bridge/geostat.py')}


def implementation_digest():
    return hashlib.sha256(json.dumps(implementation_files(),sort_keys=True).encode('utf8')).hexdigest()


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--run-id',required=True);p.add_argument('--output-id',required=True)
    a=p.parse_args()
    r=validate(a.run_id,a.output_id)
    print(json.dumps(dict(run_id=r['run_id'],schemes={k:v['overall'] for k,v in r['schemes'].items()},
                         report=str(ROOT/'runs/deposit-validation'/a.output_id/'validation.md')),ensure_ascii=False,allow_nan=False))
