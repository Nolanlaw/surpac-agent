"""Source-bound vertical sections of verified independent deposit models.

Reuse the accepted native AUTOPLOT template; no new renderer or chat UI.
Drillhole display joins existing native check points, so is explicitly a polyline.
"""
from __future__ import annotations
import argparse
from collections import Counter,defaultdict
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'tools'),str(ROOT/'src'),str(ROOT)]
from deposit_validation_mcp import successful,sha,checked_id,read_json
from surpac_bridge.runtime import surpac_executable,isolate_native_config
from surpac_bridge.session_commands import write_native_string,read_native_string,verify_geometry
from surpac_bridge.native import process_alive
from surpac_bridge.native_lock import acquire_native_lock,release_native_lock
from surpac_bridge.session import _process_identity
from surpac_bridge.native_process import launch_surpac
from surpac_bridge.native_parameters import literal_scalar
from surpac_bridge.section_annotations import (
    build_section_annotation_manifest,
    build_plot_annotations,
)


def put(path,data):
    with Path(path).open('x',encoding='utf8') as stream:json.dump(data,stream,ensure_ascii=False,indent=2,allow_nan=False)


def frame(start,end):
    if len(start)!=2 or len(end)!=2 or not all(math.isfinite(float(v)) for v in (*start,*end)):raise ValueError('Finite XY section endpoints required')
    distance=math.hypot(end[0]-start[0],end[1]-start[1])
    if distance<1e-6:raise ValueError('Section endpoints coincide')
    u=((end[0]-start[0])/distance,(end[1]-start[1])/distance)
    return u,(-u[1],u[0]),distance


def slices(triangles,start,end):
    u,n,length=frame(start,end)
    output={};coplanar=Counter();coordinates={}
    def key(point):return tuple(round(float(v),8) for v in point)
    def edge(a,b):return tuple(sorted((key(a),key(b))))
    for triangle in triangles:
        distances=[(p[0]-start[0])*n[0]+(p[1]-start[1])*n[1] for p in triangle]
        if all(abs(v)<=1e-8 for v in distances):
            for a,b in ((0,1),(1,2),(2,0)):
                k=edge(triangle[a],triangle[b]);coplanar[k]+=1;coordinates[k]=[triangle[a],triangle[b]]
            continue
        points={key(p):p for p,d in zip(triangle,distances) if abs(d)<=1e-8}
        for a,b in ((0,1),(1,2),(2,0)):
            if distances[a]*distances[b]<-1e-16:
                t=distances[a]/(distances[a]-distances[b])
                p=[triangle[a][j]+t*(triangle[b][j]-triangle[a][j]) for j in range(3)]
                points[key(p)]=p
        if len(points)==2:
            a,b=points.values();output[edge(a,b)]=[a,b]
    for k,count in coplanar.items():
        if count==1:output[k]=coordinates[k]
    clipped=[]
    for a,b in output.values():
        sa=(a[0]-start[0])*u[0]+(a[1]-start[1])*u[1]
        sb=(b[0]-start[0])*u[0]+(b[1]-start[1])*u[1]
        bounds=clip((sa,0.),(sb,0.),length,1.)
        if bounds:
            lo,hi=bounds
            clipped.append([[a[j]+t*(b[j]-a[j]) for j in range(3)] for t in (lo,hi)])
    return clipped


def clip(a,b,length,band):
    lo,hi=0.,1.
    for index,lower,upper in ((0,0.,length),(1,-band,band)):
        delta=b[index]-a[index]
        if abs(delta)<1e-12:
            if not lower-1e-9<=a[index]<=upper+1e-9:return None
        else:
            first,last=sorted(((lower-a[index])/delta,(upper-a[index])/delta))
            lo=max(lo,first);hi=min(hi,last)
            if hi-lo<=1e-10:return None
    return lo,hi


def rows_for(segments,string_id):
    return [dict(string_id=string_id,segment_index=index,point_index=j,x=point[0],y=point[1],z=point[2],d1=attrs[0],d2=attrs[1],d3=attrs[2])
            for index,(points,attrs) in enumerate(segments) for j,point in enumerate(points)]


