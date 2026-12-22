"""Local safeguards for the TokenHub compatibility run."""
import json
import os
from pathlib import Path
import tempfile
from threading import Barrier
import unittest
from unittest.mock import Mock, patch
import experiment_results
from tokenhub import clients, protocol, report, serial
from tokenhub.docker_auth import enable
from run_attempt import sandbox_lifetime, time_limits


SELECTED=[
    ('claude-code','ac-ultra-5-5-standard'),
    ('codex','og-6-2-astra-standard'),
    ('opencode','deepseek-v4-1-flash-1214-standard'),
    ('opencode','kimi-k2-7-code-standard'),
]


class TokenHubTest(unittest.TestCase):
    def test_configured_limits(self):
        config=json.loads(Path("sandbox_resources.json").read_text())
        self.assertEqual(time_limits(config),dict(agent_timeout_seconds=1800,
            grading_timeout_seconds=600,attempt_timeout_seconds=2400))
        for key,maximum in time_limits(config).items():
            for invalid in (True,0,-1,maximum+1):
                with self.subTest(key=key,invalid=invalid), self.assertRaises(ValueError):
                    time_limits(dict(config,**{key:invalid}))
        self.assertEqual(report.limits_label([(None,config,None)]),'解题 1800 秒 · 评分 600 秒 · 总限时 2400 秒')
        self.assertEqual(report.limits_label([(None,dict(attempt_timeout_seconds=1800),None)]),'每次限时 1800 秒')

    def test_instance_lifetime(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ,ATTEMPT_DIR=tmp,ATTEMPT_DEADLINE='2400'):
            (Path(tmp)/'metadata.json').write_text('{"grading_timeout_seconds":600}')
            with patch('run_attempt.time.monotonic',return_value=90):
                self.assertEqual(sandbox_lifetime('agent',reserve=12),2298)
                self.assertEqual(sandbox_lifetime('agent',minutes=True,reserve=15),38)
                self.assertEqual(sandbox_lifetime('test',minutes=True,reserve=15),10)
                self.assertEqual(sandbox_lifetime('test'),600)
            with patch('run_attempt.time.monotonic',return_value=2010):
                self.assertEqual(sandbox_lifetime('test'),390)
                self.assertEqual(sandbox_lifetime('test',minutes=True,reserve=15),6)
            with patch('run_attempt.time.monotonic',return_value=2400):
                with self.assertRaises(SystemExit) as caught:
                    sandbox_lifetime('agent')
                self.assertEqual(caught.exception.code,124)

    def test_matrix(self):
        matrix=json.loads(Path('experiment_matrix.json').read_text())
        pairs=[(a,m) for m,agents in matrix['models'].items() for a in agents]
        self.assertEqual(pairs,SELECTED)
        self.assertEqual(matrix['versions'],{'claude-code':'2.1.316','codex':'0.166.0','opencode':'2.2.5',
                                             'mini-swe-agent':'2.4.6','pi':'1.4.0'})
        self.assertEqual(matrix['optional_agents'],{a:[m for _,m in SELECTED[2:]] for a in clients.OPTIONAL})
        specs=json.loads((clients.STAGED/'manifest.json').read_text())['agents']
        for agent in clients.OPTIONAL:
            spec=specs[agent]
            self.assertEqual(matrix['versions'][agent],spec['version'])
            self.assertIn(spec['package_sha256'],clients.install_command(agent,spec))
            for model in matrix['optional_agents'][agent]:
                rule,files=clients.settings(agent,model)
                self.assertEqual(rule['endpoint'],clients.ENDPOINTS[model])
                for day in (True,False):
                    cmd=clients.command(agent,model,spec,'agent',day,1800)
                    self.assertIn('timeout -k 8 1800 /tmp/package/'+spec['executable'],cmd)
                    self.assertEqual('runuser -u solver' in cmd,day)
                if agent=='pi':
                    models=json.loads(files['models.json'])['providers']['tokenhub']['models']
                    self.assertEqual([m['id'] for m in models],[model])
                else:
                    self.assertIn('openai/'+model,files['mini-model.yaml'])
                    self.assertGreater(json.loads(files['mini-prices.json'])[model]['input_cost_per_token'],0)
        self.assertCountEqual(matrix['skip_models'],[
            'qwen-3-8-flash-standard','glm-5-2-standard',
        ])
        self.assertTrue(set(matrix['models']).isdisjoint(matrix['skip_models']))
        self.assertEqual(matrix['response_models'],{
            'ac-ultra-5-5-standard':'claude-opus-5-5',
            'og-6-2-astra-standard':'gpt-6.2-astra',
            'deepseek-v4-1-flash-1214-standard':'deepseek-v4-1-flash-261214',
            'kimi-k2-7-code-standard':'kimi-k2.7-code',
        })
        pilot=json.loads(Path('tokenhub/experiment_matrix.pilot.json').read_text())
        old={(a,m) for m,agents in pilot['models'].items() for a in agents}
        self.assertEqual(len(old),11)
        kimi=json.loads(Path('tokenhub/adapters/opencode--kimi-k2-7-code-standard.json').read_text())
        self.assertEqual((kimi['endpoint'],kimi['package']),
                         ('chat/completions','@opencode/ai/providers/openai-compatible'))
        self.assertFalse(Path('tokenhub/adapters/opencode--glm-5-2-standard.json').exists())
        for path in Path('tokenhub/adapters').glob('*.json'):
            rule=json.loads(path.read_text())
            self.assertIn((rule['agent'],rule['model']),set(SELECTED) | old)
            self.assertEqual(path.stem,rule['agent']+'--'+rule['model'])

    def test_selected_model_campaign(self):
        self.check_serial_campaign('kimi-k2-7-code-standard')

    def test_regular_batch(self):
        self.check_serial_campaign(None)

    def test_optional_campaigns(self):
        for agent in clients.OPTIONAL:
            for selected in (None,clients.DEEPSEEK,clients.KIMI):
                with self.subTest(agent=agent,model=selected):
                    self.check_serial_campaign(selected,agent)

    def check_serial_campaign(self,model,choice=None):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/'tokenhub.md').write_text('previous report')
            started=[]

            def run(cmd, **opts):
                if cmd[1].endswith('report.py'):
                    report.report()
                    return
                platform,agent,requested=cmd[-3:]
                self.assertNotIn('--parallel-platforms',cmd)
                env=opts['env']
                n=int(env['TH_POSITION'])
                started.append((n,platform,agent,requested))
                self.assertNotIn('RETRY_OF',env)
                d=root/'incomplete'/'tokenhub-compat'/'data'/agent/'resources'/platform/'task'/str(n)
                d.mkdir(parents=True)
                meta=dict(series=env['TH_SERIES'],position=n,model=requested,provider='TokenHub',
                          platform=platform,agent_cli=agent,agent=agent,run_id=d.name,cleanup='verified_deleted')
                (d/'metadata.json').write_text(json.dumps(meta))
                return Mock(returncode=1)

            with patch.object(serial,'ROOT',root), patch.object(report,'ROOT',root), \
                    patch.object(serial.subprocess,'run',side_effect=run):
                invalid=['minimax-m4-standard','qwen-3-8-flash-standard','glm-5-2-standard','gk-4-7-standard','']
                if choice:
                    invalid.extend(m for _,m in SELECTED[:2])
                    with self.assertRaises(ValueError):
                        serial.run(agent_filter=choice,model_filter=None,parallel=True)
                for excluded in invalid:
                    with self.assertRaises(ValueError):
                        serial.run(model_filter=excluded,agent_filter=choice)
                self.assertFalse((root/'tokenhub-current').exists())
                serial.run(model_filter=model,agent_filter=choice)
                serial.run(resume=True)
            pairs=[(choice,m) for _,m in SELECTED[2:]] if choice else SELECTED
            jobs=[(p,a,m) for p in ('daytona','e2b','docker') for a,m in pairs]
            self.assertEqual(started,[(n,p,a,m) for n,(p,a,m) in enumerate(jobs,1)
                                      if model is None or m==model])
            series=(root/'tokenhub-current').read_text()
            if model is None and not choice:
                summary=(root/'tokenhub.md').read_text()
                for _,m in SELECTED:
                    self.assertEqual(summary.count(m),6)
            else:
                self.assertEqual((root/'tokenhub.md').read_text(),'previous report')
                summary=(root/f'tokenhub-{series}.md').read_text()
                for _,m in pairs:
                    self.assertEqual(summary.count(m),6 if not model or model==m else 0)
                if choice:
                    with patch.object(experiment_results,'ROOT',root),patch.dict(os.environ,
                            TH_SERIES=series,TH_AGENT=choice,TH_MODEL=model or clients.KIMI,TH_PARALLEL_PLATFORMS=''):
                        self.assertEqual(experiment_results.tokenhub_matrix()['selected_agent'],choice)
                        os.environ['TH_AGENT']='pi' if choice==clients.MINI else clients.MINI
                        with self.assertRaises(ValueError):
                            experiment_results.tokenhub_matrix()
            self.assertNotIn('待运行',summary)

    def test_response_checks(self):
        def check(endpoint, stream, raw):
            names,usage,state=protocol.inspect_response(endpoint,stream,raw)
            protocol.verify_response(endpoint,'requested','alias',names,state)
            return usage
        for endpoint,raw in [
            ('responses',b'{"model":"alias","status":"completed","output":[{"type":"function_call"}]}'),
            ('chat/completions',b'{"model":"alias","choices":[{"message":{"content":"OK"},"finish_reason":"stop"}]}'),
            ('messages',b'{"type":"message","model":"requested","stop_reason":"end_turn","content":[{"text":"OK"}]}')
        ]:
            check(endpoint,False,raw)
            with self.assertRaisesRegex(ValueError,'unexpected response model'):
                check(endpoint,False,raw.replace(b'alias',b'wrong').replace(b'requested',b'wrong'))
        raw=(b'data: {"type":"message_start","message":{"model":"alias","usage":{"input_tokens":12}}}\n'
             b'data: {"type":"message_stop"}\n')
        self.assertEqual(check('messages',True,raw),{'input_tokens':12})
        done=b'data: {"type":"response.completed","response":{"model":"alias"}}\n'
        check('responses',True,done)
        chat=b'data: {"model":"alias","choices":[{"finish_reason":"stop"}]}\n'
        check('chat/completions',True,chat+b'data: [DONE]\n')
        for endpoint,stream,raw in [
            ('responses',True,b'data: {"type":"response.failed"}\n'+done),
            ('responses',True,b'data: {"type":"error"}\n'+done),
            ('responses',False,b'{"model":"alias","status":"completed","output":[]}'),
            ('responses',False,b'{"model":"alias","status":"incomplete","output":[{"type":"message"}]}'),
            ('chat/completions',True,chat),
            ('chat/completions',True,chat.replace(b'stop',b'length')+b'data: [DONE]\n'),
            ('chat/completions',False,b'{"model":"alias","choices":[{"message":{},"finish_reason":"stop"}]}'),
            ('chat/completions',False,b'{"error":{"message":"provider error"}}')
        ]:
            with self.subTest(raw=raw), self.assertRaises(RuntimeError):
                check(endpoint,stream,raw)

    def test_reject_incomplete_client(self):
        with self.assertRaises(ValueError):
            clients.mini_trace(b'{"messages":[]}')
        info=dict(mini_version='2.4.6',config=dict(model=dict(model_name='openai/'+clients.KIMI)),
                  model_stats=dict(api_calls=2),exit_status='LimitsExceeded')
        trace=json.dumps(dict(info=info,messages=[dict(role='exit')])).encode()
        with self.assertRaises(ValueError):
            clients.validate(clients.MINI,clients.KIMI,'agent',trace,'2.4.6')
        for raw in (b'',b'{"type":"agent_end","willRetry":true}',b'{"type":"agent_settled","aborted":true}'):
            with self.assertRaises(ValueError):
                clients.validate('pi',clients.KIMI,'agent',raw,'1.4.0')

    def test_grok_excluded_from_parallel_trials(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            with patch.object(serial,'ROOT',root), patch.object(serial.subprocess,'run') as launch:
                with self.assertRaises(ValueError):
                    serial.run(model_filter='gk-4-7-standard',parallel=True)
                launch.assert_not_called()
                self.assertFalse((root/'tokenhub-current').exists())

    def test_kimi_parallel_trial(self):
        model='kimi-k2-7-code-standard'
        self.check_parallel_trial(model)
        matrix=json.loads(Path('experiment_matrix.json').read_text())
        matrix['skip_models'].append(model)
        with self.assertRaises(ValueError):
            experiment_results.parallel_matrix(matrix,model)

    def test_optional_parallel_trials(self):
        matrix=json.loads(Path('experiment_matrix.json').read_text())
        for agent in clients.OPTIONAL:
            for model in (clients.DEEPSEEK,clients.KIMI):
                with self.subTest(agent=agent,model=model):
                    self.check_parallel_trial(model,agent)
                    with self.assertRaises(ValueError):
                        experiment_results.parallel_matrix(dict(matrix,skip_models=[model]),model,agent)
        with self.assertRaises(ValueError):
            experiment_results.parallel_matrix(matrix,clients.DEEPSEEK,'opencode')

    def check_parallel_trial(self,model,agent='opencode'):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            ready=Barrier(3,timeout=5)
            started=[]

            def launch(cmd,**opts):
                if cmd[1].endswith('report.py'):
                    report.report()
                    return
                env=opts['env']
                pos=int(env['TH_POSITION'])
                platform=cmd[2]
                self.assertEqual(cmd[3:],[agent,model,'--parallel-platforms'])
                self.assertNotIn('RETRY_OF',env)
                started.append((pos,platform))
                ready.wait()
                d=root/'incomplete'/'tokenhub-compat'/'data'/'agent'/'resources'/platform/'task'/str(pos)
                d.mkdir(parents=True)
                meta=dict(series=env['TH_SERIES'],position=pos,model=model,provider='TokenHub',
                          platform=platform,agent_cli=agent,agent=agent,run_id=d.name,cleanup='verified_deleted')
                meta['usage']=dict(prompt_tokens=1024,completion_tokens=23)
                (d/'metadata.json').write_text(json.dumps(meta))
                return Mock(returncode=1)

            with patch.object(serial,'ROOT',root), patch.object(report,'ROOT',root), \
                    patch.object(serial.subprocess,'run',side_effect=launch):
                for other in (None,'deepseek-v4-1-flash-1214-standard','glm-5-2-standard','minimax-m4-standard'):
                    with self.assertRaises(ValueError):
                        serial.run(model_filter=other,parallel=True)
                self.assertFalse((root/'tokenhub-current').exists())
                serial.run(model_filter=model,agent_filter=None if agent=='opencode' else agent,parallel=True)
            self.assertCountEqual(started,[(1,'daytona'),(2,'e2b'),(3,'docker')])
            series=(root/'tokenhub-current').read_text()
            snapshot=json.loads((root/'series'/series/'matrix.json').read_text())
            self.assertEqual(snapshot['models'],{model:[agent]})
            self.assertTrue(snapshot['parallel_platforms'])
            self.assertNotIn(model,snapshot['skip_models'])
            with patch.object(experiment_results,'ROOT',root), patch.dict(os.environ,
                    TH_AGENT=agent,TH_MODEL=model,TH_SERIES=series,TH_PARALLEL_PLATFORMS='1',RETRY_OF=''):
                self.assertEqual(experiment_results.tokenhub_matrix(),snapshot)
                os.environ['TH_SERIES']='other'
                with self.assertRaises(ValueError):
                    experiment_results.tokenhub_matrix()
            summary=(root/f'tokenhub-{series}.md').read_text()
            self.assertEqual(summary.count(model),6)
            self.assertEqual(summary.count('1024 / 23'),3)

    @patch('tokenhub.docker_auth.requests.post')
    def test_single_renewal(self,post):
        session=Mock()
        session.headers={}
        old=session.request
        old.side_effect=[Mock(status_code=401),Mock(status_code=200)]
        post.return_value.json.return_value={'access_token':'test-only'}
        enable(session,{'DOCKER_API_USERNAME':'test','DOCKER_API_PAT':'test'})
        self.assertEqual(session.request('GET','https://public-api.docker.com/v0/sandboxes').status_code,200)
        self.assertEqual(session.headers['Authorization'],'Bearer test-only')
        self.assertEqual(old.call_count,2)
        post.assert_called_once()
