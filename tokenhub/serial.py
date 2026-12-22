"""One explicit campaign. Never resume or retry an existing attempt."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import datetime
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent))
from experiment_results import ROOT, read, atomic, grading_error, parallel_matrix, agent_matrix

def run(*, resume=False, model_filter=None, agent_filter=None, parallel=False, harbor=False):
    matrix=read(HERE.parent/'experiment_matrix.json')
    if resume:
        if model_filter is not None or agent_filter is not None or harbor:
            raise ValueError('Cannot change the selection of an existing campaign')
        series=(ROOT/'tokenhub-current').read_text().strip()
        log=ROOT/'series'/series
        old=read(log/'matrix.json')
        model_filter=old.get('selected_model')
        agent_filter=old.get('selected_agent')
        harbor=old.get('harbor',False)
        if old.get('parallel_platforms'):
            raise ValueError('Parallel trials do not resume automatically')
    if parallel and resume:
        raise ValueError('Parallel trials do not resume automatically')
    if harbor and (parallel or agent_filter!='pi' or model_filter!='deepseek-v4-1-flash-1214-standard'):
        raise ValueError('Harbor pilot requires serial Pi and DeepSeek')
    snapshot=(parallel_matrix(matrix,model_filter,agent_filter or 'opencode') if parallel
              else agent_matrix(matrix,agent_filter))
    if model_filter is not None and not parallel:
        if model_filter not in snapshot['models'] or model_filter in matrix.get('skip_models',[]):
            raise ValueError('Model not enabled in experiment_matrix.json')
        snapshot['selected_model']=model_filter
    if harbor:
        from tokenhub.harbor_solver import load_task, environment
        cfg=read(HERE.parent/'sandbox_resources.json')
        for platform in ('daytona','e2b','docker'):
            task=load_task(matrix['instance_id'],cfg,ROOT.parent,platform)
            environment(task, ROOT/'preflight',platform,cfg)
        snapshot['harbor']=True
    jobs=[(p,a,m) for p in ('daytona','e2b','docker') for m,agents in snapshot['models'].items() for a in agents]
    expected=3 if parallel else 6 if agent_filter else 12
    if len(jobs)!=len(set(jobs)) or len(jobs)!=expected:
        raise ValueError('Unexpected campaign size or duplicate combination')
    if resume:
        if (list(old['models'].items())!=list(snapshot['models'].items()) or old['versions']!=matrix['versions']
                or old['instance_id']!=matrix['instance_id'] or old['response_models']!=snapshot['response_models']):
            raise ValueError('Different campaign')
        atomic(log/'updated-matrix.json',json.dumps(snapshot,indent=2))
    else:
        series=datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
        log=ROOT/'series'/series
        log.mkdir(parents=True,mode=0o700)
        atomic(log/'matrix.json',json.dumps(snapshot,indent=2))
        atomic(ROOT/'tokenhub-current',series)
    seen=set()
    for p in ROOT.glob('*/tokenhub-compat/*/*/*/*/*/*/metadata.json'):
        data=read(p)
        if data.get('series')==series:
            if 'running' in p.parts or data.get('cleanup') not in ('verified_deleted','not_started'):
                raise RuntimeError('check cleanup')
            seen.add(data['position'])
    print('series',series,flush=True)
    def attempt(item):
        n,(platform,agent,model)=item
        if model_filter is not None and model!=model_filter:return
        if (log/'STOP').exists():raise SystemExit('paused')
        assert read(HERE.parent/'experiment_matrix.json')==matrix
        if n in seen:return
        if model in snapshot.get('skip_models',[]):
            print('skip',n,platform,model,flush=True)
            return
        print(f'start {n} {platform} {agent} {model}\n',end='',flush=True)
        env=dict(os.environ,TH_SERIES=series,TH_POSITION=str(n),PY=sys.executable)
        env.pop('RETRY_OF',None)
        cmd=['bash',str(HERE/'run.sh'),platform,agent,model]
        if parallel:cmd.append('--parallel-platforms')
        if harbor:cmd.append('--harbor')
        with (log/f'{n:02}.log').open('x') as f:
            ret=subprocess.run(cmd,env=env,stdout=f,stderr=subprocess.STDOUT)
        paths=[p for p in ROOT.glob('*/tokenhub-compat/*/*/*/*/*/*/metadata.json')
               if read(p).get('series')==series and read(p).get('position')==n]
        if len(paths)!=1:raise RuntimeError(f'Check preflight {n}')
        p=paths[0]
        meta=read(p)
        print(f"end {n} {ret.returncode} {meta.get('cleanup')} {meta.get('gt_passed')} {p.parent.name}\n",
              end='',flush=True)
        if meta.get('cleanup') not in ('verified_deleted','not_started') or 'running' in p.parts:
            raise RuntimeError('check cleanup')
        if 'completed' in p.parts and grading_error(p.parent):raise RuntimeError('check report')
        if ret.returncode:
            output=(log/f'{n:02}.log').read_text(errors='replace').lower()
            if 'budget' in output:raise RuntimeError('check spending')
            if 'unexpected response model' in output or 'unexpected request model' in output:
                raise RuntimeError('check model mapping')
        if not parallel:
            subprocess.run([sys.executable,str(HERE/'report.py')],check=True)

    if parallel:
        try:
            with ThreadPoolExecutor(max_workers=3) as pool:
                list(pool.map(attempt,enumerate(jobs,1)))
        finally:
            subprocess.run([sys.executable,str(HERE/'report.py')],check=True)
    else:
        for item in enumerate(jobs,1):
            attempt(item)

if __name__=='__main__':
    parser=argparse.ArgumentParser(allow_abbrev=False)
    mode=parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--start',action='store_true')
    mode.add_argument('--continue-unstarted',action='store_true')
    parser.add_argument('--model')
    parser.add_argument('--agent',choices=['mini-swe-agent','pi'],help='Choose one optional CLI instead of the default four pairs')
    parser.add_argument('--parallel-platforms',action='store_true')
    parser.add_argument('--harbor',action='store_true',help='Use the offline single-task Harbor solver')
    args=parser.parse_args()
    if args.continue_unstarted and (args.model or args.agent):
        parser.error('Cannot change the selection of an existing campaign')
    with (ROOT/'.th-series.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        run(resume=args.continue_unstarted,model_filter=args.model,agent_filter=args.agent,
            parallel=args.parallel_platforms,harbor=args.harbor)
