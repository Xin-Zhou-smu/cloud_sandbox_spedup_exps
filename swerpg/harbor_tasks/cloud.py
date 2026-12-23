"""v2.1 task containers live entirely inside the project's disposable cloud boxes."""
import hashlib
from importlib.metadata import version
import json
from pathlib import Path
import re
import shlex
import sys
import time
import uuid

from harbor.models.task.config import HealthcheckConfig
from harbor.models.task.task import Task

from experiment_results import GROUPS, LAYOUT, atomic, grading_error, read
from run_attempt import sandbox_lifetime, update
from tokenhub.harbor_solver import SolverEnvironment, VERSION

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "v2.1"
DOCKER = "docker --host unix:///var/run/docker.sock"
PYTHON = "/tmp/swerpg-runtime/python/bin/python3"
NETWORK = HealthcheckConfig(command=PYTHON + " /tmp/check_offline.py > /tmp/network-check.json",
                            retries=1, timeout_sec=35)
VERIFIER_FILES = ("apply.log", "stage_exit_codes.json", "rebuild.log", "test.log", "tests.log",
                  "status.json", "report.json", "results.json", "reward.txt")


def load_task(instance_id, cfg, base, platform):
    if version("harbor") != VERSION or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", instance_id):
        raise ValueError("Invalid Harbor version or instance ID")
    index = read(DATA / "manifest.json")
    record, = [r for r in index["tasks"] if r["instance_id"] == instance_id]
    root = DATA / instance_id
    files = {str(p.relative_to(root)): p for p in root.rglob("*") if p.is_file()}
    if root.is_symlink() or set(files) != set(record["sha256"]):
        raise ValueError("Task files changed")
    for rel, path in files.items():
        if path.resolve() != path or hashlib.sha256(path.read_bytes()).hexdigest() != record["sha256"][rel]:
            raise ValueError(f"Unexpected task input: {rel}")
    task = Task(root)
    env = task.config.environment
    size = cfg["per_sandbox"]
    # Harbor's text reader normalizes CRLF. Preserve the source bytes in the
    # project prompt, including the 45 mixed/CRLF v2.1 instructions.
    raw = task.paths.instruction_path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != task.config.metadata["prompt_sha256"]:
        raise ValueError("Task prompt checksum mismatch")
    instruction = raw.decode("utf-8")
    if instruction.replace("\r\n", "\n").replace("\r", "\n") != task.instruction:
        raise ValueError("Unexpected transformation of the Harbor instruction")
    task.instruction = instruction
    if (task.name != instance_id or task.config.metadata["dataset"] != "SWERPG-v2.1"
            or task.config.metadata["base_commit"] != record["base_commit"]
            or env.workdir != record["working_dir"] or env.docker_image != record["docker_image"]
            or not re.fullmatch(r"xinzhou1997/swe_rpg_unified(?:_v2)?@sha256:[0-9a-f]{64}", env.docker_image)
            or env.network_mode != "no-network" or task.config.verifier.environment_mode != "separate"
            or (env.cpus, env.memory_mb, env.storage_mb) !=
               (size["vcpus"], size["memory_mib"], size["disk_budget_gib"] * 1024)
            or task.config.agent.timeout_sec != cfg["agent_timeout_seconds"]
            or task.config.metadata["attempt_timeout_seconds"] != min(1800, cfg["attempt_timeout_seconds"])
            or task.config.verifier.timeout_sec != cfg["grading_timeout_seconds"]):
        raise ValueError("Unexpected v2.1 task configuration")
    return task


