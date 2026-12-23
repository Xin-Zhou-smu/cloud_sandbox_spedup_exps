"""Shared Harbor solver controls and the original SWERPG v1.3 single-task adapter."""
import hashlib
from contextlib import suppress
from importlib.metadata import version
from pathlib import Path
import shlex
import subprocess

from harbor.environments.base import BaseEnvironment, ExecResult
from harbor.environments.capabilities import EnvironmentCapabilities
from harbor.environments.factory import EnvironmentFactory
from harbor.models.task.config import NetworkMode
from harbor.models.task.task import Task
from harbor.models.trial.paths import TrialPaths

from experiment_results import atomic, read
from run_attempt import sandbox_lifetime
from tokenhub import harbor_docker

HERE = Path(__file__).resolve().parent
VERSION = "0.31.0"
TASK = HERE/"tasks"/"sympy__sympy-26822"
GUARD = "/tmp/solver-guard"


def build_guard(binary):
    subprocess.run(["cc", "-static", "-Os", "-s", "-Wall", "-Wextra", "-Werror",
                    HERE/"solver_guard.c", "-o", binary], check=True, timeout=25)
    return hashlib.sha256(binary.read_bytes()).hexdigest()


def load_task(instance_id, cfg, base, platform):
    if version("harbor") != VERSION or instance_id != TASK.name:
        raise ValueError("Wrong Harbor version or task")
    task = Task(TASK, disable_verification=True)
    env = task.config.environment
    resources = cfg["per_sandbox"]
    if (env.network_mode != NetworkMode.NO_NETWORK or task.config.agent.network_mode is not None
            or env.workdir != "/testbed" or env.healthcheck is None or env.healthcheck.retries != 1
            or env.healthcheck.command != "PATH=/usr/local/bin:/usr/bin:/bin python3 /tmp/check_offline.py > /tmp/network-check.json"
            or (env.cpus, env.memory_mb, env.storage_mb) != (
                resources["vcpus"], resources["memory_mib"], resources["disk_budget_gib"]*1024)
            or task.config.agent.timeout_sec != cfg["agent_timeout_seconds"]
            or env.docker_image != (base/"daytona-codex/image.txt").read_text().strip()
            or hashlib.sha256(task.instruction.encode()).hexdigest() != task.config.metadata["prompt_sha256"]):
        raise ValueError("Harbor task differs from the approved offline setup")
    if platform != "daytona":
        files = ["repo.tgz", "python.tgz"]
        if platform == "e2b":
            files += ["runtime.tgz", "python-e2b"]
        for name in files:
            with (base/(platform+"-single")/name).open("rb") as f:
                if hashlib.file_digest(f, "sha256").hexdigest() != task.config.metadata["offline_files"][name]:
                    raise ValueError("Offline file mismatch: "+name)
    return task


def environment(task, out, platform, cfg):
    env = task.config.environment
    v21 = task.config.metadata.get("dataset") == "SWERPG-v2.1"
    return EnvironmentFactory.create_environment_from_import_path(
        "harbor_tasks.cloud:TaskEnvironment" if v21 else "tokenhub.harbor_solver:SolverEnvironment",
        environment_dir=task.paths.environment_dir, environment_name=task.name,
        session_id=out.name, trial_paths=TrialPaths(out), task_env_config=env,
        network_policy=env.resolve_baseline(), enable_environment_dir_upload=False,
        platform=platform, resources=cfg[platform])


