"""Single fixed SymPy smoke test, one fresh workspace per attempt."""
import datetime as dt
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
from experiment_results import ROOT as results, read, atomic, refresh, LAYOUT
from run_attempt import cleanup_single
base=results.parent
work=Path.cwd()
out=Path(os.environ.get("ATTEMPT_DIR","."))
platform,agent,model=(os.environ[x] for x in ("TH_PLATFORM","TH_AGENT","TH_MODEL"))
matrix=read(ROOT/"experiment_matrix.json")
cfg=read(ROOT/"sandbox_resources.json")
if model in matrix.get('skip_models',[]) or agent not in matrix['models'].get(model,[]) or platform not in ('daytona','docker','e2b'):
    raise ValueError('Combination not enabled in experiment_matrix.json')
assert cfg['per_sandbox']==dict(vcpus=4,memory_mib=8192,disk_budget_gib=10)
creds=dotenv_values(Path.home()/'.config/cloud-sandbox/credentials.env')
token=Path('/root/.env.tokenhub').read_text().strip()
endpoint='messages' if agent=='claude-code' else 'responses'
adapter=HERE/'adapters'/f'{agent}--{model}.json'
if adapter.exists():
    endpoint=read(adapter)['endpoint']
spec=read(ROOT/'agent_dist/manifest.json')['agents'][agent]
assert matrix['versions'][agent]==spec['version']
archive=ROOT/'agent_dist'/agent/spec['version']/'linux-x64/package.tgz'
meta=out/'metadata.json'
def save(**data):
    atomic(meta,json.dumps({**read(meta),**data},indent=2))

def budget():
    # Reserve an entire hour per recorded run, plus $5 for billing lag, initial
    # setup, tests without archives and teardown. This pilot is December only.
    if dt.datetime.now(dt.timezone.utc).strftime('%Y-%m')!='2026-12':
        raise RuntimeError('Reconcile new billing period')
    runs=list(results.glob('*/*/*/*/*/'+platform+'/*/*/metadata.json'))
    if sum(max(1,read(p).get('sandbox_cost_usd') or 0) for p in runs)+6>=cfg['hard_stop_usd'][platform]:
        raise RuntimeError('budget')
    if platform=='daytona':
        import check
        if sys.argv[1]=='preflight':check.budget()
        elif sys.argv[1]=='solve':
            from active import checkcost
            checkcost()

def preflight():
    refresh()
    for path in results.glob('*/*/*/*/*/*/*/*/metadata.json'):
        m=read(path)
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
    if platform=='e2b':
        r=requests.get('https://api.e2b.app/v2/sandboxes',headers={'X-API-Key':creds['E2B_API_KEY']},timeout=15)
        r.raise_for_status()
        if r.json()!=[]:raise RuntimeError('E2B in use')
    if platform=='docker':
        sys.path.insert(0,str(base/'docker-single'))
        import common
        if common.r.json()['total_count']:raise RuntimeError('Docker in use')
    assert hashlib.file_digest(archive.open('rb'),'sha256').hexdigest()==spec['sha256']
    print('preflight OK',platform,agent,model)

if sys.argv[1]=='preflight':
    preflight()
    sys.exit()

sys.path.insert(0,str(work))
day=platform=='daytona'
def copy_scripts():
    src=base/'daytona-codex'
    for name in ('check.py','active.py','init.py','finish.py','image.txt','setup.py','evaluate.py'):
        shutil.copy(src/name,work/name)
    atomic(work/'current',str(out))
    if not day:
        source=base/(platform+'-single')
        shutil.copy(source/'common.py',work/'common.py')
        for name in ('python.tgz','repo.tgz','runtime.tgz','python-e2b'):
            if (source/name).exists():(work/name).symlink_to(source/name)
    else:
        p=work/'init.py'
        atomic(p,p.read_text().replace("agent_version='0.166.0',agent_cli='Codex CLI',provider='OpenLux',",""))