def create(platform, phase, out, resources):
    """Use the configured outer sandbox, with registry access only needed for setup."""
    update(out / "metadata.json", **{phase + "_created": time.time()})
    if platform == "daytona":
        import active
        active.checkcost()
        params = active.CreateSandboxFromSnapshotParams(
            snapshot=resources["snapshot"], target=resources["target"], auto_delete_interval=0, auto_stop_interval=10,
            ttl_minutes=sandbox_lifetime(phase, minutes=True))
        host = active.d.create(params, timeout=100)
        atomic(out / (phase + ".id"), host.id)
        host.set_ttl(sandbox_lifetime(phase, minutes=True, reserve=15), request_timeout=15)
    else:
        import common
        if platform == "docker":
            common.config["docker"] = dict(resources, timeout_seconds=sandbox_lifetime(phase),
                                           on_timeout="delete")
        if read(out / "metadata.json").get("experiment") == "sandbox-capacity":
            from tokenhub.capacity import create_probe
            host = create_probe(common, platform, out, sandbox_lifetime(phase))
        else:
            host = common.start(phase)
        atomic(out / (phase + ".id"), host.id)
    if (host.cpu, host.memory, host.disk) != (4, 8, 10):
        raise RuntimeError("Unexpected cloud sandbox resources")
    if phase == "test" and host.id == (out / "agent.id").read_text():
        raise RuntimeError("The grading sandbox must be fresh")
    return host


def delete_sandbox(platform, out, phase):
    """Delete this attempt's entire sandbox, including the nested image store."""
    sid = (out / (phase + ".id")).read_text().strip()
    try:
        if platform == "daytona":
            import active
            code = active.requests.get(active.api + "/sandbox/" + sid, headers=active.h, timeout=15).status_code
            if code == 200:
                active.close(active.d.get(sid))  # close waits for deletion and requires HTTP 404
            elif code != 404:
                raise RuntimeError(f"Unexpected Daytona status {code}")
        elif platform == "docker":
            import common
            host = common.Box(sid)
            if common.s.get(host.u, timeout=10).status_code != 404:
                common.close(host)
            if common.s.get(host.u, timeout=10).status_code != 404:
                raise RuntimeError("Docker sandbox still exists")
        elif platform == "e2b":
            import common
            from e2b import SandboxNotFoundException
            try:
                common.Sandbox.kill(sid, api_key=common.key)
                common.Sandbox.get_info(sid, api_key=common.key)
            except SandboxNotFoundException:
                pass
            else:
                raise RuntimeError("E2B sandbox still exists")
        else:
            raise ValueError(platform)
    except Exception:
        print(f"ALERT: deletion unconfirmed for {platform} {phase} {sid}", file=sys.stderr)
        update(out / "metadata.json", cleanup="unconfirmed", cleanup_failed_id=sid)
        raise
    update(out / "metadata.json", **{phase + "_deleted": time.time()})


def finish(platform, out):
    # Also reached by the supervisor on failure, timeout and interruption.
    meta = read(out / "metadata.json")
    missing = [name for name in (*LAYOUT["files"], *VERIFIER_FILES) if not (out / name).is_file()]
    unconfirmed = []
    for phase in ("test", "agent"):
        if meta.get(phase + "_deleted"):
            continue
        if (out / (phase + ".id")).exists():
            try:
                delete_sandbox(platform, out, phase)
            except Exception:
                unconfirmed.append(phase + " " + (out / (phase + ".id")).read_text())
        elif meta.get(phase + "_created") and not meta.get("creation_rejected"):
            unconfirmed.append(phase + " creation, no ID returned")
    update(out / "metadata.json", missing_artifacts=sorted(set(missing)))
    if unconfirmed:
        raise RuntimeError(f"Check {platform} sandbox cleanup: {unconfirmed}")


