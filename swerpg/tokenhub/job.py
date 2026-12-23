"""Single-task worker for the original pilot and the opt-in SWERPG v2.1 tasks."""
import datetime as dt
import asyncio
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shlex
import shutil
import sys
import time
import requests
from dotenv import dotenv_values

HERE=Path(__file__).resolve().parent
ROOT=HERE.parent
sys.path.insert(0,str(ROOT))
sys.path.insert(0,str(ROOT.parent))
from experiment_results import ROOT as results, read, atomic, refresh, LAYOUT, tokenhub_matrix
from run_attempt import cleanup_single, sandbox_lifetime, stage_timeout
from tokenhub import clients, protocol
base=results.parent
work=Path.cwd()
out=Path(os.environ.get("ATTEMPT_DIR","."))
platform,agent,model=(os.environ[x] for x in ("TH_PLATFORM","TH_AGENT","TH_MODEL"))
matrix=tokenhub_matrix()
cfg=read(ROOT.parent/"sandbox_resources.json")
if model in matrix.get('skip_models',[]) or agent not in matrix['models'].get(model,[]) or platform not in ('daytona','docker','e2b'):
    raise ValueError('Combination not enabled in experiment_matrix.json')
assert cfg['per_sandbox']==dict(vcpus=4,memory_mib=8192,disk_budget_gib=10)
creds=dotenv_values(Path.home()/'.config/cloud-sandbox/credentials.env')
token=Path('/root/.env.tokenhub').read_text().strip()
endpoint='messages' if agent=='claude-code' else 'responses'
adapter=HERE/'adapters'/f'{agent}--{model}.json'
staged_agent=agent in clients.STAGED_AGENTS
if staged_agent:
    rule,client_files=clients.settings(agent,model)
    endpoint=rule['endpoint']
elif adapter.exists():
    endpoint=read(adapter)['endpoint']
manifest=clients.STAGED/'manifest.json' if staged_agent else ROOT/'agent_dist/manifest.json'
spec=read(manifest)['agents'][agent]
package_sha256=spec['package_sha256'] if staged_agent else spec['sha256']
assert matrix['versions'][agent]==spec['version']
archive=ROOT/'agent_dist'/agent/spec['version']/'linux-x64/package.tgz'
meta=out/'metadata.json'
harbor=os.getenv('TH_HARBOR')=='1'
v21=harbor and matrix.get('dataset')=='SWERPG-Bench-v2.1'
pooled='pool_tasks' in matrix and 'TH_POOL_FD' in os.environ
capacity='capacity_tasks' in matrix
if v21:
    from harbor_tasks import cloud
wd='/testbed'
if harbor and (sys.argv[1] in ('preflight','setup','solve') or (v21 and sys.argv[1]=='grade')):
    from tokenhub import harbor_solver
    loader=cloud if v21 else harbor_solver
    task=loader.load_task(matrix['instance_id'],cfg,base,platform)
    wd=task.config.environment.workdir
    solver=harbor_solver.environment(task,out,platform,cfg)

def save(**data):
    atomic(meta,json.dumps({**read(meta),**data},indent=2))

def budget():
    # Reserve an entire hour per recorded run, plus $5 for billing lag, initial
    # setup, tests without archives and teardown. This pilot is December only.
    if dt.datetime.now(dt.timezone.utc).strftime('%Y-%m')!='2026-12':
        raise RuntimeError('Reconcile new billing period')
    if pooled:
        # The coordinator has already included every sibling in this wave.
        from tokenhub.pool import check_spending
        log=results/'series'/os.environ['TH_SERIES']
        wave=read(log/'wave.json')
        if (log/'BUDGET_STOP').exists():
            raise RuntimeError('Platform budget stop')
        try:
            check_spending(cfg, platform, wave["billed_usd"], wave["historical_usd"], wave["reserved_usd"])
        except Exception:
            (log/'BUDGET_STOP').touch()
            raise
        return
    runs=list(results.glob('*/*/*/*/*/'+platform+'/*/*/metadata.json'))
    if sum(max(.25 if 'sandbox-capacity' in p.parts else 1,read(p).get('sandbox_cost_usd') or 0)
           for p in runs)+6>=cfg['hard_stop_usd'][platform]:
        raise RuntimeError('budget')
    if platform=='daytona':
        import check
        if sys.argv[1]=='preflight' and not pooled:check.budget()
        elif sys.argv[1] in ('solve','grade'):
            from active import checkcost
            checkcost()

