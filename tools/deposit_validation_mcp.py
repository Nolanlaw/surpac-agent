"""Composable inspection, grouped validation and model comparison for frozen jobs."""
from __future__ import annotations
import argparse
import asyncio
import csv
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import re
import statistics
import sys
import io

from pydantic import BaseModel,ConfigDict,Field

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'))
from surpac_bridge.runtime import scientific_python

def sha(path):
    value=hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda:stream.read(1024*1024),b''):value.update(block)
    return value.hexdigest()

def checked_id(value):
    if not isinstance(value,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,79}',value):
        raise ValueError('Use a project ID, not a path or command')
    return value

def read_json(path):return json.loads(Path(path).read_text(encoding='utf8'))

def successful(root,run_id,*,reconcile=True):
    checked_id(run_id)
    folder=(root/'runs/deposit-models'/run_id).resolve()
    if not folder.is_relative_to(root.resolve()/'runs/deposit-models'):
        raise ValueError('Model job is redirected outside this installation')
    job=read_json(folder/'job.json') if (folder/'job.json').is_file() else {}
    if job.get('state')!='SUCCEEDED':
        if not reconcile:
            raise ValueError('A verified successful native job is required: '+run_id+
                '; call surpac_get_deposit_job with this run ID before requesting a report')
        # Reconciliation of unfinished native work retains the existing engine.
        from deposit_workflow import DepositEngine
        job=DepositEngine(root).status(run_id)
    if job.get('state')!='SUCCEEDED':
        raise ValueError('A verified successful native job is required: '+run_id)
    # Same completed-job checks as DepositEngine.status, without importing
    # estimators/SciPy merely to read their already verified output files.
    if sha(folder/'plan.json')!=job['plan_sha256']:
        raise ValueError('Job plan was changed')
    plan=read_json(folder/'plan.json')
    proof=read_json(folder/'verified.json')
    skip=plan['mutable_native_inputs'] if (folder/'launch.json').exists() else ()
    for hashes,omitted in ((plan['input_files'],skip),(proof['output_sha256'],())):
        for name,expected in hashes.items():
            if name not in omitted and sha(folder/name)!=expected:
                raise ValueError('Pinned input/output changed: '+name+'; preserve this version and use a new ID')
    return folder,plan,proof

def sample_stats(samples,caps):
    if not samples:raise ValueError('No informing composites')
    grades=[]
    lengths=[]
    holes=Counter()
    for sample in samples:
        grade=float(sample['grade'])
        length=float(sample['length_m'])
        if not math.isfinite(grade) or not math.isfinite(length) or length<=0:
            raise ValueError('Nonfinite grade or invalid composite support')
        grades.append(grade);lengths.append(length);holes[sample['hole_id']]+=1
    values=sorted(grades)
    def quantile(fraction):
        position=fraction*(len(values)-1)
        lower=math.floor(position);upper=math.ceil(position)
        return values[lower]+(values[upper]-values[lower])*(position-lower)
    mean=statistics.fmean(grades)
    variance=statistics.pvariance(grades)
    support=sum(lengths)
    sensitivities=[]
    for cap in caps:
        if not math.isfinite(cap) or cap<=0:raise ValueError('Explicit finite positive caps required')
        capped=[min(value,cap) for value in grades]
        sensitivities.append(dict(cap=cap,affected_composites=sum(value>cap for value in grades),
            arithmetic_mean=statistics.fmean(capped),length_weighted_mean=sum(a*b for a,b in zip(capped,lengths))/support))
    return dict(composites=len(grades),holes=len(holes),counts_by_hole=dict(sorted(holes.items())),
        zero_count=sum(value==0 for value in grades),support_length_m=support,
        arithmetic_mean=mean,length_weighted_mean=sum(a*b for a,b in zip(grades,lengths))/support,
        population_variance=variance,population_skewness=(statistics.fmean((value-mean)**3 for value in grades)/(variance**1.5)) if variance>0 else None,
        quantiles={str(q):quantile(q) for q in (0,.25,.5,.75,.9,.95,.99,1)},
        explicit_cap_sensitivities=sensitivities)

