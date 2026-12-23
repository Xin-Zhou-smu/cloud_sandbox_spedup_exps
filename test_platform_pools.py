"""Exercise platform dispatch with local workers, no provider or model requests."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier, Lock
from types import SimpleNamespace
import unittest
from unittest.mock import patch

SWERPG = Path(__file__).resolve().parent / "swerpg"
sys.path.insert(0, str(SWERPG))
import experiment_results as archive
from tokenhub import daytona_pool, docker_pool, pool, report, serial


CFG = archive.read(Path(__file__).with_name("sandbox_resources.json"))
AGENT, MODEL = "codex", "og-6-2-astra-standard"


def usage(**overrides):
    region = dict(regionId="eu", sandboxClass="container", totalCpuQuota=100,
                  totalMemoryQuota=200, totalDiskQuota=300, currentCpuUsage=0, currentMemoryUsage=0,
                  currentDiskUsage=0, maxCpuPerSandbox=None, maxMemoryPerSandbox=None, maxDiskPerSandbox=None)
    region.update(overrides)
    return dict(regionUsage=[region], currentVolumeUsage=0, currentSnapshotUsage=0)


def api_get(url, **kwargs):
    if url.endswith("/api-keys/current"):
        return {"organizationId":"org"}
    if url.endswith("/sandbox"):
        return {"items":[]}
    if url.endswith("/org/usage"):
        return usage()
    raise AssertionError(url)


class DaytonaPoolTests(unittest.TestCase):
    def test_limits(self):
        self.assertEqual(CFG["max_concurrency"]["daytona"], 25)
        self.assertEqual(daytona_pool.capacity(CFG, usage()), 25)
        self.assertEqual(daytona_pool.capacity(CFG, usage(totalCpuQuota=500,totalMemoryQuota=500)), 25)
        self.assertEqual(daytona_pool.capacity(CFG, usage(totalMemoryQuota=80)), 10)
        self.assertEqual(daytona_pool.capacity(CFG, usage(currentCpuUsage=8)), 23)
        self.assertEqual(daytona_pool.capacity(CFG, usage(totalDiskQuota=35)), 3)
        for state in [usage(maxCpuPerSandbox=2), usage(currentCpuUsage=100), usage(regionId="us")]:
            with self.assertRaises((ValueError,RuntimeError)):
                daytona_pool.capacity(CFG, state)
        pool.check_spending(CFG, "daytona", 1, 35, 25)
        for billed, history in [(150, 0),(1, 150),(float("nan"), 0)]:
            with self.assertRaises(RuntimeError):
                pool.check_spending(CFG, "daytona", billed, history, 25)

    def test_single_pair_and_task_binding(self):
        matrix = archive.read(SWERPG/"experiment_matrix.json")
        for tasks in [[], ["a","a"],["../b"],"abc"]:
            with self.assertRaises(ValueError):
                archive.pool_matrix(matrix, "daytona", tasks, AGENT, MODEL)
        with TemporaryDirectory() as tmp, patch.object(archive, "ROOT", Path(tmp)):
            batch = archive.pool_matrix(matrix, "daytona", ["a","b"], AGENT, MODEL)
            log = Path(tmp)/"series"/"test"
            log.mkdir(parents=True)
            archive.atomic(log/"matrix.json", json.dumps(batch))
            with patch.dict(os.environ, TH_SERIES="test", TH_PLATFORM="daytona", TH_HARBOR="1",
                            TH_POSITION="2", TH_AGENT=AGENT, TH_MODEL=MODEL, TH_PARALLEL_PLATFORMS=""):
                self.assertEqual(archive.tokenhub_matrix()["instance_id"], "b")
                for key,value in [("TH_PLATFORM","e2b"),("TH_POSITION","3"),("TH_AGENT","pi")]:
                    with patch.dict(os.environ, {key:value}), self.assertRaises(ValueError):
                        archive.tokenhub_matrix()

    @unittest.skipUnless(importlib.util.find_spec("harbor"), "Requires Harbor")
    def test_concurrent_workers_and_next_wave(self):
        task_ids = [f"task-{i:02}" for i in range(27)]
        barrier = Barrier(25, timeout=15)
        mutex = Lock()
        finished = set()
        child_run = subprocess.run
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            def simulate(cmd, **kwargs):
                if cmd[1].endswith('report.py'):
                    report.report(cmd[-1])
                    return
                self.assertEqual(cmd[2:],["daytona",AGENT,MODEL,"--pool-batch"])
                env = dict(kwargs["env"], TH_PLATFORM="daytona")
                env["PYTHONPATH"] = os.pathsep.join((str(SWERPG), str(Path(__file__).resolve().parent), env.get("PYTHONPATH", "")))
                series = env["TH_SERIES"]
                position = int(env["TH_POSITION"])
                task = task_ids[position-1]
                if position == 1:
                    # Confirm that a separate process inherits the live lock.
                    child_run([sys.executable,"-c",
                               "from pathlib import Path; from tokenhub.pool import verify_worker; "
                               "from experiment_results import read; import sys; "
                               "r=Path(sys.argv[1]); verify_worker(r,r/'series'/sys.argv[2],read(Path('sandbox_resources.json')))",
                               tmp,series],env=env, pass_fds=kwargs["pass_fds"],check=True)
                if position <= 25:
                    barrier.wait()
                else:
                    with mutex:
                        self.assertTrue(set(range(1,26)) <= finished)
                d = root/"completed"/"tokenhub-compat"/"data"/AGENT/"resources"/"daytona"/task/str(position)
                d.mkdir(parents=True)
                archive.atomic(d/"metadata.json",json.dumps(dict(series=series, position=position, instance_id=task,
                    agent=AGENT, agent_cli=AGENT, provider="TokenHub", model=MODEL, platform="daytona",
                    run_id=d.name, cleanup="verified_deleted", gt_passed=True)))
                with mutex:
                    self.assertNotIn(position,finished)
                    finished.add(position)
                return SimpleNamespace(returncode=0)

            api = SimpleNamespace(get=api_get,api="offline")
            with (patch.object(serial,"ROOT",root), patch.object(report,"ROOT",root),
                  patch.object(serial,"grading_error",return_value=None), patch.object(report,"grading_error",return_value=None),
                  patch("harbor_tasks.cloud.load_task"), patch("tokenhub.harbor_solver.environment"),
                  patch.object(pool,"refresh"), patch.dict(sys.modules,check=api),
                  patch.object(daytona_pool.DaytonaPool,"billed_usd",return_value=1), patch.object(serial.subprocess,"run",side_effect=simulate)):
                serial.run(harbor=True,daytona_tasks=task_ids,agent_filter=AGENT,model_filter=MODEL)
                serial.run(resume=True,platform="daytona")
            self.assertEqual(len(finished),27)
            series = (root/"tokenhub-current-daytona").read_text()
            log = root/"series"/series
            self.assertEqual(archive.read(log/"wave-001.json")["reserved_usd"],25)
            self.assertEqual(archive.read(log/"wave-026.json")["reserved_usd"],2)
            summary = (root/f"tokenhub-{series}.md").read_text()
            for task in task_ids:
                self.assertIn(f"| {task} | codex |", summary)
            self.assertNotIn("待运行",summary)

    def test_budget_stop_and_queue_cancellation(self):
        with TemporaryDirectory() as tmp, patch.dict(sys.modules,check=SimpleNamespace(get=api_get,api="offline")):
            root = Path(tmp)
            log = root/"series"/"test"
            log.mkdir(parents=True)
            items = [(n, None) for n in range(1,27)]
            with patch.object(pool,"refresh"), patch.object(daytona_pool.DaytonaPool,"billed_usd",return_value=150):
                with self.assertRaisesRegex(RuntimeError,"budget"):
                    daytona_pool.DaytonaPool(root).run_waves(root,log,CFG,items,lambda *args: self.fail("worker started"),0)
            self.assertTrue((log/"BUDGET_STOP").exists())
            log = root/"series"/"another"
            log.mkdir()
            with (patch.object(pool,"refresh"), patch.object(daytona_pool.DaytonaPool,"billed_usd",side_effect=[1,155]),
                  patch.object(pool,"wait",return_value=(set(),{1}))):
                with self.assertRaisesRegex(RuntimeError,"budget"):
                    daytona_pool.DaytonaPool(root).run_waves(root,log,CFG,items,lambda *args: None,0)
            self.assertTrue((log/"BUDGET_STOP").exists())
            self.assertFalse((log/"wave-026.json").exists())


class IsolationTests(unittest.TestCase):
    def test_probes_use_distinct_ids_and_workspaces(self):
        from contextlib import chdir
        from unittest.mock import Mock
        from tokenhub.capacity import create_probe

        tasks = [f"t{i}" for i in range(20)]
        matrix = archive.read(SWERPG/"experiment_matrix.json")
        with self.assertRaises(ValueError):
            archive.capacity_matrix(matrix, tasks[:-1]+["t0"])
        with TemporaryDirectory() as tmp, patch.object(archive, "ROOT", Path(tmp)):
            root=Path(tmp)
            log=root/"series"/"capacity-test"
            log.mkdir(parents=True)
            archive.atomic(log/"matrix.json",json.dumps(archive.capacity_matrix(matrix,tasks)))
            for pos,platform in ((1,"e2b"),(10,"e2b"),(11,"docker"),(20,"docker")):
                with patch.dict(os.environ, TH_AGENT=AGENT,TH_MODEL=MODEL,TH_POSITION=str(pos),
                                TH_SERIES=log.name,TH_CAPACITY_FD="7", TH_PLATFORM=platform,
                                TH_PARALLEL_PLATFORMS="",TH_HARBOR="1"):
                    self.assertEqual(archive.tokenhub_matrix()["instance_id"],tasks[pos-1])
                    with patch.dict(os.environ,TH_PLATFORM="daytona"), self.assertRaises(ValueError):
                        archive.tokenhub_matrix()
                work=root/f"work-{pos}"
                out=root/f"out-{pos}"
                work.mkdir()
                out.mkdir()
                api=Mock(config=CFG)
                sid=f"sandbox-{pos}"
                api.Sandbox.create.return_value.sandbox_id=sid
                api.s.post.return_value.status_code=201
                api.s.post.return_value.json.return_value={"id":sid}
                with chdir(work):
                    create_probe(api,platform,out,600)
                    self.assertEqual((work/"agent.id").read_text(),sid)
                    self.assertEqual((out/"agent.id").read_text(),sid)

    @unittest.skipUnless(importlib.util.find_spec("harbor"), "Requires Harbor")
    def test_independent_queues(self):
        from harbor_tasks.cloud import Container
        from tokenhub.e2b_pool import E2BPool
        from unittest.mock import Mock

        caps = {"daytona":25,"e2b":10,"docker":10}
        tasks=[f"task-{i:02}" for i in range(27)]
        barrier = Barrier(45,timeout=12)
        seen=set()
        mutex=Lock()
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            archive.atomic(root/"tokenhub-current","legacy")
            def simulate(cmd,**kwargs):
                if cmd[1].endswith("report.py"):
                    report.report(cmd[-1])
                    return
                platform=cmd[2]
                self.assertEqual(cmd[3:],[AGENT,MODEL,"--pool-batch"])
                env=kwargs["env"]
                n=int(env["TH_POSITION"])
                series=env["TH_SERIES"]
                log=root/"series"/series
                self.assertEqual((root/f"tokenhub-current-{platform}").read_text(),series)
                self.assertEqual(archive.read(log/"wave.json")["platform"],platform)
                with self.assertRaises(BlockingIOError), pool.platform_lock(root,platform):
                    self.fail("another scheduler acquired this platform")
                instance=archive.read(log/"matrix.json")["pool_tasks"][n-1]
                with mutex:
                    self.assertNotIn((platform,instance),seen)
                    seen.add((platform,instance))
                if n<=caps[platform]:
                    barrier.wait()
                if platform=="docker" and n==1:
                    (log/"STOP").touch()
                d=root/"completed"/"tokenhub-compat"/"data"/AGENT/"resources"/platform/instance/str(n)
                d.mkdir(parents=True)
                archive.atomic(d/"metadata.json",json.dumps(dict(series=series,position=n,instance_id=instance,
                    agent=AGENT,agent_cli=AGENT,provider="TokenHub",model=MODEL,platform=platform,
                    run_id=d.name,cleanup="verified_deleted",gt_passed=True)))
                return SimpleNamespace(returncode=0)
            with (patch.object(serial,"ROOT",root),patch.object(report,"ROOT",root),
                  patch.object(serial,"grading_error",return_value=None),patch.object(report,"grading_error",return_value=None),
                  patch("harbor_tasks.cloud.load_task"),patch("tokenhub.harbor_solver.environment"),
                  patch.object(pool,"refresh"),patch.dict(sys.modules,check=SimpleNamespace(get=api_get,api="offline")),
                  patch.object(daytona_pool.DaytonaPool,"billed_usd",return_value=1),
                  patch.object(E2BPool,"__init__",return_value=None),patch.object(E2BPool,"available",return_value=10),
                  patch.object(docker_pool.DockerPool,"__init__",return_value=None),
                  patch.object(docker_pool.DockerPool,"available",return_value=10),
                  patch.object(serial.subprocess,"run",side_effect=simulate)):
                with self.assertRaisesRegex(RuntimeError,"docker: SystemExit: paused"):
                    serial.run(platforms="daytona,e2b,docker",tasks=tasks,
                               harbor=True,agent_filter=AGENT,model_filter=MODEL)
            self.assertEqual((root/"tokenhub-current").read_text(),"legacy")
            self.assertEqual(len(seen),64)
            self.assertNotIn(("docker","task-10"),seen)
            self.assertEqual(len({Container(Mock(id=x)).name for _,x in seen}),27)
            for p in caps:
                series=(root/f"tokenhub-current-{p}").read_text()
                summary=(root/f"tokenhub-{series}.md").read_text()
                self.assertEqual("待运行" in summary,p=="docker")
                self.assertIn("| task-00 |",summary)
                self.assertIn("| task-09 |",summary)
            self.assertEqual(len([x for x in seen if x[0]=="daytona"]),27)
            self.assertEqual(len([x for x in seen if x[0]=="e2b"]),27)
            self.assertEqual(len([x for x in seen if x[0]=="docker"]),10)

    def test_docker_file_pacing_shared_across_clients_only(self):
        from unittest.mock import Mock
        with TemporaryDirectory() as tmp, patch.object(docker_pool.time,"sleep") as sleep, \
                patch.object(docker_pool.time,"monotonic",return_value=100):
            clients=[SimpleNamespace(request=Mock()) for _ in range(2)]
            for s in clients:
                docker_pool.pace_files(s,Path(tmp))
                s.request("GET","https://public-api.docker.com/v0/sandboxes/id/files/content?path=abc")
                s.request("DELETE","https://public-api.docker.com/v0/sandboxes/id")
                self.assertEqual(s.request.__name__,"paced")
            self.assertEqual([x.args for x in sleep.call_args_list],[(0,),(.5,)])