def preflight():
    if sys.argv[2:]==['--pool-batch']:
        if not pooled or not v21 or platform!=matrix['pool_platform'] or os.getenv('RETRY_OF'):
            raise ValueError('Invalid Platform batch')
        from tokenhub.pool import verify_worker
        verify_worker(results,results/'series'/os.environ['TH_SERIES'],cfg)
    elif 'pool_tasks' in matrix and not os.getenv('RETRY_OF'):
        raise ValueError('Platform batch needs an active supervisor')
    if sys.argv[2:]==['--parallel-platforms']:
        folder=results/'series'/os.environ['TH_SERIES']
        batch=read(folder/'matrix.json')
        position=('daytona','e2b','docker').index(platform)+1
        if (not batch.get('parallel_platforms') or batch.get('selected_model')!=model
                or batch.get('models')!={model:[agent]} or batch['instance_id']!=matrix['instance_id']
                or batch['response_models'][model]!=matrix['response_models'][model]
                or batch['versions'][agent]!=matrix['versions'][agent]
                or int(os.environ['TH_POSITION'])!=position or (folder/'STOP').exists()):
            raise ValueError('Check parallel campaign')
    if 'pool_tasks' in matrix:
        folder=results/'series'/os.environ['TH_SERIES']
        if (folder/'STOP').exists() or (folder/'BUDGET_STOP').exists():
            raise RuntimeError('Platform batch paused')
    if not pooled:
        refresh()
    for path in results.glob(f'*/*/*/*/*/{platform}/*/*/metadata.json'):
        m=read(path)
        if (pooled and 'running' in path.parts and m.get('series')==os.environ['TH_SERIES']
                and m.get('instance_id')!=matrix['instance_id']):
            continue
        if m.get('platform')==platform and m.get('cleanup') not in ('verified_deleted','not_started'):
            raise RuntimeError('check previous resources '+path.parent.name)
        if (os.getenv('TH_SERIES') and m.get('series')!=os.getenv('TH_SERIES')) or m.get('platform')!=platform:
            continue
        if (m.get('provider'),m.get('agent_cli'),m.get('model'),m.get('instance_id'))==('TokenHub',agent,model,matrix['instance_id']):
            if path.parent.name!=os.getenv('RETRY_OF'):
                if 'completed' in path.parts or not os.getenv('RETRY_OF'):
                    raise RuntimeError('already attempted '+path.parent.name)
    sys.path.insert(0,str(base/'daytona-codex'))
    budget()
    if platform=='e2b' and not pooled:
        r=requests.get('https://api.e2b.app/v2/sandboxes',headers={'X-API-Key':creds['E2B_API_KEY']},timeout=15)
        r.raise_for_status()
        if r.json()!=[]:raise RuntimeError('E2B in use')
    if platform=='docker' and not pooled:
        sys.path.insert(0,str(base/'docker-single'))
        import common
        if common.r.json()['total_count']:raise RuntimeError('Docker in use')
        if harbor and not v21:
            response=common.s.get('https://public-api.docker.com/v0/features',timeout=12)
            response.raise_for_status()
            actions=response.json()['actions']
            if ('policy_ids' not in actions['sandbox.create']['inputs'] or
                    not all(actions[k]['served'] for k in ('policy.create','policy.delete','networkpolicy.get'))):
                raise RuntimeError('Docker Cloud network policy unavailable')
    with archive.open('rb') as f:
        if hashlib.file_digest(f,'sha256').hexdigest()!=package_sha256:
            raise ValueError('CLI archive checksum mismatch')
    print('preflight OK',platform,agent,model)