class Container:
    """SDK-compatible operations on the inner container. No local Docker client."""

    def __init__(self, host, sudo=False):
        self.docker = ("sudo -n " if sudo else "") + DOCKER
        self.host = host
        self.id = host.id
        # Reconnect to the same container after setup, even on a shared daemon.
        self.name = "swerpg-" + hashlib.sha256(host.id.encode()).hexdigest()[:24]
        self.fs = self.process = self

    def remote(self, command, timeout=60):
        result = self.host.process.exec(command, timeout=timeout)
        if result.exit_code:
            raise RuntimeError(f"Cloud container operation failed: {result.result[-500:]}")
        return result.result

    def pull(self, env, phase, out):
        # Restrict the Docker client to the cloud VM's own daemon. Never mount
        # that socket, a host directory, credentials, or a registry config inside.
        self.host.fs.upload_file(str(ROOT / "docker_host.sh"), "/tmp/docker_host.sh", timeout=30)
        setup = self.host.process.exec("bash /tmp/docker_host.sh", timeout=min(180, sandbox_lifetime(phase)))
        atomic(out / (phase + "-docker.log"), setup.result)
        if setup.exit_code:
            raise RuntimeError(f"Cloud Docker unavailable, see {phase}-docker.log")
        sudo = "SWERPG_DOCKER_SUDO" in setup.result.splitlines()
        self.docker = ("sudo -n " if sudo else "") + DOCKER
        update(out / "metadata.json", **{phase + "_docker_sudo": sudo})
        image = shlex.quote(env.docker_image)
        command = f"""set -eu
test -S /var/run/docker.sock
root=$({self.docker} info --format '{{{{.DockerRootDir}}}}')
test -d "$root" || root=/
df -Pk .
free=$(df -Pk "$root" | awk 'END {{print $4}}')
test "$free" -gt 0
limit=$(({env.storage_mb} * 1024))
if [ "$free" -lt "$limit" ]; then limit=$free; fi
{self.docker} pull --platform linux/amd64 {image}
size=$({self.docker} image inspect --format '{{{{.Size}}}}' {image})
remaining=$(df -Pk "$root" | awk 'END {{print $4}}')
test "$size" -lt "$((limit * 1024))" && test "$((free - remaining))" -lt "$limit" || exit 1
df -Pk "$root"
{self.docker} run --pull=never --name {self.name} --network none --cpus {env.cpus} \
    --memory {env.memory_mb}m --user root --workdir {shlex.quote(env.workdir)} \
    --entrypoint /bin/bash -d {image} -c 'exec sleep infinity'
test "$({self.docker} inspect -f '{{{{.HostConfig.NetworkMode}}}}' {self.name})" = none
{self.docker} exec {self.name} df -Pk .
"""
        response = self.host.process.exec(command, timeout=min(300, sandbox_lifetime(phase)))
        atomic(out / (phase + "-image.log"), response.result)
        if response.exit_code:
            raise RuntimeError(f"Cloud image preparation failed, see {phase}-image.log")

    def exec(self, command, timeout=60):
        detached = command.startswith("cd /tmp; ") and "nohup " in command and command.endswith("&")
        if detached:
            # Keep the exec session alive inside Docker itself, not in the SDK shell.
            command = command.replace("nohup ", "exec ", 1)[:-1]
        flags = "-d " if detached else ""
        return self.host.process.exec(f"{self.docker} exec {flags}{self.name} bash -c {shlex.quote(command)}", timeout=timeout)

    def upload_file(self, source, target, timeout=120):
        tmp = "/tmp/transfer-" + uuid.uuid4().hex
        self.host.fs.upload_file(source, tmp, timeout=timeout)
        self.remote(f"{self.docker} cp {tmp} {self.name}:{shlex.quote(target)} && unlink {tmp}", timeout)

    def download_file(self, source):
        tmp = "/tmp/transfer-" + uuid.uuid4().hex
        self.remote(f"{self.docker} cp {self.name}:{shlex.quote(source)} {tmp} && test -f {tmp} && test ! -L {tmp}"
                    + (f" && sudo -n chown $(id -u) {tmp}" if self.docker.startswith("sudo ") else ""))
        try:
            return self.host.fs.download_file(tmp)
        finally:
            self.remote(f"unlink {tmp}")


