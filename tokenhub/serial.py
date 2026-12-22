"""One explicit campaign. Never resume or retry an existing attempt."""
import datetime
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent))
from experiment_results import ROOT, read, atomic, grading_error

def run():
    matrix=read(HERE.parent/'experiment_matrix.json')
    jobs=[(p,a,m) for p in ('daytona','e2b','docker') for m,agents in matrix['models'].items() for a in agents]
    assert len(jobs)==len(set(jobs))==18
    if sys.argv[1]=='--continue-unstarted':
        series=(ROOT/'tokenhub-current').read_text().strip()
        log=ROOT/'series'/series
        old=read(log/'matrix.json')
        if old['models']!=matrix['models'] or old['versions']!=matrix['versions']:
            raise ValueError('Different campaign')
        atomic(log/'updated-matrix.json',json.dumps(matrix,indent=2))
    else:
        series=datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
        log=ROOT/'series'/series
        log.mkdir(parents=True,mode=0o700)
        atomic(log/'matrix.json',json.dumps(matrix,indent=2))
        atomic(ROOT/'tokenhub-current',series)
    seen=set()
    for p in ROOT.glob('*/tokenhub-compat/*/*/*/*/*/*/metadata.json'):
        data=read(p)
        if data.get('series')==series:
            if 'running' in p.parts or data.get('cleanup') not in ('verified_deleted','not_started'):
                raise RuntimeError('check cleanup')
            seen.add(data['position'])
    print('series',series,flush=True)
    for n,(platform,agent,model) in enumerate(jobs,1):
        if (log/'STOP').exists():raise SystemExit('paused')
        assert read(HERE.parent/'experiment_matrix.json')==matrix
        if n in seen:continue
        if model in matrix.get('skip_models',[]):
            print('skip',n,platform,model,flush=True)
            continue
        print('start',n,platform,agent,model,flush=True)
        env=dict(os.environ,TH_SERIES=series,TH_POSITION=str(n),PY=sys.executable)
        env.pop('RETRY_OF',None)
        with (log/f'{n:02}.log').open('x') as f:
            ret=subprocess.run(['bash',str(HERE/'run.sh'),platform,agent,model],env=env,stdout=f,stderr=subprocess.STDOUT)
        paths=[p for p in ROOT.glob('*/tokenhub-compat/*/*/*/*/*/*/metadata.json')
               if read(p).get('series')==series and read(p).get('position')==n]
        if len(paths)!=1:raise RuntimeError(f'Check preflight {n}')
        p=paths[0]
        meta=read(p)
        print('end',n,ret.returncode,meta.get('cleanup'),meta.get('gt_passed'),p.parent.name,flush=True)
        if meta.get('cleanup') not in ('verified_deleted','not_started') or 'running' in p.parts:
            raise RuntimeError('check cleanup')
        if 'completed' in p.parts and grading_error(p.parent):raise RuntimeError('check report')
        if 'budget' in (log/f'{n:02}.log').read_text(errors='replace').lower() and ret.returncode:
            raise RuntimeError('check spending')
        subprocess.run([sys.executable,str(HERE/'report.py')],check=True)

if __name__=='__main__':
    if sys.argv[1:] not in (['--start'],['--continue-unstarted']):raise SystemExit('Explicit --start required')
    with (ROOT/'.th-series.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        run()