def folder_for(root,section_id):
    folder=(root/'runs/deposit-sections'/checked_id(section_id)).resolve()
    if not folder.is_relative_to(root.resolve()/'runs/deposit-sections'):raise ValueError('Section directory escaped installation')
    return folder


def check_files(folder,hashes):
    for name,digest in hashes.items():
        path=(folder/name).resolve()
        if not path.is_relative_to(folder.resolve()) or sha(path)!=digest:raise ValueError('Section artifact changed: '+name)


def annotation_inputs(source):
    names=('mesh.json','trajectory.csv','native_collar.csv','native_assay.csv','assay.csv','input/assay.csv',
           'native_lithology.csv','lithology.csv','input/lithology.csv')
    return {name:sha(source/name) if (source/name).is_file() else None for name in names}


def check_annotation_inputs(source,prepared):
    expected=prepared.get('binding',{}).get('annotation_inputs_sha256')
    if expected is not None and annotation_inputs(source)!=expected:
        raise ValueError('Section annotation source changed; prepare a new source-bound section')


def write_interval_register(path,manifest):
    """One row per displayed piece; source record identity prevents sample double counting."""
    fields=['kind','piece_index','source_file','source_table_record','original_source_line',
            'sample_id','sample_id_kind','hole_id','element','value','raw_value','status','unit','detection_limit',
            'source_depth_from_m','source_depth_to_m','displayed_depth_from_m','displayed_depth_to_m',
            'unrendered_depth_remainders_m','x0_m','y0_m','z0_m','x1_m','y1_m','z1_m']
    with Path(path).open('x',encoding='utf-8-sig',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=fields);writer.writeheader()
        for kind in ('assay','lithology'):
            source=manifest[kind]
            for i,piece in enumerate(source['intervals']):
                row={key:piece.get(key,'') for key in ('original_source_line','sample_id','sample_id_kind',
                     'hole_id','element','value','raw_value','status','unit','detection_limit')}
                if kind=='lithology':row.update(value=piece['lithology'],raw_value=piece['lithology'],status='logged',unit='lithology_code')
                row.update(kind=kind,piece_index=i,source_file=source['source_file'],source_table_record=piece['source_row'],
                           source_depth_from_m=piece['depth_from'],source_depth_to_m=piece['depth_to'],
                           displayed_depth_from_m=piece['displayed_depth_from'],displayed_depth_to_m=piece['displayed_depth_to'],
                           unrendered_depth_remainders_m=json.dumps(piece['unrendered_remainders'],separators=(',',':')))
                row.update({axis+str(j)+'_m':point[k] for j,point in enumerate(piece['world_points']) for k,axis in enumerate('xyz')})
                writer.writerow(row)


