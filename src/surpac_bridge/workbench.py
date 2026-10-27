"""Small task-facing workbench API; fixed native recipes, exact plans and evidence."""
from __future__ import annotations
import ctypes
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from .spatial_contracts import plan_recompute
from .workbench_jobs import LocalJobStore,stream_sha256,write_atomic_json
ROOT=Path(__file__).resolve().parents[2]
PROPYTHON=Path("E:/ArcGIS/Pro37/bin/Python/envs/arcgispro-py3/python.exe")
NATIVE_RUNNER=ROOT/"tools/pro_workbench_job.py"
STORE=LocalJobStore(ROOT)
BASE=ROOT/"runs/v2-system-01"

def process_identity(pid):
    """Read exact process birth and image; a reused PID is not the owned process."""
    if os.name!="nt":
        return None
    from ctypes import wintypes
    k=ctypes.WinDLL("kernel32",use_last_error=True)
    k.OpenProcess.restype=wintypes.HANDLE
    k.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD]
    h=k.OpenProcess(0x1000|0x100000,False,int(pid))
    if not h:
        return {"alive":False} if ctypes.get_last_error()==87 else None
    try:
        k.GetExitCodeProcess.argtypes=[wintypes.HANDLE,ctypes.POINTER(wintypes.DWORD)]
        k.GetProcessTimes.argtypes=[wintypes.HANDLE]+[ctypes.POINTER(wintypes.FILETIME)]*4
        k.QueryFullProcessImageNameW.argtypes=[wintypes.HANDLE,wintypes.DWORD,wintypes.LPWSTR,ctypes.POINTER(wintypes.DWORD)]
        code=wintypes.DWORD();times=[wintypes.FILETIME() for _ in range(4)]
        length=wintypes.DWORD(32768);name=ctypes.create_unicode_buffer(length.value)
        if not k.GetExitCodeProcess(h,ctypes.byref(code)) or not k.GetProcessTimes(h,*(ctypes.byref(t) for t in times)) or not k.QueryFullProcessImageNameW(h,0,name,ctypes.byref(length)):
            return None
        return {"alive":code.value==259,"birth_filetime":(times[0].dwHighDateTime<<32)|times[0].dwLowDateTime,"image":str(Path(name.value).resolve())}
    finally:
        k.CloseHandle.argtypes=[wintypes.HANDLE];k.CloseHandle(h)

def inspect():
    source=json.loads((BASE/"native-public-01/verification.json").read_text("utf-8"))
    model=json.loads((BASE/"model-evidence-01/verification.json").read_text("utf-8"))
    common=json.loads((BASE/"model-evidence-01/common_support_verification.json").read_text("utf-8"))
    return {"status":"INSPECTED","arcgis_version":source["install_info"].get("Version"),"arcgis_signed_in":source["signed_in_token_present"],
        "registered_recipes":["w1-yukon","w2-changes","map-bundle"],"actions":["check","plan","execute","status/cancel","compare","restore"],
        "public_counts":{k:v["clipped_count"] for k,v in source["datasets"].items()},"independent_sites_in_exact_aoi":source["datasets"]["rgs_icpms"]["clipped_count"],
        "native_roundtrip":"runs/v2-gis-roundtrip-02/arcpy_return_receipt.json","common_support_volume_conserved":all(v["difference_m3"]==0 for v in common["volume_conservation"].values()),
        "density_recommendation":"Retain mean baseline; nested assay regression failed spatial validation", "resource_estimate":False,
        "issues":["Method-specific RGS locations differ; retain both","Vertical datum and measurement QAQC not supplied","Geological contact conflict remains unresolved","Assistant and human comparison not observed"]}

def _inputs(recipe):
    paths=[BASE/"public-input/registry.json",BASE/"native-public-01/verification.json",BASE/"native-features-01/verification.json",BASE/"dependency-baseline.json",NATIVE_RUNNER,Path(__file__),ROOT/"src/surpac_bridge/workbench_jobs.py"]
    if recipe=="map-bundle":paths += [BASE/"native-atlas-02/verification.json",ROOT/"deliverables/v2-system-01/public/native/yukon_evidence.aprx"]
    elif recipe=="w1-yukon":paths += [BASE/"public-input/clipped_rgs_icpms.json",ROOT/"tools/pro_workbench_data.py"]
    elif recipe=="w2-changes":paths += [BASE/"model-evidence-01/common_support_verification.json",BASE/"model-evidence-01/common_support_slices.csv"]
    else:raise ValueError("Unregistered native recipe")
    gdb=ROOT/("deliverables/v2-system-01/personal/native/workbench.gdb" if recipe=="w2-changes" else "deliverables/v2-system-01/public/native/evidence.gdb")
    paths += sorted(p for p in gdb.rglob("*") if p.is_file() and not p.name.lower().endswith(".lock"))
    return {f"input-{i}":p.relative_to(ROOT).as_posix() for i,p in enumerate(paths)}

