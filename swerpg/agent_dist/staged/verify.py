"""Run in the networkless container created by verify.sh. No agent tasks."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile

config = Path("/config")
lock = json.loads((config / "manifest.json").read_text())
models = json.loads(Path("/matrix.json").read_text())["models"]


def verify_files(name):
    spec = lock["agents"][name]
    root = Path("/dist") / name / spec["version"] / lock["platform"]
    archive = root / "package.tgz"
    exe = root / spec["executable"]
    for key, path in (("package_sha256", archive), ("executable_sha256", exe)):
        with path.open("rb") as f:
            assert hashlib.file_digest(f, "sha256").hexdigest() == spec[key], path
    with tarfile.open(archive, "r|gz") as tar:
        for member in tar:
            path = root / member.name
            if member.issym():
                assert os.readlink(path) == member.linkname, path
            elif member.isfile():
                with path.open("rb") as actual, tar.extractfile(member) as expected:
                    assert hashlib.file_digest(actual, "sha256").digest() == hashlib.file_digest(expected, "sha256").digest(), path
    return exe


def output(*args):
    return subprocess.check_output(args, text=True, timeout=60, stdin=subprocess.DEVNULL)


mini = verify_files("mini-swe-agent")
pi = verify_files("pi")
python = mini.parents[1] / "python/bin/python3"
assert output(pi, "--version").strip() == lock["agents"]["pi"]["version"]
assert "version " + lock["agents"]["mini-swe-agent"]["version"] + "." in output(mini, "--help")
assert output(python, "-I", "-B", "--version").strip() == "Python " + lock["python"]["version"]
print(output(python, "-I", "-B", "-m", "pip", "check").strip(), flush=True)
dest = Path(os.environ["PI_CODING_AGENT_DIR"])
dest.mkdir(parents=True, exist_ok=True)
shutil.copyfile(config / "pi/models.json", dest / "models.json")
listing = output(pi, "--list-models", "tokenhub")
provider = json.loads((dest / "models.json").read_text())["providers"]["tokenhub"]
assert provider["baseUrl"] == "http://127.0.0.1:18431/v1"
for model in provider["models"]:
    assert {"mini-swe-agent", "pi"} <= set(models[model["id"]]) and model["id"] in listing, model
print(listing, flush=True)
subprocess.run([python, "-I", "-B", "-c", """
import json, litellm
from pathlib import Path
from minisweagent.models import get_model
from minisweagent.config import get_config_from_spec
from minisweagent.utils.serialize import recursive_merge
pi = json.loads(Path('/config/pi/models.json').read_text())['providers']['tokenhub']
apis = {m['id']:m['api'] for m in pi['models']}
assert len(apis) == 2
for name, api, cls in [('deepseek','openai-responses','LitellmResponseModel'),
                       ('kimi','openai-completions','LitellmModel')]:
    cfg = recursive_merge(get_config_from_spec('mini.yaml'), get_config_from_spec('/config/mini-'+name+'.yaml'))
    model = get_model(config=cfg['model'])
    assert type(model).__name__ == cls and model.config.model_kwargs['api_base'] == pi['baseUrl']
    mid = model.config.model_name.removeprefix('openai/')
    assert mid.startswith(name+'-') and apis.pop(mid) == api
    print(name, cls, mid, 'listed price:', mid in litellm.model_cost or model.config.model_name in litellm.model_cost)
"""], check=True, timeout=60)
print("Offline checks passed")
