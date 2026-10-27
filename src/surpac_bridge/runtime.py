"""Explicit installation-local runtime bindings, without global settings.

The source checkout may bind its existing scientific interpreter. A distributable
installation prefers its own runtime/python.exe and never falls back to a path
from a developer's user profile. No executable is launched by reading bindings.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[2]


def settings(root: Path | None = None) -> dict:
    root=Path(root) if root is not None else ROOT
    path=root/'runtime.local.json'
    if not path.exists():
        return {}
    value=json.loads(path.read_text(encoding='utf-8-sig'))
    if not isinstance(value,dict) or value.get('schema')!='surpac-runtime/v1':
        raise ValueError('Invalid runtime.local.json schema; run installation diagnostics')
    if set(value)-{'schema','surpac_executable','scientific_python'}:
        raise ValueError('Unknown runtime binding field; preserve and correct runtime.local.json')
    for name in ('surpac_executable','scientific_python'):
        if name in value and (not isinstance(value[name],str) or not value[name].strip()):
            raise ValueError('Runtime binding must be a nonempty path: '+name)
    return value


def scientific_python(root: Path | None = None) -> Path:
    root=Path(root) if root is not None else ROOT
    configured=settings(root).get('scientific_python')
    if configured:
        path=Path(configured)
        return path if path.is_absolute() else (root/path).resolve()
    private=root/'runtime/python.exe'
    return private if private.is_file() else Path(sys.executable)


def surpac_executable(root: Path | None = None) -> Path:
    root=Path(root) if root is not None else ROOT
    configured=settings(root).get('surpac_executable')
    if not configured:
        # Discovery/diagnostics must remain available before first configuration.
        return root/'UNCONFIGURED_SURPAC/surpac2.exe'
    path=Path(configured)
    if not path.is_absolute() or path.name.casefold()!='surpac2.exe':
        raise ValueError('Bind an absolute installed Surpac surpac2.exe path')
    return path


def powershell_executable() -> Path:
    return Path(os.environ.get('SystemRoot','C:/Windows'))/'System32/WindowsPowerShell/v1.0/powershell.exe'


def surpac_share(root: Path | None = None) -> Path:
    return surpac_executable(root).parents[2]/'share'


def copy_native_defaults(destination: Path, root: Path | None = None) -> dict:
    """Copy this installation's defaults for a single job, without changing them."""
    import hashlib
    source=surpac_share(root)/'etc/defaults.ssi'
    original=source.read_bytes()
    target=Path(destination)
    with target.open('xb') as stream:
        stream.write(original)
    digest=hashlib.sha256(original).hexdigest()
    if hashlib.sha256(source.read_bytes()).hexdigest()!=digest:
        raise ValueError('Surpac defaults changed during copying; preserve this preparation and retry with a new job')
    return {'source':str(source),'sha256':digest,'job_copy':str(target)}


def isolate_native_config(destination: Path, root: Path | None = None) -> dict:
    """Bind SSI_ETC/SSI_PROFILES at process startup, including normal GUI exit.

    -defaults controls reading, not Surpac2020's normal-exit save directory.
    The documented -trans file controls logical directories before startup.
    Copies stay local to this job; they are never application bundle inputs.
    """
    import hashlib
    import shutil
    project=(Path(root) if root is not None else ROOT).resolve()
    target=Path(destination).resolve();share=surpac_share(root).resolve()
    if not target.is_relative_to(project) or target.is_relative_to(share):
        raise ValueError('Native configuration copy must stay in this project outside the Surpac installation')
    info=copy_native_defaults(destination,root)
    directory=target.parent/'native-config'
    directory.mkdir(exist_ok=False)
    source_hashes={};mutable=[]
    for name in ('etc','profiles'):
        source=(share/name).resolve(strict=True);output=directory/name
        output.mkdir()
        for entry in sorted(source.rglob('*')):
            if entry.is_symlink() or not entry.resolve().is_relative_to(source):
                raise ValueError('Native configuration contains a redirected file; preserve this preparation')
            if not entry.is_file():continue
            # Stored database connection profiles can contain credentials and
            # are unrelated to the supported explicit local MDB workflows.
            if entry.name.casefold()=='clientdb.ssi':continue
            relative=entry.relative_to(source)
            copied=output/relative;copied.parent.mkdir(parents=True,exist_ok=True)
            before=hashlib.sha256(entry.read_bytes()).hexdigest()
            shutil.copyfile(entry,copied)
            if hashlib.sha256(entry.read_bytes()).hexdigest()!=before or hashlib.sha256(copied.read_bytes()).hexdigest()!=before:
                raise ValueError('Native configuration changed during isolation; preserve and choose a fresh run')
            source_hashes[str(entry)]=before
            if name=='etc' and entry.name.casefold() in ('defaults.ssi','lastval.ssi','userdefaults.ssi','pbdefaults.ssi'):
                mutable.append(copied.relative_to(target.parent).as_posix())
    translation_source=share/'etc/translate_x64.ssi'
    try:text=translation_source.read_text(encoding='utf-8-sig')
    except UnicodeDecodeError:text=translation_source.read_text(encoding='gb18030')
    lines=text.splitlines();counts={'SSI_ETC:':0,'SSI_PROFILES:':0};result=[]
    for line in lines:
        logical=line.split(None,1)[0] if line.strip() else ''
        if logical in counts:
            counts[logical]+=1
            name='etc' if logical=='SSI_ETC:' else 'profiles'
            line=logical+'\t'+(directory/name).as_posix()+'/'
        result.append(line)
    if set(counts.values())!={1}:raise ValueError('Expected one SSI_ETC and SSI_PROFILES startup translation')
    translation=directory/'translate.ssi'
    # This Surpac2020 Windows build reads startup SSI paths using its native
    # Chinese code page. Native acceptance also checks the translated paths.
    translation.write_text('\n'.join(result)+'\n',encoding='gb18030',newline='\n')
    snapshot=directory/'source-manifest.json'
    snapshot.write_text(json.dumps(source_hashes,ensure_ascii=False,indent=2),encoding='utf8')
    info.update(startup_translate=translation.relative_to(target.parent).as_posix(),
        private_etc=str(directory/'etc'),private_profiles=str(directory/'profiles'),
        source_manifest=str(snapshot),mutable_native_files=mutable,
        isolation_scope='Process startup logicals; original files never written by this helper; local configuration copies not distributed')
    return info