class SolverEnvironment(BaseEnvironment):
    """Keep the project's single-instance APIs and SDK file channel, without auto-mounts."""

    use_solver_user = False

    def __init__(self, *, platform, resources, **kwargs):
        self.platform = platform
        self.resources = resources
        super().__init__(**kwargs)
        self.out = self.trial_paths.trial_dir

    @staticmethod
    def type():
        return "swerpg-cloud"

    @property
    def capabilities(self):
        return EnvironmentCapabilities(disable_internet=True)

    def _validate_definition(self):
        if not self._network_disabled or self._mounts or self.platform not in ("daytona", "e2b", "docker"):
            raise ValueError("This environment requires a network-isolated solver without mounts")

    async def start(self, force_build=False):
        if force_build:
            raise ValueError("Use prebuilt offline dependencies")
        if self.platform == "daytona":
            import active
            active.checkcost()
            params = active.CreateSandboxFromSnapshotParams(
                snapshot=active.meta["snapshot"], auto_delete_interval=0, auto_stop_interval=10,
                ttl_minutes=sandbox_lifetime("agent", minutes=True), network_block_all=True)
            self.box = active.d.create(params, timeout=100)
            atomic(self.out/"agent.id", self.box.id)
            self.box.set_ttl(sandbox_lifetime("agent", minutes=True, reserve=15), request_timeout=15)
        else:
            import common
            if self.platform == "e2b":
                sandbox = common.Sandbox.create(**self.resources, api_key=common.key,
                    timeout=sandbox_lifetime("agent"), allow_internet_access=False)
                atomic(Path("agent.id"), sandbox.sandbox_id)
                self.box = common.Box(sandbox)
            else:
                self.box = harbor_docker.create(common, self.out, self.resources)
            atomic(self.out/"agent.id", self.box.id)
        self.bind(self.box)

    def bind(self, box):
        if (box.cpu, box.memory, box.disk) != (4, 8, 10) or box.id != (self.out/"agent.id").read_text():
            raise RuntimeError("Unexpected solver identity or resources")
        if self.platform == "daytona" and box.network_block_all is not True:
            raise RuntimeError("Daytona did not confirm network_block_all")
        self.box = box

    async def stop(self, delete=True):
        if not delete:
            raise ValueError("Solver instances must be deleted")
        if self.platform == "daytona":
            import active
            active.close(self.box)
        else:
            import common
            from run_attempt import cleanup_single
            cleanup_single(self.platform)
            if self.platform == "docker":
                harbor_docker.remove_policy(common, self.out)

    async def upload_file(self, source_path, target_path):
        self.box.fs.upload_file(str(source_path), target_path, timeout=180)

    async def download_file(self, source_path, target_path):
        Path(target_path).write_bytes(self.box.fs.download_file(source_path))

    async def upload_dir(self, source_dir, target_dir):
        raise NotImplementedError("Only individual solver files may be uploaded")

    async def download_dir(self, source_dir, target_dir):
        raise NotImplementedError("Only named artifacts may be downloaded")

    async def exec(self, command, cwd=None, env=None, timeout_sec=None, user=None):
        if user is not None or env:
            raise ValueError("This task uses a fixed solver user and environment")
        dedicated = self.platform == "daytona" or self.use_solver_user
        prefix = "runuser -u solver -- " if dedicated else ""
        path = ("" if dedicated else "/tmp/py/bin:") + "/usr/local/bin:/usr/bin:/bin"
        private = self.use_solver_user and read(self.out/"metadata.json").get("agent_cli") == "opencode"
        extra = "SWERPG_PRIVATE_SERVER=1 " if private else ""
        cmd = (f"cd {shlex.quote(cwd or self.task_env_config.workdir)} && {prefix}"
               f"env -i PATH={path} HOME={'/home/solver' if dedicated else '$HOME'} {extra}"
               f"{GUARD} bash -ec {shlex.quote(command)}")
        r = self.box.process.exec(cmd, timeout=timeout_sec or 60)
        if r.exit_code and self.use_solver_user:
            atomic(self.out/"healthcheck-error.log", r.result[-2000:])
        return ExecResult(stdout=r.result, return_code=r.exit_code)

    async def install_guard(self, binary):
        # E2B does not support overwriting all files via its file API.
        await self.upload_file(binary, GUARD)
        await self.upload_file(self.out/"check_offline.py", "/tmp/check_offline.py")
        r = self.box.process.exec(f"chmod 755 {GUARD} && chmod 644 /tmp/check_offline.py", timeout=10)
        if r.exit_code:
            raise RuntimeError("Unable to prepare network check")

    async def verify(self, label):
        # Check the artifacts before each invocation, including after the probe.
        guard_hash = read(self.out/"metadata.json")["solver_guard_sha256"]
        script_hash = hashlib.sha256((self.out/"check_offline.py").read_bytes()).hexdigest()
        cmd = (f"echo '{guard_hash}  {GUARD}' | sha256sum -c - && "
               f"echo '{script_hash}  /tmp/check_offline.py' | sha256sum -c -")
        if self.box.process.exec(cmd, timeout=10).exit_code:
            raise RuntimeError("Unexpected solver guard or network check")
        try:
            await self.run_healthcheck()
        except Exception:
            # The guard may stop before the probe writes any JSON. Keep the
            # original error, and archive any evidence that was produced.
            with suppress(Exception):
                await self.download_file("/tmp/network-check.json", self.out/f"network-{label}.json")
            raise
        await self.download_file("/tmp/network-check.json", self.out/f"network-{label}.json")
        evidence = read(self.out/f"network-{label}.json")
        if (set(evidence) != {"loopback","dns","udp_dns","tcp_dns","tcp_control",
                              "http_ipv4","https_ipv4","https_ipv6"}
                or evidence["loopback"] != "ok" or "reachable" in evidence.values()
                or evidence["udp_dns"] != "EACCES"
                or evidence["tcp_control"] not in ("provider", "provider+landlock")):
            raise RuntimeError("Inconclusive network isolation check")
        print(label, "Harbor network check", evidence, flush=True)