if sys.argv[1]=='preflight':
    preflight()
    sys.exit()

sys.path.insert(0,str(work))
day=platform=='daytona'
def copy_scripts():
    src=base/'daytona-codex'
    scripts=('check.py','active.py','init.py')
    if not v21:
        scripts+=('finish.py','image.txt','setup.py','evaluate.py')
    for name in scripts:
        shutil.copy(src/name,work/name)
    atomic(work/'current',str(out))
    if not day:
        source=base/(platform+'-single')
        shutil.copy(source/'common.py',work/'common.py')
        if v21:
            return
        for name in ('python.tgz','repo.tgz','runtime.tgz','python-e2b'):
            if (source/name).exists():(work/name).symlink_to(source/name)
    elif not v21:
        p=work/'init.py'
        atomic(p,p.read_text().replace("agent_version='0.166.0',agent_cli='Codex CLI',provider='OpenLux',",""))

def start(phase):
    if day:
        import active
        b=active.create(phase)
        b.set_ttl(sandbox_lifetime(phase,minutes=True,reserve=15),request_timeout=15)
    else:
        import common
        b=common.start(phase)
        shutil.copy(work/(phase+'.id'),out)
    assert (b.cpu,b.memory,b.disk)==(4,8,10)
    return b

def run(b,cmd,t=60):
    r=b.process.exec(cmd,timeout=t)
    if r.exit_code:raise RuntimeError(r.result[-450:])
    return r.result.strip()

def prepare(b):
    print(run(b,'df -Pk .; cd /tmp; df -Pk .'))
    if harbor:
        free=int(run(b,"df -Pk /tmp | awk 'END {print $4}'"))
        if min(free,cfg['per_sandbox']['disk_budget_gib']*1024**2)<1024**2:
            raise RuntimeError('Less than 1 GiB for offline SymPy setup')
    if day:
        from setup import clean
        print(clean(b))
    else:
        import common
        common.setup(b)
    print(run(b,'cd /testbed; df -Pk .; git status --short | head'))

def configure_docker():
    import common
    from tokenhub.docker_auth import enable
    enable(common.s,common.keys)
    if pooled or capacity:
        from tokenhub.docker_pool import pace_files
        pace_files(common.s,results/'series'/os.environ['TH_SERIES'])

