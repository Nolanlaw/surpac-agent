"""Current-process Codex MCP arguments, preserving quotes on Windows PowerShell5."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys

def codex_arguments(root:Path,workspace:str)->list[str]:
    root=root.resolve(strict=True)
    python=root/'runtime/python.exe'
    server=root/('tools/agent_mcp.py' if (root/'tools/agent_mcp.py').is_file() else
                 'tools/isolated_mcp.py' if (root/'tools/isolated_mcp.py').is_file() else 'tools/mcp_server.py')
    if not python.is_file() or not server.is_file():raise ValueError('Use this launcher from an installed Surpac Agent directory')
    values={'command':str(python),'args':['-X','utf8','-B',str(server)],'cwd':str(root)}
    result=['-C',str(Path(workspace).resolve(strict=True))]
    for name,value in values.items():result+=['-c','mcp_servers.surpac.'+name+'='+json.dumps(value,ensure_ascii=False)]
    return result

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--codex-command',default='codex.exe')
    parser.add_argument('--workspace',default=str(Path.cwd()))
    parser.add_argument('--print-only',action='store_true')
    args,forward=parser.parse_known_args()
    root=Path(__file__).resolve().parents[1]
    argv=codex_arguments(root,args.workspace)
    if forward[:1]==['--']:forward=forward[1:]
    if args.print_only:
        print(json.dumps(dict(command=args.codex_command,arguments=argv+forward,global_configuration_written=False),ensure_ascii=False,indent=2));return 0
    executable=shutil.which(args.codex_command)
    if not executable:raise ValueError('Codex CLI executable not found; specify --codex-command with your existing codex.exe path')
    if Path(executable).suffix.lower() in ('.cmd','.bat'):raise ValueError('Specify the actual Codex CLI executable, not a batch shim; no shell-based argument rewrite is used')
    return subprocess.call([executable,*argv,*forward],shell=False)

if __name__=='__main__':
    try:raise SystemExit(main())
    except (ValueError,OSError) as error:print(str(error),file=sys.stderr);raise SystemExit(1)