def prepare(root,params):
    source,plan,proof=successful(root,params['run_id'])
    start,end=params['start_xy_m'],params['end_xy_m'];u,n,length=frame(start,end)
    band=float(params['half_width_m'])
    if not math.isfinite(band) or band<=0:raise ValueError('Positive finite section half width required')
    dest=folder_for(root,params['section_id'])
    template=root/'templates/section-delivery/native_plot.tcl.template'
    binding=dict(request=params,plan_sha256=sha(source/'plan.json'),proof_sha256=sha(source/'verified.json'),
                 implementation_sha256=sha(__file__),template_sha256=sha(template),
                 annotation_helper_sha256=sha(Path(__file__).resolve().parents[1]/'src/surpac_bridge/section_annotations.py'),
                 annotation_inputs_sha256=annotation_inputs(source))
    if dest.exists():
        if not (dest/'prepared.json').is_file():raise ValueError('Unfinished section preparation exists; preserve it and choose a fresh section ID')
        old=read_json(dest/'prepared.json')
        if old['binding']!=binding:raise ValueError('Section ID binds a different request; preserve it and choose a new ID')
        check_files(dest,old['files']);return dict(old,reused=True)
    mesh=read_json(source/'mesh.json');triangles=[[mesh['points'][i] for i in face] for face in mesh['faces']]
    cut=slices(triangles,start,end)
    tracks=defaultdict(list)
    with (source/'trajectory.csv').open(encoding='utf-8-sig',newline='') as stream:
        for row in csv.DictReader(stream):tracks[row['hole_id']].append([float(row[k]) for k in ('depth','x','y','z')])
    world=[];projected=[]
    for hole,points in sorted(tracks.items()):
        points.sort()
        for a,b in zip(points,points[1:]):
            def xy(p):return ((p[1]-start[0])*u[0]+(p[2]-start[1])*u[1],(p[1]-start[0])*n[0]+(p[2]-start[1])*n[1])
            limits=clip(xy(a),xy(b),length,band)
            if limits:
                ends=[[a[j]+t*(b[j]-a[j]) for j in range(4)] for t in limits]
                attrs=(hole,'native_check_point_polyline','display_depth_approx')
                world.append(([p[1:] for p in ends],attrs))
                projected.append(([[xy(p)[0],p[3],0.] for p in ends],attrs))
    meshworld=[(points,('mesh_section','','triangle_plane_intersection')) for points in cut]
    meshflat=[([[(p[0]-start[0])*u[0]+(p[1]-start[1])*u[1],p[2],0.] for p in points],attrs) for points,attrs in meshworld]
    if not cut:raise ValueError('Section does not intersect this finite model mesh')
    dest.mkdir(parents=True,exist_ok=False)
    for name,rows in [('section_world_points.str',rows_for(world,1)+rows_for(meshworld,2)),
                      ('section_projected_intervals.str',rows_for(projected,1)),('section_envelope_slices.str',rows_for(meshflat,2))]:
        write_native_string(dest/name,rows)
    manifest=build_section_annotation_manifest(params,source,tracks,start,end,band,plan=plan,proof=proof)
    annotation_rows=build_plot_annotations(manifest,rows_for(projected,1)+rows_for(meshflat,2))
    write_native_string(dest/'section_annotations.str',annotation_rows)
    put(dest/'section_annotations.json',manifest)
    write_interval_register(dest/'section_interval_register.csv',manifest)
    values={'delivery_id':params['section_id'],'section_id':params['section_id'],'output_prefix':'section',
        'minscale':'1.0','sheet':'A3','orient':'Landscape','grid':'OBA3','border_id':'BORD','title':'NMA3',
        'title_line1':params.get('title_line1','Surpac Agent Section '+params['section_id']),
        'title_line2':params.get('title_line2','Source '+params['run_id']+' | Units: m | Assay: '+manifest['assay'].get('unit','UNKNOWN')),
        'title_line3':params.get('title_line3','Conditional model | Lithology: '+manifest['lithology']['status']+' | Density/QAQC: UNAVAILABLE'),'ygli':'10','xgli':'10'}
    script=template.read_text(encoding='utf8')
    for key,value in values.items():script=script.replace('{{'+key+'}}',literal_scalar(value))
    if '{{' in script:raise ValueError('Unresolved plot template placeholder')
    (dest/'native_plot.tcl').write_text(script,encoding='utf8')
    reopen=(root/'surpac/session/verify_section_reopen.tcl').read_text(encoding='utf8')
    original='section_projected_intervals section_envelope_slices}'
    if original not in reopen:raise ValueError('Native reopen template structure changed; inspect before preparing')
    reopen=reopen.replace(original,'section_projected_intervals section_envelope_slices section_annotations}')
    reopen=reopen.replace('set code [catch {','puts $out "plot_editor_before\\t$previousPlotEditor"\nset code [catch {',1)
    reopen+='\nif {$code != 0} {exit 1}\nexit 0\n'
    (dest/'native_reopen.tcl').write_text(reopen,encoding='utf8')
    receipt=dict(schema='deposit-section/v1',state='PREPARED',binding=binding,section_id=params['section_id'],
        run_id=params['run_id'],world_str=str(dest/'section_world_points.str'),section_str=str(dest/'section_projected_intervals.str'),
        mesh_section_str=str(dest/'section_envelope_slices.str'),annotations_str=str(dest/'section_annotations.str'),
        annotations_manifest=str(dest/'section_annotations.json'),hole_segments=len(world),mesh_segments=len(cut),
        interval_register_csv=str(dest/'section_interval_register.csv'),
        hole_labels_count=len(manifest['hole_labels']),lithology_status=manifest['lithology']['status'],
        assay_status=manifest['assay']['status'],native_reopen_required=True,
        units='m',plot_axes='X=distance from start along line; Y=elevation; Z=0',
        limits=['Drillhole displays join existing native trajectory check points by straight segments; not exact curved traces or invented survey stations.',
                'Plane intersections show the chosen conditional mesh; they do not validate geology. No density, QAQC or measured structures invented.'],
        files={p.name:sha(p) for p in dest.iterdir() if p.is_file()})
    put(dest/'prepared.json',receipt)
    return receipt