def setup():
    copy_scripts()
    if v21 and platform=='docker':
        configure_docker()
    if capacity:
        from tokenhub.capacity import await_launch
        import common
        await_launch(results, out, archive, package_sha256)
    save(workspace_path=str(work),resource_config=cfg['per_sandbox'],
         image=task.config.environment.docker_image if v21 else (work/'image.txt').read_text().strip(),
         baseline=task.config.metadata['base_commit'] if v21 else 'ea8151cb31e3a2277385acef7133424c9095b77a',
         cli_sha256=spec['executable_sha256'],
         inference='TokenHub /v1/'+endpoint,agent_cli=agent,adapter='native',setup_start=time.time())
    if staged_agent:
        atomic(out/'adapter.json',json.dumps(rule,indent=2))
        for name,data in client_files.items():
            atomic(out/name,data)
        save(adapter='adapter.json',package_sha256=package_sha256)
    elif adapter.exists():
        shutil.copy(adapter,out/'adapter.json')
        save(adapter=adapter.name)
    if harbor:
        if task.config.metadata['base_commit']!=read(meta)['baseline']:
            raise ValueError('Unexpected Harbor baseline')
        shutil.copy(task.paths.config_path,out/'task.toml')
        shutil.copy(HERE/'check_offline.py',out/'check_offline.py')
        shutil.copy(HERE/'solver_guard.c',out/'solver_guard.c')
        save(harbor_version=harbor_solver.VERSION,harbor_environment=solver.type(),
             solver_guard_sha256=harbor_solver.build_guard(work/'solver-guard'),
             network_control='cloud container --network none' if v21 else {'daytona':'network_block_all','e2b':'allow_internet_access=false',
                              'docker':'attached_sandboxes deny TCP/UDP'}[platform])
    if day and not v21:runpy.run_path(str(work/'init.py'),run_name='__main__')
    if not v21:save(agent_created=time.time())
    if harbor:
        asyncio.run(solver.start())
        b=solver.box
    else:
        b=start('agent')
    if not v21:prepare(b)
    if harbor:
        save(solver_tree=run(b,'cd '+shlex.quote(wd)+' && git rev-parse HEAD^{tree}'))
        asyncio.run(solver.upload_file(archive,'/tmp/cli.tgz'))
    else:
        b.fs.upload_file(str(archive),'/tmp/cli.tgz',timeout=180)
    if staged_agent:
        print(run(b,clients.install_command(agent,spec,wd),180))
    else:
        dest='/tmp/package/'+spec['executable']
        extract={'codex':'tar xzf cli.tgz --strip-components=3 -C package package/vendor/x86_64-unknown-linux-musl',
                 'claude-code':'tar xzf cli.tgz --strip-components=1 -C package/bin package/claude',
                 'opencode':'tar xzf cli.tgz package/bin/opencode'}[agent]
        print(run(b,f"""set -e
cd /tmp
echo '{spec["sha256"]}  cli.tgz' |sha256sum -c -
mkdir -p package/bin
{extract}
chmod 755 {dest}
echo '{spec["executable_sha256"]}  {dest}' |sha256sum -c -
DISABLE_AUTOUPDATER=1 OPENCODE_DISABLE_AUTOUPDATE=true {dest} --version |grep -F '{spec["version"]}'
df -Pk {shlex.quote(wd)}""",120))
    if day and not v21:
        run(b,'set -e; id solver >/dev/null 2>&1 || useradd -m solver; chown -R solver:solver /testbed')
    if harbor:
        asyncio.run(solver.install_guard(work/'solver-guard'))
    if harbor and not v21:
        local=asyncio.run(solver.exec("python -m pytest -q sympy/core/tests/test_basic.py::test_structure"))
        atomic(out/'offline-pytest.log',local.stdout)
        if local.return_code:
            raise RuntimeError('Offline repository smoke test failed')
    if staged_agent:
        for name,data in client_files.items():
            dst=clients.config_path(name)
            b.fs.upload_file(data.encode(),dst)
            run(b,'chmod 644 '+dst)
        if day or v21:
            run(b,'chown solver:solver /tmp/cli-probe /tmp/pi-config')
    files=['inference.py']
    if agent=='opencode':
        files+=['oc.json']
    if agent=='opencode' or staged_agent:
        b.fs.upload_file(str(ROOT/'agent_dist/codex/0.166.0/linux-x64/codex-path/rg'),'/tmp/package/bin/rg')
        run(b,'chmod 755 /tmp/package/bin/rg')
    if agent=='codex':
        files+=['config.toml']
    for name in files:
        path=HERE/name if name=='inference.py' else base/('daytona-hub' if agent=='opencode' else 'daytona-codex')/name
        data=path.read_text().replace('gpt-5.6-terra',model).replace('openlux','tokenhub').replace('OpenLux','TokenHub')
        if name=='config.toml' and harbor:
            data='web_search = "disabled"\n'+data
        if name=='oc.json' and adapter.exists():
            provider=read(adapter).get('package')
            if provider:
                oc=json.loads(data)
                oc['providers']['tokenhub']['package']=provider
                data=json.dumps(oc)
        atomic(out/name,data)
        b.fs.upload_file(data.encode(),'/tmp/'+name)
        run(b,'chmod 644 /tmp/'+name)
    if agent=='codex':
        run(b,('runuser -u solver -- ' if day or v21 else '')+"sh -ec 'mkdir -p ~/.codex; cp /tmp/config.toml ~/.codex/config.toml'")
    python=cloud.PYTHON if v21 else 'python3'
    print(run(b,'cd /tmp; nohup '+python+' /tmp/inference.py '+shlex.quote(endpoint)+' </dev/null >server.log 2>&1 &'))
    if v21:
        # docker exec -d returns before Python has initialized and bound its socket.
        run(b, """for i in {1..60}; do
    if grep -qE '0100007F:47FF +00000000:0000 +0A' /proc/net/tcp; then exit 0; fi
    sleep 0.25
done
tail -c 600 /tmp/server.log
echo 'Local model relay not listening on 127.0.0.1:18431'
exit 1""",25)

