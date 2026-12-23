"""Offline regression checks. No sandbox credentials or provider calls."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import time


class ArchiveTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base/"results"
        here = Path(__file__).parent
        for name in ("experiment_results.py", "run_attempt.py"):
            shutil.copy(here/name, self.base)
        project = self.base/"swerpg"
        project.mkdir()
        source_project = here/"swerpg"
        for name in ("result_layout.json", "experiment_matrix.json"):
            shutil.copy(source_project/name, project/name)
        (project/"tokenhub").mkdir()
        shutil.copy(source_project/"tokenhub/run.sh", project/"tokenhub/run.sh")
        self.layout = json.loads((project/"result_layout.json").read_text())
        source = self.base/"tests.jsonl"
        source.write_text(json.dumps(dict(instance_id="sympy__sympy-26822",
                                          FAIL_TO_PASS=["a::f"],PASS_TO_PASS=["a::p"])))
        self.layout["test_source"] = str(source)
        self.layout["root"] = str(self.root)
        (project/"result_layout.json").write_text(json.dumps(self.layout))
        self.limits = dict(attempt_timeout_seconds=1, agent_timeout_seconds=1, grading_timeout_seconds=1)
        (self.base/"sandbox_resources.json").write_text(json.dumps(self.limits))

    def test_phase_deadlines_and_cleanup(self):
        for phase in ("agent", "grading"):
            with self.subTest(phase=phase):
                limits=dict(attempt_timeout_seconds=6,agent_timeout_seconds=4,grading_timeout_seconds=4)
                limits[phase+"_timeout_seconds"]=1
                (self.base/"sandbox_resources.json").write_text(json.dumps(limits))
                script=f"""set -e
python3 - <<'PY'
import time
from run_attempt import stage_timeout
with stage_timeout('{phase}') as seconds:
    assert seconds==1
    time.sleep(4)
PY
touch "$ATTEMPT_DIR/should-not-run"
"""
                rows=self.attempt("direct",script,124)
                folder=Path(rows[-1]["path"])
                data=json.loads((folder/"metadata.json").read_text())
                self.assertTrue(data["timed_out"])
                self.assertEqual(data["timed_out_phase"],phase)
                self.assertEqual(data["attempt_exit_code"],124)
                self.assertLess(data["attempt_elapsed_seconds"],4)
                self.assertEqual(data["cleanup"],"not_started")
                self.assertIn(phase,rows[-1]["reason"])
                self.assertFalse((folder/"should-not-run").exists())
                for field,seconds in limits.items():
                    self.assertEqual(data[field],seconds)

    def test_phase_timer_stops_and_total_still_applies(self):
        (self.base/"sandbox_resources.json").write_text(json.dumps(dict(self.limits,attempt_timeout_seconds=2)))
        item,=self.attempt("direct", """python3 - <<'PY'
import time,os
from pathlib import Path
from run_attempt import stage_timeout
with stage_timeout('agent'):
    time.sleep(.6)
with stage_timeout('grading'):
    time.sleep(.6)
Path(os.environ['ATTEMPT_DIR'],'both-finished').touch()
time.sleep(4)
PY""",124)
        folder=Path(item['path'])
        self.assertTrue((folder/'both-finished').exists())
        self.assertEqual(json.loads((folder/'metadata.json').read_text())['timed_out_phase'],'attempt')

    def attempt(self, mode, script, expected, retry=""):
        cwd = self.base/"daytona-codex" if mode=="direct" else Path(tempfile.mkdtemp(dir=self.base))
        cwd.mkdir(exist_ok=True)
        p = subprocess.run([sys.executable,self.base/"run_attempt.py",mode],cwd=cwd,
                           input=script,text=True,capture_output=True,
                           env=dict(os.environ, RETRY_OF=retry))
        self.assertEqual(p.returncode,expected,p.stderr)
        return [json.loads(x) for x in (self.root/"retry.jsonl").read_text().splitlines()]

    def test_timeout_retry_and_unsolved(self):
        item, = self.attempt("direct",'echo partial > "$ATTEMPT_DIR/solve.log"; sleep 5',124)
        self.assertEqual(item["reason"],"timeout")
        self.assertTrue(item["ready"])
        folder=Path(item["path"])
        self.assertEqual((folder/"solve.log").read_text(),"partial\n")
        counts={"pass":0,"fail":1,"unexecuted":0}
        result=dict(resolved=False,exit_code=1,FAIL_TO_PASS_counts=counts,PASS_TO_PASS_counts=counts)
        for k,name in [("FAIL_TO_PASS","a::f"),("PASS_TO_PASS","a::p")]:
            result[k]=dict(success=[],failure=[name],skipped=[],missing=[])
        files=" ".join(f for f in self.layout["files"] if f!="metadata.json")
        script=f"""cd "$ATTEMPT_DIR"
