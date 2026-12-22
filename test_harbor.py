"""Offline checks for the single-task pilot. No cloud or model calls."""
import asyncio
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

import experiment_results as archive
from tokenhub import check_offline, clients, harbor_docker, serial

HERE = Path(__file__).resolve().parent
CFG = archive.read(HERE/"sandbox_resources.json")


class PilotTests(unittest.TestCase):
    def test_campaign_cannot_drop_isolation(self):
        matrix = archive.agent_matrix(archive.read(HERE/"experiment_matrix.json"), "pi")
        with TemporaryDirectory() as directory, patch.object(archive, "ROOT", Path(directory)):
            folder = Path(directory)/"series"/"pilot"
            folder.mkdir(parents=True)
            archive.atomic(folder/"matrix.json", json.dumps(dict(matrix, selected_model=clients.DEEPSEEK, harbor=True)))
            with patch.dict(os.environ, TH_SERIES="pilot", TH_MODEL=clients.DEEPSEEK, TH_AGENT="pi",
                            TH_HARBOR="1", TH_PARALLEL_PLATFORMS=""):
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