def relay(b,label):
    req=json.loads(b.fs.download_file('/tmp/request'))
    if req.get('model')!=model:raise ValueError('unexpected request model '+str(req.get('model')))
    if harbor:
        protocol.check_offline_tools(endpoint,req)
    if (out/'adapter.json').exists():
        rule=read(out/'adapter.json')
        assert (rule['agent'],rule['model'],rule['endpoint'])==(agent,model,endpoint)
        reasoning=req.get('reasoning')
        if 'omit_reasoning_effort_if_equal' in rule and isinstance(reasoning,dict) and reasoning.get('effort')==rule['omit_reasoning_effort_if_equal']:
            del reasoning['effort']
            if not reasoning:del req['reasoning']
            print(label,'omitted unsupported reasoning.effort=none',flush=True)
    headers={'x-api-key':token,'anthropic-version':'2023-06-01'} if endpoint=='messages' else {'Authorization':'Bearer '+token}
    for n in range(1 if v21 else 3):
        r=requests.post('https://tokenhub.ctclouds.com/v1/'+endpoint,headers=headers,json=req,timeout=175,allow_redirects=False)
        if v21 or r.status_code not in (502,503,504) or n==2 or b'data:' in r.content:
            break
        print('upstream HTTP',r.status_code,'no events; same request',n+2,flush=True)
        time.sleep(3*(n+1))
    raw=r.content
    if token.encode() in raw:raise ValueError('credential in response')
    stream=bool(req.get('stream'))
    names,usage,last=protocol.inspect_response(endpoint,stream,raw)
    row=dict(time=time.time(),stage=label,model=model,returned=sorted(names),endpoint=endpoint,
             status=r.status_code,stream=stream,last=last,usage=usage)
    with (out/'api.jsonl').open('a') as f:print(json.dumps(row),file=f)
    print(label,r.status_code,names,stream,last,len(raw),flush=True)
    try:
        if r.status_code!=200:
            raise RuntimeError('TokenHub HTTP '+str(r.status_code))
        protocol.verify_response(endpoint,model,matrix['response_models'][model],names,last)
    except (RuntimeError,ValueError):
        save(failure=f'TokenHub HTTP {r.status_code}, {last or "no completion event"}, returned={sorted(names)}')
        if r.status_code!=200 or last in ('error','response.failed'):
            print('provider error',raw[-500:].decode(errors='replace'))
        raise
    b.fs.upload_file(raw,'/tmp/answer.tmp')
    run(b,'cd /tmp; rm request; mv answer.tmp answer')

def cli_command(label,seconds):
    if staged_agent:
        return clients.command(agent,model,spec,label,day or v21,seconds,
                               guard=harbor_solver.GUARD if harbor else None,workdir=wd)
    return clients.native_command(agent,model,spec,label,day or v21,seconds,
                                  guard=harbor_solver.GUARD if harbor else None,workdir=wd)