def launch(root,params):
    dest=folder_for(root,params['section_id']);prepared=read_json(dest/'prepared.json')
    if sha(dest/'prepared.json')!=params['prepared_sha256']:raise ValueError('Section preparation digest changed')
    source,_,_=successful(root,prepared['run_id']);check_annotation_inputs(source,prepared);check_files(dest,prepared['files'])
    if (dest/'plot_job.json').exists():return status(root,params)
    token=hashlib.sha256((params['section_id']+params['prepared_sha256']).encode()).hexdigest()
    owner='deposit-section-'+token[:20]
    acquire_native_lock(root,dict(run_id=owner,token=token,scope='dedicated_plot_process'))
    job=dict(state='LAUNCHING',owner=owner,token=token,prepared_sha256=params['prepared_sha256'])
    put(dest/'plot_job.json',job)
    try:
        job['defaults']=isolate_native_config(dest/'defaults-display.ssi',root)
        with (dest/'plot.stdout.log').open('xb') as stdout,(dest/'plot.stderr.log').open('xb') as stderr:
            process=launch_surpac([str(surpac_executable(root)),'-trans',job['defaults']['startup_translate'],'-defaults','defaults-display.ssi','native_plot.tcl'],
                root=root,cwd=dest,env=dict(os.environ,SURPAC2_PICTURE='msw/window0'),
                stdout=stdout,stderr=stderr)
        identity=_process_identity(process.pid)
        job.update(state='RUNNING',pid=process.pid,start_time=str(identity[1]) if identity else None,
            execution_desktop=getattr(process,'desktop_name','isolated_guest_desktop'))
        (dest/'plot_job.json').write_text(json.dumps(job,ensure_ascii=False,indent=2),encoding='utf8')
        return dict(state='RUNNING',pid=process.pid,section_id=params['section_id'])
    except OSError as error:
        job.update(state='FAILED',error=str(error));(dest/'plot_job.json').write_text(json.dumps(job),encoding='utf8')
        release_native_lock(root,owner,token);raise


