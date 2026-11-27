"""Bind installed forms to explicit commands through the vendor's help IDs.

No fuzzy labels, Tcl evaluation, network reads or registry changes. The alias
map, form bytes and original help page all participate in provenance.
"""
from functools import lru_cache
import hashlib
from pathlib import Path, PurePosixPath
import re
import xml.etree.ElementTree as ET

from .native_form_definitions import iter_commands, MAX_SOURCE_LENGTH
from .native_parameter_sources import documented_command_names
from .help_library import read_html_file


@lru_cache(maxsize=1024)
def form_help_id(text):
    for _, command in iter_commands(text):
        match = re.fullmatch(r'GuidoForm\s+[A-Za-z][A-Za-z0-9_]{0,79}\s+\{(.*)\}\s*', command, re.S)
        if match:
            ids = []
            for _, prop in iter_commands(match[1]):
                item = re.fullmatch(r'-help_id\s+"?(\d+)"?\s*', prop)
                if item:
                    ids.append(item[1])
            return ids[0] if len(ids) == 1 else None
    return None


@lru_cache(maxsize=1024)
def help_commands(raw):
    return documented_command_names(read_html_file(Path('.'), raw_bytes=raw))


def help_form_links(forms_dir, help_root, functions, decode, *, form_paths=None):
    """Return context→command associations, each backed by all three sources."""
    forms_dir, help_root = Path(forms_dir), Path(help_root)
    alias = help_root / 'Data/Alias.xml'
    if not alias.is_file() or not forms_dir.is_dir():
        return {}, []
    if not alias.resolve().is_relative_to(help_root.resolve()) or alias.stat().st_size > 2 * 1024**2:
        raise ValueError('Installed help alias map is redirected or unexpectedly large')
    alias_raw = alias.read_bytes()
    alias_sha = hashlib.sha256(alias_raw).hexdigest()
    maps = {}
    for element in ET.fromstring(alias_raw).findall('Map'):
        key, link = element.get('ResolvedId', ''), element.get('Link', '')
        relative = PurePosixPath(link)
        if (key.isdigit() and not relative.is_absolute() and '..' not in relative.parts
                and ':' not in link and '\\' not in link and relative.suffix.lower() in {'.htm', '.html'}):
            maps.setdefault(key, set()).add(relative.as_posix())
    paths = sorted(forms_dir.glob('*.tcl') if form_paths is None else form_paths)
    if len(paths) > 5000:
        raise ValueError('Installed form inventory exceeds the bounded catalog')
    associations, proofs = {}, []
    for path in paths:
        context = 'frm' + path.stem if path.stem.isdigit() else path.stem
        if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,79}', context):
            continue
        if not path.resolve().is_relative_to(forms_dir.resolve()) or path.stat().st_size > MAX_SOURCE_LENGTH:
            raise ValueError('Installed form is redirected or unexpectedly large')
        raw = path.read_bytes()
        help_id = form_help_id(decode(raw))
        for relative in sorted(maps.get(help_id, ())):
            page = help_root / 'Content' / relative
            if not page.is_file():
                continue
            if not page.resolve().is_relative_to((help_root / 'Content').resolve()) or page.stat().st_size > 2 * 1024**2:
                raise ValueError('Installed form help is redirected or unexpectedly large')
            page_raw = page.read_bytes()
            for command in help_commands(page_raw):
                name = command['function_name']
                if name not in functions:
                    continue
                proof = dict(function_name=name, form_context=context, help_id=help_id,
                    alias_map_sha256=alias_sha, form_sha256=hashlib.sha256(raw).hexdigest(),
                    document_id='Content/' + relative,
                    document_sha256=hashlib.sha256(page_raw).hexdigest(),
                    evidence_kind=command['evidence_kind'], line=command['line'])
                associations.setdefault(context, []).append(name)
                proofs.append(proof)
    return {context: sorted(set(names)) for context, names in associations.items()}, proofs
