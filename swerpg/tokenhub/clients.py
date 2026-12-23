"""Pinned CLI launchers. All configuration sent to a solver uses its loopback proxy."""
import json
from pathlib import Path
import shlex

STAGED = Path(__file__).resolve().parents[1] / "agent_dist/staged"
MINI = "mini-swe-agent"
STAGED_AGENTS = (MINI, "pi")
DEEPSEEK = "deepseek-v4-1-flash-1214-standard"
KIMI = "kimi-k2-7-code-standard"
ENDPOINTS = {DEEPSEEK: "responses", KIMI: "chat/completions"}
PROBE = ("Use the bash tool to execute exactly 'echo OK'. After seeing OK, submit "
         "with the bash command 'echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT'. Do not edit files.")


def settings(agent, model):
    endpoint = ENDPOINTS[model]
    if agent == "pi":
        config = json.loads((STAGED/"pi/models.json").read_text())
        provider = config["providers"]["tokenhub"]
        api = "openai-responses" if endpoint == "responses" else "openai-completions"
        selected = [m for m in provider["models"] if m["id"] == model]
        if (len(selected) != 1 or selected[0]["api"] != api or provider["apiKey"] != "$LOCAL_PROXY_TOKEN"
                or provider["baseUrl"] != "http://127.0.0.1:18431/v1"):
            raise ValueError("Invalid Pi proxy configuration")
        provider["models"] = selected
        files = {"models.json": json.dumps(config, indent=2)}
    elif agent == MINI:
        source = "mini-deepseek.yaml" if model == DEEPSEEK else "mini-kimi.yaml"
        template = (STAGED/source).read_text()
        cls = "litellm_response" if endpoint == "responses" else "litellm"
        if not all(line in template.splitlines() for line in (
                "  model_class: "+cls, "  model_name: openai/"+model,
                "    api_base: http://127.0.0.1:18431/v1", "    api_key: local-only")):
            raise ValueError("Invalid mini proxy configuration")
        rates = json.loads((STAGED/"reference-rates.json").read_text())[model]
        price = dict(litellm_provider="openai", mode="responses" if endpoint == "responses" else "chat",
                     **rates["per_token_usd"])
        registry = {model:price, "openai/"+model:price}
        files = {"mini-model.yaml":template, "mini-prices.json":json.dumps(registry, indent=2)}
    else:
        raise ValueError("Unsupported client")
    rule = dict(agent=agent, model=model, endpoint=endpoint, files=list(files),
                reason="Use the native Responses client for DeepSeek and Chat Completions for Kimi via the sandbox proxy.")
    if agent == MINI:
        rule.update(cost_basis="LiteLLM reference only, not TokenHub billing", reference=rates["source"])
    return rule, files


def config_path(name):
    return "/tmp/pi-config/models.json" if name == "models.json" else "/tmp/" + name


def install_command(agent, spec, workdir="/testbed"):
    dest = "/tmp/package/" + spec["executable"]
    if agent == MINI:
        version = f"{dest} --help > /tmp/mini-help\ngrep -F 'mini-swe-agent version {spec['version']}.' /tmp/mini-help"
    else:
        version = f'test "$({dest} --version)" = "{spec["version"]}"'
    return f"""set -eu
cd /tmp
echo '{spec["package_sha256"]}  cli.tgz' | sha256sum -c -
mkdir -p package/bin cli-probe pi-config
tar --no-same-owner -xzf cli.tgz -C package
echo '{spec["executable_sha256"]}  {dest}' | sha256sum -c -
test -x {dest}
export HOME=/tmp/version-home PI_OFFLINE=1 PI_TELEMETRY=0 NO_COLOR=1
mkdir -p "$HOME"
{version}
df -Pk {shlex.quote(workdir)}"""


def command(agent, model, spec, label, day, seconds, *, guard=None, workdir="/testbed"):
    if label not in ("probe", "agent") or model not in ENDPOINTS:
        raise ValueError("Invalid stage or model")
    exe = "/tmp/package/" + spec["executable"]
    prefix = "runuser -u solver -- env -i HOME=/home/solver" if day else 'env -i HOME="$HOME"'
    path = "/tmp/package/bin:" + ("" if day else "/tmp/py/bin:") + "/usr/local/bin:/usr/bin:/bin"
    env = f"{prefix} PATH={path} LOCAL_PROXY_TOKEN=local-only NO_COLOR=1"
    task = "/tmp/question-" + label
    if agent == MINI:
        env += (" MSWEA_MODEL_RETRY_STOP_AFTER_ATTEMPT=1 LITELLM_MODEL_REGISTRY_PATH=/tmp/mini-prices.json"
                f" MSWEA_GLOBAL_CONFIG_DIR=/tmp/mini-{label}")
        builtin = "/tmp/package/python/lib/python3.11/site-packages/minisweagent/config/mini.yaml"
        args = (f'--config {builtin} --config /tmp/mini-model.yaml --yolo --exit-immediately '
                f'--task "$(cat {task})" --output /tmp/{label}.traj.json')
        output = f"/tmp/{label}.stdout"
    elif agent == "pi":
        env += " PI_OFFLINE=1 PI_TELEMETRY=0 PI_CODING_AGENT_DIR=/tmp/pi-config"
        args = f"--no-session --mode json --provider tokenhub --model {shlex.quote(model)} <{task}"
        output = f"/tmp/{label}.jsonl"
    else:
        raise ValueError("Unsupported client")
    cwd = "/tmp/cli-probe" if label == "probe" else shlex.quote(workdir)
    launch = shlex.quote(guard)+" " if guard else ""
    return (f"cd {cwd} || exit 1; {env} {launch}timeout -k 8 {seconds} {exe} {args} >{output} "
            f"2>/tmp/{label}.err; echo $? >/tmp/done")