def status(root,params):
    dest=folder_for(root,params['section_id']);prepared=read_json(dest/'prepared.json');job=read_json(dest/'plot_job.json')
    if sha(dest/'prepared.json')!=job['prepared_sha256']:raise ValueError('Prepared section changed')
    source,_,_=successful(root,prepared['run_id']);check_annotation_inputs(source,prepared);check_files(dest,prepared['files'])
    if job['state']=='SUCCEEDED':check_files(dest,job['output_hashes']);return job
    if job.get('plot_verified') and prepared.get('native_reopen_required'):
        return reconcile_reopen(root,dest,prepared,job)
    if job['state']=='FAILED' and not job.get('pid'):return job
    if not job.get('pid'):
        return dict(job,state='UNKNOWN_REQUIRES_RECONCILIATION',error='Recorded launch has no proven PID; preserve and reconcile this section, never relaunch it blindly')
    alive=process_alive(job.get('pid',0));identity=_process_identity(job['pid']) if alive is True else None
    if alive is not False and not (identity and job.get('start_time') and str(identity[1])!=job['start_time']):
        return dict(job,state='RUNNING' if alive else 'UNKNOWN_REQUIRES_RECONCILIATION')
    release_native_lock(root,job['owner'],job['token'])
    try:
        receipt=dict(line.split('\t',1) for line in (dest/'native_plot_receipt.tsv').read_text(encoding='utf8').splitlines() if '\t' in line)
        if receipt.get('state')!='completed' or receipt.get('delivery_id')!=prepared['section_id'] or receipt.get('pid')!=str(job['pid']):raise ValueError('Native plot receipt identity or state differs')
        if receipt.get('plot_editor_before')!=receipt.get('plot_editor_after') or receipt.get('restore_errors'):raise ValueError('Native plot option was not restored')
        if sha(job['defaults']['source'])!=job['defaults']['sha256']:raise ValueError('Installation defaults changed during this job; preserve evidence before attributing the change')
        checks={}
        names=['section_world_points.str','section_projected_intervals.str','section_envelope_slices.str']
        if prepared.get('annotations_str'):names.append('section_annotations.str')
        for name in names:
            checks[name]=verify_geometry(read_native_string(dest/name),read_native_string(dest/name.replace('.str','_readback.str')))
        if prepared.get('annotations_str'):
            from surpac_bridge.image_artifacts import read_png
            checks['annotation_preview'],_=read_png(root,str((dest/'section_preview.png').relative_to(root)),sha(dest/'section_preview.png'))
            if 'annotation_text_drawn' not in (dest/'native_plot_trace.tsv').read_text(encoding='utf8'):
                raise ValueError('Native annotation drawing was not recorded')
        from section_delivery import validate_dwf
        dwf=dest/receipt['dwf_file']
        if not dwf.resolve().is_relative_to(dest) or dwf.stat().st_size!=int(receipt['dwf_bytes']):raise ValueError('Native DWF path or size differs')
        checks['dwf']=validate_dwf(dwf)
        job.update(state='SUCCEEDED',checks=checks,dwf=str(dwf),originals_preserved=True,
                    native_annotations_rendered=bool(prepared.get('annotations_str')),
                    output_hashes={p.name:sha(p) for p in dest.iterdir() if p.is_file() and (p.suffix.lower() in {'.dwf','.png'} or p.name.endswith('_readback.str') or p.name=='native_plot_receipt.tsv')})
    except Exception as error:job.update(state='VERIFICATION_FAILED',error=str(error))
    if job['state']=='SUCCEEDED' and prepared.get('native_reopen_required'):
        job.update(state='RUNNING',phase='native_reopen',plot_verified=True)
        (dest/'plot_job.json').write_text(json.dumps(job,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf8')
        return reconcile_reopen(root,dest,prepared,job)
    (dest/'plot_job.json').write_text(json.dumps(job,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf8')
    return job


def reconcile_reopen(root,dest,prepared,job):
    """Fresh native DWF recall and STR export, reconciled by the original section ID."""
    folder=dest/'native-reopen';path=dest/'reopen_job.json'
    names=['section_world_points.str','section_projected_intervals.str',
           'section_envelope_slices.str','section_annotations.str']
    if not path.exists():
        owner='section-reopen-'+job['owner']
        token=hashlib.sha256((job['token']+'-reopen').encode()).hexdigest()
        try:acquire_native_lock(root,dict(run_id=owner,token=token,scope='dedicated_section_reopen'))
        except FileExistsError as error:
            return dict(job,state='RUNNING',phase='waiting_for_native_reopen',next_action=str(error))
        reopen=dict(state='LAUNCHING',owner=owner,token=token,prepared_sha256=job['prepared_sha256'])
        put(path,reopen)
        try:
            folder.mkdir(exist_ok=False)
            for name in names:shutil.copyfile(dest/name,folder/name)
            shutil.copyfile(dest/'section.dwf',folder/'section_h_h.dwf')
            shutil.copyfile(dest/'native_reopen.tcl',folder/'native_reopen.tcl')
            reopen['source_hashes']={p.name:sha(p) for p in folder.iterdir() if p.is_file()}
            reopen['defaults']=isolate_native_config(folder/'defaults-display.ssi',root)
            with (folder/'stdout.log').open('xb') as out,(folder/'stderr.log').open('xb') as err:
                process=launch_surpac([str(surpac_executable(root)),'-trans',reopen['defaults']['startup_translate'],
                    '-defaults','defaults-display.ssi','native_reopen.tcl'],root=root,cwd=folder,
                    stdout=out,stderr=err,env=dict(os.environ,SURPAC2_PICTURE='msw/window0'))
            identity=_process_identity(process.pid)
            reopen.update(state='RUNNING',pid=process.pid,start_time=str(identity[1]) if identity else None,
                          execution_desktop=getattr(process,'desktop_name','isolated_guest_desktop'))
        except OSError as error:
            reopen.update(state='FAILED',error=str(error));release_native_lock(root,owner,token)
        path.write_text(json.dumps(reopen,ensure_ascii=False,indent=2),encoding='utf8')
        return dict(job,state='RUNNING',phase='native_reopen',reopen=reopen)
    reopen=read_json(path)
    if reopen['state']=='FAILED':
        job.update(state='VERIFICATION_FAILED',phase='native_reopen',reopen=reopen)
    elif not reopen.get('pid'):
        return dict(job,state='UNKNOWN_REQUIRES_RECONCILIATION',phase='native_reopen',
                    error='Recorded native reopen has no proven PID; preserve this section, never replay blindly')
    else:
        alive=process_alive(reopen['pid']);identity=_process_identity(reopen['pid']) if alive is True else None
        if alive is not False and not (identity and reopen.get('start_time') and str(identity[1])!=reopen['start_time']):
            return dict(job,state='RUNNING' if alive else 'UNKNOWN_REQUIRES_RECONCILIATION',phase='native_reopen',reopen=reopen)
        release_native_lock(root,reopen['owner'],reopen['token'])
        try:
            check_files(folder,reopen['source_hashes'])
            receipt=dict(line.split('\t',1) for line in (folder/'native_reopen_receipt.tsv').read_text(encoding='utf8').splitlines() if '\t' in line)
            if receipt.get('pid')!=str(reopen['pid']) or receipt.get('state')!='dwf_recalled_for_visual_check':
                raise ValueError('Native section reopen receipt identity or state differs')
            if receipt.get('plot_preview_status')!='0' or receipt.get('dwf_recall_status')!='0':
                raise ValueError('Native section DWF recall failed')
            if receipt.get('plot_editor_before')!=receipt.get('plot_editor_after') or 'plot_editor_restore_error' in receipt:
                raise ValueError('Native reopen plot option was not restored')
            if sha(reopen['defaults']['source'])!=reopen['defaults']['sha256']:
                raise ValueError('Installation defaults changed during native reopen')
            checks={name:verify_geometry(read_native_string(dest/name),read_native_string(folder/name.replace('.str','_readback.str'))) for name in names}
            reopen.update(state='VERIFIED',receipt=receipt,checks=checks,original_generation_ended=True)
            job['checks']['dwf']['native_reopen_verified']=True
            job.update(state='SUCCEEDED',phase='completed',native_reopen_verified=True,reopen=reopen)
            job['output_hashes'].update({p.relative_to(dest).as_posix():sha(p) for p in folder.iterdir()
                if p.is_file() and (p.name.endswith('_readback.str') or p.name=='native_reopen_receipt.tsv')})
        except Exception as error:
            reopen.update(state='VERIFICATION_FAILED',error=str(error))
            job.update(state='VERIFICATION_FAILED',phase='native_reopen',reopen=reopen,error=str(error))
        path.write_text(json.dumps(reopen,ensure_ascii=False,indent=2),encoding='utf8')
    (dest/'plot_job.json').write_text(json.dumps(job,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf8')
    return job


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('action',choices=('prepare','launch','status'));parser.add_argument('--params-json',required=True)
    args=parser.parse_args()
    try:
        params=json.loads(args.params_json);result={'prepare':prepare,'launch':launch,'status':status}[args.action](ROOT,params)
        if args.action=='prepare':result['prepared_sha256']=sha(folder_for(ROOT,params['section_id'])/'prepared.json')
        print(json.dumps(result,ensure_ascii=False,allow_nan=False))
    except Exception as error:
        print(json.dumps({'error':str(error)},ensure_ascii=False));raise SystemExit(1)