class TaskEnvironment(SolverEnvironment):
    use_solver_user = True

    async def start(self, force_build=False):
        if force_build:
            raise ValueError("v2.1 uses digest-pinned cloud images only")
        self.bind(create(self.platform, "agent", self.out, self.resources))
        self.box.pull(self.task_env_config, "agent", self.out)
        wd = self.task_env_config.workdir
        for path in self.environment_dir.rglob("*"):
            if path.is_file():
                target = Path(wd) / path.relative_to(self.environment_dir)
                self.box.remote(f"{self.box.docker} exec {self.box.name} mkdir -p {shlex.quote(str(target.parent))}")
                await self.upload_file(path, str(target))
        # Do not send tests/ to the agent. Use the separately pinned client runtime.
        dist = ROOT.parent / "agent_dist"
        spec = read(dist / "staged/manifest.json")["python"]
        await self.upload_file(dist / ".work/staged-cache" / spec["filename"], "/tmp/runtime.tar.gz")
        result = self.box.exec(f"""set -eu
echo '{spec["sha256"]}  /tmp/runtime.tar.gz' | sha256sum -c -
mkdir /tmp/swerpg-runtime
tar xzf /tmp/runtime.tar.gz -C /tmp/swerpg-runtime
{self.task_env_config.healthcheck.command}
id solver >/dev/null 2>&1 || useradd -m solver
chown -R solver:solver {shlex.quote(wd)}""", timeout=120)
        if result.exit_code:
            raise RuntimeError(f"Task workspace preparation failed: {result.result[-500:]}")

    def bind(self, host):
        if host.id != (self.out / "agent.id").read_text() or (host.cpu, host.memory, host.disk) != (4, 8, 10):
            raise RuntimeError("Unexpected solver sandbox ID")
        self.box = Container(host, read(self.out / "metadata.json").get("agent_docker_sudo", False))

    async def stop(self, delete=True):
        if not delete:
            raise ValueError("Retaining the cloud sandbox is forbidden")
        files = ("prompt.txt", "agent.jsonl", "agent.err", "agent.patch", "network-agent.json", "network-probe.json")
        missing = [name for name in files if not (self.out / name).is_file()]
        update(self.out / "metadata.json", missing_solver_files=missing)
        delete_sandbox(self.platform, self.out, "agent")
        if missing:
            raise RuntimeError(f"Missing solver artifacts: {missing}")

    async def run_healthcheck(self, healthcheck=None):
        # The one-time repository initialization in task.toml must never run
        # again between the model probe and solving.
        await super().run_healthcheck(healthcheck or NETWORK)


def grade(task, platform, cfg, out, seconds):
    meta = read(out / "metadata.json")
    spec = read(task.paths.tests_dir / "spec.json")
    if (not meta.get("agent_deleted") or meta["baseline"] != spec["base_commit"]
            or meta["expected_tests"] != {k: spec[k] for k in GROUPS}
            or (out / "task.toml").read_bytes() != task.paths.config_path.read_bytes()):
        raise RuntimeError("Missing solver cleanup or changed task")
    box = Container(create(platform, "test", out, cfg[platform]))
    box.pull(task.config.environment, "test", out)
    box.remote(f"{box.docker} exec {box.name} mkdir -p /tests /logs/artifacts /logs/verifier")
    for path in task.paths.tests_dir.iterdir():
        box.upload_file(str(path), "/tests/" + path.name)
    box.upload_file(str(out / "agent.patch"), "/logs/artifacts/agent.patch")
    started = time.monotonic()
    try:
        # Keep pip on the image's installed build dependencies while offline.
        command = "PIP_NO_INDEX=1 PIP_NO_BUILD_ISOLATION=0 bash /tests/test.sh"
        atomic(out / "verifier.command", command)
        response = box.exec(command, timeout=seconds)
    except Exception as exc:
        response = None
        atomic(out / "test-console.log", type(exc).__name__)
    else:
        atomic(out / "test-console.log", response.result)
    elapsed = round(time.monotonic() - started, 3)
    missing = []
    for name in VERIFIER_FILES:
        try:
            data = box.download_file("/logs/verifier/" + name)
            (out / name).write_bytes(data)
            if (out / name).read_bytes() != data:
                raise OSError("Local archive mismatch")
        except Exception:
            missing.append(name)
    code = response.exit_code if response is not None else None
    update(out / "metadata.json", missing_verifier_files=missing, verifier_exit_code=code,
           gt_command_seconds=elapsed)
    if missing or code != 0:
        raise RuntimeError(f"Verifier failed ({code}), missing {missing}")
    error = grading_error(out)
    if error:
        raise RuntimeError(f"Verification archive incomplete: {error}")
    result = read(out / "results.json")
    update(out / "metadata.json", gt_executed=True, gt_passed=result["resolved"],
           f2p=result["FAIL_TO_PASS_counts"], p2p=result["PASS_TO_PASS_counts"])
