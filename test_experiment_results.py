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
        self.layout = json.loads((here/"result_layout.json").read_text())
        source = self.base/"tests.jsonl"
        source.write_text(json.dumps(dict(instance_id="sympy__sympy-26822",
                                          FAIL_TO_PASS=["a::f"],PASS_TO_PASS=["a::p"])))
        self.layout["test_source"] = str(source)
        self.layout["root"] = str(self.root)
        (self.base/"result_layout.json").write_text(json.dumps(self.layout))
        (self.base/"sandbox_resources.json").write_text('{"attempt_timeout_seconds":1}')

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
