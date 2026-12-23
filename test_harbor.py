"""Offline checks for the single-task pilot. No cloud or model calls."""
import asyncio
import errno
from contextlib import chdir
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

SWERPG = Path(__file__).resolve().parent / "swerpg"
sys.path.insert(0, str(SWERPG))
import experiment_results as archive
from tokenhub import check_offline, clients, harbor_docker, protocol, serial

HERE = SWERPG
CFG = archive.read(HERE.parent/"sandbox_resources.json")


class PilotTests(unittest.TestCase):
    def test_ipv6_unavailable_requires_loopback_only(self):
        def web(address, port):
            if ":" in address:
                raise OSError(errno.EADDRNOTAVAIL, "Cannot assign requested address")
            return "closed"
        with (patch.object(check_offline.socket, "create_connection"),
              patch.object(check_offline, "resolve", return_value="no resolution"),
              patch.object(check_offline, "direct_dns", return_value="EACCES"),
              patch.object(check_offline, "web", side_effect=web),
              patch.dict(os.environ, SWERPG_TCP_GUARD="provider"),
              patch.object(check_offline.socket, "if_nameindex", return_value=[(1,"lo")]) as interfaces,
              patch.object(Path, "exists", return_value=True),
              patch.object(Path, "read_text", return_value="0"*31+"1 01 80 10 80 lo") as addresses):
            self.assertEqual(check_offline.check()["https_ipv6"], "EADDRNOTAVAIL (loopback only)")
            addresses.return_value="2"*32+" 01 80 10 80 lo"
            with self.assertRaises(OSError):
                check_offline.check()
            addresses.return_value=""
            interfaces.return_value=[(1,"lo"),(2,"eth0")]
            with self.assertRaises(OSError):
                check_offline.check()

    def test_harbor_campaign_positions(self):
        matrix = archive.read(HERE/"experiment_matrix.json")
        with TemporaryDirectory() as directory, patch.object(archive, "ROOT", Path(directory)):
            folder = Path(directory)/"series"/"all"
            folder.mkdir(parents=True)
            for scope, count in (("without-kimi", 15), ("kimi-only", 9), ("all", 24)):
                batch = archive.harbor_campaign(matrix, "openai__openai-agents-python-1192", scope)
                archive.atomic(folder/"matrix.json", json.dumps(batch))
                jobs = archive.campaign_jobs(batch)
                self.assertEqual(len(set(jobs)), count)
                for i in range(0, count, 3):
                    triple = jobs[i:i+3]
                    self.assertEqual([p for p,a,m in triple], ["daytona", "e2b", "docker"])
                    self.assertEqual(len({(a,m) for p,a,m in triple}), 1)
                if scope == "kimi-only":
                    self.assertEqual(jobs, [(p, a, clients.KIMI) for a in ("opencode", clients.MINI, "pi")
                                            for p in ("daytona", "e2b", "docker")])
                if scope == "without-kimi":
                    self.assertNotIn(clients.KIMI, batch["models"])
                with patch.dict(os.environ, TH_HARBOR="1", TH_SERIES="all", TH_PARALLEL_PLATFORMS=""):
                    for n,(p,a,m) in enumerate(jobs,1):
                        os.environ.update(TH_PLATFORM=p,TH_AGENT=a,TH_MODEL=m,TH_POSITION=str(n))
                        self.assertEqual(archive.tokenhub_matrix(), batch)
                    os.environ["TH_POSITION"]="1"
                    with self.assertRaises(ValueError):
                        archive.tokenhub_matrix()

    def test_paused_legacy_batch_retains_positions(self):
        matrix = archive.read(HERE/"experiment_matrix.json")
        old = archive.harbor_campaign(matrix, "openai__openai-agents-python-1192", "kimi-only")
        del old["job_order"]
        old["optional_agents"] = {a:[clients.DEEPSEEK, clients.KIMI] for a in clients.STAGED_AGENTS}
        with TemporaryDirectory() as directory, patch.object(archive, "ROOT", Path(directory)), \
                patch.object(serial, "ROOT", Path(directory)), patch.object(serial.subprocess, "run") as launch:
            folder = Path(directory)/"series"/"legacy"
            folder.mkdir(parents=True)
            archive.atomic(folder/"matrix.json", json.dumps(old))
            archive.atomic(Path(directory)/"tokenhub-current", "legacy")
            (folder/"STOP").touch()
            with self.assertRaisesRegex(SystemExit, "paused"):
                serial.run(resume=True)
            launch.assert_not_called()
            with patch.dict(os.environ, TH_HARBOR="1", TH_SERIES="legacy", TH_PARALLEL_PLATFORMS="",
                            TH_AGENT="opencode", TH_MODEL=clients.KIMI, TH_PLATFORM="docker", TH_POSITION="7"):
                self.assertEqual(archive.tokenhub_matrix(), old)
                os.environ["TH_POSITION"] = "3"
                with self.assertRaises(ValueError):
                    archive.tokenhub_matrix()

    def test_v21_selected_cli_bound_to_campaign(self):
        matrix = archive.read(HERE/"experiment_matrix.json")
        pairs = [("codex", "og-6-2-astra-standard"), ("claude-code", "ac-ultra-5-5-standard"),
                 ("opencode", clients.DEEPSEEK), (clients.MINI, clients.DEEPSEEK), ("pi", clients.DEEPSEEK),
                 ("opencode", clients.KIMI), (clients.MINI, clients.KIMI), ("pi", clients.KIMI)]
        with TemporaryDirectory() as directory, patch.object(archive, "ROOT", Path(directory)):
            folder = Path(directory)/"series"/"test"
            folder.mkdir(parents=True)
            for agent, model in pairs:
                batch = archive.harbor_matrix(matrix, "sympy__sympy-26822", agent, model)
                archive.atomic(folder/"matrix.json", json.dumps(batch))
                with patch.dict(os.environ, TH_HARBOR="1", TH_SERIES="test", TH_AGENT=agent,
                                TH_MODEL=model, TH_PLATFORM="daytona", TH_POSITION="1", TH_PARALLEL_PLATFORMS=""):
                    self.assertEqual(archive.tokenhub_matrix()["models"], {model: [agent]})
                    os.environ["TH_AGENT"] = "pi" if agent != "pi" else "opencode"
                    with self.assertRaises(ValueError):
                        archive.tokenhub_matrix()
                manifest = clients.STAGED if agent in clients.STAGED_AGENTS else HERE/"agent_dist"
                spec = archive.read(manifest/"manifest.json")["agents"][agent]
                builder = clients.command if agent in clients.STAGED_AGENTS else clients.native_command
                for label in ("agent","probe"):
                    cmd = builder(agent,model,spec,label,True,1800,guard="/tmp/solver-guard",workdir="/testbed2")
                    self.assertIn("runuser -u solver", cmd)
                    self.assertIn("/tmp/solver-guard timeout -k 8 1800", cmd)
                    if agent == "claude-code":
                        self.assertIn("--disallowedTools WebSearch WebFetch", cmd)
                    if label == "agent":
                        self.assertIn("cd /testbed2", cmd)
                    subprocess.run(["bash","-n","-c",cmd],check=True)
            for agent, model in (("codex",clients.DEEPSEEK),("claude-code",clients.KIMI)):
                with self.assertRaises(ValueError):
                    archive.harbor_matrix(matrix,"task",agent,model)

    def test_local_tool_declarations(self):
        group = dict(type="namespace",name="multi_agent_v1",tools=[dict(type="function")])
        protocol.check_offline_tools("responses", {"tools":[group]})
        protocol.check_offline_tools("messages", {"tools":[dict(name="Read",input_schema={})]})
        for endpoint, tool in (("responses",dict(type="web_search")),
                               ("responses",dict(group,tools=[dict(type="web_search")])),
                               ("messages",dict(name="WebSearch",input_schema={})),
                               ("messages",dict(type="web_search_20250305",name="search",input_schema={}))):
            with self.assertRaises(ValueError):
                protocol.check_offline_tools(endpoint, {"tools":[tool]})

    def test_campaign_cannot_drop_isolation(self):
        matrix = archive.pair_matrix(archive.read(HERE/"experiment_matrix.json"), "pi", clients.DEEPSEEK)
        matrix["harbor"] = True
        with TemporaryDirectory() as directory, patch.object(archive, "ROOT", Path(directory)):
            folder = Path(directory)/"series"/"pilot"
            folder.mkdir(parents=True)
            archive.atomic(folder/"matrix.json", json.dumps(matrix))
            with patch.dict(os.environ, TH_SERIES="pilot", TH_MODEL=clients.DEEPSEEK, TH_AGENT="pi",
                            TH_HARBOR="1", TH_PLATFORM="daytona", TH_POSITION="1", TH_PARALLEL_PLATFORMS=""):
                self.assertEqual(archive.tokenhub_matrix(), matrix)
                del os.environ["TH_HARBOR"]
                with self.assertRaisesRegex(ValueError, "Harbor"):
                    archive.tokenhub_matrix()
            for agent, model, parallel in [("pi", clients.KIMI, False), ("pi", clients.DEEPSEEK, True),
                                           (clients.MINI, clients.DEEPSEEK, False)]:
                with self.assertRaises(ValueError):
                    serial.run(agent_filter=agent, model_filter=model, parallel=parallel, harbor=True)

    def test_web_probe_requires_application_response(self):
        with patch.object(check_offline.socket, "create_connection") as connect:
            socket = connect.return_value.__enter__.return_value
            socket.recv.return_value = b""
            self.assertEqual(check_offline.web("1.1.1.1", 80), "closed")
            socket.recv.return_value = b"H"
            self.assertEqual(check_offline.web("1.1.1.1", 80), "reachable")

    def test_docker_policy_is_attached_at_creation_and_deleted_by_id(self):
        api = Mock()
        api.Box.side_effect = lambda sid: SimpleNamespace(id=sid, u="https://example.invalid/"+sid)
        policy, created = Mock(), Mock()
        policy.json.return_value = {"id": "own-policy", "applies_to": "attached_sandboxes"}
        created.json.return_value = {"id": "sandbox"}
        api.s.post.side_effect = [policy, created]
        effective = dict(mode="deny_all", deny_networks=[dict(network=n, layer="attached")
                                                        for n in harbor_docker.DESTINATIONS])
        api.s.get.return_value.json.return_value = {"effective":effective}
        with TemporaryDirectory() as directory, chdir(directory), patch.object(
                harbor_docker, "sandbox_lifetime", return_value=1790):
            out = Path(directory)
            box = harbor_docker.create(api, out, CFG["docker"])
            self.assertEqual(archive.read(out/"docker-policy.json")["mode"], "deny_all")
            effective["deny_networks"].pop()
            with self.assertRaises(RuntimeError):
                harbor_docker.effective_policy(api, box)
            first, second = [c.kwargs["json"] for c in api.s.post.call_args_list]
            self.assertEqual(first["applies_to"], "attached_sandboxes")
            self.assertEqual(first["rules"][0]["decision"], "deny")
            self.assertEqual(set(first["rules"][0]["actions"]), {"connect_udp", "connect_tcp"})
            self.assertEqual(second, dict(CFG["docker"], policy_ids=["own-policy"],
                                          timeout_seconds=1790, on_timeout="delete"))
            self.assertEqual((out/"agent.id").read_text(), "sandbox")
            api.s.get.return_value.status_code = 200
            with self.assertRaises(RuntimeError):
                harbor_docker.remove_policy(api, out)
            api.s.get.return_value.status_code = 404
            harbor_docker.remove_policy(api, out)
            self.assertEqual(api.s.delete.call_args.args[0], harbor_docker.POLICIES+"/own-policy")