def start(phase):
    if day:
        import active
        b=active.create(phase)
        m=read(meta)
        ttl=int((dt.datetime.fromisoformat(m['started_at']).timestamp()+m['attempt_timeout_seconds']-time.time()-15)//60)
        if ttl>0:
            b.set_ttl(ttl,request_timeout=15)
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
    if day:
        from setup import clean
        print(clean(b))
    else:
        import common
        common.setup(b)
    print(run(b,'cd /testbed; df -Pk .; git status --short | head'))

def setup():
    copy_scripts()
    save(workspace_path=str(work),resource_config=cfg['per_sandbox'],image=(work/'image.txt').read_text().strip(),
         baseline='ea8151cb31e3a2277385acef7133424c9095b77a',cli_sha256=spec['executable_sha256'],
         inference='TokenHub /v1/'+endpoint,agent_cli=agent,adapter='native',setup_start=time.time())
    if adapter.exists():
        shutil.copy(adapter,out/'adapter.json')
        save(adapter=adapter.name)
    if day:runpy.run_path(str(work/'init.py'),run_name='__main__')
    save(agent_created=time.time())
    b=start('agent')
    prepare(b)
    b.fs.upload_file(str(archive),'/tmp/cli.tgz',timeout=180)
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
df -Pk /testbed""",120))
    if day:
        run(b,'set -e; id solver >/dev/null 2>&1 || useradd -m solver; chown -R solver:solver /testbed')
    files=['inference.py']
    if agent=='opencode':
        files+=['oc.json']
        b.fs.upload_file(str(ROOT/'agent_dist/codex/0.166.0/linux-x64/codex-path/rg'),'/tmp/package/bin/rg')
        run(b,'chmod 755 /tmp/package/bin/rg')
    if agent=='codex':
        files+=['config.toml']
    for name in files:
        path=HERE/name if name=='inference.py' else base/('daytona-hub' if agent=='opencode' else 'daytona-codex')/name
        data=path.read_text().replace('gpt-5.6-terra',model).replace('openlux','tokenhub').replace('OpenLux','TokenHub')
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
        run(b,('runuser -u solver -- ' if day else '')+"sh -ec 'mkdir -p ~/.codex; cp /tmp/config.toml ~/.codex/config.toml'")
    print(run(b,'cd /tmp; nohup python3 /tmp/inference.py </dev/null >server.log 2>&1 &'))

def relay(b,label):
    req=json.loads(b.fs.download_file('/tmp/request'))
    if req.get('model')!=model:raise ValueError('unexpected request model '+str(req.get('model')))
    if (out/'adapter.json').exists():
        rule=read(out/'adapter.json')
        assert (rule['agent'],rule['model'],rule['endpoint'])==(agent,model,endpoint)
        reasoning=req.get('reasoning')
        if 'omit_reasoning_effort_if_equal' in rule and isinstance(reasoning,dict) and reasoning.get('effort')==rule['omit_reasoning_effort_if_equal']:
            del reasoning['effort']
            if not reasoning:del req['reasoning']
            print(label,'omitted unsupported reasoning.effort=none',flush=True)
    headers={'x-api-key':token,'anthropic-version':'2023-06-01'} if endpoint=='messages' else {'Authorization':'Bearer '+token}
    for n in range(3):
        r=requests.post('https://tokenhub.ctclouds.com/v1/'+endpoint,headers=headers,json=req,timeout=175,allow_redirects=False)
        if r.status_code not in (502,503,504) or n==2 or b'data:' in r.content:
            break
        print('upstream HTTP',r.status_code,'no events; same request',n+2,flush=True)
        time.sleep(3*(n+1))
    raw=r.content
    if token.encode() in raw:raise ValueError('credential in response')
    stream=bool(req.get('stream'))
    events=[json.loads(l[5:]) for l in raw.splitlines() if l.startswith(b'data:') and l[5:].strip().startswith(b'{')]
    if not stream and r.ok and raw.lstrip().startswith(b'{'):events=[r.json()]
    objects=[v for x in events for v in (x,x.get('message'),x.get('response')) if isinstance(v,dict)]
    names={x['model'] for x in objects if x.get('model')}
    usage={}
    for x in objects:
        if isinstance(x.get('usage'),dict):usage.update(x['usage'])
    last=events[-1].get('type') if events else None
    if endpoint=='chat/completions' and events and raw.rstrip().endswith(b'data: [DONE]'):
        if any(c.get('finish_reason') in ('stop','tool_calls') for e in events for c in e.get('choices',[])):
            last='chat.completed'
    row=dict(time=time.time(),stage=label,model=model,returned=sorted(names),endpoint=endpoint,
             status=r.status_code,stream=stream,last=last,usage=usage)
    with (out/'api.jsonl').open('a') as f:print(json.dumps(row),file=f)
    print(label,r.status_code,names,stream,last,len(raw),flush=True)
    if not r.ok or not events or last in ('error','response.failed'):
        print('provider error',raw[-500:].decode(errors='replace') if not events else str(events[-1].get('error'))[:400])
        save(failure=f'TokenHub HTTP {r.status_code}, {last or "no completion event"}')
        raise RuntimeError('TokenHub did not complete request')
    allowed={model,matrix['response_models'][model]}-{'pending'}
    if not names or not names<=allowed:raise ValueError('unexpected response model '+str(names))
    if stream and last!={'messages':'message_stop','responses':'response.completed','chat/completions':'chat.completed'}[endpoint]:
        raise ValueError(last)
    b.fs.upload_file(raw,'/tmp/answer.tmp')
    run(b,'cd /tmp; rm request; mv answer.tmp answer')

def stage(b,label,prompt):
    b.fs.upload_file(prompt.encode(),'/tmp/question-'+label)
    exe='/tmp/package/'+spec['executable']
    env='LOCAL_PROXY_TOKEN=local-only'
    if agent=='claude-code':
        env='DISABLE_AUTOUPDATER=1 CLAUDE_CODE_DISABLE_TITLE_GENERATION=1 CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS=1 ANTHROPIC_BASE_URL=http://127.0.0.1:18431 ANTHROPIC_AUTH_TOKEN=local-only '+' '.join(f'ANTHROPIC_{k}={model}' for k in ['MODEL','SMALL_FAST_MODEL','DEFAULT_HAIKU_MODEL','DEFAULT_SONNET_MODEL','DEFAULT_OPUS_MODEL'])
        args=f'-p --verbose --output-format stream-json --no-session-persistence --dangerously-skip-permissions --model {model} </tmp/question'
    elif agent=='codex':
        args=f'exec --json --ephemeral --model {model} - </tmp/question'
    else:
        env+=' OPENCODE_CONFIG=/tmp/oc.json OPENCODE_DISABLE_AUTOUPDATE=true OPENCODE_DISABLE_MODELS_FETCH=true'
        args=f'run --standalone --auto --format json --model tokenhub/{model} "$(cat /tmp/question)"'
    prefix='runuser -u solver -- env -i HOME=/home/solver' if day else 'env -i HOME="$HOME"'
    path='/tmp/package/bin:/tmp/package/codex-path:'+('' if day else '/tmp/py/bin:')+'/usr/local/bin:/usr/bin:/bin'
    cmd=f'cd /testbed; {prefix} PATH={path} {env} timeout -k 8 1500 {exe} {args} >/tmp/{label}.jsonl 2>/tmp/{label}.err; echo $? >/tmp/done'
    cmd=cmd.replace('/tmp/question','/tmp/question-'+label)
    atomic(out/(label+'.command'),cmd)
    run(b,'cd /tmp; rm -f done; nohup bash -c '+shlex.quote(cmd)+' </dev/null >bg 2>&1 &')
    def take(ext):
        data=b.fs.download_file('/tmp/'+label+ext)
        if any(v.encode() in data for v in [token,*creds.values()] if v and len(v)>16):raise ValueError('credential in output')
        (out/(label+ext)).write_bytes(data)
        return data
    check=0
    last_backup=time.monotonic()
    try:
        while True:
            if time.time()-check>45:budget();check=time.time()
            state=run(b,'cd /tmp; if test -f done; then echo done; elif test -f request; then echo request; else sleep 0.6; fi')
            if state=='done':break
            if label=='agent' and time.monotonic()-last_backup>180:
                last_backup=time.monotonic()
                prefix='runuser -u solver -- ' if day else ''
                try:
                    run(b,'cd /testbed && '+prefix+'git diff --binary HEAD > /tmp/archive.partial')
                    diff=b.fs.download_file('/tmp/archive.partial')
                    if diff:(out/'partial.patch').write_bytes(diff)
                except Exception as exc:
                    print('intermediate diff unavailable',type(exc).__name__)
            if state=='request':
                take('.jsonl')
                relay(b,label)
    finally:
        raw=take('.jsonl')
        err=take('.err')
    lines=[json.loads(s) for s in raw.splitlines()]
    last=lines[-1] if lines else {}
    print(label,len(lines),run(b,'cat /tmp/done'),err[-160:],last.get('type'))
    ok={'claude-code':last.get('type')=='result' and not last.get('is_error'),
        'codex':last.get('type')=='turn.completed',
        'opencode':last.get('type')=='step_finish' and last.get('part',{}).get('reason')=='stop'}
    rc=int(run(b,'cat /tmp/done'))
    if rc==124:
        save(failure=label+' command timed out (1500s)',command_timed_out=True)
        sys.exit(124)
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
            from docker_auth import enable
            enable(common.s,common.keys)
        b=common.existing('agent')
        if platform=='e2b':
            m=read(meta)
            seconds=int(dt.datetime.fromisoformat(m['started_at']).timestamp()+m['attempt_timeout_seconds']-time.time()-12)
            if seconds<=0:raise TimeoutError('attempt deadline')
            b.s.set_timeout(seconds)
    stage(b,'probe','Reply with only OK. Do not use tools.')
    prompt=(base/'daytona-single/prompt.txt').read_text()
    atomic(out/'prompt.txt',prompt)
    save(agent_start=time.time(),prompt_sha256=hashlib.sha256(prompt.encode()).hexdigest())
    n=stage(b,'agent',prompt)
    save(agent_end=time.time(),agent_event_count=n)
    diff='cd /testbed; git add -A && git diff --cached --binary $(git rev-list --max-parents=0 HEAD)'
    run(b,('runuser -u solver -- ' if day else '')+'bash -ec '+shlex.quote(diff)+' >/tmp/agent.patch')
    patch=b.fs.download_file('/tmp/agent.patch')
    (out/'agent.patch').write_bytes(patch)
    print('patch',len(patch))
    close(b)
    save(agent_deleted=time.time())
    if not patch:raise RuntimeError('empty patch')

def grade():
    data=Path(LAYOUT['test_source'])
    m=read(meta)
    x=next(x for x in map(json.loads,data.open()) if x['instance_id']==m['instance_id'])
    assert m['baseline']==x['base_commit'] and all(x[k]==v for k,v in m['expected_tests'].items())
    ev=runpy.run_path(str(data.parents[1]/'evaluation/evaluate_docker.py'))
    save(test_created=time.time(),test_patch_sha256=hashlib.sha256(x['test_patch'].encode()).hexdigest(),test_commands=x['test_cmds'])
    b=start('test')
    prepare(b)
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
    r=b.process.exec(cmd,timeout=180)
    elapsed=time.monotonic()-t
    atomic(out/'test-console.log',r.result)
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
    close(b)
    save(test_deleted=time.time())

def finish():
    m=read(meta)
    if (out/'solve.log').exists():
        text=(out/'solve.log').read_text(errors='replace')
        if re.search(r'^agent [0-9]+ 124 ',text,re.M):
            save(failure='agent command timed out (1500s)',command_timed_out=True)
    for phase in ['agent','test']:
        if (work/(phase+'.id')).exists():shutil.copy(work/(phase+'.id'),out)
    ids={p:(out/(p+'.id')).read_text() for p in ['agent','test'] if (out/(p+'.id')).exists()}
    if day and m.get('snapshot'):
        runpy.run_path(str(work/'finish.py'),run_name='__main__')
    elif ids:
        cleanup_single(platform)
    elif m.get('agent_created'):
        raise RuntimeError('check creation without id')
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