def stage(b,label,prompt,seconds):
    b.fs.upload_file(prompt.encode(),'/tmp/question-'+label)
    run(b,'chmod 644 /tmp/question-'+label)
    cmd=cli_command(label,seconds)
    atomic(out/(label+'.command'),cmd)
    run(b,'cd /tmp; rm -f done; nohup bash -c '+shlex.quote(cmd)+' </dev/null >bg 2>&1 &')
    def take(ext):
        data=b.fs.download_file('/tmp/'+label+ext)
        if any(v.encode() in data for v in [token,*creds.values()] if v and len(v)>16):raise ValueError('credential in output')
        if ext=='.traj.json':
            # Only publish complete snapshots. mini rewrites this file after each step.
            messages=clients.mini_trace(data)
            atomic(out/(label+'.jsonl'),messages.decode())
            atomic(out/(label+ext),data.decode())
            return data
        (out/(label+ext)).write_bytes(data)
        return data
    def sync(final=False):
        if agent!=clients.MINI:
            return take('.jsonl')
        take('.stdout')
        # mini has no trajectory until it has processed its first response.
        if calls or final:
            return take('.traj.json')
    calls=0
    check=0
    last_backup=time.monotonic()
    try:
        while True:
            if time.time()-check>45:budget();check=time.time()
            state=run(b,'cd /tmp; if test -f done; then echo done; elif test -f request; then echo request; else sleep 0.6; fi')
            if state=='done':break
            if label=='agent' and time.monotonic()-last_backup>180:
                last_backup=time.monotonic()
                prefix='runuser -u solver -- ' if day or v21 else ''
                try:
                    run(b,'cd '+shlex.quote(wd)+' && '+prefix+'git diff --binary HEAD > /tmp/archive.partial')
                    diff=b.fs.download_file('/tmp/archive.partial')
                    if diff:(out/'partial.patch').write_bytes(diff)
                except Exception as exc:
                    print('intermediate diff unavailable',type(exc).__name__)
            if state=='request':
                sync()
                relay(b,label)
                calls+=1
                if capacity and label=='agent':
                    # This probe measures admission, not solution quality.
                    time.sleep(1)
                    take('.err')
                    raw=sync()
                    save(capacity_status='first_task_response',gt_executed=False)
                    return len(raw.splitlines())
    except Exception:
        try:
            take('.err')
            sync()
        except Exception as exc:
            print('incomplete stage archive',type(exc).__name__)
        raise
    rc=int(run(b,'cat /tmp/done'))
    try:
        err=take('.err')
        raw=sync(final=True)
    finally:
        if rc==124:
            save(failure=f'{label} command timed out ({seconds}s)',command_timed_out=True,timed_out_phase=label)
            sys.exit(124)
    if staged_agent:
        if rc or not calls:
            raise RuntimeError(f'{label} exited {rc} after {calls} calls')
        count=clients.validate(agent,model,label,raw,spec['version'])
        print(label,count,rc,'verified',calls,'requests')
        return count
    if harbor and not calls:
        raise RuntimeError('No verified model request in stage')
    lines=[json.loads(s) for s in raw.splitlines()]
    last=lines[-1] if lines else {}
    print(label,len(lines),rc,err[-160:],last.get('type'))
    ok={'claude-code':last.get('type')=='result' and not last.get('is_error'),
        'codex':last.get('type')=='turn.completed',
        'opencode':last.get('type')=='step_finish' and last.get('part',{}).get('reason')=='stop'}
    if not ok[agent] or rc:raise RuntimeError(label)
    if label=='probe' and not any('OK' in str(x.get('result',''))+str(x.get('part',{}).get('text',''))+str(x.get('item',{}).get('text','')) for x in lines):
        raise RuntimeError('probe mismatch')
    return len(lines)

def close(b):
    if day:
        import active
        active.close(b)
    else:
        import common
        common.close(b)
        cleanup_single(platform)

def solve():
    if day:
        import active
        b=active.existing()
    else:
        import common
        if platform=='docker':
            configure_docker()
        b=common.existing('agent')
        if platform=='e2b':
            b.s.set_timeout(sandbox_lifetime('agent',reserve=12))
    if harbor:
        solver.bind(b)
        b=solver.box
        if (out/'task.toml').read_bytes()!=task.paths.config_path.read_bytes():
            raise ValueError('Harbor task changed after setup')
        verify_network('probe')
    stage(b,'probe',clients.PROBE if agent==clients.MINI else 'Reply with only OK. Do not use tools.',1500)
    if harbor:
        verify_network('agent')
    prompt=task.instruction if harbor else (base/'daytona-single/prompt.txt').read_text()
    atomic(out/'prompt.txt',prompt)
    save(agent_start=time.time(),prompt_sha256=hashlib.sha256(prompt.encode()).hexdigest())
    with stage_timeout('agent') as seconds:
        n=stage(b,'agent',prompt,seconds)
    save(agent_end=time.time(),agent_event_count=n)
    if capacity:
        return
    diff='cd /testbed; git add -A && git diff --cached --binary $(git rev-list --max-parents=0 HEAD)'
    if v21:
        run(b,task.config.verifier.collect[0].command)
    else:
        run(b,('runuser -u solver -- ' if day else '')+'bash -ec '+shlex.quote(diff)+' >/tmp/agent.patch')
    if harbor:
        path='/logs/artifacts/agent.patch' if v21 else '/tmp/agent.patch'
        asyncio.run(solver.download_file(path,out/'agent.patch'))
        patch=(out/'agent.patch').read_bytes()
    else:
        patch=b.fs.download_file('/tmp/agent.patch')
        (out/'agent.patch').write_bytes(patch)
    print('patch',len(patch))
    if harbor:
        asyncio.run(solver.stop())
    else:
        close(b)
    save(agent_deleted=time.time())
    if not patch:raise RuntimeError('empty patch')

