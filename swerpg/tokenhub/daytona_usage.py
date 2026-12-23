"""Fetch instance-level prices for ended TokenHub jobs without changing evidence."""
import datetime as dt
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from experiment_results import ROOT, read, atomic
sys.path.insert(0,str(ROOT.parent/'daytona-codex'))
from check import get,api

oid=get(api+'/api-keys/current')['organizationId']
charges={}
for state in ('incomplete','completed'):
    for p in (ROOT/state).glob('tokenhub-compat/*/*/*/daytona/*/*/metadata.json'):
        m=read(p)
        if not m.get('instance_ids'):
            continue
        for phase,sid in m['instance_ids'].items():
            rows=get(f'https://analytics.app.daytona.io/organization/{oid}/sandbox/{sid}/usage',
                     params={'from':m['started_at'].replace('+00:00','Z'),
                             'to':dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')})
            if not rows:
                print('pending',m['run_id'],phase)
                continue
            charges.setdefault(m['run_id'],{})[phase]=rows
atomic(ROOT/'tokenhub-daytona-usage.json',json.dumps(charges,indent=2))
print('Daytona billed USD',sum(r['price'] for entry in charges.values() for rows in entry.values() for r in rows))