@unittest.skipUnless(importlib.util.find_spec("harbor"), "Use .venv with requirements-harbor.txt")
class EnvironmentTests(unittest.TestCase):
    def setUp(self):
        from tokenhub import harbor_solver
        self.harbor = harbor_solver
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)
        (self.out/"daytona-codex").mkdir()
        image = "xinzhou1997/swe_rpg_unified_v2@sha256:7ac92f4b7eb995722a2413afd55ff026c86ef12d6b6a866b31dc1528b96052ef"
        (self.out/"daytona-codex/image.txt").write_text(image)
        self.task = harbor_solver.load_task("sympy__sympy-26822", CFG, self.out, "daytona")

    def test_harbor_task_rejects_public_network(self):
        from harbor.models.task.config import NetworkMode
        self.assertFalse((self.harbor.TASK/"tests").exists())
        self.assertFalse((self.harbor.TASK/"solution").exists())
        self.task.config.environment.network_mode = NetworkMode.PUBLIC
        with self.assertRaises(ValueError):
            self.harbor.environment(self.task, self.out, "e2b", CFG)

    def test_native_creation_flags_and_id_check(self):
        with chdir(self.out), patch.object(self.harbor, "sandbox_lifetime", return_value=25):
            api = Mock()
            api.meta = {"snapshot": "fixture"}
            api.d.create.return_value = Mock(id="d", cpu=4, memory=8, disk=10, network_block_all=True)
            env = self.harbor.environment(self.task, self.out, "daytona", CFG)
            with patch.dict(sys.modules, active=api):
                asyncio.run(env.start())
                self.assertTrue(api.CreateSandboxFromSnapshotParams.call_args.kwargs["network_block_all"])
                env.box.network_block_all = False
                with self.assertRaises(RuntimeError):
                    env.bind(env.box)
            api.Sandbox.create.return_value.sandbox_id = "e"
            api.Box.return_value = Mock(id="e", cpu=4, memory=8, disk=10)
            env = self.harbor.environment(self.task, self.out, "e2b", CFG)
            with patch.dict(sys.modules, common=api):
                asyncio.run(env.start())
                kwargs = api.Sandbox.create.call_args.kwargs
                self.assertIs(kwargs["allow_internet_access"], False)
                self.assertEqual(kwargs["template"], CFG["e2b"]["template"])
                env.box.id = "wrong"
                with self.assertRaises(RuntimeError):
                    env.bind(env.box)

    def test_healthcheck_failure_keeps_evidence(self):
        from harbor.environments.base import HealthcheckError
        (self.out/"metadata.json").write_text('{"solver_guard_sha256":"abc"}')
        (self.out/"check_offline.py").touch()
        env = self.harbor.environment(self.task, self.out, "e2b", CFG)
        env.box = Mock()
        env.box.process.exec.side_effect = [Mock(exit_code=0), Mock(exit_code=1, result="")]
        raw = b'{"http_ipv4":"reachable"}'
        env.box.fs.download_file.return_value = raw
        with self.assertRaises(HealthcheckError):
            asyncio.run(env.verify("agent"))
        self.assertEqual((self.out/"network-agent.json").read_bytes(), raw)
        self.assertEqual(env.box.process.exec.call_count, 2)
        env.box.process.exec.side_effect = [Mock(exit_code=0), Mock(exit_code=125, result="guard failed")]
        env.box.fs.download_file.side_effect = FileNotFoundError("no network-check.json")
        with self.assertRaises(HealthcheckError):
            asyncio.run(env.verify("probe"))

    def test_private_server_requires_isolated_network(self):
        # Supply deterministic interface lists without changing the host network.
        binary = self.out/"guard"
        fixture = self.out/"interfaces.c"
        fixture.write_text("""
#include <ifaddrs.h>
#include <net/if.h>
#include <stdlib.h>
#include <sys/socket.h>
int __wrap_getifaddrs(struct ifaddrs **out) {
    static struct sockaddr addr;
    static struct ifaddrs extra, lo;
    addr.sa_family = atoi(getenv("FAMILY"));
    extra.ifa_addr = &addr;
    extra.ifa_name = "extra0";
    extra.ifa_flags = atoi(getenv("FLAGS"));
    lo.ifa_name = "lo";
    lo.ifa_flags = IFF_UP | IFF_LOOPBACK;
    lo.ifa_next = &extra;
    *out = &lo;
    return 0;
}
void __wrap_freeifaddrs(struct ifaddrs *interfaces) {}
""")
        subprocess.run(["cc", HERE/"tokenhub/solver_guard.c", fixture, "-Wl,--wrap=getifaddrs",
                        "-Wl,--wrap=freeifaddrs", "-o", binary], check=True)
        sock = check_offline.socket
        for family, flags, expected in [(sock.AF_PACKET, 0, 0), (sock.AF_PACKET, 1, 125),
                                         (sock.AF_INET, 0, 125), (sock.AF_INET6, 0, 125)]:
            result = subprocess.run([binary, "/bin/true"], capture_output=True,
                                    env=dict(SWERPG_PRIVATE_SERVER="1", FAMILY=str(int(family)), FLAGS=str(flags)))
            self.assertEqual(result.returncode, expected, result.stderr)

    def test_two_checks_use_one_upload_and_two_archives(self):
        env = self.harbor.environment(self.task, self.out, "e2b", CFG)
        env.box = Mock()
        env.box.process.exec.return_value = Mock(exit_code=0, result="")
        (self.out/"metadata.json").write_text('{"solver_guard_sha256":"abc"}')
        (self.out/"check_offline.py").touch()
        result = dict(loopback="ok", dns="no resolution", tcp_control="provider",
                      udp_dns="EACCES", tcp_dns="closed", http_ipv4="closed",
                      https_ipv4="SSLEOFError", https_ipv6="ENETUNREACH")
        env.box.fs.download_file.return_value = json.dumps(result).encode()
        asyncio.run(env.install_guard(self.out/"guard"))
        for label in ("probe", "agent"):
            asyncio.run(env.verify(label))
            self.assertEqual(archive.read(self.out/f"network-{label}.json"), result)
        self.assertEqual(env.box.fs.upload_file.call_count, 2)
        env.box.fs.download_file.return_value = b'{}'
        with self.assertRaises(RuntimeError):
            asyncio.run(env.verify("invalid"))

    def test_solver_child_cannot_create_udp_socket(self):
        binary = self.out/"guard"
        self.harbor.build_guard(binary)
        # No external communication. Exercise the same timeout/exec boundary as Pi.
        code = """
import socket
for family in (socket.AF_INET, socket.AF_INET6):
    try:
        socket.socket(family, socket.SOCK_DGRAM)
    except PermissionError:
        continue
    raise SystemExit('UDP socket permitted')
with socket.socket() as s:
    s.bind(('127.0.0.1', 0))
"""
        subprocess.run([binary, "timeout", "5", sys.executable, "-c", code], check=True)
        spec = archive.read(clients.STAGED/"manifest.json")["agents"]["pi"]
        for day in (False, True):
            for label in ("agent", "probe"):
                cmd = clients.command("pi", clients.DEEPSEEK, spec, label, day, 1800, guard=self.harbor.GUARD)
                self.assertIn("/tmp/solver-guard timeout -k 8 1800", cmd)
