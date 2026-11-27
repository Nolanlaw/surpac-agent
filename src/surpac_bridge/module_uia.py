"""UIA patterns for verified Surpac WPF children on the same private desktop."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
from uuid import uuid4

from .gui_control import write_json
from .java_control_service import JavaControlService
from .native_process import windows_directory
from .runtime import scientific_python


class ModuleControlService(JavaControlService):
    """Reuse the Java/native lease, observations and deduplicated action receipts."""
    def _call(self, session_id, operation, **arguments):
        if operation not in {'windows', 'observe', 'invoke', 'set_text', 'capture', 'close_window'}:
            raise ValueError('Use an advertised UIA pattern; no physical-input fallback')
        binding = self._binding(session_id)
        if operation == 'set_text':
            from .native_functions import _validate_locations
            _validate_locations(binding['cwd'], None, {'path': arguments.get('text', '')})
        result = self.semantic_runner({'session_id': session_id, 'action': operation, **arguments})
        return result['windows'] if operation == 'windows' else result

    def _semantic_helper(self, request):
        directory = self.root / 'runs/module-uia/requests'
        directory.mkdir(parents=True, exist_ok=True)
        if not directory.resolve().is_relative_to(self.root):
            raise ValueError('Module helper state escaped the installation')
        path = directory / (uuid4().hex + '.json')
        write_json(path, request)
        result = subprocess.run([str(scientific_python(self.root)), '-X', 'utf8', '-B',
            str(self.root / 'tools/module_uia_worker.py'), str(path)], cwd=self.root,
            stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding='utf8', timeout=30,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        path.with_suffix('.stderr.txt').write_text(result.stderr, encoding='utf8')
        if result.returncode:
            raise RuntimeError('Owned UIA helper failed; no input fallback: ' + result.stderr[-1600:])
        return json.loads(result.stdout)


def _executable(root):
    source = root / 'tools/module_uia_worker.cs'
    raw = source.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    directory = root / 'runs/module-uia/helpers' / digest
    directory.mkdir(parents=True, exist_ok=True)
    if not directory.resolve().is_relative_to(root):
        raise ValueError('Module helper cache escaped the installation')
    executable = directory / 'module_uia_worker.exe'
    if not executable.is_file():
        framework = Path(windows_directory()) / 'Microsoft.NET/Framework64/v4.0.30319'
        compiler = framework / 'csc.exe'
        if not compiler.is_file():
            raise ValueError('The installed Windows NET4 compiler is required for this optional module bridge')
        temporary = directory / (uuid4().hex + '.exe')
        args = [str(compiler), '/nologo', '/target:exe', '/out:' + str(temporary),
            '/r:' + str(framework / 'WPF/UIAutomationClient.dll'),
            '/r:' + str(framework / 'WPF/UIAutomationTypes.dll'),
            '/r:' + str(framework / 'WPF/WindowsBase.dll'),
            '/r:' + str(framework / 'System.Web.Extensions.dll'),
            '/r:' + str(framework / 'System.Drawing.dll'), str(source)]
        built = subprocess.run(args, capture_output=True, text=True, encoding='mbcs', timeout=20,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        write_json(directory / 'compile.json', {'exit_code': built.returncode, 'stdout': built.stdout,
            'stderr': built.stderr, 'source_sha256': digest})
        if built.returncode:
            raise RuntimeError('UIA helper compilation failed: ' + built.stdout[-2000:])
        temporary.replace(executable)
        write_json(directory / 'binary.json', {'source_sha256': digest,
            'sha256': hashlib.sha256(executable.read_bytes()).hexdigest()})
    receipt = json.loads((directory / 'binary.json').read_text('utf8'))
    if receipt['source_sha256'] != digest or receipt['sha256'] != hashlib.sha256(executable.read_bytes()).hexdigest():
        raise ValueError('Compiled UIA helper changed; preserve and reconcile the cache')
    return executable


def select_window(windows, window_id=None):
    eligible = [item for item in windows if item.get('visible') and
        (item['class_name'].startswith('HwndWrapper[') or item['class_name'] == '#32770')]
    if window_id is not None:
        eligible = [item for item in eligible if item['hwnd'] == window_id]
        if len(eligible) != 1:
            raise ValueError('Select a current verified module window')
        return eligible[0], eligible
    dialogs = [item for item in eligible if item['class_name'] == '#32770']
    if len(dialogs) == 1:
        return dialogs[0], eligible
    return (eligible[0] if len(eligible) == 1 else None), eligible


def execute(root, request, backend=None):
    from .java_controls import owned_binding
    from .native_dialogs import Win32DialogBackend
    root = Path(root).resolve()
    binding, launch = owned_binding(root, request['session_id'])
    backend = backend or Win32DialogBackend(binding['identity'], launch)
    selected, windows = select_window(backend.get_desktop_windows(), request.get('window_id'))
    public_windows = [{'window_id': item['hwnd'], 'title': item['title'], 'class': item['class_name'],
        'pid': item['pid'], 'process_generation': str(item['process_start_time'])} for item in windows]
    if request['action'] == 'windows':
        return {'windows': public_windows}
    if selected is None:
        return {'state': 'WINDOW_SELECTION_REQUIRED', 'windows': public_windows}
    if request['action'] not in {'observe', 'capture'}:
        target = request.get('target', {})
        if (str(target.get('module_start_time')) != str(selected['process_start_time'])
                or not isinstance(target.get('runtime_id'), list) or not target['runtime_id']):
            raise ValueError('Observed module process generation or node identity changed')
        if request['action'] == 'set_text':
            from .native_functions import _validate_locations
            _validate_locations(binding['cwd'], None, {'path': request.get('text', '')})
    identifier = uuid4().hex
    directory = root / 'runs/module-uia/calls'
    directory.mkdir(parents=True, exist_ok=True)
    if not directory.resolve().is_relative_to(root):
        raise ValueError('UIA call files escape the owned installation')
    request_path, output_path = directory / (identifier+'.request.json'), directory / (identifier+'.result.json')
    payload = dict(operation=request['action'], desktop=launch['execution_desktop'],
        window_id=selected['hwnd'], pid=selected['pid'], limit=600)
    payload.update({key: request[key] for key in ('target', 'text', 'action_name') if key in request})
    write_json(request_path, payload)
    completed = subprocess.run([str(_executable(root)), str(request_path), str(output_path)],
        cwd=root, stdin=subprocess.DEVNULL, capture_output=True, timeout=25,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if not output_path.is_file() or output_path.stat().st_size > 16 * 1024**2:
        raise RuntimeError('Owned UIA helper has no bounded result; reconcile before resending')
    result = json.loads(output_path.read_text('utf8'))
    if completed.returncode or not result.get('ok'):
        raise RuntimeError(result.get('error', 'Owned UIA helper returned an error'))
    value = result['value']
    for node in value.get('nodes', []):
        node['module_start_time'] = selected['process_start_time']
    value.update(windows=public_windows, window={'window_id': selected['hwnd'],
        'title': selected['title'], 'class': selected['class_name']},
        pid=selected['pid'], process_start_time=selected['process_start_time'],
        physical_input_sent=False, input_desktop_switch_sent=False, foreground_forced=False)
    return value
