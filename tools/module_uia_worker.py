"""One private module request in a fresh disposable helper process."""
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'src'))
from surpac_bridge.module_uia import execute

request_path = Path(sys.argv[1]).resolve(strict=True)
if not request_path.is_relative_to(ROOT/'runs/module-uia/requests'):
    raise ValueError('Use an owned module request file')
print(json.dumps(execute(ROOT, json.loads(request_path.read_text('utf8'))), ensure_ascii=False))
