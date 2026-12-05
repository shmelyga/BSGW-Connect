"""Run the unchanged A planner locally; no private cargo or keys leave the computer."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

class PlannerUnavailable(RuntimeError):pass

def calculate(payload,timeout=5):
    data=json.dumps(payload,ensure_ascii=True,allow_nan=False)
    if len(data)>2*1024*1024:raise PlannerUnavailable('planner_input_limit')
    host=Path(__file__).with_name('supply_host.js')
    if os.name=='nt':
        engine=Path(os.environ.get('SystemRoot',r'C:\Windows'))/'System32'/'cscript.exe'
        command=[str(engine),'//nologo','//E:JScript',str(host)]
    else:
        engine=shutil.which('node')
        if not engine:raise PlannerUnavailable('planner_engine_unavailable')
        command=[engine,str(host)]
    with tempfile.TemporaryDirectory(prefix='bsgw-plan-') as folder:
        source=Path(folder)/'input.json';dest=Path(folder)/'output.json';source.write_text(data,encoding='utf-16')
        try:
            reply=subprocess.run(command+[str(source),str(dest)],capture_output=True,timeout=timeout,creationflags=0x08000000 if os.name=='nt' else 0)
            if reply.returncode or not dest.is_file() or dest.stat().st_size>4*1024*1024:raise PlannerUnavailable('planner_engine_failed')
            value=json.loads(dest.read_text(encoding='utf-16'))
            if not isinstance(value,dict) or not isinstance(value.get('plan'),dict):raise PlannerUnavailable('planner_response')
            return value
        except (OSError,ValueError,subprocess.TimeoutExpired) as exc:raise PlannerUnavailable('planner_engine_unavailable') from exc
