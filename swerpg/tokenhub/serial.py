"""One explicit campaign. Never resume or retry an existing attempt."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import as_completed
import datetime
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent))
sys.path.insert(0,str(HERE.parent.parent))
from experiment_results import (ROOT, HARBOR_CAMPAIGN_SIZES, atomic, campaign_jobs, pool_matrix, grading_error,
                                harbor_campaign, harbor_matrix, pair_matrix, parallel_matrix,
                                read, validate_campaign)
from tokenhub.pool import platform_lock
from tokenhub.daytona_pool import DaytonaPool
from tokenhub.e2b_pool import E2BPool
from tokenhub.docker_pool import DockerPool

POOLS = {p.platform: p for p in (DaytonaPool, E2BPool, DockerPool)}

def run(*, platform=None, platforms=None, tasks=None, daytona_tasks=None, **options):
    if daytona_tasks is not None:
        if platform is not None or platforms is not None or tasks is not None:
            raise ValueError("Choose one pool")
        platforms, tasks = "daytona", daytona_tasks
    if platforms is not None and platform is not None:
        raise ValueError("Select platforms once")
    selected = platforms if platforms is not None else platform
    if selected is not None:
        if isinstance(selected, str):
            selected = [name.strip() for name in selected.split(",")]
        if (not selected or len(set(selected)) != len(selected)
                or any(name not in POOLS for name in selected)
                or (tasks is None and not options.get("resume"))):
            raise ValueError("Select distinct platforms and tasks, or resume those platforms")

        def start_pool(name):
            with platform_lock(ROOT, name) as fd:
                return campaign(pool_platform=name, pool_tasks=tasks, pool_fd=fd, **options)

        if len(selected) == 1:
            return start_pool(selected[0])
        outcomes = {}
        with ThreadPoolExecutor(max_workers=len(selected)) as workers:
            futures = {workers.submit(start_pool, name): name for name in selected}
            for future in as_completed(futures):
                name = futures[future]
                try:
                    future.result()
                    outcomes[name] = None
                except BaseException as exc:
                    outcomes[name] = exc
        failures = {name: exc for name, exc in outcomes.items() if exc is not None}
        if failures:
            summary = ", ".join(f"{name}: {type(exc).__name__}: {exc}" for name, exc in failures.items())
            raise RuntimeError("Platform pools finished with errors: " + summary)
        return outcomes
    if tasks is not None:
        raise ValueError("--tasks requires --platform")
    return campaign(**options)


def campaign(*, resume=False, model_filter=None, agent_filter=None, parallel=False, harbor=False,
             task_id=None, scope=None, pool_tasks=None, pool_platform=None, pool_fd=None):
    marker = ROOT/(f"tokenhub-current-{pool_platform}" if pool_platform else "tokenhub-current")
    matrix=read(HERE.parent/'experiment_matrix.json')
    if resume:
        if model_filter is not None or agent_filter is not None or harbor or task_id is not None or scope or parallel or pool_tasks is not None:
            raise ValueError('Cannot change the selection of an existing campaign')
        series=marker.read_text().strip()
        log=ROOT/'series'/series
        if (log/'STOP').exists() or (log/'BUDGET_STOP').exists():
            raise SystemExit('paused')
        snapshot=validate_campaign(matrix,read(log/'matrix.json'))
        if snapshot.get('pool_platform') != pool_platform:
            raise ValueError('Wrong pool for this series')
        if snapshot.get('parallel_platforms'):
            raise ValueError('Parallel trials do not resume automatically')
        model_filter=snapshot.get('selected_model')
        harbor=snapshot.get('harbor',False)
        if snapshot.get('dataset')=='SWERPG-Bench-v2.1':
            pool_tasks=snapshot.get('pool_tasks')
            task_id=snapshot.get('instance_id')
            scope=snapshot.get('harbor_scope')
    elif pool_tasks is not None:
        if not harbor or parallel or task_id is not None or scope is not None:
            raise ValueError('Select one Harbor pair and one platform pool only')
        snapshot=pool_matrix(matrix,pool_platform,pool_tasks,agent_filter,model_filter)
    else:
        if task_id is not None and (not harbor or parallel):
            raise ValueError('v2.1 tasks require serial --harbor')
        if harbor and task_id is None and (parallel or agent_filter!='pi' or model_filter!='deepseek-v4-1-flash-1214-standard'):
            raise ValueError('Harbor pilot requires serial Pi and DeepSeek')
        if scope is not None:
            if not task_id or model_filter is not None or agent_filter is not None:
                raise ValueError('Select a Harbor campaign or a single pair')
            snapshot=harbor_campaign(matrix,task_id,scope)
        elif task_id is not None:
            snapshot=harbor_matrix(matrix,task_id,agent_filter,model_filter)
        elif parallel:
            snapshot=parallel_matrix(matrix,model_filter,agent_filter)
        else:
            snapshot=pair_matrix(matrix,agent_filter,model_filter)
    if harbor:
        from tokenhub.harbor_solver import load_task, environment
        cfg=read(HERE.parent.parent/'sandbox_resources.json')
        if task_id is not None or pool_tasks:
            from harbor_tasks.cloud import load_task
        targets=([(pool_platform,i) for i in pool_tasks] if pool_tasks else
                 [(p,snapshot['instance_id']) for p in ('daytona','e2b','docker')])
        for platform,instance in targets:
            task=load_task(instance,cfg,ROOT.parent,platform)
            environment(task, ROOT/'preflight',platform,cfg)
        snapshot['harbor']=True
    jobs=campaign_jobs(snapshot)
    selected=[job for job in jobs if model_filter is None or job[2]==model_filter]
    if not pool_tasks and (len(jobs)!=len(set(jobs)) or len(selected)!=HARBOR_CAMPAIGN_SIZES.get(scope,3)):
        raise ValueError('Unexpected campaign size or duplicate combination')
    if not resume:
        series=datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
        if pool_platform:
            series=pool_platform+'-'+series
        log=ROOT/'series'/series
        log.mkdir(parents=True,mode=0o700)
        atomic(log/'matrix.json',json.dumps(snapshot,indent=2))
        atomic(marker,series)
    seen=set()
    for p in ROOT.glob('*/tokenhub-compat/*/*/*/*/*/*/metadata.json'):
        data=read(p)
        if data.get('series')==series:
            if 'running' in p.parts or data.get('cleanup') not in ('verified_deleted','not_started'):
                raise RuntimeError('check cleanup')
            seen.add(data['position'])
    print('series',series,flush=True)
    def attempt(item, lock_fd=None):
        n,(platform,agent,model)=item
        if model_filter is not None and model!=model_filter:return
        if (log/'STOP').exists() or (log/'BUDGET_STOP').exists():raise SystemExit('paused')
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
        if lock_fd is not None:
            env['TH_POOL_FD']=str(lock_fd)
            cmd.append('--pool-batch')
        elif harbor:cmd.append('--harbor')
        with (log/f'{n:02}.log').open('x') as f:
            ret=subprocess.run(cmd,env=env,stdout=f,stderr=subprocess.STDOUT,
                               pass_fds=() if lock_fd is None else (lock_fd,))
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
        if not parallel and not pool_tasks:
            subprocess.run([sys.executable,str(HERE/'report.py')],check=True)
        if (scope or pool_tasks) and 'incomplete' in p.parts:
            raise RuntimeError(f'Check incomplete Harbor attempt at position {n} before continuing')

    if pool_tasks:
        try:
            items=[(n,j) for n,j in enumerate(jobs,1) if n not in seen]
            if items:
                POOLS[pool_platform](ROOT).run_waves(ROOT,log,cfg,items,attempt,pool_fd)
        finally:
            subprocess.run([sys.executable,str(HERE/'report.py'),'--platform',pool_platform],check=True)
    elif parallel:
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
    parser.add_argument('--agent',choices=['codex','claude-code','opencode','mini-swe-agent','pi'],
                        help='Choose one CLI together with --model')
    parser.add_argument('--parallel-platforms',action='store_true')
    parser.add_argument('--harbor',action='store_true',help='Use the offline single-task Harbor solver')
    parser.add_argument('--task-id',help='Select one local SWERPG v2.1 task for --harbor')
    parser.add_argument('--platform','--platforms',dest='platforms',
                        help='Comma-separated independent Harbor pools, such as e2b,docker')
    parser.add_argument('--tasks',nargs='+',metavar='ID',help='Distinct v2.1 task IDs for --platform')
    parser.add_argument('--daytona-tasks',nargs='+',metavar='ID',
                        help='Run distinct v2.1 tasks on Daytona only, using one explicit Harbor pair')
    parser.add_argument('--harbor-scope',choices=list(HARBOR_CAMPAIGN_SIZES),
                        help='Explicitly select several pairs for v2.1, one pair across all platforms at a time')
    args=parser.parse_args()
    if args.start and args.harbor_scope is None and not (args.agent and args.model):
        parser.error('--start requires both --agent and --model, or an explicit --harbor-scope for v2.1')
    if args.continue_unstarted and (args.model or args.agent):
        parser.error('Cannot change the selection of an existing campaign')
    options=dict(resume=args.continue_unstarted,model_filter=args.model,agent_filter=args.agent,
                 parallel=args.parallel_platforms,harbor=args.harbor,task_id=args.task_id,scope=args.harbor_scope,
                 daytona_tasks=args.daytona_tasks,platforms=args.platforms,tasks=args.tasks)
    if args.platforms or args.daytona_tasks:
        run(**options)
    else:
        with (ROOT/'.th-series.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            run(**options)