def verify_network(label):
    try:
        asyncio.run(solver.verify(label))
    except Exception:
        save(failure='Harbor network check failed before '+label,network_verified=False)
        raise
    save(**{'network_'+label+'_verified':True})

def grade():
    with stage_timeout('grading') as seconds:
        if harbor:
            m=read(meta)
            if not (m.get('agent_deleted') and m.get('network_agent_verified') and m.get('network_probe_verified')):
                raise RuntimeError('Missing solver isolation or deletion evidence')
            budget()
        save(grading_start=time.time())
        if v21:
            if platform=='docker':
                configure_docker()
            cloud.grade(task,platform,cfg,out,seconds)
        else:
            b=run_tests(seconds)
        save(grading_end=time.time())
    if v21:
        cloud.delete_sandbox(platform,out,'test')
    else:
        close(b)
    save(test_deleted=time.time())

def run_tests(seconds):
    data=Path(LAYOUT['test_source'])
    m=read(meta)
    x=next(x for x in map(json.loads,data.open()) if x['instance_id']==m['instance_id'])
    assert m['baseline']==x['base_commit'] and all(x[k]==v for k,v in m['expected_tests'].items())
    ev=runpy.run_path(str(data.parents[1]/'evaluation/evaluate_docker.py'))
    save(test_created=time.time(),test_patch_sha256=hashlib.sha256(x['test_patch'].encode()).hexdigest(),test_commands=x['test_cmds'])
    b=start('test')
    if harbor and b.id==(out/'agent.id').read_text():
        raise RuntimeError('Grader must use a different instance')
    prepare(b)
    if harbor and run(b,'cd /testbed && git rev-parse HEAD^{tree}')!=m['solver_tree']:
        raise RuntimeError('Grader baseline differs from solver')
    b.fs.upload_file((out/'agent.patch').read_bytes(),'/tmp/change.diff')
    b.fs.upload_file(x['test_patch'].encode(),'/tmp/tests.diff')
    r=b.process.exec('cd /testbed && git diff --quiet && git apply /tmp/change.diff && (git apply /tmp/tests.diff || git apply -C1 /tmp/tests.diff)',timeout=30)
    atomic(out/'apply.log',r.result)
    if r.exit_code:raise RuntimeError('patch application')
    save(patch_applied=True)
    cmd='cd /testbed || exit 95\n'+'\n'.join(x['test_cmds'])
    if not day:
        cmd='export PATH=/tmp/py/bin:$PATH; '+cmd.replace('bash -lc','bash -c').replace('pytest --color','/tmp/py/bin/python -m pytest --color')
    t=time.monotonic()
    r=b.process.exec(cmd,timeout=seconds)
    elapsed=time.monotonic()-t
    atomic(out/'test-console.log',r.result)
    if r.exit_code==124:
        sys.exit(124)
    log=b.fs.download_file('/testbed/test-output.log').decode(errors='replace')
    atomic(out/'tests.log',log)
    status,parser=ev['run_parser'](x['log_parser'],log)
    raw=ev['status_to_report'](x,status)
    raw.update(parser=parser,exit_code=r.exit_code,test_seconds=elapsed)
    atomic(out/'report.json',json.dumps(raw,indent=2))
    for name in x['FAIL_TO_PASS']+x['PASS_TO_PASS']:
        matches=re.findall(r'^'+re.escape(name)+r'\s+(PASSED|FAILED|ERROR|SKIPPED|XFAIL|XPASS)\b',log,re.M)
        if matches:status[name]='fail' if any(m in ['FAILED','ERROR'] for m in matches) else 'pass' if set(matches)=={'PASSED'} else 'skip'
    result=ev['status_to_report'](x,status)
    for k in ['FAIL_TO_PASS','PASS_TO_PASS']:
        a=result[k]
        result[k+'_counts']={'pass':len(a['success']),'fail':len(a['failure']),'unexecuted':len(a['missing'])+len(a['skipped'])}
    result.update(exit_code=r.exit_code,test_seconds=elapsed,resolved=result['resolved'] and not r.exit_code)
    atomic(out/'results.json',json.dumps(result,indent=2))
    save(gt_executed=True,gt_passed=result['resolved'],gt_command_seconds=elapsed,f2p=result['FAIL_TO_PASS_counts'],p2p=result['PASS_TO_PASS_counts'])
    print(result['resolved'],result['FAIL_TO_PASS_counts'],result['PASS_TO_PASS_counts'])
    return b

