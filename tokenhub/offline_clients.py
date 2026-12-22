"""Run only via verify_clients.sh. Exercise the packaged CLIs against local fixtures."""
import json
from pathlib import Path
import subprocess
import sys
import time

import clients
import protocol

tmp = Path('/tmp')


def response(model, request, command, n):
    alias = json.loads(Path('/matrix.json').read_text())['response_models'][model]
    args = json.dumps(dict(command=command))
    if model == clients.KIMI:
        meta = dict(id=f'chatcmpl-{n}', created=1720000000, model=alias)
        if command:
            fn = dict(name='bash', arguments=args)
            content = dict(tool_calls=[dict(index=0, id='call_1', type='function', function=fn)])
            reason = 'tool_calls'
        else:
            content,reason = dict(content='OK'),'stop'
        usage = dict(prompt_tokens=51, completion_tokens=10, total_tokens=61)
        if not request.get('stream'):
            message = dict(role='assistant', **content)
            return json.dumps(dict(**meta, object='chat.completion', usage=usage,
                                   choices=[dict(index=0, message=message, finish_reason=reason)])).encode()
        events = [dict(**meta, object='chat.completion.chunk',
                       choices=[dict(index=0,delta=dict(role='assistant',**content),finish_reason=None)]),
                  dict(**meta, object='chat.completion.chunk',usage=usage,
                       choices=[dict(index=0,delta={},finish_reason=reason)])]
    else:
        obj = dict(id=f'resp_{n}',object='response',status='completed',created_at=1720000000,model=alias,
                   usage=dict(input_tokens=51,output_tokens=10,total_tokens=61),parallel_tool_calls=True,
                   tool_choice='auto',tools=[],text={'format':{'type':'text'}})
        if command:
            item = dict(id='fc_1',type='function_call',call_id='call_1',name='bash',arguments=args,status='completed')
        else:
            item = dict(id='msg_1',type='message',role='assistant',status='completed',
                        content=[dict(type='output_text',text='OK',annotations=[])])
        obj['output'] = [item]
        if not request.get('stream'):
            return json.dumps(obj).encode()
        start = dict(item,status='in_progress')
        if command:
            start['arguments']=''
        else:
            start['content']=[]
        events = [dict(type='response.created',response=dict(obj,status='in_progress',output=[])),
                  dict(type='response.output_item.added',output_index=0,item=start)]
        if command:
            events.append(dict(type='response.function_call_arguments.delta',item_id='fc_1',output_index=0,delta=args))
        else:
            events.extend([dict(type='response.content_part.added',item_id='msg_1',output_index=0,content_index=0,
                                part=dict(type='output_text',text='',annotations=[])),
                           dict(type='response.output_text.delta',item_id='msg_1',output_index=0,content_index=0,delta='OK')])
        events.extend([dict(type='response.output_item.done',output_index=0,item=item),
                       dict(type='response.completed',response=obj)])
    return (''.join('data: '+json.dumps(event)+'\n\n' for event in events)+'data: [DONE]\n\n').encode()


def stage(agent, spec, model, label):
    prompt = clients.PROBE if agent==clients.MINI else 'Reply with only OK. Do not use tools.'
    task = prompt if label=='probe' else 'Offline CLI test. Write a marker.'
    (tmp/f'question-{label}').write_text(task)
    seconds = json.loads(Path('/resources.json').read_text())['agent_timeout_seconds']
    guard = '/tmp/solver-guard' if Path('/tmp/solver-guard').exists() else None
    cmd = clients.command(agent, model, spec, label, False, seconds, guard=guard)
    mini = agent==clients.MINI
    trace = tmp/(label+('.traj.json' if mini else '.jsonl'))
    trace.unlink(missing_ok=True)
    (tmp/'done').unlink(missing_ok=True)
    marker=Path('/testbed/marker')
    marker.unlink(missing_ok=True)
    proc = subprocess.Popen(['bash','-c',cmd])
    n = 0
    start = time.monotonic()
    try:
        while proc.poll() is None:
            if time.monotonic()-start>70:
                raise TimeoutError(label)
            if not (tmp/'request').exists():
                time.sleep(.05)
                continue
            req = json.loads((tmp/'request').read_bytes())
            if guard:
                assert all(tool.get('type')=='function' for tool in req.get('tools',[]))
                assert not req.get('previous_response_id') and not req.get('conversation')
            assert req['model']==model and bool(req.get('stream'))== (not mini), (req['model'],req.get('stream'))
            assert ('input' in req)==(model==clients.DEEPSEEK)
            assert n<2, list(req.keys())
            if n==1:
                if mini:
                    assert clients.mini_trace(trace.read_bytes())
                assert 'OK' in json.dumps(req.get('input',req.get('messages'))[-1])
            action = None
            if n==0 and (mini or label=='agent'):
                action = 'echo OK' if label=='probe' else 'echo OK | tee marker'
            elif mini:
                action = 'echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT'
            raw=response(model, req, action, n)
            endpoint=clients.ENDPOINTS[model]
            names,usage,state=protocol.inspect_response(endpoint,req.get('stream'),raw)
            alias=json.loads(Path('/matrix.json').read_text())['response_models'][model]
            protocol.verify_response(endpoint,model,alias,names,state)
            assert usage['total_tokens']==61
            (tmp/'answer.tmp').write_bytes(raw)
            (tmp/'request').unlink()
            (tmp/'answer.tmp').rename(tmp/'answer')
            n+=1
        assert proc.returncode==0 and (tmp/'done').read_text().strip()=='0'
        data=trace.read_bytes()
        count=clients.validate(agent,model,label,data,spec['version'])
        if mini:
            assert len(clients.mini_trace(data).splitlines())==count
            assert json.loads(data)['info']['model_stats']['instance_cost']>0
        if label=='agent':
            assert marker.read_text().strip()=='OK' and n==2
        print(agent,model,label,n,'calls,',count,'events OK',flush=True)
    except Exception:
        print((tmp/f'{label}.err').read_text()[-1200:])
        if trace.exists():print(trace.read_text()[-1200:])
        raise
    finally:
        if proc.poll() is None:proc.kill()


if __name__=='__main__':
    agent=sys.argv[1]
    spec=json.loads((clients.STAGED/'manifest.json').read_text())['agents'][agent]
    subprocess.run(['bash','-ec',clients.install_command(agent,spec)],check=True)
    for model in clients.ENDPOINTS:
        rule,files=clients.settings(agent,model)
        for name,data in files.items():
            Path(clients.config_path(name)).write_text(data)
        server=subprocess.Popen([sys.executable,'/code/tokenhub/inference.py',rule['endpoint']],cwd=tmp)
        try:
            for label in ('probe','agent'):
                stage(agent,spec,model,label)
        finally:
            server.terminate()
            server.wait()