def dependency_plan(title):
    native=ROOT/"runs/chat-native-update-01"
    hashes=lambda names:{name:stream_sha256(native/name) for name in names}
    nodes={"public_sources":{"depends":[],"recipe":"official-source-identity-v1","inputs":{"registry":stream_sha256(BASE/"public-input/registry.json")}},
        "public_native":{"depends":["public_sources"],"recipe":"native-w1-v1","inputs":{"verification":stream_sha256(BASE/"native-public-01/verification.json")}},
        "drill_geometry_input":{"depends":[],"recipe":"registered-collar-survey-interpretation-v1","inputs":hashes(["v1/native_collar.csv","v1/native_survey.csv","v1/native_interpretation.csv"])},
        "assay_input":{"depends":[],"recipe":"registered-assay-and-density-observations-v1","inputs":hashes(["v1/native_samples.csv"])},
        "composites":{"depends":["drill_geometry_input","assay_input"],"recipe":"accepted-2m-measured-coverage-v1","inputs":hashes(["composites.json"])},
        "geometry":{"depends":["drill_geometry_input"],"recipe":"accepted-native-domain-2020-v1","inputs":hashes(["v1/triangles.csv"])},
        "estimates":{"depends":["composites","geometry"],"recipe":"accepted-native-estimates-2020-v1","inputs":hashes(["v1/model.mdl","independent_verification.json"])},
        "comparison":{"depends":["estimates"],"recipe":"conservative-common-support-v1","inputs":{"proof":stream_sha256(BASE/"model-evidence-01/common_support_verification.json")}},
        "map_layout":{"depends":["public_native","comparison"],"recipe":{"title":title,"layout":"02_GEOCHEMISTRY"},"inputs":{"renderer":stream_sha256(NATIVE_RUNNER)}}}
    baseline=BASE/"dependency-baseline.json"
    previous=json.loads(baseline.read_text("utf-8"))["signatures"] if baseline.exists() else {}
    return plan_recompute(nodes,previous)

def plan(job_id,recipe,title="02  /  Method-qualified geochemistry"):
    if not isinstance(title,str) or not title.strip() or len(title)>90 or any(ord(c)<32 for c in title):
        raise ValueError("Title must be a nonempty single line of at most 90 characters")
    parameters={"title":title,"dependency_plan":dependency_plan(title),"scope":"project copies only; no global configuration changes"}
    return STORE.prepare(job_id,recipe,_inputs(recipe),parameters)

def execute(job_id,plan_sha256):
    result=STORE.submit_intent(job_id,plan_sha256)
    if not result.get("launch_granted"):
        return result
    job=STORE._job_dir(job_id)
    try:
        if not PROPYTHON.is_file():raise FileNotFoundError("Registered ArcGIS Python not found")
        with (job/"stdout.log").open("xb") as out,(job/"stderr.log").open("xb") as err:
            child=subprocess.Popen([str(PROPYTHON),"-X","utf8","-B",str(NATIVE_RUNNER),job_id],cwd=ROOT,stdin=subprocess.DEVNULL,stdout=out,stderr=err,
                creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0),env=dict(os.environ,PYTHONIOENCODING="utf-8",PYTHONUTF8="1"))
        signature=process_identity(child.pid)
        result=STORE.mark_running(job_id,child.pid)
        result["process_identity"]=signature;write_atomic_json(job/"job.json",result)
        return result
    except Exception as error:
        write_atomic_json(job/"receipt.json",{"job_id":job_id,"plan_sha256":plan_sha256,"state":"failed","error":"Native launch failed: "+str(error)})
        return STORE.reconcile(job_id,False,(job/"receipt.json").relative_to(ROOT).as_posix())

def status(job_id):
    job=STORE._job_dir(job_id)
    meta=json.loads((job/"job.json").read_text("utf-8"))
    actual=process_identity(meta["pid"]) if meta.get("pid") else None
    expected=meta.get("process_identity")
    alive=bool(actual and expected and actual.get("alive") and actual.get("birth_filetime")==expected.get("birth_filetime") and actual.get("image")==expected.get("image"))
    receipt=job/"receipt.json"
    result=STORE.reconcile(job_id,alive,receipt.relative_to(ROOT).as_posix() if receipt.exists() else None)
    result["owned_process_alive"]=alive
    if (job/"progress.json").exists():result["progress"]=json.loads((job/"progress.json").read_text("utf-8"))
    return result

def compare():
    proof=json.loads((BASE/"model-evidence-01/common_support_verification.json").read_text("utf-8"))
    for p,h in proof["artifact_sha256"].items():
        if stream_sha256(ROOT/p)!=h:raise ValueError("Comparison artifact drift: "+p)
    return {k:proof[k] for k in ("status","union_5m_cells","volume_conservation","slices","class_counts","limits")}
