"""Serial, pinned, uncached model gates with per-job provider context audits."""
import argparse
import json
import os
import subprocess
import time
import urllib.request
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument('--tree', type=Path, required=True)
parser.add_argument('--head', required=True)
parser.add_argument('--out', type=Path, required=True)
parser.add_argument('--discovery', action='store_true')
args = parser.parse_args()
args.tree = args.tree.resolve()
args.out = args.out.resolve()
args.out.mkdir(parents=True, exist_ok=True)
assert not any(args.out.iterdir()), "Use a new output directory; preserve earlier evidence"
evidence = 'packages/tally-agent/eval-evidence/'
py = '.venv/bin/python'
jobs = [
    ('test', ['.venv/bin/tally-agent', 'eval', '--split', 'test']),
    ('train', ['.venv/bin/tally-agent', 'eval', '--split', 'train']),
    ('imports', [py, evidence+'issue-110/run_uncached_effect_model_probes.py', '--mode', 'imports', '--out', str(args.out/'imports.json')]),
    ('bulk', [py, evidence+'issue-110/run_bulk_model_probe.py', '--out', str(args.out/'bulk.json')]),
]
for short, identity in [('phoenix','phoenix:tip-1'),('lightning','synthetic:lightning-fee'),('sat','synthetic:sat-fee')]:
    jobs.append((short,[py,evidence+'issue-110/run_mixed_unit_probe.py','--case',identity,'--out',str(args.out/f'{short}.json')]))
if args.discovery:
    jobs.append(('deletion-105',[py,evidence+'issue-132/run_deletion_probe.py','--out',str(args.out/'deletion-105.json')]))
else:
    jobs.append(('deletion-105',[py,evidence+'issue-113/run_model_case_probe.py','--case-id','105','--out',str(args.out/'deletion-105.json')]))
environment = {**os.environ, 'PYTHONUNBUFFERED':'1', 'TALLY_AGENT_NUM_CTX':'32768',
               'TALLY_AGENT_PROVIDER':'ollama', 'TALLY_AGENT_MODEL':'gemma4:e4b-it-qat',
               'TALLY_AGENT_API_BASE':'http://127.0.0.1:11434', 'TALLY_AGENT_TEMPERATURE':'0',
               'TALLY_AGENT_MAX_TOKENS':'4000', 'TALLY_AGENT_THINK':'0',
               'TALLY_AGENT_REPORTS_DIR':str(args.out)}
def head():
    return subprocess.check_output(['git','rev-parse','HEAD'],cwd=args.tree,text=True).strip()

status=[]
for name, command in jobs:
    assert head() == args.head, f'{name}: source changed before run'
    row=dict(name=name,source_commit=args.head,started_at=time.time(),command=command)
    status.append(row)
    (args.out/'jobs.json').write_text(json.dumps(status,indent=2)+'\n')
    print(f'Starting {name} at {args.head}',flush=True)
    with (args.out/f'{name}.log').open('w') as log:
        run=subprocess.run(command,cwd=args.tree,env=environment,stdout=log,stderr=subprocess.STDOUT)
    assert head() == args.head, f'{name}: source changed during run'
    row.update(returncode=run.returncode,finished_at=time.time())
    (args.out/'jobs.json').write_text(json.dumps(status,indent=2)+'\n')
    audit=args.out/f'{name}-context-audit.json'
    # GIN has one-second resolution. A later read-only request provides an
    # end-of-window log witness even when this was the final inference job.
    time.sleep(1.1)
    with urllib.request.urlopen('http://127.0.0.1:11434/api/ps', timeout=5) as response:
        response.read()
    time.sleep(0.1)
    subprocess.run(['python3',evidence+'issue-128/audit_ollama_context.py',
                    '--log','<home>/.ollama/logs/server.log',
                    '--timezone','America/New_York',
                    '--start',str(row['started_at']),'--end',str(row['finished_at']),
                    '--out',str(audit)],cwd=args.tree,check=True)
    assert json.loads(audit.read_text())['truncation_count']==0, f'{name}: provider silently truncated input'
    print(f'Finished {name}: exit {run.returncode}; no provider truncation',flush=True)