def finish():
    m=read(meta)
    for phase in ['agent','test']:
        if (work/(phase+'.id')).exists():shutil.copy(work/(phase+'.id'),out)
    ids={p:(out/(p+'.id')).read_text() for p in ['agent','test'] if (out/(p+'.id')).exists()}
    if v21:
        cloud.finish(platform,out)
        m=read(meta)
    elif day and m.get('snapshot'):
        runpy.run_path(str(work/'finish.py'),run_name='__main__')
    elif ids:
        cleanup_single(platform)
    elif harbor and platform=='docker' and (out/'policy.id').exists():
        import common
        if common.r.json()['total_count']:
            raise RuntimeError('Check Docker sandbox creation without id')
    elif m.get('agent_created'):
        raise RuntimeError('check creation without id')
    if harbor and platform=='docker' and (out/'policy.id').exists():
        import common
        from tokenhub.harbor_docker import remove_policy
        remove_policy(common,out)
        save(policy_cleanup='verified_deleted')
    end=time.time()
    start=dt.datetime.fromisoformat(m['started_at']).timestamp()
    times={'preparation':m.get('agent_start',end)-start}
    if 'agent_start' in m:times['agent']=m.get('agent_end',end)-m['agent_start']
    if 'agent_end' in m:times['grading_and_cleanup']=end-m['agent_end']
    rate={'docker':.28/3600,'e2b':.000092,'daytona':.00009231}[platform]
    seconds=sum(m.get(p+'_deleted',end)-m[p+'_created'] for p in ids)
    usage={}
    if (out/'api.jsonl').exists():
        for x in map(json.loads,(out/'api.jsonl').read_text().splitlines()):
            for k,v in x['usage'].items():
                if isinstance(v,int):usage[k]=usage.get(k,0)+v
    save(instance_ids=ids,cleanup='verified_deleted' if ids or m.get('snapshot') else 'not_started',
         finished_at=dt.datetime.now(dt.timezone.utc).isoformat(),total_seconds=round(end-start,3),
         stages={k:dict(seconds=round(v,3),percent=round(100*v/(end-start),2)) for k,v in times.items()},
         usage=usage,sandbox_cost_usd=round(seconds*rate,7) if ids else None,
         cost_basis='estimate from observed lifecycle and compute rate, excludes storage and inference',
         sha256={f.name:hashlib.sha256(f.read_bytes()).hexdigest() for f in out.iterdir() if f.is_file() and f.name not in ('.owner','metadata.json')})
    print('cleaned',platform,ids.keys(),times)

{'setup':setup,'solve':solve,'grade':grade,'finish':finish}[sys.argv[1]]()