def native_command(agent, model, spec, label, day, seconds, *, guard=None, workdir="/testbed"):
    if label not in ("probe", "agent") or agent not in ("codex", "claude-code", "opencode"):
        raise ValueError("Invalid stage or client")
    exe='/tmp/package/'+spec['executable']
    env='LOCAL_PROXY_TOKEN=local-only'
    if agent=='claude-code':
        env='DISABLE_AUTOUPDATER=1 CLAUDE_CODE_DISABLE_TITLE_GENERATION=1 CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS=1 ANTHROPIC_BASE_URL=http://127.0.0.1:18431 ANTHROPIC_AUTH_TOKEN=local-only '+' '.join(f'ANTHROPIC_{k}={model}' for k in ['MODEL','SMALL_FAST_MODEL','DEFAULT_HAIKU_MODEL','DEFAULT_SONNET_MODEL','DEFAULT_OPUS_MODEL'])
        args=f'-p --verbose --output-format stream-json --no-session-persistence --dangerously-skip-permissions --model {model} </tmp/question'
        if guard:
            # Claude Code otherwise exposes a local wrapper for server-side search.
            args='--disallowedTools WebSearch WebFetch '+args
    elif agent=='codex':
        args=f'exec --json --ephemeral --model {model} - </tmp/question'
    else:
        env+=' OPENCODE_CONFIG=/tmp/oc.json OPENCODE_DISABLE_AUTOUPDATE=true OPENCODE_DISABLE_MODELS_FETCH=true'
        if guard:
            env+=' SWERPG_PRIVATE_SERVER=1'
        args=f'run --standalone --auto --format json --model tokenhub/{model} "$(cat /tmp/question)"'
    prefix='runuser -u solver -- env -i HOME=/home/solver' if day else 'env -i HOME="$HOME"'
    path='/tmp/package/bin:/tmp/package/codex-path:'+('' if day else '/tmp/py/bin:')+'/usr/local/bin:/usr/bin:/bin'
    launch=shlex.quote(guard)+' ' if guard else ''
    cmd=f'cd {shlex.quote(workdir)} || exit 1; {prefix} PATH={path} {env} {launch}timeout -k 8 {seconds} {exe} {args} >/tmp/{label}.jsonl 2>/tmp/{label}.err; echo $? >/tmp/done'
    return cmd.replace('/tmp/question','/tmp/question-'+label)


def mini_trace(raw):
    trajectory = json.loads(raw)
    messages = trajectory["messages"]
    if not isinstance(messages, list) or not messages:
        raise ValueError("Empty mini trajectory")
    return b"".join(json.dumps(msg, ensure_ascii=False).encode()+b"\n" for msg in messages)


def validate(agent, model, label, raw, version):
    if agent == MINI:
        trace = json.loads(raw)
        info, lines = trace["info"], trace["messages"]
        if (info["mini_version"] != version or info["config"]["model"]["model_name"] != "openai/"+model
                or not info["model_stats"]["api_calls"] or info["exit_status"] != "Submitted"
                or lines[-1].get("role") != "exit" or lines[-1].get("extra", {}).get("exit_status") != "Submitted"):
            raise ValueError(f"mini did not submit: {info.get('exit_status')}")
        observations = [x["extra"] for x in lines if x.get("role") == "tool" or x.get("type") == "function_call_output"]
        ok = any(x.get("returncode") == 0 and x.get("raw_output", "").strip() == "OK" for x in observations)
    else:
        lines = [json.loads(s) for s in raw.split(b"\n") if s.strip()]
        answers = [x["message"] for x in lines if x.get("type") == "message_end"
                   and x.get("message", {}).get("role") == "assistant"]
        ends = [x for x in lines if x.get("type") == "agent_end"]
        if (not answers or not ends or ends[-1].get("willRetry") is not False
                or lines[-1].get("type") != "agent_settled" or lines[-1].get("aborted") is not False
                or answers[-1].get("stopReason") != "stop"
                or any(a.get("provider") != "tokenhub" or a.get("model") != model for a in answers)):
            raise ValueError("Pi session incomplete or unexpected model")
        ok = "".join(x["text"] for x in answers[-1]["content"] if x["type"] == "text").strip() == "OK"
    if label == "probe" and not ok:
        raise RuntimeError("probe mismatch")
    return len(lines)