def persist(root,output_id,kind,binding,result,markdown):
    checked_id(output_id)
    parent=root/'runs'/kind
    folder=parent/output_id
    if not folder.resolve().is_relative_to(root.resolve()/'runs'/kind):raise ValueError('Output directory is redirected')
    receipt_path=folder/'result.json'
    if folder.exists():
        if not receipt_path.is_file():raise ValueError('Interrupted output exists; retain it and use a new ID')
        old=read_json(receipt_path)
        if old.get('binding')!=binding or sha(folder/'report.md')!=old['report_sha256']:
            raise ValueError('Output binding/report differs; use a fresh ID')
        return dict(old,reused=True)
    folder.mkdir(parents=True,exist_ok=False)
    (folder/'report.md').write_text(markdown,encoding='utf8')
    receipt=dict(schema='surpac-'+kind+'/v1',binding=binding,result=result,
        report=str(folder/'report.md'),report_sha256=sha(folder/'report.md'))
    receipt_path.write_text(json.dumps(receipt,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf8')
    return receipt

def analyze(root,params):
    folder,plan,proof=successful(root,params['run_id'])
    caps=params.get('caps',[])
    source=folder/'composites.json'
    unit=proof['result']['grade_unit']
    stats=sample_stats(read_json(source),caps)
    result=dict(run_id=folder.name,grade_unit=unit,selected_element=plan['request']['element'],
        original_estimation_cap=plan['request']['parameters'].get('cap'),
        informing_composites=stats,support=plan['support'],
        limits=['Statistics describe informing composites after this job\'s declared preparation/cap, not all raw assays.',
                'Missing/qualified/excluded support remains in the job support record; it was not changed to zero.',
                'Candidate caps are sensitivity scenarios, not optimal caps or geological validation.',
                'Density, QAQC, resources and contained metal are not inferred.'])
    binding=dict(run_id=folder.name,composites_sha256=sha(source),plan_sha256=sha(folder/'plan.json'),
        verified_sha256=sha(folder/'verified.json'),implementation_sha256=sha(__file__),caps=caps)
    text=f'# 组合样检查\n\n来源任务：{folder.name}\n\n品位单位：{unit}。仅检查本次模型实际采用的组合样；原始缺失与剔除情况保留在 support 回执。\n\n'+json.dumps(stats,ensure_ascii=False,indent=2,allow_nan=False)+'\n\n截顶情景由调用者明确指定，不是自动推荐或专业地质批准。缺少的密度和 QAQC 不补造。\n'
    saved=persist(root,params['analysis_id'],'deposit-analysis',binding,result,text)
    # Keep per-hole detail in local artifacts; the model receives compact source-bound results.
    compact={key:value for key,value in stats.items() if key!='counts_by_hole'}
    return dict(run_id=folder.name,grade_unit=unit,statistics=compact,report=saved['report'],reused=saved.get('reused',False),binding=binding)

def block_changes(before,after):
    """Match actual native cell origins and extents, never nearest centres."""
    axes=('_xorg','_yorg','_zorg','_xext','_yext','_zext')
    def indexed(rows):
        result={}
        for row in rows:
            values=tuple(float(row[k]) for k in axes)
            fraction=float(row['ore_fraction'])
            grade=float(row['grade'])
            if not all(math.isfinite(v) for v in (*values,fraction,grade)) or min(values[3:])<=0 or not 0<=fraction<=1:
                raise ValueError('Invalid native cell geometry, fraction or grade')
            key=tuple(round(v,9) for v in values)
            if key in result:raise ValueError('Ambiguous duplicate native cell')
            result[key]=(values,fraction,None if grade<0 else grade)
        return result
    left,right=indexed(before),indexed(after)
    common=sorted(left.keys() & right.keys())
    changes=[];volume=weighted=absolute=0.;gained=lost=changed=0
    for key in common:
        xyz,lf,lg=left[key];_,rf,rg=right[key]
        support=math.prod(xyz[3:])*min(lf,rf)
        delta=None if lg is None or rg is None else rg-lg
        if support>0:
            gained+=int(lg is None and rg is not None)
            lost+=int(lg is not None and rg is None)
            if delta is not None:
                volume+=support;weighted+=delta*support;absolute+=abs(delta)*support
                changed+=int(abs(delta)>1e-7)
        changes.append(dict(zip(('x','y','z','dx','dy','dz'),xyz),before_fraction=lf,after_fraction=rf,
            common_fraction_volume_m3=support,before_grade=lg,after_grade=rg,grade_delta=delta))
    return dict(matched_cells=len(common),before_only_cells=len(left.keys()-right.keys()),
        after_only_cells=len(right.keys()-left.keys()),common_estimated_volume_m3=volume,
        common_support_weighted_grade_delta=weighted/volume if volume else None,
        common_support_weighted_absolute_grade_delta=absolute/volume if volume else None,
        changed_estimated_cells=changed,became_estimated_cells=gained,lost_estimates_cells=lost,
        scope='Exact cell origin+extent intersection; minimum ore fraction support, no resampling or nearest-cell attribution.'),changes


def compare(root,params):
    left,lp,lv=successful(root,params['before_run_id'])
    right,rp,rv=successful(root,params['after_run_id'])
    if lp['request']['element']!=rp['request']['element'] or lv['result']['grade_unit']!=rv['result']['grade_unit']:
        raise ValueError('Different element or declared grade unit; numerical grade comparison refused')
    factors=dict(frozen_canonical_data_changed=sha(left/'input/canonical.json')!=sha(right/'input/canonical.json'),
        interpretation_geometry_fingerprint_changed=sha(left/'mesh.json')!=sha(right/'mesh.json'),
        parameters_changed=lp['request']['parameters']!=rp['request']['parameters'],
        implementation_fingerprints_changed=lp['implementation_sha256']!=rp['implementation_sha256'])
    dimensions=('solid_volume_m3','block_fraction_volume_m3','estimated_volume_coverage','volume_weighted_grade')
    same_frame=all(lp['summary']['coordinate_conventions'].get(k)==rp['summary']['coordinate_conventions'].get(k)
                   for k in ('crs','vertical_datum','north_reference'))
    frame_evidence=params.get('common_frame_evidence')
    common_allowed=same_frame and (lp['profile_sha256']==rp['profile_sha256'] or bool(frame_evidence and len(frame_evidence)>=10))
    changes=[];common=None;change_text=None
    if common_allowed:
        with (left/'blocks_reread.csv').open(encoding='utf-8-sig',newline='') as stream:before=list(csv.DictReader(stream))
        with (right/'blocks_reread.csv').open(encoding='utf-8-sig',newline='') as stream:after=list(csv.DictReader(stream))
        common,changes=block_changes(before,after)
        if changes:
            stream=io.StringIO(newline='');writer=csv.DictWriter(stream,fieldnames=list(changes[0]),lineterminator='\n')
            writer.writeheader();writer.writerows(changes);change_text=stream.getvalue()
    result=dict(before_run_id=left.name,after_run_id=right.name,grade_unit=lv['result']['grade_unit'],
        factors=factors,profile_identity_changed=lp['profile_sha256']!=rp['profile_sha256'],before=lv['result'],after=rv['result'],
        differences={key:rv['result'][key]-lv['result'][key] for key in dimensions},
        explanation='Controlled attribution is possible only when a single supported factor changed. Multiple changes are confounded; a simple subtraction is not a cause.',
        common_support_comparison=common_allowed,common_support=common,common_frame_evidence=frame_evidence,
        frame_limit='Matching UNKNOWN declarations do not prove geodetic alignment; a changed profile requires explicit common-frame evidence.',
        tonnage_and_contained_metal_not_inferred=True)
    result['block_changes_status']=('EXPORTED' if change_text is not None else
        'NO_MATCHING_NATIVE_CELLS' if common_allowed else
        'REQUIRES_COMMON_FRAME_EVIDENCE' if same_frame else 'INCOMPATIBLE_DECLARED_FRAMES')
    result['next_action']=(None if change_text is not None else
        'No exact native cell matches: report unmatched support; do not substitute nearest cells.' if common_allowed else
        'For a requested block CSV, use a fresh comparison_id and common_frame_evidence citing actual shared-frame sources; otherwise deliver model summaries and state the unresolved frame.' if same_frame else
        'Resolve the differing CRS, vertical datum or north declarations using source evidence before common-cell comparison; a text assertion does not convert coordinates.')
    if change_text is not None:
        result['block_changes_csv_sha256']=hashlib.sha256(change_text.encode('utf8')).hexdigest()
    binding=dict(before_plan_sha256=sha(left/'plan.json'),after_plan_sha256=sha(right/'plan.json'),
        before_proof_sha256=sha(left/'verified.json'),after_proof_sha256=sha(right/'verified.json'),
        common_frame_evidence=frame_evidence,implementation_sha256=sha(__file__))
    saved=persist(root,params['comparison_id'],'deposit-comparisons',binding,result,
        '# 模型版本差异\n\n'+json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False)+'\n\n各自模型汇总与共同单元支持分别报告。共同单元按原点和尺寸精确匹配，采用较小矿体体积分数；没有对不匹配网格插值。多项因素同时变化时不能作单因素归因。\n')
    if change_text is not None:
        target=Path(saved['report']).parent/'block_changes.csv'
        if saved.get('reused'):
            if not target.is_file() or sha(target)!=result['block_changes_csv_sha256']:raise ValueError('Saved block change export changed or is incomplete; preserve this ID')
        else:
            with target.open('x',encoding='utf8',newline='') as stream:stream.write(change_text)
        result['block_changes_csv']=str(target)
    return dict(result,report=saved['report'],reused=saved.get('reused',False))

class StrictInput(BaseModel):model_config=ConfigDict(extra='forbid',strict=True)
class ValidationInput(StrictInput):
    run_id:str=Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$')
    output_id:str=Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$')
class AnalysisInput(StrictInput):
    run_id:str=Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$')
    analysis_id:str=Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$')
    caps:list[float]=Field(default_factory=list,max_length=12,description='Optional explicit positive grade caps in this job\'s declared grade unit. Scenarios only, never an automatically optimal cap.')
class ComparisonInput(StrictInput):
    before_run_id:str=Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$')
    after_run_id:str=Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$')
    comparison_id:str=Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$')
    common_frame_evidence:str|None=Field(default=None,min_length=10,description='Required for a block-difference CSV across changed profiles: cite actual source or explicit test-fixture evidence of one shared coordinate frame. Matching UNKNOWN declarations alone are insufficient. Check block_changes_status before claiming the CSV was exported.')
class SectionInput(StrictInput):
    run_id:str=Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$')
    section_id:str=Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$')
    start_xy_m:list[float]=Field(min_length=2,max_length=2,description='World XY start in the verified job coordinate frame, metres')
    end_xy_m:list[float]=Field(min_length=2,max_length=2)
    half_width_m:float=Field(gt=0,description='Projection band on each side; mesh is intersected with exact vertical plane')
class SectionJobInput(StrictInput):
    section_id:str=Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$')
class PlotSectionInput(SectionJobInput):
    prepared_sha256:str=Field(pattern=r'^[a-f0-9]{64}$')

def register(mcp,root):
    # The scientific CLI and deposit_section share the functions above. Only
    # the host registering the MCP endpoint needs the SDK on its import path.
    from mcp.server.fastmcp.exceptions import ToolError
    from mcp.types import ToolAnnotations

    annotations=ToolAnnotations(readOnlyHint=False,destructiveHint=False,idempotentHint=False,openWorldHint=False)
    async def invoke(action,params):
        process=await asyncio.create_subprocess_exec(str(scientific_python(root)),'-X','utf8','-B',str(root/'tools/deposit_validation_mcp.py'),
            action,'--params-json',json.dumps(params.model_dump(),ensure_ascii=False,allow_nan=False),
            cwd=root,stdin=asyncio.subprocess.DEVNULL,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE)
        stdout,stderr=await process.communicate()
        try:result=json.loads(stdout.decode('utf8'))
        except (ValueError,UnicodeError) as error:raise ToolError('No valid validation receipt; preserve the output ID and inspect its files before retry') from error
        if process.returncode:raise ToolError(result.get('error','Validation backend failed; inspect the original run'))
        return result
    async def section_invoke(action,params):
        process=await asyncio.create_subprocess_exec(str(scientific_python(root)),'-X','utf8','-B',str(root/'tools/deposit_section.py'),
            action,'--params-json',json.dumps(params.model_dump(),ensure_ascii=False,allow_nan=False),cwd=root,
            stdin=asyncio.subprocess.DEVNULL,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE)
        stdout,stderr=await process.communicate()
        try:result=json.loads(stdout.decode('utf8'))
        except (ValueError,UnicodeError) as error:raise ToolError('No valid section receipt; preserve this section ID and reconcile before any new launch') from error
        if process.returncode:raise ToolError(result.get('error','Section backend failed'))
        return result
    @mcp.tool(name='surpac_validate_deposit_estimate',annotations=annotations)
    async def validate(params:ValidationInput)->dict:
        """Run/reuse fixed-parameter whole-hole and spatial group predictive checks for a verified independent model. Training-only means, same-point errors and support coverage are separate. This is conditional composite validation, not parameter tuning, block truth, QAQC or resource approval."""
        return await invoke('validate',params)
    @mcp.tool(name='surpac_analyze_deposit_samples',annotations=annotations)
    async def inspect(params:AnalysisInput)->dict:
        """Inspect informing composite distributions, support and explicit cap sensitivity for a verified model. Preserves source_unit and missing support; reports arithmetic/length-weighted statistics separately. No automatic optimum or geological continuity claim."""
        return await invoke('analyze',params)
    @mcp.tool(name='surpac_compare_deposit_models',annotations=annotations)
    async def differences(params:ComparisonInput)->dict:
        """Compare verified models, changed source/geometry/parameter factors, and exact matched native cells where common frame evidence exists. Export cell grade deltas, changed coverage and common-support metrics separately from each model summary. No resampling or causal claim for confounded changes. No invented density/tonnage."""
        return await invoke('compare',params)
    @mcp.tool(name='surpac_prepare_deposit_section',annotations=annotations)
    async def section(params:SectionInput)->dict:
        """Prepare source-bound world/section STR, hole labels, supported assay/lithology columns and interval register from a verified deposit. Explicit XY section and band in metres; missing sources stay unknown. Returns preparation SHA and files, no native launch."""
        return await section_invoke('prepare',params)
    @mcp.tool(name='surpac_plot_deposit_section',annotations=annotations)
    async def plot(params:PlotSectionInput)->dict:
        """Submit this exact prepared section once to dedicated owned Surpac native AUTOPLOT and fresh reopen verification. Produces editable STR, vector DWF and native PNG without user input. Poll the same section until terminal; unknown launches are never replayed."""
        return await section_invoke('launch',params)
    @mcp.tool(name='surpac_get_deposit_section',annotations=annotations)
    async def section_status(params:SectionJobInput)->dict:
        """Reconcile the original section. For new preparations, after plotting this starts/reconciles one fresh native DWF recall plus all STR attribute readbacks. RUNNING includes native_reopen; SUCCEEDED requires that verification. Reuse historical accepted jobs without rerunning; check native_reopen_verified. Geological review remains separate."""
        return await section_invoke('status',params)

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('action',choices=('validate','analyze','compare'))
    parser.add_argument('--params-json',required=True)
    args=parser.parse_args()
    try:
        values=json.loads(args.params_json)
        schema={'validate':ValidationInput,'analyze':AnalysisInput,'compare':ComparisonInput}[args.action]
        values=schema.model_validate(values).model_dump()
        if args.action=='validate':
            successful(ROOT,values['run_id'])
            from validate_deposit_estimate import validate
            receipt=validate(values['run_id'],values['output_id'])
            result=dict(run_id=receipt['run_id'],grade_unit=receipt['grade_unit'],
                schemes={name:value['overall'] for name,value in receipt['schemes'].items()},
                report=str(ROOT/'runs/deposit-validation'/values['output_id']/'validation.md'),limits=receipt.get('scope'))
        else:result={'analyze':analyze,'compare':compare}[args.action](ROOT,values)
        print(json.dumps(result,ensure_ascii=False,allow_nan=False))
    except Exception as error:
        print(json.dumps({'error':str(error)},ensure_ascii=False))
        raise SystemExit(1)