touch {files}
echo 'a::f FAILED
a::p FAILED
=== 2 failed in 0.12s ===' > tests.log
echo '{{"exit_code":1}}' > report.json
echo '{json.dumps(result)}' > results.json"""
        self.assertFalse(self.attempt("direct",script,0,item["run_id"]))
        self.assertTrue(folder.exists())
        completed, = (self.root/"completed").rglob("metadata.json")
        self.assertEqual(json.loads(completed.read_text())["retry_of"],item["run_id"])
        self.attempt("direct","exit 9",1,item["run_id"])
        for bad in (script.replace("a::p","a::other"),script.replace("a::p FAILED",""),
                    script.replace('"fail": 1','"fail": 0'),script.replace("=== 2 failed in 0.12s ===","")):
            self.assertTrue(self.attempt("direct",bad,1)[-1]["reason"])

    def test_lost_supervisor(self):
        cwd=self.base/"daytona-codex"
        cwd.mkdir()
        def refresh():
            subprocess.run([sys.executable,self.base/"experiment_results.py"],check=True,capture_output=True)
        proc=subprocess.Popen([sys.executable,self.base/"run_attempt.py","direct"],
                              cwd=cwd,stdin=subprocess.PIPE,text=True)
        try:
            proc.stdin.write('touch ready; sleep 0.7\n')
            proc.stdin.close()
            for _ in range(100):
                if (cwd/"ready").exists():
                    break
                time.sleep(.01)
            self.assertTrue((cwd/"ready").exists())
            refresh()
            folder=Path((cwd/"current").read_text())
            self.assertTrue(folder.exists())
            proc.kill()
            proc.wait()
            refresh()
            self.assertTrue(folder.exists(), "live worker was moved")
            for _ in range(40):
                time.sleep(.05)
                refresh()
                if not folder.exists():
                    break
            record=json.loads((self.root/"retry.jsonl").read_text())
            self.assertFalse(record["ready"])
            self.assertEqual(record["cleanup"],"unconfirmed")
            self.assertEqual(record["path"],(cwd/"current").read_text())
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()

    def test_interrupted_pilots(self):
        for n, mode in enumerate(("daytona","e2b","docker"),1):
            rows=self.attempt(mode,"exit 7",7)
            self.assertEqual(len(rows),n)
            self.assertEqual(rows[-1]["exit_code"],7)
            self.assertIn("results.json",rows[-1]["missing"])

    def test_tokenhub_retry_requires_current_combination(self):
        shutil.copy(Path(__file__).parent/"swerpg/experiment_matrix.json",self.base/"swerpg/experiment_matrix.json")
        for agent,model in (("opencode","minimax-m4-standard"),("opencode","kimi-k2-7-code-standard"),
                            ("codex","kimi-k2-7-code-standard"),
                            ("opencode","qwen-3-8-flash-standard"),("opencode","glm-5-2-standard"),
                            ("codex","gk-4-7-standard"),("opencode","gk-4-7-standard")):
            d=self.root/"incomplete"/"tokenhub-compat"/"data"/agent/"resources"/"docker"/"task"/model
            d.mkdir(parents=True)
            (d/"metadata.json").write_text(json.dumps(dict(provider="TokenHub", agent_cli=agent,
                                                           model=model, cleanup="verified_deleted")))
        subprocess.run([sys.executable,self.base/"experiment_results.py"],check=True,capture_output=True)
        pending = [json.loads(s) for s in (self.root/"retry.jsonl").read_text().splitlines()]
        self.assertEqual([row["run_id"] for row in pending],["kimi-k2-7-code-standard"])
        for row in pending:
            self.assertIn("/opencode/",row["path"])
        self.assertEqual((self.root/"attempts.tsv").read_text().count("已按指示停用"),6)

    def test_optional_agent_archive_and_retry(self):
        shutil.copy(Path(__file__).parent/"swerpg/experiment_matrix.json",self.base/"swerpg/experiment_matrix.json")
        # Only load the temporary copy, with a synthetic test list and local result root.
        script = """
import os
from experiment_results import begin, finalize, read, atomic, refresh
import json
for agent, model in [('pi','kimi-k2-7-code-standard'),('mini-swe-agent','deepseek-v4-1-flash-1214-standard')]:
    os.environ.update(TH_AGENT=agent,TH_MODEL=model,TH_PLATFORM='e2b',RETRY_OF='')
    first, lock = begin('tokenhub',1800)
    meta = read(first/'metadata.json')
    assert meta['agent_cli']==agent and meta['model']==model
    assert meta['agent_version']==('1.4.0' if agent=='pi' else '2.4.6')
    assert meta['response_model']==('kimi-k2.7-code' if agent=='pi' else 'deepseek-v4-1-flash-261214')
    atomic(first/'metadata.json',json.dumps(dict(meta,cleanup='verified_deleted')))
    assert finalize(first,False)=='incomplete'
    lock.close()
    assert any(r['run_id']==first.name and r['ready'] for r in refresh())
    os.environ['RETRY_OF']=first.name
    second, lock = begin('tokenhub',1800)
    assert second.name!=first.name and read(second/'metadata.json')['retry_of']==first.name
    assert finalize(second,False)=='incomplete'
    lock.close()
    assert all(r['run_id']!=first.name for r in refresh())
"""
        env={k:v for k,v in os.environ.items() if not k.startswith("TH_")}
        p=subprocess.run([sys.executable,"-c",script],cwd=self.base,env=env,text=True,capture_output=True)
        self.assertEqual(p.returncode,0,p.stderr)
        self.assertEqual(len(list((self.root/"incomplete").rglob("metadata.json"))),4)
